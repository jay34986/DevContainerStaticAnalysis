"""Non-authoritative Actions measurements. No credentials other than the read-only job token."""

from collections import Counter
import hashlib
import json
import os
import re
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
        except api.AcquisitionError:
            raise Stopped("api_error") from None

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
        return dict(reviews=len(reviews), runs=0, latest_artifacts=0)
    counts["runs"] += len(runs)
    latest = runs[-1]
    require(latest["head_sha"] == head and latest["workflow_id"] == ev.ci.WORKFLOW_ID, "run")
    page = gh.get(f'actions/runs/{latest["id"]}/artifacts?per_page=100')
    require(len({ev.ci.positive(a["id"]) for a in page["artifacts"]})
            == len(page["artifacts"]) == page["total_count"], "partial")
    counts["latest_artifacts"] += len(page["artifacts"])
    return dict(reviews=len(reviews), runs=len(runs), latest_artifacts=len(page["artifacts"]))


# Project only fixed codes and validated identifiers into public logs and Markdown.
CHECKS = ("scope", "comparison", "mergeable", "files", "dependencies", "versions_only",
          "unapplied", "independent", "triage", "complete", "inventory", "current_collection")
APPLICATION = "unapplied same_applied newer_applied inconsistent applied partially_applied unknown"
NAMES = set().union(*ev.t.LINTERS.values(), {
    "uv", "actions/checkout", "actions/download-artifact", "actions/upload-artifact",
    "docker/setup-buildx-action", "docker/build-push-action", "github/codeql-action/upload-sarif",
    "DavidAnson/markdownlint-cli2-action", "hadolint/hadolint-action",
})


def code(value, choices):
    return value if value in choices.split() else "unknown"


def update(dep):
    def version(role):
        value = (dep[role] or {}).get("version")
        return value if isinstance(value, str) and re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,9}){2}", value) else "?"

    name = dep["name"] if dep["name"] in NAMES else code(dep["ecosystem"], "docker pip npm github-actions")
    change = code(dep["update_type"], "added removed unsupported prerelease same downgrade major minor patch")
    return f'{name} {version("before")} → {version("after")} ({change}, {code(dep["application"], APPLICATION)})'


def evidence(row, metadata, now):
    result = {}
    candidate = row["candidate_status"] == "candidate"
    for kind in ev.KINDS:
        state = dict(acquisition="not_evaluated", structure="not_evaluated", freshness="unverified",
                     authenticity="unverified", status="unknown")
        if candidate:
            gate = row["gates"][kind]
            require("pr_changed_or_unavailable" not in gate["uncertainty"]
                    and "invalid_or_expired" not in gate["uncertainty"]
                    and timestamp(gate["verified_at"]) <= now < timestamp(gate["expires_at"]), "revalidate")
            if kind != "vulnerability_delta":
                # A successful empty observation need not have a fresh evidence object.
                absent = gate["structure"] == "missing" and gate["freshness"] == "unverified"
                require(gate["acquisition"] == "collected" and (gate["freshness"] == "current" or absent),
                        "revalidate")
            state.update(acquisition=code(gate["acquisition"], "collected incomplete"),
                         structure=code(gate["structure"], "valid invalid missing not_evaluated"),
                         freshness=code(gate["freshness"], "current unverified"))
        if kind == "vulnerability_delta":
            state["gap"] = "producer_receipts_required"
        elif not candidate:
            count = metadata["runs" if kind == "trusted_ci" else "reviews"]
            state["gap"] = "not_evaluated" if count else ("no_runs" if kind == "trusted_ci" else "no_reviews")
        elif state["structure"] != "valid":
            state["gap"] = state["structure"]
            if state["structure"] == "missing":
                state["freshness"] = "unverified"
        elif kind == "trusted_ci":
            archive = gate["details"]["archive_observation"]
            require(archive["acquisition"] == "collected", "revalidate")
            state["gap"] = "archive_missing" if archive["structure"] == "missing" else "producer_unverified"
        else:
            state["gap"] = "jev_unverified"
        result[kind] = state
    return result


