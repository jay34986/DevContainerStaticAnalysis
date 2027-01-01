"""Offline dispatch checks using real Git objects and a fixture API."""

import json
import os
from pathlib import Path
import subprocess

import pytest

from scripts import native_image, native_reports, pinned_delta as pin
from test_delta_evidence import BASE_FILE, UPDATED
from test_native import workflow


@pytest.mark.parametrize("pr,merge", [("", "a"*40), ("01", "a"*40), ("1;id", "a"*40), ("0", "a"*40),
                                      ("1", ""), ("1", "a"*39), ("1", "0"*40), ("1", "g"*40)])
def test_request(pr, merge):
    with pytest.raises(ValueError):
        pin.request(dict(PR_NUMBER=pr, EXPECTED_MERGE_SHA=merge))


@pytest.fixture
def target(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    def git(*args):
        return native_image.run("git", *args)

    for folder in ("control", "source"):
        (tmp_path / folder).mkdir()
        monkeypatch.chdir(tmp_path / folder)
        git("init", "-q")
        git("config", "user.name", "fixture")
        git("config", "user.email", "fixture@example.invalid")
        git("commit", "--allow-empty", "-qm", folder)
        if folder == "control":
            control = git("rev-parse", "HEAD")
    path = native_image.DOCKERFILE
    path.parent.mkdir()
    path.write_bytes(BASE_FILE)
    git("add", ".")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    path.write_bytes(UPDATED)
    git("commit", "-qam", "update")
    head = git("rev-parse", "HEAD")
    tree = git("rev-parse", "HEAD^{tree}")
    merge = git("commit-tree", tree, "-p", base, "-p", head, "-m", "merge")
    git("update-ref", "HEAD", merge)
    repo = dict(full_name=pin.REPOSITORY, id=971908696)
    pr = dict(number=265, state="open", merged=False, draft=False, merged_at=None, merge_commit_sha=merge,
              user=dict(login="dependabot[bot]", id=49699333),
              base=dict(repo=repo.copy(), ref="develop", sha=base),
              head=dict(repo=repo.copy(), ref="dependabot/docker/dot-devcontainer/develop/amazonlinux", sha=head))
    api = {"pulls/265": pr}
    for name, commit in [("heads/develop", base), ("pull/265/merge", merge), (pin.BRANCH[5:], control)]:
        api["git/ref/" + name] = dict(ref="refs/" + name, object=dict(type="commit", sha=commit))
    env = dict(GITHUB_SHA=control, GITHUB_WORKFLOW_SHA=control, GITHUB_REF=pin.BRANCH, PR_NUMBER="265",
               EXPECTED_MERGE_SHA=merge, GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_REPOSITORY=pin.REPOSITORY,
               GITHUB_WORKFLOW_REF=f"{pin.REPOSITORY}/.github/workflows/NativeComparison.yml@{pin.BRANCH}",
               GITHUB_RUN_ID="23", GITHUB_RUN_ATTEMPT="2", GITHUB_REPOSITORY_ID="971908696",
               GITHUB_OUTPUT=str(tmp_path / "out"), RUNNER_TEMP=str(tmp_path))
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("GITHUB_EVENT_PATH", raising=False)
    monkeypatch.setattr(pin, "ReadOnlyGitHub", lambda repo, token: api)
    return api, merge, dict(control_sha=control)


@pytest.mark.parametrize("bad", ["expected", "develop", "ref", "parents", "count", "tree", "fork", "repo", "draft",
                                 "closed", "merged", "branch", "bot", "kind", "number", "control", "head", "missing"])
def test_reject(target, bad, monkeypatch):
    api, merge, identity = target
    pr = api["pulls/265"]
    other = "f"*40
    if bad == "expected":
        merge = other
    elif bad in ("develop", "ref", "control"):
        key = dict(develop="heads/develop", ref="pull/265/merge", control=pin.BRANCH[5:])[bad]
        api["git/ref/" + key]["object"]["sha"] = other
    elif bad in ("parents", "count", "tree"):
        original = pin.run

        def changed(*args):
            value = original(*args)
            if args[1] == "show" and bad != "tree":
                return " ".join(reversed(value.split())) if bad == "parents" else value + " " + other
            return other if bad == "tree" and args[-1] == pr["head"]["sha"] + "^{tree}" else value
        monkeypatch.setattr(pin, "run", changed)
    elif bad == "fork":
        pr["head"]["repo"]["id"] = 1
    elif bad == "repo":
        pr["base"]["repo"]["full_name"] = "other/repo"
    elif bad == "branch":
        pr["base"]["ref"] = "main"
    elif bad == "bot":
        pr["user"]["id"] = 2
    elif bad == "kind":
        pr["head"]["ref"] = "dependabot/npm"
    elif bad == "head":
        pr["head"]["sha"] = other
    elif bad == "missing":
        del api["git/ref/heads/develop"]
    else:
        pr.update(dict(closed=dict(state="closed"), draft=dict(draft=True), merged=dict(merged=True),
                       number=dict(number=266))[bad])
    with pytest.raises((ValueError, TypeError)):
        pin.resolve(api, 265, merge, identity)


@pytest.mark.parametrize("stage", ["rescan", "publish", "api", "ok"])
def test_dispatch(target, tmp_path, monkeypatch, stage):
    api, merge, identity = target
    (tmp_path / "result").mkdir()
    (tmp_path / "source/scripts").mkdir()
    (tmp_path / "source/scripts/__init__.py").write_text("raise AssertionError('source import')")

    def invoke(name):
        monkeypatch.chdir(tmp_path / "control")
        monkeypatch.setenv("GH_TOKEN", "fixture")
        pin.main(name)

    invoke("validate")
    invoke("resolve")
    raw = (tmp_path / "out").read_text().split("=", 1)[1]
    monkeypatch.setenv("PINNED_TARGET", raw)
    subject = native_reports.checkout()
    assert subject["checkout_sha"] == merge and subject["pr"] == 265
    base = native_image.pinned_subject(os.environ, "base")
    assert base["checkout_sha"] == base["merge_sha"] == subject["base_sha"]
    assert base["tree"] != subject["tree"]
    output = tmp_path / "result/diagnostic.json"
    for name in ("rescan", "publish"):
        if stage == name or (stage == "api" and name == "publish"):
            if stage == "api":
                api.clear()
            else:
                api["pulls/265"]["draft"] = True
            with pytest.raises(SystemExit, match="target_changed"):
                invoke(name)
            assert not output.exists()
            return
        invoke(name)
    data = json.loads(output.read_text())
    assert data["control_sha"] == identity["control_sha"] != merge
    assert data["merge_authorized"] is False and data["formal_ci"] == "HOLD"
    assert data["testinfra"] == "not_run" and "fixture" not in output.read_text()


def test_changed():
    with pytest.raises(ValueError, match="target_changed"):
        pin.verify({"head": "a"}, {"head": "b"})


def test_unchanged(target):
    api, merge, _ = target
    with pytest.raises(ValueError, match="missing Docker update"):
        pin.delta_scan.sources_for(merge, merge, required=True)


def test_no_fallback():
    caller = workflow("NativeComparison")
    assert caller[True]["push"]["branches"] == ["native-validation/**"]
    assert caller["jobs"]["diagnostic"]["if"] == (
        f"github.event_name == 'workflow_dispatch' && (github.ref == '{pin.BRANCH}' || "
        "inputs.pr_number != '' || inputs.expected_merge_sha != '')")
    assert caller["jobs"]["native"]["if"] == (
        f"github.event_name == 'push' || (github.ref != '{pin.BRANCH}' && "
        "inputs.pr_number == '' && inputs.expected_merge_sha == '')")
    jobs = workflow("VulnerabilityDelta")["jobs"]
    assert jobs["resolve"]["steps"][1]["run"] == "python3 -m scripts.pinned_delta validate"
    assert jobs["native"]["needs"] == "resolve"
    assert "needs.resolve.result == 'success'" in jobs["native"]["if"]


@pytest.mark.parametrize("pr,merge", [("", ""), ("265", ""), ("", "a"*40), ("bad", "a"*40), ("265", "bad")])
def test_invalid_dispatch(target, tmp_path, monkeypatch, pr, merge):
    monkeypatch.chdir(tmp_path / "control")
    monkeypatch.setenv("PR_NUMBER", pr)
    monkeypatch.setenv("EXPECTED_MERGE_SHA", merge)
    with pytest.raises(ValueError, match="PR number|SHA"):
        pin.main("validate")


def test_routes():
    caller, delta, image = map(workflow, ("NativeComparison", "VulnerabilityDelta", "DockerImageScan"))
    assert set(caller[True]["workflow_dispatch"]["inputs"]) == set(delta[True]["workflow_call"]["inputs"]) == {
        "pr_number", "expected_merge_sha"}
    diagnostic = caller["jobs"]["diagnostic"]
    assert diagnostic["permissions"] == {"contents": "read", "pull-requests": "read"}
    assert diagnostic["uses"].endswith("/VulnerabilityDelta.yml")
    for doc in (caller, delta, image):
        assert "secrets" not in str(doc).lower()
        for job in doc["jobs"].values():
            for step in job.get("steps", []):
                if "actions/checkout@" in step.get("uses", ""):
                    assert step["with"]["persist-credentials"] == "false"
    steps = delta["jobs"]["compare"]["steps"]
    assert steps[-2]["if"] == "github.event_name == 'workflow_dispatch'"
    assert steps[-4]["run"] == "python3 -m scripts.pinned_delta rescan"
    assert steps[-1]["with"]["name"] == "vulnerability-delta"
    job = image["jobs"]["build-and-scan"]
    assert job["env"]["DRIVER"] == "${{ inputs.pinned-target != '' && 'control' || '.' }}"
    assert job["env"]["SOURCE_DIR"] == "${{ inputs.pinned-target != '' && 'source' || '.' }}"
    steps = {s["name"]: s for s in job["steps"]}
    assert steps["Build Docker image"]["with"]["context"] == "${{ env.SOURCE_DIR }}"
    for step in steps.values():
        if "native_image.py" in step.get("run", ""):
            assert 'python3 -I "$GITHUB_WORKSPACE/$DRIVER/scripts/native_image.py"' in step["run"]


def test_publication():
    steps = workflow("VulnerabilityDelta")["jobs"]["compare"]["steps"]
    assert steps[-2]["run"] == "python3 -m scripts.pinned_delta publish"
    assert steps[-2]["env"] == {"GH_TOKEN": "${{ github.token }}"}


def test_testinfra():
    steps = {s["name"]: s for s in workflow("DockerImageScan")["jobs"]["build-and-scan"]["steps"]}
    assert steps["Install Testinfra"]["if"] == (
        "!cancelled() && steps.build.outcome == 'success' && "
        "!(github.event_name == 'workflow_dispatch' && inputs.pinned-target != '' && "
        "inputs.benchmark && (inputs.delta-side == 'base' || inputs.delta-side == 'merge'))")


def test_missing_sha(tmp_path):
    script = workflow("DockerImageScan")["jobs"]["build-and-scan"]["steps"][1]["run"]
    env = dict(os.environ, GITHUB_SHA="f"*40, GITHUB_ENV=str(tmp_path / "env"), PINNED_TARGET="", DELTA_SIDE="base", PR_BASE="", GITHUB_EVENT_NAME="pull_request")
    assert subprocess.run(["bash", "-ec", script], env=env).returncode != 0


def test_mixed(target, monkeypatch):
    api, merge, _ = target
    original = subprocess.check_output

    def extra(args, **kwargs):
        result = original(args, **kwargs)
        return result + b"scripts/native_image.py\0" if args[1] == "diff" else result

    monkeypatch.setattr(subprocess, "check_output", extra)
    with pytest.raises(ValueError, match="mixed Dockerfile"):
        pin.delta_scan.sources_for(api["pulls/265"]["base"]["sha"], merge, required=True)


def test_control_moved(target, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path / "control")
    monkeypatch.setenv("GITHUB_WORKFLOW_SHA", "a"*40)
    with pytest.raises(ValueError, match="control"):
        pin.control(os.environ)


@pytest.mark.parametrize("side", ["base", "merge"])
def test_report_without_event(target, tmp_path, monkeypatch, side):
    api, merge, identity = target
    data = pin.resolve(api, 265, merge, dict(identity, run_id="23", attempt="2"))
    commit = data[side + "_sha"]
    subprocess.run(["git", "checkout", "--detach", commit], check=True)
    env = dict(PINNED_TARGET=json.dumps(data), DELTA_SIDE=side, SOURCE_DIR="source",
               GITHUB_WORKSPACE=str(tmp_path), EXPECTED_SHA=commit, GITHUB_JOB="build-and-scan", RUNNER_OS="Linux")
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    (tmp_path / "evidence").mkdir()
    for name in ("inventory.json", "sbom.json", "grype.json", "grype.sarif"):
        (tmp_path / name).write_text("{}")
    native_image.report("amd64", tmp_path)
    meta = json.loads((tmp_path / "evidence/metadata.json").read_text())
    assert meta["checkout_sha"] == meta["merge_sha"] == commit
    assert meta["tree"] == data["base_tree" if side == "base" else "tree"]
    assert meta["pr"] == 265 and meta["head_sha"] == data["head_sha"]
    monkeypatch.setenv("DELTA_SIDE", "merge" if side == "base" else "base")
    with pytest.raises(ValueError, match="source"):
        native_image.report("amd64", tmp_path)


def test_isolated_scan(target, tmp_path, monkeypatch):
    import importlib
    import sys

    monkeypatch.chdir(tmp_path / "control")
    monkeypatch.setenv("PINNED_TARGET", "{}")
    (tmp_path / "source/poison.py").write_text("raise AssertionError('source imported')")

    def check(root, output):
        assert Path.cwd() == tmp_path / "source"
        assert root == tmp_path / "reports" and output == tmp_path / "result"
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module("poison")
        assert "" not in sys.path

    monkeypatch.setattr(pin.delta_scan, "main", check)
    pin.main("scan")


def test_extra_artifact(target, tmp_path, monkeypatch):
    api, merge, identity = target
    data = pin.resolve(api, 265, merge, dict(identity, run_id="23", attempt="2"))
    monkeypatch.setenv("PINNED_TARGET", json.dumps(data))
    root = tmp_path / "reports"
    root.mkdir()
    for name in ("base-amd64", "base-arm64", "merge-amd64", "merge-arm64", "base-arm64-copy"):
        (root / ("delta-" + name)).mkdir()
    with pytest.raises(ValueError, match="artifact set"):
        pin.delta_scan.inputs(root)
