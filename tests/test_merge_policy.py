"""Exercise policy with real #203 classification and offline GitHub responses."""

import json
import urllib.parse
from unittest.mock import patch

import pytest
import test_dependabot_triage as fixtures
from scripts import merge_policy as mp

t = mp.triage
NOW = t.timestamp("2026-12-11T00:01:00Z")
PRESET = "@secretlint/secretlint-rule-preset-recommend"
GATES = {"trusted_ci", "approval", "vulnerability_delta", "revalidation", "execution_safety"}


@pytest.fixture(autouse=True)
def repository(monkeypatch):
    monkeypatch.setattr(fixtures, "REPO", t.REPOSITORY)
    monkeypatch.setattr(mp, "utcnow", lambda: NOW)


def snapshot(*rows):
    data = fixtures.snapshot(*rows)
    data["acquisition"]["source"] = "github_rest"
    return data


def run(data):
    with patch.object(t, "collect", return_value=data):
        result = mp.collect()
    assert result["merge_authorized"] is False
    for item in result["prs"]:
        assert item["merge_authorized"] is False
        assert set(item["gates"]) == GATES | {"candidate_policy"}
        assert all(item["gates"][g]["status"] == "not_implemented" for g in GATES)
    return result


def decision(row):
    return run(snapshot(row))["prs"][0]


def manifest(old, new, current=None, path=fixtures.NPM):
    return fixtures.evidence(1, path, old, new, old if current is None else current)


def group(**versions):
    return manifest(fixtures.package(**dict.fromkeys(versions, "1.0.0")), fixtures.package(**versions))


@pytest.mark.parametrize("row", [
    lambda: fixtures.npm(1, after="1.0.10"),
    lambda: group(secretlint="1.0.1", **{PRESET: "1.0.1"}),
    lambda: manifest("cfn-lint==1.0.0\nyamllint==1.1.2\n", "cfn-lint==1.0.2\nyamllint==1.1.3\n",
                     path=fixtures.PIP),
])
def test_candidate(row):
    item = decision(row())
    assert item == decision(row())
    assert item["candidate_status"] == "candidate"
    assert item["gates"]["candidate_policy"]["status"] == "pass"
    assert item["next_step"] == "await_required_evidence"


@pytest.mark.parametrize("change", ["none", "head", "base", "develop"])
def test_collector(monkeypatch, change):
    monkeypatch.setattr(fixtures, "PR_BASE", fixtures.DEVELOP)
    api = fixtures.Api()
    if change == "develop":
        api.develop[-1] = "a" * 40
    elif change != "none":
        api.final[-1][change]["sha"] = "a" * 40
    with patch.object(t, "ReadOnlyGitHub", return_value=api):
        # Use UTC for the collector's real acquisition timestamps.
        with patch.object(mp, "utcnow", lambda: t.datetime.now(t.timezone.utc)):
            result = mp.collect()
    assert result["complete"] is (change == "none")
    assert result["prs"][0]["candidate_status"] == ("candidate" if change == "none" else "revalidate")
    assert "TOKEN_SECRET" not in json.dumps(result)


@pytest.mark.parametrize("old,new", [
    ("0.2.1", "0.2.2"), ("1.0.0", "1.1.0"), ("1.0.0", "2.0.0"), ("1.0.0", "1.0.1-beta"),
    ("1.0.1", "1.0.0"), ("1.0.0", "^1.0.1"), ("1.0.0", "latest"), ("1.0.0", "1.0.01"),
])
def test_versions(old, new):
    assert decision(fixtures.npm(1, old, new, old))["candidate_status"] != "candidate"


@pytest.mark.parametrize("name", ["npm", "unknown", "cfn-lint", "pipx"])
def test_mixed(name):
    assert not decision(group(secretlint="1.0.1", **{name: "1.0.2"}))["checks"]["dependencies"]


@pytest.mark.parametrize("path", [
    "tests/docker_image_test.py", "scripts/ci_changes.py", "scripts/ci_pytest.py", "tests/new.py", "config/.markdownlint.yml",
    "scripts/dependency_versions.py", "scripts/generate_readme.py", "scripts/dependabot_triage.py",
    "scripts/merge_policy.py", "config/merge-policy.json", "README.md", "unknown", "package-lock.json",
    ".github/dependabot.yml", ".devcontainer/devcontainer.json",
])
def test_protected(path):
    row = fixtures.npm(1)
    row["files"].append(fixtures.file(path))
    row["pr"]["changed_files"] = 2
    item = decision(row)
    assert not item["checks"]["files"] and item["candidate_status"] != "candidate"


