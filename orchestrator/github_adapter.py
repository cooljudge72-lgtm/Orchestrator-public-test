"""Read-only GitHub adapter for the T-003 orchestration loop (Stage 3).

It reads one pull request's facts from GitHub and decides, fail closed, what
the loop may do next. It never writes to GitHub: every request goes through
``ReadOnlyGitHub``, which allows only GET plus one fixed, read-only GraphQL
query that reads comment and review edit provenance (criterion 3.9). It never
approves, merges, pushes, edits rulesets, deletes refs or starts agents. Its
only outputs are a decision and idempotent *requests* (ask the implementer for
a fix, notify the owner) that a caller may act on.

Reused unchanged from ``lockcheck.pilot_status``: claim provenance, ruleset,
allowed paths, trusted CI and PR snapshot consistency. Added here (T-003
Stage 3 criteria 3.1-3.8): Codex verdicts read directly from the configured
reviewer identity, exact head binding with "after the head became current",
A->B->A protection, the revision cap, the owner approval gate precondition,
the ``orchestrator-paused`` kill switch (checked on both PR snapshots), the
single-task boundary (T-003 only), complete head-change history from the PR
timeline, and a restart-safe two-phase action ledger keyed per head
(at-least-once delivery; receivers deduplicate by action key).

T-004 Stage 1 (blocker G-1): the task is a parameter (``task_id``, default
``T-003``; one task per run), and the stage-scope gate of
``orchestrator.stage_scope`` runs on the same snapshot after the reused
``pilot-status`` checks and before any reviewer evidence is read: the owner's
``ORCHESTRATOR-STAGE`` declarations must be valid and never decrease, and the
changed paths must lie in stages 1..N with at least one in stage N.

T-004 Stage 2 (blockers R-1, R-2), from ``orchestrator.provenance``: every
push to the PR branch must be the pinned implementer's (complete activity
history, unbroken chain, newest state is the head), and the pinned ``main``
ruleset must be unchanged (id, ``updated_at``), active, not bypassable by
the reading identity, and the source of the pull-request and status-check
rules. Whether the reviewer's App could push is still not readable; a push
by it, or by anyone but the implementer, blocks.

Limits (documented, not hidden): reviewer identity is GitHub's account data
for the bot (login, id, type), not a cryptographic signature; whether the
reviewer's GitHub App installation could push cannot be read with read-only
access, so the adapter checks only collaborator permission and commit
authorship; the ruleset bypass list is not visible to read-only calls.
"""

import hashlib
import json
import os
import re
import urllib.error
import urllib.parse
from dataclasses import dataclass

from lockcheck import pilot_status
from lockcheck.github_api import paginate
from orchestrator import provenance, stage_scope

PUBLIC_REPOSITORY = "cooljudge72-lgtm/Orchestrator-public-test"
TASK_ID = "T-003"                       # default task (T-004 criterion 1.6)
TASK_BRANCH = "pilot/T-003"
CLAIM_REF = "refs/lockcheck/task-T-003"
TASK_PATTERN = re.compile(r"T-\d{3}")
# Timeline events that rewrite or detach the PR head; any of them blocks,
# because restoring an earlier head (A->B->A) always needs one of them.
HEAD_REWRITE_EVENTS = frozenset({"head_ref_force_pushed", "head_ref_deleted",
                                 "head_ref_restored", "reopened"})
REPOSITORY_OWNER = "cooljudge72-lgtm"
IMPLEMENTER_LOGIN = provenance.IMPLEMENTER_LOGIN
IMPLEMENTER_ID = provenance.IMPLEMENTER_ID
PAUSE_LABEL = "orchestrator-paused"
MAX_PRIOR_HEADS = 10

PAUSED, BLOCKED, WAITING = "PAUSED", "BLOCKED", "WAITING"
NEEDS_REVIEW, NEEDS_REVISION, READY = "NEEDS_REVIEW", "NEEDS_REVISION", "READY_FOR_OWNER"
REQUEST_FIX, NOTIFY_OWNER_READY = "REQUEST_FIX", "NOTIFY_OWNER_READY"

