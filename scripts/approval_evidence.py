"""Inspect owner reviews independently of Jev. Never call approval APIs."""

import hashlib
from decimal import Decimal

from .dependabot_triage import ROOT, require, timestamp
from .jev_review import unit_number
from .trusted_ci import API, positive

OWNER = 113755559


def inspect(gh, target, now):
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
        if positive(review["user"]["id"]) != OWNER:
            continue
        require(review["user"]["type"] == "User" and review["user"]["login"] == "jay34986", "owner")
        if state == "PENDING":
            return {"review": "pending"}
        when = timestamp(review["submitted_at"])
        require(when <= now and (latest is None or when > timestamp(latest["submitted_at"])), "review_order")
        latest = review
    if latest is None:
        return {"review": "owner_missing" if reviews else "missing"}
    result = dict(review_id=latest["id"], reviewer_id=OWNER, reviewer_type="User", state=latest["state"],
                  submitted_at=latest["submitted_at"], commit_id=latest["commit_id"])
    if latest["state"] != "APPROVED":
        return dict(result, review=latest["state"].lower())
    if latest["commit_id"] != target["head_sha"]:
        return dict(result, review="stale")
    permission = gh.get("collaborators/jay34986/permission")
    require(positive(permission["user"]["id"]) == OWNER, "permission_subject")
    if permission["permission"] not in ("admin", "write"):
        return dict(result, review="insufficient_permission")
    require(gh.pages(path) == reviews, "reviews_changed")
    return dict(result, review="current_head", permission=permission["permission"])


def match_jev(target, review, evaluation):
    """Proposed owner + Jev receipt format. Structural only, no live issuer yet."""
    require(review["review"] == "current_head" and positive(evaluation["review_id"]) == review["review_id"]
            and review["commit_id"] == target["head_sha"] and evaluation["target"] == target, "receipt_binding")
    digest = hashlib.sha256((ROOT / "config/jev-review.json").read_bytes()).hexdigest()
    require(evaluation["config_sha256"] == digest and evaluation["code_sha"] == target["base_sha"]
            and evaluation["workflow"] == ".github/workflows/DependabotJevReview.yml", "jev_source")
    require(evaluation["precheck"] is True and evaluation["guardrails"] is True
            and evaluation["decision"] == "AUTO_APPROVE" and evaluation["auto_candidate"] is True, "jev_checks")
    confidence, auto, human = (evaluation[key] for key in ("confidence", "auto_probability", "human_probability"))
    require(all(unit_number(x) for x in (confidence, auto, human)), "scores")
    require(confidence >= 0.40 and auto >= 0.60 and Decimal(str(auto)) - Decimal(str(human)) >= Decimal("0.20"),
            "thresholds")