@pytest.mark.parametrize("section", ["devDependencies", "peerDependencies", "optionalDependencies"])
def test_section(section):
    old = fixtures.package(secretlint="1.0.0").replace("dependencies", section)
    assert decision(manifest(old, old.replace("1.0.0", "1.0.1")))["candidate_status"] == "human_review"


@pytest.mark.parametrize("new", [
    '{"dependencies":{"secretlint":"1.0.1"},"scripts":{"install":"exit"}}',
    fixtures.package(secretlint="1.0.1", npm="1.2.3"), fixtures.package(),
    fixtures.package(secretlint="1.0.1") + "\n",
])
def test_other_edits(new):
    assert decision(manifest(fixtures.package(secretlint="1.0.0"), new))["candidate_status"] != "candidate"


@pytest.mark.parametrize("path,old,new", [
    (fixtures.BOOTSTRAP, "pip==1.0.0", "pip==1.0.1"),
    (fixtures.DOCKER, "FROM alpine:1.0.0", "FROM alpine:1.0.1"),
    (fixtures.DOCKER, "FROM alpine:1.0.0", "FROM alpine:1.0.0\nRUN echo maintenance"),
    (fixtures.ACTION, fixtures.workflow("a" * 40), fixtures.workflow("b" * 40)),
    (fixtures.PIP, "yamllint==1.0.0", "yamllint==1.0.1\n-r other.txt"),
])
def test_manifests(path, old, new):
    assert decision(manifest(old, new, path=path))["candidate_status"] != "candidate"


@pytest.mark.parametrize("status", ["added", "removed", "renamed"])
def test_file_status(status):
    row = fixtures.npm(1)
    row["files"][0]["status"] = status
    if status == "renamed":
        row["files"][0]["previous_filename"] = "old"
        row["texts"].clear()
    else:
        row["texts"][fixtures.NPM]["origin" if status == "added" else "head"] = None
    assert decision(row)["candidate_status"] != "candidate"


@pytest.mark.parametrize("field,value", [
    ("author", "other"), ("state", "closed"), ("head.repo", "fork/repo"), ("base.ref", "main"),
    ("number", True), ("number", 2), ("head.sha", None), ("mergeable", 1),
])
def test_invalid_pr(field, value):
    row = fixtures.npm(1)
    obj = row["pr"]
    if "." in field:
        side, field = field.split(".")
        obj = obj[side]
    obj[field] = value
    with pytest.raises(t.ReviewError):
        decision(row)


@pytest.mark.parametrize("fields", [{"draft": True}, {"mergeable": None}, {"mergeable": False}, {}])
def test_pr(fields):
    row = fixtures.npm(1, **fields)
    if not fields:
        row["pr"]["base"]["sha"] = fixtures.PR_BASE
    assert decision(row)["candidate_status"] == ("rejected" if "draft" in fields else "human_review")


@pytest.mark.parametrize("current", ["1.0.1", "1.0.2", "0.9.9"])
def test_applied(current):
    assert not decision(fixtures.npm(1, latest=current))["checks"]["unapplied"]


def test_partial():
    row = group(secretlint="1.0.1", **{PRESET: "1.0.1"})
    row["texts"][fixtures.NPM]["develop"] = fixtures.package(secretlint="1.0.1", **{PRESET: "1.0.0"})
    item = decision(row)
    assert item["triage"]["application"] == "partially_applied"
    assert item["candidate_status"] == "human_review"


@pytest.mark.parametrize("after", ["1.0.1", "1.0.2"])
def test_related(after):
    result = run(snapshot(fixtures.npm(1), fixtures.npm(2, after=after)))
    assert all(item["candidate_status"] == "human_review" for item in result["prs"])


