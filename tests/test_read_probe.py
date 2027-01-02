"""Transport and inventory controls. No network."""

from io import BytesIO
import json
from unittest.mock import patch

import pytest
from scripts import read_probe as p


def reader():
    return p.Reader(p.ev.t.REPOSITORY, "test-only", dict(calls=0))


def responses(*pages):
    def read(request, timeout):
        assert request.get_method() == "GET"
        assert request.get_header("Authorization") == "Bearer test-only"
        response = BytesIO(json.dumps(next(items)).encode())
        response.headers = {"X-RateLimit-Limit": "1000", "X-RateLimit-Remaining": "900"}
        return response

    items = iter(pages)
    return patch("urllib.request.OpenerDirector.open", side_effect=read)


def test_inventory():
    gh = reader()
    ref = {"object": {"sha": "1" * 40}}
    with responses({"id": p.ev.ci.REPO_ID}, ref, [], [], ref, [], ref):
        p.inventory(gh)
    assert gh.stats["complete"] and gh.stats["calls"] == 7 and gh.stats["candidates"] == 0


@pytest.mark.parametrize("code", [401, 403, 429, None])
def test_stop(code):
    error = p.api.urllib.error.HTTPError("url", code, "error", {}, None) if code else TimeoutError()
    with patch("urllib.request.OpenerDirector.open", side_effect=error) as call:
        with pytest.raises(p.Stopped):
            reader().upstream("actions/checkout").get("git/ref/tags/v6")
        assert call.call_count == 1


def test_no_token():
    with pytest.raises(p.api.ReviewError):
        p.Reader("a/b", "", {})


def test_anonymous():
    with pytest.raises(p.Stopped):
        reader().headers({"X-RateLimit-Limit": "60", "X-RateLimit-Remaining": "59"})


def test_partial(monkeypatch):
    gh = reader()
    gh.more = True
    monkeypatch.setattr(gh, "get", lambda path: [])
    with pytest.raises(p.Stopped):
        gh.pages("pulls")


def test_missing_next(monkeypatch):
    gh = reader()
    pages = iter([(True, [{}] * 10), (False, [])])

    def read(path):
        gh.more, page = next(pages)
        return page

    monkeypatch.setattr(gh, "get", read)
    with pytest.raises(p.Stopped, match="pagination_changed"):
        gh.pages("pulls")


def test_historical_corrupt(monkeypatch):
    gh = reader()
    monkeypatch.setattr(gh, "get", lambda path: dict(run_started_at="", updated_at="", artifacts=[], total_count=0))
    monkeypatch.setattr(p.ev.ci, "artifact_metadata", lambda *a, **kw: dict(id=1, digest="sha256:" + "a" * 64))
    monkeypatch.setattr(p.delta, "transport", lambda token: lambda *a: b"corrupt")
    with pytest.raises(p.api.ReviewError, match="digest"):
        p.historical(gh)


def test_coverage():
    gh = reader()
    gh.stats["metadata"] = p.Counter()
    head = "a" * 40
    run = dict(id=12, run_number=7, head_sha=head, workflow_id=p.ev.ci.WORKFLOW_ID)
    with responses([{"id": 2}], [], dict(total_count=1, workflow_runs=[run]),
                   dict(total_count=1, artifacts=[{"id": 3}])):
        p.coverage(gh, dict(number=1, triage=dict(pr=dict(head=dict(sha=head)))))
    assert gh.stats["metadata"] == dict(reviews=1, runs=1, latest_artifacts=1)


