"""Read-only evidence diagnostics. Run with python -B -m scripts.merge_evidence."""

import json
import os
from datetime import timedelta

from . import approval_evidence, dependabot_triage as t, merge_policy as policy, trusted_ci as ci
from .dependabot_triage import require, sha, timestamp

KINDS = ("trusted_ci", "approval")
ERRORS = (*t.CLI_ERRORS, OverflowError, IndexError)


def subject(row, develop, merge):
    rules = policy.policy()
    pr = row["triage"]["pr"]
    return dict(schema_version=1, repository=t.REPOSITORY, repository_id=ci.REPO_ID,
                number=ci.positive(row["number"]), head_sha=sha(pr["head"]["sha"]),
                base_sha=sha(pr["base"]["sha"]), develop_sha=sha(develop), merge_sha=merge,
                policy_version=rules["policy_version"], policy_schema_version=rules["schema_version"],
                policy_sha256=policy.POLICY_V1, expected_code_sha=develop, trusted_code_sha=None)


def validate_record(record, expected, kind, now):
    """Internal consistency only. Never import status or provenance into a gate."""
    require(kind in KINDS and record["kind"] == kind and record["status"] == "unknown", "unsupported")
    for key, value in expected.items():
        require(type(record[key]) is type(value) and record[key] == value, "identity")
    require(record["base_sha"] == record["develop_sha"] == record["expected_code_sha"]
            and record["trusted_code_sha"] is None, "code")
    sha(record["merge_sha"])
    require(record["source"] == "github_rest" and record["verifier"] == "scripts.merge_evidence"
            and record["method"] == "read_only" and isinstance(record["details"], dict), "metadata")
    for key in ("reasons", "uncertainty"):
        require(isinstance(record[key], list) and record[key] and all(isinstance(s, str) for s in record[key]), "notes")
    start, verified, end = [timestamp(record[k]) for k in ("acquired_at", "verified_at", "expires_at")]
    require(start <= verified <= now < end <= start + timedelta(seconds=600), "expired")


def current(gh, row, develop):
    pr = gh.get(f'pulls/{row["number"]}')
    require(t.pr_identity(pr) == row["triage"]["pr"] and pr["base"]["sha"] == develop == t.branch_head(gh)
            and all(ci.positive(pr[k]["repo"]["id"]) == ci.REPO_ID for k in ("base", "head")), "changed")
    return sha(pr["merge_commit_sha"])


def observe(gh, row, develop, start):
    target = subject(row, develop, None)
    details = {kind: {} for kind in KINDS}
    gaps = {"trusted_ci": ["runtime_unattested", "protection_unverified"],
            "approval": ["jev_receipt_unavailable", "review_base_unverified"]}
    try:
        target["merge_sha"] = current(gh, row, develop)
        paths = {f["filename"] for f in row["triage"]["files"]}
        try:
            info = ci.inspect(gh, target, paths, policy.utcnow())
            details["trusted_ci"] = info
            info["source_tree_match_sha"] = develop
            artifacts = gh.get(f'actions/runs/{info["run_id"]}/artifacts?per_page=100')
            require(ci.positive(artifacts["total_count"]) == len(artifacts["artifacts"]), "partial_artifacts")
            info["artifact"] = ci.artifact_metadata(artifacts["artifacts"], info, policy.utcnow())
            gaps["trusted_ci"].append("producer_unverified")
        except ERRORS:
            gaps["trusted_ci"].append("artifact_unverified" if details["trusted_ci"] else "ci_invalid_or_incomplete")
        try:
            details["approval"] = approval_evidence.inspect(gh, target, policy.utcnow())
        except ERRORS:
            gaps["approval"].append("reviews_or_permission_unverified")
        require(current(gh, row, develop) == target["merge_sha"], "changed")
    except ERRORS:
        for reasons in gaps.values():
            reasons.append("pr_changed_or_unavailable")
    now = policy.utcnow()
    for kind in KINDS:
        expiry = start + timedelta(seconds=600)
        if kind == "trusted_ci" and details[kind]:
            expiry = min(expiry, timestamp(details[kind]["started_at"]) + timedelta(hours=24))
        record = dict(target, status="unknown", kind=kind, source="github_rest", verifier="scripts.merge_evidence",
                      method="read_only", acquired_at=start.isoformat(), verified_at=now.isoformat(),
                      expires_at=expiry.isoformat(), reasons=["diagnostic_only"],
                      uncertainty=gaps[kind], details=details[kind])
        try:
            validate_record(record, target, kind, now)
        except ERRORS:
            gaps[kind].append("invalid_or_expired")
        row["gates"][kind] = record


def collect():
    result = policy.collect()
    gh = t.ReadOnlyGitHub(t.REPOSITORY, os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN", ""), allow_anonymous=True)
    for row in result["prs"]:
        if row["candidate_status"] == "candidate":
            observe(gh, row, result["develop_sha"], timestamp(result["acquisition"]["started_at"]))
        else:
            for kind in KINDS:
                row["gates"][kind] = {"status": "not_evaluated"}
    return result


def main():
    try:
        result = collect()
        output = json.dumps(result, sort_keys=True, allow_nan=False)
        for key in ("GH_TOKEN", "GITHUB_TOKEN", "JEV_API_KEY"):
            secret = os.getenv(key)
            require(not secret or json.dumps(secret)[1:-1] not in output, "unsafe")
    except ERRORS:
        output = '{"complete":false,"merge_authorized":false,"errors":["collection_failed"]}'
        result = {"complete": False}
    print(output)
    return 0 if result["complete"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
