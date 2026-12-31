"""Compare two diagnostic archives from the same run and DB."""

from collections import Counter
import hashlib
import json
import re
from pathlib import Path
import sys
from urllib.parse import parse_qs, urlsplit

from .native_image import build_input
from .native_reports import checkout, verify_native, verify_sarif, verify_sbom, verify_scan


def attributes(rows):
    return {(r["severity"], r["fix"].get("state"), tuple(sorted(r["fix"].get("versions") or []))) for r in rows}


def differences(left, right):
    """Keep path multiplicity and exact spelling. Direction is amd64 to arm64."""
    changes = {}
    if len(left) != len(right):
        changes["matches"] = [len(left), len(right)]
    paths = [Counter(loc["path"] for row in rows for loc in row["locations"]) for rows in (left, right)]
    if paths[0] != paths[1]:
        removed, added = paths[0] - paths[1], paths[1] - paths[0]
        kind = "changed" if removed and added else "added" if added else "removed"
        changes["locations"] = dict(kind=kind, removed=removed, added=added,
                                    abi_candidates=sorted(p for p in removed.keys() | added.keys()
                                                          if re.search("x86_64|aarch64|amd64|arm64", p)))
    for name in ("aliases", "origins"):
        a, b = [{value for row in rows for value in row[name]} for rows in (left, right)]
        if a != b:
            changes[name] = dict(removed=sorted(a - b), added=sorted(b - a))
    return changes


def origins(artifact):
    """Keep explicit upstream metadata and embedding paths, without merging ABI names."""
    values = set(parse_qs(urlsplit(artifact["purl"]).query).get("upstream", []))
    for upstream in artifact.get("upstreams") or []:
        values.add(json.dumps(upstream, sort_keys=True))
    for loc in artifact["locations"]:
        path = loc["path"]
        if "/node_modules/" in path:
            values.add(path.rsplit("/node_modules/", 1)[0])
        elif "/site-packages/" in path:
            values.add(path.split("/site-packages/")[0])
        elif artifact["type"] in ("go-module", "rust-crate"):
            values.add(path)
    return sorted(values)


def read(folder, arch, subject, dockerfile, *, benchmark=True):
    evidence = folder / "evidence"
    meta = json.loads((evidence / "metadata.json").read_text())
    if meta["arch"] != arch or any(meta[key] != value for key, value in subject.items()):
        raise ValueError("wrong subject")
    for name in ("evidence/source.json", "evidence/input.sha256", "sbom.json", "grype.json", "grype.sarif",
                 "evidence/native.json", "evidence/db.json",
                 "evidence/db.sha256", "evidence/syft.txt", "evidence/grype.txt", "evidence/table.txt",
                 "evidence/syft.yaml", "evidence/grype.yaml", "evidence/warm.log", "evidence/inventory.json", "evidence/acquired.txt"):
        if not benchmark and name == "evidence/warm.log":
            continue
        data = (folder / name).read_bytes()
        if not data or hashlib.sha256(data).hexdigest() != meta["hashes"][name]:
            raise ValueError(name)
    native = json.loads((evidence / "native.json").read_text())
    verify_native(native, arch, dockerfile)
    if (evidence / "input.sha256").read_text().split() != [meta["hashes"]["sbom.json"], "sbom.json"]:
        raise ValueError("wrong SBOM hash")
    db = (evidence / "db.sha256").read_text().split()[0]
    if not re.fullmatch("[0-9a-f]{64}", db):
        raise ValueError("DB digest")
    for tool, version in (("syft", "1.44.0"), ("grype", "0.112.0")):
        if not re.search(r"(?m)^Version:\s+v?" + re.escape(version) + r"\s*$", (evidence / (tool + ".txt")).read_text()):
            raise ValueError(tool)
    # Grype hydrates SQLite indexes locally. Compare the Grype-reported download
    # checksum across runners, but check local bytes before/after each scan.
    status = json.loads((evidence / "db.json").read_text())
    source = status["from"]
    if (status["valid"] is not True or not status["built"] or not status["schemaVersion"]
            or not re.fullmatch(r"https://grype[.]anchore[.]io/databases/v6/[\w.:-]+[?]checksum=sha256%3A[0-9a-f]{64}", source)):
        raise ValueError("missing Grype archive identity")
    identity = json.loads((evidence / "source.json").read_text())
    bom = json.loads((folder / "sbom.json").read_text())
    refs = verify_sbom(bom, identity, native)
    scan = json.loads((folder / "grype.json").read_text())
    config = verify_scan(scan, status, bom["metadata"]["component"], refs)
    matches = scan["matches"]
    verify_sarif(json.loads((folder / "grype.sarif").read_text()), matches)
    conditions = [source, status["built"], status["schemaVersion"], native["observed"], meta["tree"],
                  hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest(),
                  meta["hashes"]["evidence/syft.yaml"], meta["hashes"]["evidence/grype.yaml"]]
    components = bom["components"]
    findings = {}
    counts = Counter()
    packages_by_type = Counter(c.get("purl", "unknown").split("/")[0] for c in components)
    for match in matches:
        v, a = match["vulnerability"], match["artifact"]
        key = "|".join((v["id"], a["type"], a["name"], a["version"]))
        fix = v.get("fix", {})
        counts[v["severity"]] += 1
        counts[fix.get("state", "unknown")] += 1
        findings.setdefault(key, []).append(dict(severity=v["severity"], fix=fix, locations=a["locations"], origins=origins(a),
                                                 aliases=[i["id"] for i in match.get("relatedVulnerabilities", [])]))
    locations = [(key, loc["path"]) for key, rows in findings.items() for row in rows for loc in row["locations"]]
    summary = dict(location_occurrences=len(locations), key_paths=len(set(locations)),
                   paths=len({path for _, path in locations}), components=len(components),
                   by_type=packages_by_type, raw=len(matches),
                   unique=len({m["vulnerability"]["id"] for m in matches}),
                   pairs=len(findings), counts=counts, size=native["size"], warm=native["warm_seconds"] if benchmark else None)
    packages = {"|".join((c.get("type", ""), c.get("group", ""), c["name"], c.get("version", ""))) for c in components}
    inventory = json.loads((evidence / "inventory.json").read_text())
    installed = {json.dumps([path, pkg]) for path, pkg in inventory.items()}
    return conditions, summary, findings, packages, {rpm.rsplit(" ", 1)[0] for rpm in native["rpms"]}, installed


def compare(root):
    subject = checkout()
    source = build_input(subject["checkout_sha"])
    left, right = [read(root / ("devcontainer-security-" + a), a, subject, source) for a in ("amd64", "arm64")]
    if left[0] != right[0]:
        raise ValueError("different DB, base, source or configuration")
    result = dict(conditions=left[0], amd64=left[1], arm64=right[1])
    for i, key in enumerate(("findings", "components", "rpms", "installed"), 2):
        a, b = set(left[i]), set(right[i])
        result[key] = dict(common=sorted(a & b), amd64=sorted(a - b), arm64=sorted(b - a))
    result["differences"] = {key: diff for key in result["findings"]["common"]
                             if (diff := differences(left[2][key], right[2][key]))}
    print("differences", len(result["differences"]), file=sys.stderr)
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
