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
    assert "syft-json=syft.json" in steps["Generate SBOM (CycloneDX format)"]["run"]
    assert "sha256sum -c evidence/db.sha256 evidence/input.sha256" in steps["Verify security reports exist"]["run"]
    assert 'native_image.py" image' in steps["Verify native image and measure local cache"]["run"]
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
    for name in ("native", "compare"):
        assert comparison["jobs"][name]["permissions"] == {"contents": "read"}
    assert any("python3 -m scripts.compare_native" in step.get("run", "")
               for step in comparison["jobs"]["compare"]["steps"])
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
    monkeypatch.setenv("EXPECTED_SHA", "sha")
    monkeypatch.setattr(native, "build_input", lambda commit: ("blob", DOCKERFILE))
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


def digest(char):
    return "sha256:" + char * 64


def bases(stages, arch):
    observed = {base: dict(index=digest("1"), manifests=dict(amd64=digest("2"), arm64=digest("3")))
                for base in stages.values()}
    materials = [dict(uri="pkg:docker/" + base.replace(":", "@") + "?platform=linux%2F" + arch,
                      digest=dict(sha256="1" * 64)) for base in observed]
    return observed, materials


def test_stages():
    stages = native.external_stages("FROM foo:1 AS build\nfrom build AS test\nFROM foo:1\nFROM bar:2")
    assert stages == {"0:build": "foo:1", "2:": "foo:1", "3:": "bar:2"}
    observed, materials = bases(stages, "arm64")
    observed["bar:2"]["index"] = digest("4")
    materials[1]["digest"]["sha256"] = "4" * 64
    result = native.resolved_bases("arm64", stages, observed, materials)
    assert result["0:build"] == result["2:"]
    assert result["3:"]["digest"] == digest("4")
    with pytest.raises(ValueError):
        native.resolved_bases("arm64", stages, observed, materials[:1])


@pytest.mark.parametrize("bad", ["wrong", "other_cpu", "missing", "platform", "duplicate", None])
def test_material(bad):
    stages = {"0:build": "foo:1", "1:": "foo:1"}
    observed, materials = bases(stages, "arm64")
    materials[0]["digest"]["sha256"] = {"wrong": "9", "other_cpu": "2"}.get(bad, "3") * 64
    if bad == "missing":
        materials.clear()
    if bad == "platform":
        materials[0]["uri"] = materials[0]["uri"].replace("arm64", "amd64")
    if bad == "duplicate":
        materials *= 2
    if bad:
        with pytest.raises(ValueError):
            native.resolved_bases("arm64", stages, observed, materials)
    else:
        assert native.resolved_bases("arm64", stages, observed, materials)["1:"]["kind"] == "manifest"


@pytest.mark.parametrize("case", ["count", "path", "added", "removed", "aliases", "origins", "severity", "fix", "abi", "same"])
def test_differences(case):
    row = dict(locations=[dict(path="/a")], severity="High", fix=dict(state="fixed", versions=["2"]), aliases=[], origins=[])
    left, right = [row], [dict(row)]
    if case == "count":
        left = [dict(row, locations=[])]
        right = left * 2
    elif case in ("aliases", "origins"):
        right[0][case] = ["extra"]
    elif case == "severity":
        right[0]["severity"] = "Low"
    elif case == "fix":
        right[0]["fix"] = dict(state="fixed", versions=["3"])
    elif case == "abi":
        left[0]["locations"] = [dict(path="/foo.x86_64.so")]
        right[0]["locations"] = [dict(path="/foo.aarch64.so")]
    elif case == "path":
        right[0]["locations"] = [dict(path="/b")]
    elif case in ("added", "removed"):
        right[0]["locations"] = row["locations"] + [dict(path="/b")]
        if case == "removed":
            left, right = right, left
    diff = compare_native.differences(left, right)
    assert (compare_native.attributes(left) != compare_native.attributes(right)) == (case in ("severity", "fix"))
    if case == "count":
        assert diff == {"matches": [1, 2]}
    elif case in ("aliases", "origins"):
        assert diff == {case: {"added": ["extra"], "removed": []}}
    elif case in ("path", "abi", "added", "removed"):
        assert diff["locations"]["kind"] == ("changed" if case in ("path", "abi") else case)
        assert bool(diff["locations"]["abi_candidates"]) == (case == "abi")
    else:
        assert diff == {}


