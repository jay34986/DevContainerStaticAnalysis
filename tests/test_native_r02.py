"""Offline contracts for the trusted Testinfra runner, independent of workflow rollout."""

from importlib.metadata import requires, version
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from unittest.mock import Mock

from packaging.requirements import Requirement
import pytest

from scripts import delta_evidence, integrated, native_image as native
from scripts.dependabot_triage import ReviewError

PINS = Path(".github/requirements-test.txt")
DIRS = ("tests", "scripts", ".devcontainer", "config")
ROOT_FILES = ("conftest.py", "pytest.toml", ".pytest.toml", "pytest.ini", ".pytest.ini",
              "pyproject.toml", "tox.ini", "setup.cfg")


def test_dependency_pins():
    assert stat.S_ISREG(PINS.lstat().st_mode)
    assert PINS.read_bytes() == b"pytest==9.2.0\npytest-testinfra==10.2.2\n"


def test_dependency_compatibility():
    runner, plugin = (Requirement(line) for line in PINS.read_text().splitlines())
    assert version(plugin.name) in plugin.specifier
    deps = [Requirement(item) for item in requires(plugin.name)]
    assert "9.2.0" in runner.specifier
    assert any(dep.name == "pytest" and "9.2.0" in dep.specifier for dep in deps)


def test_suite_input_contract():
    assert native.SUITE_DIRS == ("tests", "scripts")
    assert native.SUITE_FILES == ROOT_FILES


def test_git_failure(tmp_path):
    with pytest.raises(subprocess.CalledProcessError):
        native.test_origin("absent", "missing", tmp_path)


@pytest.mark.parametrize("path", [".devcontainer/package.json", "config/one", "tests/docker_image_test.py",
                                  "scripts/dependency_versions.py", *ROOT_FILES])
def test_suite_selection(tmp_path, path):
    def git(*args):
        return subprocess.check_output(["git", "-C", tmp_path, *args], text=True).strip()

    git("init", "-q")
    empty = git("write-tree")
    file = tmp_path / path
    file.parent.mkdir(exist_ok=True)
    file.write_text("original")
    git("add", path)
    base = git("write-tree")
    file.write_text("changed")
    git("add", path)
    changed = git("write-tree")
    file.unlink()
    git("add", path)
    deleted = git("write-tree")
    assert native.test_origin(base, base, tmp_path) == "control"
    assert native.test_origin(empty, empty, tmp_path) == "control"
    expected = "control" if path.startswith((".devcontainer/", "config/")) else "source"
    for before, after in ((empty, base), (base, changed), (base, deleted)):
        assert native.test_origin(before, after, tmp_path) == expected
        assert integrated.test_origin(before, after, tmp_path) == expected


@pytest.fixture
def suite(tmp_path, monkeypatch):
    source = tmp_path / "source"
    for name in DIRS:
        (source / name).mkdir(parents=True)
    (tmp_path / "evidence").mkdir()
    image = "sha256:" + "a" * 64
    native.save(tmp_path / "native.json", dict(arch="arm64", image=image))
    for key, value in dict(SOURCE_ROOT=str(source), TEST_IMAGE=image, CONTROL_SHA="base", EXPECTED_SHA="merge").items():
        monkeypatch.setenv(key, value)
    command = Mock(side_effect=["pytest.ini", "container", image, "exited 0"])
    process = Mock()
    monkeypatch.setattr(native, "run", command)
    monkeypatch.setattr(native, "subprocess", Mock(run=process, STDOUT=subprocess.STDOUT))
    return source, image, command, process


