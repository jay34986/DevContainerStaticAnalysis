"""Unprivileged diagnostic runner. Re-scan validated SBOMs in a fresh directory."""

from collections import Counter
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from . import compare_native, native_reports, vulnerability_delta as delta
from .native_image import DOCKERFILE, build_input, docker_identity, git_dockerfile, require, run, save
from .jev_evidence import digest, unique
from .dependabot_triage import timestamp

ROOT = "https://grype.anchore.io/databases/v6/"
FROM = re.compile(rb"^FROM public[.]ecr[.]aws/amazonlinux/amazonlinux:"
                  rb"(2023[.](?:0|[1-9][0-9]*)[.]20[0-9]{6}[.](?:0|[1-9][0-9]*)-minimal)"
                  rb"( AS builder)?$", re.M)
SIDES = ("base", "merge")


def now():
    return datetime.now(timezone.utc)


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def database(work, env):
    start = monotonic()
    metadata, = json.loads(subprocess.check_output(["grype", "db", "list", "-o", "json"],
                                                   cwd=work, env=env, timeout=60), object_pairs_hook=unique)
    name = metadata["path"]
    require(metadata["status"] == "active" and re.fullmatch(r"vulnerability-db_[\w.:-]+\.tar\.zst", name)
            and re.fullmatch(r"sha256:[a-f0-9]{64}", metadata["checksum"]), "distribution")
    archive = work / name
    subprocess.run(["curl", "--fail", "--silent", "--show-error", "--max-time", "300",
                    "--proto", "=https", "-L", ROOT + name, "-o", archive], check=True)
    fetched = monotonic()
    require("sha256:" + sha256(archive) == metadata["checksum"], "archive hash")
    verified = monotonic()
    subprocess.run(["grype", "db", "import", archive], cwd=work, env=env, check=True)
    status = json.loads(subprocess.check_output(["grype", "db", "status", "-o", "json"], env=env, cwd=work))
    db = work / "db/6/vulnerability.db"
    require(status["valid"] is True and status["path"] == str(db) and status["schemaVersion"] == metadata["schemaVersion"]
            and status["built"] == metadata["built"] and timedelta() <= now() - timestamp(status["built"]) < timedelta(hours=48),
            "invalid or stale DB")
    return dict(distribution=metadata, bytes=archive.stat().st_size, status=status, expanded=sha256(db),
                download=fetched-start, verify=verified-fetched, prepare=monotonic()-verified)


def unchanged(db):
    require(sha256(Path(db["status"]["path"])) == db["expanded"], "database changed")


def scan(folder, output, db, env, expected):
    start = monotonic()
    output.mkdir()
    sbom = output / "sbom.json"
    sbom.write_bytes((folder / "sbom.json").read_bytes())
    require(sha256(sbom) == expected, "input")
    unchanged(db)
    with (output / "warnings.txt").open("wb") as warnings:
        subprocess.run(["grype", "sbom:sbom.json", "-o", "table", "-o", "json=grype.json", "-o", "sarif=grype.sarif"],
                       check=True, env=env, cwd=output, stdout=subprocess.DEVNULL, stderr=warnings)
    unchanged(db)
    require(sha256(sbom) == expected, "input changed")
    bom, result, sarif = [json.loads((output / f).read_bytes(), object_pairs_hook=unique)
                          for f in ("sbom.json", "grype.json", "grype.sarif")]
    config = native_reports.verify_scan(result, db["status"], bom["metadata"]["component"],
                                        {c["bom-ref"]: c for c in bom["components"]})
    native_reports.verify_sarif(sarif, result["matches"])
    require(config["db"]["cache-dir"] == env["GRYPE_DB_CACHE_DIR"], "DB directory")
    require(not result.get("ignoredMatches"), "ignored matches")
    print(output.name, len(result["matches"]), "rescan", monotonic()-start, "config", digest(config),
          "warnings", (output / "warnings.txt").stat().st_size, flush=True)
    return result["matches"], dict(config=digest(config), seconds=monotonic()-start,
                                   hashes={p.name: sha256(p) for p in output.iterdir()})


def release(data):
    lines = list(FROM.finditer(data))
    require([m[2] for m in lines] == [b" AS builder", None]
            and len(re.findall(rb"^\s*FROM\b", data, re.I | re.M)) == 2, "Dockerfile stages")
    tag = lines[0][1]
    require(lines[1][1] == tag, "unsynchronized tags")
    _, series, date, revision = tag.removesuffix(b"-minimal").split(b".")
    return lines, (int(series), datetime.strptime(date.decode(), "%Y%m%d"), int(revision))


def check_update(before, after):
    (builder, runtime), old = release(before)
    lines, new = release(after)
    require(new > old and new[1] >= old[1], "release order")
    tag = lines[0][1]
    expected = (before[:builder.start(1)] + tag + before[builder.end(1):runtime.start(1)]
                + tag + before[runtime.end(1):])
    require(after == expected, "Dockerfile changed")


