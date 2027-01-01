"""Check the subset emitted by the pinned scanners. This is not authentication."""

from collections import Counter
import json
import os
from pathlib import Path
import re

from .native_image import TAG, docker_identity, external_stages, pinned_subject, require, resolved_bases, run


def checkout():
    env = os.environ
    sha = run("git", "rev-parse", "HEAD")
    if env.get("PINNED_TARGET"):
        subject = pinned_subject(env, "merge")
        require(sha == subject["checkout_sha"] and run("git", "rev-parse", "HEAD^{tree}") == subject["tree"], "source")
        return dict(subject, repository=env["GITHUB_REPOSITORY"], repository_id=env["GITHUB_REPOSITORY_ID"],
                    run_id=env["GITHUB_RUN_ID"], attempt=env["GITHUB_RUN_ATTEMPT"])
    require(sha == env["GITHUB_SHA"], "checkout SHA")
    pr = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_text()).get("pull_request", {})
    return dict(repository=env["GITHUB_REPOSITORY"], repository_id=env["GITHUB_REPOSITORY_ID"],
                checkout_sha=sha, tree=run("git", "rev-parse", "HEAD^{tree}"),
                pr=pr.get("number"), head_sha=pr["head"]["sha"] if pr else sha,
                base_sha=pr["base"]["sha"] if pr else None, merge_sha=sha if pr else None,
                run_id=env["GITHUB_RUN_ID"], attempt=env["GITHUB_RUN_ATTEMPT"])


def verify_native(native, arch, source):
    require(native["dockerfile"] == docker_identity(source), "Dockerfile identity")
    stages = external_stages(source[1].decode())
    require(native["arch"] == arch and native["platform"] == "linux/" + arch
            and native["stages"] == stages, "native subject")
    require(native["resolved"] == resolved_bases(arch, stages, native["observed"], native["materials"]),
            "base resolution")


def verify_sbom(bom, source, native):
    require(bom["bomFormat"] == "CycloneDX" and bom["specVersion"] == "1.6" and bom["version"] == 1
            and isinstance(bom["components"], list) and bom["components"], "CycloneDX")
    meta = bom["metadata"]
    require(any(t["name"] == "syft" and t["version"] == "1.44.0" for t in meta["tools"]["components"]), "Syft")
    image = source["metadata"]
    target = meta["component"]
    require(source["type"] == "image" and image["imageID"] == native["image"]
            and re.fullmatch(r"sha256:[a-f0-9]{64}", native["image"])
            and image["os"] + "/" + image["architecture"] == native["platform"], "Syft image")
    require(target["type"] == "container" and re.fullmatch("[a-f0-9]{16}", target["bom-ref"])
            and re.fullmatch("[a-f0-9]{64}", source["id"])
            and target["name"] == source["name"] and target["version"] == source["version"]
            and source["name"] == TAG.split(":")[0] and source["version"] == native["image"], "CycloneDX source")
    components = {}
    for item in bom["components"]:
        ref = item["bom-ref"]
        require(ref and ref not in components and item["name"] and item["type"], "component")
        components[ref] = item
    return components


def verify_scan(scan, status, component_source, components):
    descriptor = scan["descriptor"]
    require(descriptor["name"] == "grype" and descriptor["version"] == "0.112.0", "Grype")
    require(descriptor["db"]["status"] == status, "Grype DB")
    config = descriptor["configuration"]
    require(config["db"]["auto-update"] is False and config["db"]["validate-by-hash-on-start"] is True
            and config["search"]["scope"] == "squashed" and config["exclude"] == []
            and config["only-fixed"] is False and config["only-notfixed"] is False
            and config["output"] == ["table", "json=grype.json", "sarif=grype.sarif"], "Grype settings")
    # Grype maps the CycloneDX reference and version to imageID and manifestDigest.
    target = scan["source"]["target"]
    require(scan["source"]["type"] == "image" and target["imageID"] == component_source["bom-ref"]
            and target["userInput"] == component_source["name"]
            and target["manifestDigest"] == component_source["version"], "Grype input")
    require(isinstance(scan["matches"], list), "Grype matches")
    for match in scan["matches"]:
        v, a = match["vulnerability"], match["artifact"]
        component = components[a["id"]]
        require(v["id"] and v["severity"] and a["type"] and a["name"] == component["name"]
                and a["version"] == component.get("version", "") and a["purl"] == component["purl"] and isinstance(a["locations"], list)
                and all(loc["path"] for loc in a["locations"]), "Grype artifact")
    return config


def verify_sarif(sarif, matches):
    require(sarif["version"] == "2.1.0" and isinstance(sarif["runs"], list) and len(sarif["runs"]) == 1, "SARIF")
    report = sarif["runs"][0]
    driver = report["tool"]["driver"]
    require(driver["name"] == "grype" and driver["version"] == "0.112.0"
            and isinstance(report["results"], list), "SARIF driver")
    expected = Counter()
    for match in matches:
        v, a = match["vulnerability"], match["artifact"]
        level = {"High": "error", "Critical": "error", "Medium": "warning"}.get(v["severity"], "note")
        path = a["locations"][0]["path"] if a["locations"] else None
        expected[v["id"] + "-" + a["name"], level, path] += 1
    seen = Counter()
    for result in report["results"]:
        require(result["message"]["text"], "SARIF message")
        locations = result.get("locations", [])
        path = locations[0]["logicalLocations"][0]["name"] if locations else None
        seen[result["ruleId"], result["level"], path] += 1
    require(seen == expected and {r["id"] for r in driver.get("rules", [])} == {key[0] for key in seen},
            "SARIF findings")
