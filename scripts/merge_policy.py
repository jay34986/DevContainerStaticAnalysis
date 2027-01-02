"""Read-only Dependabot candidate selection. No execution or approval path."""

import argparse
import hashlib
import json
import os
import re
from datetime import datetime, timezone
from fnmatch import fnmatchcase
from pathlib import Path

if __package__:
    from . import dependabot_triage as triage
else:
    import dependabot_triage as triage

CONFIG = triage.ROOT / "config"
# Bind v2 to one reviewed semantic document, including all mandatory gates.
POLICY_V2 = "2552071cea8098dd7653cc5725d02cc842322b1c222d2d1d90edef88e03268e4"


def read_json(path):
    with path.open("rb") as stream:
        raw = stream.read(triage.SNAPSHOT_LIMIT + 1)
    triage.require(len(raw) <= triage.SNAPSHOT_LIMIT, "Input too large")
    return json.loads(raw, object_pairs_hook=triage.unique_snapshot_keys)


def policy():
    data = read_json(CONFIG / "merge-policy.json")
    canonical = json.dumps(data, sort_keys=True, allow_nan=False).encode()
    triage.require(hashlib.sha256(canonical).hexdigest() == POLICY_V2, "Unsupported policy")
    return data


def allowed(dep, rules):
    rule = rules["manifests"].get(dep["file"])
    if not (rule and dep["ecosystem"] == rule["ecosystem"] and dep["location"] == [rule["section"]]
            and dep["name"] in rule["names"] and dep["update_type"] in rules["updates"]
            and dep["zero_major"] is False and dep["application"] == "unapplied"
            and not dep["uncertainty"] and not dep["relations"] and dep["develop"] == dep["before"]):
        return False
    versions = []
    for side in ("before", "after"):
        ref = dep[side]
        if not ref or ref["version"] != ref["ref"] or not triage.manifests.TRIPLET.fullmatch(ref["ref"]):
            return False
        versions.append(triage.manifests.numeric_version(ref["ref"]))
    old, new = versions
    return old[0] >= rules["minimum_major"] and old[:2] == new[:2] and old[2] < new[2]


def versions_only(texts, deps):
    """Reconstruct exact bytes to exclude formatting, comments and hidden edits."""
    expected = texts["origin"]
    for dep in deps:
        name = re.escape(dep["name"])
        old = re.escape(dep["before"]["ref"])
        pattern = (rf'("{name}"[ \t]*:[ \t]*"){old}(?=")' if dep["ecosystem"] == "npm"
                   else rf"^({name}==){old}(?=\r?$)")
        expected, count = re.subn(pattern, lambda m: m[1] + dep["after"]["ref"], expected, flags=re.M)
        if count != 1:
            return False
    return bool(deps) and expected == texts["head"]


def workflow_paths(paths):
    return bool(paths) and all(re.fullmatch(r"\.github/workflows/[^/]+\.ya?ml", path) for path in paths)


def workflow_allowed(row, rules):
    return (triage.workflow_versions_only(row)
            and all(d["update_type"] in rules["workflow_updates"] and d["zero_major"] is False
                    and not d["uncertainty"] and not d["relations"] and d["develop"] == d["before"]
                    and d["application"] == "unapplied" for d in row["dependencies"]))


def checks_for(row, raw, rules, develop):
    pr, deps = row["pr"], row["dependencies"]
    base, head = pr["base"]["sha"], pr["head"]["sha"]
    files = row["files"]
    paths = {f["filename"] for f in files}
    workflow = workflow_paths(paths)
    manifests = (bool(paths) and paths <= rules["manifests"].keys()
                 and not any(fnmatchcase(path, pattern) for path in paths for pattern in rules["protected"]))
    files_ok = (workflow or manifests) and all(
        f["status"] == "modified" and not f.get("previous_filename") for f in files)
    deps_ok = workflow_allowed(row, rules) if workflow else bool(deps) and all(allowed(d, rules) for d in deps)
    # Legacy triage flags Actions for human review even for verified upgrades.
    triage_ok = (row["risk"] == row["next_step"] == "further_evaluation" and row["risk_reasons"] == [])
    if workflow:
        triage_ok = deps_ok and row["complete"] is True and row["risk"] == row["next_step"] == "human_review"
    return {
        "scope": pr["author"] == rules["author"] and pr["state"] == "open" and pr["draft"] is False
                 and pr["base"]["ref"] == rules["base_branch"]
                 and all(pr[s]["repo"] == rules["repository"] for s in ("base", "head")),
        "comparison": pr == raw["pr"] and row["comparison"] == {
            "origin_sha": raw.get("origin_sha"), "reason": "merge_base_of_pr_base_and_head",
            "base_sha": base, "head_sha": head, "develop_sha": develop},
        "mergeable": base == develop and pr["mergeable"] is True
                     and row["mergeability"]["reported"] is True
                     and row["mergeability"] == triage.merge_assessment(pr, develop)[0],
        "files": files_ok and files == raw["files"] and row["other_changes"] is False,
        "dependencies": deps_ok and {d["file"] for d in deps} == paths,
        "versions_only": files_ok and deps_ok and row["complete"] is True and (workflow or all(
            versions_only(raw["texts"][path], [d for d in deps if d["file"] == path]) for path in paths)),
        "unapplied": row["application"] == "unapplied" and bool(deps)
                     and all(d["application"] == "unapplied" for d in deps),
        "independent": row["relationship"] == "none" and row["related_prs"] == [],
        "triage": triage_ok,
        "complete": row["complete"] is True and row["uncertainty"] == [] and raw["errors"] == [],
    }


