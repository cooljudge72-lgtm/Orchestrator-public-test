"""Delivery protocol of the Orchestrator loop (T-005 Stage 3), read-only.

The delivery agent is the implementer's Claude session (Design 2). This module
decides, fail closed, what the agent may do for one pull request; it never
writes to GitHub itself. Every request goes through ``DeliveryReader``, which
allows only GET on this repository's REST paths. The agent performs a due
write (a notice comment or a fix push) only after ``prewrite_problem`` returns
'' immediately before it.

* **3.1 Trusted, fresh retrieval** (``retrieve``): the decision comes only from
  the job log of a trusted ``orchestrator-loop`` run, as exactly one line that
  starts with ``ORCHESTRATOR-DECISION v1 `` after the log timestamp, parsed
  with duplicate keys rejected and every field typed. It must be the newest
  completed loop run whose decision names this PR (logs read newest first by
  run id, bounded to 50 runs), no loop run may be queued or in progress, and
  ``evaluated_at`` / ``main_sha`` must be current.
* **3.2 Pure planner** (``plan``): due actions ``REVIEW_DUE``, ``FIX`` and
  ``NOTIFY_OWNER`` with stable keys (kind, repository, PR, head) and their
  done evidence; rounds count Codex-finding heads and valid owner
  ``CHANGES_REQUESTED`` heads together; an owner ``CHANGES_REQUESTED`` on the
  head stops ``FIX``.
* **3.3 Restart safety**: all state is read back from GitHub; the planner gives
  the same answer after a restart; ``prewrite_problem`` re-reads the PR state,
  head, pause label and loop workflow state before every write and push;
  ``fast_forward_problem`` checks that a prepared fix descends from the
  decided head.
* **3.4 Gate inertness**: notices start with an @-mention, carry an HTML marker
  and are never a verdict, a stage declaration or reviewer evidence.

Any failure, ambiguity or stale evidence means nothing is due.
"""

import argparse
import base64
import datetime
import decimal
import json
import re
import subprocess
import sys
from dataclasses import dataclass

from lockcheck import pilot_status
from lockcheck.github_api import paginate
from orchestrator import github_adapter as ga
from orchestrator import loop, provenance

REPO = ga.PUBLIC_REPOSITORY
OWNER = ga.REPOSITORY_OWNER
IMPLEMENTER = ga.IMPLEMENTER_LOGIN
REVIEWER = ga.CODEX_REVIEWER
LOOP_WORKFLOW = ".github/workflows/orchestrator-loop.yml"
LOOP_JOB = "evaluate"
TRIGGERS = frozenset(loop.EVENTS)
RUN_BOUND = 50
# Run *statuses* that mean a run is not finished. ``action_required`` is not one
# of them: it is a final conclusion of a completed run, and the REST ``status``
# filter matches a status or a conclusion (PR #29 review).
NOT_COMPLETED = ("queued", "in_progress", "waiting", "requested", "pending")
DECISION_PREFIX = loop.DECISION_PREFIX
DECISION_KEYS = frozenset({"pr", "task", "head", "status", "reasons", "actions",
                           "evaluated_at", "main_sha"})
STATUSES = frozenset({ga.PAUSED, ga.BLOCKED, ga.WAITING, ga.NEEDS_REVIEW, ga.NEEDS_REVISION,
                      ga.READY})
ACTION_KINDS = frozenset({ga.REQUEST_FIX, ga.NOTIFY_OWNER_READY})
LOG_LINE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z (.*)")
KEY = re.compile(r"[0-9a-f]{64}")
TASK = re.compile(r"T-[0-9]{3}")
TASK_BRANCH = re.compile(r"pilot/(T-[0-9]{3})")

REVIEW_DUE, FIX, NOTIFY_OWNER = "REVIEW_DUE", "FIX", "NOTIFY_OWNER"
REVIEW_DUE_MARKER = "<!-- orchestrator-review-due:v1 {key} -->"
NOTIFY_MARKER = "<!-- orchestrator-notify:v1 {key} -->"


