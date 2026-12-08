"""Event-triggered, read-only Orchestrator evaluation (T-005 Stage 2).

Run as ``python -m orchestrator.loop`` by ``.github/workflows/orchestrator-loop.yml``.
GitHub supplies ``GITHUB_EVENT_NAME``, ``GITHUB_EVENT_PATH``, ``GITHUB_REPOSITORY``
and ``GITHUB_STEP_SUMMARY``; the workflow supplies ``GITHUB_TOKEN`` (read-only).

1. **Event and repository validation.** The event must be one of the Design 1
   triggers with an expected action, the repository must be the public test
   repository (environment and payload), and the payload is parsed as JSON
   with duplicate keys rejected. Anything else is refused (exit 2, no read).
2. **PR selection.** The PR number comes from the payload. The task id comes
   from the payload's head branch (``pull_request_target``, ``workflow_run``);
   an ``issue_comment`` payload has no head branch, so the PR is read once
   through REST (GET). Only a same-repository ``pilot/T-xxx`` head is
   evaluated; otherwise the run ends with no decision (exit 0). Both values
   are validated with the T-004 Stage 3 rules.
3. **Evaluation.** ``fetch_facts`` and ``evaluate`` run once (T-003 and T-004
   gates unchanged), then the loop rules on the same snapshot: owner
   impersonation (2.3), pause integrity (2.4) and foreign approvals (2.5).
4. **Report.** Exactly one line starting ``ORCHESTRATOR-DECISION v1 `` with a
   single-line, ASCII-only JSON object, followed by a human report whose lines
   start with ``## ``, ``- ``, ``| ``, ``Read-only`` or are empty. The human
   report is also appended to the job summary.

Read-only: every request goes through ``ReadOnlyGitHub`` (GET plus the fixed
GraphQL query of T-003 criterion 3.9). No ledger, no delivery, no write of any
kind. Errors give ``BLOCKED`` with the exception type only; the token is never
printed. Exit codes: 0 when a decision (or "no decision") was reported, 1 when
the summary could not be written, 2 when the environment or event is invalid.
Running it activates nothing.
"""

import datetime
import json
import os
import re
import sys
from pathlib import Path

from lockcheck.github_api import GitHub
from orchestrator import github_adapter as ga
from orchestrator import live_check as lc

DECISION_PREFIX = "ORCHESTRATOR-DECISION v1 "
TESTS_WORKFLOW = ".github/workflows/tests.yml"
HEAD_REF = re.compile(r"pilot/(T-[0-9]{3})")
EVENTS = {                                   # Design 1 triggers and their actions
    "pull_request_target": frozenset({"opened", "synchronize", "reopened", "closed",
                                      "labeled", "unlabeled"}),
    "issue_comment": frozenset({"created", "edited", "deleted"}),
    "workflow_run": frozenset({"completed"}),
}
APPROVED = "APPROVED"
REPORT_PREFIXES = ("## ", "- ", "| ", "Read-only")


class Refused(Exception):
    """The environment or event is invalid; nothing is read."""


class NoDecision(Exception):
    """The event does not concern a same-repository ``pilot/T-xxx`` pull request."""


# -- event parsing -----------------------------------------------------------


def _strict_object(pairs):
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise ValueError(f"duplicate key {key!r}")
        seen[key] = value
    return seen


def load_event(env):
    """(event_name, payload) after strict validation, or raise ``Refused``."""
    name = env.get("GITHUB_EVENT_NAME")
    if name not in EVENTS:
        raise Refused("event is not a loop trigger")
    if env.get("GITHUB_REPOSITORY") != ga.PUBLIC_REPOSITORY:
        raise Refused("not the public test repository")
    path = env.get("GITHUB_EVENT_PATH")
    if not isinstance(path, str) or not path:
        raise Refused("GITHUB_EVENT_PATH is not set")
    try:
        with open(path, encoding="utf-8") as fh:
            payload = json.load(fh, object_pairs_hook=_strict_object)
    except (OSError, ValueError) as exc:
        raise Refused(f"event payload could not be read: {type(exc).__name__}") from None
    if not isinstance(payload, dict):
        raise Refused("event payload is not an object")
    if payload.get("action") not in EVENTS[name]:
        raise Refused("event action is not a loop trigger")
    if ga.pilot_status._get(payload, "repository", "full_name") != ga.PUBLIC_REPOSITORY:
        raise Refused("event repository is not the public test repository")
    return name, payload