# Synthetic build graph only. Never copy the checkout's Dockerfile or derive its pin here.
DOCKERFILE = b"FROM example:1 AS builder\nFROM example:1\n"
DOCKERFILE_SHA256 = "290fd12565590b0b5fb0b4206520f4217d52c657deb06de55d2a2f2cddcc36e1"


def synthetic_checkout(tmp_path, monkeypatch):
    root = tmp_path / "checkout"
    path = root / ".devcontainer/Dockerfile"
    path.parent.mkdir(parents=True)
    path.write_bytes(DOCKERFILE)
    # delta_evidence.rules hashes the actual comparison code and workflows relative to cwd.
    for name in ("scripts", ".github"):
        (root / name).symlink_to(Path(__file__).resolve().parents[1] / name, target_is_directory=True)
    monkeypatch.chdir(root)
    return path


@pytest.mark.parametrize("bad", [
    None, "zero", "arch", "sha", "missing", "digest", "db", "invalid_db", "scanner", "attempt",
    "repository_id", "repository", "tree", "run_id", "head_sha", "base_sha", "merge_sha", "pr", "git",
    "sarif", "results", "rule", "bom", "image", "source", "target", "scan_db", "version", "config",
    "matches", "malformed", "input", "platform", "index", "artifact_version", "cdx_version", "settings",
])
def test_compare(tmp_path, monkeypatch, bad):
    compare_fixture(tmp_path, monkeypatch, bad)


