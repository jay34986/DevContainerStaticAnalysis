"""Synthetic API and ephemeral SSH keys. No production provenance."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
from io import BytesIO
import json
from pathlib import Path
import subprocess
from unittest.mock import Mock
from zipfile import BadZipFile, ZipFile

import pytest
import test_merge_evidence as fixtures
from scripts import delta_evidence as e, delta_scan as scan
from scripts.jev_review import ReviewError

NOW = datetime(2026, 12, 13, tzinfo=timezone.utc)
TIME = NOW.isoformat()
END = (NOW + timedelta(hours=1)).isoformat()


def test_immutable(tmp_path):
    path = tmp_path / "db"
    path.write_bytes(b"a")
    db = dict(status=dict(path=str(path)), expanded=scan.sha256(path))
    scan.unchanged(db)
    path.write_bytes(b"b")
    with pytest.raises(ValueError):
        scan.unchanged(db)
    path.unlink()
    with pytest.raises(FileNotFoundError):
        scan.unchanged(db)


@pytest.mark.parametrize("bad", ["missing", "resolved", "observed", "settings", "config"])
def test_conditions(bad):
    reports = {k: dict(resolved=1, observed=2, settings=3, rescan=dict(config="a"))
               for k in e.JOBS if k.startswith("delta-")}
    scan.conditions(reports)
    arm = reports["delta-merge-arm64"]
    if bad == "missing":
        del reports["delta-merge-arm64"]
    elif bad == "config":
        arm["rescan"]["config"] = "b"
    else:
        arm[bad] = 9
    with pytest.raises(ValueError):
        scan.conditions(reports)


def zipped(*names):
    out = BytesIO()
    with ZipFile(out, "w") as archive:
        for name in names:
            archive.writestr(name, b'{"a":1}')
    return out.getvalue()


def test_unpack(tmp_path, monkeypatch):
    raw = zipped("safe.json")
    e.unpack(raw, tmp_path, {"safe.json"})
    with pytest.warns(UserWarning):
        duplicate = zipped("safe.json", "safe.json")
    for bad in (duplicate, zipped("../escape"), zipped("/absolute"), zipped("a\\b"), b"bad"):
        with pytest.raises((ReviewError, BadZipFile)):
            e.unpack(bad, tmp_path, {"safe.json"})
    monkeypatch.setattr(e, "LIMIT", 1)
    with pytest.raises(ReviewError):
        e.unpack(raw, tmp_path, {"safe.json"})


@pytest.fixture
def api():
    run = dict(fixtures.run(), workflow_id=e.WORKFLOW_ID, path=e.WORKFLOW,
               created_at=TIME, run_started_at=TIME, updated_at=TIME)
    jobs, items = [], []
    for i, (name, job) in enumerate(e.JOBS.items(), 1):
        jobs.append(dict(id=i, name=job, run_id=123, run_attempt=2, head_sha=fixtures.HEAD,
                         started_at=TIME, completed_at=TIME, **fixtures.SUCCESS))
        items.append(dict(id=100+i, name=name, digest="sha256:" + hashlib.sha256(b"zip").hexdigest(),
                          expired=False, created_at=TIME, expires_at=END,
                          workflow_run=dict(id=123, head_sha=fixtures.HEAD, repository_id=e.ci.REPO_ID)))
    data = [dict(workflow_runs=[run], total_count=1), dict(jobs=jobs, total_count=len(jobs)),
            dict(artifacts=items, total_count=len(items))]
    gh = Mock()
    gh.get.side_effect = lambda path: data[0 if "workflows/" in path else 1 if "/jobs?" in path else 2]
    return gh, data


@pytest.mark.parametrize("case", ["failed", "cancelled", "running", "partial", "attempt", "duplicate", "expired", "job", "sha"])
def test_latest(api, case):
    gh, (runs, jobs, artifacts) = api
    e.inventory(gh, fixtures.TARGET, NOW)
    if case in ("failed", "cancelled", "running"):
        run = runs["workflow_runs"][0]
        earlier = (NOW - timedelta(minutes=1)).isoformat()
        runs["workflow_runs"].append(dict(run, id=100, run_number=22, created_at=earlier, run_started_at=earlier, updated_at=earlier))
        runs["total_count"] += 1
        # A genuine older successful run must remain fully usable if selected.
        # Otherwise a stale-run mutant might only fail on the wrong job ID.
        for j in jobs["jobs"]:
            j.update(run_id=100, started_at=earlier, completed_at=earlier)
        for item in artifacts["artifacts"]:
            item.update(created_at=earlier)
            item["workflow_run"]["id"] = 100
        run["conclusion"] = case
        if case == "running":
            run["status"] = "in_progress"
    elif case == "partial":
        artifacts["total_count"] += 1
    elif case == "duplicate":
        artifacts["artifacts"].append(dict(artifacts["artifacts"][0], id=999))
        artifacts["total_count"] += 1
    elif case == "expired":
        artifacts["artifacts"][0]["expires_at"] = TIME
    else:
        jobs["jobs"][0][dict(attempt="run_attempt", job="run_id", sha="head_sha")[case]] = 1
    with pytest.raises(ReviewError):
        e.inventory(gh, fixtures.TARGET, NOW)


def test_receipt(tmp_path, api):
    key = tmp_path / "issuer"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key], check=True)
    public = " ".join(key.with_suffix(".pub").read_text().split()[:2])
    info, archives = e.inventory(api[0], fixtures.TARGET, NOW)
    meta = archives["delta-base-amd64"]
    expected = e.binding(fixtures.TARGET, dict(base="a", merge="b"), dict(version=1), info, meta)
    receipt = e.issue(expected, b"zip", key, NOW)

    def check(raw=receipt, data=b"zip", observation=expected):
        return e.authenticate(raw, public, observation, meta, data, info, NOW)

    assert check()["issued_at"] == TIME
    with pytest.raises(ReviewError):
        check(data=b"replacement")
    for field in expected:
        with pytest.raises(ReviewError):
            check(observation=dict(expected, **{field: "other"}))
    fake = json.loads(receipt)
    fake["body"]["name"] = "delta-merge-amd64"
    with pytest.raises(ReviewError):
        check(e.encode(fake), observation=dict(expected, name="delta-merge-amd64"))


def test_unknown(monkeypatch, api):
    gh, _ = api
    row = dict(number=1, triage=dict(files=[dict(filename=fixtures.PATH)],
                                    pr=dict(base=dict(sha=fixtures.BASE), head=dict(sha=fixtures.HEAD))))
    target = e.ev.subject(row, fixtures.BASE, fixtures.MERGE)
    record = dict(target, kind="vulnerability_delta", status="unknown", acquisition="collected",
                  structure="valid", authenticity="unverified", freshness="current", source="github_rest",
                  method="read_only", verifier="scripts.merge_evidence", acquired_at=TIME, verified_at=TIME,
                  expires_at=(NOW + timedelta(minutes=10)).isoformat(), reasons=["clear"], uncertainty=["offline"],
                  details={})
    e.ev.validate_record(record, target, "vulnerability_delta", NOW)
    for field in [*target, "status", "authenticity"]:
        forged = deepcopy(record)
        forged[field] = "pass"
        with pytest.raises(ReviewError):
            e.ev.validate_record(forged, target, "vulnerability_delta", NOW)


def test_incomplete(monkeypatch):
    from scripts.jev_review import AcquisitionError

    row = dict(gates=dict(vulnerability_delta=dict(status="pass")), merge_authorized=True)
    monkeypatch.setattr(e, "verify", Mock(side_effect=AcquisitionError("unavailable")))
    e.observe(None, row, fixtures.BASE, None, {}, None)
    gate = row["gates"]["vulnerability_delta"]
    assert gate["status"] == "unknown" and gate["acquisition"] == "failed" and not row["merge_authorized"]


def test_database(tmp_path, monkeypatch):
    meta = dict(status="active", path="vulnerability-db_v6.tar.zst", schemaVersion="v6.1.10", built=TIME,
                checksum="sha256:" + hashlib.sha256(b"archive").hexdigest())
    db = tmp_path / "db/6/vulnerability.db"
    db.parent.mkdir(parents=True)
    db.write_bytes(b"expanded")
    status = dict(valid=True, built=TIME, path=str(db), schemaVersion=meta["schemaVersion"])
    monkeypatch.setattr(scan, "now", lambda: NOW)
    monkeypatch.setattr(scan.subprocess, "check_output",
                        lambda args, **kw: json.dumps([meta] if "list" in args else status))
    archive = tmp_path / meta["path"]
    archive.write_bytes(b"archive")
    monkeypatch.setattr(scan.subprocess, "run", Mock())
    assert scan.database(tmp_path, {})["expanded"] == scan.sha256(db)
    monkeypatch.setattr(scan, "now", lambda: NOW + timedelta(hours=48))
    with pytest.raises(ValueError, match="stale"):
        scan.database(tmp_path, {})
    archive.write_bytes(b"modified")
    with pytest.raises(ValueError, match="archive hash"):
        scan.database(tmp_path, {})


def test_transport(monkeypatch):
    from urllib.error import HTTPError
    from urllib import request

    opener = Mock()
    monkeypatch.setattr(request, "build_opener", lambda *args: opener)
    for host in ("a.blob.core.windows.net", "a.blob.core.windows.net.example.com"):
        error = HTTPError("url", 302, "redirect", {"Location": "https://" + host + "/zip"}, BytesIO())
        response = BytesIO(b"bytes")
        response.status = 200
        opener.open.side_effect = [error, response]
        if host.endswith(".com"):
            with pytest.raises(ReviewError):
                e.transport("fixture")(1, 10)
        else:
            assert e.transport("fixture")(1, 10) == b"bytes"
            assert not opener.open.call_args.args[0].has_header("Authorization")
