"""Structural checks on GitHub observations. No authority to authenticate the caller."""

import hashlib
import re
import sys
from datetime import timedelta

import yaml

from . import ci_changes, dependabot_triage as t, merge_policy
from .dependabot_triage import require, sha, timestamp

REPO_ID = 971908696
APP_ID = 15368
WORKFLOW_ID = 448359640
CODEQL_ID = 455030162
CODEQL_PATH = ".github/workflows/CodeQL.yml"
PATH = ".github/workflows/PRValidation.yml"
API = f"https://api.github.com/repos/{t.REPOSITORY}"
JOBS = {
    "Determine required CI jobs": "changes",
    "unit / Docker-free unit tests": "unit",
    "image / Build, scan and test the DevContainer": "image",
    "image_arm64 / Build, scan and test the DevContainer": "image_arm64",
    "dockerfile / Hadolint": "dockerfile",
    "PR Validation Gate": "gate",
    "Publish Grype SARIF on develop": "publish",
}
NATIVE = {f"{side}_{cpu} / Native image": f"{side}_{cpu}"
          for side in ("base", "merge") for cpu in ("amd64", "arm64")}
PR_ONLY = {**NATIVE, "compare": "compare"}
PUSH_IMAGES = {name: key for name, key in JOBS.items() if key in ("image", "image_arm64")}


def skipped_names(jobs, names):
    """GitHub may show the caller instead of the child for a skipped workflow."""
    return {key if key in jobs else name: key for name, key in names.items()}


# A skipped reusable workflow
# can be represented by the caller job instead of its children.
OPTIONAL = {
    "actions": {"actions / Actionlint", "actions / Ghalint"},
    "shell": {"shell / Shellcheck"},
    "markdown": {"markdown / MarkdownLint"},
    "yaml": {"yaml / Yamllint"},
}


class MissingEvidence(t.ReviewError):
    """The requested list was retrieved but has no matching record."""


class ExpiredRun(t.ReviewError):
    """The current run is outside the diagnostic freshness window."""


def positive(value):
    require(type(value) is int and value > 0, "invalid_id")
    return value


def local_files(base):
    """Compare source bytes, including untracked imports. Not runtime attestation."""
    for folder in ("scripts", "config", ".github"):
        paths = {str(p.relative_to(t.ROOT)): p for p in (t.ROOT / folder).rglob("*")
                 if not p.is_dir() or p.is_symlink()}
        require(paths.keys() == {k for k, v in base.items()
                                 if k.startswith(folder + "/") and v["type"] != "tree"}, "local_inventory")
        for path, file in paths.items():
            require(not file.is_symlink() and file.is_file() and not file.stat().st_mode & 0o111
                    and base[path]["mode"] == "100644", "local_type")
            data = file.read_bytes()
            digest = hashlib.sha1(f"blob {len(data)}\0".encode() + data, usedforsecurity=False).hexdigest()
            require(base[path]["sha"] == digest, "local_blob")
    for name, module in tuple(sys.modules.items()):
        if name.startswith("scripts."):
            require(module.__file__ == str(t.ROOT / (name.replace(".", "/") + ".py")), "module_path")


def verify_trees(base, head, merge, paths):
    require(paths and (paths <= merge_policy.policy()["manifests"].keys() or merge_policy.workflow_paths(paths)), "scope")
    require(head == merge, "merge_tree")
    for path in base.keys() | head.keys():
        old, new = base.get(path), head.get(path)
        require(old and new, "tree_inventory")
        if path in paths:
            for entry in (old, new):
                require(entry["type"] == "blob" and entry["mode"] == "100644", "manifest_mode")
            require(sha(old["sha"]) != sha(new["sha"]), "unchanged")
        elif old != new:
            require(old["type"] == new["type"] == "tree" and old["mode"] == new["mode"] == "040000"
                    and any(p.startswith(path + "/") for p in paths), "protected_change")


def verify_workflows(gh, base, head, paths, trees):
    """Rebuild classifier input from hash-checked blobs, never from PR labels."""
    texts, tags, files = {}, {}, []
    for path in sorted(paths):
        old = t.fixed_manifest(gh, path, base, trees)
        new = t.fixed_manifest(gh, path, head, trees)
        require(old is not None and new is not None, "workflow_blob")
        texts[path] = dict(origin=old, develop=old, head=new)
        t.action_tags(gh, texts[path], tags)
        files.append(dict(filename=path, status="modified", previous_filename=None))
    raw = dict(files=files, texts=texts, errors=[])
    settings = merge_policy.read_json(merge_policy.CONFIG / "jev-review.json")
    deps, extra, _, errors = t.analyze_files(raw, tags, settings, [])
    row = dict(files=files, dependencies=deps, other_changes=extra, complete=not errors)
    require(merge_policy.workflow_allowed(row, merge_policy.policy()), "workflow_versions")