SHA = re.compile(r"[0-9a-f]{40}")
TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
STATE_MARKER = re.compile(r"<!-- codex-review-state:v1 (\{.*?\}) -->", re.S)
STATE_TOKEN = "codex-review-state:v1"
RECEIPT_MARKER = "<!-- codex-review-receipt:v1 -->"
NO_FINDINGS = "Didn't find any major issues"
REVIEWED_COMMIT = re.compile(r"\*\*Reviewed commit:\*\* `([0-9a-f]{7,40})`")


# Criterion 3.9: the ONLY non-GET request the adapter may send. A fixed,
# read-only GraphQL query (no mutation, no subscription); only the typed
# variables owner, name and number. It reads the edit provenance of the PR's
# issue comments and reviews. Connections are read once with first: 100;
# any further page means completeness cannot be shown, and the adapter blocks.
GRAPHQL_PATH = "/graphql"
_ACTOR = "__typename login ... on Bot { databaseId } ... on User { databaseId }"
_EDITABLE = ("totalCount pageInfo { hasNextPage } nodes { databaseId author { %s } "
             "lastEditedAt editor { %s } userContentEdits(first: 100) { totalCount "
             "pageInfo { hasNextPage } nodes { editor { %s } } } }") % (_ACTOR, _ACTOR, _ACTOR)
EDIT_PROVENANCE_QUERY = (
    "query EditProvenance($owner: String!, $name: String!, $number: Int!) { "
    "repository(owner: $owner, name: $name) { pullRequest(number: $number) { "
    "comments(first: 100) { " + _EDITABLE + " } "
    "reviews(first: 100) { " + _EDITABLE + " } } } }")


@dataclass(frozen=True)
class Reviewer:
    login: str
    id: int
    type: str = "Bot"


CODEX_REVIEWER = Reviewer("chatgpt-codex-connector[bot]", 199175422)


@dataclass(frozen=True)
class Action:
    kind: str
    key: str          # idempotency key: one per (kind, repository, PR, head)
    head_sha: str
    sources: tuple    # GitHub ids the action is derived from


@dataclass(frozen=True)
class Decision:
    status: str
    reasons: tuple
    head_sha: str = ""
    actions: tuple = ()


class ReadOnlyViolation(RuntimeError):
    """Something tried to send a non-GET request through the adapter."""


def _graphql_body_allowed(body):
    """True only for the fixed query with exactly the typed variables."""
    if not isinstance(body, dict) or set(body) != {"query", "variables"}:
        return False
    if body["query"] is not EDIT_PROVENANCE_QUERY and body["query"] != EDIT_PROVENANCE_QUERY:
        return False
    variables = body["variables"]
    return (isinstance(variables, dict) and set(variables) == {"owner", "name", "number"}
            and type(variables["owner"]) is str and type(variables["name"]) is str
            and type(variables["number"]) is int and variables["number"] > 0)


class ReadOnlyGitHub:
    """Wraps a GitHub client: GET only, plus the one fixed GraphQL query (3.9)."""

    def __init__(self, client):
        self._client = client

    def request(self, method, path, body=None):
        if method == "GET" and body is None:
            return self._client.request("GET", path)
        if method == "POST" and path == GRAPHQL_PATH and _graphql_body_allowed(body):
            return self._client.request("POST", GRAPHQL_PATH, body)
        raise ReadOnlyViolation("the GitHub adapter is read-only")

    def call(self, method, path, body=None):
        return self.request(method, path, body)[0]


# -- fact collection (read-only) ---------------------------------------------


