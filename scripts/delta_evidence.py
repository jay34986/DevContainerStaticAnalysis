"""Protected runner interfaces and offline checks. Never import a passing gate."""

from datetime import timedelta
import hashlib
from io import BytesIO
import json
from pathlib import Path
import re
import stat
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from . import integrated, delta_scan as scan, merge_evidence as ev, trusted_ci as ci, vulnerability_delta as delta
from .dependabot_triage import require, sha, timestamp
from .jev_evidence import digest, encode, open_signed, seal, unique

WORKFLOW = ci.PATH
WORKFLOW_ID = ci.WORKFLOW_ID
ROLE = "vulnerability-archive"
LIMIT = 256 * 1024 * 1024
JOBS = {"delta-" + logical.replace("_", "-"): name for name, logical in ci.NATIVE.items()}
JOBS["comparison"] = "compare"
FILES = {"sbom.json"} | {"evidence/" + name for name in (
    "metadata.json", "source.json", "input.sha256", "native.json", "syft.txt", "syft.yaml", "inventory.json")}
OUTPUT = {"delta.json"} | {name + "/" + file for name in JOBS if name.startswith("delta-")
                           for file in ("sbom.json", "grype.json", "grype.sarif", "warnings.txt")}


def unpack(data, root, expected):
    require(type(data) is bytes and 0 < len(data) <= LIMIT, "archive size")
    with ZipFile(BytesIO(data)) as archive:
        members = archive.infolist()
        require(len(members) == len(expected) and {m.orig_filename for m in members} == expected
                and sum(m.file_size for m in members) <= LIMIT, "inventory")
        for m in members:
            mode = m.external_attr >> 16
            require(m.filename == m.orig_filename and stat.S_IFMT(mode) in (0, stat.S_IFREG)
                    and not mode & 0o111 and not m.flag_bits & 1, "member")
            path = root / m.filename
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as stream:
                stream.write(archive.read(m))
            if path.suffix in (".json", ".sarif"):
                json.loads(path.read_bytes(), object_pairs_hook=unique)


def rules(config):
    return dict(version=delta.POLICY_VERSION, comparison=digest({p: scan.sha256(Path("scripts", p + ".py")) for p in
                ("integrated", "delta_scan", "vulnerability_delta", "native_reports", "native_image", "compare_native", "delta_evidence")}),
                exceptions=digest(config), exception_version=config["version"],
                workflow=scan.sha256(Path(WORKFLOW)), codeql=scan.sha256(Path(ci.CODEQL_PATH)),
                build=scan.sha256(Path(".github/workflows/NativeInputs.yml")))


def artifact_name(key, info):
    suffix = f'{info["run_id"]}-{info["attempt"]}'
    return f"comparison-{suffix}" if key == "comparison" else f"native-{suffix}-{key}"


def producer(meta, info):
    return next(job for key, job in JOBS.items() if artifact_name(key, info) == meta["name"])


def inventory(gh, target, now):
    run = ci.latest(ci.run_inventory(gh, target), target)
    rid, attempt = ci.positive(run["id"]), ci.positive(run["run_attempt"])
    start, end = timestamp(run["run_started_at"]), timestamp(run["updated_at"])
    require(now - timedelta(hours=24) < start <= end <= now, "run age")
    page = gh.get(f"actions/runs/{rid}/attempts/{attempt}/jobs?per_page=100")
    jobs = {j["name"]: j for j in page["jobs"]}
    require(set(jobs) >= set(JOBS.values()) and len(jobs) == len(page["jobs"]) == page["total_count"]
            and len({ci.positive(j["id"]) for j in jobs.values()}) == len(jobs), "jobs")
    info = dict(run_id=rid, attempt=attempt, run_number=run["run_number"], checkout_sha=target["merge_sha"],
                started_at=run["run_started_at"], run_head_sha=target["head_sha"],
                jobs={k: j["id"] for k, j in jobs.items()}, last_job_completed_at=run["updated_at"])
    items = gh.get(f"actions/runs/{rid}/artifacts?per_page=100")
    require(len(items["artifacts"]) == items["total_count"] and len(items["artifacts"]) ==
            len({ci.positive(a["id"]) for a in items["artifacts"]}), "partial artifacts")
    archives = {}
    for name, key in JOBS.items():
        j = jobs[key]
        require(j["run_id"] == rid and j["run_attempt"] == attempt and j["head_sha"] == target["head_sha"]
                and j["status"] == "completed" and j["conclusion"] == "success", "producer")
        meta = ci.artifact_metadata(items["artifacts"], info, now, name=artifact_name(name, info))
        require(start <= timestamp(j["started_at"]) <= timestamp(meta["created_at"]) <= timestamp(j["completed_at"]) <= end,
                "producer window")
        archives[name] = meta
    return info, archives


def binding(target, trees, config, info, meta):
    """Issuer supplies these fields from its private runner/upload channel."""
    name = meta["name"]
    return dict(target=target, trees=trees, rules=rules(config), workflow_id=WORKFLOW_ID,
                ref=f'refs/pull/{target["number"]}/merge', run_number=info["run_number"],
                run_id=info["run_id"], attempt=info["attempt"], job_id=info["jobs"][producer(meta, info)],
                merge_sha=target["merge_sha"], name=name, id=meta["id"], digest=meta["digest"])


