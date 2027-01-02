"""E-10. Run only from a clean trusted develop checkout with python -B."""

import argparse
import json
import os
from datetime import timedelta

import yaml

from . import delta_evidence as evidence, merge_evidence as ev, read_probe, trusted_ci as ci
from .dependabot_triage import require, timestamp


def action_coverage(dependencies):
    """Map version edits to steps required by trusted_ci on pull_request.

    A repeated pin in a push-only workflow is covered only by execution of
    the identical Action and SHA in the PR plan.
    """
    jobs = yaml.safe_load((ev.t.ROOT / ci.PATH).read_text())["jobs"]
    covered = {(ci.CODEQL_PATH, "analyze")}
    for logical in {"changes", "gate", "dockerfile", *ci.PR_ONLY.values(), *ci.OPTIONAL, "unit"}:
        job = jobs[logical]
        if "uses" in job:
            path = job["uses"].removeprefix("./")
            children = yaml.safe_load((ev.t.ROOT / path).read_text())["jobs"]
            covered.update((path, child) for child in children)
        else:
            covered.add((ci.PATH, logical))
    required, executed = set(), set()
    for dep in dependencies:
        if dep["ecosystem"] == "github-actions":
            pin = dep["name"], dep["after"]["ref"]
            required.add(pin)
            location = dep["location"]
            if location[:1] == ["job"] and location[2:3] == ["step"] and (dep["file"], location[1]) in covered:
                executed.add(pin)
    require(required == executed, "action_not_exercised")


def evaluate(gh, number, download, clock=ev.policy.utcnow):
    gates = {k: "not_evaluated" for k in ev.policy.policy()["required_gates"]}
    gates["execution_safety"] = "hold:read_only_stop"
    result = dict(contract="final-gate/read-only/v1", number=number, gates=gates,
                  evaluation="HOLD", decision="HOLD", merge_authorized=False)
    stage = "candidate_policy"
    try:
        inventory, _ = ev.policy.collect_inventory(gh)
        row = next(r for r in inventory["prs"] if r["number"] == number)
        if row["candidate_status"] != "candidate":
            gates[stage] = "hold:" + ",".join(row["reasons"])
            return result
        develop = inventory["develop_sha"]
        gates[stage] = "pass:policy_v2"
        stage = "trusted_ci"
        action_coverage(row["triage"]["dependencies"])
        record = evidence._collect(gh, row, develop, download, clock)
        details = record["details"]
        normal = details["ci"]
        result.update(subject=ev.subject(row, develop, record["merge_sha"]),
                      run_id=normal["run_id"], attempt=normal["attempt"],
                      codeql_run=normal["codeql"]["run_id"], codeql_attempt=normal["codeql"]["attempt"],
                      delta_policy=details["rules"]["version"],
                      policy_digest=evidence.digest([result["contract"], develop, ev.policy.POLICY_V2, details["rules"]]))
        gates[stage] = "pass:github_checks_steps_and_archive_replay"
        stage = "vulnerability_delta"
        report = details["report"]
        if report["outcome"] != "clear":
            gates[stage] = "hold:" + report["outcome"]
            result["blocking"] = [[f["change"], (f["merge"] or f["base"])["id"]]
                                  for f in report["findings"] if f["action"] != "record"]
            return result
        gates[stage] = "pass:clear"
        stage = "revalidation"
        latest, _ = ev.policy.collect_inventory(gh)
        require(latest["develop_sha"] == develop and row in latest["prs"], "candidate_changed")
        paths = {f["filename"] for f in row["triage"]["files"]}
        require(ci.inspect(gh, record, paths, clock()) == normal
                and ev.current(gh, row, develop) == record["merge_sha"], "subject_or_ci_changed")
        now = clock()
        require(timestamp(inventory["acquisition"]["started_at"]) <= now < timestamp(record["expires_at"])
                and (now - timestamp(inventory["acquisition"]["started_at"])).total_seconds()
                <= ev.policy.policy()["max_age_seconds"], "expired")
        gates[stage] = "pass:current"
        gates["approval"] = "pass:policy_and_tests"
        expires = min(
            timestamp(record["expires_at"]),
            timestamp(inventory["acquisition"]["started_at"]) +
            timedelta(seconds=ev.policy.policy()["max_age_seconds"]))
        result.update(paths=sorted(paths), ci_digest=evidence.digest(normal),
                      tree_sha=normal.get("tree_sha"), expires_at=expires.isoformat())
        result["evaluation"] = "PASS"
    except Exception as error:
        # Boundary for malformed archives, missing fields and transport failures.
        # Never log response bodies, URLs or credentials.
        reason = type(error).__name__
        if isinstance(error, (ev.t.ReviewError, read_probe.Stopped)) and str(error).replace("_", "").replace(" ", "").isalpha():
            reason = str(error)
        gates[stage] = "hold:" + reason[:80]
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("number", type=int)
    token = os.getenv("GH_TOKEN") or os.environ["GITHUB_TOKEN"]
    gh = read_probe.Reader(ev.t.REPOSITORY, token, {"calls": 0})
    result = evaluate(gh, parser.parse_args().number, evidence.transport(token))
    print(json.dumps(result, sort_keys=True))
    return int(result["evaluation"] != "PASS")


if __name__ == "__main__":
    raise SystemExit(main())
