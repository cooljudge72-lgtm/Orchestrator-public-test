"""SYNTHETIC tests for the T-005 Stage 3 delivery protocol (criteria 3.1 to 3.6).

All GitHub data below is synthetic; no network call is made and nothing is written.
"""

import base64
import contextlib
import copy
import io
import json
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from lockcheck import pilot_status
from orchestrator import delivery as dl
from orchestrator import github_adapter as ga
from orchestrator import loop, stage_scope
from tests import test_orchestrator_github as base

REPO, OWNER, IMPL = dl.REPO, dl.OWNER, dl.IMPLEMENTER
NUMBER, TASK = 30, "T-005"
HEAD, NEW, OLD, MAIN = "a" * 40, "b" * 40, "c" * 40, "f" * 40
BOT = {"login": "chatgpt-codex-connector[bot]", "id": 199175422, "type": "Bot"}
OWNER_USER = {"login": OWNER, "type": "User"}
IMPL_USER = {"login": IMPL, "type": "User"}
APP = {"slug": "chatgpt-codex-connector"}
EVALUATED = "2026-12-08T12:00:00Z"
RUNS = f"/repos/{REPO}/actions/workflows/orchestrator-loop.yml/runs"


def key(kind, head=HEAD, number=NUMBER):
    return ga._key(kind, REPO, number, head)


def decision(status=ga.NEEDS_REVIEW, head=HEAD, actions=None, **over):
    if actions is None:
        actions = {ga.NEEDS_REVISION: [{"kind": ga.REQUEST_FIX, "key": key(ga.REQUEST_FIX, head)}],
                   ga.READY: [{"kind": ga.NOTIFY_OWNER_READY,
                               "key": key(ga.NOTIFY_OWNER_READY, head)}]}.get(status, [])
    d = {"pr": NUMBER, "task": TASK, "head": head, "status": status, "reasons": ["synthetic"],
         "actions": actions, "evaluated_at": EVALUATED, "main_sha": MAIN}
    d.update(over)
    return d


def line(d):
    payload = d if isinstance(d, str) else json.dumps(d, separators=(",", ":"))
    return f"2026-12-08T12:00:05.1234567Z {dl.DECISION_PREFIX}{payload}"


def log(*lines):
    body = ["2026-12-08T12:00:01.0000000Z Current runner version: '2.338.2'",
            "2026-12-08T12:00:02.0000000Z ##[group]Run python -m orchestrator.loop"]
    return "\ufeff" + "\n".join(body + list(lines) + ["2026-12-08T12:00:06.0Z ## Orchestrator loop"]) + "\n"


def run(rid, event="issue_comment", branch="main", path=dl.LOOP_WORKFLOW, conclusion="success",
        status="completed", repo=REPO):
    return {"id": rid, "event": event, "head_branch": branch, "path": path, "status": status,
            "conclusion": conclusion, "repository": {"full_name": repo}}


def comment(cid, user, body, updated="2026-12-08T11:30:00Z", app=None, assoc=None):
    c = {"id": cid, "user": copy.deepcopy(user), "body": body, "created_at": updated,
         "updated_at": updated, "performed_via_github_app": app}
    c["author_association"] = assoc or ("OWNER" if user.get("login") == OWNER else "NONE")
    return c


def codex_review(commit, rid=700, submitted="2026-12-08T11:40:00Z"):
    return {"id": rid, "user": copy.deepcopy(BOT), "state": "COMMENTED", "commit_id": commit,
            "submitted_at": submitted}


def verdict(sha, word="CHANGES_REQUESTED", cid=800, app=None):
    return comment(cid, OWNER_USER, f"CODEX-REVIEW {TASK} {sha} {word}", app=app)


class FakeReader:
    """Routes for GET paths; records every request. Exceptions are raised."""

    def __init__(self):
        self.routes, self.texts, self.requests = {}, {}, []

    def request(self, method, path, body=None):
        self.requests.append((method, path, body))
        value = self.routes[path]
        if isinstance(value, Exception):
            raise value
        return copy.deepcopy(value), {}

    def text(self, path):
        self.requests.append(("GET", path, None))
        value = self.texts[path]
        if isinstance(value, Exception):
            raise value
        return value


