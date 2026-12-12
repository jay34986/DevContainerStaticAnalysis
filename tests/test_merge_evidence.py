"""Offline controls for #216. No fixture can authenticate itself."""

import hashlib
from unittest.mock import Mock

import pytest
import test_merge_policy as mp
from scripts import approval_evidence as approval, merge_evidence as ev, trusted_ci as ci

t = ev.t
NOW = mp.NOW
TIME = NOW.isoformat()
BASE, HEAD, MERGE = ("a" * 40, "b" * 40, "c" * 40)
PATH = ".devcontainer/package.json"
TARGET = dict(number=1, head_sha=HEAD, base_sha=BASE, merge_sha=MERGE, develop_sha=BASE)
APP = dict(id=ci.APP_ID, slug="github-actions")
SUCCESS = dict(status="completed", conclusion="success")


@pytest.fixture
def row(monkeypatch):
    monkeypatch.setattr(mp.fixtures, "REPO", t.REPOSITORY)
    monkeypatch.setattr(ev.policy, "utcnow", lambda: NOW)
    return mp.decision(mp.fixtures.npm(1))


@pytest.fixture
def record(row):
    gh = Mock()
    gh.get.side_effect = t.ReviewError("unavailable")
    ev.observe(gh, row, row["triage"]["pr"]["base"]["sha"], NOW)
    r = row["gates"]["trusted_ci"]
    r["merge_sha"] = MERGE
    return r


@pytest.mark.parametrize("key", [
    "schema_version", "kind", "repository", "repository_id", "number", "base_sha", "head_sha", "merge_sha",
    "develop_sha", "policy_schema_version", "policy_version", "policy_sha256", "expected_code_sha", "trusted_code_sha",
    "source", "method", "verifier", "acquired_at", "verified_at", "expires_at", "details", "status", "uncertainty",
])
def test_contract(record, row, key):
    expected = ev.subject(row, record["develop_sha"], MERGE)
    ev.validate_record(record, expected, "trusted_ci", NOW)
    record[key] = {"schema_version": True, "number": True, "acquired_at": "2099-12-12T00:00:00Z",
                    "expires_at": TIME, "status": "pass"}.get(key, "invalid")
    with pytest.raises(t.ReviewError):
        ev.validate_record(record, expected, "trusted_ci", NOW)


def run():
    repo = dict(id=ci.REPO_ID, full_name=t.REPOSITORY)
    pr = dict(number=1, base=dict(repo=repo, sha=BASE, ref="develop"), head=dict(repo=repo, sha=HEAD))
    return dict(id=123, workflow_id=ci.WORKFLOW_ID, path=ci.PATH, event="pull_request", head_sha=HEAD,
                pull_requests=[pr], repository=repo, head_repository=repo, check_suite_id=23, run_attempt=2,
                run_started_at=TIME, updated_at=TIME, **SUCCESS)


def jobs():
    result = []
    for i, name in enumerate([*ci.JOBS, *ci.OPTIONAL], 1):
        logical = ci.JOBS.get(name)
        needed = logical and logical != "publish"
        steps = ci.steps_for(logical, MERGE) if needed else []
        result.append(dict(id=i, name=name, status="completed", conclusion="success" if needed else "skipped",
                           run_attempt=2, run_id=123, head_sha=HEAD, started_at=TIME, completed_at=TIME,
                           steps=[dict(name=step, **SUCCESS) for step in steps],
                           check_run_url=f"{ci.API}/check-runs/{i}"))
    return result


@pytest.fixture
def responses(monkeypatch):
    monkeypatch.setattr(ci, "local_files", lambda base: None)
    items = jobs()
    data = {
        f"actions/workflows/{ci.WORKFLOW_ID}/runs?event=pull_request&head_sha={HEAD}&per_page=100":
            dict(total_count=1, workflow_runs=[run()]),
        "actions/runs/123/attempts/2/jobs?per_page=100": dict(total_count=len(items), jobs=items),
        "check-suites/23": dict(id=23, repository=dict(id=ci.REPO_ID), head_sha=HEAD, app=APP, **SUCCESS),
    }
    for job in items:
        data[f'check-runs/{job["id"]}'] = dict(id=job["id"], name=job["name"], head_sha=HEAD, app=APP,
                                              check_suite={"id": 23}, status="completed", conclusion=job["conclusion"])
    for commit in (BASE, HEAD, MERGE):
        tree = BASE if commit == BASE else HEAD
        data[f"git/commits/{commit}"] = dict(sha=commit, parents=[dict(sha=BASE), dict(sha=HEAD)], tree=dict(sha=tree))
        data[f"git/trees/{tree}?recursive=1"] = dict(sha=tree, truncated=False,
                                                     tree=[dict(path=PATH, sha=tree, type="blob", mode="100644")])
    return data


