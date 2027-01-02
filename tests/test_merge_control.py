"""Synthetic runtime, CI, scan verifier and GitHub responses. Real Jev crypto and ledger."""

from copy import deepcopy
from dataclasses import replace
import sys
from datetime import timedelta
import sqlite3
import subprocess

import pytest
import test_jev_evidence as fixture
from test_jev_evidence import BASE, HEAD, MERGE, NOW, START
from test_vulnerability_delta import match, outcome
from scripts import merge_control as c

e = c.jev
NEW = "f" * 40
keys = fixture.keys


@pytest.fixture(scope="module")
def observer(tmp_path_factory):
    key = tmp_path_factory.mktemp("observer") / "key"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key], check=True)
    return key


@pytest.fixture(scope="module")
def push_steps():
    names = {**c.ci.JOBS, **{n: k for k, names in c.ci.OPTIONAL.items() for n in names}}
    names["Publish Grype SARIF on develop"] = "publish-sarif"
    return {name: [dict(name=step, status="completed", conclusion="success")
                   for step in c.ci.steps_for(logical, NEW, push_job=name)] for name, logical in names.items()}


@pytest.fixture
def lab(keys, monkeypatch, observer, push_steps):
    f = fixture.Flow(keys, monkeypatch, True, defer=True)
    ledger = e.Ledger(sqlite3.connect(":memory:"))
    ledger.initialize()
    s = c.Simulation(ledger, initialize=True)
    s.mode = "isolated"
    s.clock = lambda: NOW if s.calls else START + timedelta(seconds=1)
    s.gh, s.binding_key, s.profile = f.gh, keys[1], f.profile
    s.tree = s.commit_tree = "d" * 40
    s.code = BASE
    s.parents = [BASE, HEAD]
    s.authorized = s.exclusive = s.counted = True
    s.protection = dict(enforcement="active", bypass=[], checks={"PR Validation Gate": c.ci.APP_ID},
                        strict=True, pull_request=True, dismiss_stale=True, independent_review=True,
                        no_force=True, no_delete=True, available=True, read_only_verifier=True, isolated=True)
    s.responses = dict(approve=f.review, merge=dict(merged=True, sha=NEW))
    s.pushes = [dict(f.run, check_suite_id=23, workflow_id=c.ci.WORKFLOW_ID, path=c.ci.PATH, event="push", head_sha=NEW)]
    s.jobs = {name: dict(f.job, name=name, head_sha=NEW) for name in set(c.ci.JOBS).union(*c.ci.OPTIONAL.values())}
    producer = dict(head_sha=NEW, app=dict(id=c.ci.APP_ID, slug="github-actions"), status="completed",
                    conclusion="success")
    s.suite = dict(deepcopy(producer), id=23, repository=dict(id=c.ci.REPO_ID))
    s.checks = {}
    for i, name in enumerate(sorted(s.jobs), 1):
        s.jobs[name].update(id=i, steps=deepcopy(push_steps[name]), check_run_url=f"{c.ci.API}/check-runs/{i}")
        s.checks[i] = dict(deepcopy(producer), id=i, name=name, check_suite=dict(id=23))
    for name in c.ci.PR_ONLY.values():
        i += 1
        s.jobs[name] = dict(f.job, name=name, id=i, head_sha=NEW, conclusion="skipped", steps=[],
                            check_run_url=f"{c.ci.API}/check-runs/{i}")
        s.checks[i] = dict(deepcopy(producer), id=i, name=name, conclusion="skipped", check_suite=dict(id=23))
    s.archives = {}
    s.fixture = f
    original = f.gh.get.side_effect

    def read(path):
        if len(s.calls) == 2:
            if path == "check-suites/23":
                return s.suite
            if path.startswith("check-runs/"):
                return s.checks[int(path.split("/")[-1])]
            if path == "pulls/190":
                return dict(merged=True, merge_commit_sha=NEW, head=dict(sha=HEAD), base=dict(ref="develop"))
            if path == f"git/commits/{NEW}":
                return dict(sha=NEW, parents=[dict(sha=p) for p in s.parents], tree=dict(sha=s.commit_tree))
            if path.startswith("actions/workflows/"):
                return dict(total_count=len(s.pushes), workflow_runs=deepcopy(s.pushes))
            if path.startswith("actions/runs/"):
                return dict(total_count=len(s.jobs), jobs=list(s.jobs.values()))
        if len(s.calls) == 2 and path == "git/ref/heads/develop":
            f.inventory.update(develop_sha=NEW, prs=[])
            return dict(object=dict(sha=NEW))
        return original(path)

    f.gh.get.side_effect = read
    f.reviews = []
    f.gh.pages.side_effect = lambda path: deepcopy(f.files if path.endswith("/files") else
                                                   [f.review] if s.calls else [])
    normal = dict(started_at=START.isoformat(), tree_sha=s.tree, run_id=12, attempt=2,
                  codeql=dict(started_at=START.isoformat()))
    monkeypatch.setattr(c.ci, "inspect", lambda *a: normal)
    target = c.ev.subject(f.row, BASE, MERGE)
    details = dict(ci=dict(normal), trees=dict(merge=s.tree), report=dict(outcome="clear"),
                   archive_observation=dict(signatures=dict.fromkeys(c.delta.JOBS, "mock")))
    s.record = dict(target, kind="vulnerability_delta", status="unknown", acquisition="collected",
                    structure="valid", authenticity="unverified", freshness="current", source="github_rest",
                    method="read_only", verifier="scripts.merge_evidence", acquired_at=START.isoformat(),
                    verified_at=START.isoformat(), expires_at=(START + e.TTL).isoformat(), reasons=["clear"],
                    uncertainty=["runtime_unattested"], details=details)
    s.public_key = " ".join(observer.with_suffix(".pub").read_text().split()[:2])
    proof = dict(binding=e.digest([e.digest([target, normal]), details]), code=BASE, tree=s.tree,
                 measurements=["checkout", "inputs", "sbom", "single-db-rescan"],
                 issued=START.isoformat(), expires=(START + e.TTL).isoformat())
    s.witness = e.seal("runtime", proof, observer)
    monkeypatch.setattr(c.delta, "verify", lambda *a, **kw: deepcopy(s.record))

    def issue(row):
        assert len(s.requests) == 1
        f.run["updated_at"] = f.job["completed_at"] = (START + timedelta(seconds=1)).isoformat()
        return e.issue(f.gh, row, f.profile, f.expected, fixture.ORIGIN, keys[0], "dummy-secret", lambda: START)

    s.issue = issue
    return s


