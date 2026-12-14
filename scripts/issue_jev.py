"""Entry point for the opt-in, isolated develop dispatch. No approval capability."""

import json
import os
from pathlib import Path

from . import jev_evidence as e
from .dependabot_triage import REPOSITORY, require, sha
from .trusted_ci import REPO_ID, positive

ROOT = Path("/run/jev-issuer")


def dispatch(gh, env, profile, key, api_key, clock=e.ev.policy.utcnow):
    profile.approved()
    code = sha(env["GITHUB_SHA"])
    require(env["GITHUB_REPOSITORY"] == REPOSITORY and int(env["GITHUB_REPOSITORY_ID"]) == REPO_ID
            and env["GITHUB_EVENT_NAME"] == "workflow_dispatch" and env["GITHUB_REF"] == "refs/heads/develop"
            and env["GITHUB_WORKFLOW_REF"] == f"{REPOSITORY}/{e.WORKFLOW}@refs/heads/develop"
            and env["DEFINITION_SHA"] == code == e.t.branch_head(gh), "dispatch")
    rid, attempt = (positive(int(env[k])) for k in ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT"))
    run = gh.get(f"actions/runs/{rid}")
    require(positive(run["id"]) == rid and positive(run["run_attempt"]) == attempt
            and positive(run["workflow_id"]) == profile.workflow_id and run["path"] == e.WORKFLOW
            and run["head_sha"] == code and run["head_branch"] == "develop" and run["event"] == "workflow_dispatch"
            and positive(run["repository"]["id"]) == REPO_ID and run["status"] == "in_progress"
            and positive(run["actor"]["id"]) == positive(run["triggering_actor"]["id"]) == profile.actor_id,
            "run")
    data = gh.get(f"actions/runs/{rid}/attempts/{attempt}/jobs?per_page=100")
    job, = data["jobs"]
    require(positive(data["total_count"]) == 1 and job["name"] == "Issue Jev evidence"
            and job["status"] == "in_progress" and job["head_sha"] == code
            and positive(job["run_id"]) == rid and positive(job["run_attempt"]) == attempt, "job")
    origin = dict(workflow_sha=code, workflow_id=profile.workflow_id, actor_id=profile.actor_id,
                  event=run["event"], run_id=rid, attempt=attempt, run_number=positive(run["run_number"]),
                  job_id=positive(job["id"]))
    number = positive(int(env["PR_NUMBER"]))
    return e.issue(gh, number, profile, profile.approved(), origin, key, api_key, clock)


def main():
    os.umask(0o077)
    env = os.environ
    gh = e.jev.ReadOnlyGitHub(REPOSITORY, env["GH_TOKEN"])
    profile = e.Profile(**json.loads((ROOT / "profile.json").read_text(), object_pairs_hook=e.unique))
    raw = dispatch(gh, env, profile, ROOT / "evaluation", (ROOT / "api-key").read_text().strip())
    out = ROOT / "outbox" / f'{int(env["GITHUB_RUN_ID"])}-{int(env["GITHUB_RUN_ATTEMPT"])}.json'
    with out.open("xb") as dest:
        dest.write(raw)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("Jev evidence issuance failed") from None
