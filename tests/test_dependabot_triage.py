"""Offline regressions for the read-only Dependabot inventory."""

import base64
import copy
import hashlib
import json
import sys
import urllib.error
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from scripts import dependabot_manifests as manifest
from scripts import dependabot_triage as triage
from scripts import jev_review as jev
from scripts.ci_changes import select_jobs

REPO = "owner/repo"
ORIGIN, HEAD, PR_BASE, DEVELOP = (c * 40 for c in "1234")
NPM = ".devcontainer/package.json"
PIP = ".devcontainer/requirements.txt"
BOOTSTRAP = ".devcontainer/bootstrap-requirements.txt"
DOCKER = ".devcontainer/Dockerfile"
ACTION = ".github/workflows/test.yml"
ROOT = Path(__file__).resolve().parents[1]
POLICY = json.loads((ROOT / "config/jev-review.json").read_text())


def package(**versions):
    return json.dumps({"dependencies": versions})


def raw_pr(number=1, **overrides):
    return {
        "user": {"login": "dependabot[bot]", "type": "Bot"},
        "number": number, "state": "open", "draft": False, "mergeable": True, "changed_files": 1,
        "html_url": f"https://github.com/{REPO}/pull/{number}",
        "created_at": "2026-09-01T00:00:00Z", "updated_at": "2026-09-02T00:00:00Z",
        "title": "Bump misleading-package from 9.0.0 to 10.0.0",
        "head": {"repo": {"full_name": REPO}, "ref": "updates/test", "sha": HEAD},
        "base": {"repo": {"full_name": REPO}, "ref": "develop", "sha": PR_BASE},
        **overrides,
    }


def file(path, status="modified"):
    return {"filename": path, "status": status, "previous_filename": None}


def evidence(number, path, old, new, current, *, origin=ORIGIN, **pr_fields):
    raw = raw_pr(number, **pr_fields)
    raw["base"]["sha"] = DEVELOP
    if number != 1:
        raw["head"]["sha"] = f"{number:040x}"
    return {
        "pr": triage.pr_identity(raw),
        "origin_sha": origin, "files": [file(path)], "errors": [],
        "texts": {path: {"origin": old, "head": new, "develop": current}},
    }


def npm(number, before="1.0.0", after="1.0.1", latest="1.0.0", **pr_fields):
    return evidence(number, NPM, package(secretlint=before), package(secretlint=after), package(secretlint=latest),
                    **pr_fields)


def snapshot(*rows, tags=None, errors=()):
    return {
        "schema_version": 1, "base_branch": "develop", "repository": REPO, "develop_sha": DEVELOP,
        "acquisition": {"source": "fixture", "started_at": "2026-12-11T00:00:00Z"},
        "errors": list(errors), "action_tags": tags or {}, "prs": list(rows),
    }


def report(*rows, tags=None, errors=()):
    return triage.classify(snapshot(*rows, tags=tags, errors=errors), POLICY)


def workflow(ref, job="lint", name="Run linter", version="v1.0.0"):
    return f"""jobs:
  {job}:
    runs-on: ubuntu-latest
    steps:
      - name: {name}
        uses: example/linter@{ref}  # {version}
"""


@pytest.mark.parametrize(("kind", "before", "after", "update", "zero"), [
    ("npm", "1.0.2", "1.0.10", "patch", False),
    ("npm", "1.0.2", "1.1.0", "minor", False),
    ("npm", "1.0.2", "2.0.0", "major", False),
    ("pip", "0.11.16", "0.11.26", "patch", True),
    ("npm", "0.22.1", "0.23.2", "minor", True),
    ("npm", "19.0.0", "3.10.1", "downgrade", False),
    ("npm", "1.0.2", "1.0.2", "same", False),
    ("npm", "1.0.2", "1.1.0-beta.1", "prerelease", False),
    ("pip", "1.0.2", "1.1.0rc1", "prerelease", False),
    ("pip", "1.0.2", "1.1.0.dev1", "prerelease", False),
    ("npm", "1.0.2", "^1.1.0", "unsupported", False),
    ("pip", "1.0.2", ">=1.1.0", "unsupported", False),
    ("pip", "1.0.2", "1!1.1.0", "unsupported", False),
    ("pip", "1.0.2", "1.0.2.post1", "unsupported", False),
    ("pip", "1.0.2", None, "removed", False),
    ("npm", None, "0.1.0", "added", True),
    ("docker", "2023.11.20260526.0-minimal", "2023.12.20260909.0-minimal", "unsupported", False),
])
def test_version_type(kind, before, after, update, zero):
    refs = [None if v is None else manifest.Reference(v) for v in (before, after)]
    assert manifest.version_type(kind, *refs, (before, after)) == (update, zero)


@pytest.mark.parametrize(("current", "individual", "aggregate"), [
    ("1.0.0", "unapplied", "unapplied"),
    ("1.0.1", "same_applied", "applied"),
    ("1.0.10", "newer_applied", "applied"),
    ("0.9.9", "inconsistent", "inconsistent"),
    ("~1.0.1", "unknown", "unknown"),
])
def test_application(current, individual, aggregate):
    row, = report(npm(1, latest=current))["prs"]
    assert row["application"] == aggregate
    assert row["dependencies"][0]["application"] == individual


