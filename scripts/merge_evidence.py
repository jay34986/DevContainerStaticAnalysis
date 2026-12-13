"""Read-only evidence diagnostics. Run with python -B -m scripts.merge_evidence."""

import json
import os
from datetime import timedelta

from . import approval_evidence, dependabot_triage as t, merge_policy as policy, trusted_ci as ci
from .dependabot_triage import require, sha, timestamp
from .jev_review import AcquisitionError

KINDS = ("trusted_ci", "approval", "vulnerability_delta")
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
    require(record["authenticity"] == "unverified"
            and record["acquisition"] in ("collected", "failed", "incomplete")
            and record["structure"] in ("valid", "invalid", "missing", "not_evaluated")
            and record["freshness"] in ("current", "changed", "expired", "unverified"), "diagnostics")
    for key in ("reasons", "uncertainty"):
        require(isinstance(record[key], list) and record[key] and all(isinstance(s, str) for s in record[key]), "notes")
    start, verified, end = [timestamp(record[k]) for k in ("acquired_at", "verified_at", "expires_at")]
    require(start <= verified <= now < end <= start + timedelta(seconds=600), "expired")


class SubjectChanged(t.ReviewError):
    """The PR no longer describes the candidate that was enumerated."""


def current(gh, row, develop):
    pr = gh.get(f'pulls/{row["number"]}')
    if (t.pr_identity(pr) != row["triage"]["pr"] or pr["base"]["sha"] != develop
            or t.branch_head(gh) != develop):
        raise SubjectChanged("changed")
    require(all(ci.positive(pr[k]["repo"]["id"]) == ci.REPO_ID for k in ("base", "head")), "repository")
    return sha(pr["merge_commit_sha"])


def diagnostic():
    return dict(acquisition="incomplete", structure="not_evaluated", authenticity="unverified",
                freshness="unverified", status="unknown", uncertainty=[], details={})


def failure(state, error):
    # Do not serialize exception text, URLs or response bodies.
    if isinstance(error, AcquisitionError):
        state["acquisition"] = "failed"
        state["uncertainty"].append("api_error")
    elif isinstance(error, ci.MissingEvidence):
        state.update(acquisition="collected", structure="missing")
    elif isinstance(error, SubjectChanged):
        state["freshness"] = "changed"
        state["uncertainty"].append("subject_changed")
    elif isinstance(error, ci.ExpiredRun):
        state["freshness"] = "expired"
    else:
        state["structure"] = "missing" if isinstance(error, KeyError) else "invalid"


def observe_ci(gh, target, paths, state):
    state["uncertainty"].extend(["runtime_unattested", "protection_unverified"])
    try:
        info = ci.inspect(gh, target, paths, policy.utcnow())
    except ERRORS as error:
        failure(state, error)
        state["uncertainty"].append("ci_invalid_or_incomplete")
        return
    state.update(acquisition="collected", structure="valid", details=info)
    info["source_tree_match_sha"] = target["develop_sha"]
    # Archive provenance belongs to #217. Keep its failure separate from the job observations.
    archive = info["archive_observation"] = diagnostic()
    try:
        artifacts = gh.get(f'actions/runs/{info["run_id"]}/artifacts?per_page=100')
        require(type(artifacts["total_count"]) is int and isinstance(artifacts["artifacts"], list)
                and artifacts["total_count"] == len(artifacts["artifacts"]), "partial_artifacts")
        info["artifact"] = ci.artifact_metadata(artifacts["artifacts"], info, policy.utcnow())
        archive.update(acquisition="collected", structure="valid")
        archive["uncertainty"].append("producer_unverified")
    except ERRORS as error:
        failure(archive, error)
        state["uncertainty"].append("artifact_unverified")


def observe_approval(gh, target, state):
    state["uncertainty"].extend(["jev_receipt_unavailable", "review_base_unverified"])
    state["jev"] = dict(acquisition="unavailable", structure="not_evaluated", authenticity="unverified")
    try:
        review = approval_evidence.inspect(gh, target, policy.utcnow())
        state.update(acquisition="collected", structure="valid", details=review)
        if review["review"] in ("missing", "owner_missing"):
            state["structure"] = "missing"
        elif review["review"] != "current_head":
            state["structure"] = "invalid"
    except ERRORS as error:
        failure(state, error)
        state["uncertainty"].append("reviews_or_permission_unverified")


def observe(gh, row, develop, start):
    target = subject(row, develop, None)
    states = {kind: diagnostic() for kind in KINDS}
    # Only the isolated collector has the pinned issuer and independent receipts.
    states["vulnerability_delta"]["uncertainty"].append("producer_receipts_required")
    try:
        target["merge_sha"] = current(gh, row, develop)
        paths = {f["filename"] for f in row["triage"]["files"]}
        observe_ci(gh, target, paths, states["trusted_ci"])
        observe_approval(gh, target, states["approval"])
        if current(gh, row, develop) != target["merge_sha"]:
            raise SubjectChanged("merge_changed")
    except ERRORS as error:
        for state in states.values():
            failure(state, error)
            state["uncertainty"].append("pr_changed_or_unavailable")
    else:
        for state in states.values():
            if state["freshness"] != "expired" and state["acquisition"] == "collected":
                state["freshness"] = "current"
    now = policy.utcnow()
    for kind, state in states.items():
        expiry = start + timedelta(seconds=600)
        if kind == "trusted_ci" and state["details"]:
            expiry = min(expiry, timestamp(state["details"]["started_at"]) + timedelta(hours=24))
        if now >= expiry:
            state["freshness"] = "expired"
        elif start > now:
            state["freshness"] = "unverified"
        record = dict(target, **state, kind=kind, source="github_rest", verifier="scripts.merge_evidence",
                      method="read_only", acquired_at=start.isoformat(), verified_at=now.isoformat(),
                      expires_at=expiry.isoformat(), reasons=["diagnostic_only"])
        try:
            validate_record(record, target, kind, now)
        except ERRORS:
            record["uncertainty"].append("invalid_or_expired")
        row["gates"][kind] = record


def collect():
    result = policy.collect()
    gh = t.ReadOnlyGitHub(t.REPOSITORY, os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN", ""), allow_anonymous=True)
    for row in result["prs"]:
        if row["candidate_status"] == "candidate":
            observe(gh, row, result["develop_sha"], timestamp(result["acquisition"]["started_at"]))
        else:
            for kind in KINDS:
                row["gates"][kind] = dict.fromkeys(
                    ("status", "acquisition", "structure", "authenticity", "freshness"), "not_evaluated")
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
