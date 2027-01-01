"""Docker-free checks for the native fan-in. Reuse the captured Syft/Grype fixture."""

from datetime import timedelta
import shutil
from unittest.mock import Mock

import pytest
import test_delta_evidence as legacy
import test_merge_evidence as identity
import test_native
from scripts import integrated as ci, native_image as native, delta_evidence as evidence

scan = ci.scan


def test_workflow():
    jobs = test_native.workflow("PRValidation")["jobs"]
    steps = test_native.workflow("NativeInputs")["jobs"]["native"]["steps"]
    assert {jobs[name]["with"]["side"] + "_" + jobs[name]["with"]["architecture"]
            for name in jobs["compare"]["needs"]} == {"base_amd64", "base_arm64", "merge_amd64", "merge_arm64"}
    for name in jobs["compare"]["needs"]:
        assert jobs[name]["uses"].endswith("/NativeInputs.yml")
        assert jobs[name]["permissions"] == {"contents": "read"}
    assert "github.event_name != 'pull_request'" in jobs["image"]["if"]
    assert "github.event_name != 'pull_request'" in jobs["image_arm64"]["if"]
    by_name = {s["name"]: s for s in steps}
    assert by_name["Build Docker image"]["with"]["context"] == "./source"
    assert by_name["Test the merge image"]["working-directory"] == "control"
    assert by_name["Test the merge image"]["if"] == "inputs.side == 'merge'"
    assert by_name["Checkout control"]["with"]["ref"] == "${{ env.CONTROL_SHA }}"
    assert by_name["Checkout source"]["with"]["ref"] == "${{ env.EXPECTED_SHA }}"
    assert "grype" not in str(steps).lower() and "benchmark" not in str(steps).lower()
    for step in steps + jobs["compare"]["steps"]:
        if step.get("uses", "").startswith("actions/checkout"):
            assert step["with"]["persist-credentials"] == "false"


@pytest.mark.parametrize("age", [-1, 0, 47, 48])
def test_age(age, monkeypatch):
    monkeypatch.setattr(scan, "now", lambda: legacy.NOW + timedelta(hours=age))
    status = dict(built=legacy.TIME, schemaVersion="v6")
    db = dict(status=status, distribution=status.copy())
    if age in (-1, 48):
        with pytest.raises(ValueError, match="DB age"):
            ci.fresh(db)
    else:
        ci.fresh(db)
        db["distribution"]["schemaVersion"] = "other"
        with pytest.raises(ValueError, match="DB identity"):
            ci.fresh(db)


def test_expanded(tmp_path):
    path = tmp_path / "db"
    path.write_bytes(b"original")
    db = dict(status=dict(path=str(path)), expanded=scan.sha256(path))
    scan.unchanged(db)
    path.write_bytes(b"changed")
    with pytest.raises(ValueError, match="database changed"):
        scan.unchanged(db)


@pytest.mark.parametrize("bad", ["ok", "binding", "hash", "run_id", "attempt", "config_digest", "test-image",
                                 "runner", "elf", "missing", "extra", "material", "external", "syft", "checkout_sha"])