def test_complete_duplicate_and_successor():
    old, identical, newer = report(npm(1), npm(2), npm(3, after="1.0.10"))["prs"]
    assert old["relationship"] == identical["relationship"] == "duplicate"
    assert newer["relationship"] == "none"
    assert old["application"] == "unapplied"
    assert old["next_step"] == "review_cleanup_candidate"
    assert [(r["kind"], r["pr"]) for r in old["related_prs"]] == [("duplicate", 2), ("successor_candidate", 3)]
    assert old["related_prs"][1]["comparison"]["origin_sha"] == ORIGIN


def test_complete_multi_dependency_duplicate():
    old, new = (package(secretlint=v, **{"markdownlint-cli2": v}) for v in ("1.0.0", "1.0.1"))
    row = report(*(evidence(i, NPM, old, new, old) for i in (1, 2)))["prs"][0]
    assert row["relationship"] == "duplicate"
    assert row["related_prs"][0]["matched_dependencies"] == 2


@pytest.mark.parametrize("subset_number", [1, 2])
def test_partial_duplicate_in_both_directions(subset_number):
    old = package(secretlint="1.0.0", **{"markdownlint-cli2": "1.0.0"})
    subset = package(secretlint="1.0.1", **{"markdownlint-cli2": "1.0.0"})
    group = package(secretlint="1.0.1", **{"markdownlint-cli2": "1.0.1"})
    rows = report(evidence(subset_number, NPM, old, subset, old),
                  evidence(3 - subset_number, NPM, old, group, old))["prs"]
    for row in rows:
        assert row["relationship"] == "partial_overlap"
        relation, = row["related_prs"]
        assert relation["kind"] == "partial_overlap"
        assert relation["pr"] == 3 - row["pr"]["number"]
        assert relation["matched_dependencies"] == 1
        assert row["next_step"] == "further_evaluation"


@pytest.mark.parametrize(("latest", "expected", "application", "risk", "step"), [
    (("1.0.1", "1.0.0"), ("same_applied", "unapplied"), "partially_applied", "human_review", "human_review"),
    (("1.0.2", "1.0.0"), ("newer_applied", "unapplied"), "partially_applied", "human_review", "human_review"),
    (("1.0.2", "1.0.1"), ("newer_applied", "same_applied"), "applied", "further_evaluation", "review_cleanup_candidate"),
    (("1.0.0", "1.0.0"), ("unapplied", "unapplied"), "unapplied", "further_evaluation", "further_evaluation"),
])
def test_multi_dependency_application_controls_next_step(latest, expected, application, risk, step):
    old, new = (package(secretlint=v, **{"markdownlint-cli2": v}) for v in ("1.0.0", "1.0.1"))
    current = package(secretlint=latest[1], **{"markdownlint-cli2": latest[0]})
    row, = report(evidence(1, NPM, old, new, current))["prs"]
    dep, other = row["dependencies"]
    assert (dep["application"], other["application"]) == expected
    assert row["application"] == application
    assert row["relationship"] == "none"
    assert row["risk"] == risk
    assert row["next_step"] == step
    if application == "partially_applied":
        assert dep["develop"]["ref"] == latest[0]
        assert dep["after"]["ref"] == "1.0.1"
        assert any("Partially applied:" in reason and expected[0] in reason and latest[0] in reason
                   for reason in row["risk_reasons"])


@pytest.mark.parametrize(("base", "reported", "status", "risk"), [
    (DEVELOP, True, "mergeable", "further_evaluation"),
    (PR_BASE, True, "base_mismatch", "human_review"),
    (DEVELOP, False, "not_mergeable", "human_review"),
    (DEVELOP, None, "unknown", "human_review"),
    (PR_BASE, False, "base_mismatch", "human_review"),
    (PR_BASE, None, "base_mismatch", "human_review"),
])
def test_mergeability_is_bound_to_the_reported_base(base, reported, status, risk):
    pr = npm(1, mergeable=reported)
    pr["pr"]["base"]["sha"] = base
    row, = report(pr)["prs"]
    assert row["mergeability"] == {"reported": reported, "base_sha": base, "head_sha": HEAD, "develop_status": status}
    assert row["application"] == "unapplied"
    assert row["dependencies"][0]["update_type"] == "patch"
    assert row["risk"] == row["next_step"] == risk


@pytest.mark.parametrize(("condition", "expected"), [
    ("draft", "Draft PR"),
    ("conflict", "not mergeable"),
    ("unknown", "mergeability is unknown"),
    ("old_base", "not bound"),
    ("extra_file", "Human review file"),
])
def test_either_pr_state_prevents_full_duplicate(condition, expected):
    good = npm(1)
    other = npm(2)
    if condition == "draft":
        other["pr"]["draft"] = True
    elif condition in {"conflict", "unknown"}:
        other["pr"]["mergeable"] = None if condition == "unknown" else False
    elif condition == "old_base":
        other["pr"]["base"]["sha"] = PR_BASE
    else:
        other["pr"]["changed_files"] = 2
        other["files"].append(file("config/jev-review.json"))
    for label, row in zip(("Peer PR:", "Current PR:"), report(good, other)["prs"]):
        relation, = row["related_prs"]
        assert row["relationship"] == "overlap"
        assert row["dependencies"][0]["relations"][0]["kind"] == "duplicate"
        assert any(reason.startswith(label) and expected in reason for reason in relation["reasons"])
        assert row["next_step"] != "review_cleanup_candidate"


