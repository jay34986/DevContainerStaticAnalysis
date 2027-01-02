"""Offline full receipt flow using ephemeral Ed25519 keys, never repository credentials."""

import json
import sqlite3
import subprocess
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest
import yaml
import test_dependabot_triage as triage
from scripts import issue_jev
import test_jev_review as fixtures
from scripts import jev_evidence as e

START = datetime(2026, 12, 12, tzinfo=timezone.utc)
NOW = START + timedelta(seconds=5)
BASE, HEAD, MERGE = fixtures.BASE, fixtures.SHA, "c" * 40
ORIGIN = dict(workflow_sha=BASE, workflow_id=8, run_number=12, run_id=13, attempt=2, job_id=14, actor_id=15, event="workflow_dispatch")


@pytest.fixture(scope="module")
def keys(tmp_path_factory):
    folder = tmp_path_factory.mktemp("signing")
    paths = [folder / name for name in ("evaluation", "binding")]
    for path in paths:
        subprocess.run(["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(path)], check=True)
    return paths


class Flow:
    def __init__(self, keys, monkeypatch, bot=False, *, defer=False, version=None):
        self.keys = keys
        pub = [" ".join(path.with_suffix(".pub").read_text().split()[:2]) for path in keys]
        self.profile = e.Profile(8, 15, "jev-1.13.0", *pub, (333, "dedicated[bot]") if bot else None)
        self.expected = self.profile.approved()
        self.gh = Mock(spec=e.jev.ReadOnlyGitHub, repository=e.t.REPOSITORY)
        pr = deepcopy(fixtures.PR)
        pr.update(html_url=f"https://github.com/{e.t.REPOSITORY}/pull/190", created_at=START.isoformat(),
                  updated_at=START.isoformat(), mergeable=True, merge_commit_sha=MERGE)
        for side in ("head", "base"):
            pr[side]["repo"] = dict(id=e.ci.REPO_ID, full_name=e.t.REPOSITORY)
        pr["head"]["ref"] = "dependabot/test"
        self.row = dict(number=190, candidate_status="candidate",
                        triage=dict(pr=e.t.pr_identity(pr), files=[fixtures.FILE]))
        self.files = [deepcopy(fixtures.FILE)]
        self.user = dict(id=333, login="dedicated[bot]", type="Bot") if bot else dict(
            id=e.approval.OWNER, login="jay34986", type="User")
        self.review = dict(id=20, commit_id=HEAD, user=self.user, state="APPROVED",
                           submitted_at=(START + timedelta(seconds=2)).isoformat(),
                           pull_request_url=f"{e.ci.API}/pulls/190")
        self.reviews = [self.review]
        self.gh.pages.side_effect = lambda path: deepcopy(self.files if path.endswith("/files") else self.reviews)
        common = dict(status="completed", conclusion="success", head_sha=BASE, run_attempt=2)
        self.run = dict(common, id=13, workflow_id=8, run_number=12, event="workflow_dispatch",
                        path=e.WORKFLOW, repository=dict(id=e.ci.REPO_ID), head_branch="develop",
                        actor=dict(id=15), triggering_actor=dict(id=15), created_at=START.isoformat(),
                        run_started_at=START.isoformat(), updated_at=NOW.isoformat())
        self.job = dict(common, id=14, run_id=13, name="Issue Jev evidence", started_at=START.isoformat(),
                        completed_at=NOW.isoformat())
        self.api = {"pulls/190": pr, "git/ref/heads/develop": dict(object=dict(sha=BASE)),
                    f'collaborators/{self.user["login"]}/permission': dict(user=deepcopy(self.user), permission="write"),
                    "actions/runs/13/attempts/2/jobs?per_page=100": dict(total_count=1, jobs=[self.job]),
                    f"actions/workflows/8/runs?event=workflow_dispatch&head_sha={BASE}&per_page=100&page=1":
                    dict(total_count=1, workflow_runs=[self.run])}
        self.gh.get.side_effect = lambda path: deepcopy(self.api[path])
        self.blobs = {BASE: "yamllint==1.38.0\n", HEAD: "yamllint==1.38.1\n"}
        monkeypatch.setattr(e.t, "fixed_manifest", lambda gh, path, commit, trees: self.blobs[commit])
        monkeypatch.setattr(e.ci, "merge_target", lambda *args: "d" * 40)
        monkeypatch.setattr(triage, "REPO", e.t.REPOSITORY)
        monkeypatch.setattr(triage, "DEVELOP", BASE)
        monkeypatch.setattr(e.ev.policy, "utcnow", lambda: START)
        self.record = triage.evidence(190, triage.PIP, self.blobs[BASE], self.blobs[HEAD], self.blobs[BASE])
        self.record["pr"] = deepcopy(self.row["triage"]["pr"])
        self.inventory = triage.snapshot(self.record)
        self.inventory["acquisition"].update(source="github_rest", started_at=START.isoformat())
        monkeypatch.setattr(e.t, "collect", lambda gh: deepcopy(self.inventory))
        answer = deepcopy(fixtures.ANSWER)
        answer["answers"]["review"].update(confidence=0.4, probabilities=dict(
            AUTO_APPROVE=0.6, HUMAN_REVIEW=0.4, UNCERTAIN=0.0))
        self.request = Mock(return_value=answer)
        monkeypatch.setattr(e.jev, "request_json", self.request)
        if version:
            self.workflows(pr, monkeypatch, version)
        if defer:
            return
        self.raw = e.issue(self.gh, self.row, self.profile, self.expected, ORIGIN, keys[0], "dummy-secret", lambda: START)
        self.body = json.loads(self.raw)["body"]
        self.ledger = e.Ledger(sqlite3.connect(":memory:"))
        self.ledger.initialize()
        # The job finished before the review, even though verification may run later.
        self.run["updated_at"] = self.job["completed_at"] = (START + timedelta(seconds=1)).isoformat()
        prepared = e.prepare(self.gh, self.row, self.raw, self.profile, self.expected, self.ledger,
                             lambda: START + timedelta(seconds=1))
        self.ledger.start(prepared, START + timedelta(seconds=1))
        self.receipt = e.bind(self.gh, self.row, self.raw, self.profile, self.expected, keys[1],
                              self.review if bot else None, ledger=self.ledger, clock=lambda: NOW)
        self.link = json.loads(self.receipt)["body"]
        self.archive = None

    def workflows(self, pr, monkeypatch, version):
        paths = [triage.ACTION, ".github/workflows/z.yaml"]
        pr["changed_files"] = 2
        self.record["pr"] = self.row["triage"]["pr"] = e.t.pr_identity(pr)
        self.files = self.record["files"] = [triage.file(path) for path in paths]
        texts = self.record["texts"] = {}
        for role, sha, tag in (("origin", triage.ORIGIN, "v1.0.0"), ("head", triage.HEAD, version)):
            text = triage.workflow(sha, version=tag)
            second = text[text.index("      - name:"):].replace("example/linter", "other/tool/sub")
            for path in paths:
                blob = text + second if path == paths[0] else text.split("  #")[0] + "\n"
                texts.setdefault(path, {})[role] = blob
                if role == "origin":
                    texts[path]["develop"] = blob
            for repo in ("example/linter", "other/tool"):
                self.inventory["action_tags"][repo + "@" + tag] = dict(sha=sha)
        monkeypatch.setattr(e.t, "fixed_manifest", lambda gh, path, commit, trees:
                            texts[path]["develop" if commit == BASE else "head"])
        self.gh.upstream.return_value.get.side_effect = lambda path: dict(
            tag_name=path.split("/")[-1], draft=False, prerelease=False, body="Untrusted release notes")

    def verify(self, now=NOW):
        result = e.verify(self.gh, self.row, self.profile, self.expected, self.raw, self.receipt, self.ledger, lambda: now, archive=self.archive)
        assert result["merge_authorized"] is False and result["status"] == "unknown"
        for name in ("jev", "review"):
            assert result[name]["authenticity"] == "unverified" and result[name]["status"] == "unknown"
        return result

    def reject(self):
        assert self.verify()["correspondence"] == "unknown"

    def resign(self):
        self.body.pop("evidence_id")
        self.body["evidence_id"] = e.digest(self.body)
        self.raw = e.seal("evaluation", self.body, self.keys[0])
        assert self.verify()["jev"]["structure"] != "valid"


@pytest.fixture
def flow(keys, monkeypatch):
    return Flow(keys, monkeypatch)


@pytest.mark.parametrize("bot", [True, False])
def test_round_trip(keys, monkeypatch, bot):
    flow = Flow(keys, monkeypatch, bot)
    assert flow.verify()["correspondence"] == flow.verify()["correspondence"] == "matched"
    assert flow.request.call_count == 1
    payload = flow.request.call_args.args[2]
    assert e.digest(dict(reversed(list(payload.items())))) == flow.body["input_sha256"]
    assert b"dummy-secret" not in flow.raw and b"Release notes" not in flow.raw
    assert flow.link["approval_executed"] is bot
    assert all(len(call.args) == 1 for call in flow.gh.get.call_args_list)


@pytest.mark.parametrize("field", ["repository", "repository_id", "number", "head_sha", "base_sha", "merge_sha",
                                   "develop_sha", "policy_sha256", "policy_version", "expected_code_sha"])
def test_target(flow, field):
    flow.body["target"][field] = "other"
    flow.resign()


@pytest.mark.parametrize("field", ["schema_version", "input_sha256", "code_sha", "config_sha256", "manifests",
                                   "profile_sha256", "requested_model", "questions_sha256", "precheck", "guardrails",
                                   "auto_candidate", "gates", "margin", "expires_at", "purpose", "workflow"])
def test_rebuild(flow, field):
    flow.body[field] = False
    flow.resign()


@pytest.mark.parametrize("field", list(ORIGIN))
def test_origin(flow, field):
    flow.body["origin"][field] = 90
    flow.resign()


@pytest.mark.parametrize("field,value", [("path", "other"), ("workflow_id", 9), ("run_attempt", 3),
                                         ("event", "pull_request"), ("status", "queued"), ("head_sha", HEAD),
                                         ("actor", {"id": 7}), ("repository", {"id": 123})])
def test_live_origin(flow, field, value):
    flow.run[field] = value
    flow.reject()


@pytest.mark.parametrize("field", ["threshold", "min_auto_probability", "min_auto_margin", "enabled", "dry_run"])
def test_unapproved_runtime(flow, field):
    value = not getattr(flow.expected, field) if field in ("enabled", "dry_run") else 0.1
    flow.expected = replace(flow.expected, **{field: value})
    flow.body["options"][field] = value
    flow.resign()


@pytest.mark.parametrize("field,value", [("state", "DISMISSED"), ("state", "CHANGES_REQUESTED"), ("id", 21),
                                         ("commit_id", BASE), ("submitted_at", START.isoformat()),
                                         ("user", dict(id=41898282, type="Bot", login="github-actions[bot]"))])
def test_review(flow, field, value):
    flow.review[field] = value
    flow.reject()


def test_signature(flow):
    flow.body["response"]["answers"]["review"]["confidence"] = 0.9
    flow.body.pop("evidence_id")
    flow.body["evidence_id"] = e.digest(flow.body)
    flow.raw = e.encode(dict(body=flow.body, signature=json.loads(flow.raw)["signature"]))
    assert flow.verify()["jev"]["structure"] == "invalid"


def test_binding_signature(flow):
    flow.receipt = e.seal("binding", flow.link, flow.keys[0])
    flow.reject()


def test_missing(flow):
    flow.raw = None
    result = flow.verify()
    assert result["jev"]["structure"] == "missing" and result["review"]["structure"] == "valid"


def test_missing_review(flow):
    flow.reviews.clear()
    result = flow.verify()
    assert result["review"]["structure"] == "missing" and result["jev"]["structure"] == "valid"


def test_precheck(flow):
    flow.files[0]["patch"] = ""
    flow.reject()


def test_changed_input(flow):
    flow.api["pulls/190"]["body"] = "changed"
    assert flow.verify()["jev"]["freshness"] == "changed"


def test_expiry(flow):
    result = flow.verify(START + e.TTL)
    assert result["jev"]["freshness"] == "expired" and result["correspondence"] == "unknown"


def test_reuse(flow):
    with pytest.raises(sqlite3.IntegrityError):
        flow.ledger.reserve(retry(flow), NOW)
    with pytest.raises(e.jev.ReviewError):
        flow.ledger.finalize(flow.body, flow.link, flow.keys[1])
    flow.ledger.revoke(flow.body["evidence_id"])
    flow.reject()


def test_shared_bot(flow):
    with pytest.raises(e.jev.ReviewError):
        replace(flow.profile, bot=(41898282, "github-actions[bot]")).approved()


def test_creation(keys, monkeypatch):
    flow = Flow(keys, monkeypatch, True)
    for creation in (None, dict(flow.review, id=123), dict(flow.review, state="PENDING")):
        with pytest.raises(e.jev.ReviewError):
            e.binding(flow.body, flow.link["review"], flow.profile, NOW, creation)


def test_failed(flow):
    flow.gh.get.side_effect = e.jev.AcquisitionError("dummy-secret")
    result = flow.verify()
    assert result["review"]["acquisition"] == "failed" and "dummy-secret" not in str(result)


@pytest.mark.parametrize("field,value", [("confidence", 0.39), ("choice", "HUMAN_REVIEW"),
                                         ("probabilities", {"AUTO_APPROVE": 1}),
                                         ("probabilities", {"AUTO_APPROVE": .5, "HUMAN_REVIEW": .5, "UNCERTAIN": 0})])
def test_choice(flow, field, value):
    flow.body["response"]["answers"]["review"][field] = value
    flow.resign()


@pytest.mark.parametrize("field,value", [("model", "jev-2.0.0"), ("model", None)])
def test_model(flow, field, value):
    flow.body["response"][field] = value
    flow.resign()


@pytest.mark.parametrize("raw", [b'{"body":0,"body":1}', b'{"status":"pass"}', b"x" * (e.LIMIT + 1)])
def test_external(flow, raw):
    flow.raw = raw
    flow.reject()


def test_permission(flow):
    flow.api["collaborators/jay34986/permission"]["permission"] = "read"
    flow.reject()


def test_pending(flow):
    ledger = e.Ledger(sqlite3.connect(":memory:"))
    ledger.initialize()
    ledger.reserve(flow.body, START)
    ledger.start(flow.body, START)
    flow.ledger = ledger
    flow.reject()
    with pytest.raises(sqlite3.IntegrityError):
        ledger.reserve(flow.body, START)


def test_review_link(flow):
    flow.link["review"]["review_id"] += 1
    flow.receipt = e.seal("binding", flow.link, flow.keys[1])
    flow.ledger.current = Mock()
    flow.reject()


def test_dry_run(flow):
    with pytest.raises(e.jev.ReviewError):
        e.binding(flow.body, flow.link["review"], flow.profile, NOW, flow.review)


def test_changed_attempt(flow):
    def pages(path):
        if path.endswith("/files"):
            return flow.files
        return flow.reviews

    flow.gh.pages.side_effect = pages
    flow.ledger.current = Mock(side_effect=lambda *_: flow.job.update(run_attempt=3))
    flow.reject()


def test_latest_base(flow):
    flow.api["git/ref/heads/develop"]["object"]["sha"] = MERGE
    assert flow.verify()["review"]["freshness"] == "changed"


def test_changed_blob(flow):
    flow.blobs[HEAD] += "\n"
    flow.reject()


def test_unverified_flags(flow):
    with pytest.raises(TypeError):
        e.verify(flow.gh, flow.row, flow.profile, flow.expected, flow.raw, flow.receipt, flow.ledger, trusted=True)


def test_review_link_permission(flow):
    flow.link["review"]["permission"] = "read"
    flow.receipt = e.seal("binding", flow.link, flow.keys[1])
    flow.ledger.current = Mock()
    flow.reject()


def test_shared_bot_alias(flow):
    with pytest.raises(e.jev.ReviewError):
        replace(flow.profile, bot=(41898282, "different[bot]")).approved()


def test_issue_precheck(flow):
    flow.files[0]["patch"] = ""
    flow.request.reset_mock()
    with pytest.raises(e.jev.ReviewError):
        e.issue(flow.gh, flow.row, flow.profile, flow.expected, ORIGIN, flow.keys[0], "dummy-secret", lambda: START)
    flow.request.assert_not_called()


@pytest.mark.parametrize("value", ["bad", "2030-01-01T00:00:00Z"])
def test_time(flow, value):
    flow.body["issued_at"] = value
    flow.resign()


def test_review_error_independent(flow):
    def pages(path):
        if path.endswith("/files"):
            return flow.files
        raise e.jev.AcquisitionError("dummy-secret")

    flow.gh.pages.side_effect = pages
    result = flow.verify()
    assert result["review"]["acquisition"] == "failed"
    assert result["jev"]["structure"] == "valid"
    assert result["correspondence"] == "unknown"


def test_runtime_mismatch(flow):
    flow.expected = replace(flow.expected, threshold=.8)
    assert "settings_mismatch" in flow.verify()["jev"]["uncertainty"]


def test_disabled_automation(keys, monkeypatch):
    flow = Flow(keys, monkeypatch, True)
    flow.expected = replace(flow.expected, enabled=False)
    flow.reject()


def dispatch_context(flow):
    flow.run["status"] = flow.job["status"] = "in_progress"
    flow.run["conclusion"] = flow.job["conclusion"] = None
    flow.api["actions/runs/13"] = flow.run
    return dict(GITHUB_SHA=BASE, GITHUB_REPOSITORY=e.t.REPOSITORY, GITHUB_REPOSITORY_ID=str(e.ci.REPO_ID),
                GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_REF="refs/heads/develop", DEFINITION_SHA=BASE,
                GITHUB_WORKFLOW_REF=f"{e.t.REPOSITORY}/{e.WORKFLOW}@refs/heads/develop", PR_NUMBER="190",
                GITHUB_RUN_ID="13", GITHUB_RUN_ATTEMPT="2")


def test_dispatch_contract(flow):
    doc = yaml.safe_load((e.t.ROOT / e.WORKFLOW).read_text())
    job = doc["jobs"]["issue"]
    assert set(doc[True]) == {"workflow_dispatch"}
    assert doc[True]["workflow_dispatch"]["inputs"]["pr_number"]["required"] is True
    assert doc["permissions"] == {} and job["permissions"] == dict(actions="read", contents="read", **{"pull-requests": "read"})
    assert job["if"] == ("github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/develop' && "
                         "vars.JEV_EVIDENCE_ENABLED == 'true'")
    assert job["name"] == flow.job["name"]
    checkout, issue = job["steps"]
    assert checkout["with"] == {"ref": "${{ github.sha }}", "persist-credentials": "false"}
    assert issue["env"]["DEFINITION_SHA"] == "${{ github.workflow_sha }}"
    assert issue["env"]["PR_NUMBER"] == "${{ inputs.pr_number }}"
    assert "python3 -B -m scripts.issue_jev" in issue["run"]
    env = dispatch_context(flow)
    raw = issue_jev.dispatch(flow.gh, env, flow.profile, flow.keys[0], "dummy-secret", lambda: START)
    assert e.open_signed(raw, "evaluation", flow.profile.evaluation_key) == flow.body
    flow.reject()
    for record in (flow.run, flow.job):
        record.update(status="completed", conclusion="success")
    flow.raw = raw
    assert flow.verify()["correspondence"] == "matched"


@pytest.mark.parametrize("key,value", [("DEFINITION_SHA", HEAD), ("GITHUB_SHA", HEAD),
                                       ("GITHUB_REF", "refs/heads/main"), ("GITHUB_WORKFLOW_REF", "other"),
                                       ("GITHUB_EVENT_NAME", "pull_request"), ("GITHUB_RUN_ATTEMPT", "1")])
def test_wrong_dispatch(flow, key, value):
    env = dispatch_context(flow)
    env[key] = value
    flow.request.reset_mock()
    with pytest.raises(e.jev.ReviewError):
        issue_jev.dispatch(flow.gh, env, flow.profile, flow.keys[0], "dummy-secret")
    flow.request.assert_not_called()


@pytest.mark.parametrize("case", ["patch", "minor", "major", "zero", "unknown", "extra", "partial",
                                  "duplicate", "successor", "stale", "incomplete", "external"])
def test_candidate_inventory(flow, case):
    before, after = {"minor": ("1.0.0", "1.1.0"), "major": ("1.0.0", "2.0.0"),
                     "zero": ("0.1.0", "0.1.1")}.get(case, ("1.0.0", "1.0.1"))
    name = "other" if case == "unknown" else "yamllint"
    old, new = f"{name}=={before}\n", f"{name}=={after}\n"
    current = old
    if case == "extra":
        new += "# non-version change\n"
    if case == "partial":
        current = new + "cfn-lint==1.0.0\n"
        old += "cfn-lint==1.0.0\n"
        new += "cfn-lint==1.0.1\n"
    flow.record["texts"][triage.PIP].update(origin=old, head=new, develop=current)
    flow.blobs.update({BASE: current, HEAD: new})
    if case in ("duplicate", "successor"):
        other = new if case == "duplicate" else "yamllint==1.0.2\n"
        flow.inventory["prs"].append(triage.evidence(191, triage.PIP, old, other, old))
    if case == "stale":
        flow.inventory["acquisition"]["started_at"] = (START - 2 * e.TTL).isoformat()
    if case == "incomplete":
        flow.inventory["errors"] = ["partial"]
    if case == "external":
        flow.inventory["acquisition"].update(source="fixture")
    flow.request.reset_mock()
    assert flow.row["candidate_status"] == "candidate"
    if case == "patch":
        assert e.issue(flow.gh, flow.row, flow.profile, flow.expected, ORIGIN, flow.keys[0], "dummy", lambda: START)
        flow.request.assert_called_once()
    else:
        with pytest.raises(e.jev.ReviewError, match="candidate_policy|inventory"):
            e.issue(flow.gh, flow.row, flow.profile, flow.expected, ORIGIN, flow.keys[0], "dummy", lambda: START)
        flow.request.assert_not_called()


def new_ledger(db=":memory:"):
    ledger = e.Ledger(sqlite3.connect(db))
    ledger.initialize()
    return ledger


def retry(flow, when=NOW):
    raw = e.issue(flow.gh, flow.row, flow.profile, flow.expected, dict(ORIGIN, run_id=99, run_number=99),
                  flow.keys[0], "dummy", lambda: when)
    return e.open_signed(raw, "evaluation", flow.profile.evaluation_key)


@pytest.mark.parametrize("reason", ["expired", "failed", "revoked"])
def test_safe_retry(flow, reason):
    ledger = new_ledger()
    ledger.reserve(flow.body, START)
    when = NOW
    if reason == "expired":
        when = START + e.TTL
        with pytest.raises(e.jev.ReviewError):
            ledger.start(flow.body, when)
    elif reason == "failed":
        ledger.start(flow.body, START)
        ledger.confirmed_failure(flow.body["evidence_id"])
    else:
        ledger.revoke(flow.body["evidence_id"])
    with pytest.raises((sqlite3.IntegrityError, e.jev.ReviewError)):
        ledger.reserve(flow.body, when)
    fresh = retry(flow, when)
    assert e.operation(fresh) == e.operation(flow.body) and fresh["evidence_id"] != flow.body["evidence_id"]
    ledger.reserve(fresh, when)
    ledger.start(fresh, when)
    with pytest.raises(e.jev.ReviewError):
        ledger.start(flow.body, when)
    assert ledger.pending(fresh, when) == when.timestamp()


@pytest.mark.parametrize("state", ["pending", "unknown", "revoked", "bound"])
def test_ambiguous_retry(flow, state):
    ledger = new_ledger()
    ledger.reserve(flow.body, START)
    ledger.start(flow.body, START)
    if state == "unknown":
        ledger.uncertain(flow.body["evidence_id"])
        with pytest.raises(e.jev.ReviewError):
            ledger.confirmed_failure(flow.body["evidence_id"])
    if state == "bound":
        ledger.finalize(flow.body, flow.link, flow.keys[1])
    if state in ("revoked", "bound"):
        ledger.revoke(flow.body["evidence_id"])
    when = START + e.TTL
    with pytest.raises(sqlite3.IntegrityError):
        ledger.reserve(retry(flow, when), when)
    with pytest.raises(e.jev.ReviewError):
        ledger.start(flow.body, NOW)


@pytest.mark.parametrize("case", ["none", "unused", "different", "revoked", "unknown", "twice", "ok"])
def test_reserved_binding(flow, case):
    ledger = new_ledger()
    body = retry(flow) if case == "different" else flow.body
    if case != "none":
        ledger.reserve(body, NOW if case == "different" else START)
        if case != "unused":
            ledger.start(body, NOW if case == "different" else START)
    if case == "revoked":
        ledger.revoke(body["evidence_id"])
    if case == "unknown":
        ledger.uncertain(body["evidence_id"])

    def bind():
        return e.bind(flow.gh, flow.row, flow.raw, flow.profile, flow.expected, flow.keys[1], ledger=ledger, clock=lambda: NOW)

    if case in ("twice", "ok"):
        assert bind() == flow.receipt
        if case == "ok":
            return
    with pytest.raises(e.jev.ReviewError, match="reservation"):
        bind()


def test_concurrent_reservation(flow, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    db = tmp_path / "ledger"
    new_ledger(db).db.close()
    barrier = Barrier(2)

    def reserve(body):
        ledger = e.Ledger(sqlite3.connect(db))
        barrier.wait(timeout=5)
        try:
            ledger.reserve(body, NOW)
            return True
        except sqlite3.IntegrityError:
            return False
        finally:
            ledger.db.close()

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(reserve, [flow.body, retry(flow)])) == [False, True]


def test_review_id_unique(flow):
    other = deepcopy(flow.body)
    other["target"]["number"] += 1
    other.pop("evidence_id")
    other["evidence_id"] = e.digest(other)
    flow.ledger.reserve(other, START)
    flow.ledger.start(other, START)
    link = dict(flow.link, evidence_id=other["evidence_id"], target=other["target"])
    with pytest.raises(sqlite3.IntegrityError):
        flow.ledger.finalize(other, link, flow.keys[1])


@pytest.mark.parametrize("case", ["other", "same", "failure", "running", "missing", "tampered",
                                  "other_attempt", "other_job", "other_repo", "other_base",
                                  "other_failure", "other_running"])
def test_newer_run(flow, case):
    item = dict(flow.run, id=23, run_number=22, display_title="PR #191", created_at=(START + timedelta(seconds=1)).isoformat())
    item["run_started_at"] = item["created_at"]
    item["updated_at"] = NOW.isoformat()
    job = dict(flow.job, run_id=23, id=24, started_at=item["created_at"], completed_at=NOW.isoformat())
    if case in ("failure", "other_failure"):
        item["conclusion"] = "failure"
    if case in ("running", "other_running"):
        item["status"] = "in_progress"
    inventory = next(v for k, v in flow.api.items() if k.startswith("actions/workflows/"))
    inventory.update(total_count=2, workflow_runs=[flow.run, item])
    flow.api["actions/runs/23/attempts/2/jobs?per_page=100"] = dict(total_count=1, jobs=[job])
    other = deepcopy(flow.body)
    if case not in ("same", "failure", "running", "missing"):
        other["target"].update(number=191, head_sha="f" * 40)
    other["origin"].update(run_id=23, run_number=22, job_id=24)
    if case == "other_attempt":
        other["origin"]["attempt"] = 1
    if case == "other_job":
        other["origin"]["job_id"] = 45
    if case == "other_repo":
        other["target"]["repository_id"] = 42
    if case == "other_base":
        other["target"]["base_sha"] = MERGE
    other.update(evaluated_at=item["created_at"], issued_at=item["created_at"],
                 expires_at=(START + timedelta(seconds=1) + e.TTL).isoformat())
    other.pop("evidence_id")
    other["evidence_id"] = e.digest(other)
    key = flow.keys[1] if case == "tampered" else flow.keys[0]
    raw = e.seal("evaluation", other, key)
    if case != "missing":
        flow.archive = lambda rid, attempt: {(23, 2): raw}[rid, attempt]
    assert flow.verify()["correspondence"] == ("matched" if case == "other" else "unknown")


def test_reservation_checked_before_collection(flow):
    ledger = new_ledger()
    flow.gh.get.reset_mock()
    with pytest.raises(e.jev.ReviewError, match="reservation"):
        e.bind(flow.gh, flow.row, flow.raw, flow.profile, flow.expected, flow.keys[1], ledger=ledger, clock=lambda: NOW)
    flow.gh.get.assert_not_called()


def test_rollback_on_signing_error(flow, tmp_path):
    ledger = new_ledger()
    ledger.reserve(flow.body, START)
    ledger.start(flow.body, START)
    with pytest.raises(e.jev.ReviewError):
        ledger.finalize(flow.body, flow.link, tmp_path / "missing")
    assert ledger.pending(flow.body, NOW) == START.timestamp()
    with pytest.raises(sqlite3.IntegrityError):
        ledger.reserve(retry(flow), NOW)


def test_missing_ledger(flow):
    flow.ledger = e.Ledger(sqlite3.connect(":memory:"))
    flow.reject()


def test_legacy_ledger_rejected():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE receipts (operation TEXT PRIMARY KEY)")
    with pytest.raises(e.jev.ReviewError):
        e.Ledger(db).initialize()


def test_read_only_audit(flow):
    flow.ledger.db.execute("PRAGMA query_only=ON")
    assert flow.verify()["correspondence"] == flow.verify()["correspondence"] == "matched"


def test_policy_after_evaluation(flow):
    flow.inventory["prs"].append(triage.evidence(191, triage.PIP, flow.blobs[BASE], flow.blobs[HEAD], flow.blobs[BASE]))
    flow.reject()


def test_body_cannot_supply_inventory(flow, monkeypatch):
    flow.row["inventory"] = deepcopy(flow.inventory)
    flow.row.update(origin="collector", complete=True, freshness="fresh", checks={"inventory": True})
    monkeypatch.setattr(e.t, "collect", Mock(side_effect=e.jev.AcquisitionError("offline")))
    with pytest.raises(e.jev.AcquisitionError):
        e.snapshot(flow.gh, flow.row)


def test_replay_used_id_after_failure(flow):
    ledger = new_ledger()
    ledger.reserve(flow.body, START)
    ledger.start(flow.body, START)
    ledger.confirmed_failure(flow.body["evidence_id"])
    with pytest.raises(sqlite3.IntegrityError):
        ledger.reserve(flow.body, NOW)


def test_expiry_during_binding(flow):
    ledger = new_ledger()
    ledger.reserve(flow.body, START)
    ledger.start(flow.body, START)
    times = iter([NOW, START + e.TTL])
    with pytest.raises(e.jev.ReviewError, match="chronology"):
        e.bind(flow.gh, flow.row, flow.raw, flow.profile, flow.expected, flow.keys[1],
               ledger=ledger, clock=lambda: next(times))


def test_reissue_after_unused_expiry(flow, monkeypatch):
    flow.ledger = new_ledger()
    flow.ledger.reserve(flow.body, START)
    later = START + e.TTL
    monkeypatch.setattr(e.ev.policy, "utcnow", lambda: later)
    flow.inventory["acquisition"]["started_at"] = later.isoformat()
    finish = later + timedelta(seconds=1)
    inventory = next(v for k, v in flow.api.items() if k.startswith("actions/workflows/"))
    flow.run = dict(flow.run, id=23, run_number=22, created_at=later.isoformat(),
                    run_started_at=later.isoformat(), updated_at=finish.isoformat())
    inventory["workflow_runs"].append(flow.run)
    inventory["total_count"] = 2
    job = dict(flow.job, id=24, run_id=23, started_at=later.isoformat(), completed_at=finish.isoformat())
    flow.api["actions/runs/23/attempts/2/jobs?per_page=100"] = dict(total_count=1, jobs=[job])
    origin = dict(ORIGIN, run_number=22, run_id=23, job_id=24)
    flow.raw = e.issue(flow.gh, flow.row, flow.profile, flow.expected, origin, flow.keys[0], "dummy", lambda: later)
    fresh = e.prepare(flow.gh, flow.row, flow.raw, flow.profile, flow.expected, flow.ledger, lambda: finish)
    flow.ledger.start(fresh, finish)
    flow.review.update(id=30, submitted_at=(later + timedelta(seconds=2)).isoformat())
    now = later + timedelta(seconds=3)
    flow.receipt = e.bind(flow.gh, flow.row, flow.raw, flow.profile, flow.expected, flow.keys[1],
                          ledger=flow.ledger, clock=lambda: now)
    assert flow.verify(now)["correspondence"] == "matched"


@pytest.mark.parametrize("version", ["v1.0.1", "v1.1.0", "v2.0.0"])
def test_workflow_roundtrip(keys, monkeypatch, version):
    flow = Flow(keys, monkeypatch, version=version)
    assert flow.verify()["correspondence"] == "matched"
    assert flow.request.call_count == 1
    payload = flow.request.call_args.args[2]
    state = payload["state"]
    assert state["target"] == flow.body["target"]
    assert state["target"]["policy_sha256"] == e.ev.policy.POLICY_V2
    assert len(state["dependencies"]) == 3
    assert state["dependencies"][-1]["version_source"] == "verified_pr_pair"
    assert state["dependencies"][-1]["after"]["version"] == version[1:]
    assert "other/tool/sub" in state["files"][0]["patch"]
    assert len(state["release_notes_and_advisories"]) == 4
    assert "untrusted" in payload["questions"]["review"]["instructions"]
    assert flow.body["input_sha256"] == e.digest(payload)
    flow.gh.upstream.return_value.get.side_effect = lambda path: dict(
        tag_name=path.split("/")[-1], draft=False, prerelease=False, body="Changed notes")
    flow.reject()


@pytest.mark.parametrize("fault", ["extra", "tag", "files", "release", "draft"])
def test_workflow_precheck(keys, monkeypatch, fault):
    flow = Flow(keys, monkeypatch, version="v2.0.0", defer=True)
    if fault == "extra":
        flow.record["texts"][triage.ACTION]["head"] += "env: {X: true}\n"
    elif fault == "tag":
        flow.inventory["action_tags"]["example/linter@v2.0.0"]["sha"] = triage.ORIGIN
    elif fault == "files":
        flow.files = flow.files[:1]
    else:
        flow.gh.upstream.return_value.get.side_effect = lambda path: dict(
            tag_name=path.split("/")[-1], draft=fault == "draft", prerelease=False,
            body="" if fault == "release" else "notes")
    with pytest.raises(e.jev.ReviewError):
        e.issue(flow.gh, flow.row, flow.profile, flow.expected, ORIGIN, keys[0], "dummy", lambda: START)
    flow.request.assert_not_called()


def test_workflow_contract_and_receipt(keys, monkeypatch):
    flow = Flow(keys, monkeypatch, bot=True, version="v1.1.0")
    assert flow.verify()["correspondence"] == "matched"
    receipt = flow.receipt
    for signature in ({}, {"signature": "modified"}):
        flow.receipt = e.encode(dict(body=flow.link, **signature))
        flow.reject()
    flow.receipt = receipt
    old = deepcopy(flow.request.call_args.args[2]["state"])
    del old["workflow_contract"]
    payload = e.jev.choice_payload(old)
    flow.body.update(input_sha256=e.digest(payload), questions_sha256=e.digest(payload["questions"]))
    flow.resign()