def _number(value):
    """The PR number validated with the T-004 Stage 3 rule, or raise ``Refused``."""
    raw = str(value) if type(value) is int else None
    number, _, problem = lc.validate({"PR_NUMBER": raw, "TASK_ID": "T-000"})
    if problem:
        raise Refused("pull request number is invalid")
    return number


def _task(head_ref, head_repo):
    """Task id of a same-repository ``pilot/T-xxx`` head, or raise ``NoDecision``."""
    match = HEAD_REF.fullmatch(head_ref) if isinstance(head_ref, str) else None
    if head_repo != ga.PUBLIC_REPOSITORY or match is None:
        raise NoDecision("not a same-repository pilot/T-xxx pull request")
    _, task_id, problem = lc.validate({"PR_NUMBER": "1", "TASK_ID": match.group(1)})
    if problem:
        raise NoDecision("task id is invalid")
    return task_id


def pr_from_event(name, payload):
    """(pr_number, head_ref, head_repo) from the payload; head values are None
    when the payload has none (``issue_comment``). Raises ``NoDecision`` when
    the event concerns no pull request, ``Refused`` when it is malformed."""
    get = ga.pilot_status._get
    if name == "pull_request_target":
        pr = payload.get("pull_request")
        if not isinstance(pr, dict):
            raise Refused("pull_request_target event without a pull request")
        return _number(pr.get("number")), get(pr, "head", "ref"), get(pr, "head", "repo", "full_name")
    if name == "issue_comment":
        issue = payload.get("issue")
        if not isinstance(issue, dict):
            raise Refused("issue_comment event without an issue")
        if issue.get("pull_request") is None:
            raise NoDecision("the comment is on an issue, not a pull request")
        return _number(issue.get("number")), None, None
    run = payload.get("workflow_run")
    if not isinstance(run, dict):
        raise Refused("workflow_run event without a run")
    if (run.get("path") != TESTS_WORKFLOW
            or get(run, "repository", "full_name") != ga.PUBLIC_REPOSITORY):
        raise Refused("workflow_run is not the tests workflow of this repository")
    prs = run.get("pull_requests")
    if not isinstance(prs, list) or len(prs) != 1 or not isinstance(prs[0], dict):
        raise NoDecision("the tests run names no single pull request")
    head_repo = get(run, "head_repository", "full_name")
    if get(prs[0], "head", "ref") != run.get("head_branch"):
        raise NoDecision("the tests run and its pull request name different branches")
    return _number(prs[0].get("number")), run.get("head_branch"), head_repo


# -- loop rules (criteria 2.3 to 2.5), pure ----------------------------------


def _items(facts, name):
    items = facts.get(name)
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        return None
    return items


def _is_owner_user(user, owner):
    return isinstance(user, dict) and user.get("login") == owner and user.get("type") == "User"


