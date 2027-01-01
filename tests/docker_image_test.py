"""Test module for verifying the Docker image configuration and installed tools."""

import os
import re
import shlex
import subprocess
from collections.abc import Iterator
from pathlib import Path, PurePosixPath

import pytest
import testinfra
from scripts.dependency_versions import COMMANDS, expected_versions, installed_version
from linter_behavior import LINTER_CASES, LinterCase
from testinfra.host import Host


@pytest.fixture(scope="session")
def host() -> Host:
    """Create a Docker container for testing and yield the host object."""
    if os.environ.get("LOCAL_IMAGE_TEST") == "1" and "TEST_IMAGE" not in os.environ:
        yield testinfra.get_host("local://")
        return
    image_name = os.environ.get("TEST_IMAGE", "dev-container:test")
    docker_bin = "/usr/bin/docker"
    # コンテナが既に存在しているか確認し、なければ起動
    docker_id = (
        subprocess.check_output(  # noqa: S603
            [
                docker_bin,
                "run",
                "-d",
                "--rm",  # テスト終了後に自動削除
                image_name,
                "sleep",
                "600",  # テスト中にコンテナが終了しないようにする
            ],
        )
        .decode()
        .strip()
    )
    try:
        if "TEST_IMAGE" in os.environ:
            actual = subprocess.check_output(
                [docker_bin, "inspect", "--format", "{{.Image}}", docker_id], text=True,
            ).strip()
            if actual != image_name:
                raise ValueError("Testinfra image mismatch")
            Path(os.environ["RUNNER_TEMP"], "evidence/test-image").write_text(actual)
        yield testinfra.get_host("docker://" + docker_id)
    finally:
        # テスト後に必ずコンテナを削除
        subprocess.call([docker_bin, "rm", "-f", docker_id])  # noqa: S603


@pytest.fixture(scope="session")
def versions() -> dict[str, str]:
    """Read the pins once for this image test run."""
    if "TEST_IMAGE" in os.environ:
        return expected_versions(Path(os.environ["SOURCE_ROOT"]) / ".devcontainer")
    return expected_versions()


@pytest.mark.parametrize("name", COMMANDS)
def test_installed_version(host: Host, versions: dict[str, str], name: str) -> None:
    """Verify the installed tool reports the exact pinned version."""
    cmd = host.run(COMMANDS[name])
    assert cmd.rc == 0, cmd.stderr  # noqa: S101
    assert installed_version(name, cmd.stdout) == versions[name]  # noqa: S101


FILE_MODE_EXECUTABLE = 0o755


def test_binaries_exist(host: Host) -> None:
    """Test if the required binaries exist and have the correct permissions."""
    binaries = [
        "/usr/local/bin/actionlint",
        "/usr/local/bin/ghalint",
        "/usr/local/bin/hadolint",
        "/usr/local/bin/shellcheck",
        "/usr/local/bin/aws",
    ]
    for binary in binaries:
        assert host.file(binary).exists  # noqa: S101
        assert host.file(binary).mode == FILE_MODE_EXECUTABLE  # noqa: S101


@pytest.fixture
def lint_workdir(host: Host) -> Iterator[PurePosixPath]:
    """Create an isolated working directory inside the test container."""
    directory = PurePosixPath(host.check_output("mktemp -d"))
    try:
        yield directory
    finally:
        host.check_output("rm -rf -- %s", str(directory))


@pytest.mark.parametrize("case", LINTER_CASES, ids=lambda case: case.name)
@pytest.mark.parametrize("violation", [False, True], ids=("valid", "violation"))
def test_linter_behavior(
    host: Host,
    lint_workdir: PurePosixPath,
    case: LinterCase,
    *,
    violation: bool,
) -> None:
    """Run the installed CLI and distinguish rule violations from execution errors."""
    fixture = lint_workdir / case.filename
    host.check_output("mkdir -p -- %s", str(fixture.parent))
    host.check_output(
        "printf %%s %s > %s",
        case.invalid if violation else case.valid,
        str(fixture),
    )
    if case.config:
        source = Path(os.environ.get("SOURCE_ROOT", Path(__file__).resolve().parents[1])) / "config" / case.config
        host.check_output(
            "printf %%s %s > %s",
            source.read_text(encoding="utf-8"),
            str(lint_workdir / case.config),
        )

    command = shlex.join(("env", f"HOME={lint_workdir}", "LC_ALL=C", *case.command))
    result = host.run(f"cd %s && {command}", str(lint_workdir))
    output = f"{result.stdout}\n{result.stderr}"
    expected_rc = case.violation_rc if violation else 0
    assert result.rc == expected_rc, output  # noqa: S101
    if violation:
        assert re.search(case.diagnostic, output, re.MULTILINE), output  # noqa: S101


def test_isolated_maintenance_fixture(host: Host) -> None:
    """Check the synthetic stage marker and the runtime isolation from inside the container."""
    import sys

    assert sys.version_info[:2] == (3, 14)
    assert host.file("/stage2b-marker").content_string.strip() == "maintenance"
    status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines())
    assert int(status["NoNewPrivs"]) == 1
    assert all(int(status[name], 16) == 0 for name in ("CapEff", "CapPrm", "CapBnd"))
    assert {entry.name for entry in Path("/sys/class/net").iterdir()} == {"lo"}
    mounts = {fields[1]: fields[3].split(",") for fields in
              (line.split() for line in Path("/proc/mounts").read_text().splitlines())}
    for path in ("/src/tests", "/src/scripts", "/src/config", "/src/.devcontainer", "/deps"):
        assert "ro" in mounts[path]
    assert not Path("/var/run/docker.sock").exists()
    assert not any("evidence" in path or "docker.sock" in path for path in mounts)
    assert not {"GITHUB_TOKEN", "RUNNER_TEMP", "GITHUB_WORKSPACE", "GITHUB_OUTPUT"} & os.environ.keys()
