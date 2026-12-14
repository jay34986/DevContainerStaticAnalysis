"""Generate the marked DevContainer software inventory in README.md."""

import argparse
import difflib
import re
import stat
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

if __package__:
    from .dependency_versions import PRESET, BuildDefinitions, read_build_definitions
else:
    from dependency_versions import PRESET, BuildDefinitions, read_build_definitions

ROOT = Path(__file__).resolve().parents[1]
BEGIN = "<!-- BEGIN GENERATED SOFTWARE VERSIONS -->"
END = "<!-- END GENERATED SOFTWARE VERSIONS -->"

TOOL_GROUPS = (
    ("Downloaded via curl command", (
        ("actionlint", "actionlint", "Linter for GitHub Actions"),
        ("aws", "awscli", "AWS CLI"),
        ("ghalint", "ghalint", "Linter for GitHub Actions"),
        ("hadolint", "hadolint", "Linter for Dockerfile"),
        ("shellcheck", "shellcheck", "Linter for Bash"),
    )),
    ("Installed via npm command", (
        ("markdownlint-cli2", "markdownlint-cli2", "Linter for Markdown"),
        ("npm", "npm", "Local Node.js package manager in `/opt/node`"),
        ("secretlint", "SecretLint", "Secret detection tool"),
        (PRESET, f"`{PRESET}`", "Recommended rules for SecretLint"),
    )),
    ("Installed via pipx command", (
        ("cfn-lint", "cfn-lint", "Linter for CloudFormation"),
        ("uv", "uv", "Python package and project manager"),
        ("yamllint", "yamllint", "Linter for YAML"),
    )),
    ("Installed via pip command", (
        ("pip", "pip", "Bootstrap package manager for Python tooling"),
        ("pipx", "pipx", "Isolated installer for Python CLI tools"),
        ("setuptools", "setuptools", "Bootstrap build backend for Python tooling"),
    )),
)
RPM_NOTES = {
    "diffutils": "Finding differences between files",
    "findutils": "File search utilities",
    "git": "Git command",
    "glibc-locale-source": "Source for generating locale data",
    "gzip": "Compression tool",
    "jq": "JSON processor",
    "ripgrep": "Fast text search tool",
    "spal-release": "SPAL repository configuration",
    "tar": "Archive tool",
    "tree": "File system tree viewer",
    "unzip": "Decompression tool",
    "which": "Display file path",
    "xz": "Compression tool",
}


def rpm_note(name: str) -> str:
    if re.fullmatch(r"nodejs[0-9]+-npm", name):
        return "System Node.js package manager (`/usr/bin/npm`)"
    if re.fullmatch(r"nodejs[0-9]+", name):
        return "Node.js runtime"
    if re.fullmatch(r"python[0-9]+\.[0-9]+-pip", name):
        return "OS-provided pip for Python"
    if re.fullmatch(r"python[0-9]+\.[0-9]+", name):
        return "Python runtime"
    return RPM_NOTES.get(name, "")


def render_inventory(definitions: BuildDefinitions) -> str:
    lines = [
        "## DevContainer Base Image",
        "",
        f"- `{definitions.base_image}`",
        "  - Using Amazon Linux 2023 minimal image for the runtime stage",
        "  - Using `dnf` as package manager",
        "",
        "## Software Explicitly Installed in DevContainer",
        "",
        "The tables list versions requested by the build definitions. RPM releases and builds within",
        "those versions, unpinned packages, transitive dependencies, and libraries bundled by tools",
        "are resolved by the build or by upstream tools.",
        "",
    ]
    for heading, tools in TOOL_GROUPS:
        lines.extend((f"### {heading}", "", "| Software | Version | Notes |", "| --- | ---: | --- |"))
        for key, name, notes in tools:
            lines.append(f"| {name} | {definitions.tool_versions[key]} | {notes} |")
        lines.append("")

    lines.extend(("### Installed via dnf command", "", "| Package Name | Version | Notes |", "| --- | ---: | --- |"))
    for name, version in sorted(definitions.rpm_versions.items()):
        lines.append(f"| {name} | {version or 'Resolved at build time'} | {rpm_note(name)} |")
    return "\n".join(lines)


def replace_inventory(readme: str, inventory: str) -> str:
    if readme.count(BEGIN) != 1 or readme.count(END) != 1:
        raise ValueError("README must contain exactly one BEGIN and one END software version marker")
    start = re.search(rf"^{re.escape(BEGIN)}(\r?\n)", readme, re.MULTILINE)
    end = re.search(rf"^{re.escape(END)}(?=\r?\n|$)", readme, re.MULTILINE)
    if start is None or end is None or start.end() > end.start():
        raise ValueError("README software version markers must be on separate lines in BEGIN, END order")
    newline = start[1]
    return readme[:start.end()] + newline + inventory.replace("\n", newline) + newline * 2 + readme[end.start():]


def write_readme(path: Path, content: str) -> None:
    mode = stat.S_IMODE(path.stat().st_mode)
    stream = NamedTemporaryFile(dir=path.parent, prefix=".readme-", delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(content.encode("utf-8"))
        temp.chmod(mode)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--check", action="store_true", help="fail if README differs from generated output")
    modes.add_argument("--validate", action="store_true", help="validate inputs and render without checking for drift")
    parser.add_argument("--print", action="store_true", help="write the rendered README to stdout with --validate")
    args = parser.parse_args()
    if args.print and not args.validate:
        parser.error("--print requires --validate")

    path = ROOT / "README.md"
    try:
        current = path.read_bytes().decode("utf-8")
        expected = replace_inventory(current, render_inventory(read_build_definitions()))
        if args.check and current != expected:
            diff = difflib.unified_diff(
                current.splitlines(keepends=True), expected.splitlines(keepends=True),
                fromfile="README.md", tofile="README.md (generated)",
            )
            sys.stdout.writelines(diff)
            print("README is out of date. Run python3 scripts/generate_readme.py.", file=sys.stderr)
            return 1
        if args.print:
            sys.stdout.buffer.write(expected.encode("utf-8"))
        elif not (args.check or args.validate) and current != expected:
            write_readme(path, expected)
    except (OSError, ValueError) as exc:
        print(f"README generation failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
