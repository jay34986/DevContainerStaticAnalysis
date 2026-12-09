"""Read image pins and interpret the output of the installed tools."""

import json
import re
from pathlib import Path

DEVCONTAINER = Path(__file__).resolve().parents[1] / ".devcontainer"
NUMBER = r"(?:0|[1-9][0-9]*)"
TRIPLE = rf"{NUMBER}\.{NUMBER}\.{NUMBER}"
RELEASE = rf"{NUMBER}(?:\.{NUMBER})*"
PRESET = "@secretlint/secretlint-rule-preset-recommend"
NODE_BIN = "/opt/node/node_modules/.bin"
ARG_NAMES = {
    "ACTIONLINT_VERSION": "actionlint",
    "GHALINT_VERSION": "ghalint",
    "HADOLINT_VERSION": "hadolint",
    "SHELLCHECK_VERSION": "shellcheck",
    "AWSCLI_VERSION": "aws",
}

# Commands are independent of the expected values, including the path used
# for each npm installation. Packages without a CLI expose installed metadata.
COMMANDS = {
    "actionlint": "actionlint --version",
    "ghalint": "ghalint -v",
    "hadolint": "hadolint --version",
    "shellcheck": "shellcheck --version",
    "aws": "aws --version",
    "cfn-lint": "cfn-lint --version",
    "yamllint": "yamllint --version",
    "uv": "uv --version",
    "pip": "python3.14 -m pip --version",
    "pipx": "pipx --version",
    "setuptools": "python3.14 -c \"from importlib.metadata import version; print(version('setuptools'))\"",
    "markdownlint-cli2": f"{NODE_BIN}/markdownlint-cli2 --version",
    "secretlint": f"{NODE_BIN}/secretlint --version",
    PRESET: f"node -p \"require('/opt/node/node_modules/{PRESET}/package.json').version\"",
    "npm": f"{NODE_BIN}/npm --version",
    "system-npm": "/usr/bin/npm --version",
}


def unique_map(pairs):
    """Reject duplicate JSON keys and conflicting pins even if values agree."""
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError(f"Duplicate declaration: {name}")
        result[name] = value
    return result


def expected_versions(directory=DEVCONTAINER):
    """Read exact pins from the same build inputs consumed by the image."""
    package = json.loads((directory / "package.json").read_text(), object_pairs_hook=unique_map)
    if not isinstance(package, dict) or not isinstance(package.get("dependencies"), dict):
        raise ValueError("Expected a dependencies object in package.json")
    pairs = []
    for name, value in package["dependencies"].items():
        if not isinstance(value, str) or not re.fullmatch(TRIPLE, value):
            raise ValueError(f"Invalid npm pin for {name}: {value!r}")
        pairs.append((name, value))

    for filename in ("requirements.txt", "bootstrap-requirements.txt"):
        for raw in (directory / filename).read_text().splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            match = re.fullmatch(rf"([a-zA-Z0-9_.-]+)==({RELEASE})", line)
            if not match:
                raise ValueError(f"Invalid pin in {filename}: {line!r}")
            pairs.append(match.groups())

    dockerfile = (directory / "Dockerfile").read_text()
    for arg, tool in ARG_NAMES.items():
        definitions = re.findall(rf"(?m)^[ \t]*(?i:ARG)[ \t]+{arg}\b(.*)$", dockerfile)
        if len(definitions) != 1 or not re.fullmatch(rf"={TRIPLE}", definitions[0].rstrip()):
            raise ValueError(f"Expected one exact Dockerfile ARG {arg}, got {definitions!r}")
        pairs.append((tool, definitions[0].strip()[1:]))

    rpm_pins = re.findall(r"(?m)^\s*nodejs[0-9]+-npm-([^\s]+)[ \t]+\\$", dockerfile)
    if len(rpm_pins) != 1 or not re.fullmatch(TRIPLE, rpm_pins[0]):
        raise ValueError(f"Expected one pinned npm RPM, got {rpm_pins!r}")
    pairs.append(("system-npm", rpm_pins[0]))

    result = unique_map(pairs)
    if result.keys() != COMMANDS.keys():
        raise ValueError(f"Missing or unsupported dependencies: {sorted(result.keys() ^ COMMANDS.keys())}")
    return result


VERSION_GROUP = rf"({TRIPLE})"
RELEASE_GROUP = rf"({RELEASE})"
OUTPUT_FORMATS = {
    "actionlint": rf"{VERSION_GROUP}(?:\ninstalled by [^\n]+)?(?:\nbuilt with [^\n]+)?",
    "ghalint": rf"ghalint version {VERSION_GROUP}",
    "hadolint": rf"Haskell Dockerfile Linter {VERSION_GROUP}",
    "shellcheck": rf"ShellCheck - [^\n]+\nversion: {VERSION_GROUP}\nlicense: [^\n]+\nwebsite: [^\n]+",
    "aws": rf"aws-cli/{VERSION_GROUP} Python/[0-9.]+ Linux/\S+ exe/\S+",
    "cfn-lint": rf"cfn-lint {RELEASE_GROUP}",
    "yamllint": rf"yamllint {RELEASE_GROUP}",
    "uv": rf"uv {RELEASE_GROUP}(?: \([^()\n]+\))?",
    "pip": rf"pip {RELEASE_GROUP} from [^\n]+ \(python [0-9.]+\)",
    "pipx": RELEASE_GROUP,
    "setuptools": RELEASE_GROUP,
    "markdownlint-cli2": (
        rf"markdownlint-cli2 v{VERSION_GROUP} \(markdownlint v{TRIPLE}\)"
        r"(?:\nFinding: [^\n]+\nLinting: [^\n]+\nSummary: [^\n]+)?"
    ),
    "secretlint": VERSION_GROUP,
    PRESET: VERSION_GROUP,
    "npm": VERSION_GROUP,
    "system-npm": VERSION_GROUP,
}


def installed_version(name, stdout):
    """Extract the tool's own version, excluding runtime and bundled versions."""
    match = re.fullmatch(OUTPUT_FORMATS[name], stdout.strip())
    if not match:
        raise ValueError(f"Unexpected {name} version output: {stdout!r}")
    return match[1]
