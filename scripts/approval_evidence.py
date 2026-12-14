"""Inspect owner reviews independently of Jev. Never call approval APIs."""

import hashlib
from dataclasses import asdict

from . import jev_review as jev
from .dependabot_triage import ROOT, require, timestamp
from .trusted_ci import API, positive

OWNER = 113755559


def inspect(gh, target, now):
    return inspect_actor(gh, target, now, OWNER, "User", "jay34986")


def inspect_actor(gh, target, now, actor_id, kind, login):
    path = f'pulls/{target["number"]}/reviews'
    reviews = gh.pages(path)
    latest = None
    seen = set()
    for review in reviews:
        rid = positive(review["id"])
        require(rid not in seen and review["pull_request_url"] == f'{API}/pulls/{target["number"]}', "review_scope")
        seen.add(rid)
        state = review["state"]
        require(state in {"APPROVED", "COMMENTED", "DISMISSED", "CHANGES_REQUESTED", "PENDING"}, "review_state")
        if state == "CHANGES_REQUESTED":
            return {"review": "changes_requested"}
        if positive(review["user"]["id"]) != actor_id:
            continue
        require(review["user"]["type"] == kind and review["user"]["login"] == login, "owner")
        if state == "PENDING":
            return {"review": "pending"}
        when = timestamp(review["submitted_at"])
        require(when <= now and (latest is None or when > timestamp(latest["submitted_at"])), "review_order")
        latest = review
    if latest is None:
        return {"review": "owner_missing" if reviews else "missing"}
    result = dict(review_id=latest["id"], reviewer_id=actor_id, reviewer_type=kind, state=latest["state"],
                  submitted_at=latest["submitted_at"], commit_id=latest["commit_id"])
    if latest["state"] != "APPROVED":
        return dict(result, review=latest["state"].lower())
    if latest["commit_id"] != target["head_sha"]:
        return dict(result, review="stale")
    permission = gh.get(f"collaborators/{login}/permission")
    require(positive(permission["user"]["id"]) == actor_id, "permission_subject")
    if permission["permission"] not in ("admin", "write"):
        return dict(result, review="insufficient_permission")
    require(gh.pages(path) == reviews, "reviews_changed")
    return dict(result, review="current_head", permission=permission["permission"])


def match_jev(target, review, evaluation, *, options, model, workflow=".github/workflows/DependabotJevReview.yml"):
    """Proposed owner + Jev receipt format. Structural only, no live issuer yet."""
    require(review["review"] == "current_head" and positive(evaluation["review_id"]) == review["review_id"]
            and review["commit_id"] == target["head_sha"] and evaluation["target"] == target
            and all(type(evaluation["target"][k]) is type(v) for k, v in target.items()), "receipt_binding")
    digest = hashlib.sha256((ROOT / "config/jev-review.json").read_bytes()).hexdigest()
    require(evaluation["config_sha256"] == digest and evaluation["code_sha"] == target["base_sha"]
            and evaluation["workflow"] == workflow, "jev_source")
    require(evaluation["precheck"] is True and evaluation["guardrails"] is True
            and evaluation["auto_candidate"] is True, "jev_checks")
    require(isinstance(options, jev.ReviewOptions) and isinstance(model, str) and model.strip(),
            "unconfirmed_settings")
    options.validate()
    applied = evaluation["options"]
    require(isinstance(applied, dict) and applied.keys() == asdict(options).keys(), "settings")
    actual = jev.ReviewOptions(**applied)
    actual.validate()
    require(actual == options and evaluation["requested_model"] == jev.JEV_MODEL, "settings")
    decision = jev.validate_choice(evaluation["response"])
    require(decision["model"] == model, "model")
    _, gates = jev.model_gates(decision, options)
    require(all(gates.values()), "thresholds")
