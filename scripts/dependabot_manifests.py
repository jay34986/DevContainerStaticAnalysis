"""Extract update evidence from supported manifests without executing PR content."""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import PurePosixPath

import yaml
from yaml.nodes import MappingNode, ScalarNode, SequenceNode

if __package__:
    from .jev_review import ReviewError, package_manifest, requirement_manifest
else:
    from jev_review import ReviewError, package_manifest, requirement_manifest

SHA = re.compile(r"(?!0{40})[0-9a-f]{40}", re.ASCII)
TRIPLET = re.compile(r"(0|[1-9][0-9]{0,15})\.(0|[1-9][0-9]{0,15})\.(0|[1-9][0-9]{0,15})", re.ASCII)
SEMVER_PRE = re.compile(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)-[0-9A-Za-z.-]+")
PEP440_PRE = re.compile(r"(?i)[0-9]+(?:\.[0-9]+)*(?:[-_.]?(?:a|b|rc|alpha|beta|pre|preview|c|dev)[-_.]?[0-9]*)+")
ACTION = re.compile(r"([\w.-]+/[\w.-]+(?:/[\w./-]+)?)@([^\s]+)", re.ASCII)
VERSION_COMMENT = re.compile(r"[ \t]+#[ \t]*(v[0-9][\w.+-]*)[ \t]*")
FROM = re.compile(
    r"[ \t]*FROM[ \t]+(?P<image>[a-z0-9][a-z0-9./_:-]*):"
    r"(?P<ref>[\w][\w.-]*(?:@sha256:[0-9a-f]{64})?)"
    r"(?:[ \t]+AS[ \t]+(?P<stage>[\w-]+))?[ \t]*",
    re.ASCII | re.IGNORECASE,
)

Location = tuple[str, ...]


@dataclass(frozen=True)
class Reference:
    value: str
    comment: str | None = None


@dataclass(frozen=True)
class Manifest:
    entries: dict[Location, Reference]
    remainder: str


def ecosystem(path: str) -> str | None:
    name = PurePosixPath(path).name
    if name == "package.json":
        return "npm"
    if name in {"requirements.txt", "bootstrap-requirements.txt"}:
        return "pip"
    if name == "Dockerfile":
        return "docker"
    if path.startswith(".github/workflows/") and path.endswith((".yml", ".yaml")):
        return "github-actions"
    return None


def mapping(node: yaml.Node) -> dict[str, yaml.Node]:
    if not isinstance(node, MappingNode):
        raise ReviewError("Expected workflow mapping")
    result = {}
    for key, value in node.value:
        if not isinstance(key, ScalarNode) or key.value == "<<" or key.value in result:
            raise ReviewError("Unsupported or duplicate workflow key")
        result[key.value] = value
    return result


def masked(text: str, spans: list[tuple[int, int]], marker="<dependency>") -> str:
    result, previous = [], 0
    for start, end in sorted(spans):
        result.extend((text[previous:start], marker))
        previous = end
    return "".join((*result, text[previous:]))


def action_reference(text: str, node: yaml.Node) -> tuple[str, Reference, list[tuple[int, int]]] | None:
    if not isinstance(node, ScalarNode) or node.style is not None:
        raise ReviewError("Unsupported workflow uses syntax")
    if node.value.startswith(("./", "docker://")):
        return None
    match = ACTION.fullmatch(node.value)
    if not match:
        raise ReviewError("Unsupported workflow uses reference")
    start, end = node.start_mark.index, node.end_mark.index
    if text[start:end] != node.value:
        raise ReviewError("Unsupported folded Action reference")
    spans = [(start + match.start(2), end)] if SHA.fullmatch(match[2]) else []
    line_end = text.find("\n", end)
    if line_end == -1:
        line_end = len(text)
    suffix = text[end:line_end]
    comment = VERSION_COMMENT.fullmatch(suffix)
    if not comment and not suffix.strip() and line_end < len(text):
        start_line = text.rfind("\n", 0, start) + 1
        indentation = re.match(r"[ \t]*", text[start_line:start])[0]
        next_end = text.find("\n", line_end + 1)
        candidate = text[line_end + 1:] if next_end == -1 else text[line_end + 1:next_end]
        if re.match(r"[ \t]*", candidate)[0] == indentation:
            comment = VERSION_COMMENT.fullmatch(candidate)
            if comment:
                end = line_end + 1
    if comment:
        spans.append((end + comment.start(1), end + comment.end(1)))
    return match[1], Reference(match[2], comment[1] if comment else None), spans


