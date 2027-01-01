"""Dispatch-only binding. Run from control, then inspect the sibling source checkout."""

import json
import os
from pathlib import Path
import re
import sys

from . import delta_scan, trusted_ci
from .dependabot_triage import REPOSITORY, ReadOnlyGitHub
from .native_image import require, run, save

BRANCH = "refs/heads/codex/stage-1d-r"


def sha(value):
    require(isinstance(value, str) and re.fullmatch("[0-9a-f]{40}", value) and int(value, 16), "SHA")
    return value


def request(env):
    number = env["PR_NUMBER"]
    require(re.fullmatch("[1-9][0-9]{0,9}", number), "PR number")
    return int(number), sha(env["EXPECTED_MERGE_SHA"])


def control(env):
    workflow = f"{REPOSITORY}/.github/workflows/NativeComparison.yml@{BRANCH}"
    require(env["GITHUB_EVENT_NAME"] == "workflow_dispatch" and env["GITHUB_REF"] == BRANCH
            and env["GITHUB_REPOSITORY"] == REPOSITORY and env["GITHUB_REPOSITORY_ID"] == str(trusted_ci.REPO_ID)
            and env["GITHUB_WORKFLOW_REF"] == workflow
            and sha(env["GITHUB_WORKFLOW_SHA"]) == env["GITHUB_SHA"] == run("git", "rev-parse", "HEAD"), "control")
    return dict(control_sha=env["GITHUB_SHA"], workflow_sha=env["GITHUB_WORKFLOW_SHA"],
                workflow_ref=workflow, event=env["GITHUB_EVENT_NAME"],
                run_id=env["GITHUB_RUN_ID"], attempt=env["GITHUB_RUN_ATTEMPT"])


def ref(gh, name):
    data = gh.get("git/ref/" + name)
    require(data["ref"] == "refs/" + name and data["object"]["type"] == "commit", "ref")
    return sha(data["object"]["sha"])


def resolve(gh, number, expected, identity):
    pr = gh.get(f"pulls/{number}")
    require(pr["number"] == number and pr["state"] == "open" and pr["draft"] is False and pr["merged"] is False
            and pr["merged_at"] is None and pr["base"]["ref"] == "develop", "PR state")
    for side in ("head", "base"):
        repo = pr[side]["repo"]
        require(repo["full_name"] == REPOSITORY and repo["id"] == trusted_ci.REPO_ID, "repository")
    require(pr["user"]["login"] == "dependabot[bot]" and pr["user"]["id"] == 49699333
            and pr["head"]["ref"].startswith("dependabot/docker/dot-devcontainer/develop/"), "Docker Dependabot")
    base, head = sha(pr["base"]["sha"]), sha(pr["head"]["sha"])
    require(ref(gh, "heads/develop") == base, "develop")
    require(ref(gh, BRANCH[5:]) == identity["control_sha"], "control moved")
    merge = sha(pr["merge_commit_sha"])
    require(merge == expected, "expected merge")
    require(ref(gh, f"pull/{number}/merge") == merge == run("git", "rev-parse", "HEAD"), "merge ref")
    require(run("git", "show", "-s", "--format=%P", merge).split() == [base, head], "merge parents")
    tree = sha(run("git", "rev-parse", merge + "^{tree}"))
    require(run("git", "rev-parse", head + "^{tree}") == tree, "head tree")
    delta_scan.sources_for(base, merge, required=True)
    return dict(identity, pr=number, expected_merge_sha=expected, base_sha=base, head_sha=head,
                merge_sha=merge, tree=tree, base_tree=sha(run("git", "rev-parse", base + "^{tree}")))


def verify(target, current):
    require(target == current, "target_changed")


def main(stage):
    env = os.environ
    token = env.pop("GH_TOKEN", "")
    identity = control(env)
    args = request(env)
    if stage == "validate":
        return
    # python -m starts in control. Keep its absolute import path after chdir.
    os.chdir("../source")
    if stage == "scan":
        require(env["PINNED_TARGET"], "missing target")
        delta_scan.main(Path(env["RUNNER_TEMP"]) / "reports", Path(env["RUNNER_TEMP"]) / "result")
        return
    gh = ReadOnlyGitHub(REPOSITORY, token)
    try:
        current = resolve(gh, *args, identity)
        if stage != "resolve":
            verify(json.loads(env["PINNED_TARGET"]), current)
    except Exception:
        raise SystemExit("target_changed or unavailable; merge_authorized=false") from None
    if stage == "resolve":
        with open(env["GITHUB_OUTPUT"], "a") as stream:
            print("target=" + json.dumps(current), file=stream)
    elif stage == "publish":
        save(Path(env["RUNNER_TEMP"]) / "result/diagnostic.json",
             dict(current, verified=["before_build", "before_rescan", "before_publish"],
                  testinfra="not_run", functionality="not_evaluated", formal_ci="HOLD", merge_authorized=False))
    else:
        require(stage == "rescan", "stage")


if __name__ == "__main__":
    main(sys.argv[1])