class World:
    """A consistent synthetic repository state with one loop run and decision."""

    def __init__(self, d=None, runs=None, logs=None):
        self.fake = FakeReader()
        self.pr = {"number": NUMBER, "state": "open", "merged": False, "labels": [],
                   "head": {"ref": f"pilot/{TASK}", "sha": HEAD, "repo": {"full_name": REPO}}}
        self.task = {"task_id": TASK, "max_revision_rounds": 2}
        self.comments, self.reviews, self.timeline = [], [], []
        self.activity = [{"activity_type": "push", "ref": f"refs/heads/pilot/{TASK}", "after": HEAD,
                          "timestamp": "2026-12-08T11:00:00Z", "actor": {"login": IMPL}}]
        self.main = MAIN
        self.workflow = {"path": dl.LOOP_WORKFLOW, "state": "active"}
        self.active = {s: [] for s in dl.NOT_COMPLETED}
        self.runs = runs if runs is not None else [run(500)]
        self.logs = logs if logs is not None else {500: log(line(d or decision()))}

    def reader(self):
        f = self.fake
        f.routes.clear()
        f.texts.clear()
        for s, runs in self.active.items():
            f.routes[f"{RUNS}?status={s}&per_page=100"] = {"total_count": len(runs),
                                                           "workflow_runs": runs}
        for page in range(1, 11):
            f.routes[f"{RUNS}?status=completed&per_page=100&page={page}"] = {
                "workflow_runs": self.runs[(page - 1) * 100:page * 100]}
        for r in self.runs:
            rid = r["id"]
            f.routes[f"/repos/{REPO}/actions/runs/{rid}/jobs"] = {"total_count": 1, "jobs": [
                {"id": rid * 10, "name": dl.LOOP_JOB, "run_id": rid, "status": "completed",
                 "conclusion": "success"}]}
            f.texts[f"/repos/{REPO}/actions/jobs/{rid * 10}/logs"] = self.logs.get(rid, log())
        enc = base64.b64encode(json.dumps(self.task).encode()).decode()
        f.routes[f"/repos/{REPO}/pulls/{NUMBER}"] = self.pr
        f.routes[f"/repos/{REPO}/contents/tasks/{TASK}.json?ref=main"] = {"content": enc}
        f.routes[f"/repos/{REPO}/issues/{NUMBER}/comments?per_page=100"] = self.comments
        f.routes[f"/repos/{REPO}/pulls/{NUMBER}/reviews?per_page=100"] = self.reviews
        f.routes[f"/repos/{REPO}/activity?ref=refs%2Fheads%2Fpilot%2F{TASK}&direction=desc"
                 "&per_page=100"] = self.activity
        f.routes[f"/repos/{REPO}/git/ref/heads/main"] = {"object": {"sha": self.main}}
        f.routes[f"/repos/{REPO}/issues/{NUMBER}/timeline?per_page=100"] = self.timeline
        f.routes[f"/repos/{REPO}/actions/workflows/orchestrator-loop.yml"] = self.workflow
        f.routes[f"/repos/{REPO}/compare/{HEAD}...{NEW}"] = {"status": "ahead"}
        f.routes[f"/repos/{REPO}/compare/{OLD}...{HEAD}"] = {"status": "ahead"}
        return dl.DeliveryReader(f)

    def plan(self):
        return dl.due_actions(self.reader(), NUMBER)


def kinds(p):
    return [d.kind for d in p.due]


class PlannerStateTests(unittest.TestCase):
    """Criterion 3.2: every planner state, keys and done evidence."""

    def test_review_due_with_marker_and_owner_mention(self):
        p = World().plan()
        self.assertEqual(kinds(p), [dl.REVIEW_DUE], p.reasons)
        due = p.due[0]
        self.assertEqual(due.key, key(dl.REVIEW_DUE))
        self.assertTrue(due.body.startswith(f"@{OWNER} "))
        self.assertIn(dl.REVIEW_DUE_MARKER.format(key=due.key), due.body)
        self.assertNotIn("@codex", due.body.lower())
        self.assertIn("review-due", due.done_evidence)

    def test_review_due_is_done_once_the_implementer_marker_exists(self):
        w = World()
        marker = dl.REVIEW_DUE_MARKER.format(key=key(dl.REVIEW_DUE))
        w.comments = [comment(1, {"login": "someone", "type": "User"}, marker)]
        self.assertEqual(kinds(w.plan()), [dl.REVIEW_DUE])       # another user's marker: not done
        w.comments.append(comment(2, IMPL_USER, f"notice\n{marker}", app={"slug": "claude"}))
        p = w.plan()
        self.assertEqual(p.due, ())
        self.assertIn("already posted (done)", p.reasons[0])

    def test_no_review_due_when_codex_already_acts_on_the_head(self):
        cases = {"state": [base.state_comment(commit=HEAD, status="running")],
                 "receipt": [base.receipt(prefix=HEAD[:10])]}
        for label, comments in cases.items():
            with self.subTest(label=label):
                w = World()
                w.comments = comments
                self.assertEqual(World.plan(w).due, ())
        w = World()
        w.reviews = [codex_review(HEAD)]
        self.assertEqual(w.plan().due, ())
        w = World()
        w.comments = [base.state_comment(commit=OLD)]          # state for an older head only
        self.assertEqual(kinds(w.plan()), [dl.REVIEW_DUE])

    def test_fix_due_within_rounds(self):
        w = World(decision(ga.NEEDS_REVISION))
        w.reviews = [codex_review(HEAD)]
        p = w.plan()
        self.assertEqual(kinds(p), [dl.FIX], p.reasons)
        self.assertEqual(p.due[0].key, key(dl.FIX))
        self.assertEqual(p.due[0].body, "")
        self.assertIn("correction round 1 of 2", p.reasons[-1])
        self.assertIn("descends from", p.due[0].done_evidence)

    def test_fix_needs_the_request_fix_key_for_the_head(self):
        for actions in ([], [{"kind": ga.REQUEST_FIX, "key": key(ga.REQUEST_FIX, OLD)}],
                        [{"kind": ga.NOTIFY_OWNER_READY, "key": key(ga.NOTIFY_OWNER_READY)}]):
            with self.subTest(actions=actions):
                self.assertEqual(World(decision(ga.NEEDS_REVISION, actions=actions)).plan().due, ())

    def test_notify_owner_due_and_done(self):
        w = World(decision(ga.READY))
        p = w.plan()
        self.assertEqual(kinds(p), [dl.NOTIFY_OWNER])
        body = p.due[0].body
        self.assertTrue(body.startswith(f"@{OWNER} "))
        self.assertIn(f"`CODEX-REVIEW {TASK} {HEAD} APPROVED`", body)
        self.assertIn("pilot-status", body)
        w.comments = [comment(3, IMPL_USER, body)]
        self.assertEqual(w.plan().due, ())

    def test_nothing_due_for_blocked_paused_waiting(self):
        for status in (ga.BLOCKED, ga.PAUSED, ga.WAITING):
            with self.subTest(status=status):
                p = World(decision(status)).plan()
                self.assertEqual(p.due, ())
                self.assertIn(f"nothing is due for {status}", p.reasons[0])

    def test_decision_for_an_older_head(self):
        w = World(decision(ga.NEEDS_REVISION))
        w.pr["head"]["sha"] = NEW
        w.activity[0]["after"] = NEW
        p = w.plan()
        self.assertEqual(p.due, ())
        self.assertIn("FIX done", p.reasons[0])
        w2 = World(decision(ga.READY))
        w2.pr["head"]["sha"] = NEW
        w2.activity[0]["after"] = NEW
        self.assertIn("older head", w2.plan().reasons[0])

    def test_keys_are_stable_and_distinct(self):
        self.assertEqual(dl.action_key(dl.FIX, NUMBER, HEAD), dl.action_key(dl.FIX, NUMBER, HEAD))
        keys = {dl.action_key(k, n, h) for k in (dl.REVIEW_DUE, dl.FIX, dl.NOTIFY_OWNER)
                for n in (NUMBER, NUMBER + 1) for h in (HEAD, NEW)}
        self.assertEqual(len(keys), 12)
        self.assertTrue(all(dl.KEY.fullmatch(k) for k in keys))

    def test_same_plan_after_a_restart(self):
        w = World(decision(ga.READY))
        first, second = w.plan(), w.plan()
        self.assertEqual(first, second)

    def test_invalid_round_limit(self):
        for limit in (None, "2", -1, True):
            with self.subTest(limit=limit):
                w = World(decision(ga.NEEDS_REVISION))
                w.task["max_revision_rounds"] = limit
                self.assertEqual(w.plan().due, ())


