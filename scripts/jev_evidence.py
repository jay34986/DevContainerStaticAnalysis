"""Two detached SSH signatures for #221. No gate, approval or merge authority."""

import difflib
import hashlib
import json
import re
import sqlite3
import subprocess
from dataclasses import asdict, dataclass
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from . import approval_evidence as approval, jev_review as jev, merge_evidence as ev
from .dependabot_triage import require, timestamp
from .trusted_ci import positive

ci, t = ev.ci, ev.t
CONFIG = "2a28f3e7bdc32b3c37c48c2194ab5ecc8e09be5c910318470844777d2748fc11"
WORKFLOW = ".github/workflows/JevEvidence.yml"
TTL = timedelta(minutes=10)
LIMIT = 16384


@dataclass(frozen=True)
class Profile:
    """Protected deployment inputs, never deserialized from a receipt."""

    workflow_id: int
    actor_id: int
    response_model: str
    evaluation_key: str
    binding_key: str
    bot: tuple[int, str] | None = None

    def approved(self):
        positive(self.workflow_id)
        positive(self.actor_id)
        require(re.fullmatch(r"jev-[0-9]+(?:[.][0-9]+)+", self.response_model), "model_pin")
        for key in (self.evaluation_key, self.binding_key):
            require(re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]{68}", key), "public_key")
        require(self.evaluation_key != self.binding_key, "key_separation")
        if self.bot is not None:
            uid, login = self.bot
            require(positive(uid) not in (41898282, approval.OWNER)
                    and re.fullmatch(r"[a-z0-9-]+\[bot\]", login)
                    and login != "github-actions[bot]", "dedicated_bot")
        return jev.ReviewOptions(enabled=self.bot is not None, dry_run=self.bot is None)