def collect_probe(root):
    # Only run a fixed synthetic suite. Never execute anything from the source checkout.
    probe = root / "tests/test_probe.py"
    probe.parent.mkdir(exist_ok=True)
    probe.write_text("def test_probe(): pass\n")
    return subprocess.run(
        [sys.executable, "-I", "-B", "-m", "pytest", "--collect-only", "-p", "no:cacheprovider",
         "--confcutdir=.", "tests/test_probe.py"],
        cwd=root, env={"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}, capture_output=True, text=True, timeout=30)


@pytest.mark.parametrize("deleted", ROOT_FILES)
def test_deleted_input(tmp_path, suite, deleted):
    source, image, command, _ = suite
    image_root = tmp_path / "image/src"
    image_root.mkdir(parents=True)
    stale = image_root / deleted
    section = {"setup.cfg": "tool:pytest", "pyproject.toml": "tool.pytest.ini_options"}.get(deleted, "pytest")
    stale.write_text("raise RuntimeError('stale plugin')" if deleted == "conftest.py"
                     else f'[{section}]\nminversion = "999.0"\n' if deleted.endswith(".toml")
                     else f"[{section}]\nminversion = 999.0\n")
    command.side_effect = [deleted, "container", image, "exited 0"]
    native.test_merge("arm64", tmp_path)
    create = command.call_args_list[1].args
    opts = create[:create.index("--entrypoint")]
    binds = [opts[i + 1].split(":") for i, arg in enumerate(opts) if arg == "-v"]
    visible = next((Path(host) for host, target, _ in binds if target == "/src"), image_root)
    assert visible == tmp_path / "test-src"
    assert all(target != f"/src/{deleted}" for _, target, _ in binds)
    assert set(visible.iterdir()) == {visible / name for name in DIRS}
    assert all(path.is_dir() and not path.is_symlink() and not any(path.iterdir()) for path in visible.iterdir())
    assert not (source / deleted).exists()
    before = collect_probe(image_root)
    if deleted == "conftest.py":
        assert before.returncode != 0 and "stale plugin" in before.stderr
    elif deleted in ("pytest.toml", ".pytest.toml") and pytest.version_tuple[0] < 9:
        # Older pytest does not discover these two names. The mount checks still apply.
        assert before.returncode == 0
    else:
        assert before.returncode != 0 and "999.0" in before.stderr
    after = collect_probe(visible)
    assert after.returncode == 0, after.stderr
    assert "test_probe" in after.stdout


def assert_no_success(root):
    assert not (root / "evidence/test-image").exists()
    assert "test_origin" not in json.loads((root / "native.json").read_text())


@pytest.mark.parametrize("case", ["control", "source", "wrong", "failed", "missing", "deleted",
                                  "link", "dangling", "directory", "fifo", "nonzero"])
def test_isolation(tmp_path, suite, case):
    source, image, command, process = suite
    files = () if case == "missing" else ROOT_FILES
    for name in files:
        (source / name).write_text("raise AssertionError('untrusted source')")
    config = source / "pytest.ini"
    if case in ("deleted", "link", "dangling", "directory", "fifo"):
        config.unlink()
        if case in ("link", "dangling"):
            config.symlink_to(tmp_path / ("native.json" if case == "link" else "absent"))
        elif case == "directory":
            config.mkdir()
        elif case == "fifo":
            os.mkfifo(config)
    diff = "" if case == "control" else "tests/example.py" if case == "missing" else "pytest.ini"
    command.side_effect = [diff, "container", "other" if case == "wrong" else image,
                           "exited 1" if case == "failed" else "exited 0"]
    if case in ("link", "dangling", "directory", "fifo"):
        with pytest.raises(ValueError, match="test input"):
            native.test_merge("arm64", tmp_path)
        assert command.call_count == 1 and command.call_args.args[0] == "git"
        process.assert_not_called()
        return
    if case == "nonzero":
        start = ["docker", "start", "-a", "container"]
        process.side_effect = [subprocess.CompletedProcess(start, 17), subprocess.CompletedProcess([], 0)]
        with pytest.raises(subprocess.CalledProcessError) as error:
            native.test_merge("arm64", tmp_path)
        assert error.value.returncode == 17 and error.value.cmd == start
        assert process.call_count == 2 and process.call_args_list[0].args == (start,)
        process.assert_called_with(["docker", "rm", "-f", "container"], check=True)
        assert_no_success(tmp_path)
        return
    if case in ("wrong", "failed"):
        with pytest.raises(ValueError, match="source"):
            native.test_merge("arm64", tmp_path)
        assert_no_success(tmp_path)
        process.assert_called_with(["docker", "rm", "-f", "container"], check=True)
        if case == "wrong":
            process.assert_called_once_with(["docker", "rm", "-f", "container"], check=True)
        return
    native.test_merge("arm64", tmp_path)
    origin = "control" if case == "control" else "source"
    assert json.loads((tmp_path / "native.json").read_text())["test_origin"] == origin
    git = command.call_args_list[0].args
    assert git[:3] == ("git", "-C", source)
    assert "--no-renames" in git
    paths = set(git[git.index("--") + 1:])
    assert paths == {"tests", "scripts", *ROOT_FILES}
    args = ["-m", "pytest", "-p", "scripts.ci_pytest", "-o", "addopts=", "-v", "tests/docker_image_test.py"]
    if case == "control":
        assert command.call_count == 1
        process.assert_called_once_with([sys.executable, *args], check=True)
        return
    if case == "deleted":
        files = tuple(name for name in files if name != "pytest.ini")
    assert {p.name for p in (tmp_path / "test-src").iterdir()} == {*DIRS, *files}
    mounts = ["-v", f"{tmp_path}/test-src:/src:ro"]
    for name in ("tests", "scripts", ".devcontainer", "config", *files):
        mounts.extend(["-v", f"{source / name}:/src/{name}:ro"])
    assert command.call_args_list[1].args == (
        "docker", "create", "--network=none", "--cap-drop=ALL", "--security-opt=no-new-privileges",
        *mounts, "-v", f"{tmp_path}/test-deps:/deps:ro", "-w", "/src",
        "-e", "PYTHONPATH=/deps", "-e", "LOCAL_IMAGE_TEST=1", "-e", "PYTEST_ADDOPTS=",
        "--entrypoint", "python3.14", image, "-B", *args)
    assert [call.args[0] for call in process.call_args_list] == [
        ["docker", "start", "-a", "container"], ["docker", "rm", "-f", "container"]]
    assert (tmp_path / "evidence/test-image").read_text() == image


@pytest.mark.parametrize("kind", ["directory", "file", "symlink"])
def test_mask_root_safety(tmp_path, suite, kind):
    source, _, command, process = suite
    mask = tmp_path / "test-src"
    if kind == "directory":
        mask.mkdir()
    elif kind == "file":
        mask.touch()
    else:
        mask.symlink_to(source)
    with pytest.raises(FileExistsError):
        native.test_merge("arm64", tmp_path)
    assert command.call_count == 1
    process.assert_not_called()
    assert_no_success(tmp_path)


@pytest.mark.parametrize("name", DIRS)
@pytest.mark.parametrize("kind", ["missing", "symlink", "file"])
def test_required_directory(tmp_path, suite, name, kind):
    source, _, command, process = suite
    path = source / name
    path.rmdir()
    if kind == "symlink":
        path.symlink_to(tmp_path / "evidence")
    elif kind == "file":
        path.touch()
    with pytest.raises(ValueError, match="test input"):
        native.test_merge("arm64", tmp_path)
    assert command.call_count == 1
    process.assert_not_called()
    assert_no_success(tmp_path)


def test_stat_error(tmp_path, suite, monkeypatch):
    source, _, command, process = suite
    original = Path.lstat

    def denied(path):
        if path == source / "tox.ini":
            raise PermissionError(path)
        return original(path)

    monkeypatch.setattr(Path, "lstat", denied)
    with pytest.raises(PermissionError):
        native.test_merge("arm64", tmp_path)
    assert command.call_count == 1
    process.assert_not_called()
    assert_no_success(tmp_path)


@pytest.mark.parametrize("field", ["arch", "image"])
def test_invalid_subject(tmp_path, suite, field):
    _, image, command, process = suite
    data = dict(arch="arm64", image=image)
    data[field] = "other"
    native.save(tmp_path / "native.json", data)
    with pytest.raises(ValueError, match="test image"):
        native.test_merge("arm64", tmp_path)
    command.assert_not_called()
    process.assert_not_called()
    assert_no_success(tmp_path)


@pytest.mark.parametrize("stage", ["image", "status"])
def test_inspect_failure(tmp_path, suite, stage):
    _, image, command, process = suite
    error = subprocess.CalledProcessError(1, ["docker", "inspect"])
    command.side_effect = ["pytest.ini", "container", *([image] if stage == "status" else []), error]
    with pytest.raises(subprocess.CalledProcessError) as caught:
        native.test_merge("arm64", tmp_path)
    assert caught.value is error
    assert command.call_args.args[:2] == ("docker", "inspect")
    assert process.call_count == (1 if stage == "image" else 2)
    process.assert_called_with(["docker", "rm", "-f", "container"], check=True)
    assert_no_success(tmp_path)


def test_origin_comparison_consistency(tmp_path, monkeypatch):
    # Exercise the actual merge-side rejection before CPU/SBOM verification.
    folder = tmp_path / "evidence"
    folder.mkdir()
    names = ("native.json", "inventory.json", "source.json", "input.sha256", "syft.yaml", "syft.txt", "test-image")
    for name in names:
        (folder / name).write_text("fixture")
    (tmp_path / "sbom.json").write_text("fixture")
    (folder / "input.sha256").write_text("hash sbom.json")
    native.save(folder / "native.json", dict(image="image", config_digest="image", test_origin="control"))
    subject = dict(base_sha="base", checkout_sha="merge")
    hashes = {"sbom.json": "hash", **{f"evidence/{name}": "hash" for name in names}}
    native.save(folder / "metadata.json", dict(subject, arch="arm64", hashes=hashes))
    monkeypatch.setattr(integrated.scan, "sha256", lambda path: "hash")
    monkeypatch.setattr(integrated.native_reports, "verify_native", Mock())
    diff = Mock(return_value=".pytest.toml")
    monkeypatch.setattr(native, "run", diff)
    with pytest.raises(ValueError, match="^test origin$"):
        integrated.validate(tmp_path, "arm64", subject, {}, "merge", "hash")
    args = diff.call_args.args
    boundary = args.index("--")
    assert args[boundary - 2:boundary] == ("base", "merge")


def test_rule_identity_change(tmp_path, monkeypatch):
    config = json.loads(delta_evidence.delta.CONFIG.read_text())
    scan = delta_evidence.scan
    current = delta_evidence.rules(config)
    original = scan.sha256
    with monkeypatch.context() as patch:
        patch.setattr(scan, "sha256", lambda path: "0" * 64 if path == Path("scripts/native_image.py") else original(path))
        old = delta_evidence.rules(config)
    assert old["comparison"] != current["comparison"]
    assert dict(old, comparison=current["comparison"]) == current
    target = dict(base_sha="base")
    result = tmp_path / "vulnerability-delta"
    result.mkdir()
    native.save(result / "delta.json", dict(identity=target, rules=old))
    monkeypatch.setattr(scan, "git_dockerfile", lambda commit: ("blob", scan.DOCKERFILE.read_bytes()))

    def replay(*args):
        delta_evidence.replay(tmp_path, target, {}, {}, config, None, None)

    with pytest.raises(ReviewError, match="^evaluation context$"):
        replay()
    monkeypatch.setattr(delta_evidence, "verify", replay)
    row = dict(gates={})
    delta_evidence.observe(None, row, "base", None, None, None)
    gate = row["gates"]["vulnerability_delta"]
    assert gate["structure"] == "invalid" and gate["status"] == "unknown"
    assert row["merge_authorized"] is False