class RoundCountingTests(unittest.TestCase):
    """Criterion 3.2 (revision 4): Codex and owner CHANGES_REQUESTED rounds together."""

    def world(self, reviews=(), comments=()):
        w = World(decision(ga.NEEDS_REVISION))
        w.reviews, w.comments = list(reviews), list(comments)
        return w

    def test_codex_and_owner_rounds_are_counted_together(self):
        w = self.world([codex_review(OLD, 1), codex_review(HEAD, 2)], [verdict(NEW, cid=801)])
        p = w.plan()
        self.assertEqual(p.due, ())
        self.assertIn("revision rounds exceeded (3/2)", p.reasons[0])

    def test_round_three_blocks_and_round_two_is_due(self):
        self.assertIn("(3/2)", self.world([codex_review(s, i) for i, s in
                                           enumerate((OLD, NEW, HEAD))]).plan().reasons[0])
        self.assertEqual(kinds(self.world([codex_review(OLD, 1), codex_review(HEAD, 2)]).plan()),
                         [dl.FIX])

    def test_same_head_with_codex_findings_and_owner_verdict_counts_once(self):
        w = self.world([codex_review(OLD, 1)], [verdict(OLD), ])
        self.assertEqual(dl.correction_rounds(w.comments, w.reviews, TASK)[0], 1)

    def test_app_posted_owner_verdict_does_not_count(self):
        w = self.world([codex_review(OLD, 1), codex_review(HEAD, 2)], [verdict(NEW, app=APP)])
        self.assertEqual(dl.correction_rounds(w.comments, w.reviews, TASK)[0], 2)
        self.assertEqual(kinds(w.plan()), [dl.FIX])
        edited = verdict(HEAD)
        edited["updated_at"] = "2026-12-08T11:31:00Z"
        self.assertEqual(dl.correction_rounds([edited], [], TASK)[1], set())

    def test_owner_changes_requested_on_the_head_stops_fix(self):
        p = self.world([codex_review(HEAD)], [verdict(HEAD)]).plan()
        self.assertEqual(p.due, ())
        self.assertIn("owner directs the fix", p.reasons[0])


class NoticeTests(unittest.TestCase):
    def test_review_due_notice_never_contains_codex_mention(self):
        for owner in (OWNER, "x"):
            text = dl.review_due_notice(TASK, NUMBER, HEAD, key(dl.REVIEW_DUE), owner)
            self.assertNotIn("@codex", text.lower())
        with self.assertRaises(ValueError):
            dl.review_due_notice(TASK, NUMBER, HEAD, key(dl.REVIEW_DUE), owner="codex")

    def test_notices_are_gate_inert(self):
        """Criterion 3.4: not a verdict, a stage declaration or reviewer evidence."""
        notices = [dl.review_due_notice(TASK, NUMBER, HEAD, key(dl.REVIEW_DUE)),
                   dl.owner_notice(TASK, NUMBER, HEAD, key(dl.NOTIFY_OWNER))]
        for text in notices:
            first = text.split("\n", 1)[0]
            self.assertFalse(first.startswith("CODEX-REVIEW"))
            self.assertFalse(first.startswith(stage_scope.DECLARATION_PREFIX))
            for user, assoc in ((IMPL_USER, "NONE"), (OWNER_USER, "OWNER")):
                c = comment(9, user, text, assoc=assoc)
                self.assertEqual(pilot_status.classify_verdicts([c], OWNER, TASK), [])
        # Through the adapter: implementer notices change nothing in a READY snapshot.
        f = base.make()
        for i, text in enumerate(notices):
            f["comments"].append(comment(900 + i, IMPL_USER, text, updated="2026-11-28T10:06:00Z",
                                         app={"slug": "claude"}))
        f["edit_provenance"] = base.provenance_for(f)
        f["comments_recheck"] = copy.deepcopy(f["comments"])
        f["pr"]["comments"] = f["pr_recheck"]["comments"] = len(f["comments"])
        self.assertEqual(ga.evaluate(f).status, ga.READY)
        self.assertEqual(loop.loop_problem(dict(f, comments=[c for c in f["comments"]
                                                             if c.get("user", {}).get("login") != OWNER],
                                                comments_recheck=[])), "")


