"""Verify control pins before source checkout on a fresh Linux runner.

Run python3 -I scripts/verify_test_requirements.py MODE CONTROL_SHA.
The caller authenticates the event, this script, and RUNNER_TEMP. Install
modes reserve ci-venv (and test-deps for native-target) under RUNNER_TEMP.
Discard the job's outputs on any failure.
"""

import argparse
import hashlib
from importlib import metadata
import json
import os
from pathlib import Path
import re
import stat
import subprocess
from subprocess import run as execute
import sys
import tempfile

CONTROL = Path(__file__).resolve().parents[1]
FILE = "requirements-test.txt"
LIMIT = 4096
YAML = "PyYAML==6.0.3"
MODES = ("verify", "common", "native-target", "common-plus-pyyaml", "pyyaml-only")
VERSION = rb"[0-9]+\.[0-9]+\.[0-9]+"
PINS = re.compile(rb"pytest==" + VERSION + rb"\npytest-testinfra==" + VERSION + rb"\n")


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def git(*args):
    # Never discover a parent repository or inherit GIT_DIR / replacement refs.
    return subprocess.check_output(
        ["git", "--no-replace-objects", "--git-dir=.git", *args], cwd=CONTROL,
        env={"PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1", "GIT_NO_LAZY_FETCH": "1"},
    )


def entry(tree, name, kind):
    row = git("ls-tree", "-z", tree, "--", name)
    match = re.fullmatch(kind + rb" ([0-9a-f]{40})\t" + re.escape(name.encode()) + rb"\0", row)
    require(match, "unexpected Git entry for " + name)
    return match[1].decode()


def pins(data):
    require(len(data) <= LIMIT and PINS.fullmatch(data), "invalid test pins")
    return tuple(data.decode("ascii").splitlines())


def identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def checkout(blob):
    """Pin the directory and file descriptors and check their names again after reading."""
    parent = CONTROL / ".github"
    directory = parent.lstat()
    require(stat.S_ISDIR(directory.st_mode), "invalid .github directory")
    flags = os.O_RDONLY | os.O_NOFOLLOW
    dfd = os.open(parent, flags | os.O_DIRECTORY)
    try:
        require(identity(os.fstat(dfd)) == identity(directory), "directory changed")
        before = os.stat(FILE, dir_fd=dfd, follow_symlinks=False)
        require(stat.S_ISREG(before.st_mode) and not before.st_mode & 0o111
                and before.st_size == len(blob), "invalid requirements file")
        fd = os.open(FILE, flags | os.O_NONBLOCK, dir_fd=dfd)
        try:
            require(identity(os.fstat(fd)) == identity(before), "file replaced")
            require(os.read(fd, LIMIT + 1) == blob, "blob mismatch")
            require(identity(os.fstat(fd)) == identity(before)
                    == identity(os.stat(FILE, dir_fd=dfd, follow_symlinks=False)), "file changed")
        finally:
            os.close(fd)
        require(identity(parent.lstat()) == identity(directory), "directory replaced")
        return identity(directory), identity(before)
    finally:
        os.close(dfd)


def verify(sha):
    require(re.fullmatch("[0-9a-fA-F]{40}", sha), "invalid control SHA")
    sha = sha.lower()
    require(git("rev-parse", "--verify", "HEAD") == (sha + "\n").encode()
            and git("cat-file", "-t", sha) == b"commit\n", "wrong control commit")
    tree = entry(sha, ".github", b"040000 tree")
    oid = entry(tree, FILE, b"100644 blob")
    size = int(git("cat-file", "-s", oid))
    require(0 < size <= LIMIT, "invalid blob size")
    blob = git("cat-file", "blob", oid)
    header = f"blob {size}\0".encode()
    require(len(blob) == size and hashlib.sha1(header + blob, usedforsecurity=False).hexdigest() == oid,
            "wrong Git blob")
    return pins(blob), checkout(blob)


def canonical(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def inventory(folder):
    found = {}
    for dist in metadata.distributions(path=[str(folder)]):
        name = canonical(dist.metadata["Name"])
        require(name not in found, "duplicate distribution")
        found[name] = dist.version
    return found


def check_install(specs, report, baseline, installed):
    expected = {canonical(name): version for name, version in (s.split("==") for s in specs)}
    requested = {}
    planned = baseline.copy()
    dependencies = {}
    require(report["version"] == "1", "unknown pip report")
    for item in report["install"]:
        info = item["metadata"]
        name = canonical(info["name"])
        require(name not in planned and item["is_direct"] is False, "unexpected distribution")
        planned[name] = info["version"]
        # Check reachability by distribution name. pip resolves markers and versions.
        dependencies[name] = set()
        for requirement in info.get("requires_dist", []):
            match = re.match(r"[A-Za-z0-9_.-]+", requirement)
            require(match, "invalid dependency metadata")
            dependencies[name].add(canonical(match[0]))
        if item["requested"] is True:
            requested[name] = info["version"]
        else:
            require(item["requested"] is False and name not in {"pytest", "pytest-testinfra", "pyyaml"},
                    "unexpected dependency")
    reachable = set(requested)
    pending = list(requested)
    while pending:
        for name in dependencies[pending.pop()] - reachable:
            if name in dependencies:
                reachable.add(name)
                pending.append(name)
    require(reachable == dependencies.keys(), "unrelated distribution")
    require(requested == expected and installed == planned, "installed packages differ from plan")


def run(mode, sha):
    require(mode in MODES, "unknown mode")
    common, snapshot = verify(sha)
    if mode == "verify":
        return
    specs = common
    if mode == "common-plus-pyyaml":
        specs += (YAML,)
    elif mode == "pyyaml-only":
        specs = (YAML,)

    root = Path(os.environ["RUNNER_TEMP"])
    require(root.is_absolute() and root.resolve(strict=True) == root and not root.is_relative_to(CONTROL),
            "invalid runner temp")
    venv = root / "ci-venv"
    venv.mkdir(mode=0o700)
    native = mode == "native-target"
    options = []
    if native:
        folder = root / "test-deps"
        folder.mkdir(mode=0o700)
        options = ["--target", str(folder), "--only-binary=:all:",
                   "--platform", "any", "--python-version", "3.14"]
    with tempfile.TemporaryDirectory(dir=root) as home:
        env = {"HOME": home, "PATH": os.defpath, "PIP_CONFIG_FILE": os.devnull, "TMPDIR": home}
        execute([sys.executable, "-I", "-m", "venv", str(venv)], cwd=home, env=env, check=True)
        python = venv / "bin/python"
        pip = [str(python), "-I", "-m", "pip", "--isolated", "--disable-pip-version-check",
               "--no-input", "--no-cache-dir"]
        if not native:
            folder, = (venv / "lib").glob("python*/site-packages")
        baseline = inventory(folder)
        require(baseline.keys() <= (set() if native else {"pip", "setuptools"}), "unexpected initial packages")
        require(verify(sha) == (common, snapshot), "control changed")
        result = execute([*pip, "install", "--quiet", "--report", "-", *options, *specs],
                         cwd=home, env=env, check=True, stdout=subprocess.PIPE)
        check_install(specs, json.loads(result.stdout), baseline, inventory(folder))
        if not native:  # pip check cannot see a separate --target under -I.
            execute([*pip, "check"], cwd=home, env=env, check=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=MODES)
    parser.add_argument("control_sha")
    args = parser.parse_args(argv)
    try:
        run(args.mode, args.control_sha)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.CalledProcessError) as exc:
        print(f"Test dependency verification failed ({type(exc).__name__})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