def report(row, develop, metadata, now):
    triage = row["triage"]
    pr = triage["pr"]
    number = ev.ci.positive(row["number"])
    deps = triage["dependencies"]
    reasons = [key for key in CHECKS if row["checks"][key] is False]
    if pr["base"]["sha"] != develop:
        reasons.append("base_mismatch")
    return dict(number=number, url=f"https://github.com/{ev.t.REPOSITORY}/pull/{number}",
                candidate_status=code(row["candidate_status"], "candidate rejected revalidate human_review"),
                reasons=reasons or ["policy_match"], head_sha=ev.t.sha(pr["head"]["sha"]),
                base_sha=ev.t.sha(pr["base"]["sha"]), develop_sha=develop,
                application=code(triage["application"], APPLICATION), updates=[update(d) for d in deps[:5]],
                omitted=len(deps[5:]), metadata=metadata, evidence=evidence(row, metadata, now),
                complete=True, freshness="fresh", authenticity="unverified", merge_authorized=False)


def summary(stats):
    lines = ["## Dependabot 読み取り結果", "", "マージ不許可 · 真正性未確認"]
    if not stats["complete"]:
        return "\n".join(lines + ["", "全件取得未完了。再取得が必要です。"])
    lines += ["", f'全件取得完了 · {stats["observed"]} 件 · 候補 {stats["candidates"]} 件',
              f'develop `{stats["develop"]}`', "",
              "| PR | 判定・理由 | head / base | 更新・適用状況 | 証拠不足 |",
              "| --- | --- | --- | --- | --- |"]
    for pr in stats["prs"]:
        changes = "<br>".join(f"`{item}`" for item in pr["updates"])
        if pr["omitted"]:
            changes += f'<br>ほか {pr["omitted"]} 件'
        gaps = "<br>".join(f'{k} `{v["gap"]}`' for k, v in pr["evidence"].items())
        lines.append(f'| [#{pr["number"]}]({pr["url"]}) | {pr["candidate_status"]}<br>'
                     f'`{", ".join(pr["reasons"])}` | `{pr["head_sha"][:12]}`<br>`{pr["base_sha"][:12]}` | '
                     f'{pr["application"]}<br>{changes} | {gaps} |')
    return "\n".join(lines)


def inventory(gh):
    require(gh.get("")["id"] == ev.ci.REPO_ID, "repository")
    result, _ = ev.policy.collect_inventory(gh)
    start = timestamp(result["acquisition"]["started_at"])
    require(result["complete"] is True and result["freshness"] == "fresh", "incomplete")
    develop = ev.t.sha(result["develop_sha"])
    rows = result["prs"]
    gh.stats["metadata"] = Counter()
    observations = []
    for row in rows:
        observations.append(coverage(gh, row))
        if row["candidate_status"] == "candidate":
            ev.observe(gh, row, develop, start)
    for row in rows:
        if row["candidate_status"] == "candidate":
            require(ev.current(gh, row, develop) == row["gates"]["trusted_ci"]["merge_sha"], "changed")
    expected = {r["number"]: ev.t.listing_identity(r["triage"]["pr"]) for r in rows}
    require({n: ev.t.listing_identity(pr) for n, pr in ev.t.listing(gh).items()} == expected
            and ev.t.branch_head(gh) == develop, "changed")
    now = ev.policy.utcnow()
    require(0 <= (now - start).total_seconds() < 600, "expired")
    reports = [report(row, develop, meta, now) for row, meta in zip(rows, observations, strict=True)]
    gh.stats.update(complete=True, develop=develop, observed=len(rows), prs=reports,
                    started_at=start.isoformat(), evaluated_at=now.isoformat(), freshness="fresh",
                    classification=Counter(r["candidate_status"] for r in reports),
                    stale_base=sum(r["base_sha"] != develop for r in reports),
                    candidates=sum(r["candidate_status"] == "candidate" for r in reports))


def historical(gh):
    """#233 transport control only. Never unpack, execute or issue a receipt."""
    download = delta.transport(gh.token)
    historical_names = ["delta-base-amd64", "delta-merge-amd64", "delta-base-arm64", "delta-merge-arm64",
                        "vulnerability-delta"]
    for rid, names in ((49076873405, ["devcontainer-security"]), (49076873442, historical_names)):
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
            if str(exc) in ("redirect", "digest", "download", "changed", "expired", "incomplete", "revalidate"):
                stats["stop"] = str(exc)
        if task is inventory and not stats["complete"]:
            stats.update(freshness="unverified", status="unknown", revalidation_required=True)
        stats["seconds"] = round(monotonic() - began, 3)
        print(json.dumps(stats, sort_keys=True))
        if task is inventory and os.getenv("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as stream:
                print(summary(stats), file=stream)
        if not stats["complete"]:
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