class RetrievalTrustTests(unittest.TestCase):
    """Criterion 3.1: trusted run."""

    def test_untrusted_runs_are_not_decision_sources(self):
        cases = [run(500, path=".github/workflows/other.yml"), run(500, branch="pilot/T-005"),
                 run(500, event="workflow_dispatch"), run(500, event="pull_request"),
                 run(500, conclusion="failure"), run(500, conclusion="cancelled"),
                 run(500, conclusion="startup_failure"), run(500, repo="someone/fork"),
                 run(500, path=None), dict(run(500), id=True)]
        for r in cases:
            with self.subTest(run=r):
                p = World(runs=[r]).plan()
                self.assertEqual(p.due, ())
                self.assertIn("nothing is due", p.reasons[0])

    def test_newer_untrusted_run_is_skipped_for_an_older_trusted_one(self):
        w = World(runs=[run(501, event="pull_request_target", branch="pilot/T-005"), run(500)],
                  logs={501: log(line(decision(ga.READY))), 500: log(line(decision()))})
        self.assertEqual(kinds(w.plan()), [dl.REVIEW_DUE])

    def test_the_run_needs_exactly_one_successful_loop_job(self):
        bad_jobs = [{"total_count": 2, "jobs": [{}, {}]}, {"total_count": 0, "jobs": []},
                    {"total_count": 1, "jobs": [{"id": 5000, "name": "other", "run_id": 500,
                                                 "status": "completed", "conclusion": "success"}]},
                    {"total_count": 1, "jobs": [{"id": 5000, "name": "evaluate", "run_id": 499,
                                                 "status": "completed", "conclusion": "success"}]},
                    {"total_count": 1, "jobs": [{"id": 5000, "name": "evaluate", "run_id": 500,
                                                 "status": "completed", "conclusion": "failure"}]}]
        for jobs in bad_jobs:
            with self.subTest(jobs=jobs):
                w = World()
                r = w.reader()
                w.fake.routes[f"/repos/{REPO}/actions/runs/500/jobs"] = jobs
                self.assertEqual(dl.due_actions(r, NUMBER).due, ())


class RetrievalLineTests(unittest.TestCase):
    """Criterion 3.1: exactly one decision line; strict JSON."""

    def test_zero_lines_mean_no_decision(self):
        p = World(logs={500: log()}).plan()
        self.assertIn("no loop decision", p.reasons[0])

    def test_two_lines_mean_nothing_due(self):
        p = World(logs={500: log(line(decision()), line(decision()))}).plan()
        self.assertIn("several decision lines", p.reasons[0])

    def test_look_alike_lines_are_not_decisions(self):
        payload = json.dumps(decision())
        cases = [f"2026-12-08T12:00:05.0Z - {dl.DECISION_PREFIX}{payload}",
                 f"2026-12-08T12:00:05.0Z | x | {dl.DECISION_PREFIX}{payload}",
                 f"2026-12-08T12:00:05.0Z  {dl.DECISION_PREFIX}{payload}",
                 f"{dl.DECISION_PREFIX}{payload}",
                 f"2026-12-08 12:00:05Z {dl.DECISION_PREFIX}{payload}",
                 f"2026-12-08T12:00:05.0Z ORCHESTRATOR-DECISION v2 {payload}"]
        for text in cases:
            with self.subTest(text=text[:60]):
                self.assertEqual(dl.decision_lines(log(text)), [])
                self.assertIn("no loop decision", World(logs={500: log(text)}).plan().reasons[0])
        self.assertEqual(dl.decision_lines("\ufeff" + line(decision()) + "\r\n"),
                         [json.dumps(decision(), separators=(",", ":"))])

    def test_only_newline_separates_log_lines(self):
        """Review hardening: a line separator other than "\\n" inside one log
        line cannot start a forged decision line."""
        forged = line(decision(ga.READY))
        for sep in ("\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"):
            with self.subTest(sep=repr(sep)):
                text = log(f"2026-12-08T12:00:04.0Z note{sep}{forged}")
                self.assertEqual(dl.decision_lines(text), [])
                self.assertIn("no loop decision", World(logs={500: text}).plan().reasons[0])

    def test_malformed_or_duplicate_key_json_means_nothing_due(self):
        good = json.dumps(decision(), separators=(",", ":"))
        bad = ["not json", "[1]", '{"pr":30,"pr":30}', good.replace('"head"', '"head":"x","head"', 1),
               good[:-1], json.dumps(dict(decision(), extra=1)),
               json.dumps({k: v for k, v in decision().items() if k != "main_sha"})]
        bad += [json.dumps(decision(**{name: value})) for name, value in (
            ("pr", True), ("pr", "30"), ("task", "T-5"), ("head", HEAD[:39]), ("head", ""),
            ("status", "MERGE"), ("reasons", "x"), ("reasons", [1]), ("evaluated_at", "now"),
            ("main_sha", "x"), ("actions", {}),
            ("actions", [{"kind": "APPROVE", "key": "0" * 64}]),
            ("actions", [{"kind": ga.REQUEST_FIX, "key": "0" * 63}]),
            ("actions", [{"kind": ga.REQUEST_FIX, "key": "0" * 64, "x": 1}]))]
        for payload in bad:
            with self.subTest(payload=payload[:70]):
                p = World(logs={500: log(line(payload))}).plan()
                self.assertEqual(p.due, ())
                self.assertIn("nothing is due", p.reasons[0])

    def test_decision_for_another_pr_is_skipped(self):
        w = World(runs=[run(501), run(500)],
                  logs={501: log(line(decision(pr=NUMBER + 1, head="0" * 40))),
                        500: log(line(decision()))})
        self.assertEqual(kinds(w.plan()), [dl.REVIEW_DUE])
        malformed_other = json.dumps(dict(decision(pr=NUMBER + 1), head=""))
        w = World(runs=[run(501), run(500)],
                  logs={501: log(line(malformed_other)), 500: log(line(decision()))})
        self.assertEqual(kinds(w.plan()), [dl.REVIEW_DUE])

    def test_another_task_or_head(self):
        self.assertIn("another task", World(decision(task="T-006")).plan().reasons[0])
        self.assertIn("older head", World(decision(head=OLD)).plan().reasons[0])