def encode(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(data):
    return hashlib.sha256(encode(data)).hexdigest()


def unique(items):
    result = dict(items)
    require(len(items) == len(result), "duplicate_key")
    return result


def ssh(args, data):
    proc = subprocess.run(["/usr/bin/ssh-keygen", "-Y", *args], input=data, timeout=5,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env={"LC_ALL": "C"})
    require(proc.returncode == 0, "signature")
    return proc.stdout


def seal(role, body, private_key):
    signature = ssh(["sign", "-f", str(private_key), "-n", "jev-v1-" + role], encode(body))
    raw = encode(dict(body=body, signature=signature.decode()))
    require(len(raw) <= LIMIT, "oversize")
    return raw


def open_signed(raw, role, public_key):
    require(type(raw) is bytes and len(raw) <= LIMIT, "size")
    obj = json.loads(raw.decode(), object_pairs_hook=unique)
    require(obj.keys() == {"body", "signature"} and encode(obj) == raw, "encoding")
    with TemporaryDirectory() as folder:
        allowed, sig = Path(folder, "allowed"), Path(folder, "sig")
        allowed.write_text(f"{role} {public_key}\n")
        sig.write_bytes(obj["signature"].encode("ascii"))
        ssh(["verify", "-f", str(allowed), "-I", role, "-n", "jev-v1-" + role, "-s", str(sig)], encode(obj["body"]))
    return obj["body"]


class FixedInputs:
    """Supply exactly the blobs checked against Git, including on replay."""

    def __init__(self, gh):
        self.gh, self.trees, self.manifests = gh, {}, {}

    def pages(self, path):
        return self.gh.pages(path)

    def content(self, path, commit):
        text = t.fixed_manifest(self.gh, path, commit, self.trees)
        self.manifests.setdefault(path, {})[commit] = hashlib.sha256(text.encode()).hexdigest()
        return text


def candidate(gh, number):
    report, records = ev.policy.collect_inventory(gh)
    require(report["complete"] is True and report["freshness"] == "fresh"
            and report["origin"] == "collector" and report["acquisition"]["replayed"] is False, "inventory")
    row, = (r for r in report["prs"] if r["number"] == positive(number))
    raw, = (r for r in records if r["pr"]["number"] == number)
    require(row["candidate_status"] == "candidate", "candidate_policy")
    return row, raw["texts"]


def workflow_state(fixed, pr, target, row):
    """Use only the freshly collected v2 candidate and independently pinned files."""
    require(ev.policy.workflow_allowed(row, ev.policy.policy()), "workflow_policy")
    files = t.changed_files(fixed.pages(f"pulls/{pr['number']}/files"), pr["changed_files"])
    require([files[path] for path in sorted(files)] == row["files"], "workflow_files")
    for path, file in files.items():
        old = fixed.content(path, target["base_sha"])
        new = fixed.content(path, target["head_sha"])
        file["patch"] = "".join(difflib.unified_diff(
            old.splitlines(True), new.splitlines(True), path, path, n=10))
        require(file["patch"], "workflow_diff")

    releases = {}
    for dep in row["dependencies"]:
        repo = "/".join(dep["name"].split("/")[:2])
        for side in ("before", "after"):
            tag = dep[side]["version_comment"]
            if not tag:  # A verified pair elsewhere in this PR supplies both versions.
                continue
            key = f"{repo}@{tag}"
            if key in releases:
                continue
            release = fixed.gh.upstream(repo).get(f"releases/tags/{tag}")
            require(release["tag_name"] == tag and release["draft"] is False and release["prerelease"] is False
                    and isinstance(release["body"], str) and release["body"].strip(), "release")
            releases[key] = release["body"]
    require(releases, "workflow_releases")
    return jev.review_state(pr, [files[path] for path in sorted(files)], row["dependencies"], [],
                            workflow_contract=1, target=target, release_notes_and_advisories=releases)


def snapshot(gh, row):
    require(gh.repository == t.REPOSITORY, "scope")
    if type(row) is int:
        row, texts = candidate(gh, row)
    else:
        actual, texts = candidate(gh, row["number"])
        require(row["candidate_status"] == "candidate" and actual["triage"]["pr"] == row["triage"]["pr"],
                "candidate_changed")
        row = actual
    develop = t.branch_head(gh)
    target = ev.subject(row, develop, ev.current(gh, row, develop))
    pr = gh.get(f'pulls/{target["number"]}')
    config = (t.ROOT / "config/jev-review.json").read_bytes()
    require(hashlib.sha256(config).hexdigest() == CONFIG, "config")
    settings = json.loads(config)
    jev.validate_pr(pr, t.REPOSITORY, settings)
    require(t.pr_identity(pr) == row["triage"]["pr"] and pr["merge_commit_sha"] == target["merge_sha"], "subject")
    fixed = FixedInputs(gh)
    if ev.policy.workflow_paths({f["filename"] for f in row["triage"]["files"]}):
        state = workflow_state(fixed, pr, target, row["triage"])
        reasons = []
    else:
        state, reasons = jev.collect(fixed, pr, settings)
    paths = set(fixed.manifests)
    require(not reasons and len(paths) == len(state["files"])
            and paths == {f["filename"] for f in row["triage"]["files"]}, "precheck")
    for path in paths:
        for role, commit in (("develop", develop), ("head", target["head_sha"])):
            require(fixed.manifests[path][commit] == hashlib.sha256(texts[path][role].encode()).hexdigest(),
                    "policy_manifest")
    tree = ci.merge_target(gh, target, paths)
    payload = jev.choice_payload(state)
    return payload, dict(target=target, tree_sha=tree, manifests=fixed.manifests, input_sha256=digest(payload),
                         questions_sha256=digest(payload["questions"]), source="github_rest", precheck=True,
                         code_sha=develop, config_sha256=CONFIG, requested_model=jev.JEV_MODEL)


class PolicyMismatch(jev.ReviewError):
    """Observed runtime options are outside the fixed profile."""


def evaluation(inputs, response, options, profile, origin, evaluated, issued):
    require(set(origin) == {"workflow_sha", "workflow_id", "actor_id", "event", "run_id", "run_number", "attempt", "job_id"}
            and origin["workflow_id"] == profile.workflow_id and origin["actor_id"] == profile.actor_id
            and origin["workflow_sha"] == inputs["code_sha"]
            and origin["event"] == "workflow_dispatch", "origin")
    for key in origin.keys() - {"event", "workflow_sha"}:
        positive(origin[key])
    options.validate()
    if type(options) is not jev.ReviewOptions or options != profile.approved():
        raise PolicyMismatch("unapproved_settings")
    result = jev.validate_choice(response)
    require(result["model"] == profile.response_model, "response_model")
    margin, gates = jev.model_gates(result, options)
    # Keep only validated Choice fields. Never echo arbitrary service metadata.
    answer = response["answers"]["review"]
    choice = {k: answer[k] for k in ("type", "choice", "confidence", "probabilities")}
    require(evaluated <= issued < evaluated + TTL, "issue_time")
    body = dict(inputs, schema_version=1, purpose="jev-approval", workflow=WORKFLOW, origin=origin,
                profile_sha256=digest(asdict(profile)), options=asdict(options),
                response=dict(model=result["model"], answers=dict(review=choice)),
                margin=margin, gates=gates, guardrails=all(gates.values()), auto_candidate=all(gates.values()),
                evaluated_at=evaluated.isoformat(), issued_at=issued.isoformat(), expires_at=(evaluated + TTL).isoformat())
    return dict(body, evidence_id=digest(body))


def issue(gh, row, profile, options, origin, private_key, api_key, clock=ev.policy.utcnow):
    require(type(options) is jev.ReviewOptions and api_key and options == profile.approved(), "configuration")
    options.validate()
    payload, inputs = snapshot(gh, row)
    require(origin["workflow_sha"] == inputs["code_sha"], "checkout")
    started = clock()
    response = jev.request_json(jev.JEV_URL, api_key, payload)
    require(snapshot(gh, row)[1] == inputs, "changed")
    body = evaluation(inputs, response, options, profile, origin, started, clock())
    for secret in (api_key, getattr(gh, "token", None)):
        require(not secret or encode(secret)[1:-1] not in encode(body), "unsafe")
    return seal("evaluation", body, private_key)


def observe_run(gh, target, profile, start, issued, now, claimed, archive):
    code = target["base_sha"]
    runs = ci.run_inventory(gh, {"head_sha": code}, workflow_id=profile.workflow_id, event="workflow_dispatch")
    for item in runs:
        require(positive(item["workflow_id"]) == profile.workflow_id and item["path"] == WORKFLOW
                and item["event"] == "workflow_dispatch" and item["head_sha"] == code
                and item["head_branch"] == "develop" and positive(item["repository"]["id"]) == ci.REPO_ID,
                "workflow")
    # A newer run can be excluded only by its own signed, attempt-specific evaluation.
    relevant = []
    for item in runs:
        if item["run_number"] <= positive(claimed["run_number"]):
            relevant.append(item)
            continue
        require(archive is not None, "unattributed_run")
        raw = archive(item["id"], positive(item["run_attempt"]))
        other = open_signed(raw, "evaluation", profile.evaluation_key)
        subject = other["target"]
        require(type(other["schema_version"]) is int and other["schema_version"] == 1
                and other["evidence_id"] == digest({k: v for k, v in other.items() if k != "evidence_id"})
                and t.sha(subject["head_sha"]) and t.sha(subject["merge_sha"])
                and timestamp(other["evaluated_at"]) <= timestamp(other["issued_at"]) < timestamp(other["expires_at"])
                and other["purpose"] == "jev-approval" and other["workflow"] == WORKFLOW
                and other["profile_sha256"] == digest(asdict(profile))
                and subject["repository"] == t.REPOSITORY and positive(subject["repository_id"]) == ci.REPO_ID
                and subject["base_sha"] == subject["develop_sha"] == other["code_sha"] == code
                and positive(subject["number"]) != target["number"], "newer_or_ambiguous")
        observed = completed_origin(gh, ci.newest_completed([item]), profile, code,
                                    timestamp(other["evaluated_at"]), timestamp(other["issued_at"]), now)
        require(encode(observed) == encode(other["origin"]), "other_origin")
    return completed_origin(gh, ci.newest_completed(relevant), profile, code, start, issued, now)


def completed_origin(gh, run, profile, code, start, issued, now):
    rid, attempt = positive(run["id"]), positive(run["run_attempt"])
    require(positive(run["actor"]["id"]) == positive(run["triggering_actor"]["id"]) == profile.actor_id, "issuer")
    data = gh.get(f"actions/runs/{rid}/attempts/{attempt}/jobs?per_page=100")
    job, = data["jobs"]
    require(positive(data["total_count"]) == 1 and job["name"] == "Issue Jev evidence"
            and positive(job["run_id"]) == rid and positive(job["run_attempt"]) == attempt
            and job["head_sha"] == code and job["status"] == "completed" and job["conclusion"] == "success", "job")
    require(timestamp(run["run_started_at"]) <= timestamp(job["started_at"]) <= start <= issued
            <= timestamp(job["completed_at"]) <= timestamp(run["updated_at"]) <= now, "execution_time")
    return dict(workflow_sha=code, workflow_id=profile.workflow_id, actor_id=profile.actor_id, event=run["event"], run_id=rid,
                run_number=run["run_number"], attempt=attempt, job_id=positive(job["id"]))


def review_for(gh, target, profile, now):
    if profile.bot is None:
        return approval.inspect(gh, target, now)
    uid, login = profile.bot
    return approval.inspect_actor(gh, target, now, uid, "Bot", login)


def binding(body, review, profile, recorded, created=None):
    """created must be the direct POST response in the isolated automatic approver."""
    options = profile.approved()
    approval.match_jev(body["target"], review, dict(body, review_id=review["review_id"]),
                       options=options, model=profile.response_model, workflow=WORKFLOW)
    require(timestamp(body["issued_at"]) < timestamp(review["submitted_at"]) <= recorded
            < timestamp(body["expires_at"]), "chronology")
    require((created is not None) == options.enabled, "approval_mode")
    if options.enabled:
        require(not options.dry_run and positive(created["id"]) == review["review_id"]
                and positive(created["user"]["id"]) == profile.bot[0] and created["user"]["type"] == "Bot"
                and created["user"]["login"] == profile.bot[1] and created["state"] == "APPROVED"
                and created["commit_id"] == review["commit_id"] and created["submitted_at"] == review["submitted_at"]
                and created["pull_request_url"] == f'{ci.API}/pulls/{body["target"]["number"]}', "creation")
    return dict(evidence_id=body["evidence_id"], target=body["target"], review=review,
                recorded_at=recorded.isoformat(), approval_executed=options.enabled)


def prepare(gh, row, raw, profile, expected, ledger, clock=ev.policy.utcnow, *, archive=None):
    """Coordinator entry point after successful job completion. Does not start an approval."""
    profile.approved()
    body = open_signed(raw, "evaluation", profile.evaluation_key)
    check_evaluation(gh, row, body, profile, expected, clock(), archive)
    ledger.reserve(body, clock())
    return body


def bind(gh, row, raw, profile, expected, private_key, created=None, *, ledger, archive=None,
         clock=ev.policy.utcnow):
    """Return a signed binding only after the pending reservation commits exactly once."""
    profile.approved()
    body = open_signed(raw, "evaluation", profile.evaluation_key)
    now = clock()
    ledger.pending(body, now)
    check_evaluation(gh, row, body, profile, expected, now, archive)
    review = review_for(gh, body["target"], profile, now)
    recorded = clock()
    require(now <= recorded, "clock")
    link = binding(body, review, profile, recorded, created)
    return ledger.finalize(body, link, private_key)


def operation(body):
    # A regenerated test merge or changed profile must not unlock an uncertain POST.
    target = body["target"]
    return digest([body["purpose"], target["repository_id"], target["number"], target["head_sha"], target["base_sha"]])


class Ledger:
    """One protected writer. Never recreate missing state from a verification request."""

    def __init__(self, connection):
        self.db = connection

    def initialize(self):
        require(not self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone(), "existing_ledger")
        self.db.executescript("""
            BEGIN IMMEDIATE;
            CREATE TABLE operations (id TEXT PRIMARY KEY);
            CREATE TABLE attempts (
                evidence TEXT PRIMARY KEY, operation TEXT NOT NULL REFERENCES operations(id),
                issued REAL NOT NULL, expires REAL NOT NULL, started REAL,
                state TEXT NOT NULL CHECK(state IN
                    ('unused','pending','unknown','bound','failed','expired','cancelled')),
                revoked INTEGER NOT NULL DEFAULT 0,
                binding TEXT UNIQUE, review INTEGER UNIQUE
            );
            CREATE UNIQUE INDEX one_active ON attempts(operation)
                WHERE state IN ('unused','pending','unknown','bound');
            COMMIT;
        """)

    def reserve(self, body, now):
        op = operation(body)
        require(body["evidence_id"] == digest({k: v for k, v in body.items() if k != "evidence_id"}), "evidence_id")
        start = timestamp(body["evaluated_at"])
        issued, expires = timestamp(body["issued_at"]), timestamp(body["expires_at"])
        require(start <= issued <= now < expires == start + TTL and body["auto_candidate"] is True,
                "unusable_evaluation")
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO operations VALUES (?)", (op,))
            self.db.execute("UPDATE attempts SET state='expired' WHERE operation=? AND state='unused' AND expires<=?",
                            (op, now.timestamp()))
            self.db.execute("INSERT INTO attempts(evidence,operation,issued,expires,state) VALUES (?,?,?,?,'unused')",
                            (body["evidence_id"], op, issued.timestamp(), expires.timestamp()))

    def start(self, body, now):
        """Commit before permitting a POST or inviting a human to approve."""
        with self.db:
            result = self.db.execute("""
                UPDATE attempts SET state='pending', started=?
                WHERE operation=? AND evidence=? AND state='unused' AND revoked=0 AND issued<=? AND expires>?
            """, (now.timestamp(), operation(body), body["evidence_id"], now.timestamp(), now.timestamp()))
            require(result.rowcount == 1, "not_unused")

    def pending(self, body, now):
        row = self.db.execute("""
            SELECT started FROM attempts WHERE operation=? AND evidence=? AND state='pending'
                AND revoked=0 AND started<=? AND expires>?
        """, (operation(body), body["evidence_id"], now.timestamp(), now.timestamp())).fetchone()
        require(row is not None, "reservation")
        return row[0]

    def finalize(self, body, link, private_key):
        recorded = timestamp(link["recorded_at"])
        require(encode(body["target"]) == encode(link["target"]), "binding_target")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            result = self.db.execute("""
                UPDATE attempts SET state='bound', binding=?, review=?
                WHERE operation=? AND evidence=? AND state='pending' AND revoked=0 AND started<=? AND expires>?
            """, (digest(link), positive(link["review"]["review_id"]), operation(body), link["evidence_id"],
                  timestamp(link["review"]["submitted_at"]).timestamp(), recorded.timestamp()))
            require(result.rowcount == 1 and link["evidence_id"] == body["evidence_id"], "reservation")
            signed = seal("binding", link, private_key)
        return signed

    def uncertain(self, evidence_id):
        with self.db:
            result = self.db.execute("UPDATE attempts SET state='unknown' WHERE evidence=? AND state='pending'",
                                     (evidence_id,))
            require(result.rowcount == 1, "not_pending")

    def confirmed_failure(self, evidence_id):
        """Coordinator only, with definitive non-execution/failure. Never use for a timeout."""
        with self.db:
            result = self.db.execute("UPDATE attempts SET state='failed' WHERE evidence=? AND state='pending'",
                                     (evidence_id,))
            require(result.rowcount == 1, "not_pending")

    def revoke(self, evidence_id):
        with self.db:
            result = self.db.execute("""
                UPDATE attempts SET revoked=1, state=CASE WHEN state='unused' THEN 'cancelled' ELSE state END
                WHERE evidence=? AND revoked=0
            """, (evidence_id,))
            require(result.rowcount == 1, "unknown_evidence")

    def current(self, body, link):
        row = self.db.execute("SELECT state,binding,review FROM attempts WHERE operation=? AND evidence=? AND revoked=0",
                              (operation(body), body["evidence_id"])).fetchone()
        require(row == ("bound", digest(link), link["review"]["review_id"]), "inactive")


def check_evaluation(gh, row, body, profile, expected, now, archive=None):
    _, inputs = snapshot(gh, row)
    if encode(inputs["target"]) != encode(body["target"]) or inputs["input_sha256"] != body["input_sha256"]:
        raise ev.SubjectChanged("changed")
    start, issued = timestamp(body["evaluated_at"]), timestamp(body["issued_at"])
    if now >= start + TTL:
        raise ci.ExpiredRun("expired")
    if encode(body["options"]) != encode(asdict(expected)):
        raise PolicyMismatch("effective_settings")
    origin = observe_run(gh, inputs["target"], profile, start, issued, now, body["origin"], archive)
    rebuilt = evaluation(inputs, body["response"], expected, profile, origin, start, issued)
    require(encode(body) == encode(rebuilt), "inconsistent_evaluation")


def verify(gh, row, profile, expected, raw, receipt, ledger, clock=ev.policy.utcnow, *, archive=None):
    """Read only. Signature checks do not attest the runner or enable a gate."""
    evaluation_state, review_state = ev.diagnostic(), ev.diagnostic()
    result = dict(jev=evaluation_state, review=review_state, correspondence="unknown",
                  status="unknown", merge_authorized=False)
    state = review_state
    try:
        now = clock()
        profile.approved()
        develop = t.branch_head(gh)
        target = ev.subject(row, develop, ev.current(gh, row, develop))
        review = review_for(gh, target, profile, now)
        state.update(acquisition="collected", details={"review": review["review"]},
                     structure="valid" if review["review"] == "current_head" else
                     "missing" if review["review"] in ("missing", "owner_missing") else "invalid")
    except ev.ERRORS as error:
        ev.failure(state, error)
        state["uncertainty"].append("review_unavailable")

    state = evaluation_state
    try:
        now = clock()
        profile.approved()
        if raw is None:
            raise ci.MissingEvidence("evaluation")
        body = open_signed(raw, "evaluation", profile.evaluation_key)
        state.update(acquisition="collected", details={"signature": "valid"})
        check_evaluation(gh, row, body, profile, expected, now, archive)
        state.update(structure="valid", freshness="current")
        state["details"]["auto_candidate"] = body["auto_candidate"]
        if not body["auto_candidate"]:
            state["uncertainty"].append("jev_gates_failed")
            return result
        if receipt is None or review_state["structure"] != "valid" or review_state["acquisition"] != "collected":
            return result
        state = review_state
        link = open_signed(receipt, "binding", profile.binding_key)
        require(link.keys() == {"evidence_id", "target", "review", "recorded_at", "approval_executed"}
                and link["evidence_id"] == body["evidence_id"] and encode(link["target"]) == encode(target)
                and encode(link["review"]) == encode(review) and link["approval_executed"] is expected.enabled,
                "review_binding")
        approval.match_jev(target, review, dict(body, review_id=link["review"]["review_id"]),
                           options=expected, model=profile.response_model, workflow=WORKFLOW)
        require(timestamp(body["issued_at"]) < timestamp(review["submitted_at"])
                <= timestamp(link["recorded_at"]) <= now, "review_time")
        ledger.current(body, link)
        state = evaluation_state
        check_evaluation(gh, row, body, profile, expected, clock(), archive)
        state = review_state
        if (review_for(gh, target, profile, clock()) != review
                or ev.current(gh, row, develop) != target["merge_sha"]):
            raise ev.SubjectChanged("review")
        ledger.current(body, link)
        end = clock()
        require(now <= end, "clock")
        if end >= timestamp(body["expires_at"]):
            raise ci.ExpiredRun("expired")
        state.update(freshness="current")
        result["correspondence"] = "matched"
    except (*ev.ERRORS, subprocess.SubprocessError, sqlite3.Error) as error:
        ev.failure(state, error)
        state["uncertainty"].append("settings_mismatch" if isinstance(error, PolicyMismatch)
                                    else "verification_incomplete")
    return result