@pytest.mark.parametrize("field,value", [
    ("risk", "other"), ("risk_reasons", ["unexpected"]), ("next_step", None), ("complete", 1),
    ("other_changes", 0), ("relationship", "unknown"), ("related_prs", [{"pr": 2}]), ("application", "unknown"),
    ("mergeability.head_sha", fixtures.ORIGIN), ("comparison.base_sha", fixtures.ORIGIN),
    ("dep.zero_major", True), ("dep.update_type", "minor"), ("dep.application", "same_applied"),
    ("dep.application", "unknown"), ("dep.application", "inconsistent"), ("dep.application", "newer_applied"),
    ("dep.location", ["devDependencies"]), ("dep.uncertainty", ["unknown"]),
])
def test_contradictions(field, value):
    data = snapshot(fixtures.npm(1))
    report = t.classify(data, fixtures.POLICY)
    row = report["prs"][0]
    if "." in field:
        key, field = field.split(".")
        row = row["dependencies"][0] if key == "dep" else row[key]
    row[field] = value
    with patch.object(t, "classify", return_value=report):
        assert run(data)["prs"][0]["candidate_status"] != "candidate"


@pytest.mark.parametrize("kind", ["fixture", "snapshot", "untrusted", "reconstructed"])
def test_replay(kind):
    data = snapshot(fixtures.npm(1))
    data["acquisition"]["reconciled_at"] = NOW.isoformat()
    result = mp.replay(data, NOW, kind)
    assert result["freshness"] == "unverified"
    assert result["prs"][0]["policy_match"]
    assert result["prs"][0]["candidate_status"] == "revalidate"
    assert result == mp.replay(data, NOW, kind)
    with pytest.raises(t.ReviewError):
        mp.replay(data, NOW, "collector")


@pytest.mark.parametrize("start", ["2026-12-10T23:50:59Z", "2026-12-11T00:01:01Z", "bad", None])
def test_time(start):
    data = snapshot(fixtures.npm(1))
    data["acquisition"]["started_at"] = start
    if start and start.startswith("2026-12-10"):
        assert not run(data)["complete"]
    else:
        with pytest.raises(t.ReviewError):
            run(data)


@pytest.mark.parametrize("field,value", [
    ("schema_version", True), ("policy_version", "1"), ("required_gates", []),
    ("protected", [fixtures.NPM]), ("minimum_major", 0), ("unknown", True),
])
def test_policy(monkeypatch, field, value):
    rules = mp.policy()
    rules[field] = value
    monkeypatch.setattr(mp, "read_json", lambda path: rules)
    with pytest.raises(t.ReviewError):
        mp.policy()


@pytest.mark.parametrize("field,value", [
    ("schema_version", True), ("repository", "other/repo"), ("prs", None), ("gates", {}),
    ("gates", {g: {"status": "pass"} for g in GATES}), ("gates", {"approval": "unknown"}),
    ("policy_version", "1"), ("acquisition", {"source": "github_rest", "replayed": False}),
])
def test_external(field, value):
    data = snapshot(fixtures.npm(1))
    data[field] = value
    with pytest.raises(t.ReviewError):
        mp.replay(data, NOW)


def test_duplicate(tmp_path):
    path = tmp_path / "data"
    path.write_text('{"a":1,"a":1}')
    with pytest.raises(t.ReviewError):
        mp.read_json(path)


@pytest.mark.parametrize("errors", [[], ["failure DUMMY_TOKEN"]])
def test_cli(monkeypatch, capsys, errors):
    monkeypatch.setenv("GH_TOKEN", "DUMMY_TOKEN")
    monkeypatch.setattr("sys.argv", ["merge_policy", "--json"])
    with patch.object(t, "collect", return_value=dict(snapshot(), errors=errors)):
        assert mp.main() == int(bool(errors))
    captured = capsys.readouterr()
    assert "DUMMY_TOKEN" not in captured.out + captured.err
    assert json.loads(captured.out)["merge_authorized"] is False


def test_same_version():
    old = fixtures.package(secretlint="1.0.0")
    assert decision(manifest(old, old + "\n"))["candidate_status"] != "candidate"


def test_partial_overlap():
    row = group(secretlint="1.0.1", **{PRESET: "1.0.1"})
    peer = fixtures.npm(2)
    peer["texts"][fixtures.NPM] = dict(row["texts"][fixtures.NPM])
    peer["texts"][fixtures.NPM]["head"] = fixtures.package(secretlint="1.0.1", **{PRESET: "1.0.0"})
    result = run(snapshot(row, peer))
    assert all(i["triage"]["relationship"] == "partial_overlap" and i["candidate_status"] == "human_review"
               for i in result["prs"])


def test_missing_metadata():
    data = snapshot(fixtures.npm(1))
    del data["acquisition"]["started_at"]
    with pytest.raises(t.ReviewError):
        mp.replay(data, NOW)