class RetrievalFreshnessTests(unittest.TestCase):
    """Criterion 3.1: newest run, no active run, evaluated_at and main_sha."""

    def test_newest_run_by_id_is_used(self):
        w = World(runs=[run(500), run(502), run(501)],
                  logs={500: log(line(decision(ga.READY))), 502: log(line(decision())),
                        501: log(line(decision(ga.BLOCKED)))})
        p = w.plan()
        self.assertEqual(kinds(p), [dl.REVIEW_DUE])

    def test_queued_or_in_progress_run_means_nothing_due(self):
        for status in dl.NOT_COMPLETED:
            with self.subTest(status=status):
                w = World()
                w.active[status] = [run(600, status=status, conclusion=None)]
                self.assertIn("queued or in progress", w.plan().reasons[0])

    def test_completed_action_required_runs_never_block(self):
        """PR #29 review: the status filter also matches conclusions, and
        action_required is the conclusion of a completed run."""
        self.assertNotIn("action_required", dl.NOT_COMPLETED)
        old = run(400, conclusion="action_required")
        for status in dl.NOT_COMPLETED:
            with self.subTest(status=status):
                w = World(runs=[run(500), old])
                w.active[status] = [copy.deepcopy(old)]           # listed, but completed
                self.assertEqual(kinds(w.plan()), [dl.REVIEW_DUE])
                self.assertFalse(any("status=action_required" in p for _, p, _ in w.fake.requests))

    def test_active_run_list_must_be_complete_and_well_formed(self):
        w = World()
        r = w.reader()
        w.fake.routes[f"{RUNS}?status=waiting&per_page=100"] = {
            "total_count": 2, "workflow_runs": [run(400, conclusion="action_required")]}
        self.assertIn("incomplete", dl.due_actions(r, NUMBER).reasons[0])
        for listed in ([{"id": 601}], [run(601, status=None)], "x", [1]):
            with self.subTest(listed=listed):
                w = World()
                r = w.reader()
                w.fake.routes[f"{RUNS}?status=queued&per_page=100"] = {
                    "total_count": 1, "workflow_runs": listed}
                self.assertEqual(dl.due_actions(r, NUMBER).due, ())

    def test_a_run_that_starts_during_retrieval_means_nothing_due(self):
        w = World()
        r = w.reader()
        path = f"{RUNS}?status=in_progress&per_page=100"
        replies = iter([{"total_count": 0, "workflow_runs": []},
                        {"total_count": 1, "workflow_runs": [run(601, status="in_progress",
                                                                 conclusion=None)]}])
        original = w.fake.request

        def request(method, p, body=None):
            if p == path:
                w.fake.requests.append((method, p, body))
                return next(replies), {}
            return original(method, p, body)
        w.fake.request = request
        self.assertIn("queued or in progress", dl.due_actions(r, NUMBER).reasons[0])

    def test_bound_of_fifty_runs(self):
        decided = {1: log(line(decision()))}
        runs = [run(i) for i in range(1, 52)]                    # the decision is in the 51st newest
        self.assertIn("newest 50 runs", World(runs=runs, logs=decided).plan().reasons[0])
        runs = [run(i) for i in range(1, 51)]                    # ... and now the 50th newest
        self.assertEqual(kinds(World(runs=runs, logs=decided).plan()), [dl.REVIEW_DUE])
        many = [run(i) for i in range(250, 0, -1)]               # API order: newest first
        w = World(runs=many, logs={250: log(line(decision()))})
        self.assertEqual(kinds(w.plan()), [dl.REVIEW_DUE])

    def test_evaluated_at_older_than_push_comment_or_review(self):
        later = "2026-12-08T12:00:01Z"
        w = World()
        w.activity[0]["timestamp"] = later
        self.assertIn("older than the latest", w.plan().reasons[0])
        w = World()
        w.comments = [comment(1, OWNER_USER, "hello", updated=later)]
        self.assertIn("older than the latest", w.plan().reasons[0])
        w = World()
        w.reviews = [dict(codex_review(OLD), submitted_at=later)]
        self.assertIn("older than the latest", w.plan().reasons[0])
        w = World()
        w.comments = [comment(1, OWNER_USER, "same second", updated=EVALUATED)]
        w.activity[0]["timestamp"] = EVALUATED
        w.reviews = [dict(codex_review(OLD), submitted_at="2026-12-08T12:00:00.000Z")]
        self.assertEqual(kinds(w.plan()), [dl.REVIEW_DUE])        # exactly equal is fresh

    def test_a_fraction_of_a_second_later_is_newer(self):
        """PR #29 review: fractional seconds are kept; less than a second is still newer."""
        for later in ("2026-12-08T12:00:00.900Z", "2026-12-08T12:00:00.001Z",
                      "2026-12-08T12:00:00.0000001Z"):
            for where in ("push", "comment", "review"):
                with self.subTest(later=later, where=where):
                    w = World(decision(ga.NEEDS_REVISION))
                    w.reviews = [codex_review(HEAD)]
                    if where == "push":
                        w.activity[0]["timestamp"] = later
                    elif where == "comment":
                        w.comments = [comment(1, OWNER_USER, "hello", updated=later)]
                    else:
                        w.reviews = [codex_review(HEAD, submitted=later)]
                    p = w.plan()
                    self.assertEqual(p.due, ())
                    self.assertIn("older than the latest", p.reasons[0])

    def test_earlier_fractions_stay_fresh(self):
        w = World(decision(ga.NEEDS_REVISION))
        w.reviews = [codex_review(HEAD, submitted="2026-12-08T11:59:59.9999999Z")]
        w.activity[0]["timestamp"] = "2026-12-08T11:59:59.999Z"
        w.comments = [comment(1, OWNER_USER, "hi", updated="2026-12-08T11:59:59Z")]
        self.assertEqual(kinds(w.plan()), [dl.FIX])

    def test_utc_instant(self):
        a = dl.utc_instant("2026-12-08T12:00:00Z")
        self.assertEqual(a, dl.utc_instant("2026-12-08T12:00:00.000Z"))
        self.assertLess(a, dl.utc_instant("2026-12-08T12:00:00.0000001Z"))
        self.assertLess(dl.utc_instant("2026-12-08T11:59:59.999999999Z"), a)
        for bad in (None, "", "2026-12-08 12:00:00Z", "2026-12-08T12:00:00", "2026-13-40T12:00:00Z",
                    "2026-12-08T12:00:00.Z", 5):
            self.assertIsNone(dl.utc_instant(bad), bad)

    def test_head_push_time_must_be_known(self):
        w = World()
        w.activity[0]["after"] = OLD
        self.assertIn("missing or malformed", w.plan().reasons[0])

    def test_main_sha_mismatch(self):
        w = World()
        w.main = "e" * 40
        self.assertIn("older loop code", w.plan().reasons[0])

    def test_unreadable_log_or_list_means_nothing_due(self):
        w = World()
        r = w.reader()
        w.fake.texts[f"/repos/{REPO}/actions/jobs/5000/logs"] = RuntimeError("gone")
        self.assertEqual(dl.due_actions(r, NUMBER).reasons, ("nothing is due: read failed: RuntimeError",))
        w = World()
        r = w.reader()
        w.fake.routes[f"{RUNS}?status=completed&per_page=100&page=1"] = {"runs": []}
        self.assertIn("malformed", dl.due_actions(r, NUMBER).reasons[0])
        w = World()
        r = w.reader()
        w.fake.routes[f"{RUNS}?status=queued&per_page=100"] = {}
        self.assertIn("malformed", dl.due_actions(r, NUMBER).reasons[0])

    def test_non_pilot_or_fork_pr(self):
        for change in ({"ref": "feature/x"}, {"repo": {"full_name": "someone/fork"}}):
            with self.subTest(change=change):
                w = World()
                w.pr["head"].update(change)
                self.assertIn("pilot/T-xxx", w.plan().reasons[0])