def loop_problem(facts, owner=ga.REPOSITORY_OWNER):
    """The first loop-rule violation on one snapshot, or ''."""
    # 2.3 Owner impersonation: an owner-attributed comment posted through an
    # App blocks. A missing attribution field is unknown and blocks too.
    for name in ("comments", "comments_recheck"):
        comments = _items(facts, name)
        if comments is None:
            return f"{name} are missing or malformed"
        for c in comments:
            user = c.get("user")
            if isinstance(user, dict) and user.get("login") == owner:
                if "performed_via_github_app" not in c or c["performed_via_github_app"] is not None:
                    return "an owner-attributed comment was posted through an App (impersonation)"
    # 2.4 Pause integrity: only the owner, acting directly, may remove the pause label.
    timeline = _items(facts, "pr_timeline")
    if timeline is None:
        return "pull request timeline is missing or malformed"
    for event in timeline:
        if event.get("event") != "unlabeled":
            continue
        label = event.get("label")
        if not isinstance(label, dict) or not isinstance(label.get("name"), str):
            return "an unlabeled event has no label name"
        if label["name"] != ga.PAUSE_LABEL:
            continue
        if not (_is_owner_user(event.get("actor"), owner)
                and "performed_via_github_app" in event
                and event["performed_via_github_app"] is None):
            return f"the {ga.PAUSE_LABEL!r} label was removed by someone other than the owner"
    # 2.5 Foreign approvals (A5): an approval by anyone but the owner blocks.
    reviews = _items(facts, "reviews")
    if reviews is None:
        return "reviews are missing or malformed"
    for r in reviews:
        state = r.get("state")
        if not isinstance(state, str):
            return "a review has no state"
        if state.upper() == APPROVED and not _is_owner_user(r.get("user"), owner):
            return "the pull request has an approval by an identity other than the owner"
    return ""


def apply_loop_rules(decision, facts, owner=ga.REPOSITORY_OWNER):
    """The adapter's decision, or ``BLOCKED`` when a loop rule fails. An adapter
    ``BLOCKED`` keeps its own reason; the loop rules also override ``PAUSED``."""
    if decision.status == ga.BLOCKED:
        return decision
    try:
        problem = loop_problem(facts, owner) if isinstance(facts, dict) else "facts are malformed"
    except Exception as exc:                       # noqa: BLE001 - fail closed
        problem = f"loop rules could not be applied: {type(exc).__name__}"
    if problem:
        return ga.Decision(ga.BLOCKED, (problem,), decision.head_sha)
    return decision


# -- report --------------------------------------------------------------------


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc)