@pytest.mark.parametrize(("source", "early", "later", "reason"), [
    ("1.0.0", "1.0.1", "2.0.0", "major"),
    ("0.1.0", "0.1.1", "0.1.2", "0.x"),
])
def test_high_risk_newer_target_is_only_dependency_level_successor(source, early, later, reason):
    older, newer = report(npm(1, source, early, source), npm(2, source, later, source))["prs"]
    assert older["dependencies"][0]["relations"][0]["kind"] == "successor_candidate"
    pair, = older["related_prs"]
    assert pair["kind"] == "overlap"
    assert any(text.startswith("Peer PR: ") and reason in text for text in pair["reasons"])
    assert newer["relationship"] == "none"
    assert all(row["next_step"] != "review_cleanup_candidate" for row in (older, newer))


@pytest.mark.parametrize(("source", "target", "risk"), [
    ("1.0.0", "2.0.0", "major"), ("0.1.0", "0.1.1", "0.x"),
])
def test_high_risk_duplicate_does_not_become_a_cleanup_candidate(source, target, risk):
    for row in report(*(npm(i, source, target, source) for i in (1, 2)))["prs"]:
        assert row["relationship"] == "overlap"
        assert row["next_step"] == "human_review"
        reasons = row["related_prs"][0]["reasons"]
        assert any(reason.startswith("Current PR:") and risk in reason for reason in reasons)
        assert any(reason.startswith("Peer PR:") and risk in reason for reason in reasons)


def test_unrelated_source_manifest_or_dependency_section():
    a = npm(1)
    b = evidence(2, "elsewhere/package.json", package(secretlint="1.0.0"),
                 package(secretlint="1.0.1"), package(secretlint="1.0.0"))
    dev = lambda version: json.dumps({"devDependencies": {"secretlint": version}})
    develop = json.dumps({"dependencies": {"secretlint": "1.0.0"}, "devDependencies": {"secretlint": "1.0.0"}})
    a["texts"][NPM]["develop"] = develop
    c = evidence(3, NPM, dev("1.0.0"), dev("1.0.1"), develop, origin="5" * 40)
    d = evidence(4, NPM, package(secretlint="0.9.9"), package(secretlint="1.0.1"), develop, origin="6" * 40)
    assert all(row["relationship"] == "none" for row in report(a, b, c, d)["prs"])


def test_intent_uses_origin_not_current():
    before = package(secretlint="1.0.0", npm="10.0.0")
    head = package(secretlint="1.0.1", npm="10.0.0")
    current = package(secretlint="1.0.0", npm="11.0.0")
    row, = report(evidence(1, NPM, before, head, current))["prs"]
    assert [dep["name"] for dep in row["dependencies"]] == ["secretlint"]
    assert row["comparison"] == {
        "origin_sha": ORIGIN, "base_sha": DEVELOP, "head_sha": HEAD, "develop_sha": DEVELOP,
        "reason": "merge_base_of_pr_base_and_head",
    }


def test_action_comment_is_only_a_hint_without_matching_tag():
    old, new = workflow("a" * 40), workflow("b" * 40, version="v1.1.0")
    a = evidence(1, ACTION, old, new, old)
    row = report(a, tags={"example/linter@v1.1.0": {"sha": "c" * 40}})["prs"][0]
    dep, = row["dependencies"]
    assert dep["after"] == {"ref": "b" * 40, "version": None, "version_comment": "v1.1.0"}
    assert dep["update_type"] == "unknown"
    assert dep["application"] == "unapplied"
    tags = {"example/linter@v1.0.0": {"sha": "a" * 40}, "example/linter@v1.1.0": {"sha": "b" * 40}}
    row = report(a, tags=tags)["prs"][0]
    assert row["dependencies"][0]["update_type"] == "minor"
    assert row["risk"] == "human_review"
    assert report(evidence(1, ACTION, old, new, new))["prs"][0]["application"] == "applied"


def test_same_action_different_job_or_step_and_ambiguous_action_refs():
    old, new = workflow("a" * 40), workflow("b" * 40, version="v1.1.0")
    alternate_job = evidence(2, ACTION, old.replace("lint:", "audit:"), new.replace("lint:", "audit:"), old, origin="5" * 40)
    alternate_step = evidence(3, ACTION, old.replace("Run linter", "Audit"), new.replace("Run linter", "Audit"), old, origin="6" * 40)
    current = old + old[old.index("      - name"):]
    assert all(r["relationship"] == "none" for r in report(evidence(1, ACTION, old, new, old),
                                                          alternate_job, alternate_step)["prs"])
    assert not report(evidence(1, ACTION, current, new, current))["complete"]


def test_docker_identifies_all_stages_without_semver():
    old = "FROM registry:5000/al:2023.11 AS builder\nRUN echo ok\nFROM registry:5000/al:2023.11\n"
    row, = report(evidence(1, DOCKER, old, old.replace("2023.11", "2023.12"), old))["prs"]
    assert [(dep["location"], dep["update_type"]) for dep in row["dependencies"]] == [
        (["1", "builder"], "unsupported"), (["2", ""], "unsupported"),
    ]
    assert row["risk"] == "human_review"


