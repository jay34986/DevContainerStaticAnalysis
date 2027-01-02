"""SF-06D. Read-only diagnostics and a closed, SQLite-backed execution simulator.

No production writer, dispatch transport, JSON execution input or enable switch.
The observations supplied by the lab stand in for independent runtime witnesses.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from . import delta_evidence as delta, jev_evidence as jev, merge_evidence as ev
from .dependabot_triage import require, sha, timestamp

ci = ev.ci
GATES = frozenset(ev.policy.policy()["required_gates"])


VERIFIERS = {
    "candidate_policy": "jev_evidence.candidate",
    "trusted_ci": "trusted_ci.inspect",
    "vulnerability_delta": "delta_evidence.verify+witness",
    "approval": "jev_evidence.verify+review_count",
    "revalidation": "merge_evidence.current+inventory",
    "execution_safety": "merge_control.controls",
}


@dataclass(frozen=True, slots=True)
class Observation:
    kind: str
    identity: str
    verifier: str
    evidence_digest: str
    acquired: datetime
    verified: datetime
    expires: datetime


class _Attempt:
    """Private to one final verification. Never populated from a serialized verdict."""

    def __init__(self):
        self._issued = {}

    def record(self, kind, identity, result, acquired, verified, expires):
        require(kind not in self._issued and acquired <= verified < expires, "issuance")
        digest = jev.digest(result)
        require(all(item.evidence_digest != digest for item in self._issued.values()), "shared_evidence")
        self._issued[kind] = Observation(kind, identity, VERIFIERS[kind], digest,
                                         acquired, verified, expires)

    def permit(self, identity, now):
        return check_gates(self._issued.copy(), identity, now, self)


def check_gates(observations, identity, now, attempt=None):
    require(type(attempt) is _Attempt, "unissued")
    issued = attempt._issued
    require(set(observations) == GATES, "mandatory")
    for kind, item in observations.items():
        require(type(item) is Observation and item.identity == identity
                and item.acquired <= item.verified <= now < item.expires, "gate_identity")
        require(item.kind == kind and item.verifier == VERIFIERS[kind], "gate_verifier")
        require(item is issued[kind], "unissued")
    return min(item.expires for item in observations.values())


def dry_run():
    result = ev.collect()
    require(result["merge_authorized"] is False, "diagnostic_only")
    return result


def plan(gh, number, now):
    """Recompute the whole inventory before considering expensive diagnostics."""
    row, _ = jev.candidate(gh, number)
    base = ev.t.branch_head(gh)
    target = ev.subject(row, base, ev.current(gh, row, base))
    paths = {f["filename"] for f in row["triage"]["files"]}
    normal = ci.inspect(gh, target, paths, now)
    require(ev.current(gh, row, base) == target["merge_sha"], "changed")
    return row, target, normal


def witness(lab, identity, details, now):
    """Verify a separate lab key. A signature alone cannot attest a real builder."""
    require(lab.public_key not in (lab.profile.evaluation_key, lab.profile.binding_key,
                                   lab.archives.get("key"), lab.archives.get("approval_key")), "issuer")
    proof = jev.open_signed(lab.witness, "runtime", lab.public_key)
    require(proof["binding"] == jev.digest([identity, details])
            and proof["code"] == lab.code and proof["tree"] == lab.tree
            and proof["measurements"] == ["checkout", "inputs", "sbom", "single-db-rescan"]
            and timestamp(proof["issued"]) <= now < timestamp(proof["expires"])
            <= timestamp(proof["issued"]) + timedelta(hours=24), "independent_observation")
    return timestamp(proof["expires"])


def evidence(lab, number, observations=None):
    start = lab.clock()
    row, target, normal = plan(lab.gh, number, start)
    identity = jev.digest([target, normal])
    require(lab.code == target["develop_sha"] and lab.tree == normal["tree_sha"], "runtime")
    lab.requests.add(identity)  # One simulated request per subject and CI observation.
    record = delta.verify(lab.gh, row, target["develop_sha"], **lab.archives, clock=lab.clock)
    now = lab.clock()
    ev.validate_record(record, target, "vulnerability_delta", now)
    require(sha(lab.tree) == normal["tree_sha"], "tree")
    require(record["acquisition"] == "collected" and record["structure"] == "valid"
            and record["freshness"] == "current", "incomplete")
    details = record["details"]
    observed = details["ci"].copy()
    observed.pop("artifact")
    require(jev.encode(observed) == jev.encode(normal) and details["trees"]["merge"] == lab.tree,
            "mixed_ci")
    require(set(details["archive_observation"]["signatures"]) == set(delta.JOBS) | {delta.NORMAL}
            and details["report"]["outcome"] == "clear", "delta")
    require(start <= now < start + timedelta(seconds=600), "inventory_expired")
    until = witness(lab, identity, details, now)
    expiry = min(until, timestamp(record["expires_at"]), start + timedelta(seconds=600))
    if observations is not None:
        verified = lab.clock()
        observations.record("candidate_policy", identity, row["triage"], start, verified, expiry)
        observations.record("trusted_ci", identity, normal, start, verified, expiry)
        observations.record("vulnerability_delta", identity, details, start, verified, expiry)
    return row, target, identity, expiry


def transition(db, operation, before, after, now):
    with db:
        changed = db.execute("UPDATE executions SET state=? WHERE id=? AND state=?",
                             (after, operation, before))
        require(changed.rowcount == 1, "lost_reservation")
        db.execute("INSERT INTO audit VALUES(?,?,?)", (operation, after, now.isoformat()))


def controls(lab):
    require(type(lab) is Simulation and lab.mode == "isolated" and lab.stopped is False,
            "disabled")
    ci.protection_model(lab.protection)
    require(lab.exclusive is True and lab.authorized is True, "writer")


class Simulation:
    """Only records mock calls. Cannot send an approval or merge over HTTP."""

    mode = "off"
    stopped = False

    def __init__(self, ledger, *, initialize=False):
        self.ledger = ledger
        self.calls = []
        self.requests = set()
        self.diagnostic_starts = {}
        self.alerts = []
        if not initialize:
            return
        ledger.db.executescript("""
            CREATE TABLE executions(id TEXT PRIMARY KEY, state TEXT NOT NULL);
            CREATE UNIQUE INDEX one_execution ON executions((1)) WHERE state != 'complete';
            CREATE TABLE audit(id TEXT, state TEXT, at TEXT);
        """)


class ConfirmedFailure(Exception):
    """The lab transport has definitive evidence of rejection."""


def send(lab, op, action, target, expires, *, approval=None):
    controls(lab)
    db = lab.ledger.db
    phase = action + "_pending"
    require(op == jev.digest([target, lab.tree]) and action in ("merge", "approve"), "permit")
    transition(db, op, action + "_reserved", phase, lab.clock())
    if action == "approve":
        row, body = approval
        require(body["target"] == target and body["tree_sha"] == lab.tree
                and body["evidence_id"] == jev.digest({k: v for k, v in body.items() if k != "evidence_id"})
                and row["number"] == target["number"], "approval_binding")
        require(ev.current(lab.gh, row, target["develop_sha"]) == body["target"]["merge_sha"], "approval_target")
        lab.ledger.pending(body, lab.clock())
    controls(lab)
    require(db.execute("SELECT state FROM executions WHERE id=?", (op,)).fetchone() == (phase,), "reservation")
    require(lab.clock() < expires, "expired")
    lab.calls.append((action, target["number"], {"commit_id" if action == "approve" else "sha":
                                                target["head_sha"]}))
    response = lab.responses[action]
    if response is False:
        raise ConfirmedFailure(action)
    if response is None:
        raise TimeoutError(action)
    return response


class PostStatus(ev.t.ReviewError):
    """All non-success states keep the monitoring lock."""

    def __init__(self, state):
        super().__init__(state)
        self.state = state


def push_jobs(jobs, push, commit):
    expected = {**ci.JOBS, **{n: k for k, names in ci.OPTIONAL.items() for n in names}}
    expected["Publish Grype SARIF on develop"] = "publish-sarif"
    skipped = ci.skipped_names({job["name"] for job in jobs}, ci.PR_ONLY)
    expected.update(skipped)
    require(len(jobs) == len(expected) and {j["name"] for j in jobs} == set(expected), "post_inventory")
    ids = {}
    for job in jobs:
        name = job["name"]
        require(ci.positive(job["run_id"]) == ci.positive(push["id"]) and job["head_sha"] == commit
                and ci.positive(job["run_attempt"]) == ci.positive(push["run_attempt"])
                and job["status"] == "completed"
                and job["conclusion"] == ("skipped" if name in skipped else "success"), "post_job")
        if name in skipped:
            ids[name] = ci.positive(job["id"])
            continue
        wanted = ci.steps_for(expected[name], commit, push_job=name)
        seen = [step for step in job["steps"] if step["name"] in wanted]
        require(wanted and [step["name"] for step in seen] == wanted and all(
            step["status"] == "completed" and step["conclusion"] == "success" for step in seen), "post_steps")
        ids[name] = ci.positive(job["id"])
    require(len(set(ids.values())) == len(ids), "post_ids")
    return ids


def post_merge(gh, target, tree, response, clock):
    commit = sha(response["sha"])
    merged = gh.get(f'pulls/{target["number"]}')
    actual = gh.get(f"git/commits/{commit}")
    if not (response["merged"] is True and merged["merged"] is True and merged["merge_commit_sha"] == commit
            and merged["head"]["sha"] == target["head_sha"] and merged["base"]["ref"] == "develop"
            and actual["sha"] == commit and commit == ev.t.branch_head(gh)
            and [p["sha"] for p in actual["parents"]] == [target["base_sha"], target["head_sha"]]
            and actual["tree"]["sha"] == tree):
        raise PostStatus("subject_mismatch")
    scope = dict(head_sha=commit)
    try:
        runs = ci.run_inventory(gh, scope, event="push")
    except ci.MissingEvidence as error:
        raise PostStatus("not_started") from error
    push = max(runs, key=lambda run: ci.positive(run["run_number"]))
    if not (push["head_sha"] == commit and push["event"] == "push" and push["head_branch"] == "develop"
            and push["workflow_id"] == ci.WORKFLOW_ID and push["path"] == ci.PATH
            and push["repository"]["id"] == ci.REPO_ID):
        raise PostStatus("subject_mismatch")
    now = clock()
    if timestamp(push["created_at"]) > now or (push["run_started_at"] and timestamp(push["run_started_at"]) > now):
        raise PostStatus("future")
    if now >= timestamp(push["run_started_at"] or push["created_at"]) + timedelta(hours=24):
        raise PostStatus("expired")
    if push["status"] in {"requested", "queued", "waiting", "pending"}:
        raise PostStatus("not_started")
    if push["status"] == "in_progress":
        raise PostStatus("running")
    if push["conclusion"] in {"cancelled", "timed_out", "skipped", "failure"}:
        raise PostStatus(push["conclusion"])
    ci.newest_completed(runs)
    ci.verify_checks(gh, scope, push, now, lambda jobs: push_jobs(jobs, push, commit))
    require(ci.run_inventory(gh, scope, event="push") == runs
            and ev.t.branch_head(gh) == commit, "develop_changed")
    return commit


def simulate(lab, number):
    """One attempt. A crash leaves a durable blocker even across a new base."""
    controls(lab)
    db = lab.ledger.db
    require(not db.execute("SELECT 1 FROM executions WHERE state!='complete'").fetchone(), "blocked")
    row, target, identity, _ = evidence(lab, number)
    op = jev.digest([target, lab.tree])
    with db:
        db.execute("INSERT INTO executions VALUES(?, 'checking')", (op,))
    try:
        controls(lab)
        require(evidence(lab, number)[2] == identity, "after_diagnostics")
        profile = lab.profile
        expected = profile.approved()
        require(expected.enabled and not expected.dry_run, "simulation_profile")
        raw = lab.issue(row)
        args = lab.gh, row, raw, profile, expected
        body = jev.prepare(*args, lab.ledger, lab.clock)
        require(body["tree_sha"] == lab.tree and body["target"] == target, "evaluation_subject")
        deadline = timestamp(body["expires_at"])
        _, _, current, expiry = evidence(lab, number)
        require(current == identity, "pre_approval")
        jev.check_evaluation(lab.gh, row, body, profile, expected, lab.clock())
        controls(lab)
        lab.ledger.start(body, lab.clock())
        transition(db, op, "checking", "approve_reserved", lab.clock())
        lab.ledger.pending(body, lab.clock())
        require(target["merge_sha"] == ev.current(lab.gh, row, target["develop_sha"]), "approval_base")
        try:
            review = send(lab, op, "approve", target, min(deadline, expiry), approval=(row, body))
        except ConfirmedFailure:
            lab.ledger.confirmed_failure(body["evidence_id"])
            transition(db, op, "approve_pending", "approve_failed", lab.clock())
            raise
        except TimeoutError:
            lab.ledger.uncertain(body["evidence_id"])
            raise
        receipt = jev.bind(*args, lab.binding_key, review, ledger=lab.ledger, clock=lab.clock)
        transition(db, op, "approve_pending", "bound", lab.clock())
        verified = jev.verify(lab.gh, row, profile, expected, raw, receipt, lab.ledger, lab.clock)
        require(verified["correspondence"] == "matched" and lab.counted is True, "approval")
        observations = _Attempt()
        started = lab.clock()
        _, _, current, expiry = evidence(lab, number, observations)
        require(current == identity, "pre_merge")
        controls(lab)
        latest = jev.verify(lab.gh, row, profile, expected, raw, receipt, lab.ledger, lab.clock)
        require(latest["correspondence"] == "matched", "review_changed")
        require(ev.current(lab.gh, row, target["develop_sha"]) == target["merge_sha"], "last_base")
        observations.record("revalidation", current, [target, current], started, lab.clock(), expiry)
        require(lab.counted is True, "review_count")
        observations.record("approval", identity, [body["evidence_id"], receipt.hex(), latest, lab.counted],
                            timestamp(body["issued_at"]), lab.clock(), deadline)
        before = lab.clock()
        controls(lab)
        observations.record("execution_safety", identity,
                            [op, lab.mode, lab.stopped, lab.exclusive, lab.authorized, lab.protection],
                            before, lab.clock(), expiry)
        permit = observations.permit(identity, lab.clock())
        transition(db, op, "bound", "merge_reserved", lab.clock())
        try:
            result = send(lab, op, "merge", target, permit)
        except ConfirmedFailure:
            transition(db, op, "merge_pending", "merge_failed", lab.clock())
            raise
        transition(db, op, "merge_pending", "monitoring", lab.clock())
        commit = post_merge(lab.gh, target, lab.tree, result, lab.clock)
        controls(lab)
        inventory, _ = ev.policy.collect_inventory(lab.gh)
        require(inventory["develop_sha"] == commit and inventory["complete"] is True
                and inventory["freshness"] == "fresh", "next_inventory")
        transition(db, op, "monitoring", "complete", lab.clock())
        return inventory
    except Exception as error:
        lab.stopped = True
        reason = error.state if isinstance(error, PostStatus) else type(error).__name__
        lab.alerts.append((op, reason))
        raise


def simulate_diagnostic(lab, number, *, missing):
    """Isolated scheduling control. No dispatcher or real credentials."""
    controls(lab)
    require(missing is True, "not_required")
    start = lab.clock()

    def confirm():
        _, target, normal = plan(lab.gh, number, lab.clock())
        require(target["base_sha"] == target["develop_sha"] == lab.code, "base")
        return jev.digest([target, normal])

    identity = confirm()
    require(identity not in lab.requests, "duplicate")
    require(confirm() == identity, "changed")
    controls(lab)
    sent = lab.clock()
    require(start <= sent < start + timedelta(seconds=600), "request_age")
    lab.requests.add(identity)
    lab.diagnostic_starts[identity] = sent
    return identity


def diagnostic_result(lab, number, request, run_id, attempt):
    """Bind a simulated dispatch response to the latest complete diagnostic, then re-plan."""
    controls(lab)
    identity = request
    require(identity in lab.diagnostic_starts, "unsolicited")
    requested = lab.diagnostic_starts[identity]
    start = lab.clock()
    _, target, normal = plan(lab.gh, number, start)
    require(jev.digest([target, normal]) == identity, "changed")
    info, _ = delta.inventory(lab.gh, target, lab.clock())
    require(info["run_id"] == ci.positive(run_id) and info["attempt"] == ci.positive(attempt)
            and requested <= timestamp(info["started_at"]) <= lab.clock(), "unrelated_run")
    _, latest, observed = plan(lab.gh, number, lab.clock())
    require(jev.digest([latest, observed]) == identity and start <= lab.clock() < start + timedelta(seconds=600),
            "revalidate")
    return info