def inputs(root, bindings=None):
    if bindings is not None:
        require(set(bindings) == {p.name for p in root.iterdir()}, "artifact inventory")
    target = native_reports.checkout()
    base, head = run("git", "show", "-s", "--format=%P", "HEAD").split()
    require([base, head] == [target["base_sha"], target["head_sha"]], "parents")
    tree = run("git", "rev-parse", base + "^{tree}")
    sources = dict(base=git_dockerfile(base), merge=build_input(target["checkout_sha"]))
    docker_update = sources["base"] != sources["merge"]
    # Legacy formal diagnostics remain restricted to Stage 1A tag-only updates.
    # Integrated CI validates each side independently, without granting eligibility.
    if docker_update and bindings is None:
        paths = subprocess.check_output(["git", "diff", "--no-renames", "--name-only", "-z",
                                         base, target["checkout_sha"], "--"])
        require(paths == str(DOCKERFILE).encode() + b"\0", "mixed Dockerfile change")
        check_update(sources["base"][1], sources["merge"][1])
    reports = {}
    for cpu in delta.CPUS:
        for side in SIDES:
            key = f"delta-{side}-{cpu}"
            folder = root / key
            subject = dict(target, checkout_sha=base, merge_sha=base, tree=tree) if side == "base" else target
            if bindings is None:
                settings = compare_native.read(folder, cpu, subject, sources[side])[0][5:]
            else:
                from .integrated import validate
                settings = validate(folder, cpu, subject, source=sources[side], side=side, binding=bindings[key])
            meta, native = [json.loads((folder / "evidence" / name).read_bytes(), object_pairs_hook=unique)
                            for name in ("metadata.json", "native.json")]
            reports[key] = dict(subject=subject, dockerfile=docker_identity(sources[side]), hashes=meta["hashes"], image=native["image"],
                                resolved=native["resolved"], settings=settings, observed=native["observed"])
            if bindings is not None and side == "merge":
                reports[key]["test_origin"] = native["test_origin"]
    return reports, docker_update


def conditions(reports, *, docker_update=False):
    require(set(reports) == {f"delta-{s}-{c}" for s in SIDES for c in delta.CPUS}, "missing report")
    for side in SIDES:
        left, right = [reports[f"delta-{side}-{cpu}"] for cpu in delta.CPUS]
        require(left["observed"] == right["observed"], "cross-CPU index")
    for cpu in delta.CPUS:
        a, b = [reports[f"delta-{s}-{cpu}"] for s in SIDES]
        require(a["settings"] == b["settings"], "settings")
        if docker_update:
            # Stage numbers and aliases may change. Bind common literal FROMs by image reference.
            before, after = [{row["base"]: row for row in report["resolved"].values()} for report in (a, b)]
            for ref in before.keys() & after.keys():
                require(a["observed"][ref] == b["observed"][ref] and before[ref] == after[ref], "shared base drift")
        if not docker_update:
            require(a["resolved"] == b["resolved"] and a["observed"] == b["observed"], "base drift")
    require(len({r["rescan"]["config"] for r in reports.values()}) == 1, "config")


def main(root, output, bindings=None):
    reports, docker_update = inputs(root, bindings)
    output.mkdir()
    with TemporaryDirectory() as directory:
        work = Path(directory)
        env = dict(PATH="/usr/local/bin:/usr/bin:/bin", HOME=directory, GRYPE_DB_CACHE_DIR=str(work / "db"),
                   GRYPE_DB_AUTO_UPDATE="false", GRYPE_CHECK_FOR_APP_UPDATE="false")
        db = database(work, env)
        print(db, flush=True)
        matches = {}
        for name, report in reports.items():
            matches[name], report["rescan"] = scan(root / name, output / name, db, env, report["hashes"]["sbom.json"])
        conditions(reports, docker_update=docker_update)
        start = monotonic()
        changes = []
        for cpu in delta.CPUS:
            a, b = [matches[f"delta-{side}-{cpu}"] for side in SIDES]
            control = delta.compare(a, a, cpu)
            require(all(row["change"] == "remaining" for row in control), "ambiguous control")
            rows = delta.compare(a, b, cpu)
            print(cpu, len(control), Counter(row["change"] for row in rows))
            changes.extend(rows)
        base = reports["delta-base-amd64"]["subject"]["base_sha"]
        # Before adoption there is no configuration on develop. No exception can be applied.
        files = run("git", "ls-tree", base, str(delta.CONFIG))
        config = json.loads(run("git", "show", base + ":" + str(delta.CONFIG)), object_pairs_hook=unique) if files else {
            "version": 1, "exceptions": []}
        result = delta.diagnostic(changes, config, json.loads(delta.CONFIG.read_bytes(), object_pairs_hook=unique))
        unchanged(db)
        if bindings is not None:
            from .integrated import fresh
            fresh(db)
        print(result["outcome"], "authenticity unverified", "comparison", monotonic()-start)
        for name, report in reports.items():
            print(name, report["subject"]["tree"], report["image"], report["hashes"]["sbom.json"])
        from .delta_evidence import rules
        from .merge_evidence import subject
        target = reports["delta-merge-amd64"]["subject"]
        row = dict(number=target["pr"], triage=dict(pr={k: dict(sha=target[k + "_sha"]) for k in ("head", "base")}))
        identity = subject(row, base, target["merge_sha"])
        require(target["repository"] == identity["repository"] and target["repository_id"] == str(identity["repository_id"]),
                "repository")
        if bindings is None:
            context = rules(config)
        else:
            context = dict(control_sha=base, workflow="PRValidation", diagnostic=True)
        save(output / "delta.json", dict(result, identity=identity, rules=context,
                                         reports=reports, bindings=bindings, db=db, comparison_seconds=monotonic()-start,
                                         status="unknown", authenticity="unverified", exceptions=digest(config)))
        return result["outcome"]


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