@pytest.mark.parametrize(("path", "before", "after", "human"), [
    (NPM, package(secretlint="1.0.0"), package(secretlint="1.0.1"), False),
    (NPM, package(secretlint="0.1.0"), package(secretlint="0.1.1"), True),
    (NPM, package(secretlint="1.0.0"), package(secretlint="2.0.0"), True),
    (NPM, package(npm="1.0.0"), package(npm="1.0.1"), True),
    (NPM, package(secretlint="1.0.0", npm="1.0.0"), package(secretlint="1.0.1", npm="1.0.1"), True),
    (PIP, "cfn-lint==1.1.0\n", "cfn-lint==1.1.1\n", False),
    (PIP, "cfn-lint==1.1.0\n", "cfn-lint>=1.1.1\n", True),
    (PIP, "uv==0.11.16\n", "uv==0.11.26\n", True),
    (BOOTSTRAP, "pip==26.1.1\n", "pip==26.1.2\n", True),
    (BOOTSTRAP, "setuptools==82.0.1\n", "setuptools==83.0.0\n", True),
    (BOOTSTRAP, "pipx==1.12.0\n", "pipx==1.15.0\n", True),
])
def test_risk(path, before, after, human):
    row, = report(evidence(1, path, before, after, before))["prs"]
    assert row["risk"] == ("human_review" if human else "further_evaluation")


@pytest.mark.parametrize("path", [
    "scripts/generate_readme.py", "scripts/dependency_versions.py", "config/jev-review.json",
    ".devcontainer/devcontainer.json", "tests/test_jev_review.py", "package-lock.json",
    "config/.markdownlint.yml", "README.md", "unknown.dat",
])
def test_extra_important_or_unknown_file(path):
    a = npm(1, changed_files=2)
    a["files"].append(file(path))
    row = report(a, npm(2))["prs"][0]
    assert row["other_changes"]
    assert row["risk"] == "human_review"
    assert row["relationship"] == "overlap"
    assert f"Human review file: {path}" in row["risk_reasons"]


def test_secretlint_individual_and_group():
    preset = "@secretlint/secretlint-rule-preset-recommend"
    base = package(secretlint="13.0.2", **{preset: "13.0.2"})
    a, b, both = [evidence(i, NPM, base, package(secretlint=core, **{preset: addon}), base)
                  for i, (core, addon) in enumerate([("13.0.5", "13.0.2"), ("13.0.2", "13.0.6"),
                                                     ("13.0.5", "13.0.6")], 1)]
    rows = report(a, b, both)["prs"]
    assert [(r["secretlint"], r["risk"]) for r in rows] == [
        (["secretlint"], "further_evaluation"), ([preset], "further_evaluation"),
        ([preset, "secretlint"], "further_evaluation"),
    ]
    assert all(rel["pr"] != 2 for rel in rows[0]["related_prs"])
    assert rows[2]["relationship"] == "partial_overlap"


class Api(jev.ReadOnlyGitHub):
    def __init__(self):
        super().__init__(REPO, "TOKEN_SECRET")
        self.calls = []
        self.pr = raw_pr()
        self.listed = [copy.deepcopy(self.pr)]
        self.develop = [DEVELOP, DEVELOP]
        self.final = [copy.deepcopy(self.pr), copy.deepcopy(self.pr)]
        self.files = [file(NPM)]
        self.fixed_files = copy.deepcopy(self.files)
        self.texts = {ORIGIN: package(secretlint="1.0.0"), HEAD: package(secretlint="1.0.1"),
                      DEVELOP: package(secretlint="1.0.0", npm="2.1.0")}
        self.fail = {}
        self.tree_mode = "100644"

    def get(self, path):
        self.calls.append(path)
        if path in self.fail:
            raise self.fail[path]
        if path.startswith("git/ref/heads/"):
            return {"object": {"sha": self.develop.pop(0)}}
        if path.startswith("pulls?"):
            return self.listed
        if path == "pulls/1":
            return self.final.pop(0)
        if path.startswith("pulls/1/files?"):
            return self.files
        if path.startswith("compare/"):
            assert f"{PR_BASE}...{HEAD}" in path
            return {"base_commit": {"sha": PR_BASE}, "merge_base_commit": {"sha": ORIGIN}, "files": self.fixed_files}
        if path.startswith("git/commits/"):
            commit = path.rsplit("/", 1)[1]
            return {"sha": commit, "tree": {"sha": commit}}
        if path.startswith("git/trees/"):
            tree = path.rsplit("/", 1)[1].split("?")[0]
            raw = self.texts.get(tree, "").encode()
            blob = hashlib.sha1(f"blob {len(raw)}\0".encode() + raw, usedforsecurity=False).hexdigest()
            return {"sha": tree, "truncated": False,
                    "tree": [{"path": NPM, "mode": self.tree_mode, "type": "blob", "sha": blob}]}
        if path.startswith(f"contents/{NPM}?ref="):
            raw = self.texts[path.split("=")[1]].encode()
            return {"type": "file", "size": len(raw), "encoding": "base64", "content": base64.b64encode(raw).decode()}
        raise AssertionError(f"Unexpected API call {path}")


def test_live_snapshot_title_misleading_and_offline_replay():
    api = Api()
    snapshot = triage.collect(api)
    result = triage.classify(snapshot, POLICY)
    assert result["complete"]
    row, = result["prs"]
    assert row["dependencies"][0]["name"] == "secretlint"
    assert row["dependencies"][0]["after"]["version"] == "1.0.1"
    assert row["risk"] == "human_review"
    assert row["mergeability"]["develop_status"] == "base_mismatch"
    assert triage.classify(json.loads(json.dumps(snapshot)), POLICY) == result
    assert "TOKEN_SECRET" not in json.dumps((snapshot, result))