def issue(observation, data, private_key, issued_at):
    """Only inside an isolated issuer. Never sign REST metadata or PR-provided observations alone."""
    require(observation["digest"] == "sha256:" + hashlib.sha256(data).hexdigest(), "upload bytes")
    return seal(ROLE, dict(observation, issued_at=issued_at.isoformat()), private_key)


def authenticate(raw, key, expected, meta, data, info, now):
    require(re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]{68}", key), "issuer")
    body = open_signed(raw, ROLE, key)
    issued = timestamp(body.pop("issued_at"))
    require(timestamp(meta["created_at"]) <= issued <= now < timestamp(meta["expires_at"])
            and encode(body) == encode(expected), "receipt")
    ci.match_archive(meta, body, data, info, job=producer(meta, info))
    return dict(issuer=digest(key), issued_at=issued.isoformat(), receipt_sha256=hashlib.sha256(raw).hexdigest())


def checkout(target, info, tree, side):
    commit = target[side + "_sha"]
    return dict(repository=target["repository"], repository_id=str(target["repository_id"]),
                head_sha=target["head_sha"], base_sha=target["base_sha"], pr=target["number"],
                run_id=str(info["run_id"]), attempt=str(info["attempt"]), checkout_sha=commit,
                merge_sha=commit, tree=tree)


def replay(root, target, trees, info, config, now, approval_key):
    result = root / "comparison"
    doc = json.loads((result / "delta.json").read_bytes(), object_pairs_hook=unique)
    source = scan.git_dockerfile(target["base_sha"])
    context = dict(control_sha=target["base_sha"], workflow="PRValidation", diagnostic=True)
    require(encode(doc["identity"]) == encode(target) and encode(doc["rules"]) == encode(context)
            and scan.DOCKERFILE.read_bytes() == source[1] and not scan.DOCKERFILE.is_symlink(), "evaluation context")
    reports, db = doc["reports"], doc["db"]
    scan.conditions(reports)
    require(doc["bindings"].keys() == reports.keys(), "native bindings")
    status, distribution = db["status"], db["distribution"]
    require(status["valid"] is True and status["built"] == distribution["built"]
            and status["schemaVersion"] == distribution["schemaVersion"] and distribution["status"] == "active"
            and re.fullmatch("sha256:[a-f0-9]{64}", distribution["checksum"])
            and re.fullmatch("[a-f0-9]{64}", db["expanded"])
            and timedelta() <= now - timestamp(status["built"]) < timedelta(hours=48), "database")
    changes = []
    for cpu in delta.CPUS:
        pair = []
        for side in scan.SIDES:
            name = f"delta-{side}-{cpu}"
            report, folder, output = reports[name], root / name, result / name
            subject = checkout(target, info, trees[side], side)
            conditions = integrated.validate(folder, cpu, subject, source, side, doc["bindings"][name])
            native = integrated.load(folder / "evidence/native.json")
            if side == "merge":
                require(report["test_origin"] == native["test_origin"] == "control",
                        "untrusted tests")
            metadata = json.loads((folder / "evidence/metadata.json").read_bytes())
            require(report["subject"] == subject and report["dockerfile"] == scan.docker_identity(source)
                    and report["hashes"] == metadata["hashes"]
                    and report["settings"] == conditions and all(report[k] == native[k] for k in
                    ("image", "observed", "resolved")), "native report")
            hashes = {p.name: scan.sha256(p) for p in output.iterdir()}
            require(hashes == report["rescan"]["hashes"] and hashes["sbom.json"] == report["hashes"]["sbom.json"], "rescan")
            bom, grype, sarif = [json.loads((output / p).read_bytes()) for p in ("sbom.json", "grype.json", "grype.sarif")]
            settings = scan.native_reports.verify_scan(grype, status, bom["metadata"]["component"],
                                                       {c["bom-ref"]: c for c in bom["components"]})
            require(digest(settings) == report["rescan"]["config"] and not grype.get("ignoredMatches"), "config")
            scan.native_reports.verify_sarif(sarif, grype["matches"])
            pair.append(grype["matches"])
        changes.extend(delta.compare(*pair, cpu))
    computed = delta.diagnostic(changes, config, config)
    require(doc["exceptions"] == digest(config) and doc["status"] == "unknown" and doc["authenticity"] == "unverified"
            and all(encode(doc[k]) == encode(v) for k, v in computed.items()), "decision")
    # Never compare an approval-adjusted result against an unprivileged producer.
    evaluated = delta.evaluate(changes, config, config, now, approval_key)
    return dict(doc, **evaluated, diagnostic=computed)


def verify(gh, row, develop, download, receipts, key, approval_key=None, clock=ev.policy.utcnow):
    """Read-only protected adapter. Caller provides bounded artifact transport and pinned keys."""
    require(key is not None and key != approval_key and receipts is not None, "candidate/key separation")
    return _collect(gh, row, develop, download, clock, receipts, key, approval_key)


