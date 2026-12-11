"""Exercise README generation with copied inputs and no Docker or network."""

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from scripts.generate_readme import BEGIN, END, ROOT


def replace_rpm(dockerfile, name, token):
    return re.sub(rf"(?m)^(    ){re.escape(name)}(?:-[0-9.]+)?(?=\s)", rf"\g<1>{token}", dockerfile)


@pytest.fixture
def checkout(tmp_path):
    root = tmp_path / "checkout"
    files = (
        "README.md",
        "scripts/dependency_versions.py",
        "scripts/generate_readme.py",
        ".devcontainer/Dockerfile",
        ".devcontainer/package.json",
        ".devcontainer/requirements.txt",
        ".devcontainer/bootstrap-requirements.txt",
    )
    for file in files:
        path = root / file
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / file, path)
    return root


def generate(checkout: Path, *args: str):
    return subprocess.run(
        [sys.executable, str(checkout / "scripts/generate_readme.py"), *args],
        cwd=checkout.parent,
        capture_output=True,
        text=True,
        timeout=10,
    )


def test_generate_updates_pins_and_preserves_handwritten_bytes(checkout):
    readme = checkout / "README.md"
    prefix = f"# Handwritten introduction\r\n\r\n{BEGIN}\r\n".encode()
    suffix = f"{END}\r\n\r\nHandwritten ending without a newline".encode()
    original = prefix + b"\r\nStale content\r\n\r\n" + suffix
    readme.write_bytes(original)

    requirements = checkout / ".devcontainer/requirements.txt"
    lines = requirements.read_text().splitlines()
    requirements.write_text("\n".join(
        "cfn-lint==99.0.1" if line.startswith("cfn-lint==") else line for line in lines
    ) + "\n")

    dockerfile = checkout / ".devcontainer/Dockerfile"
    contents = dockerfile.read_text()
    contents = replace_rpm(contents, "git", "git")
    contents = replace_rpm(contents, "jq", "jq-99.0.2")
    contents = re.sub(r"(?m)^FROM \S+$", "FROM example.com/amazonlinux:test-tag", contents)
    dockerfile.write_text(contents)

    validation = generate(checkout, "--validate")
    assert validation.returncode == 0, validation.stderr
    assert readme.read_bytes() == original

    drift = generate(checkout, "--check")
    assert drift.returncode == 1
    assert "-Stale content" in drift.stdout
    assert "+| cfn-lint | 99.0.1 |" in drift.stdout
    assert readme.read_bytes() == original

    result = generate(checkout)
    assert result.returncode == 0, result.stderr
    updated = readme.read_bytes()
    assert updated.startswith(prefix)
    assert updated.endswith(suffix)
    assert b"\n" not in updated.removeprefix(prefix).removesuffix(suffix).replace(b"\r\n", b"")
    assert b"| git | Resolved at build time |" in updated
    assert b"| jq | 99.0.2 |" in updated
    assert b"`example.com/amazonlinux:test-tag`" in updated

    result = generate(checkout, "--check")
    assert result.returncode == 0, result.stdout + result.stderr
    assert generate(checkout).returncode == 0
    assert readme.read_bytes() == updated


def test_new_runtime_rpms_are_rendered_and_builder_rpms_are_excluded(checkout):
    dockerfile = checkout / ".devcontainer/Dockerfile"
    contents = dockerfile.read_text().replace("RUN dnf update -y", "RUN dnf install -y builder-test-tool\nRUN dnf update -y", 1)
    dockerfile.write_text(contents + "\nRUN dnf install -y wget test-tool-1.2.3\n")

    result = generate(checkout, "--validate", "--print")
    assert result.returncode == 0, result.stderr
    assert "| wget | Resolved at build time |" in result.stdout
    assert "| test-tool | 1.2.3 |" in result.stdout
    assert "builder-test-tool" not in result.stdout


@pytest.mark.parametrize("instruction", [
    'RUN echo "Installing packages"; dnf install -y wget',
    'RUN echo "Installing packages" && dnf install -y wget',
    'RUN dnf install -y wget || dnf install -y curl',
    'RUN if true; then dnf install -y wget; fi',
    'RUN ["/usr/bin/dnf", "install", "-y", "wget"]',
    'RUN <<EOF\ndnf install -y wget\nEOF',
    'RUN /usr/bin/dnf-3 install -y wget',
    'RUN dnf install -y $EXTRA_RPMS',
    'RUN dnf install -y wget-1.2-3',
    'RUN dnf install -y tool-2-compat',
])
def test_unsupported_runtime_rpm_commands_fail_without_writing(checkout, instruction):
    dockerfile = checkout / ".devcontainer/Dockerfile"
    dockerfile.write_text(dockerfile.read_text() + "\n" + instruction + "\n")
    readme = checkout / "README.md"
    original = readme.read_bytes()

    for mode in ((), ("--check",), ("--validate", "--print")):
        result = generate(checkout, *mode)
        assert result.returncode == 1
        assert "Unsupported Dockerfile RPM" in result.stderr
        assert result.stdout == ""
        assert readme.read_bytes() == original


@pytest.mark.parametrize("markers", [
    END, BEGIN, f"{BEGIN}\n{BEGIN}\n{END}", f"{BEGIN}\n{END}\n{END}",
    f"{END}\n{BEGIN}", f"text {BEGIN}\n{END}",
])
@pytest.mark.parametrize("mode", [(), ("--check",), ("--validate",)])
def test_invalid_markers_fail_without_writing(checkout, markers, mode):
    readme = checkout / "README.md"
    readme.write_text(markers)
    result = generate(checkout, *mode)
    assert result.returncode == 1
    assert "marker" in result.stderr
    assert readme.read_text() == markers


@pytest.mark.parametrize(("filename", "transform", "diagnostic"), [
    ("package.json", lambda text: text.replace('"npm":', '"npm": "^1.2.3", "npm":'), "Duplicate declaration"),
    ("requirements.txt", lambda text: text + "\nuv>=1.2.3\n", "Invalid pin"),
    ("bootstrap-requirements.txt", lambda text: text.replace("pip==", "unknown=="), "Missing or unsupported"),
    ("Dockerfile", lambda text: text + "\nFROM ${BASE}\n", "tagged base image"),
    ("Dockerfile", lambda text: replace_rpm(text, "jq", "git"), "Duplicate declaration"),
])
def test_invalid_definitions_fail_without_writing(checkout, filename, transform, diagnostic):
    manifest = checkout / ".devcontainer" / filename
    manifest.write_text(transform(manifest.read_text()))
    readme = checkout / "README.md"
    original = readme.read_bytes()
    for mode in ((), ("--check",), ("--validate",)):
        result = generate(checkout, *mode)
        assert result.returncode == 1
        assert diagnostic in result.stderr
        assert readme.read_bytes() == original
