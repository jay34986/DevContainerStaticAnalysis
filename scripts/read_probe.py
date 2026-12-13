"""Non-authoritative Actions measurements. No credentials other than the read-only job token."""

from collections import Counter
import hashlib
import json
import os
from time import monotonic

from . import delta_evidence as delta, jev_review as api, merge_evidence as ev
from .dependabot_triage import require, timestamp


class Stopped(Exception):
    """Abort even when triage normally retains partial observations."""


class Reader(api.ReadOnlyGitHub):
    def __init__(self, repository, token, stats):
        super().__init__(repository, token)
        self.stats = stats

    def upstream(self, repository):
        return Reader(repository, self.token, self.stats)

    def headers(self, headers):
        limit = int(headers["X-RateLimit-Limit"])
        if limit <= 60:
            raise Stopped("anonymous_rate")
        self.stats.update(limit=limit, remaining=int(headers["X-RateLimit-Remaining"]))
        self.more = 'rel="next"' in headers.get("Link", "")

    def get(self, path):
        self.stats["calls"] += 1
        try:
            return api.request_json(f"https://api.github.com/repos/{self.repository}/{path}".rstrip("/"),
                                    self.token, observe=self.headers)
        except api.AcquisitionError as exc:
            raise Stopped(str(exc)) from None

    def pages(self, path, key=None):
        # Probe the following page even after a short page. Never follow a supplied URL.
        rows = []
        expected = None
        for index in range(1, api.MAX_PAGES + 1):
            data = self.get(f"{path}{'&' if '?' in path else '?'}per_page=10&page={index}")
            page = data[key] if key else data
            if not isinstance(page, list) or len(page) > 10 or (self.more and len(page) != 10):
                raise Stopped("partial_page")
            if expected is not None and expected != bool(page):
                raise Stopped("pagination_changed")
            expected = self.more
            if not page:
                return rows
            rows.extend(api.json_object(item) for item in page)
        raise Stopped("page_limit")


def coverage(gh, row):
    """Count visible review and CI metadata even on ineligible heads. No verdict."""
    target = row["triage"]["pr"]
    reviews = gh.pages(f'pulls/{row["number"]}/reviews')
    require(len({ev.ci.positive(r["id"]) for r in reviews}) == len(reviews), "duplicate_review")
    counts = gh.stats["metadata"]
    counts["reviews"] += len(reviews)
    head = target["head"]["sha"]
    try:
        runs = ev.ci.run_inventory(gh, {"head_sha": head})
    except ev.ci.MissingEvidence:
        counts["heads_without_ci"] += 1
        return
    counts["runs"] += len(runs)
    latest = runs[-1]
    require(latest["head_sha"] == head and latest["workflow_id"] == ev.ci.WORKFLOW_ID, "run")
    page = gh.get(f'actions/runs/{latest["id"]}/artifacts?per_page=100')
    require(len({ev.ci.positive(a["id"]) for a in page["artifacts"]})
            == len(page["artifacts"]) == page["total_count"], "partial")
    counts["latest_artifacts"] += len(page["artifacts"])


def inventory(gh):
    require(gh.get("")["id"] == ev.ci.REPO_ID, "repository")
    result, _ = ev.policy.collect_inventory(gh)
    start = timestamp(result["acquisition"]["started_at"])
    develop = result["develop_sha"]
    rows = result["prs"]
    gh.stats.update(develop=develop, observed=len(rows),
                    classification=Counter(r["candidate_status"] for r in rows),
                    stale_base=sum(r["triage"]["pr"]["base"]["sha"] != develop for r in rows))
    require(result["complete"] is True, "incomplete")
    gh.stats["metadata"] = Counter()
    for row in rows:
        coverage(gh, row)
        if row["candidate_status"] == "candidate":
            ev.observe(gh, row, develop, start)
            require(all(row["gates"][k]["freshness"] == "current" for k in ("trusted_ci", "approval")),
                    "missing_or_changed")
    expected = {r["number"]: ev.t.listing_identity(r["triage"]["pr"]) for r in rows}
    require({n: ev.t.listing_identity(pr) for n, pr in ev.t.listing(gh).items()} == expected
            and ev.t.branch_head(gh) == develop, "changed")
    require(0 <= (ev.policy.utcnow() - start).total_seconds() < 600, "expired")
    gh.stats.update(complete=True, candidates=sum(r["candidate_status"] == "candidate" for r in rows))


def historical(gh):
    """#233 transport control only. Never unpack, execute or issue a receipt."""
    download = delta.transport(gh.token)
    for rid, names in ((49076873405, [delta.NORMAL]), (49076873442, delta.JOBS)):
        run = gh.get(f"actions/runs/{rid}")
        info = dict(run_id=rid, started_at=run["run_started_at"], last_job_completed_at=run["updated_at"],
                    run_head_sha="5e2ad55b558d23d2e880418a9e082e29a7d43956")
        page = gh.get(f"actions/runs/{rid}/artifacts?per_page=100")
        require(len(page["artifacts"]) == page["total_count"], "partial")
        for name in names:
            meta = ev.ci.artifact_metadata(page["artifacts"], info, ev.policy.utcnow(), name=name)
            gh.stats["calls"] += 1
            data = download(meta["id"], delta.LIMIT)
            began = monotonic()
            require("sha256:" + hashlib.sha256(data).hexdigest() == meta["digest"], "digest")
            gh.stats[name] = [meta["id"], len(data), round(monotonic() - began, 5)]
    gh.stats["complete"] = True


def main():
    tasks = (inventory, historical) if os.getenv("HISTORICAL") == "true" else (inventory,)
    for task in tasks:
        stats = dict(probe=task.__name__, calls=0, complete=False, trusted_code_sha=None,
                     authenticity="unverified", status="unknown", merge_authorized=False)
        began = monotonic()
        try:
            task(Reader(ev.t.REPOSITORY, os.environ["GITHUB_TOKEN"], stats))
        except Stopped as exc:
            stats["stop"] = str(exc)
        except ev.ERRORS as exc:
            stats["stop"] = type(exc).__name__
            if str(exc) in ("redirect", "digest", "download"):
                stats["stop"] = str(exc)
        stats["seconds"] = round(monotonic() - began, 3)
        print(json.dumps(stats, sort_keys=True))
        if not stats["complete"]:
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
