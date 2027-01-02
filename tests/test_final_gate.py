"""No credentials or network. Archive replay is exercised in test_delta_evidence."""

from copy import deepcopy
from datetime import datetime, timezone
from unittest.mock import Mock

import pytest

from scripts import final_gate as gate


@pytest.mark.parametrize("case", ["ok", "candidate", "push_only", "deny", "review", "latest", "ci", "merge", "expired"])
def test_gate(monkeypatch, case):
    now = datetime(2027, 1, 1, tzinfo=timezone.utc)
    base, head, merge = ("a"*40, "b"*40, "c"*40)
    dep = dict(file=".github/workflows/NativeInputs.yml", ecosystem="github-actions",
               name="docker/build-push-action", location=["job", "native", "step", "name", "Build Docker image"],
               after=dict(ref="d"*40))
    push = dict(dep, file=".github/workflows/DockerImageScan.yml", location=["job", "image", "step", "name", "Build"])
    deps = [push] if case == "push_only" else [dep, push]
    row = dict(number=246, candidate_status="human_review" if case == "candidate" else "candidate",
               reasons=["versions_only"], triage=dict(dependencies=deps, files=[dict(filename=d["file"]) for d in deps],
               pr=dict(base=dict(sha=base), head=dict(sha=head))))
    inventory = dict(prs=[row], develop_sha=base, acquisition=dict(started_at=now.isoformat()))
    latest = deepcopy(inventory)
    if case == "latest":
        latest["prs"][0]["candidate_status"] = "revalidate"
    monkeypatch.setattr(gate.ev.policy, "collect_inventory", Mock(side_effect=[(inventory, []), (latest, [])]))
    ci = dict(run_id=1, attempt=2, codeql=dict(run_id=3, attempt=1))
    report = dict(outcome=case if case in ("deny", "review") else "clear", findings=[])
    record = dict(merge_sha=merge, expires_at=now.isoformat() if case == "expired" else "2027-01-01T00:05:00Z",
                  details=dict(ci=ci, rules=dict(version=3), report=report, jev="approve"))
    monkeypatch.setattr(gate.evidence, "_collect", Mock(return_value=record))
    monkeypatch.setattr(gate.ci, "inspect", Mock(return_value=dict(ci, attempt=3) if case == "ci" else ci))
    monkeypatch.setattr(gate.ev, "current", Mock(return_value=head if case == "merge" else merge))
    result = gate.evaluate(object(), 246, None, lambda: now)
    assert result["evaluation"] == ("PASS" if case == "ok" else "HOLD")
    assert result["merge_authorized"] is False and result["decision"] == "HOLD"
    assert result["gates"]["execution_safety"] == "hold:read_only_stop"
    assert result["gates"]["approval"].startswith("pass:") == (case == "ok")