def fetch_facts(client, number, *, repo=PUBLIC_REPOSITORY, owner=REPOSITORY_OWNER,
                reviewer=CODEX_REVIEWER):
    """All facts for one PR snapshot. Errors propagate; ``evaluate`` blocks."""
    gh = ReadOnlyGitHub(client)
    facts = pilot_status.fetch_facts(gh, repo, owner, number)
    facts["reviews"] = paginate(gh, f"/repos/{repo}/pulls/{number}/reviews")
    facts["pr_commits"] = paginate(gh, f"/repos/{repo}/pulls/{number}/commits")
    facts["pr_timeline"] = paginate(gh, f"/repos/{repo}/issues/{number}/timeline")
    branch = urllib.parse.quote(pilot_status._get(facts.get("pr"), "head", "ref") or "", safe="")
    facts["branch_ci_runs"] = paginate(
        gh, f"/repos/{repo}/actions/workflows/tests.yml/runs?event=pull_request&branch={branch}",
        key="workflow_runs")
    # T-004 Stage 2: who pushed to the branch, and the pinned main ruleset.
    head_ref = pilot_status._get(facts.get("pr"), "head", "ref") or ""
    facts["branch_activity"] = paginate(gh, provenance.activity_path(repo, head_ref))
    facts["ruleset"] = gh.call("GET", f"/repos/{repo}/rulesets/{provenance.RULESET_ID}")
    try:
        perm = gh.call("GET", f"/repos/{repo}/collaborators/{reviewer.login}/permission")
        facts["reviewer_permission"] = (perm or {}).get("permission")
    except urllib.error.HTTPError as err:
        if err.code != 404:
            raise
        facts["reviewer_permission"] = "none"          # not a collaborator
    head = pilot_status._get(facts.get("pr"), "head", "sha") or ""
    history, problem = reviewed_history(facts, reviewer)
    facts["compare"] = {}
    if not problem and SHA.fullmatch(head):
        prior = sorted({sha for _, sha in history if sha != head})
        if len(prior) > MAX_PRIOR_HEADS:
            raise RuntimeError("too many previously reviewed heads")
        for sha in prior:
            data = gh.call("GET", f"/repos/{repo}/compare/{sha}...{head}")
            facts["compare"][sha] = (data or {}).get("status")
    owner_name, _, repo_name = repo.partition("/")
    facts["edit_provenance"] = gh.call("POST", GRAPHQL_PATH, {
        "query": EDIT_PROVENANCE_QUERY,
        "variables": {"owner": owner_name, "name": repo_name, "number": number}})
    # T-004 Stage 1: the comments again, after the GraphQL read (GET only), so
    # an edit between the reads is seen even within one second.
    facts["comments_recheck"] = paginate(gh, f"/repos/{repo}/issues/{number}/comments")
    facts["pr_recheck"] = gh.call("GET", f"/repos/{repo}/pulls/{number}")
    return facts


# -- evaluation (pure) -------------------------------------------------------


def _is_reviewer(user, reviewer):
    return (isinstance(user, dict) and user.get("login") == reviewer.login
            and user.get("id") == reviewer.id and user.get("type") == reviewer.type)


def _time(value):
    return value if isinstance(value, str) and TIMESTAMP.fullmatch(value) else None


def reviewed_history(facts, reviewer):
    """(time, full SHA) of every reviewer verdict, or (None, problem)."""
    head = pilot_status._get(facts.get("pr"), "head", "sha") or ""
    reviews = [r for r in facts.get("reviews") or [] if _is_reviewer(r.get("user"), reviewer)]
    known = {c.get("sha") for c in facts.get("pr_commits") or [] if isinstance(c, dict)}
    known |= {r.get("commit_id") for r in reviews} | {head}
    known = {s for s in known if isinstance(s, str) and SHA.fullmatch(s)}
    history = []
    for r in reviews:
        when, sha = _time(r.get("submitted_at")), r.get("commit_id")
        if not when or not (isinstance(sha, str) and SHA.fullmatch(sha)):
            return None, "reviewer review has no valid time or commit"
        history.append((when, sha))
    for c in facts.get("comments") or []:
        body = c.get("body") if isinstance(c, dict) else None
        if not _is_reviewer(c.get("user") if isinstance(c, dict) else None, reviewer):
            continue
        if not isinstance(body, str) or RECEIPT_MARKER not in body:
            continue
        bindings, when = REVIEWED_COMMIT.findall(body), _time(c.get("created_at"))
        if len(bindings) != 1 or not when:
            return None, "reviewer receipt does not have exactly one reviewed commit and a time"
        matches = [s for s in known if s.startswith(bindings[0])]
        if len(matches) != 1:
            return None, "reviewer receipt names an unknown or ambiguous commit"
        history.append((when, matches[0]))
    return sorted(history), ""


def _no_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key in reviewer state")
        result[key] = value
    return result


def _actor_is_reviewer(actor, reviewer):
    """GraphQL actor equals the pinned reviewer (Bot type, database id, login)."""
    if not isinstance(actor, dict):
        return False
    login = actor.get("login")
    bare = reviewer.login[:-len("[bot]")] if reviewer.login.endswith("[bot]") else reviewer.login
    return (actor.get("__typename") == reviewer.type and actor.get("databaseId") == reviewer.id
            and login in (reviewer.login, bare))