@pytest.mark.parametrize("field", ["head", "base", "develop", "state", "draft", "listed"])
def test_changed_snapshot(field):
    api = Api()
    if field == "develop":
        api.develop[-1] = "5" * 40
    elif field == "state":
        api.final[-1]["state"] = "closed"
    elif field == "draft":
        api.final[-1]["draft"] = True
    elif field == "listed":
        original = api.listed
        with patch.object(triage, "listing", side_effect=[{1: triage.pr_identity(original[0])}, {}]):
            snapshot = triage.collect(api)
        assert not triage.classify(snapshot, POLICY)["complete"]
        return
    else:
        api.final[-1][field]["sha"] = "5" * 40
    result = triage.classify(triage.collect(api), POLICY)
    assert not result["complete"]
    assert result["prs"][0]["application"] == "unknown"
    assert result["prs"][0]["relationship"] == "unknown"
    assert result["prs"][0]["next_step"] == "verify_evidence"


@pytest.mark.parametrize("mutation", ["truncated", "divergent", "bad_status", "missing", "bad_base", "count_limit", "symlink"])
def test_incomplete_file_or_manifest_data(mutation):
    api = Api()
    if mutation == "truncated":
        api.files = []
    elif mutation == "divergent":
        api.fixed_files = [file(PIP)]
    elif mutation == "bad_status":
        api.files[0]["status"] = "surprise"
    elif mutation == "missing":
        del api.texts[DEVELOP]
    elif mutation == "symlink":
        api.tree_mode = "120000"
    elif mutation == "bad_base":
        with patch.object(api, "get", return_value={"object": {"sha": "bad"}}):
            assert not triage.classify(triage.collect(api), POLICY)["complete"]
        return
    else:
        for pr in api.final:
            pr["changed_files"] = triage.COMPARE_FILE_LIMIT
    result = triage.classify(triage.collect(api), POLICY)
    row, = result["prs"]
    assert not result["complete"]
    assert row["risk"] == "unknown"
    if mutation == "missing":
        assert row["dependencies"][0]["name"] == "secretlint"


@pytest.mark.parametrize("kind", ["human", "fork", "base", "closed", "draft"])
def test_scope(kind):
    api = Api()
    entry = raw_pr(3)
    if kind == "human":
        entry["user"]["login"] = "maintainer"
    elif kind == "fork":
        entry["head"]["repo"]["full_name"] = "someone/fork"
    elif kind == "base":
        entry["base"]["ref"] = "main"
    elif kind == "closed":
        entry["state"] = "closed"
    else:
        api.listed[0]["draft"] = True
        for pr in api.final:
            pr["draft"] = True
    if kind != "draft":
        api.listed.append(entry)
    row, = triage.classify(triage.collect(api), POLICY)["prs"]
    assert row["pr"]["number"] == 1
    assert ("Draft PR" in row["risk_reasons"]) == (kind == "draft")


def test_pagination_failure_and_limit(monkeypatch):
    api = Api()
    monkeypatch.setattr(jev, "PAGE_SIZE", 1)
    monkeypatch.setattr(jev, "MAX_PAGES", 2)
    with patch.object(api, "get", side_effect=[[{"number": 1}], []]) as get:
        assert api.pages("pulls?state=open") == [{"number": 1}]
        assert get.call_args_list[1].args[0].endswith("&per_page=1&page=2")
    with patch.object(api, "get", return_value=[{"number": 1}]):
        with pytest.raises(jev.ReviewError, match="limit reached"):
            api.pages("pulls")
    with patch.object(api, "get", side_effect=[{"object": {"sha": DEVELOP}}, [{"number": 1}],
                                            jev.ReviewError("API HTTP error 403")]):
        result = triage.classify(triage.collect(api), POLICY)
        assert result["prs"] == []
        assert not result["complete"]


@pytest.mark.parametrize("failure", [TimeoutError("TOKEN_SECRET"), urllib.error.HTTPError(
    "https://api.github.com", 403, "TOKEN_SECRET", None, None), None])
def test_http_client_is_read_only_and_does_not_leak(failure):
    with patch.object(jev.urllib.request, "build_opener") as build:
        opened = build.return_value.open
        if failure is None:
            opened.return_value.__enter__.return_value.read.return_value = b"[bad json"
        else:
            opened.side_effect = failure
        result = triage.classify(triage.collect(jev.ReadOnlyGitHub(REPO, "TOKEN_SECRET")), POLICY)
        request = opened.call_args.args[0]
    assert request.get_method() == "GET"
    assert request.data is None
    assert not result["complete"]
    assert "TOKEN_SECRET" not in repr(result)


def test_dependabot_config_and_ci():
    config = yaml.safe_load((ROOT / ".github/dependabot.yml").read_text())
    assert config["version"] == 2
    updates = {entry["package-ecosystem"]: entry for entry in config["updates"]}
    assert len(config["updates"]) == 4
    assert set(updates) == {"github-actions", "docker", "pip", "npm"}
    for ecosystem, entry in updates.items():
        assert entry["directory"] == ("/" if ecosystem == "github-actions" else "/.devcontainer/")
        assert entry["target-branch"] == "develop"
        assert entry["schedule"] == {"interval": "daily"}
        assert entry["cooldown"] == {"default-days": 7}
        assert "ignore" not in entry and "open-pull-requests-limit" not in entry
        if ecosystem != "npm":
            assert "groups" not in entry
    assert updates["npm"]["groups"] == {"secretlint": {
        "applies-to": "version-updates", "patterns": ["secretlint", "@secretlint/secretlint-rule-preset-recommend"],
        "update-types": ["minor", "patch"],
    }}
    assert select_jobs([".github/dependabot.yml", "scripts/dependabot_triage.py",
                        "scripts/dependabot_manifests.py", "tests/test_dependabot_triage.py"]) == {
                            "actions", "unit", "yaml",
                        }