def _evaluate(snapshot, now, origin):
    rules = policy()
    # Accept only raw evidence. Recompute every v1 field, including cross-PR relations.
    report = triage.classify(snapshot, read_json(CONFIG / "jev-review.json"),
                             expected_repository=rules["repository"])
    live = origin == "collector"
    meta = snapshot["acquisition"]
    start = triage.timestamp(meta["started_at"])
    end = triage.timestamp(meta["reconciled_at"]) if "reconciled_at" in meta else None
    fresh = bool(end and start <= end <= now and (now - start).total_seconds() <= rules["max_age_seconds"])
    raw = {r["pr"]["number"]: r for r in snapshot["prs"]}
    triage.require(type(report["schema_version"]) is int and report["schema_version"] == 1
                   and report["base_branch"] == rules["base_branch"] and report["repository"] == rules["repository"]
                   and report["develop_sha"] == snapshot.get("develop_sha")
                   and [r["pr"]["number"] for r in report["prs"]] == sorted(raw), "Invalid inventory")
    complete = (report["complete"] is True and report["errors"] == [] and snapshot["errors"] == []
                and all(r["complete"] is True and r["uncertainty"] == [] for r in report["prs"]))
    current = live and meta["source"] == "github_rest" and fresh
    result = {
        "schema_version": 1, "mode": "dry_run", "policy_version": rules["policy_version"],
        "policy_schema_version": rules["schema_version"], "policy_sha256": POLICY_V2,
        "trusted_code_sha": None, "expected_code_sha": report["develop_sha"],
        "repository": report["repository"], "base_branch": report["base_branch"], "develop_sha": report["develop_sha"],
        "origin": origin, "acquisition": {**meta, "replayed": not live}, "evaluated_at": now.isoformat(),
        "freshness": ("fresh" if current else "invalid") if live else "unverified",
        "complete": complete and (current or not live), "merge_authorized": False,
        "errors": ([] if complete else ["incomplete_collection_or_classification"])
                  + (["invalid_acquisition"] if live and not current else []),
        "prs": [],
    }
    referenced = {rel["pr"] for r in report["prs"] for rel in r["related_prs"]}
    for row in report["prs"]:
        number = row["pr"]["number"]
        checks = checks_for(row, raw[number], rules, report["develop_sha"])
        checks["independent"] = checks["independent"] and number not in referenced
        checks["inventory"] = complete
        matches = all(checks.values())
        checks["current_collection"] = current
        if not checks["scope"]:
            status = "rejected"
        elif not complete or not checks["comparison"]:
            status = "revalidate"
        elif not matches:
            status = "human_review"
        elif not current:
            status = "revalidate"
        else:
            status = "candidate"
        candidate = status == "candidate"
        gates = {name: {"status": "not_implemented"} for name in rules["required_gates"]}
        gates["candidate_policy"] = {"status": "pass" if candidate else "unknown" if status == "revalidate" else "fail"}
        reasons = [name for name, ok in checks.items() if not ok]
        if not (checks["triage"] and workflow_paths({f["filename"] for f in row["files"]})):
            reasons.extend(row["risk_reasons"])
        result["prs"].append({
            "number": number, "candidate_status": status, "policy_match": matches, "checks": checks,
            "next_step": "await_required_evidence" if candidate else status,
            "merge_authorized": False, "gates": gates, "triage": row,
            "reasons": reasons,
        })
    return result


def utcnow():
    return datetime.now(timezone.utc)


def collect():
    token = os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN", "")
    return collect_inventory(triage.ReadOnlyGitHub(triage.REPOSITORY, token, allow_anonymous=True))[0]


def collect_inventory(gh):
    """Return the recomputed decision and the exact source manifests, never an imported verdict."""
    snapshot = triage.collect(gh)
    snapshot["acquisition"]["reconciled_at"] = utcnow().isoformat()
    return _evaluate(snapshot, utcnow(), "collector"), snapshot["prs"]


def replay(snapshot, now, kind="snapshot"):
    triage.require(kind in ("snapshot", "fixture", "reconstructed", "untrusted"), "Invalid replay kind")
    return _evaluate(snapshot, now, kind)


def render(result):
    if "prs" not in result:
        return "Evaluation failed (merge_authorized=false)"
    lines = [f"{result['origin']} policy={result['policy_version']} develop={result['develop_sha']} "
             f"freshness={result['freshness']} merge_authorized=false", *result["errors"]]
    for item in result["prs"]:
        comparison = item["triage"]["comparison"]
        lines.append(f"#{item['number']} {item['candidate_status']} head={comparison['head_sha']} "
                     f"base={comparison['base_sha']} match={item['policy_match']}")
        lines.append("  " + " ".join(f"{k}={v['status']}" for k, v in item["gates"].items()))
        lines.append("  " + " ".join(f"{k}={v}" for k, v in item["checks"].items()))
        lines.extend("  " + s for s in item["triage"]["risk_reasons"])
    return "\n".join(json.dumps(line)[1:-1] for line in lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot-in", type=Path)
    parser.add_argument("--kind", choices=("snapshot", "fixture", "reconstructed", "untrusted"))
    parser.add_argument("--at")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        if args.snapshot_in:
            result = replay(read_json(args.snapshot_in), triage.timestamp(args.at) if args.at else utcnow(),
                            args.kind or "snapshot")
        else:
            triage.require(args.at is None and args.kind is None, "Replay options require a snapshot")
            result = collect()
        output = json.dumps(result, sort_keys=True) if args.json else render(result)
        triage.require_safe_output(output)
    except Exception as exc:
        # Only fixed failure codes may leave the CLI on an exception.
        code = ("invalid_input_policy_or_collection" if isinstance(exc, (*triage.CLI_ERRORS, OverflowError))
                else "unexpected_policy_failure")
        result = {"complete": False, "merge_authorized": False, "errors": [code]}
        output = json.dumps(result) if args.json else render(result)
    print(output)
    return 0 if result["complete"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