def _connection(conn):
    """Nodes of a complete GraphQL connection, or None if not provably complete."""
    if not isinstance(conn, dict):
        return None
    nodes, page, total = conn.get("nodes"), conn.get("pageInfo"), conn.get("totalCount")
    if (not isinstance(nodes, list) or not all(isinstance(n, dict) for n in nodes)
            or not isinstance(page, dict) or page.get("hasNextPage") is not False
            or type(total) is not int or total != len(nodes)):
        return None
    return nodes


def _edit_provenance_problem(f, reviewer):
    """Criterion 3.10: every reviewer comment/review is unedited or edited only
    by the reviewer, shown by a complete edit history. '' if satisfied."""
    data = f.get("edit_provenance")
    if not isinstance(data, dict) or data.get("errors") is not None:
        return "edit provenance could not be read"
    pull = pilot_status._get(data, "data", "repository", "pullRequest")
    if not isinstance(pull, dict):
        return "edit provenance could not be read"
    records = {}
    for kind in ("comments", "reviews"):
        nodes = _connection(pull.get(kind))
        if nodes is None:
            return f"edit provenance of {kind} is incomplete"
        for node in nodes:
            records[(kind, node.get("databaseId"))] = node
    evidence = [("comments", c) for c in f.get("comments") or []] + \
               [("reviews", r) for r in f.get("reviews") or []]
    # Snapshot consistency: REST and GraphQL are read at different moments.
    # The reviewer's items must be exactly the same set in both, so a review
    # posted (or a comment added) between the two reads blocks.
    rest_ids = {(kind, item.get("id")) for kind, item in evidence
                if _is_reviewer(item.get("user"), reviewer)}
    graph_ids = {key for key, node in records.items()
                 if _actor_is_reviewer(node.get("author"), reviewer)}
    if rest_ids != graph_ids:
        return "reviewer evidence differs between the REST and GraphQL snapshots"
    for kind, item in evidence:
        if not _is_reviewer(item.get("user"), reviewer):
            continue
        node = records.get((kind, item.get("id")))
        if node is None or not _actor_is_reviewer(node.get("author"), reviewer):
            return "reviewer evidence has no matching provenance record"
        if kind == "comments":
            # The comment text read through REST must be the latest version
            # covered by the edit history: an edit after the REST read, or a
            # REST edit the history does not show, blocks.
            created, updated = _time(item.get("created_at")), _time(item.get("updated_at"))
            last = node.get("lastEditedAt")
            if not created or not updated:
                return "reviewer comment has no valid REST times"
            if last is not None and (_time(last) is None or last > updated):
                return "reviewer comment was edited after the REST snapshot"
            if updated != created and last is None:
                return "reviewer comment edit is missing from the edit history"
        edits = _connection(node.get("userContentEdits"))
        if edits is None:
            return "reviewer evidence has an incomplete edit history"
        edited = node.get("lastEditedAt") is not None
        if edited and not _actor_is_reviewer(node.get("editor"), reviewer):
            return "reviewer evidence was edited by another or unknown identity"
        if not edited and (node.get("editor") is not None or edits):
            return "reviewer evidence has inconsistent edit provenance"
        if any(not _actor_is_reviewer(e.get("editor"), reviewer) for e in edits):
            return "reviewer evidence was edited by another or unknown identity"
    return ""


def _review_state(facts, reviewer):
    """The reviewer's summary state comment: (comment, code_review) or problem."""
    tokens, found = 0, []
    for c in facts.get("comments") or []:
        if not isinstance(c, dict) or not _is_reviewer(c.get("user"), reviewer):
            continue
        body = c.get("body") or ""
        tokens += body.count(STATE_TOKEN)   # every marker, whatever its payload
        for raw in STATE_MARKER.findall(body):
            found.append((c, raw))
    if tokens == 0:
        return None, None, ""
    if tokens != 1:
        return None, None, "more than one reviewer state marker"
    if len(found) != 1:
        return None, None, "reviewer state marker is malformed"
    comment, raw = found[0]
    try:
        state = json.loads(raw, object_pairs_hook=_no_duplicate_keys)
    except ValueError:
        return None, None, "reviewer state is not valid JSON or has duplicate keys"
    code = state.get("code_review") if isinstance(state, dict) else None
    if not isinstance(code, dict):
        return None, None, "reviewer state has no code review"
    return comment, code, ""


