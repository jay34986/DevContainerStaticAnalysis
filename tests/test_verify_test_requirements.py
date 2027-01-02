"""Offline control checkout tests. No venv creation or package installation."""

import json
import os
from pathlib import Path
import subprocess
from unittest.mock import Mock

import pytest

from scripts import verify_test_requirements as verify

COMMON = ("pytest==1.2.3", "pytest-testinfra==4.5.6")
DATA = ("\n".join(COMMON) + "\n").encode()


def git(root, *args):
    return subprocess.check_output(["git", "-C", root, *args], env={"PATH": os.defpath}, text=True).strip()


@pytest.fixture
def control(tmp_path, monkeypatch):
    root = tmp_path / "control"
    path = root / ".github" / verify.FILE
    path.parent.mkdir(parents=True)
    path.write_bytes(DATA)
    git(root, "init", "-q")
    git(root, "add", ".github")
    git(root, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "-c", "commit.gpgSign=false", "commit", "-qm", "fixture")
    sha = git(root, "rev-parse", "HEAD")
    runner = tmp_path / "runner"
    runner.mkdir()
    source = tmp_path / "source" / ".github" / verify.FILE
    source.parent.mkdir(parents=True)
    source.write_bytes(b"-r untrusted.txt\n")
    monkeypatch.chdir(source.parents[1])
    monkeypatch.setenv("RUNNER_TEMP", str(runner))
    monkeypatch.setenv("GIT_DIR", str(source.parent))
    monkeypatch.setattr(verify, "CONTROL", root)
    monkeypatch.setattr(verify, "execute", Mock(side_effect=AssertionError("unexpected process")))
    return path, sha, runner


def test_verify(control):
    _, sha, _ = control
    assert verify.verify(sha)[0] == COMMON
    assert verify.main(["verify", sha.upper()]) == 0
    verify.execute.assert_not_called()


@pytest.mark.parametrize("sha", ["", "1234567", "0" * 39, "1" * 41, "g" * 40, "0" * 40, "a" * 40 + "\n"])
def test_bad_sha(control, sha):
    assert verify.main(["common", sha]) == 1
    verify.execute.assert_not_called()


@pytest.mark.parametrize("bad", ["missing", "executable", "link", "gitlink", "parent", "type",
                                 "duplicate", "object", "blob", "size", "git-failure"])
def test_git(control, monkeypatch, bad):
    _, sha, _ = control
    real = verify.git

    def corrupt(*args):
        data = real(*args)
        if args[0] == "ls-tree":
            if args[-1] == ".github" and bad == "parent":
                return data.replace(b"040000 tree", b"120000 blob")
            if args[-1] == verify.FILE:
                return {"missing": b"", "duplicate": data * 2, "type": data.replace(b"blob", b"tree"),
                        "executable": data.replace(b"100644", b"100755"),
                        "link": data.replace(b"100644", b"120000"),
                        "gitlink": data.replace(b"100644 blob", b"160000 commit")}.get(bad, data)
        if args[0] == "cat-file":
            if bad == "git-failure":
                raise subprocess.CalledProcessError(1, args)
            if bad == "blob" and args[1] == "blob":
                return DATA.replace(b"1", b"2")
            if bad == "object" and args[1] == "-t":
                return b"tag\n"
            if bad == "size" and args[1] == "-s":
                return b"4097\n"
        return data

    monkeypatch.setattr(verify, "git", corrupt)
    assert verify.main(["common", sha]) == 1
    verify.execute.assert_not_called()


@pytest.mark.parametrize("bad", ["missing", "file", "parent", "directory", "fifo", "exec", "content", "read"])
def test_checkout(control, monkeypatch, bad):
    path, sha, runner = control
    if bad == "parent":
        path.parent.rename(runner / "other")
        path.parent.symlink_to(runner / "other")
    elif bad == "exec":
        path.chmod(0o744)
    elif bad == "content":
        path.write_bytes(DATA.replace(b"1", b"2"))
    elif bad == "read":
        read = os.read

        def replace(fd, size):
            data = read(fd, size)
            if data == DATA:
                path.unlink()
                path.write_bytes(DATA)
            return data

        monkeypatch.setattr(os, "read", replace)
    else:
        path.unlink()
        if bad == "file":
            (runner / "other").write_bytes(DATA)
            path.symlink_to(runner / "other")
        if bad == "directory":
            path.mkdir()
        if bad == "fifo":
            os.mkfifo(path)
    assert verify.main(["common", sha]) == 1
    verify.execute.assert_not_called()


@pytest.mark.parametrize("bad", [
    b"", DATA[:-1], DATA + b"\n", DATA + b"# comment\n", b"\xef\xbb\xbf" + DATA,
    DATA.replace(b"\n", b"\r\n"), DATA.replace(b"1", b"\0"), DATA.replace(b"1", b"\xff"),
    DATA.replace(b"1", b"\t"), DATA * 2, b"x" * 4097, DATA.splitlines(True)[0],
    DATA.replace(b"pytest-testinfra", b"pytest"), DATA.replace(b"pytest", b"unknown", 1),
    b"".join(reversed(DATA.splitlines(True))),
    *[(line + "\n" + COMMON[1] + "\n").encode() for line in (
        "pytest", "pytest>=1.2.3", "pytest==1.2.*", "pytest==1.2", "pytest==1.2.3.4",
        "pytest==1.2.3 # comment", "pytest==1.2.3; python_version>'3'", "pytest[x]==1.2.3",
        "pytest @ https://example.invalid/pkg", "git+https://example.invalid/repo", "./local",
        "file:///local", "-e ./local", "-r other", "-c other", "--index-url https://example.invalid",
        "--extra-index-url x", "--trusted-host x", "--find-links x", "pytest==1.2.3\\")],
])
def test_syntax(bad):
    with pytest.raises(ValueError):
        verify.pins(bad)