def test_deny_anonymous_cli(monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("GH_TOKEN", "ignored")
    with patch("urllib.request.OpenerDirector.open") as call:
        assert p.main() == 1 and not call.called
    result = json.loads(capsys.readouterr().out)
    assert not result["complete"] and result["merge_authorized"] is False
    assert result["trusted_code_sha"] is None and result["status"] == "unknown"


def test_dispatch_permissions():
    workflow = (p.ev.t.ROOT / ".github/workflows/ReadProbe.yml").read_text()
    data = p.ev.t.yaml.load(workflow, Loader=p.ev.t.yaml.BaseLoader)
    assert set(data["on"]) == {"workflow_dispatch"} and data["permissions"] == {}
    job, = data["jobs"].values()
    assert job["permissions"] == dict.fromkeys(["checks", "actions", "contents", "pull-requests"], "read")
    assert job["if"] == "github.ref == 'refs/heads/develop'" and "environment" not in job
    checkout, probe = job["steps"]
    assert checkout["with"] == {"ref": "${{ github.sha }}", "persist-credentials": "false"}
    assert probe["env"]["GITHUB_TOKEN"] == "${{ github.token }}" and "secrets." not in workflow


@pytest.fixture
def probe(monkeypatch, tmp_path, capsys):
    """Run the real policy, evidence observer and CLI over synthetic REST data."""
    import test_merge_policy as mp

    f = mp.fixtures
    monkeypatch.setattr(f, "REPO", p.ev.t.REPOSITORY)
    monkeypatch.setattr(f, "PR_BASE", f.DEVELOP)
    path = tmp_path / "summary"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(path))
    monkeypatch.setenv("GITHUB_TOKEN", "never-print-credential")
    monkeypatch.delenv("HISTORICAL", raising=False)
    monkeypatch.setattr(p.ev.policy, "utcnow", lambda: mp.NOW)

    def run(case="none"):
        data = [f.npm(1)]
        if case == "multiple":
            data.append(f.evidence(3, f.PIP, "yamllint==1.0.0\n", "yamllint==1.0.1\n", "yamllint==1.0.0\n"))
        if case == "excluded":
            data[0]["pr"]["base"]["sha"] = "a" * 40
        snapshot = mp.snapshot(*data)
        monkeypatch.setattr(p.ev.t, "collect", lambda gh: snapshot)
        original = p.ev.policy.collect_inventory

        def collect(gh):
            result, raw = original(gh)
            if case == "unsafe":
                row = result["prs"][0]
                secret = "never-print-credential | <script> [url](https://evil/?sig=key)\n::warning::"
                row["reasons"].append(secret)
                row["triage"]["pr"]["html_url"] = secret
                row["triage"]["dependencies"][0].update(name=secret, after={"version": secret})
            return result, raw

        monkeypatch.setattr(p.ev.policy, "collect_inventory", collect)
        monkeypatch.setattr(p.ev.t, "listing", lambda gh: {d["pr"]["number"]: d["pr"] for d in data})
        monkeypatch.setattr(p.ev.t, "branch_head", lambda gh: f.DEVELOP)
        final = iter(["c" * 40, "c" * 40, "d" * 40])
        merges = iter(["c" * 40, "d" * 40, "c" * 40])

        def current(gh, row, develop):
            if case == "late_change":
                return next(final)
            return next(merges) if case == "changed" else "c" * 40

        monkeypatch.setattr(p.ev, "current", current)
        monkeypatch.setattr(p.Reader, "pages", lambda *args: [])

        def get(gh, endpoint):
            if not endpoint:
                return {"id": p.ev.ci.REPO_ID}
            if case == "api":
                raise p.Stopped("api_error")
            if "artifacts" in endpoint:
                return dict(total_count=0, artifacts=[])
            assert "workflows/" in endpoint
            if case == "expired":
                monkeypatch.setattr(p.ev.policy, "utcnow", lambda: mp.NOW + p.ev.timedelta(seconds=600))
            return dict(total_count=0, workflow_runs=[])

        monkeypatch.setattr(p.Reader, "get", get)

        def inspect(gh, target, paths, now):
            if case == "ci_error":
                raise p.api.AcquisitionError("never-print-credential")
            if case == "ci_expired":
                raise p.ev.ci.ExpiredRun("old")
            if case in ("approval", "delta") or target["number"] == 3:
                return dict(started_at=mp.NOW.isoformat(), run_id=123, codeql=dict(started_at=mp.NOW.isoformat()),
                            jobs={}, attempt=1)
            return p.ev.ci.run_inventory(gh, target)

        monkeypatch.setattr(p.ev.ci, "inspect", inspect)
        if case == "undated":
            observe = p.ev.observe

            def undated(gh, row, develop, start):
                observe(gh, row, develop, start)
                for kind in ("trusted_ci", "approval"):
                    row["gates"][kind]["freshness"] = "unverified"

            monkeypatch.setattr(p.ev, "observe", undated)
        if case == "delta":
            monkeypatch.setattr(p.ev.approval_evidence, "inspect", lambda *args: {"review": "current_head"})
            monkeypatch.setattr(p.delta, "inventory", lambda *args: (dict(run_id=123, jobs={}, attempt=1), {"comparison": {"id": 99}}))
        status = p.main()
        return status, json.loads(capsys.readouterr().out), path.read_text()

    return run