def test_removed_action_location_blocks_newer_peer():
    old_pin, first_pin, newer_pin = (c * 40 for c in "abc")
    old = workflow(old_pin)
    first = workflow(first_pin, version="v1.0.1")
    newer = workflow(newer_pin, version="v1.0.2")
    develop = workflow(old_pin, job="different-job")
    tags = {f"example/linter@v1.0.{i}": {"sha": pin} for i, pin in enumerate((old_pin, first_pin, newer_pin))}
    a, b = report(evidence(1, ACTION, old, first, develop), evidence(2, ACTION, old, newer, develop),
                  tags=tags)["prs"]
    assert a["application"] == b["application"] == "inconsistent"
    assert a["relationship"] == b["relationship"] == "overlap"
    assert a["next_step"] == b["next_step"] == "human_review"


def test_added_and_removed_dependencies():
    old = package(secretlint="1.0.0")
    new = package(**{"markdownlint-cli2": "1.0.0"})
    row, = report(evidence(1, NPM, old, new, old))["prs"]
    assert [dep["update_type"] for dep in row["dependencies"]] == ["added", "removed"]
    assert row["application"] == "unapplied"
    assert row["risk"] == "human_review"


def test_old_peer_base_does_not_prove_mergeability():
    old = npm(1)
    new = npm(2, after="1.0.10")
    new["pr"]["base"]["sha"] = PR_BASE
    row = report(old, new)["prs"][0]
    assert row["relationship"] == "overlap"
    assert "Peer PR: Mergeability is not bound" in row["related_prs"][0]["reasons"][0]


@pytest.mark.parametrize("changes", [{"draft": True}, {"mergeable": False}, {"mergeable": None}])
def test_peer_state_prevents_successor_cleanup(changes):
    earlier, later = report(npm(1), npm(2, after="1.0.10", **changes))["prs"]
    assert earlier["relationship"] == "overlap"
    assert earlier["dependencies"][0]["relations"][0]["kind"] == "successor_candidate"
    assert earlier["application"] == "unapplied"
    assert later["relationship"] == "none"
    assert any(reason.startswith("Peer PR:") for reason in earlier["related_prs"][0]["reasons"])
    assert all(row["next_step"] != "review_cleanup_candidate" for row in (earlier, later))


@pytest.mark.parametrize(("path", "value", "error"), [
    (("schema_version",), True, "schema"),
    (("schema_version",), 1.0, "schema"),
    (("schema_version",), 2, "schema"),
    (("repository",), "../repo", "repository"),
    (("repository",), "other/repo", "repository"),
    (("base_branch",), "main", "branch"),
    (("develop_sha",), None, "develop SHA"),
    (("develop_sha",), "0" * 40, "SHA"),
    (("prs", 0, "pr", "author"), "human", "scope"),
    (("prs", 0, "pr", "state"), "closed", "scope"),
    (("prs", 0, "pr", "head", "repo"), "other/fork", "repository"),
    (("prs", 0, "pr", "base", "repo"), "other/fork", "repository"),
    (("prs", 0, "pr", "base", "ref"), "main", "base branch"),
    (("prs", 0, "pr", "number"), True, "number"),
    (("prs", 0, "pr", "draft"), 0, "draft"),
    (("prs", 0, "pr", "mergeable"), "true", "mergeability"),
    (("prs", 0, "pr", "mergeable"), ..., "metadata"),
    (("prs", 0, "pr", "changed_files"), 1.0, "file count"),
    (("prs", 0, "pr", "changed_files"), 2, "changed-file list"),
    (("prs", 0, "pr", "created_at"), "yesterday", "timestamp"),
    (("prs", 0, "pr", "html_url"), "https://github.com/owner/repo/pull/2", "PR URL"),
    (("prs", 0, "pr", "head", "sha"), "bad", "SHA"),
    (("prs", 0, "pr", "base", "sha"), "bad", "SHA"),
    (("prs", 0, "origin_sha"), "bad", "SHA"),
    (("prs", 0, "origin_sha"), ..., "comparison"),
    (("prs", 0, "origin_sha"), HEAD, "comparison"),
    (("prs", 0, "files", 0, "filename"), "other/package.json", "Manifest paths"),
    (("prs", 0, "files", 0, "status"), "renamed", "changed file"),
    (("prs", 0, "files", 0, "status"), "added", "presence"),
    (("prs", 0, "texts", NPM, "origin"), None, "presence"),
    (("prs", 0, "texts", NPM, "head"), package(secretlint="1.0.0"), "identical contents"),
    (("prs", 0, "texts", NPM, "develop"), ..., "manifest role"),
    (("prs", 0, "texts", NPM, "base"), "", "manifest role"),
    (("prs", 0, "texts", NPM, "head"), 1, "manifest evidence"),
    (("prs", 0, "unexpected"), "value", "snapshot PR entry"),
    (("errors",), "error", "inventory"),
    (("acquisition", "replayed"), False, "acquisition metadata"),
    (("action_tags",), {"example/linter@v1.0.1": {"sha": True}}, "SHA"),
    (("action_tags",), {"example/linter@v1.0.1": {"sha": HEAD, "error": "x"}}, "tag evidence"),
    (("action_tags",), {"example/linter@v1.0.1": {"unexpected": HEAD}}, "tag evidence"),
    (("action_tags",), {"example/linter@v1.0.1": {"error": []}}, "tag error"),
    (("action_tags",), {"../linter@v1.0.0": {"sha": HEAD}}, "tag key"),
    (("action_tags",), {"example/linter@main": {"sha": HEAD}}, "tag key"),
])
def test_invalid_snapshot_is_rejected(path, value, error):
    data = snapshot(npm(1))
    parent = data
    for part in path[:-1]:
        parent = parent[part]
    if value is ...:
        del parent[path[-1]]
    else:
        parent[path[-1]] = value
    with pytest.raises(jev.ReviewError, match=error):
        triage.classify(data, POLICY)


