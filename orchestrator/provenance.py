"""Push provenance and ruleset pin (T-004 Stage 2, blockers R-1 and R-2).

R-1. Whether the reviewer's GitHub App can push cannot be read with
read-only access, and Codex advertises that it can "update the PR", so write
access must be assumed. This module does not claim otherwise. Instead it
checks who actually pushed: the complete push history of the PR's head
branch (``GET /repos/{repo}/activity?ref=refs/heads/<branch>``) must show
only the pinned implementer identity, a single branch creation, no force
push or deletion, an unbroken before/after chain, and the current head as
the newest state. Any push by the reviewer, the owner or anyone else blocks,
so content pushed by a writing reviewer can never reach an accepted head.

R-2. The ruleset bypass list is not visible to read-only tokens. The owner
checks it in the repository settings before approving the Stage 2 pull
request; this module pins that ruleset's id and ``updated_at`` and requires,
on every run, that the ruleset is unchanged and active, that the reading
identity can never bypass it, that a returned bypass list is empty, and
that the ``pull_request`` and ``required_status_checks`` rules on ``main``
come from it. Any change to the ruleset blocks until a reviewed pull
request re-pins it after a new owner check. The pin detects changes after
the owner's check; it cannot prove the owner's check itself.

The functions are pure; the adapter reads the facts.
"""

import re

# Pinned identities and ruleset (reviewed constants; change only in a
# reviewed pull request after a new owner check).
IMPLEMENTER_LOGIN = "forclaudeacc-maker"
IMPLEMENTER_ID = 359213492
RULESET_ID = 27709028                       # "Protect main"
RULESET_UPDATED_AT = "2026-11-20T21:39:01.188Z"
PINNED_RULE_TYPES = ("pull_request", "required_status_checks")

SHA = re.compile(r"[0-9a-f]{40}")
ZERO_SHA = "0" * 40
TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z")
ACCEPTED_ACTIVITY = frozenset({"push", "branch_creation"})


def activity_path(repo, branch):
    """The activity history request for one branch, newest first."""
    from urllib.parse import quote
    return f"/repos/{repo}/activity?ref={quote('refs/heads/' + branch, safe='')}&direction=desc"


def push_problem(activity, branch, head, implementer_login=IMPLEMENTER_LOGIN,
                 implementer_id=IMPLEMENTER_ID):
    """'' if every push to ``branch`` is the implementer's and the history
    is complete and ends at ``head``; otherwise the reason (criterion 2.1)."""
    if not isinstance(activity, list) or not activity:
        return "branch push history is missing"
    if not all(isinstance(a, dict) for a in activity):
        return "branch push history is malformed"
    ref = f"refs/heads/{branch}"
    ids = set()
    for a in activity:
        kind = a.get("activity_type")
        if kind in ("force_push", "branch_deletion"):
            return f"branch history contains a {kind}"
        if kind not in ACCEPTED_ACTIVITY:
            return f"branch history contains an unexpected {kind!r} record"
        actor = a.get("actor")
        if (not isinstance(actor, dict) or actor.get("login") != implementer_login
                or type(actor.get("id")) is not int or actor.get("id") != implementer_id
                or actor.get("type") != "User"):
            return "a push to the branch was not made by the pinned implementer"
        if a.get("ref") != ref:
            return "branch history names another ref"
        aid = a.get("id")
        if type(aid) is not int or aid in ids:
            return "branch history has invalid or duplicate ids"
        ids.add(aid)
        if not isinstance(a.get("timestamp"), str) or not TIMESTAMP.fullmatch(a["timestamp"]):
            return "branch history has invalid times"
        if not isinstance(a.get("after"), str) or not SHA.fullmatch(a["after"]):
            return "branch history has invalid commits"
        if not isinstance(a.get("before"), str) or not SHA.fullmatch(a["before"]):
            return "branch history has invalid commits"
    # Newest first: times never increase, and each record continues the next
    # older one, so a missing record breaks the chain.
    for newer, older in zip(activity, activity[1:]):
        if newer["timestamp"] < older["timestamp"]:
            return "branch history is not in order"
        if newer["before"] != older["after"]:
            return "branch history is incomplete (broken before/after chain)"
    creations = [a for a in activity if a["activity_type"] == "branch_creation"]
    if len(creations) != 1 or activity[-1] is not creations[0]:
        return "branch history has no single, oldest branch creation"
    if creations[0]["before"] != ZERO_SHA:
        return "branch creation record is malformed"
    if activity[0]["after"] != head:
        return "the newest push to the branch is not the pull request head"
    return ""


def ruleset_problem(ruleset, rules, ruleset_id=RULESET_ID, updated_at=RULESET_UPDATED_AT):
    """'' if the pinned ruleset is unchanged and governs main (criterion 2.4)."""
    if not isinstance(ruleset, dict):
        return "pinned ruleset could not be read"
    if type(ruleset.get("id")) is not int or ruleset.get("id") != ruleset_id:
        return "pinned ruleset id does not match"
    if ruleset.get("enforcement") != "active":
        return "pinned ruleset is not active"
    if ruleset.get("updated_at") != updated_at:
        return "pinned ruleset changed since the owner's check (updated_at differs)"
    if ruleset.get("current_user_can_bypass") != "never":
        return "the reading identity can bypass the pinned ruleset"
    if "bypass_actors" in ruleset and ruleset["bypass_actors"] != []:
        return "pinned ruleset has bypass actors"
    if not isinstance(rules, list) or not all(isinstance(r, dict) for r in rules):
        return "rules for main are malformed"
    for kind in PINNED_RULE_TYPES:
        found = [r for r in rules if r.get("type") == kind]
        if not found:
            return f"main has no {kind} rule"
        if any(type(r.get("ruleset_id")) is not int or r.get("ruleset_id") != ruleset_id
               for r in found):
            return f"a {kind} rule for main does not come from the pinned ruleset"
    return ""
