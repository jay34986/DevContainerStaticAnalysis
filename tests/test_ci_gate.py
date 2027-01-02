"""Run the exact gate payload from the Actions workflow with controlled inputs."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from scripts.ci_changes import JOBS
from scripts.generate_readme import BEGIN

NATIVE = ("base_amd64", "base_arm64", "merge_amd64", "merge_arm64", "compare")
WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "PRValidation.yml"


@pytest.fixture(scope="module")
def workflow_jobs():
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]


@pytest.fixture(scope="module")
def gate_job(workflow_jobs):
    return workflow_jobs["gate"]


def test_gate_runs_without_checkout_or_token_permissions(gate_job):
    assert gate_job["permissions"] == {}
    assert set(gate_job["needs"]) == JOBS | {"changes", "image_arm64", *NATIVE}
    assert all("uses" not in step for step in gate_job["steps"])


def run_step(step, cwd, **variables):
    env = os.environ.copy()
    env["PATH"] = os.pathsep.join((str(Path(sys.executable).parent), env["PATH"]))
    env.pop("JOBS", None)
    env.update(variables)
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", step["run"]],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )


def run_gate(gate_job, cwd, jobs_json):
    (step,) = gate_job["steps"]
    return run_step(step, cwd, **({"JOBS": jobs_json} if jobs_json is not None else {}))


def gate_inputs(plan, **results):
    jobs = {job: {"result": "success" if plan[job] == "true" else "skipped"} for job in JOBS}
    jobs["image_arm64"] = jobs["image"].copy()
    jobs.update({key: {"result": "skipped"} for key in NATIVE})
    jobs.update({job: {"result": result} for job, result in results.items()})
    jobs.setdefault("changes", {"result": "success"})["outputs"] = plan
    return json.dumps(jobs)


def read_outputs(output):
    return dict(line.split("=", 1) for line in output.read_text().splitlines()) if output.exists() else {}


def test_release_readme_check_is_required_with_legacy_classifier(tmp_path, workflow_jobs):
    changes = workflow_jobs["changes"]
    override = next(step for step in changes["steps"] if step.get("id") == "readme")
    assert changes["outputs"]["unit"] == "${{ steps.readme.outputs.unit || steps.plan.outputs.unit }}"

    output = tmp_path / "plan"
    result = run_step(override, tmp_path, BASE_REF="main", GITHUB_OUTPUT=str(output))
    assert result.returncode == 0, result.stderr
    assert output.read_text() == "unit=true\n"


@pytest.mark.parametrize(("base_ref", "change", "expected", "diagnostic"), [
    ("develop", "stale", 0, ""),
    ("develop", "invalid-pin", 1, "Invalid pin"),
    ("develop", "missing-marker", 1, "marker"),
    ("main", "none", 0, ""),
    ("main", "stale", 1, "README is out of date"),
])
def test_readme_workflow_step_and_gate(tmp_path, workflow_jobs, gate_job, base_ref, change, expected, diagnostic):
    unit_workflow = WORKFLOW.with_name(Path(workflow_jobs["unit"]["uses"]).name)
    steps = yaml.safe_load(unit_workflow.read_text(encoding="utf-8"))["jobs"]["test"]["steps"]
    assert steps[0]["with"]["ref"] == "${{ github.sha }}"
    inventory = next(step for step in steps if step.get("id") == "readme")
    assert inventory["env"]["BASE_REF"] == "${{ github.base_ref }}"

    root = WORKFLOW.parents[2]
    shutil.copytree(root / ".devcontainer", tmp_path / ".devcontainer")
    (tmp_path / "scripts").mkdir()
    for module in ("generate_readme.py", "dependency_versions.py"):
        shutil.copyfile(root / "scripts" / module, tmp_path / "scripts" / module)
    readme = tmp_path / "README.md"
    shutil.copyfile(root / "README.md", readme)
    initial = subprocess.run(
        [sys.executable, "scripts/generate_readme.py"], cwd=tmp_path, capture_output=True, text=True, timeout=10,
    )
    assert initial.returncode == 0, initial.stderr
    synchronized = readme.read_bytes()
    if change == "stale":
        readme.write_bytes(synchronized.replace(BEGIN.encode(), f"{BEGIN}\n\nStale version inventory".encode()))
    elif change == "missing-marker":
        readme.write_bytes(synchronized.replace(BEGIN.encode(), b""))
    elif change == "invalid-pin":
        with (tmp_path / ".devcontainer/requirements.txt").open("a") as manifest:
            manifest.write("\nuv>=1.2.3\n")
    original = readme.read_bytes()

    output = tmp_path / "step-output"
    validation = run_step(inventory, tmp_path, GITHUB_EVENT_NAME="pull_request", BASE_REF=base_ref, GITHUB_OUTPUT=str(output))
    assert validation.returncode == expected, validation.stderr
    assert readme.read_bytes() == original
    if expected:
        assert diagnostic in validation.stderr
        assert "path" not in read_outputs(output)
    else:
        assert (tmp_path / read_outputs(output)["path"]).read_bytes() == synchronized

    plan = dict.fromkeys(JOBS, "false") | {"unit": "true"}
    unit_result = "failure" if validation.returncode else "success"
    gate = run_gate(gate_job, tmp_path, gate_inputs(plan, unit=unit_result))
    assert gate.returncode == expected, gate.stdout + gate.stderr
    assert f"unit: {unit_result} (required)" in gate.stdout


def test_preview_reuses_repository_markdownlint_configuration(workflow_jobs):
    unit_workflow = WORKFLOW.with_name(Path(workflow_jobs["unit"]["uses"]).name)
    markdown_workflow = WORKFLOW.with_name(Path(workflow_jobs["markdown"]["uses"]).name)
    unit_steps = yaml.safe_load(unit_workflow.read_text(encoding="utf-8"))["jobs"]["test"]["steps"]
    markdown_steps = yaml.safe_load(markdown_workflow.read_text(encoding="utf-8"))["jobs"]["MarkdownLint"]["steps"]
    preview_lint = next(step for step in unit_steps if step["name"] == "Lint the generated README")
    tracked_lint = next(step for step in markdown_steps if step["name"] == "Lint Markdown files")

    assert preview_lint["uses"] == tracked_lint["uses"]
    assert preview_lint["with"]["config"] == tracked_lint["with"]["config"]
    assert preview_lint["with"]["globs"] == "${{ steps.readme.outputs.path }}"


@pytest.mark.parametrize("invalid_ref", [False, True])
def test_readme_only_change_with_legacy_classifier(tmp_path, workflow_jobs, gate_job, invalid_ref):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-q")
    git("config", "user.name", "CI tests")
    git("config", "user.email", "ci@example.invalid")
    legacy = tmp_path / "scripts/ci_changes.py"
    legacy.parent.mkdir()
    legacy_plan = dict.fromkeys(JOBS, "false") | {"markdown": "true"}
    plan_lines = "".join(f"{job}={required}\n" for job, required in sorted(legacy_plan.items()))
    legacy.write_text(
        "import os\nfrom pathlib import Path\n"
        f"Path(os.environ['GITHUB_OUTPUT']).write_text({plan_lines!r})\n"
    )
    (tmp_path / "README.md").write_text("# Before\n")
    git("add", "-A")
    git("commit", "-qm", "Legacy classifier")
    base = git("rev-parse", "HEAD")
    (tmp_path / "README.md").write_text("# After\n")
    git("commit", "-qam", "Change only README")
    head = git("rev-parse", "HEAD")

    steps = {step.get("id"): step for step in workflow_jobs["changes"]["steps"]}
    plan_output = tmp_path / "plan-output"
    env = dict(GITHUB_EVENT_NAME="pull_request", BASE_REF="develop", BASE_SHA=base, HEAD_SHA=head)
    runner_temp = tmp_path / "runner-temp"
    runner_temp.mkdir()
    plan_result = run_step(steps["plan"], tmp_path, **env, RUNNER_TEMP=str(runner_temp), GITHUB_OUTPUT=str(plan_output))
    assert plan_result.returncode == 0, plan_result.stderr
    assert read_outputs(plan_output) == legacy_plan

    override_output = tmp_path / "override-output"
    if invalid_ref:
        env["HEAD_SHA"] = "f" * 40
    override = run_step(steps["readme"], tmp_path, **env, GITHUB_OUTPUT=str(override_output))
    if invalid_ref:
        assert override.returncode != 0
        assert not read_outputs(override_output)
        gate = run_gate(gate_job, tmp_path, gate_inputs(legacy_plan, changes="failure"))
        assert gate.returncode == 1
        assert "incomplete plan (failure)" in gate.stdout
    else:
        assert override.returncode == 0, override.stderr
        assert read_outputs(override_output) == {"unit": "true"}
        gate = run_gate(gate_job, tmp_path, gate_inputs(legacy_plan | read_outputs(override_output)))
        assert gate.returncode == 0, gate.stdout + gate.stderr
        assert "unit: success (required)" in gate.stdout


@pytest.mark.parametrize(
    ("required", "result", "extra", "expected", "message"),
    [
        pytest.param(JOBS, None, {}, 0, "All required jobs succeeded", id="all-required-success"),
        pytest.param({"unit"}, None, {}, 0, "image: not required (skipped)", id="optional-skipped"),
        pytest.param(set(), None, {}, 0, "No verification required", id="nothing-required"),
        pytest.param({"unit"}, "failure", {}, 1, "unit: failure (required)", id="required-failed"),
        pytest.param({"unit"}, "missing", {}, 1, "unit: missing (required)", id="required-absent"),
        pytest.param({"unit"}, "skipped", {}, 1, "unit: skipped (required)", id="required-skipped"),
        pytest.param({"unit"}, "cancelled", {}, 1, "unit: cancelled (required)", id="required-cancelled"),
        pytest.param(set(), "success", {}, 1, "unit: success (unexpected execution)", id="optional-ran"),
        pytest.param(JOBS, None, {"result": "failure"}, 1, "incomplete plan (failure)", id="classifier-failed"),
        pytest.param(JOBS, None, {"result": "skipped"}, 1, "incomplete plan (skipped)", id="classifier-skipped"),
        pytest.param(JOBS, None, {"result": "cancelled"}, 1, "incomplete plan (cancelled)", id="classifier-cancelled"),
        pytest.param(JOBS, None, {"outputs": {}}, 1, "incomplete plan (success)", id="outputs-missing"),
        pytest.param(
            JOBS, None, {"outputs": dict.fromkeys(JOBS - {"image"}, "true")},
            1, "incomplete plan (success)", id="one-output-missing",
        ),
        pytest.param(JOBS, None, {"outputs": None}, 1, "incomplete plan (success)", id="outputs-not-an-object"),
    ],
)
def test_gate_job_results(gate_job, tmp_path, required, result, extra, expected, message):
    jobs = {
        job: {"result": "success" if job in required else "skipped"}
        for job in JOBS
    }
    jobs["image_arm64"] = jobs["image"].copy()
    jobs.update({key: {"result": "skipped"} for key in NATIVE})
    jobs["changes"] = {
        "result": "success",
        "outputs": {job: str(job in required).lower() for job in JOBS},
        **extra,
    }
    if result == "missing":
        del jobs["unit"]
    elif result:
        jobs["unit"]["result"] = result
    execution = run_gate(gate_job, tmp_path, json.dumps(jobs))
    assert execution.returncode == expected, execution.stdout + execution.stderr
    assert message in execution.stdout


@pytest.mark.parametrize("flag", ["invalid", True, None, {}], ids=["string", "boolean", "null", "object"])
def test_gate_rejects_invalid_output_flags(gate_job, tmp_path, flag):
    jobs = {job: {"result": "success"} for job in JOBS}
    plan = dict.fromkeys(JOBS, "true")
    plan["image"] = flag
    jobs["image_arm64"] = jobs["image"].copy()
    jobs.update({key: {"result": "skipped"} for key in NATIVE})
    jobs["changes"] = {"result": "success", "outputs": plan}
    execution = run_gate(gate_job, tmp_path, json.dumps(jobs))
    assert execution.returncode == 1, execution.stdout + execution.stderr
    assert "incomplete plan (success)" in execution.stdout


@pytest.mark.parametrize(
    ("jobs_json", "message"),
    [(None, "Missing or malformed"), ("{", "Missing or malformed"), ("[]", "must be an object")],
    ids=["missing", "malformed", "wrong-type"],
)
def test_gate_rejects_invalid_json(gate_job, tmp_path, jobs_json, message):
    execution = run_gate(gate_job, tmp_path, jobs_json)
    assert execution.returncode == 1, execution.stdout + execution.stderr
    assert message in execution.stderr


@pytest.mark.parametrize("cpu", ["image", "image_arm64"])
@pytest.mark.parametrize("result", ["failure", "cancelled", "skipped", "missing"])
def test_cpu(gate_job, tmp_path, cpu, result):
    jobs = json.loads(gate_inputs(dict.fromkeys(JOBS, "true")))
    if result == "missing":
        del jobs[cpu]
    else:
        jobs[cpu]["result"] = result
    execution = run_gate(gate_job, tmp_path, json.dumps(jobs))
    assert execution.returncode == 1 and f"{cpu}: {result}" in execution.stdout


def test_image_jobs(workflow_jobs):
    amd = workflow_jobs["image"]
    assert "needs.changes.outputs.image" in amd["if"] and "with" not in amd
    assert workflow_jobs["image_arm64"] == {**amd, "with": {"architecture": "arm64"}}
    publish = workflow_jobs["publish-sarif"]
    assert publish["needs"] == "image"
    assert publish["steps"][1]["with"]["name"] == "devcontainer-security"


@pytest.mark.parametrize("job", NATIVE)
@pytest.mark.parametrize("state", ["failure", "skipped", "missing", "cancelled", "success"])
def test_integrated(gate_job, tmp_path, job, state):
    data = json.loads(gate_inputs(dict.fromkeys(JOBS, "false")))
    data["changes"]["outputs"]["image"] = "true"
    data.update({name: {"result": "success"} for name in NATIVE})
    data["compare"]["outputs"] = {"policy": "review"}
    if state == "missing":
        del data[job]
    else:
        data[job]["result"] = state
    result = run_step(gate_job["steps"][0], tmp_path, PR="true", JOBS=json.dumps(data))
    assert result.returncode == int(state != "success"), result.stdout


@pytest.mark.parametrize("policy", ["clear", "review", "deny", None, "unknown"])
def test_policy(gate_job, tmp_path, policy):
    data = json.loads(gate_inputs(dict.fromkeys(JOBS, "false")))
    data["changes"]["outputs"]["image"] = "true"
    data.update({name: {"result": "success"} for name in NATIVE})
    data["compare"]["outputs"] = {"policy": policy}
    result = run_step(gate_job["steps"][0], tmp_path, PR="true", JOBS=json.dumps(data))
    assert result.returncode == int(policy not in ("clear", "review", "deny"))


def test_metadata(workflow_jobs, gate_job, tmp_path):
    assert workflow_jobs["changes"]["if"] == (
        "github.event.action != 'edited' || github.event.changes.base || "
        "!(github.event.changes.body || github.event.changes.title)")
    assert gate_job["name"] == (
        "${{ github.event.action == 'edited' && !github.event.changes.base && "
        "(github.event.changes.body || github.event.changes.title) && 'PR Metadata Update' || 'PR Validation Gate' }}")
    assert gate_job["if"] == "${{ always() }}"
    data = {k: {"result": "skipped"} for k in gate_job["needs"]}
    for flag, expected in [("true", 0), ("false", 1)]:
        result = run_step(gate_job["steps"][0], tmp_path, METADATA=flag, PR="true", JOBS=json.dumps(data))
        assert result.returncode == expected
