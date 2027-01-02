"""E-11. One trusted invocation per develop tip. No workflow or live credentials installed."""

import json
import secrets
import sys
from http.client import HTTPSConnection

from . import final_gate as gate
from .dependabot_triage import REPOSITORY, branch_head, require, sha, timestamp

RULESET = 29414477


def confirm(action, target):
    """No stored permission. Each prompt requires a fresh, target-bound response."""
    require(sys.stdin.isatty() and sys.stdout.isatty(), "terminal")
    expected = f"{action} {target} {secrets.token_hex(8)}"
    require(input(f"Type {expected} to proceed, otherwise HOLD: ") == expected, "stop")


def protected(gh):
    policy = gh.get(f"rulesets/{RULESET}")
    require(policy["id"] == RULESET and policy["source"] == REPOSITORY
            and policy["target"] == "branch" and policy["enforcement"] == "active"
            and policy["bypass_actors"] == [], "ruleset")
    rules = {r["type"]: r.get("parameters") for r in gh.get("rules/branches/develop")
             if r["ruleset_id"] == RULESET and r["ruleset_source"] == REPOSITORY
             and r["ruleset_source_type"] == "Repository"}
    require({"pull_request", "deletion", "non_fast_forward"} <= rules.keys(), "branch")
    checks = rules["required_status_checks"]
    require(checks["strict_required_status_checks_policy"] is True
            and {"context": "PR Validation Gate", "integration_id": gate.ci.APP_ID}
            in checks["required_status_checks"], "strict")
    require({"tool": "CodeQL", "security_alerts_threshold": "high_or_higher",
             "alerts_threshold": "errors"} in rules["code_scanning"]["code_scanning_tools"], "codeql")


def _put_merge(number, head, token):
    """Single request, no redirects or retries. Token provided only by the trusted operator."""
    client = HTTPSConnection("api.github.com", timeout=15)
    try:
        path = f"/repos/{REPOSITORY}/pulls/{gate.ci.positive(number)}/merge"
        client.request("PUT", path, json.dumps(dict(sha=sha(head), merge_method="merge")),
                       {"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                        "User-Agent": "devcontainer-e11"})
        response = client.getresponse()
        if response.status == 200:
            return json.loads(response.read())
    finally:
        client.close()


def reconcile(gh, subject, tree, response):
    tip = branch_head(gh)
    pr = gh.get(f'pulls/{subject["number"]}')
    if pr["merged"] is False and pr["state"] == "open" and tip == subject["base_sha"]:
        return "HOLD_OPEN"
    commit = gh.get(f"git/commits/{tip}")
    require(pr["merged"] is True and pr["state"] == "closed" and pr["base"]["ref"] == "develop"
            and pr["head"]["sha"] == subject["head_sha"] and pr["merge_commit_sha"] == tip
            and [p["sha"] for p in commit["parents"]] == [subject["base_sha"], subject["head_sha"]]
            and commit["tree"]["sha"] == tree and branch_head(gh) == tip, "post_merge")
    if response is None:
        return "HOLD_MERGED_OBSERVED"
    require(response["merged"] is True and response["sha"] == tip, "response")
    return "MERGED"


def execute(gh, number, pinned, download, send, clock=gate.ev.policy.utcnow):
    """Trusted caller supplies read client and isolated writer. Never accept serialized Gate results."""
    try:
        require(gate.ci.positive(number) and branch_head(gh) == sha(pinned), "stop")
        target = f"{number}:{pinned}:{sha(gh.get(f'pulls/{number}')['head']['sha'])}"
        confirm("START", target)
        result = gate.evaluate(gh, number, download, clock)
        gates = result["gates"]
        require(result["evaluation"] == "PASS" and all(gates[k].startswith("pass:") for k in (
            "candidate_policy", "trusted_ci", "approval", "vulnerability_delta", "revalidation")), "gate")
        subject = result["subject"]
        head = sha(subject["head_sha"])
        tree = sha(result["tree_sha"])
        require(subject["number"] == number and subject["develop_sha"] == subject["base_sha"] == pinned
                and target == f"{number}:{pinned}:{head}" and result["delta_policy"] == 3, "identity")
        latest = gate.ci.inspect(gh, subject, set(result["paths"]), clock())
        require(gate.evidence.digest(latest) == result["ci_digest"], "ci_changed")
        protected(gh)
        pr = gh.get(f"pulls/{number}")
        require(pr["state"] == "open" and pr["draft"] is False and pr["mergeable"] is True
                and pr["mergeable_state"] == "clean" and pr["auto_merge"] is None
                and pr["user"]["login"] == "dependabot[bot]" and pr["base"]["ref"] == "develop"
                and pr["head"]["sha"] == head and pr["base"]["sha"] == pinned
                and pr["merge_commit_sha"] == sha(subject["merge_sha"]), "changed")
        require(branch_head(gh) == pinned and clock() < timestamp(result["expires_at"]), "execution_safety")
        confirm("MERGE", target)
        require(clock() < timestamp(result["expires_at"]), "expired")
    except Exception:
        return "HOLD"
    try:
        response = send(number, head)
    except Exception:
        response = None
    try:
        return reconcile(gh, subject, tree, response)
    except Exception:
        return "HOLD_UNKNOWN"


def run_once(number, pinned, read_token, writer_token):
    """Operator entry point. Resolve the separate writer credential only at submission."""
    gh = gate.read_probe.Reader(REPOSITORY, read_token, {"calls": 0})

    def send(pr, head):
        return _put_merge(pr, head, writer_token())

    return execute(gh, number, pinned, gate.evidence.transport(read_token), send)
