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
import test_native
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
        items.append(dict(id=100+i, name=e.artifact_name(name, dict(run_id=123, attempt=2)), digest="sha256:" + hashlib.sha256(b"zip").hexdigest(),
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
            item.update(created_at=earlier, name=item["name"].replace("-123-", "-100-"))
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


def mock_checkout(monkeypatch, subject, base_dockerfile, config):
    base = subject["base_sha"]
    outputs = {
        ("git", "show", "-s", "--format=%P", "HEAD"): base + " " + subject["head_sha"],
        ("git", "rev-parse", base + "^{tree}"): fixtures.BASE,
        ("git", "ls-tree", base, str(e.delta.CONFIG)): str(e.delta.CONFIG),
        ("git", "show", base + ":" + str(e.delta.CONFIG)): json.dumps(config),
    }
    monkeypatch.setattr(scan, "git_dockerfile", lambda commit: ("blob", base_dockerfile))
    monkeypatch.setattr(scan, "build_input", lambda commit: ("blob", scan.DOCKERFILE.read_bytes()))
    monkeypatch.setattr(scan.native_reports, "checkout", lambda: subject)
    monkeypatch.setattr(scan, "run", lambda *args: outputs[args])


@pytest.mark.parametrize("case", ["identity", "rules", "byte", "unreviewed"])
def test_replay_context(tmp_path, monkeypatch, case):
    path = test_native.synthetic_checkout(tmp_path, monkeypatch)
    trusted = b"other" if case == "unreviewed" else test_native.DOCKERFILE
    monkeypatch.setattr(scan, "git_dockerfile", lambda commit: ("blob", trusted))
    config = dict(version=1, exceptions=[])
    target = dict(base_sha=fixtures.BASE)
    doc = dict(identity=target, rules=dict(control_sha=fixtures.BASE, workflow="PRValidation", diagnostic=True))
    if case == "byte":
        path.write_bytes(test_native.DOCKERFILE.replace(b":1", b":2", 1))
    elif case in ("identity", "rules"):
        doc[case] = {}
    result = tmp_path / "comparison"
    result.mkdir()
    (result / "delta.json").write_bytes(e.encode(doc))
    with pytest.raises(ReviewError, match="^evaluation context$"):
        e.replay(tmp_path, target, {}, {}, config, NOW, None)


@pytest.mark.parametrize("case", ["unreviewed", "base"])
def test_inputs_dockerfile(tmp_path, monkeypatch, case):
    path = test_native.synthetic_checkout(tmp_path, monkeypatch)
    base = test_native.DOCKERFILE
    if case == "base":
        base += b"# base only"
    else:
        path.write_bytes(base + b"# merge only")
    mock_checkout(monkeypatch, dict(base_sha=fixtures.BASE, head_sha=fixtures.HEAD, checkout_sha=fixtures.MERGE), base, {})
    monkeypatch.setattr(subprocess, "check_output", lambda args: b".devcontainer/Dockerfile\0")
    with pytest.raises(ValueError, match="Dockerfile stages"):
        scan.inputs(tmp_path)


@pytest.mark.parametrize("case", ["github", "empty", "valid", "expired", "tampered", "missing_key", "wrong_target", "resolved"])
def test_integrated_receipts(tmp_path, monkeypatch, api, case):
    """Exercise the protected adapter with a synthetic API and reduced #211 archives."""
    import shutil
    import test_integrated

    gh, pages = api
    test_native.compare_fixture(tmp_path, monkeypatch)
    row = dict(number=1, candidate_status="candidate", triage=dict(files=[dict(filename=fixtures.PATH)],
               pr=dict(base=dict(sha=fixtures.BASE), head=dict(sha=fixtures.HEAD))))
    target = e.ev.subject(row, fixtures.BASE, fixtures.MERGE)
    trees = dict(base=fixtures.BASE, merge=fixtures.HEAD)
    config = dict(version=1, exceptions=[])
    monkeypatch.setattr(e.delta, "CONFIG", tmp_path / "exceptions.json")
    info, archives = e.inventory(gh, target, NOW)
    normal = dict(info, tree_sha=trees["merge"], codeql=dict(started_at=TIME))
    result = tmp_path / "comparison"
    root = tmp_path / "reports"
    monkeypatch.setattr(e.integrated, "test_origin", lambda *args: "control")
    bindings, _ = test_integrated.native_inputs(tmp_path, root, target, info, "ok")
    grype = json.loads((tmp_path / "devcontainer-security-amd64/grype.json").read_bytes())
    status = grype["descriptor"]["db"]["status"]
    db = dict(status=status, expanded="a"*64, distribution=dict(status="active", built=status["built"],
              schemaVersion=status["schemaVersion"], checksum="sha256:"+"b"*64))
    approval_key = None
    if case not in ("github", "empty"):
        grype["matches"][0]["vulnerability"]["severity"] = "Critical"
        signer = tmp_path / "owner"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", signer], check=True)
        if case != "missing_key":
            approval_key = " ".join(signer.with_suffix(".pub").read_text().split()[:2])
        for cpu in e.delta.CPUS:
            finding = e.delta.finding(grype["matches"][0], cpu)
            body = dict(id=finding["id"], package=finding["package"], version=finding["version"],
                        instance=e.digest(finding), reason="fixture", mitigation="isolated", approver="owner",
                        approved_at="2026-12-12T00:00:00Z", expires_at=TIME if case == "expired" else END)
            if case == "wrong_target":
                body["package"] = "other"
            item = json.loads(e.seal("vulnerability-exception", body, signer))
            if case == "tampered":
                item["body"]["reason"] = "modified"
            config["exceptions"].append(item)

    def rescan(folder, output, db, env, expected):
        output.mkdir()
        shutil.copyfile(folder / "sbom.json", output / "sbom.json")
        data = deepcopy(grype)
        sarif = json.loads((tmp_path / "devcontainer-security-amd64/grype.sarif").read_bytes())
        if case == "resolved" and folder.name.startswith("delta-merge-"):
            data["matches"] = []
            sarif["runs"][0]["results"] = []
            sarif["runs"][0]["tool"]["driver"]["rules"] = []
        (output / "grype.json").write_bytes(e.encode(data))
        (output / "grype.sarif").write_bytes(e.encode(sarif))
        (output / "warnings.txt").write_text("")
        return data["matches"], dict(hashes={p.name: scan.sha256(p) for p in output.iterdir()},
                                     config=e.digest(data["descriptor"]["configuration"]))

    e.delta.CONFIG.write_bytes(e.encode(config))
    mock_checkout(monkeypatch, e.checkout(target, info, trees["merge"], "merge"), test_native.DOCKERFILE, config)
    monkeypatch.setattr(scan, "database", lambda *args: db)
    monkeypatch.setattr(scan, "unchanged", lambda db: None)
    monkeypatch.setattr(scan, "scan", rescan)
    monkeypatch.setattr(scan, "now", lambda: NOW)
    scan.main(root, result, bindings)
    doc = json.loads((result / "delta.json").read_bytes())
    assert doc["outcome"] == "clear" and doc["delta_policy"] == 3
    assert doc["candidates"] == [e.digest(item) for item in config["exceptions"]]
    assert all(r["exception"] is None and r["original"] == r["action"] for r in doc["findings"])
    if case != "github":
        key = tmp_path / "key"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key], check=True)
        public = " ".join(key.with_suffix(".pub").read_text().split()[:2])
    receipts, payloads = {}, {}
    monkeypatch.setattr(e.ev, "current", lambda *args: fixtures.MERGE)
    monkeypatch.setattr(e.ci, "inspect", lambda *args: deepcopy(normal))
    original = gh.get.side_effect
    gh.get.side_effect = lambda path: {"tree": {"sha": fixtures.BASE}} if path.startswith("git/") else original(path)

    def collect():
        return e.verify(gh, row, fixtures.BASE, lambda i, limit: payloads[i], receipts, public, approval_key, clock=lambda: NOW)

    variants = [("ok", doc), ("decision", dict(doc, outcome="clear" if doc["outcome"] == "review" else "review"))]
    if case in ("github", "empty"):
        variants.append(("decision", dict(doc, delta_policy=2)))
        other_db = deepcopy(doc)
        other_db["db"]["status"]["path"] = "/different"
        variants.extend([("decision", dict(doc, authenticity="verified")),
                         ("artifact binding", dict(doc, bindings=dict(bindings, **{"delta-base-arm64": "wrong"}))),
                         ("Grype DB", other_db)])
    for expected, payload in variants:
        (result / "delta.json").write_bytes(e.encode(payload))
        for name, meta in archives.items():
            folder = result if name == "comparison" else root / name
            buffer = BytesIO()
            with ZipFile(buffer, "w") as archive:
                for p in folder.rglob("*"):
                    if p.is_file():
                        archive.write(p, p.relative_to(folder))
            data = payloads[meta["id"]] = buffer.getvalue()
            meta["digest"] = "sha256:" + hashlib.sha256(data).hexdigest()
            next(item for item in pages[2]["artifacts"] if item["name"] == meta["name"])["digest"] = meta["digest"]
            if case != "github":
                observation = e.binding(target, trees, config, info, meta)
                receipts[name] = e.issue(observation, data, key, NOW)
        if case == "github":
            from scripts import final_gate
            normal["codeql"].update(run_id=124, attempt=1)
            row["triage"]["dependencies"] = []
            inventory = dict(prs=[row], develop_sha=fixtures.BASE, acquisition=dict(started_at=TIME))
            monkeypatch.setattr(e.ev.policy, "collect_inventory", lambda gh: (inventory, []))
            result_gate = final_gate.evaluate(gh, 1, lambda i, limit: payloads[i], lambda: NOW)
            assert result_gate["evaluation"] == ("PASS" if expected == "ok" else "HOLD"), result_gate
            assert result_gate["merge_authorized"] is False
            bad = final_gate.evaluate(gh, 1, lambda i, limit: payloads[i] + b"x", lambda: NOW)
            assert bad["gates"]["trusted_ci"] == "hold:archive digest"
            continue
        if expected == "ok":
            errors = {"expired": "exception scope/time", "tampered": "signature",
                      "missing_key": "approval key", "wrong_target": "target"}
            if case in errors:
                with pytest.raises((ReviewError, ValueError), match=f"^{errors[case]}$"):
                    collect()
                continue
            if case == "empty":
                missing = receipts.pop("comparison")
                with pytest.raises(ReviewError, match="receipt inventory"):
                    collect()
                receipts["comparison"] = missing
            record = collect()
            report = json.loads(e.encode(record["details"]["report"]))
            assert report["diagnostic"]["findings"] == doc["findings"]
            assert report["outcome"] == "clear"
            assert len(report["unused_exceptions"]) == (2 if case == "resolved" else 0)
            for before, after in zip(doc["findings"], report["findings"], strict=True):
                assert (before["base"], before["merge"]) == (after["base"], after["merge"])
                assert bool(after["exception"]) == (case == "valid")
                if case == "valid":
                    assert after["original"] == "record" and after["action"] == "record"
            assert record["status"] == "unknown" and record["merge_authorized"] is False
            assert len(record["details"]["archive_observation"]["signatures"]) == 5
        else:
            with pytest.raises((ReviewError, ValueError), match=expected):
                collect()