def test_missing_ci(probe):
    status, stats, summary = probe()
    assert status == 0 and stats["complete"] and stats["candidates"] == 1
    row, = stats["prs"]
    assert row["candidate_status"] == "candidate" and not row["merge_authorized"]
    assert row["evidence"]["trusted_ci"]["structure"] == "missing"
    assert row["evidence"]["trusted_ci"]["acquisition"] == "collected"
    assert "trusted_ci `missing`" in summary


def test_missing_approval(probe):
    status, stats, summary = probe("approval")
    assert status == 0 and stats["complete"]
    gates = stats["prs"][0]["evidence"]
    assert gates["approval"]["structure"] == "missing"
    assert gates["trusted_ci"]["gap"] == "archive_missing"
    assert "approval `missing`" in summary


def test_missing_delta(probe):
    status, stats, summary = probe("delta")
    assert status == 0 and stats["complete"]
    gates = stats["prs"][0]["evidence"]
    assert gates["vulnerability_delta"]["acquisition"] == "incomplete"
    assert "producer_receipts_required" in summary and "producer_unverified" in summary
    assert all(g["status"] == "unknown" and g["authenticity"] == "unverified" for g in gates.values())


def test_reports(probe):
    status, stats, summary = probe("multiple")
    assert status == 0 and stats["observed"] == stats["candidates"] == 2
    assert [r["number"] for r in stats["prs"]] == [1, 3]
    assert [r["evidence"]["trusted_ci"]["structure"] for r in stats["prs"]] == ["missing", "valid"]
    assert "secretlint 1.0.0 → 1.0.1" in summary and "yamllint" in summary
    assert "[#1]" in summary and "[#3]" in summary and "マージ不許可" in summary


def test_zero_candidates(probe):
    status, stats, summary = probe("excluded")
    assert status == 0 and stats["complete"] and stats["candidates"] == 0
    row, = stats["prs"]
    assert row["base_sha"] != row["develop_sha"] and "base_mismatch" in row["reasons"]
    assert "human_review" in summary and "base_mismatch" in summary and "no_runs" in summary


@pytest.mark.parametrize("case", ["api", "ci_error", "changed", "late_change", "expired", "ci_expired"])
def test_revalidate(probe, case):
    status, stats, summary = probe(case)
    assert status == 1 and not stats["complete"] and not stats["merge_authorized"]
    assert "prs" not in stats and "再取得" in summary and "never-print" not in str(stats)


def test_safe_output(probe):
    status, stats, summary = probe("unsafe")
    assert status == 0 and stats["complete"]
    public = json.dumps(stats) + summary
    assert f"https://github.com/{p.ev.t.REPOSITORY}/pull/1" in summary
    for forbidden in ("never-print", "<script>", "evil", "sig=", "::warning::"):
        assert forbidden not in public


def test_undated_absence(probe):
    status, stats, summary = probe("undated")
    assert status == 0 and stats["complete"] and stats["freshness"] == "fresh"
    for kind in ("trusted_ci", "approval"):
        gate = stats["prs"][0]["evidence"][kind]
        assert gate["freshness"] == "unverified" and gate["structure"] == "missing"
        assert gate["status"] == "unknown"


def test_change_signal(probe, monkeypatch):
    # Isolate the observer warning even when another observation still looks current.
    observe = p.ev.observe

    def warn(gh, row, develop, start):
        observe(gh, row, develop, start)
        row["gates"]["approval"]["uncertainty"].append("pr_changed_or_unavailable")

    monkeypatch.setattr(p.ev, "observe", warn)
    status, stats, _ = probe()
    assert status == 1 and stats["revalidation_required"] and not stats["complete"]
