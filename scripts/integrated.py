"""Validate immutable native inputs before the single shared-DB scan pass."""

from datetime import timedelta
import json
import os
from pathlib import Path
import re
import sys

from . import delta_scan as scan, native_reports
from .jev_evidence import unique
from .native_image import ARCHES, check_elf, require, run, test_origin


def fresh(db):
    status = db["status"]
    require(timedelta() <= scan.now() - scan.timestamp(status["built"]) < timedelta(hours=48), "DB age")
    require(status["schemaVersion"] == db["distribution"]["schemaVersion"]
            and status["built"] == db["distribution"]["built"], "DB identity")


def load(path):
    return json.loads(path.read_bytes(), object_pairs_hook=unique)


def validate(folder, cpu, subject, source, side, binding):
    evidence = folder / "evidence"
    path = evidence / "metadata.json"
    require(scan.sha256(path) == binding, "artifact binding")
    meta = load(path)
    require(meta["arch"] == cpu and all(meta[k] == v for k, v in subject.items()), "subject")
    files = {"native.json", "inventory.json", "source.json", "input.sha256", "syft.yaml", "syft.txt"}
    if side == "merge":
        files.add("test-image")
    hashes = meta["hashes"]
    require(set(hashes) == {"sbom.json"} | {"evidence/" + f for f in files}, "inventory")
    for name, expected in hashes.items():
        require(scan.sha256(folder / name) == expected and (folder / name).stat().st_size, "hash")
    require((evidence / "input.sha256").read_text().split() == [hashes["sbom.json"], "sbom.json"], "input")
    native = load(evidence / "native.json")
    native_reports.verify_native(native, cpu, source)
    require(native["config_digest"] == native["image"], "BuildKit config")
    if side == "merge":
        require(native["test_origin"] == test_origin(subject["base_sha"], subject["checkout_sha"]), "test origin")
        require((evidence / "test-image").read_text() == native["image"], "Testinfra image")
    require((native["runner"], native["machine"]) == ARCHES[cpu][:2]
            and native["container"] == native["machine"], "CPU")
    require(set(native["binaries"]) == {"actionlint", "ghalint", "hadolint", "shellcheck", "aws", "node",
                                        "python3.14", "rg"}, "ELF inventory")
    for _, header in native["binaries"].values():
        check_elf(bytes.fromhex(header), cpu)
    native_reports.verify_sbom(load(folder / "sbom.json"), load(evidence / "source.json"), native)
    require(re.search(r"(?m)^Version:\s+v?1\.44\.0\s*$", (evidence / "syft.txt").read_text()), "Syft")
    other = [m for m in native["materials"] if not m["uri"].startswith("pkg:docker/")]
    return [hashes["evidence/syft.yaml"], other]


def main(root, output):
    require(run("git", "rev-parse", "HEAD") == os.environ["CONTROL_SHA"], "control")
    os.chdir("../source")
    require(os.environ["CONTROL_SHA"] == native_reports.checkout()["base_sha"], "base")
    bindings = {f"delta-{side}-{cpu}": os.environ[f"{side}_{cpu}".upper()]
                for side in scan.SIDES for cpu in ARCHES}
    require(os.environ["CONTROL_SHA"] != os.environ["GITHUB_SHA"], "source")
    outcome = scan.main(root, output, bindings)
    with open(os.environ["GITHUB_OUTPUT"], "a") as stream:
        print("policy=" + outcome, file=stream)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as stream:
        print(f"Comparison succeeded. Policy **{outcome}**. Automation unevaluated. merge_authorized=false", file=stream)


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
