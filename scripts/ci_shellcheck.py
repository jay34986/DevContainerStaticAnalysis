"""Emit NUL-delimited tracked shell scripts for ShellCheck."""

import os
import subprocess
import sys
from pathlib import Path

SHELLS = {b"ash", b"bash", b"dash", b"ksh", b"sh"}


def is_shell_script(path: Path) -> bool:
    """Recognize shell shebangs, including extensionless Git hooks."""
    if path.is_symlink() or not path.is_file():
        return False
    with path.open("rb") as source:
        first_line = source.readline(4096)
    if not first_line.startswith(b"#!"):
        return path.name.endswith(".sh")

    interpreter = first_line[2:].split()
    if interpreter and os.path.basename(interpreter[0]) == b"env":
        interpreter = interpreter[1:]
        if interpreter[:1] in ([b"-S"], [b"--split-string"]):
            interpreter = interpreter[1:]
    return bool(interpreter and os.path.basename(interpreter[0]) in SHELLS)


def main() -> None:
    tracked = subprocess.check_output(["git", "ls-files", "-z", "--", ".githooks/", "*.sh"])
    for filename in tracked.split(b"\0"):
        if filename and is_shell_script(Path(os.fsdecode(filename))):
            sys.stdout.buffer.write(filename + b"\0")


if __name__ == "__main__":
    main()
