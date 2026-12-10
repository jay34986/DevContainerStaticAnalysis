"""Verify the files actually passed to ShellCheck."""

import subprocess
import sys
from pathlib import Path

from scripts.ci_changes import jobs_for_path

SELECTOR = Path(__file__).resolve().parents[1] / "scripts" / "ci_shellcheck.py"


def test_shellcheck_selects_tracked_shell_hooks_and_scripts(tmp_path):
    files = {
        ".githooks/pre-commit": b"#!/bin/sh\nexit 0\n",
        ".githooks/pre-push": b"#!/usr/bin/env -S bash -eu\nexit 0\n",
        ".githooks/commit-msg": b"#!/usr/bin/env python3\npass\n",
        ".githooks/pre-rebase": b"#!/bin/dash\nexit 0\n",
        ".githooks/README.md": b"# Hooks\n",
        "scripts/helper script.sh": b"# shellcheck shell=bash\ntrue\n",
        "scripts/python-wrapper.sh": b"#!/usr/bin/python3\npass\n",
    }
    for name, body in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    (tmp_path / ".githooks" / "post-commit").symlink_to("pre-commit")

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    (tmp_path / ".githooks" / "post-merge").write_bytes(b"#!/bin/sh\nexit 0\n")
    output = subprocess.check_output([sys.executable, "-I", SELECTOR], cwd=tmp_path)
    selected = {entry.decode() for entry in output.split(b"\0") if entry}
    assert selected == {
        ".githooks/pre-commit",
        ".githooks/pre-push",
        ".githooks/pre-rebase",
        "scripts/helper script.sh",
    }
    assert all("shell" in jobs_for_path(name) for name in selected)