def stamp(moment):
    """Whole UTC seconds, one second early: anything that changed in the same
    second as the read counts as newer than the decision (stale, not fresh)."""
    moment = moment.astimezone(datetime.timezone.utc).replace(microsecond=0)
    return (moment - datetime.timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ")


def decision_line(number, task_id, decision, evaluated_at, main_sha):
    """The single machine-readable line: ASCII only, every control character escaped."""
    obj = {"pr": number, "task": task_id, "head": str(decision.head_sha or ""),
           "status": str(decision.status), "reasons": [str(r) for r in decision.reasons],
           "actions": [{"kind": str(a.kind), "key": str(a.key)} for a in decision.actions],
           "evaluated_at": evaluated_at, "main_sha": main_sha}
    text = json.dumps(obj, ensure_ascii=True, separators=(",", ":"))
    return DECISION_PREFIX + text.replace("\x7f", "\\u007f")


def render(event, number, task_id, decision, evaluated_at, main_sha):
    lines = [f"## Orchestrator loop: `{lc._clean(decision.status)}`", ""]
    lines += [f"- {lc._literal(r)}" for r in decision.reasons] or ["- (no reason given)"]
    actions = [f"`{lc._clean(a.kind)} {lc._clean(a.key)}`" for a in decision.actions] or ["none"]
    lines += ["", "| Detail | Value |", "| --- | --- |",
              f"| event | `{event}` |",
              f"| task | `{task_id or '-'}` |",
              f"| pull request | `{number}` |",
              f"| head | `{lc._clean(decision.head_sha) or '-'}` |",
              f"| would request | {', '.join(actions)} |",
              f"| evaluated at | `{evaluated_at}` |",
              f"| main | `{main_sha or '-'}` |", "",
              "Read-only: nothing was written, delivered or recorded. "
              "Live activation remains BLOCKED.", ""]
    return "\n".join(lines)


def render_note(title, reason):
    return "\n".join([f"## Orchestrator loop: {title}", "", f"- {lc._literal(reason)}", "",
                      "Read-only: nothing was read, written or delivered.", ""])


# -- loop code commit ----------------------------------------------------------


def main_sha(root):
    """(sha, problem): the commit of the checked-out ``main`` branch, read from
    ``.git`` without running git. The checkout must be on ``refs/heads/main``."""
    git = Path(root) / ".git"
    try:
        head = (git / "HEAD").read_text(encoding="ascii").strip()
        if head != "ref: refs/heads/main":
            return "", "the loop code is not the main branch"
        loose = git / "refs" / "heads" / "main"
        if loose.is_file():
            sha = loose.read_text(encoding="ascii").strip()
        else:
            sha = ""
            packed = git / "packed-refs"
            for line in packed.read_text(encoding="ascii").splitlines():
                parts = line.split()
                if len(parts) == 2 and parts[1] == "refs/heads/main":
                    sha = parts[0]
    except (OSError, UnicodeDecodeError) as exc:
        return "", f"the loop code commit could not be read: {type(exc).__name__}"
    if not ga.SHA.fullmatch(sha):
        return "", "the loop code commit could not be read"
    return sha, ""


# -- runner --------------------------------------------------------------------


def _emit(text, env):
    print(text)
    summary = env.get("GITHUB_STEP_SUMMARY")
    if summary:
        try:
            with open(summary, "a", encoding="utf-8") as fh:
                fh.write(text)
        except OSError as exc:
            print(f"- summary could not be written: {type(exc).__name__}")
            return 1
    return 0


def main(env=os.environ, client=None, root=".", now=utc_now):
    try:
        name, payload = load_event(env)
        number, head_ref, head_repo = pr_from_event(name, payload)
    except Refused as exc:
        print(render_note("refused", str(exc)), end="")
        return 2
    except NoDecision as exc:
        return _emit(render_note("no decision", str(exc)), env)
    if client is None:
        token = env.get("GITHUB_TOKEN")
        if not isinstance(token, str) or not token:
            print(render_note("refused", "GITHUB_TOKEN is not set"), end="")
            return 2
        client = GitHub(token)
    gh = ga.ReadOnlyGitHub(client)
    sha, sha_problem = main_sha(root)
    evaluated_at = stamp(now())
    task_id, decision = "", None
    try:
        if name == "issue_comment":                       # no head branch: read the PR once
            pr = gh.call("GET", f"/repos/{ga.PUBLIC_REPOSITORY}/pulls/{number}")
            if not isinstance(pr, dict) or pr.get("number") != number:
                raise ValueError("pull request read does not match the event")
            head_ref = ga.pilot_status._get(pr, "head", "ref")
            head_repo = ga.pilot_status._get(pr, "head", "repo", "full_name")
        task_id = _task(head_ref, head_repo)
    except NoDecision as exc:
        return _emit(render_note("no decision", str(exc)), env)
    except Exception as exc:                              # noqa: BLE001 - fail closed
        decision = ga.Decision(ga.BLOCKED, (f"pull request could not be read: {type(exc).__name__}",))
    if decision is None and sha_problem:
        decision = ga.Decision(ga.BLOCKED, (sha_problem,))
    if decision is None:
        try:
            facts = ga.fetch_facts(gh, number)
        except Exception as exc:                          # noqa: BLE001 - fail closed
            decision = ga.Decision(ga.BLOCKED, (f"facts could not be read: {type(exc).__name__}",))
        else:
            decision = apply_loop_rules(ga.evaluate(facts, task_id=task_id), facts)
    line = decision_line(number, task_id, decision, evaluated_at, sha)
    print(line)
    return _emit(render(name, number, task_id, decision, evaluated_at, sha), env)


if __name__ == "__main__":
    sys.exit(main())