def test_success(lab):
    result = c.simulate(lab, 190)
    assert result["develop_sha"] == NEW and result["prs"] == [] and not result["merge_authorized"]
    assert lab.calls == [("approve", 190, {"commit_id": HEAD}), ("merge", 190, {"sha": HEAD})]
    assert lab.ledger.db.execute("SELECT state FROM executions").fetchone() == ("complete",)
    assert lab.ledger.db.execute("SELECT state FROM attempts").fetchone() == ("bound",)
    assert len(lab.requests) == 1


@pytest.mark.parametrize("mode", ["off", "dry_run", "production", "fixture", None])
def test_disabled(lab, mode):
    lab.mode = mode
    with pytest.raises(e.jev.ReviewError):
        c.simulate(lab, 190)
    assert not lab.calls and not lab.requests


@pytest.mark.parametrize("case", ["code", "tree", "witness", "authorized", "exclusive", "stopped",
                                  "bypass", "strict", "cpu", "pass", "expiry", "future", "base_sha",
                                  "head_sha", "merge_sha", "policy_sha256", "trusted_code_sha", "unknown"])
def test_invalid(lab, case):
    if case == "cpu":
        lab.record["details"]["archive_observation"]["signatures"].pop("delta-base-arm64")
    elif case == "pass":
        lab.record["status"] = "pass"
    elif case == "unknown":
        lab.record["details"]["report"]["outcome"] = "unknown"
    elif case in ("bypass", "strict"):
        lab.protection[case] = [1] if case == "bypass" else False
    elif case in ("expiry", "future"):
        lab.record["expires_at" if case == "expiry" else "verified_at"] = (
            lab.clock() if case == "expiry" else NOW).isoformat()
    elif case in lab.record:
        lab.record[case] = NEW
    else:
        setattr(lab, case, None)
    reason = {"cpu": "delta", "code": "runtime"}.get(case)
    with pytest.raises(e.jev.ReviewError, match=reason):
        c.simulate(lab, 190)
    assert not lab.calls and not lab.fixture.request.called