class PrewriteTests(unittest.TestCase):
    """Criterion 3.3: the live-state re-check before every write and before a push."""

    def check(self, w, head=HEAD):
        return dl.prewrite_problem(w.reader(), NUMBER, head)

    def test_open_unpaused_active_passes(self):
        self.assertEqual(self.check(World()), "")

    def test_each_failure_blocks(self):
        cases = {
            "closed": lambda w: w.pr.update(state="closed"),
            "merged": lambda w: w.pr.update(state="closed", merged=True),
            "merged flag missing": lambda w: w.pr.pop("merged"),
            "head changed": lambda w: w.pr["head"].update(sha=NEW),
            "paused": lambda w: w.pr.update(labels=[{"name": ga.PAUSE_LABEL}]),
            "labels malformed": lambda w: w.pr.update(labels="x"),
            "workflow disabled": lambda w: w.workflow.update(state="disabled_manually"),
            "workflow other": lambda w: w.workflow.update(path=".github/workflows/x.yml"),
        }
        for label, change in cases.items():
            with self.subTest(label=label):
                w = World()
                change(w)
                self.assertNotEqual(self.check(w), "")

    def test_failed_reads_block(self):
        for path in (f"/repos/{REPO}/pulls/{NUMBER}",
                     f"/repos/{REPO}/actions/workflows/orchestrator-loop.yml"):
            with self.subTest(path=path):
                w = World()
                r = w.reader()
                w.fake.routes[path] = RuntimeError("down")
                self.assertEqual(dl.prewrite_problem(r, NUMBER, HEAD),
                                 "live state could not be read: RuntimeError")

    def test_closed_or_paused_between_decision_and_write(self):
        for change in (lambda w: w.pr.update(state="closed"),
                       lambda w: w.pr.update(state="closed", merged=True),
                       lambda w: w.pr.update(labels=[{"name": ga.PAUSE_LABEL}]),
                       lambda w: w.workflow.update(state="disabled_manually")):
            w = World(decision(ga.READY))
            self.assertEqual(kinds(w.plan()), [dl.NOTIFY_OWNER])          # decision is fresh
            change(w)
            self.assertNotEqual(self.check(w), "")                        # no write

    def test_closed_between_prepared_fix_and_push(self):
        w = World(decision(ga.NEEDS_REVISION))
        w.reviews = [codex_review(HEAD)]
        self.assertEqual(kinds(w.plan()), [dl.FIX])
        self.assertEqual(self.check(w), "")                              # before preparing
        self.assertEqual(dl.fast_forward_problem(HEAD, [NEW, HEAD, OLD]), "")
        w.pr["state"] = "closed"                                          # while preparing
        self.assertEqual(self.check(w), "pull request is not open (closed or merged)")
        w = World(decision(ga.NEEDS_REVISION))
        w.pr["labels"] = [{"name": ga.PAUSE_LABEL}]
        self.assertIn("orchestrator-paused", self.check(w))

    def test_fast_forward_of_the_decided_head(self):
        self.assertEqual(dl.fast_forward_problem(HEAD, [NEW, HEAD]), "")
        self.assertIn("adds no commit", dl.fast_forward_problem(HEAD, [HEAD, OLD]))
        self.assertIn("does not descend", dl.fast_forward_problem(HEAD, [NEW, OLD]))
        for bad in ([], None, ["x"], (NEW, 5)):
            self.assertIn("malformed", dl.fast_forward_problem(HEAD, bad))


