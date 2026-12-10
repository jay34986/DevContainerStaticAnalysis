"""Deterministic inputs and expected diagnostics for the image's linters."""

from dataclasses import dataclass


@dataclass(frozen=True)
class LinterCase:
    """Describe one CLI invocation and a valid and invalid input for it."""

    name: str
    command: tuple[str, ...]
    filename: str
    valid: str
    invalid: str
    violation_rc: int
    diagnostic: str
    config: str | None = None


CFN_TEMPLATE = """\
Resources:
  Bucket:
    Type: AWS::S3::Bucket
    Properties:
      {property_name}: example-fixture-bucket
"""
WORKFLOW_PATH = ".github/workflows/check.yml"
WORKFLOW = """\
name: Linter fixture
on: push
permissions:
  contents: read
jobs:
  check:
    runs-on: ubuntu-latest
    timeout-minutes: 5
    steps:
      - uses: actions/checkout@de0fac2e4500dabe0009e67214ff5f5447ce83dd
        with:
          persist-credentials: false
"""

# Both valid lines hit the repository's 140-column limit and exceed the
# default limits. The invalid Markdown line adds a word beyond the limit.
YAML_DOCUMENT = "---\nmessage: {}\n"
MARKDOWN_DOCUMENT = "# Linter fixture\n\n{}\n"

# The payload resembles a PEM key to SecretLint, but encodes invalid ASN.1
# and contains no key material. Build it at runtime so repository scans don't
# mistake the test source for a leaked key.
PEM_LABEL = "PRIVATE KEY"
DUMMY_PEM = f"-----BEGIN {PEM_LABEL}-----\nMI{'0' * 126}\n-----END {PEM_LABEL}-----\n"

LINTER_CASES = (
    LinterCase(
        "cfn-lint",
        ("cfn-lint", "--format", "parseable", "template.yml"),
        "template.yml",
        CFN_TEMPLATE.format(property_name="BucketName"),
        CFN_TEMPLATE.format(property_name="BucketNmae"),
        2,
        r":E3002:.*\bBucketNmae\b",
    ),
    LinterCase(
        "actionlint",
        ("actionlint", "-color=false", WORKFLOW_PATH),
        WORKFLOW_PATH,
        WORKFLOW,
        WORKFLOW.replace(
            "    timeout-minutes:",
            "    needs: missing\n    timeout-minutes:",
        ),
        1,
        r'needs job "missing".*\[job-needs\]',
    ),
    LinterCase(
        "ghalint",
        ("ghalint", "--log-color", "never", "run"),
        WORKFLOW_PATH,
        WORKFLOW,
        WORKFLOW.replace("de0fac2e4500dabe0009e67214ff5f5447ce83dd", "v6"),
        1,
        r"\bpolicy_name=action_ref_should_be_full_length_commit_sha\b",
    ),
    LinterCase(
        "hadolint",
        ("hadolint", "--no-color", "Dockerfile"),
        "Dockerfile",
        "FROM alpine:3.22\n",
        "FROM alpine:latest\n",
        1,
        r"^Dockerfile:1 DL3007\b",
    ),
    LinterCase(
        "shellcheck",
        ("shellcheck", "--format=gcc", "--norc", "script.sh"),
        "script.sh",
        '#!/bin/sh\nprintf "%s\\n" "$1"\n',
        '#!/bin/sh\nprintf "%s\\n" $1\n',
        1,
        r"^script\.sh:2:.*\[SC2086\]",
    ),
    LinterCase(
        "yamllint",
        (
            "yamllint",
            "--format",
            "parsable",
            "--config-file",
            "yamllint_config.yml",
            "sample.yml",
        ),
        "sample.yml",
        YAML_DOCUMENT.format("a" * 131),
        YAML_DOCUMENT.format("a" * 132),
        1,
        r"^sample\.yml:2:.*\[error\].*\(line-length\)",
        config="yamllint_config.yml",
    ),
    LinterCase(
        "markdownlint-cli2",
        ("markdownlint-cli2", "--config", ".markdownlint.yml", "sample.md"),
        "sample.md",
        MARKDOWN_DOCUMENT.format("word " * 27 + "words"),
        MARKDOWN_DOCUMENT.format("word " * 28 + "word"),
        1,
        r"^sample\.md:3:.*\bMD013/line-length\b",
        config=".markdownlint.yml",
    ),
    LinterCase(
        "secretlint",
        (
            "secretlint",
            "--secretlintrc",
            ".secretlintrc.json",
            "--no-color",
            "--no-terminalLink",
            "sample.txt",
        ),
        "sample.txt",
        "This fixture contains only public information.\n",
        DUMMY_PEM,
        1,
        r"\[PrivateKey\].*@secretlint/secretlint-rule-privatekey\b",
        config=".secretlintrc.json",
    ),
)