@pytest.mark.parametrize("role", ["origin", "head", "develop", "cross_role"])
def test_conflicting_fixed_sha_evidence(role):
    a, b = npm(1), npm(2)
    if role == "head":
        b["pr"]["head"]["sha"] = HEAD
    if role == "cross_role":
        b["origin_sha"] = HEAD
    else:
        b["texts"][NPM][role] = package(secretlint="0.1.0")
    with pytest.raises(jev.ReviewError, match="Conflicting manifest evidence"):
        report(a, b)


def test_duplicate_pr_number_is_rejected():
    with pytest.raises(jev.ReviewError, match="Repeated PR"):
        report(npm(1), npm(1))


def test_cli_replay_validates_and_preserves_acquisition(monkeypatch, tmp_path, capsys):
    api = Api()
    for pr in [*api.listed, *api.final]:
        pr["base"]["sha"] = DEVELOP
    original = api.get

    def get(path):
        if path.startswith("compare/"):
            assert f"{DEVELOP}...{HEAD}" in path
            return {"base_commit": {"sha": DEVELOP}, "merge_base_commit": {"sha": ORIGIN}, "files": api.fixed_files}
        return original(path)

    with patch.object(api, "get", side_effect=get):
        data = triage.collect(api)
    assert data["prs"][0]["errors"] == []
    source = tmp_path / "capture.json"
    source.write_text(json.dumps(data))
    argv = ["dependabot_triage", "--snapshot-in", str(source), "--json"]
    monkeypatch.setattr(sys, "argv", argv)
    with patch.object(triage, "collect", side_effect=AssertionError("Replay must be offline")):
        assert triage.main() == 0
    actual = json.loads(capsys.readouterr().out)
    assert actual["acquisition"] == {**data["acquisition"], "replayed": True}
    assert actual["prs"][0]["next_step"] == "further_evaluation"

    monkeypatch.setattr(sys, "argv", argv + ["--repo", "other/repo"])
    assert triage.main() == 2
    assert json.loads(capsys.readouterr().out)["prs"] == []
    monkeypatch.setattr(sys, "argv", argv)
    for malformed in (json.dumps(data).replace('"schema_version": 1', '"schema_version": true, "schema_version": 1'),
                      json.dumps({**data, "schema_version": True})):
        source.write_text(malformed)
        assert triage.main() == 2
        rejected = json.loads(capsys.readouterr().out)
        assert rejected["complete"] is False
        assert rejected["prs"] == []
        assert rejected["acquisition"]["replayed"] is True


@pytest.mark.parametrize("credential_inside", [None, "GH_TOKEN", "GITHUB_TOKEN"])
def test_snapshot_export_protects_configured_credentials(credential_inside, monkeypatch, tmp_path, capsys):
    tokens = {"GH_TOKEN": "ghp_PRIMARY_TEST_SECRET", "GITHUB_TOKEN": "ghp_SECONDARY_TEST_SECRET"}
    for key, token in tokens.items():
        monkeypatch.setenv(key, token)
    record = npm(1)
    if credential_inside:
        text = json.loads(record["texts"][NPM]["head"])
        text["private_data"] = tokens[credential_inside]
        record["texts"][NPM]["head"] = json.dumps(text)
    target = tmp_path / "capture.json"
    monkeypatch.setattr(sys, "argv", ["dependabot_triage", "--snapshot-out", str(target), "--json"])
    data = snapshot(record)
    with patch.object(triage, "collect", return_value=data):
        assert triage.main() == (2 if credential_inside else 0)
    captured = capsys.readouterr()
    assert not any(token in captured.out + captured.err for token in tokens.values())
    if credential_inside:
        assert not target.exists()
        assert json.loads(captured.out)["complete"] is False
    else:
        assert target.stat().st_mode & 0o777 == 0o600
        assert json.loads(target.read_text()) == data


