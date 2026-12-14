"""Offline tests for pins, CLI formats, and the image version comparison."""

import json
import shutil
from types import SimpleNamespace

import pytest

import docker_image_test
from scripts.dependency_versions import (
    COMMANDS,
    DEVCONTAINER,
    PRESET,
    expected_versions,
    installed_version,
)


@pytest.fixture
def manifests(tmp_path):
    for name in ("Dockerfile", "requirements.txt", "bootstrap-requirements.txt", "package.json"):
        shutil.copyfile(DEVCONTAINER / name, tmp_path / name)
    return tmp_path


@pytest.mark.parametrize(
    ("name", "file", "prefix"),
    [
        ("npm", "package.json", ""),
        ("cfn-lint", "requirements.txt", "cfn-lint=="),
        ("pip", "bootstrap-requirements.txt", "pip=="),
        ("shellcheck", "Dockerfile", "ARG SHELLCHECK_VERSION="),
        ("system-npm", "Dockerfile", "nodejs24-npm-"),
    ],
)
def test_manifest_alone_changes_expectation(manifests, name, file, prefix):
    before = expected_versions(manifests)
    path = manifests / file
    if file == "package.json":
        package = json.loads(path.read_text())
        package["dependencies"][name] = "99.0.1"
        path.write_text(json.dumps(package))
    else:
        path.write_text(path.read_text().replace(prefix + before[name], prefix + "99.0.1"))
    assert expected_versions(manifests) == {**before, name: "99.0.1"}


@pytest.mark.parametrize(
    ("file", "addition"),
    [
        ("requirements.txt", "cfn-lint>=1.2"),
        ("requirements.txt", "uv==0.1.0"),
        ("requirements.txt", "some-new-tool==1.0"),
        ("bootstrap-requirements.txt", "pip==1.0rc1"),
        ("Dockerfile", "ARG SHELLCHECK_VERSION"),
        ("Dockerfile", "ARG AWSCLI_VERSION=1.2.3"),
    ],
)
def test_reject_unsupported_or_duplicate_pin(manifests, file, addition):
    with (manifests / file).open("a") as stream:
        stream.write("\n" + addition + "\n")
    with pytest.raises(ValueError):
        expected_versions(manifests)


@pytest.mark.parametrize("deps", ['"npm":"^1.2.3"', '"npm":"1.2.3","npm":"1.2.3"', '"npm":null', ''])
def test_reject_invalid_npm_dependencies(manifests, deps):
    (manifests / "package.json").write_text('{"dependencies":{' + deps + '}}')
    with pytest.raises(ValueError):
        expected_versions(manifests)


def test_reject_tools_swapped_between_pip_and_pipx_manifests(manifests):
    pipx = manifests / "requirements.txt"
    bootstrap = manifests / "bootstrap-requirements.txt"
    pipx_text = pipx.read_text()
    pipx.write_text(bootstrap.read_text())
    bootstrap.write_text(pipx_text)

    with pytest.raises(ValueError, match=r"Missing or unsupported dependencies in requirements\.txt"):
        expected_versions(manifests)


@pytest.mark.parametrize(
    ("name", "output"),
    [
        ("actionlint", "1.2.3\ninstalled by downloading from release page\nbuilt with go1.9"),
        ("ghalint", "ghalint version 1.2.3"),
        ("hadolint", "Haskell Dockerfile Linter 1.2.3"),
        ("shellcheck", "ShellCheck - shell script analysis tool\nversion: 1.2.3\nlicense: GPL\nwebsite: url"),
        ("aws", "aws-cli/1.2.3 Python/3.14.5 Linux/6.10 exe/aarch64"),
        ("cfn-lint", "cfn-lint 1.2.3"),
        ("yamllint", "yamllint 1.2.3"),
        ("uv", "uv 1.2.3 (aarch64-unknown-linux-gnu)"),
        ("pip", "pip 1.2.3 from /tmp/site-packages/pip (python 3.14)"),
        ("markdownlint-cli2", "markdownlint-cli2 v1.2.3 (markdownlint v9.8.7)"),
        *((name, "1.2.3\n") for name in ("npm", "system-npm", "pipx", "setuptools", "secretlint", PRESET)),
    ],
)
def test_exact_cli_version(name, output):
    assert installed_version(name, output) == "1.2.3"


@pytest.mark.parametrize(
    ("name", "output"),
    [
        ("npm", ""), ("npm", "01.2.3"), ("secretlint", "1.2.3-beta"),
        ("ghalint", "another tool version 1.2.3"),
        ("markdownlint-cli2", "markdownlint v1.2.3"),
        ("aws", "Python/1.2.3 Linux/6.10"), ("actionlint", "1.2.3\n1.2.4"),
        ("shellcheck", "version: 1.2.3\nversion: 1.2.4"),
    ],
)
def test_reject_unknown_output(name, output):
    with pytest.raises(ValueError):
        installed_version(name, output)


@pytest.mark.parametrize(("rc", "output"), [(127, ""), (0, "1.2.30"), (0, "11.2.3")])
def test_image_check_detects_missing_or_wrong_binary(rc, output):
    host = SimpleNamespace(run=lambda _: SimpleNamespace(rc=rc, stdout=output, stderr="missing binary"))
    with pytest.raises(AssertionError):
        docker_image_test.test_installed_version(host, {"npm": "1.2.3"}, "npm")


def test_npm_installations_use_distinct_executables():
    assert COMMANDS["npm"].startswith("/opt/node/node_modules/.bin/npm ")
    assert COMMANDS["system-npm"].startswith("/usr/bin/npm ")