class NothingDue(Exception):
    """Retrieval failed, was ambiguous or stale: nothing is due."""


class ReadOnlyViolation(RuntimeError):
    """Something tried to write, or to read outside this repository."""


# -- read-only access ----------------------------------------------------------


class DeliveryReader:
    """GET only, and only this repository's REST paths. ``text`` reads a job log."""

    def __init__(self, client):
        self._client = client

    @staticmethod
    def _check(method, path, body=None):
        if method != "GET" or body is not None:
            raise ReadOnlyViolation("the delivery module is read-only")
        if not isinstance(path, str) or not path.startswith(f"/repos/{REPO}/"):
            raise ReadOnlyViolation("only this repository may be read")

    def request(self, method, path, body=None):
        self._check(method, path, body)
        return self._client.request("GET", path)

    def call(self, method, path, body=None):
        return self.request(method, path, body)[0]

    def text(self, path):
        self._check("GET", path)
        return self._client.text(path)


class GhCli:
    """The agent's client: ``gh api`` with GET only (no token handling here)."""

    def __init__(self, run=subprocess.run):
        self._run = run

    def _get(self, path):
        DeliveryReader._check("GET", path)
        done = self._run(["gh", "api", "--include", "--method", "GET", path],
                         capture_output=True, timeout=60, check=False)
        if done.returncode != 0:
            raise RuntimeError(f"gh api failed with exit code {done.returncode}")
        raw = done.stdout.decode("utf-8")
        head, sep, body = raw.replace("\r\n", "\n").partition("\n\n")
        lines = head.split("\n")
        if not sep or not lines[0].startswith("HTTP/") or lines[0].split()[1:2] != ["200"]:
            raise RuntimeError("gh api returned no HTTP 200 response")
        headers = {}
        for line in lines[1:]:
            name, _, value = line.partition(":")
            headers[name.strip().lower()] = value.strip()
        return body, headers

    def request(self, method, path, body=None):
        DeliveryReader._check(method, path, body)
        text, headers = self._get(path)
        return (json.loads(text, object_pairs_hook=_strict) if text.strip() else None), headers

    def text(self, path):
        return self._get(path)[0]


def _strict(pairs):
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise ValueError(f"duplicate key {key!r}")
        seen[key] = value
    return seen


# -- 3.1 decision parsing (pure) -----------------------------------------------


def decision_lines(log):
    """Payloads of log lines that start with the prefix right after the timestamp."""
    if not isinstance(log, str):
        raise NothingDue("job log is not text")
    out = []
    # GitHub separates log lines with "\n" only. str.splitlines() would also
    # split inside one line at \v, \f, \x1c-\x1e, \x85, \u2028 and \u2029,
    # which could make text within a line look like a separate decision line.
    for raw in log.lstrip("\ufeff").split("\n"):
        m = LOG_LINE.fullmatch(raw.rstrip("\r"))
        if m and m.group(1).startswith(DECISION_PREFIX):
            out.append(m.group(1)[len(DECISION_PREFIX):])
    return out


def _is_int(value):
    return type(value) is int


def parse_decision(payload, number=None):
    """The decision as a dict, or None when it names another PR (``number``).
    A malformed payload, or a malformed decision for this PR, raises."""
    try:
        d = json.loads(payload, object_pairs_hook=_strict)
    except ValueError:
        raise NothingDue("decision line is not valid JSON or has duplicate keys") from None
    if not isinstance(d, dict) or not _is_int(d.get("pr")):
        raise NothingDue("decision has no pull request number")
    if number is not None and d["pr"] != number:
        return None
    problem = _decision_problem(d)
    if problem:
        raise NothingDue(f"decision is malformed: {problem}")
    return d


