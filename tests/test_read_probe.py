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