def _is_no_findings_receipt(comment, reviewer, head):
    if not isinstance(comment, dict) or not _is_reviewer(comment.get("user"), reviewer):
        return False
    body = comment.get("body")
    if not isinstance(body, str) or RECEIPT_MARKER not in body or NO_FINDINGS not in body:
        return False
    bindings = REVIEWED_COMMIT.findall(body)
    return len(bindings) == 1 and head.startswith(bindings[0])


def _head_seen_at(facts, repo, pr):
    head, branch = pr["head"]["sha"], pr["head"]["ref"]
    times = [r.get("created_at") for r in facts.get("ci_runs") or []
             if isinstance(r, dict)
             and pilot_status._norm_path(r.get("path"), repo) == pilot_status.TESTS_WORKFLOW
             and r.get("event") == "pull_request" and r.get("head_sha") == head
             and r.get("head_branch") == branch]
    times = [_time(t) for t in times]
    if not times or None in times:
        return None
    return min(times)


def _labels(pr):
    labels = (pr or {}).get("labels")
    if not isinstance(labels, list) or not all(isinstance(l, dict) for l in labels):
        return None
    return frozenset(l.get("name") for l in labels)


def _head_history_problem(f, repo, pr, head):
    """Authoritative, complete head-change history, or the reason it fails.

    Restoring an earlier head (A->B->A) always needs a non-fast-forward head
    change, which GitHub records in the PR timeline; this holds even when the
    intermediate head was never reviewed or tested. Completeness: the
    timeline's commit events must equal the PR's complete commit list, and the
    head must be the last PR commit.
    """
    timeline, commits = f.get("pr_timeline"), f.get("pr_commits")
    if not isinstance(timeline, list) or not all(isinstance(e, dict) for e in timeline):
        return "pull request timeline is missing or malformed"
    if any(e.get("event") in HEAD_REWRITE_EVENTS for e in timeline):
        return "pull request head was rewritten, deleted or reopened (A->B->A risk)"
    shas = [c.get("sha") for c in commits]
    if not shas or shas[-1] != head or len(set(shas)) != len(shas):
        return "head is not the last pull request commit"
    committed = [e.get("sha") for e in timeline if e.get("event") == "committed"]
    if len(set(committed)) != len(committed) or set(committed) != set(shas):
        return "timeline commits do not match the pull request commits (history incomplete)"
    # Defence in depth: no trusted CI run for another head after this head.
    runs = [r for r in f.get("branch_ci_runs") or [] if isinstance(r, dict)
            and pilot_status._norm_path(r.get("path"), repo) == pilot_status.TESTS_WORKFLOW
            and r.get("event") == "pull_request" and r.get("head_branch") == pr["head"]["ref"]]
    if not isinstance(f.get("branch_ci_runs"), list) or not runs:
        return "branch CI history is missing"
    times = [(_time(r.get("created_at")), r.get("head_sha")) for r in runs]
    if any(t is None for t, _ in times):
        return "branch CI history has invalid times"
    mine = [t for t, sha in times if sha == head]
    if not mine:
        return "branch CI history has no run for the head"
    if any(sha != head and t > min(mine) for t, sha in times):
        return "a CI run for another head is newer than this head (A->B->A)"
    return ""


def _approval_gate(rules):
    for rule in rules if isinstance(rules, list) else []:
        if isinstance(rule, dict) and rule.get("type") == "pull_request":
            p = rule.get("parameters") or {}
            count = p.get("required_approving_review_count")
            if (isinstance(count, int) and not isinstance(count, bool) and count >= 1
                    and p.get("dismiss_stale_reviews_on_push") is True
                    and p.get("require_last_push_approval") is True):
                return ""
    return "main does not require a fresh approval (approval gate precondition)"


def _key(*parts):
    return hashlib.sha256("\x1f".join(str(p) for p in parts).encode("utf-8")).hexdigest()


def evaluate(facts, *, repo=PUBLIC_REPOSITORY, owner=REPOSITORY_OWNER,
             reviewer=CODEX_REVIEWER, implementer=IMPLEMENTER_LOGIN, task_id=TASK_ID,
             implementer_id=IMPLEMENTER_ID):
    """Pure, fail-closed decision for one PR snapshot of task ``task_id``."""
    try:
        return _evaluate(facts, repo, owner, reviewer, implementer, task_id, implementer_id)
    except Exception as exc:  # malformed facts never raise past this point
        return Decision(BLOCKED, (f"malformed facts: {type(exc).__name__}",))