@pytest.mark.parametrize("action", ["approve", "merge"])
def test_timeout(lab, action):
    lab.responses[action] = None
    with pytest.raises(TimeoutError):
        c.simulate(lab, 190)
    assert lab.stopped and lab.alerts
    lab.stopped = False
    lab.fixture.api["pulls/190"]["base"]["sha"] = NEW
    with pytest.raises(e.jev.ReviewError, match="blocked"):
        c.simulate(lab, 190)
    assert len(lab.calls) == (1 if action == "approve" else 2)
    assert lab.ledger.db.execute("SELECT state FROM executions").fetchone() == (action + "_pending",)


@pytest.mark.parametrize("case", ["failure", "cancelled", "skipped", "in_progress", "missing", "tree", "job"])
def test_post(lab, case):
    if case == "tree":
        lab.commit_tree = NEW
    elif case == "job":
        lab.jobs["PR Validation Gate"]["conclusion"] = "failure"
        next(x for x in lab.checks.values() if x["name"] == "PR Validation Gate")["conclusion"] = "failure"
    elif case == "in_progress":
        lab.pushes[0].update(status="in_progress", conclusion=None)
    elif case == "missing":
        lab.pushes.clear()
    else:
        lab.pushes[0]["conclusion"] = case
    with pytest.raises((ValueError, e.jev.ReviewError)):
        c.simulate(lab, 190)
    assert lab.stopped and len(lab.calls) == 2
    assert lab.ledger.db.execute("SELECT state FROM executions").fetchone() == ("monitoring",)
    if case != "job":
        assert lab.alerts[-1][1] == {"tree": "subject_mismatch", "missing": "not_started",
                                     "in_progress": "running"}.get(case, case)


@pytest.mark.parametrize("case", ["base", "dismiss", "stop", "counted", "expiry"])
def test_change(lab, monkeypatch, case):
    bind = e.bind

    def change(*args, **kwargs):
        receipt = bind(*args, **kwargs)
        if case == "base":
            lab.fixture.api["git/ref/heads/develop"]["object"]["sha"] = NEW
        elif case == "dismiss":
            lab.fixture.review["state"] = "DISMISSED"
        elif case == "expiry":
            lab.clock = lambda: START + e.TTL
        elif case == "counted":
            lab.counted = False
        else:
            lab.stopped = True
        return receipt

    monkeypatch.setattr(e, "bind", change)
    with pytest.raises(e.jev.ReviewError):
        c.simulate(lab, 190)
    assert len(lab.calls) == 1 and lab.stopped


@pytest.mark.parametrize("issue", [225, 226, 217])
def test_risk(lab, issue):
    old = [match(str(i), "Low") for i in range(490)]
    new = old[:371] + [match("new", "Unknown" if issue == 225 else "High")]
    if issue == 217:
        old = new = [match(str(i), level) for i, level in enumerate(
            ["Critical"] * 5 + ["High"] * 187 + ["Medium"] * 95 + ["Low"] * 7 + ["Unknown"] * 11)]
    result = outcome(old, new)
    assert result == ("deny" if issue == 226 else "review")
    lab.record["details"]["report"]["outcome"] = result
    with pytest.raises(e.jev.ReviewError, match="delta"):
        c.simulate(lab, 190)
    assert not lab.calls