def test_real_redirect_handler(monkeypatch):
    """Exercise urllib's error chain instead of injecting an HTTPError at opener.open."""
    from urllib import request
    from email.message import Message

    calls = []

    def send(self, req):
        calls.append((req.host, req.get_header("Authorization")))
        response = BytesIO(b"archive")
        response.code = response.status = 302 if len(calls) == 1 else 200
        response.msg = "fixture"
        response.headers = Message()
        response.headers["Location"] = "https://example.blob.core.windows.net/zip"
        response.info = lambda: response.headers
        return response

    monkeypatch.setattr(request, "getproxies", lambda: {})
    monkeypatch.setattr(request.HTTPSHandler, "https_open", send)
    assert e.transport("fixture")(1, 10) == b"archive"
    assert calls == [("api.github.com", "Bearer fixture"), ("example.blob.core.windows.net", None)]


OLD = b"2023.12.20261211.0-minimal"
NEW = b"2023.12.20261219.0-minimal"
FROM = b"FROM public.ecr.aws/amazonlinux/amazonlinux:" + OLD
BASE_FILE = FROM + b" AS builder\nRUN true\n# runtime\n" + FROM + b"\nCOPY --from=builder /a /b\n"
UPDATED = BASE_FILE.replace(OLD, NEW)


@pytest.mark.parametrize("bad", [
    BASE_FILE.replace(OLD, NEW, 1), UPDATED.replace(NEW, b"2023.12.20261220.0-minimal", 1),
    UPDATED.replace(NEW, b"latest"), UPDATED.replace(NEW, b"2023.12.20260230.0-minimal"),
    UPDATED.replace(NEW, b"2023.11.20261111.0-minimal"), UPDATED.replace(b"public.ecr.aws", b"other"),
    UPDATED.replace(b"/amazonlinux:", b"/other:"), UPDATED.replace(b"RUN true", b"RUN false"),
    UPDATED.replace(b" /a ", b" /z "), UPDATED.replace(b"# runtime", b"# changed"),
    UPDATED.replace(b"RUN ", b"RUN  "), UPDATED.replace(b"\n", b"\r\n"), UPDATED.rstrip(),
    UPDATED + b"\n", UPDATED + FROM, UPDATED.replace(b" AS builder", b" AS build"),
    UPDATED.replace(b"\nCOPY", b" AS runtime\nCOPY"),
], ids=["partial", "different", "latest", "date", "older", "registry", "repo", "run", "copy", "comment",
        "space", "crlf", "eof", "extra", "stage", "builder", "runtime"])