def _decision_problem(d):
    if set(d) != DECISION_KEYS:
        return "unexpected or missing fields"
    if not 1 <= d["pr"] <= 999999:
        return "pr"
    if not isinstance(d["task"], str) or not TASK.fullmatch(d["task"]):
        return "task"
    for name in ("head", "main_sha"):
        if not isinstance(d[name], str) or not ga.SHA.fullmatch(d[name]):
            return name
    if d["status"] not in STATUSES:
        return "status"
    if not isinstance(d["reasons"], list) or not all(isinstance(r, str) for r in d["reasons"]):
        return "reasons"
    if not isinstance(d["evaluated_at"], str) or not ga.TIMESTAMP.fullmatch(d["evaluated_at"]):
        return "evaluated_at"
    actions = d["actions"]
    if not isinstance(actions, list):
        return "actions"
    for a in actions:
        if (not isinstance(a, dict) or set(a) != {"kind", "key"} or a["kind"] not in ACTION_KINDS
                or not isinstance(a["key"], str) or not KEY.fullmatch(a["key"])):
            return "actions"
    return ""


def trusted_run_problem(run):
    """'' when the run is a trusted, successful loop run on main."""
    get = pilot_status._get
    if not isinstance(run, dict) or not _is_int(run.get("id")):
        return "run is malformed"
    if run.get("path") != LOOP_WORKFLOW:
        return "not the loop workflow"
    if get(run, "repository", "full_name") != REPO:
        return "not this repository"
    if run.get("head_branch") != "main":
        return "not on main"
    if run.get("event") not in TRIGGERS:
        return "not a loop trigger"
    if run.get("status") != "completed" or run.get("conclusion") != "success":
        return "not completed successfully"
    return ""


# -- 3.1 retrieval (read-only) -------------------------------------------------


def _runs_path(query):
    return f"/repos/{REPO}/actions/workflows/orchestrator-loop.yml/runs?{query}"


def _no_active_runs(reader):
    """Raise unless no loop run of any PR is queued or in progress. Each listed
    run's own ``status`` decides; a run that is ``completed`` (whatever its
    conclusion) never blocks. A malformed or incomplete list is ambiguous."""
    for status in NOT_COMPLETED:
        data = reader.call("GET", _runs_path(f"status={status}&per_page=100"))
        count = data.get("total_count") if isinstance(data, dict) else None
        runs = data.get("workflow_runs") if isinstance(data, dict) else None
        if not _is_int(count) or not isinstance(runs, list) \
                or not all(isinstance(r, dict) for r in runs):
            raise NothingDue("loop run list is malformed")
        if any(r.get("status") != "completed" for r in runs):
            raise NothingDue("a loop run is queued or in progress")
        if count > len(runs):
            raise NothingDue("loop run list is incomplete")


def _completed_runs(reader):
    """The newest ``RUN_BOUND`` completed loop runs, newest first by run id."""
    runs, page = [], 1
    while len(runs) < RUN_BOUND and page <= 10:
        data = reader.call("GET", _runs_path(f"status=completed&per_page=100&page={page}"))
        batch = data.get("workflow_runs") if isinstance(data, dict) else None
        if not isinstance(batch, list) or not all(isinstance(r, dict) for r in batch):
            raise NothingDue("loop run list is malformed")
        runs.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    if not all(_is_int(r.get("id")) for r in runs):
        raise NothingDue("loop run list is malformed")
    return sorted(runs, key=lambda r: r["id"], reverse=True)[:RUN_BOUND]


def _run_decisions(reader, run):
    """Decision payloads in the log of a trusted run's single loop job."""
    data = reader.call("GET", f"/repos/{REPO}/actions/runs/{run['id']}/jobs")
    jobs = data.get("jobs") if isinstance(data, dict) else None
    if (not isinstance(jobs, list) or data.get("total_count") != 1 or len(jobs) != 1
            or not isinstance(jobs[0], dict)):
        raise NothingDue(f"loop run {run['id']} does not have exactly one job")
    job = jobs[0]
    if (job.get("name") != LOOP_JOB or job.get("run_id") != run["id"]
            or job.get("status") != "completed" or job.get("conclusion") != "success"
            or not _is_int(job.get("id"))):
        raise NothingDue(f"loop run {run['id']} has no successful loop job")
    return decision_lines(reader.text(f"/repos/{REPO}/actions/jobs/{job['id']}/logs"))


