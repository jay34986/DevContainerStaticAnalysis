"""Read-only Dependabot triage and deterministic replay of fixed-SHA snapshots."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

import yaml

if __package__:
    from . import dependabot_manifests as manifests
    from .jev_review import ReadOnlyGitHub, ReviewError, dependency_changes, json_object, review_file_allowed
else:
    import dependabot_manifests as manifests
    from jev_review import ReadOnlyGitHub, ReviewError, dependency_changes, json_object, review_file_allowed

SCHEMA = 1
REPO_NAME = r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+"
TAG_NAME = r"v[0-9][A-Za-z0-9.+-]{0,63}"
TEXT_ROLES = ("origin", "head", "develop")
MANIFEST_STATUSES = {"added", "modified", "removed"}
APPLIED = {"same_applied", "newer_applied"}
BASE = "develop"
ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "jay34986/DevContainerStaticAnalysis"
SNAPSHOT_LIMIT = 32_000_000
COMPARE_FILE_LIMIT = 300
PR_LIMIT = 100
PR_FIELDS = ("number", "html_url", "created_at", "updated_at", "state", "draft", "changed_files", "mergeable")
LINTERS = {
    "npm": {"markdownlint-cli2", "secretlint", "@secretlint/secretlint-rule-preset-recommend"},
    "pip": {"cfn-lint", "yamllint"},
}
NPM_LINTER_GROUP = ("@secretlint/secretlint-rule-preset-recommend", "secretlint")
DATA_ERRORS = (ReviewError, AttributeError, KeyError, TypeError, ValueError, RecursionError, yaml.YAMLError)
CLI_ERRORS = (*DATA_ERRORS, OSError)


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise ReviewError(reason)


def sha(value: object) -> str:
    require(isinstance(value, str) and bool(manifests.SHA.fullmatch(value)), "Invalid commit SHA")
    return value


def reason(error: Exception) -> str:
    return str(error) if isinstance(error, ReviewError) else "Malformed API response or manifest"


def relative_path(value: object) -> bool:
    return isinstance(value, str) and all(
        part not in {"", ".", ".."} for part in value.split("/")
    ) and not re.search(r"[\x00-\x1f\x7f]", value)


def eligible(pr: dict, repository: str) -> bool:
    if pr["user"]["login"] != "dependabot[bot]" or pr["state"] != "open":
        return False
    head, base = pr["head"], pr["base"]
    # A deleted fork head can legitimately have a null repository.
    if head["repo"] is None:
        return False
    return all(side["repo"]["full_name"].casefold() == repository.casefold()
               for side in (head, base)) and base["ref"] == BASE


def pr_identity(pr: dict) -> dict:
    fields = {key: pr[key] for key in PR_FIELDS}
    for side in ("base", "head"):
        fields[side] = {"sha": pr[side]["sha"], "ref": pr[side]["ref"], "repo": pr[side]["repo"]["full_name"]}
    fields["author"] = pr["user"]["login"]
    validate_pr(fields, fields["base"]["repo"])
    return fields


def valid_repository(value: object) -> bool:
    return (isinstance(value, str) and bool(re.fullmatch(REPO_NAME, value))
            and all(part not in {".", ".."} for part in value.split("/")))


def validate_pr(pr: dict, repository: str) -> None:
    require(isinstance(pr, dict) and set(pr) == {*PR_FIELDS, "author", "base", "head"}, "Invalid PR metadata")
    require(type(pr["number"]) is int and pr["number"] > 0, "Invalid PR number")
    require(type(pr["changed_files"]) is int and pr["changed_files"] > 0, "Invalid PR file count")
    require(type(pr["draft"]) is bool, "Missing PR draft status")
    require(pr["mergeable"] is None or type(pr["mergeable"]) is bool, "Invalid mergeability")
    require(pr["author"] == "dependabot[bot]" and pr["state"] == "open", "PR is outside Dependabot scope")
    require(isinstance(pr["html_url"], str) and
            pr["html_url"].casefold() == f"https://github.com/{repository}/pull/{pr['number']}".casefold(),
            "PR URL does not match its repository and number")
    dates = [timestamp(pr[field]) for field in ("created_at", "updated_at")]
    require(dates[0] <= dates[1], "PR update predates creation")
    for side in ("base", "head"):
        ref = pr[side]
        require(isinstance(ref, dict) and set(ref) == {"sha", "repo", "ref"}, "Invalid PR ref")
        require(valid_repository(ref["repo"]) and ref["repo"].casefold() == repository.casefold(),
                "PR is outside the snapshot repository")
        require(relative_path(ref["ref"]), "Invalid PR branch")
        sha(ref["sha"])
    require(pr["base"]["ref"] == BASE, "PR targets a different base branch")


def timestamp(value: object) -> datetime:
    require(isinstance(value, str) and "T" in value, "Invalid timestamp")
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise ReviewError("Invalid timestamp") from None
    require(parsed.tzinfo is not None, "Timestamp requires a timezone")
    return parsed


def listing(gh: ReadOnlyGitHub) -> dict[int, dict]:
    raw = gh.pages(f"pulls?state=open&base={BASE}&sort=created&direction=asc")
    numbers, result = set(), {}
    for pr in raw:
        number = pr["number"]
        require(type(number) is int and number > 0 and number not in numbers, "Invalid or repeated PR in list")
        numbers.add(number)
        if eligible(pr, gh.repository):
            # Listing endpoints do not supply mergeability or change counts.
            result[number] = pr_identity(dict(pr, changed_files=1, mergeable=None))
    require(len(result) <= PR_LIMIT, "Triage PR limit reached")
    return result


def listing_identity(identity: dict) -> dict:
    return {key: value for key, value in identity.items() if key not in {"mergeable", "changed_files"}}


def branch_head(gh: ReadOnlyGitHub) -> str:
    return sha(json_object(gh.get(f"git/ref/heads/{BASE}"))["object"]["sha"])


def changed_files(raw: list, count: int) -> dict[str, dict]:
    require(isinstance(raw, list) and 0 < len(raw) == count, "Incomplete changed-file list")
    result = {}
    for entry in raw:
        require(isinstance(entry, dict) and {"filename", "status"} <= entry.keys(),
                "Invalid changed-file entry")
        name, status = entry["filename"], entry["status"]
        previous = entry.get("previous_filename")
        require(relative_path(name) and name not in result and
                isinstance(status, str) and
                status in {"added", "removed", "modified", "renamed", "copied", "changed", "unchanged"} and
                (relative_path(previous) and previous != name if status in {"renamed", "copied"} else previous is None),
                "Invalid or repeated changed file")
        result[name] = {"filename": name, "status": status, "previous_filename": previous}
    return result


def manifest_change(file: dict) -> bool:
    return manifests.ecosystem(file["filename"]) is not None and file["status"] in MANIFEST_STATUSES


def manifest_absent(role: str, status: str) -> bool:
    return (role, status) in {("origin", "added"), ("head", "removed")}


def resolve_tag(gh: ReadOnlyGitHub, repo: str, tag: str) -> str:
    upstream = gh.upstream(repo)
    ref = f"refs/tags/{tag}"
    result = json_object(upstream.get("git/ref/tags/" + urllib.parse.quote(tag, safe="")))
    require(result["ref"] == ref, "Action tag identity mismatch")
    obj = result["object"]
    for _ in range(5):
        commit = sha(obj["sha"])
        if obj["type"] == "commit":
            return commit
        require(obj["type"] == "tag", "Invalid Action tag target")
        obj = json_object(upstream.get(f"git/tags/{commit}"))["object"]
    raise ReviewError("Action tag depth limit reached")


def action_tags(gh: ReadOnlyGitHub, texts: dict, tags: dict) -> None:
    """Resolve only version comments attached to actual Action references."""
    try:
        before, after = (manifests.parse("github-actions", texts[role]).entries for role in ("origin", "head"))
        current = manifests.parse("github-actions", texts.get("develop")).entries
    except DATA_ERRORS:
        return
    for location in sorted(before.keys() | after.keys()):
        if before.get(location) == after.get(location):
            continue
        for ref in (before.get(location), after.get(location), current.get(location)):
            if not ref or not ref.comment or not re.fullmatch(TAG_NAME, ref.comment):
                continue
            repo = "/".join(location[-1].split("/")[:2])
            key = f"{repo}@{ref.comment}"
            if key not in tags:
                try:
                    tags[key] = {"sha": resolve_tag(gh, repo, ref.comment)}
                except DATA_ERRORS as exc:
                    tags[key] = {"error": reason(exc)}


def fixed_tree(gh: ReadOnlyGitHub, commit: str, trees: dict) -> dict:
    if commit not in trees:
        info = json_object(gh.get(f"git/commits/{commit}"))
        require(sha(info["sha"]) == commit, "Git commit SHA mismatch")
        tree_sha = sha(info["tree"]["sha"])
        tree = json_object(gh.get(f"git/trees/{tree_sha}?recursive=1"))
        require(sha(tree["sha"]) == tree_sha and tree["truncated"] is False and isinstance(tree["tree"], list),
                "Incomplete Git tree")
        entries = {entry["path"]: entry for entry in tree["tree"]}
        require(len(entries) == len(tree["tree"]), "Duplicate Git tree path")
        trees[commit] = entries
    return trees[commit]


def fixed_manifest(gh: ReadOnlyGitHub, path: str, commit: str, trees: dict) -> str | None:
    """Distinguish absence from a failed read and reject symlinks and executable manifests."""
    entry = fixed_tree(gh, commit, trees).get(path)
    if entry is None:
        return None
    require(entry["type"] == "blob" and entry["mode"] == "100644", "Unsupported manifest file type or mode")
    text = gh.content(path, commit)
    encoded = text.encode("utf-8")
    blob = hashlib.sha1(f"blob {len(encoded)}\0".encode() + encoded, usedforsecurity=False).hexdigest()
    require(blob == sha(entry["sha"]), "Manifest Git blob SHA mismatch")
    return text


def collect_pr(gh: ReadOnlyGitHub, listed: dict, develop: str, cache: dict, trees: dict, tags: dict) -> dict:
    number = listed["number"]
    row = {"pr": listed, "files": [], "texts": {}, "errors": []}
    try:
        raw = json_object(gh.get(f"pulls/{number}"))
        identity = pr_identity(raw)
        require(eligible(raw, gh.repository) and listing_identity(identity) == listing_identity(listed),
                "PR changed after enumeration")
        row["pr"] = identity
        count = identity["changed_files"]
        require(count < COMPARE_FILE_LIMIT, "Fixed comparison file limit reached")
        files = changed_files(gh.pages(f"pulls/{number}/files"), count)
        row["files"] = [files[path] for path in sorted(files)]
        base, head = (identity[side]["sha"] for side in ("base", "head"))
        compare = json_object(gh.get(f"compare/{base}...{head}?per_page=1&page=1"))
        require(sha(compare["base_commit"]["sha"]) == base, "Comparison base SHA mismatch")
        origin = sha(compare["merge_base_commit"]["sha"])
        row["origin_sha"] = origin
        require(changed_files(compare["files"], count) == files, "PR file list and fixed comparison differ")
        for path, change in sorted(files.items()):
            kind = manifests.ecosystem(path)
            if not manifest_change(change):
                continue
            texts = row["texts"][path] = {}
            for role, commit in (("origin", origin), ("head", head), ("develop", develop)):
                key = (path, commit)
                try:
                    if key not in cache:
                        cache[key] = fixed_manifest(gh, path, commit, trees)
                    value = cache[key]
                    if role != "develop":
                        require((value is None) == manifest_absent(role, change["status"]),
                                "Manifest presence and file status differ")
                    texts[role] = value
                except DATA_ERRORS as exc:
                    row["errors"].append(f"{role} manifest {path}: {reason(exc)}")
            if kind == "github-actions":
                action_tags(gh, texts, tags)
        final = json_object(gh.get(f"pulls/{number}"))
        latest = pr_identity(final)
        require(eligible(final, gh.repository) and
                dict(latest, mergeable=None) == dict(identity, mergeable=None), "PR changed during collection")
        row["pr"] = latest
    except DATA_ERRORS as exc:
        row["errors"].append(reason(exc))
    return row


def collect(gh: ReadOnlyGitHub) -> dict:
    """Read an enumerated snapshot and recheck the live state before returning."""
    snapshot = {
        "schema_version": SCHEMA, "repository": gh.repository, "base_branch": BASE,
        "acquisition": {"source": "github_rest", "started_at": datetime.now(timezone.utc).isoformat()},
        "errors": [], "prs": [], "action_tags": {},
    }
    try:
        develop = snapshot["develop_sha"] = branch_head(gh)
        initial = listing(gh)
        cache, trees = {}, {}
        snapshot_size = 0
        for number in sorted(initial):
            row = collect_pr(gh, initial[number], develop, cache, trees, snapshot["action_tags"])
            snapshot_size += len(json.dumps(row, ensure_ascii=True))
            require(snapshot_size <= SNAPSHOT_LIMIT // 2, "Triage evidence size limit reached")
            snapshot["prs"].append(row)
        require(listing(gh) == initial, "Open PR set or PR metadata changed during collection")
        require(branch_head(gh) == develop, "Develop SHA changed during collection")
    except DATA_ERRORS as exc:
        snapshot["errors"].append(reason(exc))
    return snapshot


def verified_version(kind: str, location: tuple, ref: manifests.Reference | None, tags: dict) -> str | None:
    if ref is None or kind == "docker":
        return None
    if kind != "github-actions":
        return ref.value
    repo = "/".join(location[-1].split("/")[:2])
    evidence = tags.get(f"{repo}@{ref.comment}", {})
    if ref.comment and manifests.SHA.fullmatch(ref.value) and evidence.get("sha") == ref.value:
        return ref.comment.removeprefix("v")
    return None


def application(kind: str, refs: tuple, versions: tuple, current_known: bool) -> str:
    old, new, current = refs
    source, target, latest = versions
    if not current_known or (old and new and old.value == new.value):
        return "unknown"
    if kind == "github-actions" and not all(manifests.SHA.fullmatch(ref.value) for ref in refs if ref):
        return "unknown"
    if kind in LINTERS and not all(manifests.TRIPLET.fullmatch(ref.value) for ref in refs if ref):
        return "unknown"
    old_value, new_value, current_value = (ref.value if ref else None for ref in refs)
    if current_value == new_value:
        return "same_applied"
    if current_value == old_value:
        return "unapplied"
    if all(manifests.TRIPLET.fullmatch(v or "") for v in (source, target, latest)):
        if manifests.numeric_version(latest) > manifests.numeric_version(target) > manifests.numeric_version(source):
            return "newer_applied"
    return "inconsistent" if kind in LINTERS or current is None else "unknown"


def dependency(kind: str, path: str, location: tuple, docs: list, tags: dict, current_known: bool) -> dict:
    refs = tuple(doc.entries.get(location) for doc in docs)
    versions = tuple(verified_version(kind, location, ref, tags) for ref in refs)
    old, new, current = refs
    change, zero = manifests.version_type(kind, old, new, versions[:2])
    rows = {}
    for role, ref, version in zip(("before", "after", "develop"), refs, versions):
        rows[role] = None if ref is None else {
            "ref": ref.value, "version": version, "version_comment": ref.comment,
        }
    return {
        "ecosystem": kind, "file": path, "name": location[-1], "location": list(location[:-1]),
        **rows, "update_type": change, "zero_major": zero,
        "application": application(kind, refs, versions, current_known),
        "uncertainty": (
            ["Action version requires a pinned SHA matching the declared release tag"]
            if kind == "github-actions" and any(ref and ver is None for ref, ver in zip(refs, versions))
            else ["Docker tags have no supported version ordering"] if kind == "docker"
            else ["Unsupported version declaration"] if change == "unsupported" else []
        ),
        "relations": [],
    }


def coverage(statuses: list[str], extra: bool) -> str:
    if statuses and all(status in APPLIED for status in statuses) and not extra:
        return "applied"
    if any(status in APPLIED for status in statuses):
        return "partially_applied"
    if "unknown" in statuses or extra or not statuses:
        return "unknown"
    return "inconsistent" if "inconsistent" in statuses else "unapplied"


def merge_assessment(pr: dict, develop: str | None) -> tuple[dict, list[str]]:
    base, head, reported = pr["base"]["sha"], pr["head"]["sha"], pr["mergeable"]
    reasons = []
    if base != develop:
        status = "base_mismatch"
        reasons.append("Mergeability is not bound to the captured develop SHA")
    elif reported is None:
        status = "unknown"
    else:
        status = "mergeable" if reported else "not_mergeable"
    if reported is None:
        reasons.append("GitHub mergeability is unknown at the PR base SHA")
    elif reported is False:
        reasons.append("GitHub reports the PR is not mergeable at its base SHA")
    return {"reported": reported, "base_sha": base, "head_sha": head, "develop_status": status}, reasons


def workflow_versions_only(row: dict) -> bool:
    """Classify a complete analyzed PR, independently of candidate policy and current applicability."""
    return (row["complete"] and not row["other_changes"] and bool(row["files"])
            and {f["filename"] for f in row["files"]} == {d["file"] for d in row["dependencies"]}
            and all(d["ecosystem"] == "github-actions" and d["update_type"] in {"patch", "minor", "major"}
                    and d["before"]["ref"] != d["after"]["ref"] for d in row["dependencies"]))


def share_action_versions(updates: list) -> None:
    """Only an explicitly verified pair in this PR can explain an unannotated pair."""
    pairs = {}
    for dep in updates:
        old, new = dep["before"], dep["after"]
        if not old or not new or old["ref"] == new["ref"]:
            return
        key = dep["name"], old["ref"], new["ref"]
        versions = old["version"], new["version"]
        if old["version_comment"] or new["version_comment"]:
            if not all(versions) or pairs.setdefault(key, versions) != versions:
                return
    for dep in updates:
        old, new, current = (dep[k] for k in ("before", "after", "develop"))
        versions = pairs.get((dep["name"], old["ref"], new["ref"]))
        if not versions or old["version_comment"] or new["version_comment"]:
            continue
        old["version"], new["version"] = versions
        refs = tuple(manifests.Reference(r["ref"], r["version_comment"]) if r else None
                     for r in (old, new, current))
        dep["update_type"], dep["zero_major"] = manifests.version_type("github-actions", *refs[:2], versions)
        if current and not current["version_comment"]:
            current["version"] = {old["ref"]: versions[0], new["ref"]: versions[1]}.get(current["ref"])
        if not current or current["version"]:
            dep["uncertainty"] = []
        dep["version_source"] = "verified_pr_pair"


def analyze_files(row: dict, tags: dict, policy: dict, global_errors: list) -> tuple:
    """Classify fixed contents without assuming PR identity or mergeability."""
    reasons, errors = set(), row["errors"] + global_errors
    extra, updates = False, []
    for file in sorted(row["files"], key=lambda item: item["filename"]):
        path, status = file["filename"], file["status"]
        if not review_file_allowed(path, policy) or status != "modified" or file["previous_filename"]:
            reasons.add(f"Human review file: {path}")
        kind = manifests.ecosystem(path)
        if not manifest_change(file):
            extra = True
            reasons.add(f"Unsupported file change: {path}")
            continue
        try:
            texts = row["texts"][path]
            docs = [manifests.parse(kind, texts[role]) for role in ("origin", "head")]
        except DATA_ERRORS as exc:
            errors.append(f"{path}: {reason(exc)}")
            continue
        current_known = True
        try:
            docs.append(manifests.parse(kind, texts["develop"]))
        except DATA_ERRORS as exc:
            errors.append(f"{path} develop: {reason(exc)}")
            docs.append(manifests.Manifest({}, ""))
            current_known = False
        before, after, _ = docs
        changed = [dependency(kind, path, key, docs, tags, current_known)
                   for key in sorted(before.entries.keys() | after.entries.keys())
                   if before.entries.get(key) != after.entries.get(key)]
        updates.extend(changed)
        workflow_change = kind == "github-actions" and (
            status != "modified" or file["previous_filename"] or tuple(before.entries) != tuple(after.entries))
        if workflow_change or before.remainder != after.remainder or not changed:
            extra = True
            reasons.add(f"Additional or unidentified changes: {path}")
        if kind in LINTERS and status == "modified":
            try:
                dependency_changes(path, texts["origin"], texts["head"])
            except DATA_ERRORS:
                reasons.add(f"Outside strict Jev manifest precheck: {path}")
    if not errors and not extra and all(d["ecosystem"] == "github-actions" for d in updates):
        share_action_versions(updates)
    for dep in updates:
        kind = dep["ecosystem"]
        if (dep["name"] not in LINTERS.get(kind, set()) or
                dep["zero_major"] or dep["update_type"] != "patch"):
            reasons.add(f"Human review dependency: {dep['name']} ({dep['update_type']}"
                        f"{', 0.x' if dep['zero_major'] else ''})")
        for state in ("before", "after", "develop"):
            ref = dep[state]
            if kind == "github-actions" and ref and ref["version_comment"] and ref["version"] is None:
                errors_for_tag = tags.get(f"{'/'.join(dep['name'].split('/')[:2])}@{ref['version_comment']}", {})
                if "error" in errors_for_tag:
                    errors.append(f"Action release metadata {dep['name']}: {errors_for_tag['error']}")
    return updates, extra, reasons, errors


def analyze(row: dict, develop: str | None, tags: dict, policy: dict, global_errors: list) -> dict:
    pr = row["pr"]
    updates, extra, reasons, errors = analyze_files(row, tags, policy, global_errors)
    if pr["draft"]:
        reasons.add("Draft PR")
    mergeability, merge_reasons = merge_assessment(pr, develop)
    reasons.update(merge_reasons)
    if not updates:
        reasons.add("No identified dependency updates")
    if any(dep["application"] in {"unknown", "inconsistent"} for dep in updates):
        reasons.add("Current dependency state requires confirmation")
    application_state = "unknown" if errors else coverage([dep["application"] for dep in updates], extra)
    if application_state == "partially_applied":
        for dep in updates:
            if dep["application"] in APPLIED:
                current = dep["develop"]["ref"] if dep["develop"] else "(absent)"
                target = dep["after"]["ref"] if dep["after"] else "(absent)"
                reasons.add(f"Partially applied: {dep['file']} {dep['name']} "
                            f"({dep['application']}, develop {current}, PR target {target})")
    if errors:
        for dep in updates:
            dep["observed_application"] = dep["application"]
            dep["application"] = "unknown"
    # Use manifest names only for membership. Emit canonical public labels in sorted order.
    group_packages = [name for name in NPM_LINTER_GROUP
                      if any(dep["ecosystem"] == "npm" and dep["name"] == name for dep in updates)]
    return {
        "pr": pr, "mergeability": mergeability,
        "comparison": {"origin_sha": row.get("origin_sha"), "reason": "merge_base_of_pr_base_and_head",
                       "head_sha": pr["head"]["sha"], "base_sha": pr["base"]["sha"], "develop_sha": develop},
        "files": row["files"], "dependencies": updates, "other_changes": extra,
        "secretlint": group_packages,
        "secretlint_compatibility": "unverified" if group_packages else None,
        "complete": not errors, "uncertainty": sorted(set(errors)), "risk_reasons": sorted(reasons),
        "risk": "unknown" if errors else "human_review" if reasons else "further_evaluation",
        "application": application_state, "relationship": "none", "related_prs": [],
    }


def identity(dep: dict) -> tuple:
    return dep["ecosystem"], dep["file"], tuple(dep["location"]), dep["name"]


def relationship(old: dict, new: dict) -> tuple[str, list[str]] | None:
    if not old["before"] or not old["after"] or not new["before"] or not new["after"]:
        return None
    before, target, alternative = old["before"], old["after"], new["after"]
    if before["ref"] != new["before"]["ref"] or old["develop"] != new["develop"]:
        return None
    same_target = target["ref"] == alternative["ref"]
    if same_target and old["application"] == new["application"] and old["application"] in {
        "unapplied", "same_applied", "newer_applied",
    }:
        return "duplicate", []
    compatible = old["application"] == new["application"] == "unapplied"
    a, b = target["version"], alternative["version"]
    if all(manifests.TRIPLET.fullmatch(v or "") for v in (a, b)):
        if (manifests.numeric_version(b) > manifests.numeric_version(a) and
                old["update_type"] in {"patch", "minor", "major"} and new["update_type"] in {"patch", "minor", "major"}):
            if compatible:
                return "successor_candidate", []
            return "overlap", ["Newer target for the same source, but develop no longer has a compatible source"]
        if not compatible and old["ecosystem"] == "github-actions":
            return "overlap", ["Same Action location and source in both PRs, now incompatible with develop"]
        return None
    if old["ecosystem"] in {"github-actions", "docker"}:
        return "overlap", ["Different pins or tags without verified ordering"]
    return None


def relate(results: list[dict], complete: bool) -> None:
    for result in results:
        if not complete:
            result["relationship"] = "unknown"
            continue
        deps = result["dependencies"]
        for peer in results:
            if result is peer:
                continue
            same_locations = {identity(dep): dep for dep in peer["dependencies"]}
            matches = []
            for dep in deps:
                other = same_locations.get(identity(dep))
                match = relationship(dep, other) if other else None
                if match:
                    kind, limits = match
                    relation = {"pr": peer["pr"]["number"], "comparison": peer["comparison"], "kind": kind,
                                "reasons": ["Same dependency location, source ref and develop state", *limits]}
                    dep["relations"].append(relation)
                    matches.append(kind)
            if not matches:
                continue
            partial = len(matches) != len(deps) or len(matches) != len(peer["dependencies"])
            blockers = []
            if partial:
                blockers.append("Only some dependency changes match across the two PRs")
            if "overlap" in matches:
                blockers.append("Some changes lack a comparable update path on develop")
            for label, row in (("Current PR", result), ("Peer PR", peer)):
                blockers.extend(f"{label}: {reason}" for reason in row["risk_reasons"])
            if partial:
                relation_type = "partial_overlap"
            elif blockers:
                relation_type = "overlap"
            else:
                relation_type = "successor_candidate" if "successor_candidate" in matches else "duplicate"
            result["related_prs"].append({
                "pr": peer["pr"]["number"], "comparison": peer["comparison"], "kind": relation_type,
                "matched_dependencies": len(matches), "reasons": blockers or ["All dependency changes match"],
            })
        kinds = {r["kind"] for r in result["related_prs"]}
        result["relationship"] = next((k for k in (
            "duplicate", "successor_candidate", "partial_overlap", "overlap",
        ) if k in kinds), "none")


def diagnostics(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) and item.strip() for item in value)


def validate_tags(tags: object) -> None:
    require(isinstance(tags, dict), "Invalid Action tag map")
    for key, evidence in tags.items():
        require(isinstance(key, str), "Invalid Action tag key")
        repo, sep, tag = key.partition("@")
        require(bool(sep) and valid_repository(repo) and bool(re.fullmatch(TAG_NAME, tag)),
                "Invalid Action tag key")
        require(isinstance(evidence, dict) and set(evidence) in ({"sha"}, {"error"}),
                "Invalid Action tag evidence")
        if "sha" in evidence:
            sha(evidence["sha"])
        else:
            require(diagnostics([evidence["error"]]), "Invalid Action tag error")


def validate_row(row: dict, repository: str, develop: str, pinned: dict) -> int:
    require(isinstance(row, dict) and {"pr", "files", "texts", "errors"} <= row.keys()
            and row.keys() <= {"pr", "files", "texts", "errors", "origin_sha"}, "Invalid snapshot PR entry")
    pr = row["pr"]
    validate_pr(pr, repository)
    errors, texts, raw = row["errors"], row["texts"], row["files"]
    require(diagnostics(errors) and isinstance(texts, dict) and isinstance(raw, list), "Invalid PR evidence")
    origin = sha(row["origin_sha"]) if "origin_sha" in row else None
    head = pr["head"]["sha"]
    if not errors:
        require(origin is not None and origin != head and pr["base"]["sha"] != head, "Invalid PR comparison commits")
        require(pr["changed_files"] < COMPARE_FILE_LIMIT, "Fixed comparison file limit reached")
    files = changed_files(raw, pr["changed_files"]) if raw or not errors else {}
    require(all(entry.keys() <= {"filename", "status", "previous_filename"} for entry in raw),
            "Unexpected changed-file field")
    expected = {path for path, file in files.items() if manifest_change(file)}
    require(texts.keys() <= expected and (bool(errors) or texts.keys() == expected),
            "Manifest paths do not match changed files")
    commits = {"origin": origin, "head": head, "develop": develop}
    for path, roles in texts.items():
        require(isinstance(roles, dict) and roles.keys() <= commits.keys() and
                (bool(errors) or roles.keys() == commits.keys()), "Invalid or missing manifest role")
        status = files[path]["status"]
        for role, value in roles.items():
            require(commits[role] is not None and (value is None or isinstance(value, str)),
                    "Invalid fixed manifest evidence")
            require(role == "develop" or (value is None) == manifest_absent(role, status),
                    "Manifest presence and file status differ")
            key = (commits[role], path)
            require(pinned.setdefault(key, value) == value, "Conflicting manifest evidence at the same SHA and path")
        if status == "modified" and {"origin", "head"} <= roles.keys():
            require(roles["origin"] != roles["head"], "Modified manifest has identical contents")
    return pr["number"]


def validate_snapshot(snapshot: dict, expected_repository: str | None = None) -> None:
    fields = {"schema_version", "repository", "base_branch", "acquisition", "errors", "prs", "action_tags"}
    require(isinstance(snapshot, dict) and fields <= snapshot.keys() and snapshot.keys() <= fields | {"develop_sha"},
            "Invalid snapshot fields")
    require(type(snapshot["schema_version"]) is int and snapshot["schema_version"] == SCHEMA and
            snapshot["base_branch"] == BASE, "Unsupported snapshot schema or branch")
    repo, develop = snapshot["repository"], snapshot.get("develop_sha")
    require(valid_repository(repo) and (expected_repository is None or
            (valid_repository(expected_repository) and repo.casefold() == expected_repository.casefold())),
            "Snapshot repository does not match the requested repository")
    metadata = snapshot["acquisition"]
    require(isinstance(metadata, dict) and set(metadata) in (
        {"source", "started_at"}, {"source", "started_at", "reconciled_at"},
    ) and isinstance(metadata["source"], str) and bool(re.fullmatch(r"[a-z][a-z0-9_]*", metadata["source"])),
        "Invalid acquisition metadata")
    started = timestamp(metadata["started_at"])
    if "reconciled_at" in metadata:
        require(timestamp(metadata["reconciled_at"]) >= started, "Invalid acquisition time range")
    errors, rows = snapshot["errors"], snapshot["prs"]
    require(diagnostics(errors) and isinstance(rows, list) and len(rows) <= PR_LIMIT, "Invalid snapshot inventory")
    if develop is not None:
        sha(develop)
    else:
        require(bool(errors) and not rows, "Missing develop SHA")
    validate_tags(snapshot["action_tags"])
    pinned = {}
    numbers = [validate_row(row, repo, develop, pinned) for row in rows]
    require(len(set(numbers)) == len(numbers), "Repeated PR in snapshot")


def classify(snapshot: dict, policy: dict, *, expected_repository: str | None = None) -> dict:
    """Validate evidence and classify it without network or filesystem access."""
    validate_snapshot(snapshot, expected_repository)
    errors = snapshot["errors"]
    develop = snapshot.get("develop_sha")
    rows = sorted(snapshot["prs"], key=lambda row: row["pr"]["number"])
    results = [analyze(row, develop, snapshot["action_tags"], policy, errors) for row in rows]
    complete = not errors and all(result["complete"] for result in results)
    relate(results, complete)
    for result in results:
        if not complete:
            step = "verify_evidence"
        elif result["application"] == "partially_applied":
            step = "human_review"
        elif result["application"] == "applied" or result["relationship"] in {"duplicate", "successor_candidate"}:
            step = "review_cleanup_candidate"
        else:
            step = result["risk"]
        result["next_step"] = step
    return {"schema_version": SCHEMA, "repository": snapshot["repository"], "base_branch": BASE,
            "develop_sha": develop, "complete": complete, "errors": errors,
            "action_tags": snapshot["action_tags"], "prs": results}


def unique_snapshot_keys(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    require(len(result) == len(pairs), "Duplicate snapshot JSON key")
    return result


def require_safe_output(text: str) -> None:
    """Reject the entire payload without using credentials to construct a report."""
    for name in ("GH_TOKEN", "GITHUB_TOKEN"):
        credential = os.getenv(name)
        if not credential:
            continue
        # Manifest text inside a snapshot can itself contain JSON string literals.
        forms = {credential, urllib.parse.quote(credential, safe=""), urllib.parse.quote_plus(credential)}
        forms.update(json.dumps(credential, ensure_ascii=ascii_only)[1:-1] for ascii_only in (True, False))
        for value in forms:
            if (value in text or json.dumps(value)[1:-1] in text
                    or json.dumps(value, ensure_ascii=False)[1:-1] in text):
                raise ReviewError("Unsafe output")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", help=f"Repository for live collection (default: {REPOSITORY}) or replay validation")
    parser.add_argument("--snapshot-in", type=Path)
    parser.add_argument("--snapshot-out", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if args.snapshot_in and args.snapshot_out:
        parser.error("--snapshot-out is for live collection")
    try:
        if args.snapshot_in:
            with args.snapshot_in.open("rb") as source:
                raw = source.read(SNAPSHOT_LIMIT + 1)
            require(len(raw) <= SNAPSHOT_LIMIT, "Snapshot exceeds size limit")
            snapshot = json_object(json.loads(raw, object_pairs_hook=unique_snapshot_keys))
        else:
            token = os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN", "")
            snapshot = collect(ReadOnlyGitHub(args.repo or REPOSITORY, token, allow_anonymous=True))
        report = classify(snapshot, json.loads((ROOT / "config/jev-review.json").read_text(encoding="utf-8")),
                          expected_repository=args.repo)
        report["acquisition"] = {**snapshot["acquisition"], "replayed": bool(args.snapshot_in)}
        if args.json:
            output = json.dumps(report, indent=2, sort_keys=True)
        else:
            lines = [f"{report['repository']} {BASE}@{report['develop_sha']} "
                     f"({len(report['prs'])} PRs, complete={report['complete']})", *report["errors"]]
            for row in report["prs"]:
                lines.append(f"#{row['pr']['number']}  {row['application']}  {row['relationship']}  "
                             f"{row['risk']}  {row['next_step']}")
                for dep in row["dependencies"]:
                    old, new = (dep[state]["ref"] if dep[state] else "(absent)" for state in ("before", "after"))
                    lines.append(f"  {dep['file']} {dep['name']}: {old} -> {new} "
                                 f"({dep['update_type']}, {dep['application']})")
                for rel in row["related_prs"]:
                    lines.append(f"  #{rel['pr']} {rel['kind']} ({'; '.join(rel['reasons'])})")
                lines.extend(f"  {item}" for item in row["uncertainty"] + row["risk_reasons"])
            output = "\n".join(json.dumps(line, ensure_ascii=False)[1:-1] for line in lines)
            output = output.replace("\x1b", "\\x1b")
        require_safe_output(output)
        if args.snapshot_out:
            raw = json.dumps(snapshot, ensure_ascii=True, sort_keys=True)
            require(len(raw) <= SNAPSHOT_LIMIT, "Snapshot exceeds size limit")
            require_safe_output(raw)
            descriptor = os.open(args.snapshot_out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as target:
                target.write(raw + "\n")
        print(output)
        return 0 if report["complete"] else 2
    except Exception as exc:
        # Last CLI boundary: never print exception text or a traceback with request data.
        message = ("Invalid input, collection or output" if isinstance(exc, CLI_ERRORS)
                   else "Unexpected triage failure")
        if args.json:
            print(json.dumps({"schema_version": SCHEMA, "complete": False, "errors": [message],
                              "prs": [], "acquisition": {"replayed": bool(args.snapshot_in)}}))
        else:
            print(message, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
