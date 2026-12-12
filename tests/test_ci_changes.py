"""Exercise the required-job plan against representative changes and Git history."""

import subprocess

import pytest
from scripts.ci_changes import JOBS, changed_paths, select_jobs


@pytest.mark.parametrize(
    ("paths", "expected"),
    [
        ([".devcontainer/requirements.txt"], {"image", "unit", "dockerfile"}),
        ([".devcontainer/bootstrap-requirements.txt"], {"image", "unit", "dockerfile"}),
        ([".devcontainer/Dockerfile"], {"image", "unit", "dockerfile"}),
        ([".devcontainer/package.json"], {"image", "unit", "dockerfile"}),
        ([".devcontainer/setup.sh"], {"image", "unit", "dockerfile", "shell"}),
        (["tests/helper.sh"], {"image", "unit", "shell"}),
        (["tests/README.md"], {"image", "unit", "markdown"}),
        ([".devcontainer/README.md"], {"image", "unit", "dockerfile", "markdown"}),
        (["tests/test_dependency_versions.py"], {"unit"}),
        (["tests/test_jev_review.py"], {"unit"}),
        (["config/merge-policy.json"], {"unit"}),
        (["scripts/merge_policy.py"], {"unit"}),
        (["tests/test_merge_policy.py"], {"unit"}),
        (["scripts/dependency_versions.py"], {"image", "unit"}),
        (["scripts/generate_readme.py"], {"unit"}),
        (["tests/test_generate_readme.py"], {"unit"}),
        (["tests/docker_image_test.py"], {"image", "unit"}),
        (["tests/linter_behavior.py"], {"image", "unit"}),
        (["tests/fixtures/new-fixture.txt"], {"image", "unit"}),
        (["config/.markdownlint.yml"], {"image", "markdown", "unit", "yaml"}),
        (["config/yamllint_config.yml"], {"image", "yaml"}),
        (["config/.secretlintrc.json"], {"image"}),
        ([".github/workflows/PRValidation.yml"], JOBS),
        (["scripts/ci_changes.py"], JOBS),
        ([".github/dependabot.yml"], {"actions", "unit", "yaml"}),
        ([".githooks/pre-push"], {"shell"}),
        ([".githooks/README.md"], {"shell", "markdown"}),
        (["README.md"], {"markdown", "unit"}),
        ([".github/prompts/example.md", "images/example.png"], set()),
        ([".github/prompts/nested/prompt.md", "LICENSE", ".gitignore"], set()),
        (["images/README.md", "images/setup.sh"], {"markdown", "shell"}),
        (["README.md", "tests/test_jev_review.py", "config/.secretlintrc.json"], {"image", "markdown", "unit"}),
        (["unknown.file"], JOBS),
        ([], set()),
    ],
)
def test_job_selection(paths: list[str], expected: set[str]) -> None:
    assert select_jobs(paths) == expected


def test_pr_and_push_diff_use_correct_endpoints(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)

    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], text=True).strip()

    def commit(message: str) -> str:
        git("add", "-A")
        git("commit", "-qm", message)
        return git("rev-parse", "HEAD")

    git("init", "-q")
    git("config", "user.name", "CI tests")
    git("config", "user.email", "ci@example.invalid")
    (tmp_path / "before.txt").write_text("start", encoding="utf-8")
    fork_point = commit("Initial")
    (tmp_path / "base-only.txt").write_text("base", encoding="utf-8")
    base = commit("Changes on base")
    git("switch", "--detach", "-q", fork_point)
    # Exercise deletion, addition, and NUL delimiters with a filename containing a newline.
    (tmp_path / "before.txt").rename(tmp_path / "after\nname.md")
    head = commit("Changes on head")

    assert set(changed_paths(base, head, pull_request=True)) == {"before.txt", "after\nname.md"}
    assert set(changed_paths(base, head, pull_request=False)) == {
        "before.txt",
        "after\nname.md",
        "base-only.txt",
    }


@pytest.mark.parametrize("base", ["bad-ref", "0" * 40])
def test_invalid_diff_refs_fail_closed(base: str) -> None:
    with pytest.raises(ValueError, match="valid nonzero"):
        changed_paths(base, "1" * 40, pull_request=True)


def test_git_failure_does_not_return_empty_diff() -> None:
    with pytest.raises(subprocess.CalledProcessError):
        changed_paths("1" * 40, "2" * 40, pull_request=False)
