"""Offline controls for #216. No fixture can authenticate itself."""

import hashlib
from copy import deepcopy
from dataclasses import asdict
from datetime import timedelta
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
    "acquisition", "structure", "authenticity", "freshness",
])
def test_contract(record, row, key):
    expected = ev.subject(row, record["develop_sha"], MERGE)
    ev.validate_record(record, expected, "trusted_ci", NOW)
    record[key] = {"schema_version": True, "number": True, "acquired_at": "2099-12-12T00:00:00Z",
                    "expires_at": TIME, "status": "pass", "authenticity": "verified"}.get(key, "unsupported")
    with pytest.raises(t.ReviewError):
        ev.validate_record(record, expected, "trusted_ci", NOW)


def run():
    repo = dict(id=ci.REPO_ID, full_name=t.REPOSITORY)
    pr = dict(number=1, base=dict(repo=repo, sha=BASE, ref="develop"), head=dict(repo=repo, sha=HEAD))
    return dict(id=123, workflow_id=ci.WORKFLOW_ID, path=ci.PATH, event="pull_request", head_sha=HEAD,
                pull_requests=[pr], repository=repo, head_repository=repo, check_suite_id=23, run_attempt=2,
                run_number=23, created_at=TIME, run_started_at=TIME, updated_at=TIME, **SUCCESS)


def jobs():
    result = []
    inventory = {**ci.JOBS, **ci.PR_ONLY}
    for i, name in enumerate([*inventory, *ci.OPTIONAL], 1):
        logical = inventory.get(name)
        needed = logical and logical != "publish" and name not in ci.PUSH_IMAGES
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
        f"actions/workflows/{ci.WORKFLOW_ID}/runs?event=pull_request&head_sha={HEAD}&per_page=100&page=1":
            dict(total_count=1, workflow_runs=[run()]),
        "actions/runs/123/attempts/2/jobs?per_page=100": dict(total_count=len(items), jobs=items),
        "check-suites/23": dict(id=23, repository=dict(id=ci.REPO_ID), head_sha=HEAD, app=APP, **SUCCESS),
    }
    for job in items:
        data[f'check-runs/{job["id"]}'] = dict(id=job["id"], name=job["name"], head_sha=HEAD, app=APP,
                                              check_suite={"id": 23}, status="completed", conclusion=job["conclusion"])
    analysis = dict(run(), id=124, workflow_id=ci.CODEQL_ID, path=ci.CODEQL_PATH, check_suite_id=24)
    data[f"actions/workflows/{ci.CODEQL_ID}/runs?event=pull_request&head_sha={HEAD}&per_page=100&page=1"] = dict(
        total_count=1, workflow_runs=[analysis])
    data["check-suites/24"] = dict(data["check-suites/23"], id=24)
    analyses = []
    for index, lang in enumerate(("actions", "python"), 50):
        name = f"Analyze ({lang})"
        url = f"check-runs/{index}"
        steps = [dict(name=n, **SUCCESS) for n in ("Checkout", "Initialize CodeQL", "Analyze and wait for SARIF processing")]
        analyses.append(dict(items[0], name=name, id=index, run_id=124, steps=steps, check_run_url=f"{ci.API}/{url}"))
        data[url] = dict(id=index, name=name, head_sha=HEAD, app=APP, check_suite={"id": 24}, **SUCCESS)
    data["actions/runs/124/attempts/2/jobs?per_page=100"] = dict(total_count=2, jobs=analyses)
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
    "legacy", "arm_attempt", "arm_run", "arm_failed", "failure", "cancelled", "timed_out", "skipped", "neutral", "missing", "attempt", "run", "pending", "surprise",
    "checkout", "readme", "lint", "gate", "changes", "partial_actions",
])
def test_jobs(change):
    items = jobs()
    changes, unit = items[:2]
    image = next(job for job in items if job["name"].startswith("merge_amd64 / "))
    arm = next((job for job in items if job["name"].startswith("merge_arm64 / ")), None)
    gate = next(job for job in items if job["name"] == "PR Validation Gate")
    if change in ("checkout", "readme", "lint"):
        unit["steps"].pop({"checkout": 1, "readme": 2, "lint": 3}[change])
    elif change == "legacy":
        items = [job for job in items if job is not arm]
    elif change == "arm_attempt":
        arm["run_attempt"] = 1
    elif change == "arm_run":
        arm["run_id"] = 124
    elif change == "arm_failed":
        arm["conclusion"] = "failure"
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
        next(j for j in items if j["name"] == "actions")["name"] = "actions / Actionlint"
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


