"""Run one fault at a time in a disposable copy. No GitHub transport."""

from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

CONTROL = "merge_control"
CASES = [
    (CONTROL, "set(observations) == GATES", "True", "gate[missing-approval]"),
    (CONTROL, "for kind, item in observations.items():",
     'for kind, item in list(observations.items()):\n        if item == "unknown":\n'
     '            del observations["approval"]\n            continue', "gate[unknown-approval]"),
    ("merge_evidence", 'record["status"] == "unknown"', "True", "invalid[pass]"),
    (CONTROL, 'lab.code == target["develop_sha"] and ', "", "invalid[code]"),
    (CONTROL, "item.identity == identity", "True", "gate[mixed-trusted_ci]"),
    ("delta_evidence", "ci.newest_completed(runs)", 'ci.newest_completed([r for r in runs if r["conclusion"] == "success"])',
     "delta_evidence:latest[failed]"),
    (CONTROL, 'set(details["archive_observation"]["signatures"]) == set(delta.JOBS) | {delta.NORMAL}',
     "True", "invalid[cpu]"),
    (CONTROL, "until = witness(lab, identity, details, now)", "until = start + timedelta(hours=1)", "invalid[witness]"),
    (CONTROL, "item.acquired <= item.verified <= now < item.expires", "True", "gate[expired-approval]"),
    (CONTROL, "lab.ledger.start(body, lab.clock())", "pass", "success"),
    (CONTROL, 'lab.mode == "isolated"', 'lab.mode in ("isolated", "dry_run")', "disabled[dry_run]"),
    (CONTROL, 'lab.mode == "isolated"', 'lab.mode in ("isolated", "off")', "disabled[off]"),
    (CONTROL, 'ev.current(lab.gh, row, target["develop_sha"]) == target["merge_sha"]', "True", "final_base"),
    (CONTROL, 'else "sha":', 'else "ignored":', "success"),
    (CONTROL, "raise TimeoutError(action)", "lab.calls.append(lab.calls[-1])\n        raise TimeoutError(action)",
     "timeout[merge]"),
    (CONTROL, "CREATE UNIQUE INDEX one_execution", "CREATE INDEX one_execution", "lock"),
    (CONTROL, 'job["conclusion"] == "success"', "True", "post[job]"),
    (CONTROL, "item.kind == kind and item.verifier == VERIFIERS[kind]", "True", "substitution[reuse]"),
    (CONTROL, "lab.ledger.pending(body, lab.clock())\n    controls(lab)", "pass\n    controls(lab)", "last_send[revoked]"),
    (CONTROL, 'require(not db.execute("SELECT 1 FROM executions', 'require(True or not db.execute("SELECT 1 FROM executions',
     "reopen[approve]"),
    (CONTROL, 'require(item is issued[kind], "unissued")', "pass", "substitution[replace]"),
    (CONTROL, 'require(item.kind == kind and item.verifier == VERIFIERS[kind], "gate_verifier")\n'
     '        require(item is issued[kind], "unissued")', "pass", "substitution[reuse]"),
    (CONTROL, 'and job["head_sha"] == commit\n                and ci.positive(job["run_attempt"]) == ci.positive(push["run_attempt"])',
     'and job["head_sha"] == commit', "push_checks[attempt]"),
    ("delta_evidence", "build_opener(ManualRedirect)", "build_opener(ev.approval_evidence.jev.NoRedirect)", "delta_evidence:real_redirect_handler"),
    ("read_probe", "expected != bool(page)", "False", "read_probe:missing_next"),
    ("read_probe", '"sha256:" + hashlib.sha256(data).hexdigest() == meta["digest"]', "True", "read_probe:historical_corrupt"),
    ("read_probe", "limit <= 60", "False", "read_probe:anonymous"),
    ("read_probe", "self.more and len(page) != 10", "False", "read_probe:partial"),
    (CONTROL, "identity not in lab.requests", "True", "request_once"),
    (CONTROL, "confirm() == identity", "True", "request_rejected[changed]"),
    (CONTROL, "start <= sent < start + timedelta(seconds=600)", "True", "request_rejected[expired]"),
    ("read_probe", " or absent)", ")", "read_probe:undated_absence"),
    ("read_probe", "prs=reports,", "prs=reports[:1],", "read_probe:reports"),
    ("read_probe", 'gate["acquisition"] == "collected" and (gate["freshness"] == "current" or absent)',
     'True', "read_probe:revalidate[ci_error]"),
    ("read_probe", 'reasons=reasons or ["policy_match"]', 'reasons=row["reasons"]', "read_probe:safe_output"),
    ("read_probe", '"pr_changed_or_unavailable" not in gate["uncertainty"]', 'True', "read_probe:change_signal"),
    ("read_probe", 'ev.current(gh, row, develop) == row["gates"]["trusted_ci"]["merge_sha"]',
     'True', "read_probe:revalidate[late_change]"),
]


def main():
    missed = []
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        for folder in ("scripts", "tests", "config", ".github/workflows"):
            shutil.copytree(folder, root / folder, ignore=shutil.ignore_patterns("__pycache__"))
        (root / "tests/conftest.py").write_text("""
import pytest
@pytest.fixture(autouse=True)
def trace(request):
    yield
    lab = request.node.funcargs.get("lab")
    with open("calls", "w") as stream:
        print([item[0] for item in lab.calls] if lab else [], file=stream)
""")
        for index, (name, old, new, case) in enumerate(CASES, 1):
            path = root / "scripts" / (name + ".py")
            original = path.read_text()
            if original.count(old) != 1:
                raise ValueError(old)
            suite, _, test = case.rpartition(":")
            node = f"tests/test_{suite or CONTROL}.py::test_{test}"
            calls = root / "calls"
            calls.unlink(missing_ok=True)
            path.write_text(original.replace(old, new))
            proc = subprocess.run([sys.executable, "-B", "-m", "pytest", "-q", node, "--tb=short"],
                                  cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            path.write_text(original)
            count = re.search(r"(\d+) failed", proc.stdout)
            print(index, case, proc.returncode, count[1] if count else 0, calls.read_text().strip() if calls.exists() else "unknown", flush=True)
            if proc.returncode != 1 or not count or count[1] != "1":
                missed.append(index)
        if missed:
            raise SystemExit(f"Review mutations {missed}")


if __name__ == "__main__":
    main()