def test_cli_replay(tmp_path, monkeypatch, capsys):
    path = tmp_path / "snapshot"
    path.write_text(json.dumps(snapshot(fixtures.npm(1))))
    monkeypatch.setattr("sys.argv", ["merge_policy", "--snapshot-in", str(path), "--kind", "fixture"])
    with patch.object(t, "collect", side_effect=AssertionError):
        assert mp.main() == 0
    out = capsys.readouterr().out
    assert "fixture" in out and "revalidate" in out and "approval=not_implemented" in out


@pytest.mark.parametrize("cli", [t, mp])
@pytest.mark.parametrize("as_json", [False, True])
@pytest.mark.parametrize("primary,secondary", [
    (None, None), ("", ""), ("ghp_DUMMY1", None), (None, "ghp_DUMMY2"),
    ("ghp_DUMMY1", "ghp_DUMMY1"), ("ghp_DUMMY1", "ghp_DUMMY2"),
])
def test_clean_cli_credentials(cli, as_json, primary, secondary, monkeypatch, capsys):
    for key, value in (("GH_TOKEN", primary), ("GITHUB_TOKEN", secondary)):
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    monkeypatch.setattr("sys.argv", ["cli"] + (["--json"] if as_json else []))
    data = snapshot(fixtures.npm(1))
    with patch.object(t, "collect", return_value=data) as collect:
        assert cli.main() == 0
    assert collect.call_args.args[0].token == (primary or secondary or "")
    out, err = capsys.readouterr()
    assert not err and "ghp_DUMMY" not in out
    if as_json:
        result = json.loads(out)
        assert result["complete"] and len(result["prs"]) == 1
        if cli is mp:
            assert result["merge_authorized"] is False
    else:
        assert "#1" in out


@pytest.mark.parametrize("cli,exit_code", [(t, 2), (mp, 1)])
@pytest.mark.parametrize("as_json", [False, True])
@pytest.mark.parametrize("case", ["primary", "secondary", "overlap", "escaped", "url", "review", "unexpected"])
def test_reject_sensitive_cli(cli, exit_code, as_json, case, monkeypatch, capsys, tmp_path):
    primary, secondary = "ghp_DUMMY1", "ghp_DUMMY2"
    if case == "overlap":
        secondary = primary + "Suffix"
    if case in ("escaped", "url"):
        secondary = 'dummy"\\\n雪\x01 /'
    monkeypatch.setenv("GH_TOKEN", primary)
    monkeypatch.setenv("GITHUB_TOKEN", secondary)
    argv = ["cli"] + (["--json"] if as_json else [])
    if case in ("review", "unexpected"):
        error = t.ReviewError if case == "review" else RuntimeError
        source = patch.object(t, "collect", side_effect=error(secondary))
    else:
        value = primary if case == "primary" else secondary
        if case == "escaped":
            value = json.dumps(value)[1:-1]
        elif case == "url":
            value = urllib.parse.quote(value, safe="")
        row = fixtures.npm(1)
        row["files"].append(fixtures.file(f"notes/{value}-{value}.txt"))
        row["pr"]["changed_files"] = 2
        path = tmp_path / "input.json"
        path.write_text(json.dumps(snapshot(row)))
        argv.extend(["--snapshot-in", str(path)])
        source = patch.object(t, "collect", side_effect=AssertionError("offline only"))
    monkeypatch.setattr("sys.argv", argv)
    with source as collect:
        code = cli.main()
    out, err = capsys.readouterr()
    assert "DUMMY" not in out + err and "dummy" not in out + err
    assert "Suffix" not in out + err and "Traceback" not in out + err
    assert code == exit_code
    assert collect.call_count == int(case in ("review", "unexpected"))
    if as_json:
        result = json.loads(out)
        assert not err and result["complete"] is False and not result.get("prs")
        if cli is mp:
            assert result["merge_authorized"] is False
    elif cli is t:
        assert err and not out
    else:
        assert "merge_authorized=false" in out and "#1" not in out


