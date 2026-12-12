"""Select CI jobs for the paths changed by the current GitHub Actions event."""

import os
import re
import subprocess
from collections.abc import Iterable

JOBS = frozenset({"unit", "image", "dockerfile", "actions", "markdown", "shell", "yaml"})

PATH_JOBS = {
    "config/.markdownlint.yml": {"image", "markdown", "unit", "yaml"},
    "config/yamllint_config.yml": {"image", "yaml"},
    "config/.secretlintrc.json": {"image"},
    ".github/dependabot.yml": {"actions", "unit", "yaml"},
    "scripts/jev_review.py": {"unit"},
    "scripts/dependabot_manifests.py": {"unit"},
    "scripts/dependabot_triage.py": {"unit"},
    "scripts/merge_policy.py": {"unit"},
    "config/merge-policy.json": {"unit"},
    "scripts/dependency_versions.py": {"image", "unit"},
    "scripts/generate_readme.py": {"unit"},
    "README.md": {"unit"},
    "config/jev-review.json": {"unit"},
}

UNIT_ONLY_TESTS = {
    "tests/test_dependency_versions.py",
    "tests/test_generate_readme.py",
    "tests/test_jev_review.py",
    "tests/test_dependabot_triage.py",
    "tests/test_merge_policy.py",
    "tests/test_ci_changes.py",
    "tests/test_ci_gate.py",
    "tests/test_ci_pytest.py",
    "tests/test_ci_shellcheck.py",
}


def jobs_for_path(path: str) -> frozenset[str]:
    """Combine directory and lint rules, running every job for unknown paths."""
    if path.startswith(".github/workflows/") or path in {
        "scripts/ci_changes.py",
        "scripts/ci_pytest.py",
        "scripts/ci_shellcheck.py",
    }:
        return JOBS

    jobs = set(PATH_JOBS.get(path, ()))
    if path.startswith(".devcontainer/"):
        jobs.update(("image", "unit", "dockerfile"))
    if path.startswith("tests/"):
        jobs.add("unit")
        if path not in UNIT_ONLY_TESTS:
            jobs.add("image")
    if path.startswith(".githooks/") or path.endswith(".sh"):
        jobs.add("shell")
    markdown = path.endswith(".md")
    prompt = markdown and path.startswith(".github/prompts/")
    if markdown and not prompt:
        jobs.add("markdown")

    if jobs:
        return frozenset(jobs)
    if prompt or path in {"LICENSE", ".gitignore"} or path.startswith("images/"):
        return frozenset()
    return JOBS


def select_jobs(paths: Iterable[str]) -> frozenset[str]:
    """Return the union of required jobs for this change."""
    return frozenset().union(*(jobs_for_path(path) for path in paths))


def changed_paths(base: str, head: str, *, pull_request: bool) -> list[str]:
    """Use Git's three-dot PR diff and two-endpoint push diff."""
    for sha in (base, head):
        if not re.fullmatch(r"[0-9a-f]{40}", sha) or sha == "0" * 40:
            raise ValueError("A valid nonzero base and head commit are required")

    revisions = [f"{base}...{head}"] if pull_request else [base, head]
    diff = subprocess.check_output(
        ["git", "diff", "--name-only", "--no-renames", "--no-ext-diff",
         "--no-textconv", "-z", *revisions, "--"],
    )
    return [os.fsdecode(path) for path in diff.split(b"\0") if path]


def main() -> None:
    event = os.environ["GITHUB_EVENT_NAME"]
    if event == "workflow_dispatch":
        required = JOBS
    elif event in {"push", "pull_request"}:
        required = select_jobs(changed_paths(os.environ["BASE_SHA"], os.environ["HEAD_SHA"],
                                             pull_request=event == "pull_request"))
    else:
        raise ValueError(f"Unsupported event: {event}")

    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as outputs:
        for job in sorted(JOBS):
            print(f"{job}={str(job in required).lower()}", file=outputs)
    print("Required jobs:", ", ".join(sorted(required)) or "none")


if __name__ == "__main__":
    main()
