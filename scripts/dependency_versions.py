"""Read image pins and interpret the output of the installed tools."""

import json
import re
from dataclasses import dataclass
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
NPM_TOOLS = {"markdownlint-cli2", "npm", "secretlint", PRESET}
PYTHON_MANIFEST_TOOLS = {
    "requirements.txt": {"cfn-lint", "uv", "yamllint"},
    "bootstrap-requirements.txt": {"pip", "pipx", "setuptools"},
}
RPM_COMMAND = re.compile(r"(?<![\w.-])(?:dnf(?:-?[345])?|microdnf|yum)(?![\w.-])")
RPM_NAME = r"[a-zA-Z0-9][a-zA-Z0-9._+]*(?:-[a-zA-Z0-9._+]+)*"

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


@dataclass(frozen=True)
class BuildDefinitions:
    base_image: str
    rpm_versions: dict[str, str | None]
    tool_versions: dict[str, str]


def _runtime_stage(dockerfile):
    # Collapse the Dockerfile's line continuations before reading instructions.
    instructions = re.sub(r"(?m)^[ \t]*#.*\n", "", dockerfile)
    logical_lines = re.sub(r"\\[ \t]*\n[ \t]*", " ", instructions)
    stages = list(re.finditer(r"(?im)^[ \t]*FROM[ \t]+(.*)$", logical_lines))
    stage = stages[-1] if stages else None
    image = re.fullmatch(
        r"([a-z0-9][a-z0-9./_:-]*:[\w][\w.-]*(?:@sha256:[0-9a-f]{64})?)"
        r"(?:[ \t]+(?i:AS)[ \t]+[a-zA-Z0-9_-]+)?[ \t]*",
        stage[1] if stage else "",
        re.ASCII,
    )
    if not image:
        raise ValueError("Expected a literal tagged base image in the final Dockerfile FROM")
    return image[1], logical_lines[stage.end():]


def _runtime_rpms(runtime_stage):
    """Read literal dnf install commands in the final stage's shell-form RUN chains."""
    pairs = []
    for line in runtime_stage.splitlines():
        if not RPM_COMMAND.search(line):
            continue
        instruction = re.fullmatch(r"[ \t]*(?i:RUN)[ \t]+(.+)", line)
        if not instruction:
            raise ValueError(f"Unsupported Dockerfile RPM command outside a shell-form RUN: {line.strip()}")
        for command in instruction[1].split("&&"):
            command = command.strip()
            if re.fullmatch(r"dnf\s+(?:update\s+-y|clean\s+all)", command):
                continue
            install = re.fullmatch(r"dnf(?:\s+--releasever=[\w.-]+)?\s+install\s+-y\s+([^;&|<>]+)", command)
            if not install:
                raise ValueError(f"Unsupported Dockerfile RPM command: {command}")
            for token in install[1].split():
                # This Dockerfile uses NAME or NAME-VERSION with a numeric version.
                name, *pin = re.split(r"-(?=[0-9])", token, maxsplit=1)
                if not re.fullmatch(RPM_NAME, name) or (pin and not re.fullmatch(RELEASE, pin[0])):
                    raise ValueError(f"Unsupported Dockerfile RPM: {token}")
                pairs.append((name, pin[0] if pin else None))
    return unique_map(pairs)


def _require_tools(filename, names, expected):
    if names != expected:
        raise ValueError(f"Missing or unsupported dependencies in {filename}: {sorted(names ^ expected)}")


def read_build_definitions(directory=DEVCONTAINER):
    """Read the final-stage image, explicit RPM installs, and exact tool pins."""
    package = json.loads((directory / "package.json").read_text(encoding="utf-8"), object_pairs_hook=unique_map)
    if not isinstance(package, dict) or not isinstance(package.get("dependencies"), dict):
        raise ValueError("Expected a dependencies object in package.json")
    pairs = []
    for name, value in package["dependencies"].items():
        if not isinstance(value, str) or not re.fullmatch(TRIPLE, value):
            raise ValueError(f"Invalid npm pin for {name}: {value!r}")
        pairs.append((name, value))
    _require_tools("package.json", package["dependencies"].keys(), NPM_TOOLS)

    for filename, tools in PYTHON_MANIFEST_TOOLS.items():
        manifest_pins = []
        for raw in (directory / filename).read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            match = re.fullmatch(rf"([a-zA-Z0-9_.-]+)==({RELEASE})", line)
            if not match:
                raise ValueError(f"Invalid pin in {filename}: {line!r}")
            manifest_pins.append(match.groups())
        pins = unique_map(manifest_pins)
        _require_tools(filename, pins.keys(), tools)
        pairs.extend(pins.items())

    dockerfile = (directory / "Dockerfile").read_text(encoding="utf-8")
    for arg, tool in ARG_NAMES.items():
        definitions = re.findall(rf"(?m)^[ \t]*(?i:ARG)[ \t]+{arg}\b(.*)$", dockerfile)
        if len(definitions) != 1 or not re.fullmatch(rf"={TRIPLE}", definitions[0].rstrip()):
            raise ValueError(f"Expected one exact Dockerfile ARG {arg}, got {definitions!r}")
        pairs.append((tool, definitions[0].strip()[1:]))

    base_image, runtime_stage = _runtime_stage(dockerfile)
    rpm_versions = _runtime_rpms(runtime_stage)
    npm_rpms = [version for name, version in rpm_versions.items() if re.fullmatch(r"nodejs[0-9]+-npm", name)]
    if len(npm_rpms) != 1 or npm_rpms[0] is None or not re.fullmatch(TRIPLE, npm_rpms[0]):
        raise ValueError(f"Expected one pinned npm RPM, got {npm_rpms!r}")
    pairs.append(("system-npm", npm_rpms[0]))

    result = unique_map(pairs)
    if result.keys() != COMMANDS.keys():
        raise ValueError(f"Missing or unsupported dependencies: {sorted(result.keys() ^ COMMANDS.keys())}")
    return BuildDefinitions(base_image, rpm_versions, result)


def expected_versions(directory=DEVCONTAINER):
    """Read exact versions checked by the installed tool tests."""
    return read_build_definitions(directory).tool_versions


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
