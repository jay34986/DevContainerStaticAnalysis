"""Exercise the real workflow and reject cross-platform evidence."""

import hashlib
import json
from pathlib import Path

import pytest
import yaml

from scripts import compare_native, native_image as native


def workflow(name):
    return yaml.safe_load(Path(f".github/workflows/{name}.yml").read_text())


def test_native_workflow():
    scan = workflow("DockerImageScan")
    job = scan["jobs"]["build-and-scan"]
    assert scan[True]["workflow_call"]["inputs"]["architecture"]["default"] == "amd64"
    assert scan[True]["workflow_dispatch"]["inputs"]["architecture"]["options"] == ["amd64", "arm64"]
    assert job["runs-on"] == "${{ inputs.architecture == 'arm64' && 'ubuntu-24.04-arm' || 'ubuntu-24.04' }}"
    assert job["env"]["ARCH"] == "${{ inputs.architecture }}"
    assert job["permissions"] == {"contents": "read"}
    assert "secrets" not in str(scan).lower()
    steps = {s["name"]: s for s in job["steps"]}
    build = steps["Build Docker image"]["with"]
    assert build["platforms"] == "linux/${{ env.ARCH }}"
    for key in ("cache-from", "cache-to"):
        assert "scope=devcontainer-{0}', env.ARCH" in build[key]
        assert "!inputs.benchmark" in build[key]
    assert "github.event_name == 'push' && github.ref == 'refs/heads/develop' &&" in build["cache-to"]
    name = steps["Store SBOM and scan reports"]["with"]["name"]
    assert "(inputs.benchmark || env.ARCH == 'arm64') && format('devcontainer-security-{0}', env.ARCH) || 'devcontainer-security'" in name
    for step, prior in [("Collect image tests", "install"), ("Run image version, binary and linter tests", "collect")]:
        assert steps[step]["if"] == "${{ !cancelled() && steps." + prior + ".outcome == 'success' }}"
        assert "-p scripts.ci_pytest -o addopts=" in steps[step]["run"]
        assert "tests/docker_image_test.py" in steps[step]["run"]
    comparison = workflow("NativeComparison")
    assert "workflow_dispatch" in comparison[True]
    for j in comparison["jobs"].values():
        assert j["permissions"] == {"contents": "read"}
    matrix = comparison["jobs"]["native"]
    assert matrix["strategy"] == {"fail-fast": False, "matrix": {"architecture": ["amd64", "arm64"]}}
    assert matrix["with"] == {"architecture": "${{ matrix.architecture }}", "benchmark": True}
    pr = workflow("PRValidation")["jobs"]["image"]
    assert pr["uses"] == matrix["uses"] and "with" not in pr


@pytest.mark.parametrize("arch", ["", "self-hosted", "ubuntu-24.04", "ARM64", "s390x"])
def test_bad_input(arch, tmp_path):
    with pytest.raises(KeyError):
        native.builder(arch, tmp_path)


@pytest.mark.parametrize("arch,machine,other", [("amd64", 62, 183), ("arm64", 183, 62)])
def test_binary(arch, machine, other):
    header = b"\x7fELF\x02\x01" + bytes(12)
    native.check_elf(header + machine.to_bytes(2, "little"), arch)
    for bad in (b"", header + other.to_bytes(2, "little")):
        with pytest.raises(ValueError):
            native.check_elf(bad, arch)


@pytest.mark.parametrize("bad", ["runner", "host", "context", "server", "node", None])
def test_builder(tmp_path, monkeypatch, bad):
    monkeypatch.setenv("RUNNER_ARCH", "X64" if bad == "runner" else "ARM64")
    monkeypatch.setenv("BUILDER", "local")
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    data = iter(["x86_64" if bad == "host" else "aarch64", "default",
                 "tcp://remote" if bad == "context" else "unix:///var/run/docker.sock",
                 "linux/amd64" if bad == "server" else "linux/arm64",
                 "Name: local\nDriver: docker-container\nName: local0\nEndpoint: " + ("remote" if bad == "node" else "default"),
                 "docker", "buildx", "python"])
    monkeypatch.setattr(native, "run", lambda *args: next(data))
    manifests = [{"platform": {"os": "linux", "architecture": a}, "digest": a} for a in native.ARCHES]
    monkeypatch.setattr(native.subprocess, "check_output", lambda *args: json.dumps({"manifests": manifests}).encode())
    if bad:
        with pytest.raises(ValueError):
            native.builder("arm64", tmp_path)
    else:
        native.builder("arm64", tmp_path)