@pytest.fixture
def receipt():
    answer = dict(type="choice", choice="AUTO_APPROVE", confidence=0.40,
                  probabilities=dict(AUTO_APPROVE=0.60, HUMAN_REVIEW=0.40, UNCERTAIN=0.0))
    return dict(review_id=1, workflow=".github/workflows/DependabotJevReview.yml", target=deepcopy(TARGET),
                config_sha256=hashlib.sha256((t.ROOT / "config/jev-review.json").read_bytes()).hexdigest(),
                code_sha=BASE, precheck=True, guardrails=True, auto_candidate=True,
                requested_model="jev-latest", options=asdict(approval.jev.ReviewOptions()),
                response=dict(model="observed-v1", answers=dict(review=answer)))


def match(receipt, options=approval.jev.ReviewOptions(), model="observed-v1"):
    return approval.match_jev(TARGET, reviews([owner()]), receipt, options=options, model=model)


@pytest.mark.parametrize("key", ["guardrails", "precheck", "auto_candidate", "confidence", "auto_probability",
                                 "code_sha", "config_sha256", "target", "workflow", "review_id", "requested_model"])
def test_jev(receipt, key):
    match(receipt)
    answer = receipt["response"]["answers"]["review"]
    if key == "confidence":
        answer["confidence"] = False
    elif key == "auto_probability":
        answer["probabilities"]["AUTO_APPROVE"] = False
    else:
        receipt[key] = False
    with pytest.raises(t.ReviewError):
        match(receipt)


@pytest.mark.parametrize("case", ["sum", "missing", "choice", "not_max", "model", "empty_model",
                                  "extra", "stale_base", "stale_head", "settings", "unknown", "switch"])
def test_choice_contract(receipt, case):
    answer = receipt["response"]["answers"]["review"]
    probabilities = answer["probabilities"]
    if case == "sum":
        probabilities["UNCERTAIN"] = 0.1
    elif case == "missing":
        del probabilities["UNCERTAIN"]
    elif case == "choice":
        answer["choice"] = "HUMAN_REVIEW"
    elif case == "not_max":
        probabilities.update(AUTO_APPROVE=0.35, HUMAN_REVIEW=0.05, UNCERTAIN=0.60)
    elif case == "extra":
        probabilities["OTHER"] = 0
    elif case in ("model", "empty_model"):
        receipt["response"]["model"] = "" if case == "empty_model" else "other"
    elif case.startswith("stale"):
        receipt["target"][case.split("_")[1] + "_sha"] = MERGE
    elif case == "settings":
        receipt["options"]["threshold"] = 0.3
    elif case == "switch":
        receipt["options"]["enabled"] = 0
    with pytest.raises(t.ReviewError):
        match(receipt, None if case == "unknown" else approval.jev.ReviewOptions())


@pytest.mark.parametrize("key", ["threshold", "min_auto_probability", "min_auto_margin"])
def test_applied_threshold(receipt, key):
    options = approval.jev.ReviewOptions(**{key: 0.9})
    receipt["options"] = asdict(options)
    with pytest.raises(t.ReviewError, match="thresholds"):
        match(receipt, options)


