"""SF-06D. Read-only diagnostics and a closed, in-memory execution simulator.

No production writer, dispatch transport, JSON execution input or enable switch.
The observations supplied by the lab stand in for independent runtime witnesses.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from . import delta_evidence as delta, jev_evidence as jev, merge_evidence as ev
from .dependabot_triage import require, sha, timestamp

ci = ev.ci
GATES = frozenset(ev.policy.policy()["required_gates"])


@dataclass(frozen=True)
class Observation:
    identity: str
    acquired: datetime
    expires: datetime


def check_gates(observations, identity, now):
    require(set(observations) == GATES, "mandatory")
    for item in observations.values():
        require(type(item) is Observation and item.identity == identity
                and item.acquired <= now < item.expires, "gate_identity")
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
        observations["candidate_policy"] = Observation(identity, start, expiry)
        observations["trusted_ci"] = Observation(identity, start, expiry)
        observations["vulnerability_delta"] = Observation(identity, start, expiry)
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


def send(lab, op, action, target, expires):
    controls(lab)
    db = lab.ledger.db
    phase = action + "_pending"
    require(op == jev.digest([target, lab.tree]) and action in ("merge", "approve"), "permit")
    transition(db, op, action + "_reserved", phase, lab.clock())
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


def post_merge(gh, target, tree, response, clock):
    commit = sha(response["sha"])
    merged = gh.get(f'pulls/{target["number"]}')
    actual = gh.get(f"git/commits/{commit}")
    require(merged["merged"] is True and merged["merge_commit_sha"] == commit
            and merged["head"]["sha"] == target["head_sha"] and merged["base"]["ref"] == "develop"
            and actual["sha"] == commit, "merge_result")
    scope = dict(head_sha=commit)
    runs = ci.run_inventory(gh, scope, event="push")
    push = ci.newest_completed(runs)
    require(timestamp(push["run_started_at"]) <= timestamp(push["updated_at"]) <= clock()
            and clock() - timestamp(push["run_started_at"]) < timedelta(hours=24), "post_time")
    require(response["merged"] is True and commit == ev.t.branch_head(gh)
            and [p["sha"] for p in actual["parents"]] == [target["base_sha"], target["head_sha"]]
            and actual["tree"]["sha"] == tree and push["head_sha"] == commit
            and push["event"] == "push" and push["head_branch"] == "develop"
            and push["workflow_id"] == ci.WORKFLOW_ID and push["path"] == ci.PATH
            and push["repository"]["id"] == ci.REPO_ID, "post_subject")
    required = set(ci.JOBS).union(*ci.OPTIONAL.values())
    rid, attempt = ci.positive(push["id"]), ci.positive(push["run_attempt"])
    page = gh.get(f"actions/runs/{rid}/attempts/{attempt}/jobs?per_page=100")
    jobs = {j["name"]: j for j in page["jobs"]}
    require(set(jobs) == required and len(jobs) == len(page["jobs"]) == page["total_count"]
            and len({ci.positive(j["id"]) for j in jobs.values()}) == len(jobs), "post_inventory")
    for name in required:
        job = jobs[name]
        require(job["run_id"] == ci.positive(push["id"]) and job["head_sha"] == commit
                and job["run_attempt"] == ci.positive(push["run_attempt"])
                and job["status"] == "completed" and job["conclusion"] == "success", "post_job")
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
            review = send(lab, op, "approve", target, min(deadline, expiry))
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
        observations = {}
        _, _, current, expiry = evidence(lab, number, observations)
        require(current == identity, "pre_merge")
        controls(lab)
        require(jev.verify(lab.gh, row, profile, expected, raw, receipt, lab.ledger,
                           lab.clock)["correspondence"] == "matched", "review_changed")
        require(ev.current(lab.gh, row, target["develop_sha"]) == target["merge_sha"], "last_base")
        observations["revalidation"] = Observation(current, lab.clock(), expiry)
        require(lab.counted is True, "review_count")
        observations["approval"] = Observation(identity, timestamp(body["issued_at"]), deadline)
        controls(lab)
        observations["execution_safety"] = Observation(identity, lab.clock(), expiry)
        permit = check_gates(observations, identity, lab.clock())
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
        lab.alerts.append((op, type(error).__name__))
        raise
