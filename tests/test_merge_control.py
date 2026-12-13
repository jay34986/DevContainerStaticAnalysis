"""Synthetic runtime, CI, scan verifier and GitHub responses. Real Jev crypto and ledger."""

from copy import deepcopy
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


@pytest.fixture
def lab(keys, monkeypatch, observer):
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
    s.pushes = [dict(f.run, workflow_id=c.ci.WORKFLOW_ID, path=c.ci.PATH, event="push", head_sha=NEW)]
    s.jobs = {name: dict(f.job, name=name, head_sha=NEW) for name in set(c.ci.JOBS).union(*c.ci.OPTIONAL.values())}
    for i, job in enumerate(s.jobs.values(), 1):
        job["id"] = i
    s.archives = {}
    s.fixture = f
    original = f.gh.get.side_effect

    def read(path):
        if len(s.calls) == 2:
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
    normal = dict(started_at=START.isoformat(), tree_sha=s.tree, run_id=12, attempt=2)
    monkeypatch.setattr(c.ci, "inspect", lambda *a: normal)
    target = c.ev.subject(f.row, BASE, MERGE)
    details = dict(ci=dict(normal, artifact={}), trees=dict(merge=s.tree), report=dict(outcome="clear"),
                   archive_observation=dict(signatures=dict.fromkeys([*c.delta.JOBS, c.delta.NORMAL], "mock")))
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
    elif case == "missing":
        lab.pushes.clear()
    else:
        lab.pushes[0]["conclusion"] = case
    with pytest.raises((ValueError, e.jev.ReviewError)):
        c.simulate(lab, 190)
    assert lab.stopped and len(lab.calls) == 2
    assert lab.ledger.db.execute("SELECT state FROM executions").fetchone() == ("monitoring",)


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

    def inject(items, identity, now):
        if bad == "missing":
            del items[gate]
        elif bad == "expired":
            items[gate] = c.Observation(identity, START, now)
        elif bad == "mixed":
            items[gate] = c.Observation("other", START, NOW + e.TTL)
        else:
            items[gate] = bad
        return check(items, identity, now)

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