def test_nondefault_settings(receipt):
    options = approval.jev.ReviewOptions(threshold=0.35, min_auto_probability=0.58, min_auto_margin=0.19)
    receipt["options"] = asdict(options)
    answer = receipt["response"]["answers"]["review"]
    answer.update(confidence=0.38, probabilities=dict(AUTO_APPROVE=0.59, HUMAN_REVIEW=0.39, UNCERTAIN=0.02))
    match(receipt, options)
    with pytest.raises(t.ReviewError, match="settings"):
        match(receipt)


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
    gate = row["gates"]["vulnerability_delta"]
    assert gate["status"] == "unknown" and gate["authenticity"] == "unverified"
    assert "producer_receipts_required" in gate["uncertainty"]
    assert all(row["gates"][k]["status"] == "not_implemented"
               for k in ("revalidation", "execution_safety"))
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
    monkeypatch.setattr(ci, "inspect", lambda *args: {"started_at": TIME, "run_id": 123, "codeql": {"started_at": TIME}})
    ev.observe(gh, row, mp.fixtures.DEVELOP, NOW)
    for key in ev.KINDS:
        gate = row["gates"][key]
        assert gate["status"] == "unknown"
        assert ("pr_changed_or_unavailable" in gate["uncertainty"]) == (change in ("base", "merge"))
    assert ("reviews_or_permission_unverified" in row["gates"]["approval"]["uncertainty"]) == (change == "review_error")
    assert row["gates"]["trusted_ci"]["details"]["source_tree_match_sha"] == mp.fixtures.DEVELOP
    state = row["gates"]["trusted_ci"]
    assert state["acquisition"] == "collected" and state["structure"] == "valid"
    assert state["authenticity"] == "unverified"
    assert state["freshness"] == ("changed" if change in ("base", "merge") else "current")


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


def older(number=22):
    previous = run()
    earlier = (NOW - timedelta(minutes=10)).isoformat()
    previous.update(id=number, run_number=number, run_attempt=1, created_at=earlier,
                    run_started_at=earlier, updated_at=earlier)
    return previous


@pytest.mark.parametrize("case", ["success", "old_base", "failure", "cancelled", "running", "missing", "base",
                                  "tie", "conflicting_number", "partial_attempt", "overlap", "head", "missing_id"])
def test_latest_run(responses, case):
    page = next(iter(responses.values()))
    current = page["workflow_runs"][0]
    previous = older()
    page.update(total_count=2, workflow_runs=[current, previous])
    if case in ("success", "old_base"):
        if case == "old_base":
            previous["pull_requests"][0]["base"]["sha"] = MERGE
            page["workflow_runs"].reverse()
        assert inspect(responses)["run_id"] == 123
        return
    if case in ("failure", "cancelled"):
        current["conclusion"] = case
    elif case == "running":
        current["status"] = "in_progress"
    elif case == "base":
        current["pull_requests"][0]["base"]["sha"] = MERGE
    elif case == "head":
        current["head_sha"] = BASE
    elif case == "missing":
        current["pull_requests"] = []
    elif case == "missing_id":
        del current["check_suite_id"]
    elif case == "tie":
        previous["created_at"] = TIME
    elif case == "conflicting_number":
        previous["run_number"] = current["run_number"]
    elif case == "partial_attempt":
        responses["actions/runs/123/attempts/2/jobs?per_page=100"]["jobs"][0]["run_attempt"] = 1
    elif case == "overlap":
        previous.update(run_attempt=3, updated_at=TIME)
    with pytest.raises((t.ReviewError, KeyError)):
        inspect(responses)


@pytest.mark.parametrize("case", ["ok", "count", "duplicate", "limit", "truncated", "interrupted", "changed"])
def test_run_pages(responses, case):
    path = next(iter(responses))
    current = dict(run(), run_number=125)
    first = dict(total_count=101, workflow_runs=[older(i) for i in range(1, 101)])
    second = dict(total_count=101, workflow_runs=[current])
    if case == "count":
        # A new record makes the page internally consistent with the changed count.
        second["total_count"] = 102
        second["workflow_runs"].append(older(101))
    elif case == "duplicate":
        second["workflow_runs"] = [older(1)]
    elif case == "limit":
        first["total_count"] = 1000
    elif case == "truncated":
        first["workflow_runs"].pop()
    responses[path] = first
    responses[path[:-1] + "2"] = second
    reads = 0

    def get(key):
        nonlocal reads
        if key == path:
            reads += 1
            if case == "changed" and reads == 2:
                changed = deepcopy(first)
                changed["workflow_runs"][0]["run_attempt"] = 4
                return changed
        if key.endswith("page=2") and case == "interrupted":
            raise ev.AcquisitionError("page error")
        return responses[key]

    gh = Mock()
    gh.get.side_effect = get
    if case == "ok":
        assert ci.inspect(gh, TARGET, {PATH}, NOW)["run_number"] == 125
        assert reads == 2
    else:
        with pytest.raises(t.ReviewError):
            ci.inspect(gh, TARGET, {PATH}, NOW)