def test_inputs(tmp_path, monkeypatch, bad):
    test_native.compare_fixture(tmp_path, monkeypatch)
    root = tmp_path / "reports"
    target = dict(identity.TARGET, repository=evidence.ev.t.REPOSITORY, repository_id=evidence.ci.REPO_ID)
    info = dict(run_id=123, attempt=2)
    config = dict(version=1, exceptions=[])
    monkeypatch.setattr(scan.delta, "CONFIG", tmp_path / "exceptions.json")
    native.save(scan.delta.CONFIG, config)
    bindings = {}
    for side in scan.SIDES:
        subject = evidence.checkout(target, info, identity.BASE if side == "base" else identity.HEAD, side)
        for cpu, (runner, machine, code) in native.ARCHES.items():
            key = f"delta-{side}-{cpu}"
            folder = root / key
            directory = folder / "evidence"
            directory.mkdir(parents=True)
            old = tmp_path / ("devcontainer-security-" + cpu)
            for name in ("sbom.json", "evidence/input.sha256", "evidence/source.json", "evidence/inventory.json",
                         "evidence/syft.txt", "evidence/syft.yaml"):
                shutil.copy(old / name, folder / name)
            image = ci.load(old / "evidence/native.json")
            case = bad if key == "delta-merge-arm64" else "ok"
            header = b"\x7fELF\x02\x01" + bytes(12) + code.to_bytes(2, "little")
            image.update(runner=runner, machine=machine, container=machine, config_digest=image["image"],
                         binaries={k: [k, header.hex()] for k in
                                   ("actionlint", "ghalint", "hadolint", "shellcheck", "aws", "node", "python3.14", "rg")})
            if side == "merge":
                (directory / "test-image").write_text("other" if case == "test-image" else image["image"])
            if case in ("runner", "config_digest"):
                image[case] = "other"
            if case == "elf":
                image["binaries"]["rg"][1] = "00"
            if case == "external":
                image["materials"].append(dict(uri="git+https://example.org"))
            if case == "material":
                image["materials"].clear()
            if case == "syft":
                source = ci.load(directory / "source.json")
                source["metadata"]["imageID"] = "other"
                native.save(directory / "source.json", source)
            native.save(directory / "native.json", image)
            hashes = {str(p.relative_to(folder)): scan.sha256(p) for p in folder.rglob("*") if p.is_file()}
            meta = dict(subject, arch=cpu, hashes=hashes)
            if case in ("attempt", "run_id", "checkout_sha"):
                meta[case] = "other"
            path = directory / "metadata.json"
            native.save(path, meta)
            bindings[key] = "other" if case == "binding" else scan.sha256(path)
            if case == "hash":
                (directory / "inventory.json").write_text("changed")
            if case == "missing":
                folder.rename(tmp_path / "missing")
            if case == "extra":
                (root / "extra").mkdir()
    legacy.mock_checkout(monkeypatch, subject, test_native.DOCKERFILE, config)
    db = dict(status=dict(built=legacy.TIME, schemaVersion="v6"))
    db["distribution"] = db["status"].copy()
    monkeypatch.setattr(scan, "now", lambda: legacy.NOW)
    monkeypatch.setattr(scan, "database", Mock(return_value=db))
    monkeypatch.setattr(scan, "unchanged", Mock())
    monkeypatch.setattr(scan, "scan", Mock(side_effect=lambda *args: ([], dict(config="same"))))
    result = tmp_path / "result"
    if bad != "ok":
        with pytest.raises(ValueError):
            scan.main(root, result, bindings)
        return
    assert scan.main(root, result, bindings) == "clear"
    assert scan.database.call_count == 1 and scan.scan.call_count == 4
    assert all(call.args[2] is db and call.args[3]["GRYPE_DB_AUTO_UPDATE"] == "false"
               for call in scan.scan.call_args_list)
    assert ci.load(result / "delta.json")["merge_authorized"] is False


@pytest.mark.parametrize("bad", ["control", "base", "source"])
def test_control(tmp_path, monkeypatch, bad):
    for name in ("control", "source"):
        (tmp_path / name).mkdir()
    monkeypatch.chdir(tmp_path / "control")
    monkeypatch.setenv("CONTROL_SHA", "base")
    monkeypatch.setenv("GITHUB_SHA", "base" if bad == "source" else "merge")
    for side in scan.SIDES:
        for cpu in native.ARCHES:
            monkeypatch.setenv(f"{side}_{cpu}".upper(), "binding")
    monkeypatch.setattr(ci, "run", lambda *args: "wrong" if bad == "control" else "base")
    monkeypatch.setattr(ci.native_reports, "checkout", lambda: dict(base_sha="wrong" if bad == "base" else "base"))
    monkeypatch.setattr(scan, "main", Mock(side_effect=AssertionError))
    with pytest.raises(ValueError, match=bad):
        ci.main(tmp_path, tmp_path)


def test_container(tmp_path, monkeypatch):
    import docker_image_test as suite

    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setenv("TEST_IMAGE", "sha256:" + "a" * 64)
    (tmp_path / "evidence").mkdir()
    calls = Mock(side_effect=[b"container", "sha256:" + "b" * 64])
    monkeypatch.setattr(suite.subprocess, "check_output", calls)
    monkeypatch.setattr(suite.subprocess, "call", Mock())
    monkeypatch.setattr(suite.testinfra, "get_host", Mock(side_effect=AssertionError))
    with pytest.raises(ValueError, match="Testinfra image"):
        next(suite.host.__wrapped__())
    assert calls.call_args.args[0][-2:] == ["{{.Image}}", "container"]