def _comment_records(f):
    """Complete GraphQL edit records of the PR's comments, or None."""
    data = f.get("edit_provenance")
    if not isinstance(data, dict) or data.get("errors") is not None:
        return None
    pull = pilot_status._get(data, "data", "repository", "pullRequest")
    return _connection(pull.get("comments")) if isinstance(pull, dict) else None


def _evaluate(f, repo, owner, reviewer, implementer, task_id, implementer_id):
    def blocked(reason):
        return Decision(BLOCKED, (reason,), head)

    head = ""
    if not isinstance(f, dict) or f.get("error"):
        return blocked("facts could not be read")
    if repo != PUBLIC_REPOSITORY or f.get("repo") != PUBLIC_REPOSITORY or f.get("owner") != owner:
        return blocked("not the public test repository")
    pr = f.get("pr")
    head = pilot_status._get(pr, "head", "sha") or ""
    for name in ("comments", "reviews", "pr_commits"):
        items = f.get(name)
        if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
            return blocked(f"{name} are missing or malformed")
    first, last = _labels(pr), _labels(f.get("pr_recheck"))
    if (first is not None and PAUSE_LABEL in first) or (last is not None and PAUSE_LABEL in last):
        return Decision(PAUSED, (f"pull request carries the {PAUSE_LABEL!r} label",), head)
    if first is None or last is None or first != last:
        return blocked("pull request labels are missing or changed while facts were collected")

    # Single task (3.1; T-004 1.6): only the configured task, its canonical
    # branch and its claim.
    if not isinstance(task_id, str) or not TASK_PATTERN.fullmatch(task_id):
        return blocked("configured task id is invalid")
    branch, claim = f"pilot/{task_id}", f"refs/lockcheck/task-{task_id}"
    task = f.get("task")
    if (not isinstance(task, dict) or task.get("task_id") != task_id
            or task.get("branch") != branch
            or pilot_status._get(pr, "head", "ref") != branch
            or pilot_status._get(f.get("claim_ref"), "ref") != claim):
        return blocked(f"not the {task_id} task, branch and claim")

    # Existing pilot-status checks: claim provenance (3.1), ruleset, allowed
    # paths, trusted CI, PR snapshot consistency. Owner verdict comments only
    # ever make the result more conservative.
    base, reasons, _ = pilot_status.evaluate(f)
    if base == pilot_status.BLOCKED:
        return blocked(reasons[0] if reasons else "pilot-status checks failed")
    problem = _approval_gate(f.get("rules"))
    if problem:
        return blocked(problem)
    # Ruleset pin (T-004 R-2).
    problem = provenance.ruleset_problem(f.get("ruleset"), f.get("rules"))
    if problem:
        return blocked(f"ruleset: {problem}")

    # Stage scope (T-004 G-1): on the same snapshot, after the file and
    # comment lists were proven complete above, before any reviewer evidence.
    records = _comment_records(f)
    if records is None:
        return blocked("edit provenance of comments is incomplete")
    _, problem = stage_scope.stage_scope_problem(
        task, f.get("files"), f.get("comments"), records, owner, task_id,
        comments_recheck=f.get("comments_recheck"))
    if problem:
        return blocked(f"stage scope: {problem}")

    # Reviewer provenance (3.2).
    pr_author = pilot_status._get(pr, "user", "login")
    if reviewer.login in (implementer, owner, pr_author):
        return blocked("reviewer identity equals the implementer, owner or PR author")
    if f.get("reviewer_permission") not in ("none", "read"):
        return blocked("reviewer identity can push to this repository")
    commits = f.get("pr_commits")
    if not isinstance(commits, list) or len(commits) != pr.get("commits"):
        return blocked("pull request commit list is incomplete")
    for c in commits:
        logins = {pilot_status._get(c, "author", "login"), pilot_status._get(c, "committer", "login")}
        if reviewer.login in logins:
            return blocked("a pull request commit is attributed to the reviewer")

    # Push provenance (T-004 R-1, 2.2): only the implementer ever pushed to
    # the branch, the history is complete, and it ends at the head. Even if
    # the reviewer's App can write, nothing it pushed reaches an accepted head.
    problem = provenance.push_problem(f.get("branch_activity"), branch, head,
                                      implementer, implementer_id)
    if problem:
        return blocked(f"push provenance: {problem}")

    # Edit provenance of reviewer evidence (3.9, 3.10).
    problem = _edit_provenance_problem(f, reviewer)
    if problem:
        return blocked(problem)

    if base == pilot_status.WAITING:
        return Decision(WAITING, tuple(reasons), head)
    if base == pilot_status.NEEDS_REVISION:
        return Decision(NEEDS_REVISION, tuple(reasons), head)       # CI failed or owner verdict

    # A->B->A (3.4): authoritative head history, then reviewed heads.
    problem = _head_history_problem(f, repo, pr, head)
    if problem:
        return blocked(problem)
    history, problem = reviewed_history(f, reviewer)
    if problem:
        return blocked(problem)
    first = min((t for t, s in history if s == head), default=None)
    if first is not None and any(s != head and t > first for t, s in history):
        return blocked("head was reviewed before another head (A->B->A)")
    for sha in {s for _, s in history if s != head}:
        if (f.get("compare") or {}).get(sha) != "ahead":
            return blocked("head does not descend from a previously reviewed head")

    # Revision cap (3.8): distinct heads with reviewer findings.
    reviews = [r for r in f.get("reviews") or [] if _is_reviewer(r.get("user"), reviewer)]
    rounds = len({r["commit_id"] for r in reviews})
    limit = (f.get("task") or {}).get("max_revision_rounds")
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 0:
        return blocked("task has no valid max_revision_rounds")
    if rounds > limit:
        return blocked(f"revision rounds exceeded ({rounds}/{limit})")

    # Exact head binding (3.3) and verdict parsing (3.6).
    seen = _head_seen_at(f, repo, pr)
    if seen is None:
        return Decision(WAITING, ("head has no trusted CI run time yet",), head)
    comment, code, problem = _review_state(f, reviewer)
    if problem:
        return blocked(problem)
    if code is None or code.get("commit_sha") != head or code.get("status") != "completed":
        return Decision(NEEDS_REVIEW, ("no completed reviewer verdict for the head",), head)
    if not (_time(comment.get("updated_at")) and comment["updated_at"] > seen):
        return Decision(NEEDS_REVIEW, ("reviewer verdict predates the head",), head)
    any_f, open_f = code.get("has_any_findings"), code.get("has_unresolved_findings")
    if type(any_f) is not bool or type(open_f) is not bool or (open_f and not any_f):
        return blocked("reviewer state is malformed")
    head_reviews = [r for r in reviews if r.get("commit_id") == head
                    and _time(r.get("submitted_at")) and r["submitted_at"] > seen]
    if any_f:
        if not head_reviews:
            return Decision(NEEDS_REVIEW, ("reviewer findings not yet posted",), head)
        ids = tuple(sorted(str(r.get("id")) for r in head_reviews))
        # The key is per head, not per piece of evidence: one fix request per head.
        action = Action(REQUEST_FIX, _key(REQUEST_FIX, repo, pr["number"], head), head, ids)
        return Decision(NEEDS_REVISION, (f"reviewer requested changes (round {rounds} of {limit})",),
                        head, (action,))
    if [r for r in reviews if r.get("commit_id") == head]:
        return blocked("reviewer state says no findings but a review exists for the head")
    receipts = [c for c in f.get("comments") or []
                if _is_no_findings_receipt(c, reviewer, head)
                and _time(c.get("created_at")) and c["created_at"] > seen]
    if not receipts:
        return Decision(NEEDS_REVIEW, ("no reviewer no-findings receipt for the head",), head)
    ids = tuple(sorted(str(c.get("id")) for c in receipts)) + (str(comment.get("id")),)
    # One owner notification per head, however many receipts arrive.
    action = Action(NOTIFY_OWNER_READY, _key(NOTIFY_OWNER_READY, repo, pr["number"], head),
                    head, ids)
    return Decision(READY, ("claim, paths, CI, reviewer verdict and approval gate verified for the "
                            "head; merging needs the owner's approval",), head, (action,))