@pytest.mark.parametrize("gate", sorted(c.GATES))
@pytest.mark.parametrize("bad", [None, "unknown", "missing", "pass", "expired", "mixed"])
def test_gate(lab, monkeypatch, gate, bad):
    check = c.check_gates

    def inject(items, identity, now, issued):
        if bad == "missing":
            del items[gate]
        elif bad == "expired":
            items[gate] = replace(items[gate], expires=now)
        elif bad == "mixed":
            items[gate] = replace(items[gate], identity="other")
        else:
            items[gate] = bad
        return check(items, identity, now, issued)

    monkeypatch.setattr(c, "check_gates", inject)
    with pytest.raises(e.jev.ReviewError, match="mandatory" if bad == "missing" else "gate_identity"):
        c.simulate(lab, 190)
    assert len(lab.calls) == 1 and lab.stopped


def test_lock(lab):
    db = lab.ledger.db
    with db:
        db.execute("INSERT INTO executions VALUES('other', 'merge_pending')")
    with pytest.raises(sqlite3.IntegrityError), db:
        db.execute("INSERT INTO executions VALUES('new', 'checking')")
    with pytest.raises(e.jev.ReviewError, match="blocked"):
        c.simulate(lab, 190)
    assert not lab.calls


def test_audit_failure(lab):
    lab.ledger.db.execute("""CREATE TRIGGER unavailable BEFORE INSERT ON audit
                          WHEN NEW.state='merge_pending' BEGIN SELECT RAISE(ABORT, 'disk'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        c.simulate(lab, 190)
    assert lab.stopped and len(lab.calls) == 1
    assert lab.ledger.db.execute("SELECT state FROM executions").fetchone() == ("merge_reserved",)


def test_dry(lab, monkeypatch):
    monkeypatch.setattr(c.ev.t, "ReadOnlyGitHub", lambda *a, **kw: lab.gh)
    result = c.dry_run()
    assert not result["merge_authorized"] and not lab.calls
    assert result["trusted_code_sha"] is None


@pytest.mark.parametrize("action", ["approve", "merge"])
def test_rejected(lab, action):
    lab.responses[action] = False
    with pytest.raises(c.ConfirmedFailure):
        c.simulate(lab, 190)
    assert lab.stopped and len(lab.calls) == (1 if action == "approve" else 2)
    assert lab.ledger.db.execute("SELECT state FROM executions").fetchone() == (action + "_failed",)


def test_final_base(lab, monkeypatch):
    verify = e.verify
    checks = []

    def changed(*args, **kwargs):
        result = verify(*args, **kwargs)
        checks.append(result)
        if len(checks) == 2:
            lab.fixture.api["git/ref/heads/develop"]["object"]["sha"] = NEW
        return result

    monkeypatch.setattr(e, "verify", changed)
    with pytest.raises(c.ev.SubjectChanged):
        c.simulate(lab, 190)
    assert len(lab.calls) == 1 and lab.stopped


@pytest.mark.parametrize("case", ["stop", "base", "expired"])
def test_before_approval(lab, case):
    start = lab.ledger.start

    def change(body, now):
        start(body, now)
        if case == "stop":
            lab.stopped = True
        elif case == "expired":
            lab.clock = lambda: START + e.TTL
        else:
            lab.fixture.api["git/ref/heads/develop"]["object"]["sha"] = NEW

    lab.ledger.start = change
    with pytest.raises(e.jev.ReviewError):
        c.simulate(lab, 190)
    assert lab.stopped and not lab.calls


def test_crash(lab):
    lab.responses = {}
    with pytest.raises(KeyError):
        c.simulate(lab, 190)
    restarted = c.Simulation(lab.ledger)
    restarted.mode = "isolated"
    restarted.protection = lab.protection
    restarted.exclusive = restarted.authorized = True
    with pytest.raises(e.jev.ReviewError, match="blocked"):
        c.simulate(restarted, 191)
    assert len(lab.calls) == 1 and not restarted.calls


@pytest.mark.parametrize("case", ["reuse", "share", "replace", "verifier", "kind", "pass"])
def test_substitution(lab, monkeypatch, case):
    check = c.check_gates

    def inject(items, identity, now, issued):
        assert len({item.evidence_digest for item in items.values()}) == 6
        original = items["approval"]
        if case == "reuse":
            items["approval"] = items["trusted_ci"]
        elif case == "share":
            items["approval"] = replace(original, evidence_digest=items["trusted_ci"].evidence_digest)
        elif case == "replace":
            items["approval"] = replace(original, evidence_digest="0" * 64)
        elif case == "pass":
            items["approval"] = dict(status="pass", identity=identity)
        else:
            items["approval"] = replace(original, **{case: getattr(items["trusted_ci"], case)})
        return check(items, identity, now, issued)

    monkeypatch.setattr(c, "check_gates", inject)
    reason = {"replace": "unissued", "share": "unissued", "pass": "gate_identity"}.get(case, "gate_verifier")
    with pytest.raises(e.jev.ReviewError, match=reason):
        c.simulate(lab, 190)
    assert [call[0] for call in lab.calls] == ["approve"]


def test_no_issuance(lab, monkeypatch):
    issued = []
    original = c._Attempt.record

    def record(self, kind, *args):
        original(self, kind, *args)
        issued.append(kind)

    monkeypatch.setattr(c._Attempt, "record", record)
    verify = e.verify
    count = 0

    def fail_last(*args):
        nonlocal count
        count += 1
        return verify(*args) if count == 1 else dict(correspondence="unknown", status="pass")

    monkeypatch.setattr(e, "verify", fail_last)
    with pytest.raises(e.jev.ReviewError, match="review_changed"):
        c.simulate(lab, 190)
    assert issued == ["candidate_policy", "trusted_ci", "vulnerability_delta"]
    assert len(lab.calls) == 1


@pytest.mark.parametrize("case", ["revoked", "unknown", "expired", "head", "base", "develop", "merge",
                                  "off", "stop", "execution", "binding"])
def test_last_send(lab, monkeypatch, case):
    transition = c.transition

    def race(db, op, before, after, now):
        transition(db, op, before, after, now)
        if after != "approve_pending":
            return
        evidence, = db.execute("SELECT evidence FROM attempts WHERE state='pending'").fetchone()
        if case == "revoked":
            lab.ledger.revoke(evidence)
        elif case == "unknown":
            lab.ledger.uncertain(evidence)
        elif case == "expired":
            lab.clock = lambda: START + e.TTL
        elif case == "execution":
            with db:
                db.execute("UPDATE executions SET state='blocked'")
        elif case == "binding":
            lab.tree = NEW
        elif case == "off":
            lab.mode = "off"
        elif case == "stop":
            lab.stopped = True
        elif case == "develop":
            lab.fixture.api["git/ref/heads/develop"]["object"]["sha"] = NEW
        elif case == "merge":
            lab.fixture.api["pulls/190"]["merge_commit_sha"] = NEW
        else:
            lab.fixture.api["pulls/190"][case]["sha"] = NEW

    monkeypatch.setattr(c, "transition", race)
    with pytest.raises(e.jev.ReviewError):
        c.simulate(lab, 190)
    assert lab.stopped and lab.calls == []


@pytest.fixture
def database(lab, tmp_path):
    path = tmp_path / "ledger.db"
    lab.ledger.db.close()
    lab.ledger = e.Ledger(sqlite3.connect(path))
    lab.ledger.initialize()
    c.Simulation(lab.ledger, initialize=True)
    yield path
    lab.ledger.db.close()


@pytest.mark.parametrize("action", ["approve", "merge"])
def test_reopen(lab, database, action):
    lab.responses[action] = None
    with pytest.raises(TimeoutError):
        c.simulate(lab, 190)
    lab.ledger.db.close()
    lab.ledger = e.Ledger(sqlite3.connect(database))
    with pytest.raises(e.jev.ReviewError, match="existing_ledger"):
        lab.ledger.initialize()
    with pytest.raises(sqlite3.OperationalError, match="already exists"):
        c.Simulation(lab.ledger, initialize=True)
    db = lab.ledger.db
    state = action + "_pending"
    assert db.execute("SELECT state FROM executions").fetchall() == [(state,)]
    assert db.execute("SELECT state FROM audit ORDER BY rowid DESC LIMIT 1").fetchone() == (state,)
    assert db.execute("SELECT state FROM attempts").fetchone() == (("unknown" if action == "approve" else "bound"),)
    lab.stopped = False
    for number in (190, 191):
        if number == 191:
            lab.fixture.api["git/ref/heads/develop"]["object"]["sha"] = NEW
            lab.fixture.api["pulls/190"]["base"]["sha"] = NEW
        with pytest.raises(e.jev.ReviewError, match="blocked"):
            c.simulate(lab, number)
    assert len(lab.calls) == (1 if action == "approve" else 2)


def test_connections(lab, database):
    first = lab.ledger.db
    second = sqlite3.connect(database, timeout=0)
    try:
        with first:
            first.execute("INSERT INTO executions VALUES('first','checking')")
            with pytest.raises(sqlite3.OperationalError, match="locked"), second:
                second.execute("INSERT INTO executions VALUES('second','checking')")
        with pytest.raises(sqlite3.IntegrityError), second:
            second.execute("INSERT INTO executions VALUES('second','checking')")
        c.transition(first, "first", "checking", "approve_reserved", START)
        first.execute("""CREATE TRIGGER broken BEFORE INSERT ON audit
                       BEGIN SELECT RAISE(ABORT, 'disk'); END""")
        with pytest.raises(sqlite3.IntegrityError, match="disk"):
            c.transition(second, "first", "approve_reserved", "approve_pending", NOW)
        assert first.execute("SELECT state FROM executions").fetchall() == [("approve_reserved",)]
        assert first.execute("SELECT state FROM audit").fetchall() == [("approve_reserved",)]
        assert not lab.calls
    finally:
        second.close()


def test_subprocess(lab, database):
    lab.ledger.db.close()
    child = subprocess.run([sys.executable, "-B", "-c", """
import os, sqlite3, sys
from datetime import datetime, timezone
from scripts.merge_control import transition
db = sqlite3.connect(sys.argv[1])
with db:
    db.execute("INSERT INTO executions VALUES('child','merge_reserved')")
transition(db, "child", "merge_reserved", "merge_pending", datetime.now(timezone.utc))
os._exit(37)
""", str(database)])
    assert child.returncode == 37
    lab.ledger = e.Ledger(sqlite3.connect(database))
    assert lab.ledger.db.execute("SELECT state FROM audit").fetchall() == [("merge_pending",)]
    with pytest.raises(e.jev.ReviewError, match="blocked"):
        c.simulate(lab, 191)
    assert not lab.calls


@pytest.mark.parametrize("case", ["suite", "producer", "attempt", "step", "time", "workflow", "sha", "expired"])
def test_push_checks(lab, case):
    job = lab.jobs["PR Validation Gate"]
    if case == "suite":
        lab.suite["repository"]["id"] = 1
    elif case == "producer":
        lab.checks[1]["app"]["id"] = 1
    elif case == "attempt":
        job["run_attempt"] += 1
    elif case == "step":
        job["steps"][0]["conclusion"] = "skipped"
    elif case == "time":
        job["completed_at"] = (NOW + e.TTL).isoformat()
    elif case == "workflow":
        lab.pushes[0]["path"] = "other"
    elif case == "sha":
        lab.pushes[0]["head_sha"] = HEAD
    else:
        lab.pushes[0]["run_started_at"] = (NOW - timedelta(hours=24)).isoformat()
    with pytest.raises(e.jev.ReviewError):
        c.simulate(lab, 190)
    assert lab.stopped and len(lab.calls) == 2
    if case in {"workflow", "sha", "expired"}:
        assert lab.alerts[-1][1] == ("expired" if case == "expired" else "subject_mismatch")


def test_shared_source(lab, monkeypatch):
    record = c._Attempt.record
    captured = {}

    def substitute(self, kind, identity, result, *times):
        if kind == "trusted_ci":
            captured["ci"] = deepcopy(result)
        if kind == "approval":
            result = captured["ci"]
        record(self, kind, identity, result, *times)

    monkeypatch.setattr(c._Attempt, "record", substitute)
    with pytest.raises(e.jev.ReviewError, match="shared_evidence"):
        c.simulate(lab, 190)
    assert len(lab.calls) == 1


def test_external_registry(lab):
    fake = {gate: c.Observation(gate, HEAD, c.VERIFIERS[gate], e.digest(gate), START, NOW, NOW + e.TTL)
            for gate in c.GATES}
    with pytest.raises(e.jev.ReviewError, match="unissued"):
        c.check_gates(fake, HEAD, NOW, fake)
    assert not lab.calls


def test_request_once(lab):
    identity = c.simulate_diagnostic(lab, 190, missing=True)
    with pytest.raises(e.jev.ReviewError, match="duplicate"):
        c.simulate_diagnostic(lab, 190, missing=True)
    assert lab.requests == {identity} and not lab.calls


@pytest.mark.parametrize("case", ["expired", "changed", "outside", "present", "off"])
def test_request_rejected(lab, case, monkeypatch):
    if case == "expired":
        lab.clock = iter([START, START, START, START + timedelta(seconds=600), START + timedelta(seconds=600)]).__next__
    elif case == "changed":
        inspect = c.ci.inspect
        attempts = iter([1, 2])
        monkeypatch.setattr(c.ci, "inspect", lambda *a: dict(inspect(*a), attempt=next(attempts)))
    elif case == "outside":
        lab.fixture.record["texts"][fixture.triage.PIP]["head"] = "yamllint==9.0.0\n"
    elif case == "off":
        lab.mode = "off"
    with pytest.raises(e.jev.ReviewError):
        c.simulate_diagnostic(lab, 190, missing=case != "present")
    assert not lab.requests and not lab.calls


@pytest.mark.parametrize("case", ["valid", "old", "run", "attempt", "lost"])
def test_diagnostic_result(lab, monkeypatch, case):
    request = c.simulate_diagnostic(lab, 190, missing=True)
    started = START if case == "old" else lab.clock()
    info = dict(run_id=17, attempt=1, started_at=started.isoformat())

    def observe(*args):
        if case == "lost":
            lab.fixture.inventory["errors"] = ["partial"]
        return info, {}

    monkeypatch.setattr(c.delta, "inventory", observe)
    if case == "valid":
        assert c.diagnostic_result(lab, 190, request, 17, 1) == info
    else:
        with pytest.raises(e.jev.ReviewError):
            c.diagnostic_result(lab, 190, request, 16 if case == "run" else 17, 2 if case == "attempt" else 1)
    assert not lab.calls


def test_push_requires_arm(lab):
    jobs = list(lab.jobs.values())
    arm = lab.jobs["image_arm64 / Build, scan and test the DevContainer"]
    jobs.remove(arm)
    with pytest.raises(e.jev.ReviewError, match="post_inventory"):
        c.push_jobs(jobs, lab.pushes[0], NEW)


def test_push_rejects_pr_job(lab):
    lab.jobs["compare"]["conclusion"] = "success"
    with pytest.raises(e.jev.ReviewError, match="post_job"):
        c.push_jobs(list(lab.jobs.values()), lab.pushes[0], NEW)