def inspect(data):
    gh = Mock()
    gh.get.side_effect = data.__getitem__
    return ci.inspect(gh, TARGET, {PATH}, NOW)


def test_links(responses):
    info = inspect(responses)
    assert info["checkout_sha"] == MERGE and info["run_head_sha"] == HEAD and info["attempt"] == 2
    responses["git/commits/" + MERGE]["parents"].reverse()
    with pytest.raises(t.ReviewError):
        inspect(responses)


@pytest.mark.parametrize("key,value", [
    ("workflow_id", 2), ("path", "other"), ("event", "push"), ("event", "workflow_dispatch"),
    ("head_sha", BASE), ("pull_requests", []), ("conclusion", "failure"), ("status", "in_progress"),
    ("repository", {"id": 2}), ("updated_at", "2099-01-01T00:00:00Z"),
])
def test_spoof(responses, key, value):
    first = next(iter(responses.values()))["workflow_runs"][0]
    first.update({key: value}, display_title="PR Validation Gate")
    with pytest.raises(t.ReviewError):
        inspect(responses)


@pytest.mark.parametrize("key,value", [
    ("app", {"id": 8}), ("check_suite", {"id": 8}), ("id", 2), ("head_sha", BASE), ("conclusion", "failure"),
])
def test_check(responses, key, value):
    responses["check-runs/1"][key] = value
    with pytest.raises(t.ReviewError):
        inspect(responses)


@pytest.mark.parametrize("change", ["multiple", "base", "number", "partial", "missing", "rerun"])
def test_ambiguous(responses, change):
    runs = next(iter(responses.values()))
    first = runs["workflow_runs"][0]
    if change == "multiple":
        runs.update(total_count=2, workflow_runs=[first, dict(first, conclusion="failure")])
    elif change == "base":
        first["pull_requests"][0]["base"]["sha"] = MERGE
    elif change == "number":
        first["pull_requests"][0]["number"] = 2
    elif change == "partial":
        responses["actions/runs/123/attempts/2/jobs?per_page=100"]["jobs"].pop()
    elif change == "missing":
        del responses["check-runs/1"]
    else:
        first["run_attempt"] = 3
    with pytest.raises((t.ReviewError, KeyError)):
        inspect(responses)


@pytest.mark.parametrize("change", [
    "failure", "cancelled", "timed_out", "skipped", "neutral", "missing", "attempt", "run", "pending", "surprise",
    "checkout", "readme", "lint", "gate", "changes", "partial_actions",
])
def test_jobs(change):
    items = jobs()
    changes, unit, image, _, gate = items[:5]
    if change in ("checkout", "readme", "lint"):
        unit["steps"].pop({"checkout": 1, "readme": 2, "lint": 3}[change])
    elif change == "missing":
        items.remove(image)
    elif change == "attempt":
        image["run_attempt"] = 1
    elif change == "run":
        image["run_id"] = 124
    elif change == "pending":
        image["status"] = "queued"
    elif change == "surprise":
        items[-1]["conclusion"] = "success"
    elif change == "partial_actions":
        items[6]["name"] = "actions / Actionlint"
    elif change in ("changes", "gate"):
        (changes if change == "changes" else gate)["conclusion"] = "failure"
    else:
        image["conclusion"] = change
    with pytest.raises(t.ReviewError):
        ci.verify_jobs(items, TARGET, run(), {PATH})


@pytest.mark.parametrize("path", [ci.PATH, "scripts/ci_pytest.py", "config/merge-policy.json",
                                  "tests/test_ci_gate.py", "scripts/generate_readme.py", "scripts/merge_evidence.py",
                                  "config/.markdownlint.yml", ".github/workflows/JevReviewTests.yml"])