# -- restart-safe, two-phase action ledger ----------------------------------


class ActionLedger:
    """Two-phase, restart-safe record of actions: pending, then acknowledged.

    Delivery guarantee: AT-LEAST-ONCE, never exactly-once. An action is
    persisted as *pending* (durably, with fsync) before it is handed to the
    caller, and is marked *acknowledged* only when the caller reports a
    successful delivery. Until then every ``run_once`` hands it out again, so
    a crash, restart or failed delivery leads to a retry. A crash after the
    delivery but before ``acknowledge`` (or two processes delivering at the
    same time) can deliver the same action more than once: the receiver MUST
    treat ``Action.key`` as an idempotency key and ignore repeats.

    Layout: ``<directory>/pending/<key>`` and ``<directory>/acked/<key>``,
    created with O_CREAT | O_EXCL | O_NOFOLLOW, so concurrent processes on the
    same host never corrupt or lose a record; acknowledgement is recorded
    exactly once. The directory must exist and must not be a symlink.
    """

    _KEY = re.compile(r"[0-9a-f]{64}")
    _DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW

    def __init__(self, directory):
        self._root = os.open(directory, self._DIR_FLAGS)
        try:
            self._pending = self._subdir("pending")
            self._acked = self._subdir("acked")
            # Make the subdirectory entries durable before anything is issued.
            os.fsync(self._root)
        except BaseException:
            os.close(self._root)
            raise

    def _subdir(self, name):
        try:
            os.mkdir(name, 0o700, dir_fd=self._root)
        except FileExistsError:
            pass
        return os.open(name, self._DIR_FLAGS, dir_fd=self._root)

    def close(self):
        for fd in (self._pending, self._acked, self._root):
            os.close(fd)

    def _check(self, key):
        if not (isinstance(key, str) and self._KEY.fullmatch(key)):
            raise ValueError("invalid action key")

    def _create(self, dir_fd, key):
        """Durably create ``key`` in ``dir_fd``; False if it already existed."""
        created = True
        try:
            fd = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600,
                         dir_fd=dir_fd)
        except FileExistsError:
            # Existence alone is not durability: the creator may have failed
            # or not yet finished its fsync. Sync the existing record (never
            # following a symlink) and its directory before relying on it.
            created = False
            fd = os.open(key, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=dir_fd)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        os.fsync(dir_fd)
        return created

    def _exists(self, dir_fd, key):
        try:
            os.stat(key, dir_fd=dir_fd, follow_symlinks=False)
        except FileNotFoundError:
            return False
        return True

    def persist_pending(self, key):
        """Phase 1: durably record the action before it is issued (idempotent)."""
        self._check(key)
        self._create(self._pending, key)

    def is_acknowledged(self, key):
        self._check(key)
        return self._exists(self._acked, key)

    def acknowledge(self, key):
        """Phase 2: record successful delivery. True the first time, then False.

        Only a pending action can be acknowledged.
        """
        self._check(key)
        if not self._exists(self._pending, key):
            raise ValueError("action was never issued")
        return self._create(self._acked, key)

    def unacknowledged(self):
        """Keys issued but not yet acknowledged (for inspection and recovery)."""
        return sorted(k for k in os.listdir(self._pending)
                      if self._KEY.fullmatch(k) and not self._exists(self._acked, k))


