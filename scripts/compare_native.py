"""Compare two diagnostic archives from the same run and DB."""

from collections import Counter
import hashlib
import json
import os
import re
from pathlib import Path
import sys


def read(folder, arch):
    evidence = folder / "evidence"
    meta = json.loads((evidence / "metadata.json").read_text())
    if (meta["arch"], meta["checkout_sha"], meta["run_id"], meta["attempt"]) != (
            arch, os.environ["GITHUB_SHA"], os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"]):
        raise ValueError("wrong subject")
    for name in ("sbom.json", "grype.json", "grype.sarif", "evidence/native.json", "evidence/db.json",
                 "evidence/db.sha256", "evidence/syft.txt", "evidence/grype.txt", "evidence/table.txt",
                 "evidence/syft.yaml", "evidence/grype.yaml", "evidence/warm.log", "evidence/inventory.json", "evidence/acquired.txt"):
        data = (folder / name).read_bytes()
        if not data or hashlib.sha256(data).hexdigest() != meta["hashes"][name]:
            raise ValueError(name)
    native = json.loads((evidence / "native.json").read_text())
    if native["platform"] != "linux/" + arch:
        raise ValueError("wrong platform")
    db = (evidence / "db.sha256").read_text().split()[0]
    if not re.fullmatch("[0-9a-f]{64}", db):
        raise ValueError("DB digest")
    for tool, version in (("syft", "1.44.0"), ("grype", "0.112.0")):
        if not re.search(r"(?m)^Version:\s+v?" + re.escape(version) + r"\s*$", (evidence / (tool + ".txt")).read_text()):
            raise ValueError(tool)
    # Grype hydrates SQLite indexes locally. Compare the authenticated download
    # checksum across runners, but check local bytes before/after each scan.
    status = json.loads((evidence / "db.json").read_text())
    source = status["from"]
    if (status["valid"] is not True or not status["built"] or not status["schemaVersion"]
            or not re.fullmatch(r"https://grype[.]anchore[.]io/databases/v6/[\w.:-]+[?]checksum=sha256%3A[0-9a-f]{64}", source)):
        raise ValueError("missing Grype archive identity")
    conditions = [source, status["built"], status["schemaVersion"], native["index"], meta["tree"], *(meta["hashes"]["evidence/" + f] for f in ("syft.yaml", "grype.yaml"))]
    components = json.loads((folder / "sbom.json").read_text())["components"]
    matches = json.loads((folder / "grype.json").read_text())["matches"]
    findings = {}
    counts = Counter()
    packages_by_type = Counter(c.get("purl", "unknown").split("/")[0] for c in components)
    for match in matches:
        v, a = match["vulnerability"], match["artifact"]
        key = "|".join((v["id"], a["type"], a["name"], a["version"]))
        fix = v.get("fix", {})
        counts[v["severity"]] += 1
        counts[fix.get("state", "unknown")] += 1
        findings.setdefault(key, []).append(dict(severity=v["severity"], fix=fix, locations=a["locations"],
                                                 aliases=[i["id"] for i in match.get("relatedVulnerabilities", [])]))
    summary = dict(components=len(components), by_type=packages_by_type, raw=len(matches), unique=len({m["vulnerability"]["id"] for m in matches}),
                   pairs=len(findings), counts=counts, size=native["size"], warm=native["warm_seconds"])
    packages = {"|".join((c.get("type", ""), c.get("group", ""), c["name"], c.get("version", ""))) for c in components}
    inventory = json.loads((evidence / "inventory.json").read_text())
    installed = {json.dumps([path, pkg]) for path, pkg in inventory.items()}
    return conditions, summary, findings, packages, {rpm.rsplit(" ", 1)[0] for rpm in native["rpms"]}, installed


def compare(root):
    left, right = [read(root / ("devcontainer-security-" + a), a) for a in ("amd64", "arm64")]
    if left[0] != right[0]:
        raise ValueError("different DB, base, source or configuration")
    result = dict(conditions=left[0], amd64=left[1], arm64=right[1])
    for i, key in enumerate(("findings", "components", "rpms", "installed"), 2):
        a, b = set(left[i]), set(right[i])
        result[key] = dict(common=sorted(a & b), amd64=sorted(a - b), arm64=sorted(b - a))
    def attributes(rows):
        return sorted({(r["severity"], r["fix"].get("state"), tuple(r["fix"].get("versions", []))) for r in rows})

    result["changed"] = [k for k in result["findings"]["common"] if attributes(left[2][k]) != attributes(right[2][k])]
    result["details"] = [left[2], right[2]]
    print(json.dumps({k: v for k, v in result.items() if k in ("amd64", "arm64")}), file=sys.stderr)
    for key in ("conditions", "changed", "components", "rpms", "findings", "installed"):
        value = result[key]
        if isinstance(value, dict):
            value = dict(value, common=len(value["common"]))
        print(key, json.dumps(value)[:4000], file=sys.stderr)
    for k, rows in left[2].items():
        if rows[0]["severity"] == "Critical":
            print(k, rows[0]["fix"], file=sys.stderr)
    return result


if __name__ == "__main__":
    print(json.dumps(compare(Path(sys.argv[1])), indent=2))