@pytest.mark.parametrize("error,acquisition,structure", [
    (ev.AcquisitionError("dummy-token"), "failed", "not_evaluated"),
    (ci.MissingEvidence("no_runs"), "collected", "missing"),
    (KeyError("field"), "incomplete", "missing"),
    (t.ReviewError("bad link"), "incomplete", "invalid"),
    (ci.ExpiredRun("old"), "incomplete", "not_evaluated"),
])
def test_stages(row, monkeypatch, error, acquisition, structure):
    monkeypatch.setattr(ev, "current", lambda *args: MERGE)
    monkeypatch.setattr(ci, "inspect", Mock(side_effect=error))
    monkeypatch.setattr(approval, "inspect", lambda *args: {"review": "current_head"})
    ev.observe(Mock(), row, mp.fixtures.DEVELOP, NOW)
    gate = row["gates"]["trusted_ci"]
    assert (gate["acquisition"], gate["structure"]) == (acquisition, structure)
    expected = "current" if acquisition == "collected" else "unverified"
    assert gate["freshness"] == ("expired" if isinstance(error, ci.ExpiredRun) else expected)
    assert "dummy-token" not in str(gate)
    owner_gate = row["gates"]["approval"]
    assert owner_gate["structure"] == "valid" and owner_gate["authenticity"] == "unverified"
    assert owner_gate["jev"]["acquisition"] == "unavailable"
    assert gate["status"] == owner_gate["status"] == "unknown"


def test_expired_observation(row, monkeypatch):
    monkeypatch.setattr(ev, "current", lambda *args: MERGE)
    monkeypatch.setattr(ci, "inspect", lambda *args: dict(run_id=123, started_at=TIME, codeql=dict(started_at=TIME)))
    gh = Mock()
    gh.get.side_effect = ev.AcquisitionError("archive")
    gh.pages.return_value = []
    ev.observe(gh, row, mp.fixtures.DEVELOP, NOW - timedelta(seconds=600))
    gate = row["gates"]["trusted_ci"]
    assert gate["freshness"] == "expired" and gate["status"] == "unknown"
    assert gate["details"]["archive_observation"]["acquisition"] == "failed"
    assert row["gates"]["approval"]["structure"] == "missing"


def test_excluded(row, monkeypatch):
    row["candidate_status"] = "human_review"
    monkeypatch.setattr(ev.policy, "collect", lambda: dict(prs=[row], complete=True))
    assert ev.collect()["complete"]
    for kind in ev.KINDS:
        assert set(row["gates"][kind].values()) == {"not_evaluated"}


def test_missing_runs(responses):
    next(iter(responses.values())).update(total_count=0, workflow_runs=[])
    with pytest.raises(ci.MissingEvidence):
        inspect(responses)


def test_uncertain_dominates_despite_thresholds(receipt):
    options = approval.jev.ReviewOptions(min_auto_probability=0.3)
    receipt["options"] = asdict(options)
    answer = receipt["response"]["answers"]["review"]
    answer["probabilities"].update(AUTO_APPROVE=0.35, HUMAN_REVIEW=0.05, UNCERTAIN=0.60)
    with pytest.raises(t.ReviewError, match="Invalid Jev Choice"):
        match(receipt, options)


def test_jev_missing_runtime_model(receipt):
    with pytest.raises(t.ReviewError, match="unconfirmed_settings"):
        match(receipt, model=None)