def workflow(text: str) -> Manifest:
    # Disallow aliases/anchors and tag directives before composing untrusted YAML.
    for index, event in enumerate(yaml.parse(text, Loader=yaml.BaseLoader)):
        if index >= 50_000:
            raise ReviewError("Workflow YAML event limit reached")
        if getattr(event, "anchor", None) or getattr(event, "tag", None):
            raise ReviewError("Unsupported workflow YAML anchor or tag")
    root = yaml.compose(text, Loader=yaml.BaseLoader)
    pending = [root]
    while pending:
        node = pending.pop()
        if isinstance(node, MappingNode):
            pending.extend(mapping(node).values())
        elif isinstance(node, SequenceNode):
            pending.extend(node.value)
    jobs = mapping(mapping(root)["jobs"])
    entries, spans = {}, []
    for job_id, node in jobs.items():
        job = mapping(node)
        uses = [(("job", job_id), action_reference(text, job["uses"]))] if "uses" in job else []
        if "steps" in job:
            if not isinstance(job["steps"], SequenceNode):
                raise ReviewError("Expected workflow steps")
            steps = [mapping(step) for step in job["steps"].value]
            parsed = [(step, action_reference(text, step["uses"])) for step in steps if "uses" in step]
            counts = Counter((key, step[key].value) for step in steps for key in ("name", "id")
                             if isinstance(step.get(key), ScalarNode))
            refs = Counter(ref[0] for _, ref in parsed if ref)
            for step, ref in parsed:
                if ref is None:
                    continue
                candidates = [(key, step[key].value) for key in ("name", "id")
                              if isinstance(step.get(key), ScalarNode)]
                identity = next((key for key in candidates if counts[key] == 1), None)
                if identity is None:
                    if refs[ref[0]] != 1:
                        raise ReviewError("Ambiguous repeated workflow action")
                    identity = ("action", ref[0])
                uses.append((("job", job_id, "step", *identity), ref))
        for location, parsed_ref in uses:
            if parsed_ref:
                name, ref, ranges = parsed_ref
                entries[(*location, name)] = ref
                spans.extend(ranges)
    return Manifest(entries, masked(text, spans, "\0"))


def dockerfile(text: str) -> Manifest:
    # Scope is literal FROM instructions. Reject alternate escape modes and
    # heredocs, where apparent FROM lines may be part of another instruction.
    if re.search(r"(?im)^\s*#\s*escape\s*=|<<-?\s*['\"]?[\w-]+", text):
        raise ReviewError("Unsupported Dockerfile escape directive or heredoc")
    entries, spans = {}, []
    stage = 0
    lines = re.finditer(r"(?im)^[^\S\n]*FROM\b[^\n]*", text)
    for match in lines:
        declaration = FROM.fullmatch(match[0])
        prior_line = text.rfind("\n", 0, max(0, match.start() - 1)) + 1
        if not declaration or text[prior_line:match.start()].rstrip().endswith("\\"):
            raise ReviewError("Unsupported Dockerfile FROM")
        stage += 1
        entries[(str(stage), declaration["stage"] or "", declaration["image"])] = Reference(declaration["ref"])
        spans.append((match.start() + declaration.start("ref"),
                      match.start() + declaration.end("ref")))
    if not entries:
        raise ReviewError("No literal Dockerfile FROM found")
    return Manifest(entries, masked(text, spans))


def unique_json(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ReviewError("Duplicate package.json key")
    return result


def parse(kind: str, text: str | None) -> Manifest:
    if text is None:
        return Manifest({}, "")
    if kind == "github-actions":
        return workflow(text)
    if kind == "docker":
        return dockerfile(text)
    if kind == "npm":
        json.loads(text, object_pairs_hook=unique_json)
        data, entries = package_manifest(text)
        for section, name in entries:
            del data[section][name]
        return Manifest({key: Reference(value) for key, value in entries.items()}, json.dumps(data, sort_keys=True))

    entries = {}
    for (section, name), value in requirement_manifest(text, describe_unsupported=True).items():
        key = (section, re.sub(r"[-_.]+", "-", name).lower())
        if key in entries:
            raise ReviewError("Duplicate normalized requirement")
        entries[key] = Reference(value)
    remainder = re.sub(r"(?m)^([A-Za-z0-9_.-]+==)[^\r\n]+", r"\1<dependency>", text)
    return Manifest(entries, remainder)


def version_type(kind: str, before: Reference | None, after: Reference | None,
                 versions: tuple[str | None, str | None]) -> tuple[str, bool]:
    a, b = versions
    numeric = [TRIPLET.fullmatch(version or "") for version in versions]
    pre = PEP440_PRE if kind == "pip" else SEMVER_PRE
    zero = any(match and match[1] == "0" for match in numeric) or any(
        v and v.startswith("0.") and pre.fullmatch(v) for v in versions
    )
    if before is None or after is None:
        return ("added" if before is None else "removed"), zero
    if kind == "docker":
        return "unsupported", False
    if a is None or b is None:
        return "unknown", zero
    if not all(numeric):
        return ("prerelease" if any(pre.fullmatch(v) for v in (a, b)) else "unsupported"), zero
    old, new = numeric_version(a), numeric_version(b)
    if new <= old:
        return ("same" if new == old else "downgrade"), zero
    return next(label for i, label in enumerate(("major", "minor", "patch")) if old[i] != new[i]), zero


def numeric_version(version: str) -> tuple[int, ...]:
    return tuple(map(int, version.split(".")))