@pytest.mark.parametrize("bad", ["platform", "container", "ref", "id"])
def test_image(tmp_path, monkeypatch, bad):
    native.save(tmp_path / "native.json", dict(builder="local", node="local0"))
    monkeypatch.setenv("BUILD_METADATA", json.dumps({"buildx.build.ref": "remote" if bad == "ref" else "local/local0/hash",
                                                     "containerimage.config.digest": "id"}))
    data = iter([json.dumps([dict(Architecture="amd64" if bad == "platform" else "arm64",
                                  Os="linux", Id="id" if bad != "id" else "other")]), "x86_64" if bad == "container" else "aarch64"])
    monkeypatch.setattr(native, "run", lambda *args: next(data))
    with pytest.raises(ValueError):
        native.image("arm64", tmp_path)


@pytest.mark.parametrize("bad", [None, "arch", "sha", "missing", "digest", "db", "invalid_db", "scanner", "attempt"])
def test_compare(tmp_path, monkeypatch, bad):
    for key, value in (("SHA", "sha"), ("RUN_ID", "123"), ("RUN_ATTEMPT", "1")):
        monkeypatch.setenv("GITHUB_" + key, value)
    for arch in native.ARCHES:
        folder = tmp_path / ("devcontainer-security-" + arch)
        evidence = folder / "evidence"
        evidence.mkdir(parents=True)
        native.save(folder / "sbom.json", {"components": [{"name": "foo"}]})
        native.save(folder / "grype.json", {"matches": []})
        native.save(folder / "grype.sarif", {})
        native.save(evidence / "inventory.json", {})
        (evidence / "acquired.txt").write_text("now")
        native.save(evidence / "native.json", dict(platform="linux/" + arch, index="base", size=1, warm_seconds=2, rpms=[]))
        for name in ("db.json", "table.txt", "syft.yaml", "grype.yaml", "warm.log", "syft.txt", "grype.txt"):
            (evidence / name).write_text("data")
        (evidence / "syft.txt").write_text("Version: 1.44.0")
        (evidence / "grype.txt").write_text("Version: 0.112.0")
        # Same verified archive can yield different local SQLite indexes.
        (evidence / "db.sha256").write_text(("a" if arch == "amd64" else "b") * 64)
        checksum = ("c" if bad == "db" and arch == "arm64" else "d") * 64
        native.save(evidence / "db.json", {
            "from": "https://grype.anchore.io/databases/v6/db.tar.zst?checksum=sha256%3A" + checksum,
            "valid": bad != "invalid_db", "built": "2026-12-12T06:22:59Z", "schemaVersion": "v6.1.10",
        })
        hashes = {str(f.relative_to(folder)): hashlib.sha256(f.read_bytes()).hexdigest()
                  for f in folder.rglob("*") if f.is_file()}
        meta = dict(arch=arch, checkout_sha="sha", run_id="123", attempt="1", tree="tree", hashes=hashes)
        if arch == "arm64":
            if bad == "arch":
                meta["arch"] = "amd64"
            if bad == "sha":
                meta["checkout_sha"] = "other"
            if bad == "attempt":
                meta["attempt"] = "2"
            if bad == "missing":
                (folder / "grype.json").unlink()
            if bad == "digest":
                (folder / "grype.sarif").write_text("other")
            if bad == "scanner":
                del hashes["evidence/syft.txt"]
        native.save(evidence / "metadata.json", meta)
    if bad:
        with pytest.raises((ValueError, FileNotFoundError, KeyError)):
            compare_native.compare(tmp_path)
    else:
        assert compare_native.compare(tmp_path)["components"]["common"] == ["||foo|"]