def merge_target(gh, target, paths):
    base, head, merge = (target[k + "_sha"] for k in ("base", "head", "merge"))
    commit = gh.get(f"git/commits/{merge}")
    require(commit["sha"] == merge and [p["sha"] for p in commit["parents"]] == [base, head], "parents")
    trees = {}
    original, proposed, tested = [t.fixed_tree(gh, s, trees) for s in (base, head, merge)]
    verify_trees(original, proposed, tested, paths)
    require(sha(commit["tree"]["sha"]) == gh.get(f"git/commits/{head}")["tree"]["sha"], "tree_sha")
    local_files(original)
    if merge_policy.workflow_paths(paths):
        verify_workflows(gh, base, head, paths, trees)
    return commit["tree"]["sha"]


def run_inventory(gh, target, *, workflow_id=WORKFLOW_ID, event="pull_request"):
    """Read the whole filtered set, without a success filter or an ordering assumption."""
    path = f'actions/workflows/{workflow_id}/runs?event={event}&head_sha={target["head_sha"]}'
    runs = []
    total = None
    while total is None or len(runs) < total:
        page = 1 + len(runs) // 100
        response = gh.get(f"{path}&per_page=100&page={page}")
        if total is None and type(response["total_count"]) is int and response["total_count"] == 0 and response["workflow_runs"] == []:
            raise MissingEvidence("no_runs")
        count = positive(response["total_count"])
        # GitHub caps filtered searches at 1,000. At the cap completeness is uncertain.
        require(count < 1000 and total in (None, count), "run_count")
        total = count
        batch = response["workflow_runs"]
        require(isinstance(batch, list) and len(batch) == min(100, count - len(runs)), "partial_runs")
        runs.extend(batch)
    for key in ("id", "run_number"):
        require(len({positive(r[key]) for r in runs}) == total, "duplicate_run")
    return sorted(runs, key=lambda r: r["run_number"])


def latest(runs, target, workflow_id=WORKFLOW_ID, path=PATH):
    """Choose by workflow sequence first. Never retry selection after a failed check."""
    for item in runs:
        require(positive(item["workflow_id"]) == workflow_id and item["path"] == path
                and item["event"] == "pull_request" and item["head_sha"] == target["head_sha"]
                and positive(item["repository"]["id"]) == REPO_ID, "workflow")
    run = newest_completed(runs)
    require(len(run["pull_requests"]) == 1, "ambiguous_pr")
    return check_subject(run, target)


def newest_completed(runs):
    run = max(runs, key=lambda item: positive(item["run_number"]))
    created = timestamp(run["created_at"])
    require(created <= timestamp(run["run_started_at"]), "run_time")
    for older in runs:
        if older is run:
            continue
        require(timestamp(older["created_at"]) < created and older["status"] == "completed"
                and timestamp(older["updated_at"]) < created, "overlapping_runs")
    require(run["status"] == "completed" and run["conclusion"] == "success", "run_result")
    return run


def check_subject(run, target):
    pr = run["pull_requests"][0]
    require(positive(pr["number"]) == target["number"] and pr["base"]["ref"] == "develop", "pr")
    for side, key in (("base", "repository"), ("head", "head_repository")):
        require(positive(run[key]["id"]) == positive(pr[side]["repo"]["id"]) == REPO_ID
                and run[key]["full_name"] == t.REPOSITORY and pr[side]["sha"] == target[side + "_sha"], "subject")
    return run


def steps_for(logical, merge, *, push_job=None):
    workflow = yaml.safe_load((t.ROOT / PATH).read_text())["jobs"][logical]
    if "uses" in workflow:
        jobs = yaml.safe_load((t.ROOT / workflow["uses"]).read_text())["jobs"]
        if logical == "actions" and push_job:
            workflow = jobs[push_job.split(" / ")[1]]
        else:
            require(len(jobs) == 1, "unexpected_children")
            workflow = next(iter(jobs.values()))
    if logical in ("base_amd64", "base_arm64"):
        workflow["steps"] = [s for s in workflow["steps"] if s.get("if") != "inputs.side == 'merge'"]
    if push_job and logical == "changes":
        workflow["steps"] = [s for s in workflow["steps"] if s.get("if") != "github.event_name == 'pull_request'"]
    return [s["name"].replace("${{ github.sha }}", merge) for s in workflow["steps"]]


