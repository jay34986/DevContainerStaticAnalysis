"""Run one fault at a time in a disposable copy. No GitHub transport."""

from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

CONTROL = "merge_control"
CASES = [
    ("jev_evidence", 'release["draft"] is False', 'True', "jev_evidence:workflow_precheck[draft]"),
    ("jev_evidence", 'and release["body"].strip()', '', "jev_evidence:workflow_precheck[release]"),
    ("jev_evidence", 'releases[key] = release["body"]', 'releases[key] = tag',
     "jev_evidence:workflow_roundtrip[v2.0.0]"),
    ("merge_policy", 'd["zero_major"] is False', 'True', "merge_policy:workflow_candidate[0.9.0-1.0.0-False]"),
    ("trusted_ci", 'verify_workflows(gh, base, head, paths, trees)\n    return commit', 'pass\n    return commit',
     "merge_evidence:workflow_blobs"),
    ("trusted_ci", 'logical in (plan - {"image"})', 'logical in (plan - {"image", "yaml"})',
     "merge_evidence:workflow_jobs"),
    ("merge_evidence", 'for key, value in expected.items():',
     'for key, value in expected.items():\n        if key.startswith("policy_"): continue', "merge_evidence:old_policy"),
    (CONTROL, "set(observations) == GATES", "True", "gate[missing-approval]"),
    (CONTROL, "for kind, item in observations.items():",
     'for kind, item in list(observations.items()):\n        if item == "unknown":\n'
     '            del observations["approval"]\n            continue', "gate[unknown-approval]"),
    ("merge_evidence", 'record["status"] == "unknown"', "True", "invalid[pass]"),
    (CONTROL, 'lab.code == target["develop_sha"] and ', "", "invalid[code]"),
    (CONTROL, "item.identity == identity", "True", "gate[mixed-trusted_ci]"),
    ("trusted_ci", "run = newest_completed(runs)", 'run = newest_completed([r for r in runs if r["conclusion"] == "success"])',
     "delta_evidence:latest[failed]"),
    (CONTROL, 'set(details["archive_observation"]["signatures"]) == set(delta.JOBS)',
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
    (CONTROL, 'job["conclusion"] == ("skipped" if name in skipped else "success")', "True", "post[job]"),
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


STAGE1 = [
    ("delta_scan", "after == expected", "True", "delta_evidence:tag_only[run]"),
    ("delta_scan", "lines[1][1] == tag", "True", "delta_evidence:unsynchronized_base"),
    ("delta_scan", "subject, sources[side])[0]", 'subject, sources["merge"])[0]', "delta_evidence:update[valid]"),
    ("native_reports", 'native["dockerfile"] == docker_identity(source)',
     'native["dockerfile"] == native["dockerfile"]', "delta_evidence:update[hash]"),
    ("delta_scan", "if not docker_update:", "if False:", "delta_evidence:conditions[resolved]"),
    ("vulnerability_delta", 'kind in ("new", "worsened")', 'kind == "worsened"', "vulnerability_delta:high[not-fixed]"),
    ("vulnerability_delta", 'kind in ("new", "worsened")', 'kind == "new"', "vulnerability_delta:high[wont-fix]"),
    ("vulnerability_delta", "start <= now < end", "start <= end", "vulnerability_delta:bad_exception[update0]"),
    ("PRValidation.yml", '(*required_jobs, "image_arm64", *integrated)', '(*required_jobs, *integrated)', "ci_gate:cpu[missing-image_arm64]"),
    ("PRValidation.yml", 'result != "success"', '(job != "image_arm64" and result != "success")',
     "ci_gate:cpu[failure-image_arm64]"),
    ("trusted_ci", 'for cpu in ("amd64", "arm64")}', 'for cpu in ("amd64", "arm64") if side != "merge" or cpu != "arm64"}',
     "merge_evidence:jobs[legacy]"),
]


STAGE2B = [
    ("trusted_ci", 'set(ids) == {"Analyze (actions)", "Analyze (python)"}', "True",
     "merge_evidence:codeql_inventory"),
    ("delta_evidence", 'doc["authenticity"] == "unverified"', "True", "delta_evidence:integrated_receipts[empty]"),
    ("delta_evidence", 'j["run_attempt"] == attempt', "True", "delta_evidence:latest[attempt]"),
    ("delta_evidence", 'and all(encode(doc[k]) == encode(v) for k, v in computed.items())', "",
     "delta_evidence:integrated_receipts[valid]"),
    ("docker_image_test", 'get_host("local://")', 'get_host("docker://")', "integrated:local_backend"),
    ("delta_scan", "if docker_update and bindings is None:", "if docker_update:", "integrated:inputs[maintenance]"),
    ("delta_scan", "if docker_update and bindings is None:", "if False:", "delta_evidence:update[mixed]"),
    ("delta_scan", 'a["observed"][ref] == b["observed"][ref] and before[ref] == after[ref]',
     "True", "integrated:shared[index]"),
    ("delta_scan", "before[ref] == after[ref]", "True", "integrated:shared[material]"),
    ("integrated", 'native["test_origin"] == test_origin(subject["base_sha"], subject["checkout_sha"])',
     "True", "integrated:inputs[origin]"),
    ("native_image", 'return "source" if paths else "control"', 'return "source"',
     "integrated:suite_selection[.devcontainer/package.json]"),
    ("native_image", 'return "source" if paths else "control"', 'return "control"',
     "integrated:suite_selection[tests/docker_image_test.py]"),
    ("native_image", 'if origin == "control":', "if True:", "integrated:isolation[source]"),
    ("native_image", '"--network=none"', '"--network=host"', "integrated:isolation[source]"),
    ("native_image", 'mkdir()\n            mounts.extend(["-v", f"{path}:/src/{name}:ro"',
     'mkdir()\n            mounts.extend(["-v", f"{path}:/src/{name}:rw"', "integrated:isolation[source]"),
    ("native_image", 'actual == image_id', "True", "integrated:isolation[wrong]"),
    ("native_image", '== "exited 0"', '!= "exited 0"', "integrated:isolation[failed]"),
    ("NativeInputs.yml", 'syft "docker:$image_id"', "syft dev-container:test", "integrated:syft[ok]"),
    ("NativeInputs.yml", '.source.metadata.imageID == $id', "true", "integrated:syft[metadata]"),
    ("NativeInputs.yml", ' = "$image_id"\n          syft ', ' = "$image_id" || true\n          syft ', "integrated:syft[before]"),
    ("NativeInputs.yml", ' = "$image_id"\n          jq ', ' = "$image_id" || true\n          jq ', "integrated:syft[after]"),
    ("integrated", "scan.sha256(path) == binding", "True", "integrated:inputs[binding]"),
    ("integrated", "scan.sha256(folder / name) == expected", "True", "integrated:inputs[hash]"),
    *[("integrated", "for k, v in subject.items()", f'for k, v in subject.items() if k != "{key}"',
       f"integrated:inputs[{key}]") for key in ("run_id", "attempt", "checkout_sha")],
    ("integrated", 'native["config_digest"] == native["image"]', "True", "integrated:inputs[config_digest]"),
    ("integrated", '(evidence / "test-image").read_text() == native["image"]', "True", "integrated:inputs[test-image]"),
    ("docker_image_test", "actual != image_name", "False", "integrated:container"),
    ("integrated", 'native["runner"]', 'ARCHES[cpu][0]', "integrated:inputs[runner]"),
    ("integrated", "check_elf(bytes.fromhex(header), cpu)", "pass", "integrated:inputs[elf]"),
    ("integrated", 'other = [m for m in native["materials"]', "other = [m for m in []", "integrated:inputs[external]"),
    ("integrated", "native_reports.verify_native(native, cpu, source)", "pass", "integrated:inputs[material]"),
    ("integrated", "native_reports.verify_sbom(", "False and native_reports.verify_sbom(", "integrated:inputs[syft]"),
    ("integrated", "timedelta() <= scan.now()", "scan.now()", "integrated:age[-1]"),
    ("integrated", "< timedelta(hours=48)", "<= timedelta(hours=48)", "integrated:age[48]"),
    ("integrated", 'status["schemaVersion"] == db["distribution"]["schemaVersion"]', "True", "integrated:age[0]"),
    ("integrated", 'run("git", "rev-parse", "HEAD") == os.environ["CONTROL_SHA"]', "True", "integrated:control[control]"),
    ("integrated", 'os.environ["CONTROL_SHA"] == native_reports.checkout()["base_sha"]', "True", "integrated:control[base]"),
    ("integrated", 'os.environ["CONTROL_SHA"] != os.environ["GITHUB_SHA"]', "True", "integrated:control[source]"),
    ("delta_scan", 'sha256(Path(db["status"]["path"])) == db["expanded"]', "True", "integrated:expanded"),
    ("delta_scan", '"sha256:" + sha256(archive) == metadata["checksum"]', "True", "delta_evidence:database"),
    ("delta_scan", 'GRYPE_DB_AUTO_UPDATE="false"', 'GRYPE_DB_AUTO_UPDATE="true"', "integrated:inputs[ok]"),
    ("delta_scan", 'set(bindings) == {p.name for p in root.iterdir()}', "True", "integrated:inputs[extra]"),
    ("NativeInputs.yml", "working-directory: control", "working-directory: source", "integrated:workflow"),
    ("NativeInputs.yml", "Test the merge image\n        if: inputs.side == 'merge'",
     "Test the merge image\n        if: inputs.side == 'base'", "integrated:workflow"),
    ("PRValidation.yml", "github.event.changes.base ||", "false ||", "ci_gate:metadata"),
    ("PRValidation.yml", "'PR Metadata Update'", "'PR Validation Gate'", "ci_gate:metadata"),
    ("PRValidation.yml", 'policy not in ("clear", "review", "deny")', "False", "ci_gate:policy[unknown]"),
    ("PRValidation.yml", 'result != "success"', "False", "ci_gate:integrated[skipped-compare]"),
    ("PRValidation.yml", 'pr == (job in integrated)', "False", "ci_gate:integrated[success-merge_arm64]"),
    ("merge_control", '("skipped" if name in skipped else "success")',
     '("skipped" if name in skipped and name != "compare" else "success")', "push_rejects_pr_job"),
    ("merge_control", '("skipped" if name in skipped else "success")', '"success"', "success"),
]


E10 = [
    ("vulnerability_delta", 'and change["base"] != row', '', "vulnerability_delta:e9"),
    ("vulnerability_delta", 'if level == "Critical" and change["base"] != row:', 'if False:', "vulnerability_delta:e9"),
    ("final_gate", 'required == executed', 'True', "final_gate:gate[push_only]"),
    ("final_gate", 'report["outcome"] != "clear"', 'False', "final_gate:gate[deny]"),
    ("final_gate", 'and row in latest["prs"]', '', "final_gate:gate[latest]"),
    ("final_gate", '== normal', '!= None', "final_gate:gate[ci]"),
    ("final_gate", '== record["merge_sha"]', '!= None', "final_gate:gate[merge]"),
    ("final_gate", 'merge_authorized=False', 'merge_authorized=True', "final_gate:gate[ok]"),
    ("delta_evidence", 'meta["digest"] == "sha256:" + hashlib.sha256(data).hexdigest()', 'True',
     "delta_evidence:integrated_receipts[github]"),
]


def main():
    cases = STAGE1 if sys.argv[1:] == ["--stage1"] else CASES
    if sys.argv[1:] == ["--stage2b"]:
        cases = STAGE2B
    if sys.argv[1:] == ["--e10"]:
        cases = E10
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
        for index, (name, old, new, case) in enumerate(cases, 1):
            path = (root / ".github/workflows" / name if name.endswith(".yml")
                    else root / ("tests" if name == "docker_image_test" else "scripts") / (name + ".py"))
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
            if cases is STAGE1:
                print(proc.stdout, flush=True)
            count = re.search(r"(\d+) failed", proc.stdout)
            print(index, case, proc.returncode, count[1] if count else 0, calls.read_text().strip() if calls.exists() else "unknown", flush=True)
            if proc.returncode != 1 or not count or count[1] != "1":
                missed.append(index)
        if missed:
            raise SystemExit(f"Review mutations {missed}")


if __name__ == "__main__":
    main()