def newest_decision(reader, number):
    """(run, decision) of the newest completed loop run whose decision names
    ``number``; raises ``NothingDue`` otherwise."""
    _no_active_runs(reader)
    for run in _completed_runs(reader):
        if trusted_run_problem(run):
            continue                                   # not a decision source
        payloads = _run_decisions(reader, run)
        if not payloads:
            continue                                   # a run with no decision
        if len(payloads) != 1:
            raise NothingDue(f"loop run {run['id']} has several decision lines")
        decision = parse_decision(payloads[0], number)
        if decision is not None:
            return run, decision
    raise NothingDue(f"no loop decision for this pull request in the newest {RUN_BOUND} runs")


def utc_instant(value):
    """A UTC timestamp as a comparable value with its full fractional-second
    precision (any number of digits), or None when it is malformed."""
    if not isinstance(value, str) or not provenance.TIMESTAMP.fullmatch(value):
        return None
    whole, _, fraction = value[:-1].partition(".")
    try:
        moment = datetime.datetime.strptime(whole, "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None
    return moment, decimal.Decimal("0." + (fraction or "0"))


def freshness_problem(decision, *, pushed_at, comments, reviews, main_sha):
    """'' when ``evaluated_at`` is not earlier than the head push, any comment
    or any review (compared with full precision, so even a fraction of a
    second later is newer), and the decision was made by the current ``main``."""
    times = [pushed_at] + [c.get("updated_at") for c in comments] \
        + [r.get("submitted_at") for r in reviews]
    instants = [utc_instant(t) for t in times]
    evaluated = utc_instant(decision["evaluated_at"])
    if evaluated is None or any(i is None for i in instants):
        return "a push, comment or review time is missing or malformed"
    if evaluated < max(instants):
        return "decision is older than the latest push, comment or review"
    if decision["main_sha"] != main_sha:
        return "decision was made by older loop code (main moved)"
    return ""


def pause_removal_problem(timeline, owner=OWNER):
    """'' unless a removal of the pause label was not made by the owner acting
    directly: the loop's rule 2.4, applied by the agent itself. Label events
    reach the loop only through ``pull_request_target`` runs, which never give
    a trusted decision (docs/ORCHESTRATOR_LOOP.md, "Known limits"), so an older
    decision can still be fresh after someone else removed the pause."""
    if not isinstance(timeline, list) or not all(isinstance(e, dict) for e in timeline):
        return "pull request timeline is missing or malformed"
    for event in timeline:
        if event.get("event") != "unlabeled":
            continue
        label = event.get("label")
        if not isinstance(label, dict) or not isinstance(label.get("name"), str):
            return "an unlabeled event has no label name"
        if label["name"] != ga.PAUSE_LABEL:
            continue
        actor = event.get("actor")
        if not (isinstance(actor, dict) and actor.get("login") == owner
                and actor.get("type") == "User" and "performed_via_github_app" in event
                and event["performed_via_github_app"] is None):
            return f"the {ga.PAUSE_LABEL!r} label was removed by someone other than the owner"
    return ""


def _push_time(activity, branch, head):
    for entry in activity:
        if (isinstance(entry, dict) and entry.get("ref") == f"refs/heads/{branch}"
                and entry.get("after") == head
                and entry.get("activity_type") in provenance.ACCEPTED_ACTIVITY):
            return entry.get("timestamp")
    return None


def read_state(reader, number):
    """The PR's state, read back from GitHub (no local state)."""
    pr = reader.call("GET", f"/repos/{REPO}/pulls/{number}")
    if not isinstance(pr, dict) or pr.get("number") != number:
        raise NothingDue("pull request read does not match")
    head_ref, head = pilot_status._get(pr, "head", "ref"), pilot_status._get(pr, "head", "sha")
    m = TASK_BRANCH.fullmatch(head_ref) if isinstance(head_ref, str) else None
    if m is None or pilot_status._get(pr, "head", "repo", "full_name") != REPO \
            or not isinstance(head, str) or not ga.SHA.fullmatch(head):
        raise NothingDue("not a same-repository pilot/T-xxx pull request")
    raw = reader.call("GET", f"/repos/{REPO}/contents/tasks/{m.group(1)}.json?ref=main")
    task = json.loads(base64.b64decode(raw["content"]).decode("utf-8"), object_pairs_hook=_strict)
    comments = paginate(reader, f"/repos/{REPO}/issues/{number}/comments")
    reviews = paginate(reader, f"/repos/{REPO}/pulls/{number}/reviews")
    activity = paginate(reader, provenance.activity_path(REPO, head_ref))
    ref = reader.call("GET", f"/repos/{REPO}/git/ref/heads/main")
    timeline = paginate(reader, f"/repos/{REPO}/issues/{number}/timeline")
    return {"pr": pr, "task_id": m.group(1), "task": task, "comments": comments,
            "timeline": timeline,
            "reviews": reviews, "pushed_at": _push_time(activity, head_ref, head),
            "main_sha": pilot_status._get(ref, "object", "sha")}


def retrieve(reader, number):
    """(decision, state) after every 3.1 check, or raise ``NothingDue``."""
    run, decision = newest_decision(reader, number)
    state = read_state(reader, number)
    if decision["task"] != state["task_id"]:
        raise NothingDue("decision names another task")
    for name in ("comments", "reviews"):
        if not all(isinstance(i, dict) for i in state[name]):
            raise NothingDue(f"{name} are malformed")
    problem = pause_removal_problem(state["timeline"])
    if problem:
        raise NothingDue(problem)
    problem = freshness_problem(decision, pushed_at=state["pushed_at"],
                                comments=state["comments"], reviews=state["reviews"],
                                main_sha=state["main_sha"])
    if problem:
        raise NothingDue(problem)
    _no_active_runs(reader)          # again: a run that started during retrieval wins
    state["run_id"] = run["id"]
    return decision, state


# -- 3.2 pure planner ------------------------------------------------------------


@dataclass(frozen=True)
class Due:
    kind: str
    key: str
    head: str
    done_evidence: str
    body: str = ""            # the comment text for notices; empty for FIX


@dataclass(frozen=True)
class Plan:
    due: tuple
    reasons: tuple
    status: str = ""
    head: str = ""


def action_key(kind, number, head, repo=REPO):
    """Stable key per (kind, repository, PR, head)."""
    return ga._key(kind, repo, number, head)


def correction_rounds(comments, reviews, task_id, owner=OWNER, reviewer=REVIEWER):
    """(rounds, owner_changes_requested_heads): distinct heads with Codex
    findings or a valid owner CHANGES_REQUESTED (posted directly, unedited)."""
    codex = {r.get("commit_id") for r in reviews if ga._is_reviewer(r.get("user"), reviewer)
             and isinstance(r.get("commit_id"), str)}
    owner_heads = {v["sha"] for v in pilot_status.classify_verdicts(comments, owner, task_id)
                   if v["valid"] and v["verdict"] == "CHANGES_REQUESTED"}
    return len(codex | owner_heads), owner_heads


def _codex_activity_for(head, comments, reviews, reviewer=REVIEWER):
    """True if Codex state, a receipt or a review exists for ``head`` (or is unreadable)."""
    if any(ga._is_reviewer(r.get("user"), reviewer) and r.get("commit_id") == head for r in reviews):
        return True
    _, code, problem = ga._review_state({"comments": comments}, reviewer)
    if problem or (code is not None and code.get("commit_sha") == head):
        return True
    for c in comments:
        body = c.get("body")
        if ga._is_reviewer(c.get("user"), reviewer) and isinstance(body, str) \
                and ga.RECEIPT_MARKER in body:
            if any(head.startswith(b) for b in ga.REVIEWED_COMMIT.findall(body)):
                return True
    return False


def _has_marker(comments, marker, implementer=IMPLEMENTER):
    return any(pilot_status._get(c, "user", "login") == implementer
               and isinstance(c.get("body"), str) and marker in c["body"] for c in comments)


def review_due_notice(task_id, number, head, key, owner=OWNER):
    """The review-due notice. It never contains ``@codex``."""
    text = (f"@{owner} Review due: {task_id} pull request #{number}, head `{head}`.\n\n"
            "Please request the independent review for this head by typing the request "
            "yourself on github.com (not through an App). No other action is needed.\n\n"
            + REVIEW_DUE_MARKER.format(key=key))
    if "@codex" in text.lower():                       # defence in depth
        raise ValueError("a review-due notice must not contain @codex")
    return text


def owner_notice(task_id, number, head, key, owner=OWNER):
    """The ready notice. The verdict text is shown in code, never as a first line."""
    return (f"@{owner} Ready for your decision: {task_id} pull request #{number}, head `{head}`. "
            "The Orchestrator loop reported READY_FOR_OWNER; this replaces none of your steps.\n\n"
            "If you agree: post a new comment yourself on github.com whose only line is "
            f"`CODEX-REVIEW {task_id} {head} APPROVED`, run pilot-status, approve, and merge "
            "with the SHA check.\n\n" + NOTIFY_MARKER.format(key=key))


def plan(decision, state, repo=REPO, owner=OWNER):
    """Pure: due actions for a validated, fresh decision and the PR's state."""
    number, head, task_id = decision["pr"], decision["head"], decision["task"]
    pr_head = pilot_status._get(state.get("pr"), "head", "sha")
    reasons = tuple(decision["reasons"])
    status = decision["status"]

    def nothing(*why):
        return Plan((), why + reasons, status, head)

    if pr_head != head:
        if status == ga.NEEDS_REVISION and state.get("compare") == "ahead":
            return nothing("decision is for an older head; FIX done (a newer head descends from it)")
        return nothing("decision is for an older head")
    if status in (ga.BLOCKED, ga.PAUSED, ga.WAITING):
        return nothing(f"nothing is due for {status}")
    comments, reviews = state["comments"], state["reviews"]
    limit = (state.get("task") or {}).get("max_revision_rounds")
    if not _is_int(limit) or limit < 0:
        return nothing("task has no valid max_revision_rounds")
    rounds, owner_heads = correction_rounds(comments, reviews, task_id, owner)
    if rounds > limit:
        return nothing(f"BLOCKED: revision rounds exceeded ({rounds}/{limit})")
    kinds = {a["kind"]: a["key"] for a in decision["actions"]}

    if status == ga.NEEDS_REVIEW:
        key = action_key(REVIEW_DUE, number, head, repo)
        marker = REVIEW_DUE_MARKER.format(key=key)
        if _codex_activity_for(head, comments, reviews):
            return nothing("Codex activity exists for the head; no review request is due")
        if _has_marker(comments, marker):
            return nothing("review-due notice already posted (done)")
        return Plan((Due(REVIEW_DUE, key, head, f"implementer comment with {marker}",
                         review_due_notice(task_id, number, head, key, owner)),), reasons, status, head)

    if status == ga.NEEDS_REVISION:
        if head in owner_heads:
            return nothing("owner CHANGES_REQUESTED on the head: the owner directs the fix")
        if kinds.get(ga.REQUEST_FIX) != ga._key(ga.REQUEST_FIX, repo, number, head):
            return nothing("no REQUEST_FIX for the head")
        key = action_key(FIX, number, head, repo)
        return Plan((Due(FIX, key, head, f"a newer head of the PR that descends from {head}"),),
                    reasons + (f"correction round {rounds} of {limit}",), status, head)

    if status == ga.READY:
        if kinds.get(ga.NOTIFY_OWNER_READY) != ga._key(ga.NOTIFY_OWNER_READY, repo, number, head):
            return nothing("no NOTIFY_OWNER_READY for the head")
        key = action_key(NOTIFY_OWNER, number, head, repo)
        marker = NOTIFY_MARKER.format(key=key)
        if _has_marker(comments, marker):
            return nothing("owner notice already posted (done)")
        return Plan((Due(NOTIFY_OWNER, key, head, f"implementer comment with {marker}",
                         owner_notice(task_id, number, head, key, owner)),), reasons, status, head)
    return nothing("unknown status")


def due_actions(reader, number):
    """Retrieval plus planner. Any failure means nothing is due."""
    try:
        decision, state = retrieve(reader, number)
        if pilot_status._get(state["pr"], "head", "sha") != decision["head"]:
            data = reader.call("GET", f"/repos/{REPO}/compare/{decision['head']}..."
                                      f"{pilot_status._get(state['pr'], 'head', 'sha')}")
            state["compare"] = (data or {}).get("status")
        return plan(decision, state)
    except NothingDue as exc:
        return Plan((), (f"nothing is due: {exc}",))
    except Exception as exc:                          # noqa: BLE001 - fail closed
        return Plan((), (f"nothing is due: read failed: {type(exc).__name__}",))


# -- 3.3 pre-write live-state re-check -----------------------------------------


def prewrite_problem(reader, number, head):
    """'' only if, read directly now: the PR is open and unmerged, its head is
    ``head``, it is not paused, no one but the owner (acting directly) ever
    removed the pause label, and the loop workflow is active."""
    try:
        pr = reader.call("GET", f"/repos/{REPO}/pulls/{number}")
        if not isinstance(pr, dict) or pr.get("number") != number:
            return "pull request read does not match"
        if pr.get("state") != "open" or pr.get("merged") is not False:
            return "pull request is not open (closed or merged)"
        if pilot_status._get(pr, "head", "sha") != head:
            return "pull request head changed"
        labels = ga._labels(pr)
        if labels is None:
            return "pull request labels are malformed"
        if ga.PAUSE_LABEL in labels:
            return f"pull request carries the {ga.PAUSE_LABEL!r} label"
        problem = pause_removal_problem(paginate(reader, f"/repos/{REPO}/issues/{number}/timeline"))
        if problem:
            return problem
        wf = reader.call("GET", f"/repos/{REPO}/actions/workflows/orchestrator-loop.yml")
        if not isinstance(wf, dict) or wf.get("path") != LOOP_WORKFLOW:
            return "loop workflow read does not match"
        if wf.get("state") != "active":
            return "loop workflow is not active (treated as PAUSED)"
    except Exception as exc:                          # noqa: BLE001 - fail closed
        return f"live state could not be read: {type(exc).__name__}"
    return ""


def fast_forward_problem(decided_head, ancestry):
    """'' when a prepared fix (``ancestry``: ``git rev-list`` of the new commit,
    newest first) is a new commit that descends from the decided head."""
    if not isinstance(ancestry, (list, tuple)) or not ancestry \
            or not all(isinstance(s, str) and ga.SHA.fullmatch(s) for s in ancestry):
        return "fix ancestry is malformed"
    if ancestry[0] == decided_head:
        return "the fix adds no commit"
    if decided_head not in ancestry:
        return "the fix does not descend from the decided head"
    return ""


# -- command line (read-only) --------------------------------------------------


def main(argv=None, reader=None):
    parser = argparse.ArgumentParser(prog="python -m orchestrator.delivery",
                                     description="Read-only: plan or re-check; never writes.")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("plan")
    p.add_argument("pr", type=int)
    r = sub.add_parser("recheck")
    r.add_argument("pr", type=int)
    r.add_argument("head")
    args = parser.parse_args(argv)
    reader = reader or DeliveryReader(GhCli())
    if args.command == "plan":
        result = due_actions(reader, args.pr)
        print(json.dumps({"status": result.status, "head": result.head,
                          "reasons": list(result.reasons),
                          "due": [{"kind": d.kind, "key": d.key, "head": d.head,
                                   "done_evidence": d.done_evidence, "body": d.body}
                                  for d in result.due]}, indent=2))
        return 0
    problem = prewrite_problem(reader, args.pr, args.head)
    print(json.dumps({"ok": not problem, "problem": problem}))
    return 0 if not problem else 3


if __name__ == "__main__":
    sys.exit(main())