def verify_jobs(jobs, target, run, paths):
    plan = ci_changes.select_jobs(paths)
    require(plan == {"unit", "image", "dockerfile"} or (merge_policy.workflow_paths(paths) and plan == ci_changes.JOBS),
            "unsupported_plan")
    by_name = {job["name"]: job for job in jobs}
    require(len(by_name) == len(jobs), "duplicate_job")
    expected = {**JOBS, **PR_ONLY}
    for name in PUSH_IMAGES:
        del expected[name]
    expected.update(skipped_names(by_name, PUSH_IMAGES))
    for logical, children in OPTIONAL.items():
        for name in ({logical} if logical not in plan and logical in by_name else children):
            expected[name] = logical
    require(expected.keys() == by_name.keys(), "job_inventory")
    ids = {}
    for name, logical in expected.items():
        job = by_name[name]
        required = logical in (plan - {"image"}) | {"changes", "gate", *PR_ONLY.values()}
        require(job["status"] == "completed" and job["conclusion"] == ("success" if required else "skipped"),
                "job_result")
        require(positive(job["run_id"]) == run["id"] and positive(job["run_attempt"]) == run["run_attempt"]
                and job["head_sha"] == target["head_sha"], "job_binding")
        if required:
            wanted = steps_for(logical, target["merge_sha"], push_job=name if logical == "actions" else None)
            seen = [s for s in job["steps"] if s["name"] in wanted]
            require([s["name"] for s in seen] == wanted and all(
                s["status"] == "completed" and s["conclusion"] == "success" for s in seen), "steps")
        ids[name] = positive(job["id"])
    require(len(set(ids.values())) == len(ids), "duplicate_id")
    return ids


def verify_checks(gh, target, run, now, validate):
    """Common suite, producer, attempt, timing and check bindings for PR and push."""
    rid, attempt, sid = map(positive, (run["id"], run["run_attempt"], run["check_suite_id"]))
    suite = gh.get(f"check-suites/{sid}")
    require(positive(suite["id"]) == sid and positive(suite["repository"]["id"]) == REPO_ID
            and suite["status"] == "completed" and suite["conclusion"] == "success", "suite")
    start, end = timestamp(run["run_started_at"]), timestamp(run["updated_at"])
    require(start <= end <= now, "run_time")
    if start <= now - timedelta(hours=24):
        raise ExpiredRun("run_age")
    response = gh.get(f"actions/runs/{rid}/attempts/{attempt}/jobs?per_page=100")
    jobs = response["jobs"]
    require(positive(response["total_count"]) == len(jobs), "partial_jobs")
    ids = validate(jobs)
    checks = {}
    for job in jobs:
        url = job["check_run_url"]
        cid = positive(int(url.rsplit("/", 1)[-1]))
        require(url == f"{API}/check-runs/{cid}" and cid not in checks.values(), "check_url")
        check = gh.get(f"check-runs/{cid}")
        require(positive(check["id"]) == cid and positive(check["check_suite"]["id"]) == sid
                and check["name"] == job["name"] and check["status"] == "completed"
                and check["conclusion"] == job["conclusion"], "check_binding")
        for obj in (suite, check):
            require(positive(obj["app"]["id"]) == APP_ID and obj["app"]["slug"] == "github-actions"
                    and obj["head_sha"] == target["head_sha"], "issuer")
        if job["conclusion"] == "success":
            require(start <= timestamp(job["started_at"]) <= timestamp(job["completed_at"]) <= end, "job_time")
        checks[job["name"]] = cid
    return dict(run_id=rid, run_number=run["run_number"], attempt=attempt, suite_id=sid, jobs=ids, checks=checks,
                conclusions={job["name"]: job["conclusion"] for job in jobs},
                check_head_sha=suite["head_sha"],
                started_at=start.isoformat(), updated_at=end.isoformat(),
                last_job_completed_at=max(timestamp(j["completed_at"]) for j in jobs
                                          if j["conclusion"] == "success").isoformat())