def test_jev_rejects_nonauto_choice(receipt):
    options = approval.jev.ReviewOptions(min_auto_probability=0.3)
    receipt["options"] = asdict(options)
    answer = receipt["response"]["answers"]["review"]
    answer["choice"] = "UNCERTAIN"
    answer["probabilities"].update(AUTO_APPROVE=0.35, HUMAN_REVIEW=0.05, UNCERTAIN=0.60)
    with pytest.raises(t.ReviewError, match="thresholds"):
        match(receipt, options)


@pytest.mark.parametrize("name", ci.PR_ONLY)
@pytest.mark.parametrize("result", ["missing", "failure", "skipped"])
def test_required_integrated_jobs(name, result):
    items = jobs()
    job = next(j for j in items if j["name"] == name)
    if result == "missing":
        items.remove(job)
    else:
        job["conclusion"] = result
    with pytest.raises(t.ReviewError):
        ci.verify_jobs(items, TARGET, run(), {PATH})


def test_codeql_inventory(responses):
    page = responses["actions/runs/124/attempts/2/jobs?per_page=100"]
    page["jobs"].pop()
    page["total_count"] = 1
    with pytest.raises(t.ReviewError, match="codeql_inventory"):
        inspect(responses)


def test_workflow_blobs(responses, monkeypatch):
    f = mp.fixtures
    gh = Mock()
    gh.get.side_effect = responses.__getitem__
    old, new = f.workflow(f.ORIGIN), f.workflow(f.HEAD, version="v2.0.0")
    tags = {"v1.0.0": f.ORIGIN, "v2.0.0": f.HEAD}
    monkeypatch.setattr(t, "resolve_tag", lambda gh, repo, tag: tags[tag])

    def check(proposed):
        for commit, text in [(BASE, old), (HEAD, proposed)]:
            entry = responses[f"git/trees/{commit}?recursive=1"]["tree"][0]
            blob = f"blob {len(text)}\0{text}".encode()
            entry.update(path=f.ACTION, sha=hashlib.sha1(blob, usedforsecurity=False).hexdigest())
        gh.content.side_effect = lambda path, commit: old if commit == BASE else proposed
        return ci.merge_target(gh, dict(TARGET, candidate_status="candidate"), {f.ACTION})

    assert check(new) == HEAD
    with pytest.raises(t.ReviewError, match="workflow_versions"):
        check(new + "permissions: write-all\n")
    tags["v2.0.0"] = f.ORIGIN
    with pytest.raises(t.ReviewError, match="workflow_versions"):
        check(new)
    gh.content.side_effect = lambda path, commit: old
    with pytest.raises(t.ReviewError, match="blob SHA"):
        ci.merge_target(gh, TARGET, {f.ACTION})


def test_workflow_jobs():
    items = [job for job in jobs() if job["name"] not in ci.OPTIONAL]
    for logical, children in ci.OPTIONAL.items():
        for name in sorted(children):
            steps = ci.steps_for(logical, MERGE, push_job=name if logical == "actions" else None)
            items.append(dict(items[0], id=100 + len(items), name=name,
                              steps=[dict(name=step, **SUCCESS) for step in steps]))
    paths = {mp.fixtures.ACTION}
    assert ci.verify_jobs(items, TARGET, run(), paths)
    with pytest.raises(t.ReviewError, match="job_inventory"):
        ci.verify_jobs(items[:-1], TARGET, run(), paths)
    items[-1]["conclusion"] = "skipped"
    with pytest.raises(t.ReviewError, match="job_result"):
        ci.verify_jobs(items, TARGET, run(), paths)


def test_old_policy(record, row):
    expected = ev.subject(row, record["develop_sha"], MERGE)
    record.update(policy_schema_version=1, policy_version="1",
                  policy_sha256="4c727465a74cc83adc81bd3b3417e2c7a21c0b48d31ab00f1627cf297dcf3692")
    with pytest.raises(t.ReviewError, match="identity"):
        ev.validate_record(record, expected, "trusted_ci", NOW)