def compare_fixture(tmp_path, monkeypatch, bad=None):
    from scripts import native_reports

    synthetic_checkout(tmp_path, monkeypatch)
    monkeypatch.setattr(compare_native, "build_input", lambda commit: ("blob", DOCKERFILE))
    event = tmp_path / "event.json"
    native.save(event, {})
    for key, value in dict(SHA="sha", RUN_ID="123", RUN_ATTEMPT="1", REPOSITORY="sample/repo",
                           REPOSITORY_ID="99", EVENT_PATH=str(event)).items():
        monkeypatch.setenv("GITHUB_" + key, value)
    monkeypatch.setattr(native_reports, "run", lambda *args: "tree" if args[-1] != "HEAD" else "other" if bad == "git" else "sha")
    for arch in native.ARCHES:
        folder = tmp_path / ("devcontainer-security-" + arch)
        evidence = folder / "evidence"
        evidence.mkdir(parents=True)
        # Reduced from run 48973433389, retaining a real RPM match and corresponding SARIF result.
        fixture = json.loads(Path(__file__).with_name("native_fixture.json").read_text())
        bom, scan, sarif = fixture["bom"], fixture["scan"], fixture["sarif"]
        descriptor = scan["descriptor"]
        status = descriptor["db"]["status"].copy()
        report = sarif["runs"][0]
        bom["metadata"]["component"]["version"] = digest("a")
        scan["source"]["target"]["manifestDigest"] = digest("a")
        source = dict(type="image", name="dev-container", version=digest("a"), id="f" * 64,
                      metadata=dict(imageID=digest("a"), os="linux", architecture=arch))
        stages = native.external_stages(Path(".devcontainer/Dockerfile").read_text())
        observed, materials = bases(stages, arch)
        if bad == "zero":
            scan["matches"] = []
            report["results"] = []
            report["tool"]["driver"]["rules"] = []
        if arch == "arm64":
            if bad == "sarif":
                sarif = {}
            if bad == "results":
                del report["results"]
            if bad == "rule":
                report["results"][0]["ruleId"] = "wrong"
            if bad == "bom":
                bom["bomFormat"] = "unknown"
            if bad == "image":
                source["metadata"]["imageID"] = digest("b")
            if bad == "source":
                bom["metadata"]["component"]["version"] = digest("b")
            if bad == "target":
                scan["source"]["target"]["imageID"] = "other"
            if bad == "db":
                status["from"] = descriptor["db"]["status"]["from"] = status["from"][:-64] + "b" * 64
            if bad == "invalid_db":
                status["valid"] = descriptor["db"]["status"]["valid"] = False
            if bad == "scan_db":
                descriptor["db"]["status"]["built"] = "other"
            if bad == "version":
                descriptor["version"] = "other"
            if bad == "artifact_version":
                scan["matches"][0]["artifact"]["version"] = "other"
            if bad == "cdx_version":
                bom["specVersion"] = "unknown"
            if bad == "settings":
                descriptor["configuration"]["search"]["indexed-archives"] = False
            if bad == "config":
                descriptor["configuration"]["db"]["auto-update"] = True
            if bad == "matches":
                del scan["matches"]
            if bad == "index":
                observed[next(iter(observed))]["index"] = digest("5")
                materials[0]["digest"]["sha256"] = "5" * 64
        native.save(folder / "sbom.json", bom)
        native.save(folder / "grype.json", scan)
        native.save(folder / "grype.sarif", sarif)
        if bad == "malformed" and arch == "arm64":
            (folder / "grype.json").write_text("{")
        native.save(evidence / "source.json", source)
        native.save(evidence / "inventory.json", {})
        native.save(evidence / "db.json", status)
        native.save(evidence / "native.json", dict(dockerfile=dict(blob="blob", sha256=DOCKERFILE_SHA256),
                    arch=arch, image=digest("a"), stages=stages, observed=observed,
                    materials=materials, resolved=native.resolved_bases(arch, stages, observed, materials),
                    platform="linux/" + ("other" if bad == "platform" else arch), size=1, warm_seconds=2, rpms=[]))
        for name in ("table.txt", "syft.yaml", "grype.yaml", "warm.log", "acquired.txt"):
            (evidence / name).write_text("data")
        (evidence / "syft.txt").write_text("Version: 1.44.0")
        (evidence / "grype.txt").write_text("Version: 0.112.0")
        (evidence / "db.sha256").write_text(("a" if arch == "amd64" else "b") * 64)
        checksum = hashlib.sha256((folder / "sbom.json").read_bytes()).hexdigest()
        (evidence / "input.sha256").write_text(("other" if bad == "input" else checksum) + "  sbom.json")
        hashes = {str(f.relative_to(folder)): hashlib.sha256(f.read_bytes()).hexdigest()
                  for f in folder.rglob("*") if f.is_file()}
        meta = dict(arch=arch, repository="sample/repo", repository_id="99", checkout_sha="sha", head_sha="sha",
                    base_sha=None, pr=None, merge_sha=None, run_id="123", attempt="1", tree="tree", hashes=hashes)
        if bad == "tree":
            meta["tree"] = "other"
        if arch == "arm64":
            if bad in meta:
                meta[bad] = "other"
            if bad == "sha":
                meta["checkout_sha"] = "other"
            if bad == "missing":
                (folder / "grype.json").unlink()
            if bad == "digest":
                (folder / "grype.sarif").write_text(json.dumps(sarif))
            if bad == "scanner":
                del hashes["evidence/syft.txt"]
        native.save(evidence / "metadata.json", meta)
    if bad and bad != "zero":
        with pytest.raises((ValueError, FileNotFoundError, KeyError)):
            compare_native.compare(tmp_path)
    else:
        result = compare_native.compare(tmp_path)
        assert result["amd64"]["raw"] == result["arm64"]["raw"] == int(bad != "zero")
        assert result["differences"] == {} and result["changed"] == []