def test_protected(path):
    blob = dict(mode="100644", type="blob", sha=BASE)
    base = {PATH: blob, path: blob}
    head = {k: dict(blob, sha=HEAD) for k in base}
    with pytest.raises(t.ReviewError):
        ci.verify_trees(base, head, head, {PATH})


@pytest.mark.parametrize("mode", ["120000", "160000", "100755"])
def test_mode(mode):
    base = {PATH: dict(type="blob", mode="100644", sha=BASE)}
    head = {PATH: dict(type="blob", mode=mode, sha=HEAD)}
    with pytest.raises(t.ReviewError):
        ci.verify_trees(base, head, head, {PATH})


def test_shadow(tmp_path, monkeypatch):
    monkeypatch.setattr(t, "ROOT", tmp_path)
    folder = tmp_path / "scripts"
    folder.mkdir()
    (folder / "yaml.py").write_text("shadow")
    with pytest.raises(t.ReviewError, match="local_inventory"):
        ci.local_files({})
    with pytest.raises(t.ReviewError, match="local_blob"):
        ci.local_files({"scripts/yaml.py": dict(type="blob", mode="100644", sha=BASE)})


def owner(**changes):
    return dict(dict(id=1, user=dict(id=approval.OWNER, type="User", login="jay34986"), submitted_at=TIME,
                     state="APPROVED", commit_id=HEAD, pull_request_url=f"{ci.API}/pulls/1"), **changes)


def reviews(items, permission="admin"):
    gh = Mock()
    gh.pages.return_value = items
    gh.get.return_value = dict(user={"id": approval.OWNER}, permission=permission)
    return approval.inspect(gh, TARGET, NOW)


@pytest.mark.parametrize("state", ["DISMISSED", "COMMENTED", "PENDING", "CHANGES_REQUESTED"])
def test_superseded(state):
    assert reviews([owner(submitted_at="2026-12-10T00:00:00Z"), owner(id=2, state=state)])["review"] == state.lower()


def test_reviews():
    assert reviews([])["review"] == "missing"
    assert reviews([owner(commit_id=BASE)])["review"] == "stale"
    assert reviews([owner()], "read")["review"] == "insufficient_permission"
    assert reviews([owner(user={"id": 5, "type": "Bot"})])["review"] == "owner_missing"
    with pytest.raises(t.ReviewError):
        reviews([owner(pull_request_url=f"{ci.API}/pulls/2")])


@pytest.mark.parametrize("key", ["guardrails", "precheck", "auto_candidate", "confidence", "auto_probability",
                                 "code_sha", "config_sha256", "target", "workflow", "review_id"])
def test_jev(key):
    receipt = dict(review_id=1, workflow=".github/workflows/DependabotJevReview.yml", target=TARGET,
                   config_sha256=hashlib.sha256((t.ROOT / "config/jev-review.json").read_bytes()).hexdigest(),
                   code_sha=BASE, precheck=True, guardrails=True, auto_candidate=True, decision="AUTO_APPROVE",
                   confidence=0.40, auto_probability=0.60, human_probability=0.40)
    review = reviews([owner()])
    approval.match_jev(TARGET, review, receipt)
    receipt[key] = False
    with pytest.raises(t.ReviewError):
        approval.match_jev(TARGET, review, receipt)


@pytest.mark.parametrize("key", ["attempt", "run_id", "id", "job_id", "merge_sha", "digest", "expired", "duplicate"])
def test_artifact(responses, key):
    info = inspect(responses)
    item = dict(name="devcontainer-security", id=77, expired=False, created_at=TIME, expires_at="2027-01-01T00:00:00Z",
                digest="sha256:" + hashlib.sha256(b"test").hexdigest(),
                workflow_run=dict(id=123, repository_id=ci.REPO_ID, head_sha=HEAD))
    meta = ci.artifact_metadata([item], info, NOW)
    binding = dict(meta, attempt=2, job_id=3, merge_sha=MERGE)
    ci.match_archive(meta, binding, b"test", info)
    assert meta["trusted"] is False
    with pytest.raises(t.ReviewError):
        if key == "expired":
            ci.artifact_metadata([dict(item, expired=True)], info, NOW)
        elif key == "duplicate":
            ci.artifact_metadata([item, item], info, NOW)
        else:
            ci.match_archive(meta, dict(binding, **{key: None}), b"test", info)


