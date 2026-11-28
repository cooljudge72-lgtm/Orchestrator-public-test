"""Read-only GitHub adapter for the T-003 orchestration loop (Stage 3).

It reads one pull request's facts from GitHub and decides, fail closed, what
the loop may do next. It never writes to GitHub: every request goes through
``ReadOnlyGitHub``, which refuses any method other than GET. It never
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
timeline, and a restart-safe action ledger keyed per head.

Limits (documented, not hidden): reviewer identity is GitHub's account data
for the bot (login, id, type), not a cryptographic signature; whether the
reviewer's GitHub App installation could push cannot be read with read-only
access, so the adapter checks only collaborator permission and commit
authorship; the ruleset bypass list is not visible to read-only calls.
"""

import errno
import hashlib
import json
import os
import re
import urllib.error
import urllib.parse
from dataclasses import dataclass

from lockcheck import pilot_status
from lockcheck.github_api import paginate

PUBLIC_REPOSITORY = "cooljudge72-lgtm/Orchestrator-public-test"
TASK_ID = "T-003"
TASK_BRANCH = "pilot/T-003"
CLAIM_REF = "refs/lockcheck/task-T-003"
# Timeline events that rewrite or detach the PR head; any of them blocks,
# because restoring an earlier head (A->B->A) always needs one of them.
HEAD_REWRITE_EVENTS = frozenset({"head_ref_force_pushed", "head_ref_deleted",
                                 "head_ref_restored", "reopened"})
REPOSITORY_OWNER = "cooljudge72-lgtm"
IMPLEMENTER_LOGIN = "forclaudeacc-maker"
PAUSE_LABEL = "orchestrator-paused"
MAX_PRIOR_HEADS = 10

PAUSED, BLOCKED, WAITING = "PAUSED", "BLOCKED", "WAITING"
NEEDS_REVIEW, NEEDS_REVISION, READY = "NEEDS_REVIEW", "NEEDS_REVISION", "READY_FOR_OWNER"
REQUEST_FIX, NOTIFY_OWNER_READY = "REQUEST_FIX", "NOTIFY_OWNER_READY"

SHA = re.compile(r"[0-9a-f]{40}")
TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
STATE_MARKER = re.compile(r"<!-- codex-review-state:v1 (\{.*?\}) -->", re.S)
RECEIPT_MARKER = "<!-- codex-review-receipt:v1 -->"
NO_FINDINGS = "Didn't find any major issues"
REVIEWED_COMMIT = re.compile(r"\*\*Reviewed commit:\*\* `([0-9a-f]{7,40})`")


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


class ReadOnlyGitHub:
    """Wraps a GitHub client and refuses every method except GET."""

    def __init__(self, client):
        self._client = client

    def request(self, method, path, body=None):
        if method != "GET" or body is not None:
            raise ReadOnlyViolation("the GitHub adapter is read-only")
        return self._client.request("GET", path)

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
        match, when = REVIEWED_COMMIT.search(body), _time(c.get("created_at"))
        if not match or not when:
            return None, "reviewer receipt has no reviewed commit or time"
        matches = [s for s in known if s.startswith(match.group(1))]
        if len(matches) != 1:
            return None, "reviewer receipt names an unknown or ambiguous commit"
        history.append((when, matches[0]))
    return sorted(history), ""


def _review_state(facts, reviewer):
    """The reviewer's summary state comment: (comment, code_review) or problem."""
    found = []
    for c in facts.get("comments") or []:
        if not isinstance(c, dict) or not _is_reviewer(c.get("user"), reviewer):
            continue
        match = STATE_MARKER.search(c.get("body") or "")
        if match:
            found.append((c, match.group(1)))
    if not found:
        return None, None, ""
    if len(found) != 1:
        return None, None, "more than one reviewer state comment"
    comment, raw = found[0]
    try:
        state = json.loads(raw)
    except ValueError:
        return None, None, "reviewer state is not valid JSON"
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
    match = REVIEWED_COMMIT.search(body)
    return bool(match) and head.startswith(match.group(1))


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
             reviewer=CODEX_REVIEWER, implementer=IMPLEMENTER_LOGIN):
    """Pure, fail-closed decision for one PR snapshot."""
    try:
        return _evaluate(facts, repo, owner, reviewer, implementer)
    except Exception as exc:  # malformed facts never raise past this point
        return Decision(BLOCKED, (f"malformed facts: {type(exc).__name__}",))


def _evaluate(f, repo, owner, reviewer, implementer):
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

    # Single task (3.1): only T-003, its canonical branch and its claim.
    task = f.get("task")
    if (not isinstance(task, dict) or task.get("task_id") != TASK_ID
            or task.get("branch") != TASK_BRANCH
            or pilot_status._get(pr, "head", "ref") != TASK_BRANCH
            or pilot_status._get(f.get("claim_ref"), "ref") != CLAIM_REF):
        return blocked("not the T-003 task, branch and claim")

    # Existing pilot-status checks: claim provenance (3.1), ruleset, allowed
    # paths, trusted CI, PR snapshot consistency. Owner verdict comments only
    # ever make the result more conservative.
    base, reasons, _ = pilot_status.evaluate(f)
    if base == pilot_status.BLOCKED:
        return blocked(reasons[0] if reasons else "pilot-status checks failed")
    problem = _approval_gate(f.get("rules"))
    if problem:
        return blocked(problem)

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


# -- restart-safe action ledger ----------------------------------------------


class ActionLedger:
    """Records each action key exactly once, atomically (O_CREAT | O_EXCL).

    Survives restarts and concurrent processes on the same host: a key whose
    file exists is never handed out again. The directory must already exist
    and must not be a symlink.
    """

    def __init__(self, directory):
        self._dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)

    def close(self):
        os.close(self._dir_fd)

    def record(self, key):
        """True if this call recorded the key first, False if it existed."""
        if not (isinstance(key, str) and re.fullmatch(r"[0-9a-f]{64}", key)):
            raise ValueError("invalid action key")
        try:
            fd = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600,
                         dir_fd=self._dir_fd)
        except OSError as err:
            if err.errno == errno.EEXIST:
                return False
            raise
        os.close(fd)
        return True


def run_once(client, number, ledger, **config):
    """Fetch, evaluate and return (decision, new_actions). Never writes to GitHub.

    new_actions holds only actions recorded for the first time in ``ledger``;
    the caller performs them. Any error while reading facts gives BLOCKED.
    """
    try:
        facts = fetch_facts(client, number, **{k: v for k, v in config.items()
                                               if k in ("repo", "owner", "reviewer")})
    except Exception as exc:
        return Decision(BLOCKED, (f"facts could not be read: {type(exc).__name__}",)), ()
    decision = evaluate(facts, **config)
    if decision.status not in (READY, NEEDS_REVISION):
        return decision, ()
    return decision, tuple(a for a in decision.actions if ledger.record(a.key))