def _collect(gh, row, develop, download, clock, receipts=None, key=None, approval_key=None):
    """Shared replay. Without receipts only GitHub archive integrity is asserted."""
    start = clock()
    require(row["candidate_status"] == "candidate", "candidate")
    target = ev.subject(row, develop, ev.current(gh, row, develop))
    paths = {f["filename"] for f in row["triage"]["files"]}
    normal = ci.inspect(gh, target, paths, start)
    trees = dict(base=sha(gh.get(f"git/commits/{develop}")["tree"]["sha"]), merge=normal["tree_sha"])
    config = ev.policy.read_json(delta.CONFIG)
    info, archives = inventory(gh, target, start)
    require(all(normal[k] == info[k] for k in ("run_id", "attempt", "run_number", "jobs", "checkout_sha")),
            "mixed_ci")
    if receipts is not None:
        require(set(receipts) == set(JOBS), "receipt inventory")
    else:
        require(config["exceptions"] == [], "exceptions unsupported")
    proofs = {}
    with TemporaryDirectory() as temp:
        root = Path(temp)
        for name, meta in archives.items():
            data = download(meta["id"], LIMIT)
            if receipts is None:
                require(meta["digest"] == "sha256:" + hashlib.sha256(data).hexdigest(), "archive digest")
            else:
                expected = binding(target, trees, config, info, meta)
                proofs[name] = authenticate(receipts[name], key, expected, meta, data, info, clock())
            files = FILES | {"evidence/test-image"} if name.startswith("delta-merge-") else FILES
            unpack(data, root / name, OUTPUT if name == "comparison" else files)
        doc = replay(root, target, trees, info, config, clock(), approval_key)
    require(inventory(gh, target, clock()) == (info, archives) and ci.inspect(gh, target, paths, clock()) == normal
            and ev.current(gh, row, develop) == target["merge_sha"], "changed")
    verified = clock()
    expiry = min(start + timedelta(seconds=600), timestamp(doc["db"]["status"]["built"]) + timedelta(hours=48),
                 *(timestamp(r["started_at"]) + timedelta(hours=24) for r in (info, normal["codeql"])),
                 *(timestamp(a["expires_at"]) for a in archives.values()),
                 *(timestamp(item["body"]["expires_at"]) for item in config["exceptions"]))
    record = dict(target, kind="vulnerability_delta", status="unknown", acquisition="collected", structure="valid",
                  authenticity="unverified", freshness="current", source="github_rest", method="read_only",
                  verifier="scripts.merge_evidence", acquired_at=start.isoformat(), verified_at=verified.isoformat(),
                  expires_at=expiry.isoformat(), reasons=[doc["outcome"]], uncertainty=["runtime_unattested"],
                  details=dict(report=doc, rules=rules(config), trees=trees, ci=normal, run=info, artifacts=archives,
                               archive_observation=dict(acquisition="collected", structure="valid", authenticity="unverified",
                                                        freshness="current", status="unknown", signatures=proofs)),
                  merge_authorized=False)
    ev.validate_record(record, target, record["kind"], verified)
    return record


def observe(gh, row, develop, download, receipts, key, approval_key=None):
    """Attach a fresh diagnostic to the existing six-gate decision, including on errors."""
    from zipfile import BadZipFile

    row["merge_authorized"] = False
    state = ev.diagnostic()
    state["uncertainty"].append("incomplete_or_unauthenticated_delta")
    row["gates"]["vulnerability_delta"] = state
    try:
        record = verify(gh, row, develop, download, receipts, key, approval_key)
    except (*ev.ERRORS, BadZipFile, OSError, ValueError) as error:
        ev.failure(state, error)
    else:
        row["gates"]["vulnerability_delta"] = record


def transport(token):
    """Build a bounded REST transport. Never forward the token to blob storage."""
    from urllib.error import HTTPError
    from urllib.parse import urlsplit
    from urllib.request import HTTPRedirectHandler, Request, build_opener
    from .jev_review import AcquisitionError

    class ManualRedirect(HTTPRedirectHandler):
        def redirect_request(self, *args):
            # Let urllib surface HTTPError so only the first 302 can be inspected.
            return None

    def download(artifact_id, limit):
        opener = build_opener(ManualRedirect)
        url = f"{ci.API}/actions/artifacts/{ci.positive(artifact_id)}/zip"
        request = Request(url, headers={"Authorization": f"Bearer {token}"})
        try:
            try:
                response = opener.open(request, timeout=30)
            except HTTPError as error:
                with error:
                    if error.code != 302:
                        raise AcquisitionError("artifact request failed") from None
                    location = error.headers["Location"]
                parsed = urlsplit(location)
                require(parsed.hostname and parsed.scheme == "https" and parsed.netloc == parsed.hostname and
                        parsed.hostname.endswith((".blob.core.windows.net", ".actions.githubusercontent.com")), "redirect")
                response = opener.open(Request(location), timeout=60)
            with response:
                data = response.read(limit + 1)
                require(response.status == 200 and 0 < len(data) <= limit, "download")
                return data
        except OSError:
            raise AcquisitionError("artifact download failed") from None

    return download