@pytest.mark.parametrize("key", ["enforcement", "bypass", "checks", "strict", "independent_review", "available",
                                 "read_only_verifier", "isolated"])
def test_controls(key):
    controls = dict(enforcement="active", bypass=[], checks={"PR Validation Gate": ci.APP_ID}, strict=True,
                    independent_review=True, available=True, read_only_verifier=True, isolated=True, pull_request=True,
                    dismiss_stale=True, no_force=True, no_delete=True)
    ci.protection_model(controls)
    controls[key] = None
    with pytest.raises(t.ReviewError):
        ci.protection_model(controls)


def test_never_authorize(row, monkeypatch, capsys):
    result = dict(prs=[row], develop_sha=row["triage"]["pr"]["base"]["sha"], complete=True, merge_authorized=False,
                  acquisition=dict(started_at=TIME))
    monkeypatch.setattr(ev.policy, "collect", lambda: result)
    gh = Mock(spec=t.ReadOnlyGitHub)
    monkeypatch.setattr(t, "ReadOnlyGitHub", lambda *a, **kw: gh)
    monkeypatch.setenv("GH_TOKEN", "dummy-private")
    gh.get.side_effect = t.ReviewError("dummy-private")
    assert ev.main() == 0
    assert "dummy-private" not in capsys.readouterr().out
    assert row["gates"]["approval"]["status"] == row["gates"]["trusted_ci"]["status"] == "unknown"
    assert all(row["gates"][k]["status"] == "not_implemented"
               for k in ("revalidation", "execution_safety", "vulnerability_delta"))
    for gate in row["gates"].values():
        gate["status"] = "pass"
    assert not row["merge_authorized"] and not result["merge_authorized"]


def test_historical():
    assert ci.historical_jobs(jobs(), 123)["status"] == "unverified"
    with pytest.raises(t.ReviewError):
        ci.historical_jobs(jobs(), 124)


@pytest.mark.parametrize("change", ["none", "merge", "base", "review_error"])
def test_observe(row, monkeypatch, change):
    raw = mp.fixtures.raw_pr()
    raw["base"]["sha"] = mp.fixtures.DEVELOP
    for side in ("head", "base"):
        raw[side]["repo"]["id"] = ci.REPO_ID
    raw["merge_commit_sha"] = MERGE
    gh = Mock(spec=t.ReadOnlyGitHub)
    gh.get.side_effect = [raw, {"object": {"sha": mp.fixtures.DEVELOP}}, {"artifacts": [], "total_count": 0},
                          dict(raw, merge_commit_sha=HEAD if change == "merge" else MERGE),
                          {"object": {"sha": BASE if change == "base" else mp.fixtures.DEVELOP}}]
    gh.pages.return_value = []
    if change == "review_error":
        gh.pages.side_effect = t.ReviewError("pagination interrupted")
    monkeypatch.setattr(ci, "inspect", lambda *args: {"started_at": TIME, "run_id": 123})
    ev.observe(gh, row, mp.fixtures.DEVELOP, NOW)
    for key in ev.KINDS:
        gate = row["gates"][key]
        assert gate["status"] == "unknown"
        assert ("pr_changed_or_unavailable" in gate["uncertainty"]) == (change in ("base", "merge"))
    assert ("reviews_or_permission_unverified" in row["gates"]["approval"]["uncertainty"]) == (change == "review_error")
    assert row["gates"]["trusted_ci"]["details"]["source_tree_match_sha"] == mp.fixtures.DEVELOP


def test_checkout_step(tmp_path):
    import os
    import subprocess

    import yaml

    for name in ("PRValidation", "DockerImageScan", "DockerfileLint", "JevReviewTests"):
        jobs = yaml.safe_load((t.ROOT / ".github/workflows" / (name + ".yml")).read_text())["jobs"]
        step = next(iter(jobs.values()))["steps"][1]
        assert step["name"] == "Verify checkout ${{ github.sha }}"
        for value in (HEAD, BASE):
            result = subprocess.run(["bash", "-ec", 'git() { echo "$ACTUAL"; }\n' + step["run"]],
                                    cwd=tmp_path, env=dict(os.environ, ACTUAL=HEAD, GITHUB_SHA=value))
            assert (result.returncode == 0) == (value == HEAD)