def test_tag_only(bad):
    scan.check_update(BASE_FILE, UPDATED)
    with pytest.raises(ValueError):
        scan.check_update(BASE_FILE, bad)


@pytest.mark.parametrize("case", ["valid", "mode", "link", "mixed", "workspace", "swap", "hash"])
def test_update(tmp_path, monkeypatch, case):
    import shutil

    test_native.compare_fixture(tmp_path, monkeypatch)
    path = scan.DOCKERFILE

    def git(*args):
        return subprocess.check_output(["git", *args], text=True).strip()

    git("init", "-q")
    git("config", "user.name", "fixture")
    git("config", "user.email", "test@example.invalid")
    path.write_bytes(BASE_FILE)
    git("add", str(path))
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    path.write_bytes(UPDATED)
    if case == "mode":
        path.chmod(0o755)
    if case == "link":
        path.unlink()
        path.symlink_to("other")
    if case == "mixed":
        Path("other").write_text("mixed")
        git("add", "other")
    git("add", str(path))
    git("commit", "-qm", "head")
    head = git("rev-parse", "HEAD")
    tree = git("rev-parse", "HEAD^{tree}")
    merge = git("commit-tree", tree, "-p", base, "-p", head, "-m", "fixture")
    git("update-ref", "HEAD", merge)
    if case == "workspace":
        path.write_bytes(UPDATED + b" ")
    subject = dict(checkout_sha=merge, tree=tree, base_sha=base, head_sha=head, merge_sha=merge)
    monkeypatch.setattr(scan.native_reports, "checkout", lambda: subject)
    errors = dict(mode="Dockerfile mode", link="Dockerfile mode", mixed="mixed Dockerfile",
                  workspace="Dockerfile build input", swap="Dockerfile identity", hash="Dockerfile identity")
    if case in ("mode", "link", "mixed", "workspace"):
        with pytest.raises(ValueError, match=errors[case]):
            scan.inputs(tmp_path)
        return
    for side, commit, data in [("base", base, BASE_FILE), ("merge", merge, UPDATED)]:
        for cpu in e.delta.CPUS:
            folder = tmp_path / f"delta-{side}-{cpu}"
            shutil.copytree(tmp_path / ("devcontainer-security-" + cpu), folder)
            evidence = folder / "evidence"
            meta = json.loads((evidence / "metadata.json").read_bytes())
            meta.update(subject, checkout_sha=commit, merge_sha=commit, tree=git("rev-parse", commit + "^{tree}"))
            native = json.loads((evidence / "native.json").read_bytes())
            stages = test_native.native.external_stages(data.decode())
            observed, materials = test_native.bases(stages, cpu)
            if side == "merge":
                next(iter(observed.values()))["index"] = test_native.digest("4")
                materials[0]["digest"]["sha256"] = "4" * 64
            identity = dict(blob=git("rev-parse", commit + ":" + str(path)), sha256=hashlib.sha256(data).hexdigest())
            if case == "swap" and side == "merge":
                identity = scan.docker_identity(scan.git_dockerfile(base))
            if case == "hash":
                identity["sha256"] = "a" * 64
            native.update(stages=stages, observed=observed, materials=materials, dockerfile=identity,
                          resolved=test_native.native.resolved_bases(cpu, stages, observed, materials))
            (evidence / "native.json").write_bytes(e.encode(native))
            meta["hashes"]["evidence/native.json"] = scan.sha256(evidence / "native.json")
            (evidence / "metadata.json").write_bytes(e.encode(meta))
    if case in errors:
        with pytest.raises(ValueError, match=errors[case]):
            scan.inputs(tmp_path)
        return
    reports, changed = scan.inputs(tmp_path)
    assert changed
    for report in reports.values():
        report["rescan"] = dict(config="same")
    scan.conditions(reports, docker_update=changed)
    with pytest.raises(ValueError, match="base drift"):
        scan.conditions(reports)


def test_unsynchronized_base():
    with pytest.raises(ValueError, match="unsynchronized tags"):
        scan.check_update(BASE_FILE.replace(OLD, b"2023.12.20261210.0-minimal", 1), UPDATED)


@pytest.mark.parametrize("old", ["vulnerability-delta", "comparison-123-1", "comparison-124-2"])
def test_prior_comparison(api, old):
    gh, (_, _, artifacts) = api
    artifacts["artifacts"][-1]["name"] = old
    with pytest.raises(ReviewError):
        e.inventory(gh, fixtures.TARGET, NOW)