def codeql(gh, target, now):
    runs = run_inventory(gh, target, workflow_id=CODEQL_ID)
    run = latest(runs, target, CODEQL_ID, CODEQL_PATH)

    def validate(jobs):
        ids = {j["name"]: positive(j["id"]) for j in jobs}
        require(len(set(ids.values())) == len(jobs) and set(ids) == {"Analyze (actions)", "Analyze (python)"},
                "codeql_inventory")
        steps = yaml.safe_load((t.ROOT / CODEQL_PATH).read_text())["jobs"]["analyze"]["steps"]
        wanted = [step["name"] for step in steps]
        for job in jobs:
            require(job["run_id"] == run["id"] and job["run_attempt"] == run["run_attempt"]
                    and job["head_sha"] == target["head_sha"] and job["status"] == "completed"
                    and job["conclusion"] == "success", "codeql_job")
            seen = [step for step in job["steps"] if step["name"] in wanted]
            require([s["name"] for s in seen] == wanted and all(
                s["status"] == "completed" and s["conclusion"] == "success" for s in seen), "codeql_steps")
        return ids

    result = verify_checks(gh, target, run, now, validate)
    require(run_inventory(gh, target, workflow_id=CODEQL_ID) == runs, "codeql_changed")
    return dict(workflow_id=CODEQL_ID, path=CODEQL_PATH, **result)


def inspect(gh, target, paths, now):
    tree = merge_target(gh, target, paths)
    inventory = run_inventory(gh, target)
    run = latest(inventory, target)
    details = verify_checks(
        gh, target, run, now, lambda jobs: verify_jobs(jobs, target, run, paths))
    analysis = codeql(gh, target, now)
    require(run_inventory(gh, target) == inventory, "run_changed")
    return dict(workflow_id=WORKFLOW_ID, path=PATH, event="pull_request", app_id=APP_ID, tree_sha=tree,
                required=sorted((ci_changes.select_jobs(paths) - {"image"}) | {"changes", "gate", *PR_ONLY.values()}),
                codeql=analysis,
                run_head_sha=run["head_sha"], checkout_sha=target["merge_sha"], **details)


def artifact_metadata(items, ci, now, *, name="devcontainer-security"):
    """Describe one archive. REST metadata alone cannot prove the producer."""
    matches = [a for a in items if a["name"] == name]
    if not matches:
        raise MissingEvidence("no_artifact")
    require(len(matches) == 1, "artifact_inventory")
    item = matches[0]
    run = item["workflow_run"]
    require(positive(run["id"]) == ci["run_id"] and run["head_sha"] == ci["run_head_sha"]
            and positive(run["repository_id"]) == REPO_ID, "artifact_run")
    require(item["expired"] is False and timestamp(ci["started_at"]) <= timestamp(item["created_at"])
            <= timestamp(ci["last_job_completed_at"]) <= now < timestamp(item["expires_at"]), "artifact_time")
    require(re.fullmatch(r"sha256:[a-f0-9]{64}", item["digest"]), "digest")
    return dict(id=positive(item["id"]), name=item["name"], digest=item["digest"], source="actions/artifacts",
                created_at=item["created_at"], expires_at=item["expires_at"], run_id=run["id"],
                head_sha=run["head_sha"], attempt=None, job_id=None, merge_sha=None, trusted=False)


def match_archive(metadata, binding, data, ci, *, job="image / Build, scan and test the DevContainer"):
    """Compare against a separately authenticated producer receipt (not available in v1)."""
    require(binding["attempt"] == ci["attempt"] and binding["merge_sha"] == ci["checkout_sha"]
            and binding["job_id"] == ci["jobs"][job]
            and binding["run_id"] == metadata["run_id"] == ci["run_id"]
            and binding["id"] == metadata["id"] and binding["digest"] == metadata["digest"]
            == "sha256:" + hashlib.sha256(data).hexdigest(), "artifact_binding")


def protection_model(settings):
    """Evaluate the proposed effective controls in isolation, not raw Ruleset JSON."""
    require(settings["enforcement"] == "active" and settings["bypass"] == []
            and settings["checks"] == {"PR Validation Gate": APP_ID}, "protection")
    for key in ("strict", "pull_request", "dismiss_stale", "independent_review",
                "no_force", "no_delete", "available", "read_only_verifier", "isolated"):
        require(settings[key] is True, "missing_control")


def historical_jobs(jobs, run_id):
    """Summarize connector jobs only. No inference about checkout, attempt or currency."""
    require(jobs and all(positive(job["run_id"]) == positive(run_id) for job in jobs), "mixed_runs")
    summaries = {job["name"]: job["conclusion"] for job in jobs}
    require(len(summaries) == len(jobs), "duplicates")
    return dict(source="reconstructed", run_id=run_id, conclusions=summaries,
                status="unverified", merge_authorized=False)