@pytest.mark.parametrize("cli", [t, mp])
def test_linter_summary_uses_public_names(cli, monkeypatch):
    # Track provenance even when an input string compares equal to a public label.
    class ManifestName(str):
        pass

    dependency = t.dependency

    def marked_dependency(*args):
        dep = dependency(*args)
        dep["name"] = ManifestName(dep["name"])
        return dep

    monkeypatch.setattr(t, "dependency", marked_dependency)
    data = snapshot(group(secretlint="1.0.1", **{PRESET: "1.0.1", "secretlint-extra": "1.0.1"}))
    if cli is mp:
        row = mp.replay(data, NOW)["prs"][0]["triage"]
    else:
        row = t.classify(data, fixtures.POLICY)["prs"][0]
    assert row["secretlint"] == [PRESET, "secretlint"]
    assert all(type(name) is str for name in row["secretlint"])
    assert row["secretlint_compatibility"] == "unverified"


@pytest.mark.parametrize("cli,exit_code", [(t, 2), (mp, 1)])
def test_public_package_still_checked_against_credentials(cli, exit_code, monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("GH_TOKEN", "ghp_DUMMY")
    monkeypatch.setenv("GITHUB_TOKEN", PRESET)
    target = tmp_path / "capture.json"
    monkeypatch.setattr("sys.argv", ["cli", "--json"] + (["--snapshot-out", str(target)] if cli is t else []))
    with patch.object(t, "collect", return_value=snapshot(group(**{PRESET: "1.0.1"}))):
        assert cli.main() == exit_code
    out, err = capsys.readouterr()
    assert not err and PRESET not in out and not target.exists()
    result = json.loads(out)
    assert result["complete"] is False and not result.get("prs")
    if cli is mp:
        assert result["merge_authorized"] is False


@pytest.mark.parametrize("old,new,ok", [
    ("1.0.0", "1.0.1", True), ("1.0.0", "1.1.0", True), ("1.0.0", "2.0.0", True),
    ("0.9.0", "1.0.0", False), ("1.0.0", "2.0.0-rc.1", False), ("2.0.0", "1.0.0", False),
])
def test_workflow_candidate(old, new, ok):
    f = fixtures
    before, after = f.workflow(f.ORIGIN, version="v" + old), f.workflow(f.HEAD, version="v" + new)
    raw = f.evidence(1, f.ACTION, before, after, before, changed_files=2)
    path = ".github/workflows/second.yaml"
    raw["files"].append(f.file(path))
    bare = before.split("  #")[0] + "\n"
    raw["texts"][path] = dict(origin=bare, head=after.split("  #")[0] + "\n", develop=bare)
    data = snapshot(raw)
    data["action_tags"] = {"example/linter@v" + old: {"sha": f.ORIGIN}, "example/linter@v" + new: {"sha": f.HEAD}}
    result = run(data)
    assert result["policy_version"] == "2" and result["policy_schema_version"] == 2
    assert result["policy_sha256"] == "2552071cea8098dd7653cc5725d02cc842322b1c222d2d1d90edef88e03268e4"
    assert (result["prs"][0]["candidate_status"] == "candidate") is ok
    if ok:
        assert result["prs"][0]["reasons"] == []
    raw["texts"][path]["head"] += "env: {INJECT: true}\n"
    assert not run(data)["prs"][0]["policy_match"]
    raw["texts"][path]["head"] = after.split("  #")[0] + "\n"
    data["action_tags"]["example/linter@v" + new]["sha"] = f.ORIGIN
    assert not run(data)["prs"][0]["policy_match"]


def test_multiple_actions():
    f = fixtures
    old, new = f.workflow(f.ORIGIN), f.workflow(f.HEAD, version="v2.0.0")

    def both(text):
        return text + text[text.index("      - name:"):].replace("example/linter", "other/tool")

    raw = f.evidence(1, f.ACTION, both(old), both(new), both(old))
    data = snapshot(raw)
    data["action_tags"] = {name + "@" + tag: {"sha": sha}
                           for name in ("example/linter", "other/tool")
                           for tag, sha in [("v1.0.0", f.ORIGIN), ("v2.0.0", f.HEAD)]}
    assert run(data)["prs"][0]["candidate_status"] == "candidate"
    raw["texts"][f.ACTION]["head"] = both(new).replace("other/tool", "different/tool")
    assert not run(data)["prs"][0]["policy_match"]
    raw["texts"][f.ACTION]["head"] = both(new)
    raw["pr"]["changed_files"] = 2
    raw["files"].append(f.file(f.NPM))
    raw["texts"].update(f.npm(1)["texts"])
    assert not run(data)["prs"][0]["policy_match"]