def label_event(kind="unlabeled", user=OWNER_USER, name=ga.PAUSE_LABEL, app=None, keep_app=True,
                created="2026-12-08T11:50:00Z"):
    event = {"event": kind, "actor": copy.deepcopy(user), "label": {"name": name},
             "created_at": created}
    if keep_app:
        event["performed_via_github_app"] = app
    return event


class PauseRemovalTests(unittest.TestCase):
    """Stage 4 finding: label events reach the loop only through
    pull_request_target runs, which never give a trusted decision, so the agent
    applies rule 2.4 itself, when planning and before every write."""

    NON_OWNER_REMOVALS = (
        label_event(user=IMPL_USER), label_event(user=BOT), label_event(user={"login": OWNER, "type": "Bot"}),
        label_event(app=APP), label_event(keep_app=False),
        {"event": "unlabeled", "label": {"name": ga.PAUSE_LABEL}, "performed_via_github_app": None,
         "created_at": "2026-12-08T11:50:00Z"})

    def test_a_pause_removal_by_anyone_but_the_owner_blocks_every_write(self):
        for removal in self.NON_OWNER_REMOVALS:
            with self.subTest(removal=removal):
                for d in (decision(), decision(ga.READY)):
                    w = World(d)
                    w.timeline = [label_event("labeled", user=IMPL_USER), removal]
                    self.assertIn("removed by someone other than the owner",
                                  dl.prewrite_problem(w.reader(), NUMBER, HEAD))
                    p = w.plan()
                    self.assertEqual(p.due, ())
                    self.assertIn("removed by someone other than the owner", p.reasons[0])

    def test_the_same_rule_as_the_loop(self):
        allowed = (label_event(), label_event(user=IMPL_USER, name="documentation"),
                   label_event("labeled", user=IMPL_USER))
        for timeline in [[e] for e in self.NON_OWNER_REMOVALS + allowed]:
            with self.subTest(timeline=timeline):
                facts = {"comments": [], "comments_recheck": [], "reviews": [], "pr_timeline": timeline}
                self.assertEqual(bool(dl.pause_removal_problem(timeline)),
                                 bool(loop.loop_problem(facts)))

    def test_owner_removal_and_other_labels_do_not_block(self):
        w = World()
        w.timeline = [label_event("labeled"), label_event(),
                      label_event(user=IMPL_USER, name="documentation"),
                      {"event": "committed", "sha": HEAD}]
        self.assertEqual(dl.prewrite_problem(w.reader(), NUMBER, HEAD), "")
        self.assertEqual(kinds(w.plan()), [dl.REVIEW_DUE])

    def test_label_changes_alone_do_not_make_a_decision_stale(self):
        w = World()
        w.timeline = [label_event("labeled", name="documentation", created="2026-12-08T12:00:30Z"),
                      label_event(created="2026-12-08T12:00:40Z")]       # the owner's own removal
        self.assertEqual(kinds(w.plan()), [dl.REVIEW_DUE])

    def test_malformed_timeline_or_label_events_mean_nothing_due(self):
        bad_timelines = (["x"], [1], [{"event": "unlabeled", "actor": OWNER_USER,
                                       "performed_via_github_app": None,
                                       "created_at": "2026-12-08T11:50:00Z"}],
                         [label_event(name=None)])
        for timeline in bad_timelines:
            with self.subTest(timeline=timeline):
                w = World()
                w.timeline = timeline
                self.assertEqual(w.plan().due, ())
        w = World()
        r = w.reader()
        w.fake.routes[f"/repos/{REPO}/issues/{NUMBER}/timeline?per_page=100"] = RuntimeError("down")
        self.assertEqual(dl.prewrite_problem(r, NUMBER, HEAD), "live state could not be read: RuntimeError")
        self.assertEqual(dl.due_actions(r, NUMBER).due, ())
        w = World()
        r = w.reader()
        w.fake.routes[f"/repos/{REPO}/issues/{NUMBER}/timeline?per_page=100"] = {"not": "a list"}
        self.assertNotEqual(dl.prewrite_problem(r, NUMBER, HEAD), "")

    def test_non_owner_unpause_after_a_fresh_decision(self):
        """The Stage 4 scenario: the decision predates the pause; then the owner
        pauses and someone else removes the label. No write follows."""
        w = World(decision())
        self.assertEqual(kinds(w.plan()), [dl.REVIEW_DUE])
        w.timeline = [label_event("labeled", created="2026-12-08T12:00:10Z"),
                      label_event(user=IMPL_USER, created="2026-12-08T12:00:20Z")]
        self.assertEqual(w.plan().due, ())
        self.assertIn("removed by someone other than the owner",
                      dl.prewrite_problem(w.reader(), NUMBER, HEAD))