@pytest.mark.parametrize("case", ["irrelevant", "ref", "manifest", "error"])
def test_cli_api_boundary(case, tmp_path, monkeypatch, capsys):
    api = Api()
    credential = 'synthetic"\\\n雪\x01' if case == "manifest" else "ghp_SYNTHETIC_VALUE"
    monkeypatch.setenv("GH_TOKEN", credential)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    for pr in [*api.listed, *api.final]:
        pr.update(title=credential, body=credential)
        if case == "ref":
            pr["head"]["ref"] = "updates/" + credential
    if case == "manifest":
        api.texts[HEAD] = json.dumps({"dependencies": {"secretlint": "1.0.1"}, "note": credential})
    if case == "error":
        api.fail["pulls/1"] = triage.ReviewError(credential)
    target = tmp_path / "output.json"
    monkeypatch.setattr(sys, "argv", ["triage", "--repo", REPO, "--json", "--snapshot-out", str(target)])
    with patch.object(triage, "ReadOnlyGitHub", return_value=api):
        code = triage.main()
    out, err = capsys.readouterr()
    assert not err and "SYNTHETIC" not in out and "synthetic" not in out
    report = json.loads(out)
    if case == "irrelevant":
        assert code == 0 and report["complete"]
        assert "SYNTHETIC" not in target.read_text()
    else:
        assert code == 2 and not report["complete"] and not report["prs"]
        assert not target.exists()


def classify_actions(*pairs, tags=None):
    row = evidence(1, ACTION, *pairs[0], pairs[0][0], changed_files=len(pairs))
    for index, (old, new) in enumerate(pairs[1:]):
        path = f".github/workflows/other{index}.yaml"
        row["files"].append(file(path))
        row["texts"][path] = dict(origin=old, head=new, develop=old)
    return report(row, tags=tags)["prs"][0]


@pytest.mark.parametrize("version,kind,ok", [
    ("1.0.1", "patch", True), ("1.1.0", "minor", True), ("2.0.0", "major", True),
    ("0.9.0", "downgrade", False), ("2.0.0-rc.1", "prerelease", False),
])
def test_workflow_pairs(version, kind, ok):
    tags = {"example/linter@v1.0.0": {"sha": ORIGIN}, f"example/linter@v{version}": {"sha": HEAD}}
    pair = workflow(ORIGIN), workflow(HEAD, version="v" + version)
    bare = tuple(x.split("  #")[0] + "\n" for x in pair)
    row = classify_actions(bare, pair, tags=tags)
    assert triage.workflow_versions_only(row) is ok
    assert [d["update_type"] for d in row["dependencies"]] == [kind, kind]
    assert row["risk"] == "human_review"
    tags["example/linter@v3.0.0"] = {"sha": HEAD}
    conflict = (pair[0], workflow(HEAD, version="v3.0.0"))
    assert not triage.workflow_versions_only(classify_actions(bare, pair, conflict, tags=tags))
    for invalid in ({"sha": DEVELOP}, {"error": "unavailable"}):
        tags[f"example/linter@v{version}"] = invalid
        assert not triage.workflow_versions_only(classify_actions(bare, pair, tags=tags))
    assert not triage.workflow_versions_only(classify_actions(bare))


def test_order_and_scope():
    tags = {f"owner/{a}@v0.1.{i}": {"sha": sha} for a in "ab" for i, sha in enumerate((ORIGIN, HEAD))}
    def steps(pin, version, names):
        return "jobs:\n  lint:\n    steps:\n" + "".join(
            f"      - uses: owner/{a}/path@{pin}  # v0.1.{version}\n" for a in names)
    old, new = steps(ORIGIN, 0, "ab"), steps(HEAD, 1, "ab")
    row = classify_actions((old, new), tags=tags)
    assert triage.workflow_versions_only(row) and all(d["zero_major"] for d in row["dependencies"])
    assert row["risk"] == "human_review"
    for changed in [steps(HEAD, 1, names) for names in ("ba", "a", "abc")] + [
        new.replace("/path", "/other"), new.replace("  #", " #"), new.replace("# v", "#  v"),
        new + "# changed\n", new + "\n", new.replace("owner/", "other/"),
        *(new + f"        {key}: changed\n" for key in ("permissions", "run", "if", "needs", "env", "with")),
    ]:
        assert not triage.workflow_versions_only(classify_actions((old, changed), tags=tags))
    for suffix in ("        with: {a: 1, a: 2}", "        env: &x {a: 1}", "        env: !!str value"):
        with pytest.raises(jev.ReviewError):
            manifest.workflow(new + suffix)


@pytest.mark.parametrize("status", ["added", "removed", "renamed"])
def test_workflow_file_operations(status):
    old, new = workflow(ORIGIN), workflow(HEAD, version="v1.0.1")
    raw = evidence(1, ACTION, old, new, old)
    raw["files"][0]["status"] = status
    if status == "renamed":
        raw["files"][0]["previous_filename"] = ".github/workflows/old.yml"
        raw["texts"] = {}
    else:
        raw["texts"][ACTION]["origin" if status == "added" else "head"] = None
    assert not triage.workflow_versions_only(report(raw)["prs"][0])


def test_unverified_pair_scope():
    pair = workflow(ORIGIN), workflow(HEAD, version="v1.0.1")
    tags = {"example/linter@v1.0.0": {"sha": ORIGIN}, "example/linter@v1.0.1": {"sha": HEAD}}
    bare = tuple(x.split("  #")[0] + "\n" for x in pair)
    for other in (tuple(x.replace("linter@", "linter/sub@") for x in bare),
                  (bare[0].replace(ORIGIN, DEVELOP), bare[1]),
                  (bare[0], bare[1].replace(HEAD, DEVELOP)),
                  (pair[0], pair[1].replace("1.0.1", "1.0.0"))):
        assert not triage.workflow_versions_only(classify_actions(pair, other, tags=tags))
    raw = evidence(1, ACTION, *pair, pair[0])
    raw["errors"] = ["incomplete comparison"]
    assert not triage.workflow_versions_only(report(raw, tags=tags)["prs"][0])
