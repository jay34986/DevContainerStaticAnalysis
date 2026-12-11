"""Run the exact gate payload from the Actions workflow with controlled inputs."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from scripts.ci_changes import JOBS

WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "PRValidation.yml"


@pytest.fixture(scope="module")
def gate_job():
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["gate"]


def test_gate_runs_without_checkout_or_token_permissions(gate_job):
    assert gate_job["permissions"] == {}
    assert set(gate_job["needs"]) == JOBS | {"changes"}
    assert all("uses" not in step for step in gate_job["steps"])


def run_gate(gate_job, cwd, jobs_json):
    (step,) = gate_job["steps"]
    env = os.environ.copy()
    env["PATH"] = os.pathsep.join((str(Path(sys.executable).parent), env["PATH"]))
    env.pop("JOBS", None)
    if jobs_json is not None:
        env["JOBS"] = jobs_json
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", step["run"]],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )


def test_release_readme_check_is_required_with_legacy_classifier(tmp_path):
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    changes = jobs["changes"]
    override = next(step for step in changes["steps"] if step.get("id") == "readme")
    assert changes["outputs"]["unit"] == "${{ steps.readme.outputs.unit || steps.plan.outputs.unit }}"

    output = tmp_path / "plan"
    env = {**os.environ, "BASE_REF": "main", "GITHUB_OUTPUT": str(output)}
    result = subprocess.run(
        ["bash", "-e", "-c", override["run"]], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert output.read_text() == "unit=true\n"

    unit_workflow = WORKFLOW.with_name(Path(jobs["unit"]["uses"]).name)
    steps = yaml.safe_load(unit_workflow.read_text(encoding="utf-8"))["jobs"]["test"]["steps"]
    checkout, inventory, *_ = steps
    assert checkout["with"]["ref"] == "${{ github.sha }}"
    assert inventory["env"]["README_MODE"] == (
        "${{ github.event_name == 'pull_request' && github.base_ref == 'main' && '--check' || '--validate' }}"
    )
    assert inventory["run"] == 'python3 scripts/generate_readme.py "${README_MODE}"'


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