class ReadOnlyTests(unittest.TestCase):
    def test_reader_allows_only_get_on_this_repository(self):
        r = dl.DeliveryReader(FakeReader())
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            with self.assertRaises(dl.ReadOnlyViolation):
                r.request(method, f"/repos/{REPO}/issues/{NUMBER}/comments")
        with self.assertRaises(dl.ReadOnlyViolation):
            r.request("GET", f"/repos/{REPO}/pulls/1", {"body": "x"})
        for path in ("/repos/someone/other/pulls/1", "/user", "/graphql", f"/repos/{REPO}"):
            with self.assertRaises(dl.ReadOnlyViolation):
                r.request("GET", path)
            with self.assertRaises(dl.ReadOnlyViolation):
                r.text(path)

    def test_planning_sends_only_get(self):
        w = World(decision(ga.READY))
        w.plan()
        self.assertTrue(w.fake.requests)
        self.assertTrue(all(m == "GET" and b is None for m, _, b in w.fake.requests))

    def test_gh_client_runs_only_gh_api_get(self):
        calls = []

        def fake_run(cmd, **kw):
            calls.append(cmd)
            out = b'HTTP/1.1 200 OK\r\nLink: <https://api.github.com/x?page=2>; rel="next"\r\n\r\n{"a": 1}'
            return subprocess.CompletedProcess(cmd, 0, out, b"")
        gh = dl.GhCli(run=fake_run)
        data, headers = gh.request("GET", f"/repos/{REPO}/pulls/1")
        self.assertEqual(data, {"a": 1})
        self.assertIn("rel=\"next\"", headers["link"])
        self.assertEqual(calls, [["gh", "api", "--include", "--method", "GET", f"/repos/{REPO}/pulls/1"]])
        with self.assertRaises(dl.ReadOnlyViolation):
            gh.request("POST", f"/repos/{REPO}/pulls/1")
        self.assertEqual(len(calls), 1)

    def test_gh_client_fails_closed(self):
        outputs = [(1, b"HTTP/1.1 200 OK\n\n{}"), (0, b"HTTP/1.1 404 Not Found\n\n{}"),
                   (0, b"garbage"), (0, b'HTTP/1.1 200 OK\n\n{"a":1,"a":2}')]
        for code, out in outputs:
            with self.subTest(out=out):
                gh = dl.GhCli(run=lambda cmd, **kw: subprocess.CompletedProcess(cmd, code, out, b""))
                with self.assertRaises((RuntimeError, ValueError)):
                    gh.request("GET", f"/repos/{REPO}/pulls/1")

    def test_module_has_no_write_path(self):
        src = Path(dl.__file__).read_text()
        for name in ('"POST"', '"PUT"', '"PATCH"', '"DELETE"', "urlopen", "--field", "-f ",
                     "--input", "ActionLedger", "git push"):
            self.assertNotIn(name, src, name)
        self.assertEqual(src.count("self._run("), 1)


class CommandLineTests(unittest.TestCase):
    def run_cli(self, argv, reader):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = dl.main(argv, reader=reader)
        return code, json.loads(out.getvalue())

    def test_plan_prints_due_actions(self):
        code, out = self.run_cli(["plan", str(NUMBER)], World(decision(ga.READY)).reader())
        self.assertEqual(code, 0)
        self.assertEqual([d["kind"] for d in out["due"]], [dl.NOTIFY_OWNER])

    def test_recheck_exit_codes(self):
        self.assertEqual(self.run_cli(["recheck", str(NUMBER), HEAD], World().reader()),
                         (0, {"ok": True, "problem": ""}))
        w = World()
        w.pr["state"] = "closed"
        code, out = self.run_cli(["recheck", str(NUMBER), HEAD], w.reader())
        self.assertEqual((code, out["ok"]), (3, False))

    def test_entry_point(self):
        self.assertIn('if __name__ == "__main__":\n    sys.exit(main())', Path(dl.__file__).read_text())


class DocumentationTests(unittest.TestCase):
    """Criterion 3.5."""

    def test_procedure_document(self):
        text = (Path(__file__).resolve().parent.parent / "docs" / "ORCHESTRATOR_LOOP.md").read_text()
        for needle in ("explicit activation statement for that\n  task", "about 10 minutes after each",
                       "PR subscription", "REVIEW_DUE", "FIX", "NOTIFY_OWNER", "max_revision_rounds",
                       "Stop conditions", "never force", "Live activation: **BLOCKED**"):
            self.assertIn(needle, text, needle)


if __name__ == "__main__":
    unittest.main()
