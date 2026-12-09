"""Test module for verifying the Docker image configuration and installed tools."""

import subprocess

import pytest
import testinfra
from testinfra.host import Host

from dependency_versions import COMMANDS, expected_versions, installed_version


@pytest.fixture(scope="session")
def host() -> Host:
    """Create a Docker container for testing and yield the host object."""
    image_name = "dev-container:test"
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
        yield testinfra.get_host("docker://" + docker_id)
    finally:
        # テスト後に必ずコンテナを削除
        subprocess.call([docker_bin, "rm", "-f", docker_id])  # noqa: S603


@pytest.fixture(scope="session")
def versions() -> dict[str, str]:
    """Read the pins once for this image test run."""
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