def stub_install(control, monkeypatch, specs, failure=None):
    path, sha, runner = control
    commands = []
    for key in ("PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL", "PIP_CONFIG_FILE", "PIP_TRUSTED_HOST",
                "PIP_CONSTRAINT", "PIP_REQUIREMENT", "PIP_FIND_LINKS", "PYTHONPATH", "PYTHONHOME",
                "PYTHONSTARTUP", "PYTEST_ADDOPTS", "GITHUB_TOKEN", "HTTPS_PROXY", "REQUESTS_CA_BUNDLE"):
        monkeypatch.setenv(key, "untrusted")

    def execute(args, *, cwd, env, check, **kwargs):
        assert check and Path(cwd).parent == runner
        assert env == {"HOME": cwd, "TMPDIR": cwd, "PATH": os.defpath, "PIP_CONFIG_FILE": os.devnull}
        assert args[1:3] == ["-I", "-m"]
        commands.append(args)
        site = runner / "ci-venv/lib/python3.12/site-packages"
        if args[3] == "venv":
            site.mkdir(parents=True)
            if failure == "replace":
                path.unlink()
                path.write_bytes(DATA)
            return
        assert args[0] == str(runner / "ci-venv/bin/python")
        assert args[3:8] == ["pip", "--isolated", "--disable-pip-version-check", "--no-input", "--no-cache-dir"]
        if failure == args[8]:
            raise subprocess.CalledProcessError(1, args)
        if args[8] == "check":
            return
        assert args[8:12] == ["install", "--quiet", "--report", "-"]
        assert args[-len(specs):] == list(specs)
        assert "-r" not in args and str(path) not in args
        if failure == "late":
            path.write_bytes(b"-r untrusted.txt\n")
        if "--target" in args:
            site = runner / "test-deps"
        report = []
        transitive = ("pluggy==1.0.0",) if COMMON[0] in specs else ()
        for spec in (*specs, *transitive):
            name, version = spec.split("==")
            requested = spec in specs or failure == "extra"
            info = dict(name=name, version=version)
            if name == "pytest" and failure != "unrelated":
                info["requires_dist"] = ["pluggy>=1"]
            report.append(dict(metadata=info, requested=requested, is_direct=failure == "url"))
            if failure == "missing" and spec == specs[0]:
                continue
            folder = site / (name.replace("-", "_") + "-" + version + ".dist-info")
            folder.mkdir()
            if failure == "version":
                version = "0.0.0"
            (folder / "METADATA").write_text(f"Name: {name}\nVersion: {version}\n")
        return subprocess.CompletedProcess(args, 0, stdout=json.dumps(dict(version="1", install=report)))

    monkeypatch.setattr(verify, "execute", execute)
    return commands


@pytest.mark.parametrize("mode,specs", [
    ("common", COMMON), ("native-target", COMMON),
    ("common-plus-pyyaml", (*COMMON, "PyYAML==6.0.3")), ("pyyaml-only", ("PyYAML==6.0.3",)),
])
def test_install(control, monkeypatch, mode, specs):
    _, sha, runner = control
    calls = stub_install(control, monkeypatch, specs)
    assert verify.main([mode, sha]) == 0
    options = calls[1][12:-len(specs)]
    if mode == "native-target":
        assert options == ["--target", str(runner / "test-deps"), "--only-binary=:all:",
                           "--platform", "any", "--python-version", "3.14"]
        assert len(calls) == 2
    else:
        assert options == [] and len(calls) == 3 and calls[-1][-1] == "check"


@pytest.mark.parametrize("failure", ["replace", "late", "install", "check", "version", "missing",
                                     "extra", "unrelated", "url"])
def test_failures(control, monkeypatch, failure):
    _, sha, _ = control
    calls = stub_install(control, monkeypatch, COMMON, failure)
    assert verify.main(["common", sha]) == (0 if failure == "late" else 1)
    if failure == "replace":
        assert len(calls) == 1 and calls[0][3] == "venv"
    if failure == "late":
        assert calls[1][-2:] == list(COMMON)


def test_native_python_version(control, monkeypatch):
    _, sha, _ = control
    calls = stub_install(control, monkeypatch, COMMON)
    verify.run("native-target", sha)
    install = calls[1]
    assert install.count("--python-version") == 1
    assert install[install.index("--python-version") + 1] == "3.14"


def test_existing_target(control):
    _, sha, runner = control
    (runner / "test-deps").mkdir()
    assert verify.main(["native-target", sha]) == 1
    verify.execute.assert_not_called()


def test_committed_option(control):
    path, _, _ = control
    path.write_bytes(DATA + b"--find-links ./source\n")
    root = path.parents[1]
    git(root, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "-c", "commit.gpgSign=false", "commit", "-qam", "invalid pins")
    assert verify.main(["common", git(root, "rev-parse", "HEAD")]) == 1
    verify.execute.assert_not_called()


@pytest.mark.parametrize("bad", ["relative", "control", "venv"])
def test_unsafe_destination(control, monkeypatch, bad):
    path, sha, runner = control
    if bad == "venv":
        (runner / "ci-venv").symlink_to(path.parent)
    else:
        monkeypatch.setenv("RUNNER_TEMP", "relative" if bad == "relative" else str(path.parent))
    assert verify.main(["pyyaml-only", sha]) == 1
    verify.execute.assert_not_called()
