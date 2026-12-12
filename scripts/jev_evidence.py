"""Two detached SSH signatures for #221. No gate, approval or merge authority."""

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
WORKFLOW = ".github/workflows/DependabotJevReview.yml"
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


def snapshot(gh, row):
    require(row["candidate_status"] == "candidate" and gh.repository == t.REPOSITORY, "scope")
    develop = t.branch_head(gh)
    target = ev.subject(row, develop, ev.current(gh, row, develop))
    pr = gh.get(f'pulls/{target["number"]}')
    config = (t.ROOT / "config/jev-review.json").read_bytes()
    require(hashlib.sha256(config).hexdigest() == CONFIG, "config")
    settings = json.loads(config)
    jev.validate_pr(pr, t.REPOSITORY, settings)
    require(t.pr_identity(pr) == row["triage"]["pr"] and pr["merge_commit_sha"] == target["merge_sha"], "subject")
    fixed = FixedInputs(gh)
    state, reasons = jev.collect(fixed, pr, settings)
    paths = set(fixed.manifests)
    require(not reasons and len(paths) == len(state["files"])
            and paths == {f["filename"] for f in row["triage"]["files"]}, "precheck")
    tree = ci.merge_target(gh, target, paths)
    payload = jev.choice_payload(state)
    return payload, dict(target=target, tree_sha=tree, manifests=fixed.manifests, input_sha256=digest(payload),
                         questions_sha256=digest(payload["questions"]), source="github_rest", precheck=True,
                         code_sha=develop, config_sha256=CONFIG, requested_model=jev.JEV_MODEL)


class PolicyMismatch(jev.ReviewError):
    """Observed runtime options are outside the fixed profile."""


def evaluation(inputs, response, options, profile, origin, evaluated, issued):
    require(set(origin) == {"workflow_id", "actor_id", "event", "run_id", "run_number", "attempt", "job_id"}
            and origin["workflow_id"] == profile.workflow_id and origin["actor_id"] == profile.actor_id
            and origin["event"] == "workflow_dispatch", "origin")
    for key in origin.keys() - {"event"}:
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
    started = clock()
    response = jev.request_json(jev.JEV_URL, api_key, payload)
    require(snapshot(gh, row)[1] == inputs, "changed")
    body = evaluation(inputs, response, options, profile, origin, started, clock())
    for secret in (api_key, getattr(gh, "token", None)):
        require(not secret or encode(secret)[1:-1] not in encode(body), "unsafe")
    return seal("evaluation", body, private_key)


def observe_run(gh, target, profile, start, issued, now):
    code = target["base_sha"]
    runs = ci.run_inventory(gh, {"head_sha": code}, workflow_id=profile.workflow_id, event="workflow_dispatch")
    for item in runs:
        require(positive(item["workflow_id"]) == profile.workflow_id and item["path"] == WORKFLOW
                and item["event"] == "workflow_dispatch" and item["head_sha"] == code
                and item["head_branch"] == "develop" and positive(item["repository"]["id"]) == ci.REPO_ID,
                "workflow")
    run = ci.newest_completed(runs)
    rid, attempt = positive(run["id"]), positive(run["run_attempt"])
    require(positive(run["actor"]["id"]) == positive(run["triggering_actor"]["id"]) == profile.actor_id, "issuer")
    data = gh.get(f"actions/runs/{rid}/attempts/{attempt}/jobs?per_page=100")
    job, = data["jobs"]
    require(positive(data["total_count"]) == 1 and job["name"] == "Dependabot Jev Review"
            and positive(job["run_id"]) == rid and positive(job["run_attempt"]) == attempt
            and job["head_sha"] == code and job["status"] == "completed" and job["conclusion"] == "success", "job")
    require(timestamp(run["run_started_at"]) <= timestamp(job["started_at"]) <= start <= issued
            <= timestamp(job["completed_at"]) <= timestamp(run["updated_at"]) <= now, "execution_time")
    return dict(workflow_id=profile.workflow_id, actor_id=profile.actor_id, event=run["event"], run_id=rid,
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
                       options=options, model=profile.response_model)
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


def bind(gh, row, raw, profile, expected, private_key, now, created=None):
    profile.approved()
    body = open_signed(raw, "evaluation", profile.evaluation_key)
    check_evaluation(gh, row, body, profile, expected, now)
    review = review_for(gh, body["target"], profile, now)
    return seal("binding", binding(body, review, profile, now, created), private_key)


def operation(body):
    # A retry or a second evaluation of the same subject cannot reserve it again.
    return digest(dict(target=body["target"], purpose=body["purpose"]))


class Ledger:
    """Single protected SQLite store. No implicit creation in verification."""

    def __init__(self, connection):
        self.db = connection

    def initialize(self):
        self.db.execute("CREATE TABLE receipts (operation TEXT PRIMARY KEY, evidence TEXT UNIQUE, "
                        "binding TEXT UNIQUE, review INTEGER UNIQUE, state TEXT NOT NULL)")

    def reserve(self, body):
        with self.db:
            self.db.execute("INSERT INTO receipts (operation,evidence,state) VALUES (?,?,'pending')",
                            (operation(body), body["evidence_id"]))

    def finish(self, link):
        with self.db:
            result = self.db.execute("UPDATE receipts SET state='bound', binding=?, review=? "
                                     "WHERE evidence=? AND state='pending'",
                                     (digest(link), positive(link["review"]["review_id"]), link["evidence_id"]))
            require(result.rowcount == 1, "reservation")

    def revoke(self, evidence_id):
        with self.db:
            result = self.db.execute("UPDATE receipts SET state='revoked' WHERE evidence=?", (evidence_id,))
            require(result.rowcount == 1, "unknown_evidence")

    def current(self, body, link):
        row = self.db.execute("SELECT state,binding,review FROM receipts WHERE operation=? AND evidence=?",
                              (operation(body), body["evidence_id"])).fetchone()
        require(row == ("bound", digest(link), link["review"]["review_id"]), "inactive")


def check_evaluation(gh, row, body, profile, expected, now):
    _, inputs = snapshot(gh, row)
    if encode(inputs["target"]) != encode(body["target"]) or inputs["input_sha256"] != body["input_sha256"]:
        raise ev.SubjectChanged("changed")
    start, issued = timestamp(body["evaluated_at"]), timestamp(body["issued_at"])
    if now >= start + TTL:
        raise ci.ExpiredRun("expired")
    if encode(body["options"]) != encode(asdict(expected)):
        raise PolicyMismatch("effective_settings")
    origin = observe_run(gh, inputs["target"], profile, start, issued, now)
    rebuilt = evaluation(inputs, body["response"], expected, profile, origin, start, issued)
    require(encode(body) == encode(rebuilt), "inconsistent_evaluation")


def verify(gh, row, profile, expected, raw, receipt, ledger, clock=ev.policy.utcnow):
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
        check_evaluation(gh, row, body, profile, expected, now)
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
                           options=expected, model=profile.response_model)
        require(timestamp(body["issued_at"]) < timestamp(review["submitted_at"])
                <= timestamp(link["recorded_at"]) <= now, "review_time")
        ledger.current(body, link)
        state = evaluation_state
        check_evaluation(gh, row, body, profile, expected, clock())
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