def run_once(client, number, ledger, **config):
    """Fetch, evaluate and return (decision, actions_to_deliver).

    Never writes to GitHub. Every action of the current decision that is not
    yet acknowledged is persisted as pending and returned, so it is retried
    after a crash, restart or failed delivery (at-least-once). The caller
    delivers each action and then calls ``ledger.acknowledge(action.key)``;
    receivers must deduplicate by ``action.key``. Pending actions of an
    earlier head or decision are not returned. Any error while reading facts
    gives BLOCKED and returns nothing.
    """
    try:
        facts = fetch_facts(client, number, **{k: v for k, v in config.items()
                                               if k in ("repo", "owner", "reviewer")})
    except Exception as exc:
        return Decision(BLOCKED, (f"facts could not be read: {type(exc).__name__}",)), ()
    decision = evaluate(facts, **config)
    if decision.status not in (READY, NEEDS_REVISION):
        return decision, ()
    deliver = []
    try:
        for action in decision.actions:
            if ledger.is_acknowledged(action.key):
                continue
            ledger.persist_pending(action.key)  # durable before it is issued
            deliver.append(action)
    except OSError as exc:                       # not durable: issue nothing
        return Decision(BLOCKED, (f"action ledger is not durable: {type(exc).__name__}",),
                        decision.head_sha), ()
    return decision, tuple(deliver)
