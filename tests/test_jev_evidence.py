"""Offline full receipt flow using ephemeral Ed25519 keys, never repository credentials."""

import json
import sqlite3
import subprocess
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest
import test_jev_review as fixtures
from scripts import jev_evidence as e

START = datetime(2026, 12, 12, tzinfo=timezone.utc)
NOW = START + timedelta(seconds=5)
BASE, HEAD, MERGE = fixtures.BASE, fixtures.SHA, "c" * 40
ORIGIN = dict(workflow_id=8, run_number=12, run_id=13, attempt=2, job_id=14, actor_id=15, event="workflow_dispatch")


@pytest.fixture(scope="module")
def keys(tmp_path_factory):
    folder = tmp_path_factory.mktemp("signing")
    paths = [folder / name for name in ("evaluation", "binding")]
    for path in paths:
        subprocess.run(["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(path)], check=True)
    return paths


class Flow:
    def __init__(self, keys, monkeypatch, bot=False):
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
        self.job = dict(common, id=14, run_id=13, name="Dependabot Jev Review", started_at=START.isoformat(),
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
        answer = deepcopy(fixtures.ANSWER)
        answer["answers"]["review"].update(confidence=0.4, probabilities=dict(
            AUTO_APPROVE=0.6, HUMAN_REVIEW=0.4, UNCERTAIN=0.0))
        self.request = Mock(return_value=answer)
        monkeypatch.setattr(e.jev, "request_json", self.request)
        self.raw = e.issue(self.gh, self.row, self.profile, self.expected, ORIGIN, keys[0], "dummy-secret", lambda: START)
        self.body = json.loads(self.raw)["body"]
        self.ledger = e.Ledger(sqlite3.connect(":memory:"))
        self.ledger.initialize()
        self.ledger.reserve(self.body)
        self.receipt = e.bind(self.gh, self.row, self.raw, self.profile, self.expected, keys[1], NOW, self.review if bot else None)
        self.link = json.loads(self.receipt)["body"]
        self.ledger.finish(self.link)

    def verify(self, now=NOW):
        result = e.verify(self.gh, self.row, self.profile, self.expected, self.raw, self.receipt, self.ledger, lambda: now)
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
        flow.ledger.reserve(dict(flow.body, evidence_id="replacement"))
    with pytest.raises(e.jev.ReviewError):
        flow.ledger.finish(flow.link)
    flow.ledger.revoke(flow.body["evidence_id"])
    flow.reject()


def test_shared_bot(flow):
    with pytest.raises(e.jev.ReviewError):
        replace(flow.profile, bot=(41898282, "github-actions[bot]")).approved()


def test_creation(keys, monkeypatch):
    flow = Flow(keys, monkeypatch, True)
    for creation in (None, dict(flow.review, id=123), dict(flow.review, state="PENDING")):
        with pytest.raises(e.jev.ReviewError):
            e.bind(flow.gh, flow.row, flow.raw, flow.profile, flow.expected, keys[1], NOW, creation)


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
    ledger.reserve(flow.body)
    flow.ledger = ledger
    flow.reject()
    with pytest.raises(sqlite3.IntegrityError):
        ledger.reserve(flow.body)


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
