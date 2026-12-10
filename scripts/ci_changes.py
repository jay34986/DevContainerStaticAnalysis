"""Select CI jobs for the paths changed by the current GitHub Actions event."""

import os
import re
import subprocess
from collections.abc import Iterable

JOBS = frozenset({"unit", "image", "dockerfile", "actions", "markdown", "shell", "yaml"})


def jobs_for_path(path: str) -> frozenset[str]:
    """Treat unclassified inputs conservatively and union mixed changes."""
    if path.startswith(".github/workflows/") or path in {
        "scripts/ci_changes.py",
        "scripts/ci_pytest.py",
    }:
        return JOBS
    if path.startswith(".devcontainer/"):
        return frozenset({"image", "unit", "dockerfile"})
    if path in {"tests/test_dependency_versions.py", "tests/test_jev_review.py",
                "scripts/jev_review.py", "config/jev-review.json"}:
        return frozenset({"unit"})
    if path.startswith("tests/"):
        return frozenset({"image", "unit"})
    if path == "config/.markdownlint.yml":
        return frozenset({"image", "markdown", "yaml"})
    if path == "config/yamllint_config.yml":
        return frozenset({"image", "yaml"})
    if path == "config/.secretlintrc.json":
        return frozenset({"image"})
    if path == ".github/dependabot.yml":
        return frozenset({"actions", "unit", "yaml"})
    if path.startswith(".githooks/") or path.endswith(".sh"):
        return frozenset({"shell"})
    if path.startswith(".github/prompts/") and path.endswith(".md"):
        return frozenset()
    if path.endswith(".md"):
        return frozenset({"markdown"})
    if path in {"LICENSE", ".gitignore"} or path.startswith("images/"):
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
