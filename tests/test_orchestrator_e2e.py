"""SYNTHETIC end-to-end simulation of the T-005 correction loop (criterion 4.1).

A stateful fake GitHub (``World``) holds one pull request and its history. The
real code runs over it, unchanged and unmocked:

* the Stage 2 runner ``orchestrator.loop.main`` (event parsing, ``fetch_facts``,
  ``evaluate`` with every T-003/T-004 gate, the loop rules 2.3 to 2.5), whose
  standard output becomes a completed ``orchestrator-loop`` run with a job log;
* the Stage 3 delivery module: ``due_actions`` (trusted, fresh retrieval from
  those job logs, then the planner), ``prewrite_problem`` and
  ``fast_forward_problem``.

The delivery agent's only writes (review-due notice, fix push, owner notice)
happen in ``Agent.step`` and only for a due action of the planner, after the
pre-write re-check, with a simulated restart before and after every write.
Owner and Codex actions are simulated external actors. As observed live
(runs 48155036046, 48164642553), ``pull_request_target`` runs fail at startup
and never carry a decision. All data is synthetic; no network call is made.
"""

import base64
import contextlib
import copy
import datetime
import hashlib
import io
import json
import tempfile
import unittest
import urllib.parse
from pathlib import Path

from orchestrator import delivery as dl
from orchestrator import github_adapter as ga
from orchestrator import loop
from tests import test_orchestrator_github as base
from tests.fake_github import http_error

REPO, OWNER, IMPL, NUMBER = base.REPO, base.OWNER, base.IMPL, base.NUMBER
TASK_ID, BRANCH = "T-003", "pilot/T-003"
BOT = dict(base.BOT)
IMPL_USER = dict(base.IMPL_USER)
OWNER_USER = {"login": OWNER, "id": 1001, "type": "User"}
CONNECTOR = {"slug": "chatgpt-codex-connector", "id": 1144995}
CLAUDE_APP = {"slug": "claude", "id": 1236702}
LOOP_MAIN = "4" * 40                       # commit of the loop code on main
T0 = datetime.datetime(2026, 11, 28, 10, 0, 0, tzinfo=datetime.timezone.utc)
FILES = [{"filename": "orchestrator/github_adapter.py", "status": "modified"},
         {"filename": "tests/test_orchestrator_github.py", "status": "modified"}]
LOOP_PATH = "/repos/%s/actions/workflows/orchestrator-loop.yml" % REPO


def sha_for(label):
    return hashlib.sha1(label.encode()).hexdigest()


def iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


class World:
    """A stateful fake GitHub for one pull request (GET, the fixed GraphQL
    query and job logs; mutations only through the actor methods below)."""

    def __init__(self, test):
        tmp = tempfile.TemporaryDirectory()
        test.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        git = self.dir / "checkout" / ".git"
        (git / "refs" / "heads").mkdir(parents=True)
        (git / "HEAD").write_text("ref: refs/heads/main\n")
        (git / "refs" / "heads" / "main").write_text(LOOP_MAIN + "\n")
        self.now = T0
        self.ids = iter(range(1000, 10 ** 6))
        self.state, self.merged, self.labels = "open", False, []
        self.comments, self.reviews, self.timeline, self.activity = [], [], [], []
        self.commits, self.parents = [], {}
        self.ci_runs, self.loop_runs = [], []
        self.workflow_state = "active"
        self.events = []                   # pending loop triggers (name, payload)
        self.writes, self.skipped, self.discarded = [], [], []
        self.decisions = []                # every printed decision, in order
        self.unknown = []                  # any unrouted read (a test bug)
        self.state_comment = None
        self.requests = []
        self.head = None
        self.create_branch()

    # -- clock and ids -------------------------------------------------------

    def tick(self, seconds=10):
        self.now += datetime.timedelta(seconds=seconds)
        return iso(self.now)

    def new_id(self):
        return next(self.ids)

    # -- REST and GraphQL (read-only) ---------------------------------------

    def pr(self):
        return {"number": NUMBER, "state": self.state, "merged": self.merged,
                "created_at": iso(T0), "changed_files": len(FILES),
                "comments": len(self.comments), "commits": len(self.commits),
                "labels": [{"name": n} for n in self.labels], "user": {"login": IMPL},
                "head": {"ref": BRANCH, "sha": self.head, "repo": {"full_name": REPO}},
                "base": {"ref": "main", "sha": base.MAIN_SHA, "repo": {"full_name": REPO}}}

    def provenance(self):
        return base.provenance_for({"comments": self.comments, "reviews": self.reviews})

    def request(self, method, path, body=None):
        self.requests.append((method, path, body))
        if method == "POST" and path == "/graphql":
            return copy.deepcopy(self.provenance()), {}
        if method != "GET" or body is not None:
            raise AssertionError(f"write attempted through a read client: {method} {path}")
        value = self._route(path)
        if isinstance(value, Exception):
            raise value
        return copy.deepcopy(value), {}

    def call(self, method, path, body=None):
        return self.request(method, path, body)[0]

    def text(self, path):
        self.requests.append(("GET", path, None))
        for r in self.loop_runs:
            if r["job"] and path == f"/repos/{REPO}/actions/jobs/{r['job']['id']}/logs":
                return r["log"]
        self.unknown.append(path)
        raise KeyError(path)

    def _route(self, path):
        p = f"/repos/{REPO}"
        parts = urllib.parse.urlsplit(path)
        q = urllib.parse.parse_qs(parts.query)
        route = parts.path
        enc = base64.b64encode(json.dumps(base.TASK).encode()).decode()
        fixed = {
            f"{p}/pulls/{NUMBER}": self.pr(),
            f"{p}/contents/tasks/{TASK_ID}.json": {"content": enc},
            f"{p}/rules/branches/main": base.RULES,
            f"{p}/pulls/{NUMBER}/files": FILES,
            f"{p}/issues/{NUMBER}/comments": self.comments,
            f"{p}/git/ref/lockcheck/task-{TASK_ID}": {"ref": f"refs/lockcheck/task-{TASK_ID}",
                                                      "object": {"type": "tag", "sha": base.TAG_SHA}},
            f"{p}/git/tags/{base.TAG_SHA}": {"sha": base.TAG_SHA, "tag": f"claim-{TASK_ID}",
                                             "message": json.dumps(base.META) + "\n",
                                             "object": {"type": "commit", "sha": base.MAIN_SHA}},
            f"{p}/actions/runs/555": base.CLAIM_RUN,
            f"{p}/pulls/{NUMBER}/reviews": self.reviews,
            f"{p}/pulls/{NUMBER}/commits": [{"sha": s, "author": {"login": IMPL},
                                             "committer": {"login": "web-flow"}} for s in self.commits],
            f"{p}/collaborators/{BOT['login']}/permission": http_error(404, "Not Found"),
            f"{p}/issues/{NUMBER}/timeline": self.timeline,
            f"{p}/activity": self.activity,
            f"{p}/rulesets/27709028": base.RULESET,
            f"{p}/git/ref/heads/main": {"object": {"sha": LOOP_MAIN}},
            LOOP_PATH: {"path": dl.LOOP_WORKFLOW, "state": self.workflow_state},
        }
        if route in fixed:
            if route == f"{p}/activity" and q.get("ref") != [f"refs/heads/{BRANCH}"]:
                return self._unknown(path)
            return fixed[route]
        if route == f"{p}/contents/.github/workflows/tests.yml":
            return {"type": "file", "sha": base.BLOB}
        if route.startswith(f"{p}/commits/") and route.endswith("/check-runs"):
            sha = route.split("/")[-2]
            checks = [r["check"] for r in self.ci_runs if r["run"]["head_sha"] == sha]
            return {"check_runs": checks, "total_count": len(checks)}
        if route == f"{p}/actions/workflows/tests.yml/runs":
            runs = [r["run"] for r in self.ci_runs]
            if "head_sha" in q:
                runs = [r for r in runs if r["head_sha"] == q["head_sha"][0]]
            elif q.get("branch") != [BRANCH]:
                return self._unknown(path)
            return {"workflow_runs": runs, "total_count": len(runs)}
        for r in self.ci_runs:
            if route == f"{p}/actions/runs/{r['run']['id']}/attempts/1/jobs":
                return {"jobs": [r["job"]], "total_count": 1}
        if route.startswith(f"{p}/compare/"):
            older, _, newer = route.rsplit("/", 1)[1].partition("...")
            return {"status": self.compare(older, newer)}
        if route == f"{LOOP_PATH}/runs":
            status = q.get("status", [""])[0]
            if status in dl.NOT_COMPLETED:
                return {"total_count": 0, "workflow_runs": []}
            if status == "completed":
                page = int(q.get("page", ["1"])[0])
                runs = sorted((r["run"] for r in self.loop_runs), key=lambda r: -r["id"])
                return {"workflow_runs": runs[(page - 1) * 100:page * 100], "total_count": len(runs)}
        for r in self.loop_runs:
            if route == f"{p}/actions/runs/{r['run']['id']}/jobs":
                return {"jobs": [r["job"]] if r["job"] else [], "total_count": 1 if r["job"] else 0}
        return self._unknown(path)

    def _unknown(self, path):
        self.unknown.append(path)
        return KeyError(path)

    def compare(self, older, newer):
        if older == newer:
            return "identical"
        seen, sha = set(), self.parents.get(newer)
        while sha and sha not in seen:
            if sha == older:
                return "ahead"
            seen.add(sha)
            sha = self.parents.get(sha)
        return "diverged"

    def ancestry(self, sha):
        out = []
        while sha:
            out.append(sha)
            sha = self.parents.get(sha)
        return out

    # -- branch, CI and events ----------------------------------------------

    def _ci(self, sha):
        t = self.tick(5)
        rid = self.new_id()
        run = {"id": rid, "path": ".github/workflows/tests.yml", "event": "pull_request",
               "head_sha": sha, "head_branch": BRANCH, "repository": {"full_name": REPO},
               "head_repository": {"full_name": REPO}, "pull_requests": [{"number": NUMBER}],
               "run_attempt": 1, "status": "completed", "conclusion": "success", "created_at": t}
        job = {"id": rid, "run_id": rid, "run_attempt": 1, "head_sha": sha, "name": "unittest",
               "status": "completed", "conclusion": "success",
               "check_run_url": f"https://api.github.com/repos/{REPO}/check-runs/{rid}"}
        check = {"id": rid, "name": "unittest", "head_sha": sha, "status": "completed",
                 "conclusion": "success", "app": {"slug": "github-actions", "id": 15368}}
        self.ci_runs.append({"run": run, "job": job, "check": check})
        self.prt("synchronize")
        self.events.append(("workflow_run", {
            "action": "completed", "repository": {"full_name": REPO},
            "workflow_run": {"path": ".github/workflows/tests.yml", "head_branch": BRANCH,
                             "pull_requests": [{"number": NUMBER, "head": {"ref": BRANCH}}],
                             "repository": {"full_name": REPO},
                             "head_repository": {"full_name": REPO}}}))

    def _push_record(self, kind, before, after):
        self.activity.insert(0, {"id": self.new_id(), "activity_type": kind,
                                 "ref": f"refs/heads/{BRANCH}", "before": before, "after": after,
                                 "timestamp": self.tick(), "actor": dict(IMPL_USER)})

    def create_branch(self):
        first = sha_for("commit-1")
        self.commits, self.parents[first], self.head = [first], None, first
        self._push_record("branch_creation", "0" * 40, first)
        self.timeline.append({"event": "committed", "sha": first})
        self.prt("opened")
        self._ci(first)

    def prt(self, action):
        """A pull_request_target run: it fails at startup (GitHub's default
        policy for public repositories) and has no job and no decision."""
        rid = self.new_id()
        self.loop_runs.append({"run": {"id": rid, "event": "pull_request_target",
                                       "head_branch": BRANCH, "path": dl.LOOP_WORKFLOW,
                                       "status": "completed", "conclusion": "startup_failure",
                                       "repository": {"full_name": REPO}},
                               "job": None, "log": ""})

    def comment_event(self, action):
        self.events.append(("issue_comment", {
            "action": action, "repository": {"full_name": REPO},
            "issue": {"number": NUMBER, "pull_request": {"url": f"https://api.github.com{REPO}"}}}))

    def run_loop(self, name, payload):
        """The real Stage 2 runner; its stdout becomes a completed run's job log."""
        self.tick(3)
        event_file = self.dir / f"event-{len(self.loop_runs)}.json"
        event_file.write_text(json.dumps(payload))
        env = {"GITHUB_EVENT_NAME": name, "GITHUB_EVENT_PATH": str(event_file),
               "GITHUB_REPOSITORY": REPO, "GITHUB_TOKEN": "synthetic"}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = loop.main(env, client=self, root=self.dir / "checkout", now=lambda: self.now)
        stamp = self.now.strftime("%Y-%m-%dT%H:%M:%S") + ".1234567Z"
        log = "﻿" + "".join(f"{stamp} {l}\n" for l in out.getvalue().splitlines())
        rid = self.new_id()
        self.loop_runs.append({"run": {"id": rid, "event": name, "head_branch": "main",
                                       "path": dl.LOOP_WORKFLOW, "status": "completed",
                                       "conclusion": "success" if code == 0 else "failure",
                                       "repository": {"full_name": REPO}},
                               "job": {"id": rid + 500000, "name": dl.LOOP_JOB, "run_id": rid,
                                       "status": "completed",
                                       "conclusion": "success" if code == 0 else "failure"},
                               "log": log})
        lines = [l for l in out.getvalue().splitlines() if l.startswith(loop.DECISION_PREFIX)]
        if lines:
            self.decisions.append(json.loads(lines[0][len(loop.DECISION_PREFIX):]))

    def process(self, order="as-delivered", duplicate=False):
        """Run the loop for every pending trigger (optionally reversed or twice)."""
        events, self.events = self.events, []
        if order == "reversed":
            events = events[::-1]
        for name, payload in events:
            for _ in range(2 if duplicate else 1):
                self.run_loop(name, payload)

    def decision(self):
        return self.decisions[-1] if self.decisions else None

    # -- external actors (owner, Codex, others) ------------------------------

    def comment(self, user, body, app=None, assoc=None):
        t = self.tick()
        c = {"id": self.new_id(), "user": dict(user), "body": body, "created_at": t,
             "updated_at": t, "performed_via_github_app": app,
             "author_association": assoc or ("OWNER" if user["login"] == OWNER else "COLLABORATOR")}
        self.comments.append(c)
        self.comment_event("created")
        return c

    def owner(self, body, app=None):
        return self.comment(OWNER_USER, body, app=app)

    def declare_stage(self):
        self.owner(f"ORCHESTRATOR-STAGE {TASK_ID} 3")

    def _codex_state(self, head, status, findings=None):
        state = {"code_review": {"commit_sha": head, "has_any_findings": findings,
                                 "has_unresolved_findings": findings, "status": status}}
        body = ("<!-- codex-pull-request-review-summary -->\n"
                f"<!-- codex-review-state:v1 {json.dumps(state)} -->\nsummary")
        t = self.tick()
        if self.state_comment is None:
            self.state_comment = {"id": self.new_id(), "user": dict(BOT), "body": body,
                                  "created_at": t, "updated_at": t,
                                  "performed_via_github_app": None, "author_association": "NONE"}
            self.comments.append(self.state_comment)
            self.comment_event("created")
        else:
            self.state_comment["body"], self.state_comment["updated_at"] = body, t
            self.comment_event("edited")

    def codex_reviews(self, findings):
        """Codex starts on the head, then reports findings or a clean receipt."""
        head = self.head
        self._codex_state(head, "running")
        if findings:
            self.reviews.append({"id": self.new_id(), "user": dict(BOT), "state": "COMMENTED",
                                 "commit_id": head, "submitted_at": self.tick(),
                                 "body": "### Codex Review"})
            self._codex_state(head, "completed", True)
        else:
            self.comment(BOT, "<!-- codex-review-receipt:v1 -->\n\nCodex Review: Didn't find any "
                              f"major issues.\n\n**Reviewed commit:** `{head[:10]}`", assoc="NONE")
            self._codex_state(head, "completed", False)

    def label(self, user, name, add=True, app=None):
        if add:
            self.labels.append(name)
        else:
            self.labels.remove(name)
        self.timeline.append({"event": "labeled" if add else "unlabeled", "actor": dict(user),
                              "label": {"name": name}, "performed_via_github_app": app,
                              "created_at": self.tick()})
        self.prt("labeled" if add else "unlabeled")

    def close(self, merged=False):
        self.state, self.merged = "closed", merged
        self.timeline.append({"event": "merged" if merged else "closed", "created_at": self.tick()})
        self.prt("closed")

    def approve(self, user):
        self.reviews.append({"id": self.new_id(), "user": dict(user), "state": "APPROVED",
                             "commit_id": self.head, "submitted_at": self.tick(), "body": ""})

    def force_push(self):
        new = sha_for(f"rewritten-{len(self.commits)}")
        old = self.head
        self.parents[new] = self.parents.get(old)
        self.commits = self.commits[:-1] + [new]
        self.head = new
        self._push_record("force_push", old, new)
        self.timeline.append({"event": "head_ref_force_pushed", "created_at": self.tick()})
        self.prt("synchronize")
        self._ci(new)

    # -- the delivery agent's writes (only from Agent.step) -------------------

    def post_notice(self, due):
        self.writes.append((due.kind, due.key, due.head))
        self.comment(IMPL_USER, due.body, app=CLAUDE_APP)

    def prepare_fix(self, decided_head):
        """A local commit on top of the decided head (not yet pushed)."""
        new = sha_for(f"commit-{len(self.commits) + 1}-{decided_head[:8]}")
        self.parents[new] = decided_head
        return new

    def push(self, due, new):
        if self.head != due.head:                              # git refuses a non-fast-forward
            raise AssertionError("non-fast-forward push")
        self.writes.append((due.kind, due.key, due.head))
        old, self.head = self.head, new
        self.commits.append(new)
        self._push_record("push", old, new)
        self.timeline.append({"event": "committed", "sha": new})
        self._ci(new)


class Agent:
    """The delivery agent: writes only due actions, after the pre-write check,
    with a restart (a fresh reader and a fresh plan) before and after each write."""

    def __init__(self, test, world):
        self.test, self.world = test, world

    def reader(self):
        return dl.DeliveryReader(self.world)

    def step(self, before_push=None):
        w, t = self.world, self.test
        plan = dl.due_actions(self.reader(), NUMBER)
        for due in plan.due:
            t.assertEqual(dl.due_actions(self.reader(), NUMBER), plan)     # restart before the write
            problem = dl.prewrite_problem(self.reader(), NUMBER, due.head)
            if problem:
                w.skipped.append((due.kind, problem))
                continue
            if due.kind == dl.FIX:
                new = w.prepare_fix(due.head)
                t.assertEqual(dl.fast_forward_problem(due.head, w.ancestry(new)), "")
                if before_push:
                    before_push(w)
                problem = dl.prewrite_problem(self.reader(), NUMBER, due.head)
                if problem:                                    # discard the prepared fix
                    w.discarded.append((new, problem))
                    continue
                w.push(due, new)
            else:
                t.assertNotIn("@codex", due.body.lower())
                w.post_notice(due)
            # restart after the write: nothing more is due until a new decision
            t.assertEqual(dl.due_actions(self.reader(), NUMBER).due, ())
        return plan


class Base(unittest.TestCase):
    def setUp(self):
        self.w = World(self)
        self.agent = Agent(self, self.w)

    def tearDown(self):
        self.assertEqual(self.w.unknown, [], "the simulation read an unrouted path")

    def cycle(self, **process):
        """Deliver pending events to the loop, then let the agent act once."""
        self.w.process(**process)
        return self.agent.step()

    def writes(self):
        return [kind for kind, _, _ in self.w.writes]

    def status(self):
        return self.w.decision()["status"]

    def start(self, **process):
        """The PR is open and declared; the first decisions need a review."""
        self.w.declare_stage()
        plan = self.cycle(**process)
        self.assertEqual(self.status(), ga.NEEDS_REVIEW)
        return plan

    def request_review(self, app=None):
        self.w.owner("@codex review", app=app)
        return self.cycle()


class CorrectionLoopTests(Base):
    """Two automatic correction rounds, then BLOCKED at a third finding."""

    def test_two_rounds_then_blocked(self):
        heads = [self.w.head]
        for round_no in (1, 2, 3):
            # review-due notice for the head (exactly one)
            self.assertEqual(self.writes()[-1:], [dl.REVIEW_DUE] if round_no > 1 else [])
            if round_no == 1:
                self.start()
                self.assertEqual(self.writes(), [dl.REVIEW_DUE])
            self.cycle()                                      # the notice's own event: done
            self.request_review()                             # owner types the request
            self.assertEqual(self.status(), ga.NEEDS_REVIEW)
            self.w.codex_reviews(findings=True)
            plan = self.cycle()
            if round_no < 3:
                self.assertEqual(self.w.decisions[-1]["status"], ga.NEEDS_REVISION)
                self.assertIn(f"correction round {round_no} of 2", " ".join(plan.reasons))
                self.assertEqual(self.writes()[-1], dl.FIX)
                self.assertNotEqual(self.w.head, heads[-1])
                self.assertEqual(self.w.compare(heads[-1], self.w.head), "ahead")
                heads.append(self.w.head)
                plan = self.cycle()                           # tests run on the fix head
                self.assertEqual(self.status(), ga.NEEDS_REVIEW)
                self.assertEqual(self.writes()[-1], dl.REVIEW_DUE)
            else:
                self.assertEqual(self.status(), ga.BLOCKED)
                self.assertIn("revision rounds exceeded (3/2)", self.w.decision()["reasons"][0])
                self.assertEqual(plan.due, ())
        self.assertEqual(self.writes(), [dl.REVIEW_DUE, dl.FIX, dl.REVIEW_DUE, dl.FIX, dl.REVIEW_DUE])
        self.assertEqual(len(heads), 3)
        # Nothing more is ever due: more events, duplicates, restarts.
        self.w.owner("still here")
        self.cycle(duplicate=True)
        self.assertEqual(self.status(), ga.BLOCKED)
        self.assertEqual(len(self.w.writes), 5)


class CleanPathTests(Base):
    def test_clean_review_gives_exactly_one_owner_notice(self):
        self.start()
        self.request_review()
        self.w.codex_reviews(findings=False)
        self.cycle()
        self.assertEqual(self.status(), ga.READY)
        self.assertEqual(self.writes(), [dl.REVIEW_DUE, dl.NOTIFY_OWNER])
        notice = self.w.comments[-1]["body"]
        self.assertIn(f"`CODEX-REVIEW {TASK_ID} {self.w.head} APPROVED`", notice)
        for _ in range(3):                                    # repeated and duplicate events
            self.w.comment_event("edited")
            self.cycle(duplicate=True)
        self.assertEqual(self.writes().count(dl.NOTIFY_OWNER), 1)
        self.assertEqual(self.status(), ga.READY)


class ConnectorRequestTests(Base):
    def test_app_attributed_owner_request_blocks(self):
        self.start()
        self.request_review(app=CONNECTOR)
        self.assertEqual(self.status(), ga.BLOCKED)
        self.assertIn("impersonation", self.w.decision()["reasons"][0])
        self.w.codex_reviews(findings=True)                   # even a real review changes nothing
        self.cycle()
        self.assertEqual(self.status(), ga.BLOCKED)
        self.assertEqual(self.writes(), [dl.REVIEW_DUE])     # only the notice before the request


class RestartAndEventOrderTests(Base):
    """Restarts around every write are asserted in Agent.step; here: duplicate
    and out-of-order events, and a fresh agent after every step."""

    def test_duplicate_and_reversed_events_change_nothing(self):
        self.start(duplicate=True)
        self.request_review()
        self.w.codex_reviews(findings=True)
        self.cycle(order="reversed", duplicate=True)
        self.assertEqual(self.status(), ga.NEEDS_REVISION)
        self.assertEqual(self.writes(), [dl.REVIEW_DUE, dl.FIX])
        self.cycle(order="reversed", duplicate=True)
        self.assertEqual(self.writes(), [dl.REVIEW_DUE, dl.FIX, dl.REVIEW_DUE])

    def test_replayed_old_event_and_new_agents_give_no_duplicate(self):
        self.start()
        first_event = ("issue_comment", {"action": "created", "repository": {"full_name": REPO},
                                         "issue": {"number": NUMBER, "pull_request": {}}})
        for _ in range(3):
            self.w.events.append(first_event)                 # a late, replayed delivery
            self.cycle()
            Agent(self, self.w).step()                        # a new session after a restart
        self.assertEqual(self.writes(), [dl.REVIEW_DUE])

    def test_stale_decision_is_never_acted_on(self):
        self.w.declare_stage()
        self.w.process()                                      # NEEDS_REVIEW decision exists
        self.w.owner("an unrelated owner comment")            # newer than that decision
        plan = self.agent.step()                              # its event was not yet evaluated
        self.assertEqual(plan.due, ())
        self.assertIn("older than the latest", plan.reasons[0])
        self.assertEqual(self.w.writes, [])
        self.cycle()
        self.assertEqual(self.writes(), [dl.REVIEW_DUE])


class PauseTests(Base):
    def test_pause_label_stops_delivery_before_and_after_a_new_decision(self):
        self.w.declare_stage()
        self.w.process()                                      # REVIEW_DUE would be due
        self.w.label(OWNER_USER, ga.PAUSE_LABEL)              # no trusted run for label events
        self.agent.step()
        self.assertEqual(self.w.writes, [])
        self.assertIn("orchestrator-paused", self.w.skipped[-1][1])
        self.w.comment_event("edited")
        self.cycle()
        self.assertEqual(self.status(), ga.PAUSED)
        self.assertEqual(self.w.writes, [])
        self.w.label(OWNER_USER, ga.PAUSE_LABEL, add=False)   # the owner resumes
        self.w.comment_event("edited")
        self.cycle()
        self.assertEqual(self.writes(), [dl.REVIEW_DUE])

    def test_label_removal_by_a_non_owner_blocks(self):
        self.w.declare_stage()
        self.w.process()
        self.w.label(OWNER_USER, ga.PAUSE_LABEL)
        self.w.label(IMPL_USER, ga.PAUSE_LABEL, add=False)    # removed by someone else
        self.agent.step()                                     # the old decision is fresh, but
        self.w.comment_event("edited")
        self.cycle()
        self.assertEqual(self.status(), ga.BLOCKED)
        self.assertIn("removed by someone other than the owner", self.w.decision()["reasons"][0])
        self.assertEqual(self.w.writes, [])

    def test_disabled_loop_workflow_stops_delivery(self):
        self.w.declare_stage()
        self.w.process()
        self.w.workflow_state = "disabled_manually"
        self.agent.step()
        self.assertEqual(self.w.writes, [])
        self.assertIn("not active", self.w.skipped[-1][1])


class WithdrawalTests(Base):
    def revision_decided(self):
        self.start()
        self.request_review()
        self.w.codex_reviews(findings=True)
        self.w.process()
        self.assertEqual(self.status(), ga.NEEDS_REVISION)
        return self.w.head

    def test_closed_or_merged_after_needs_revision_before_the_push(self):
        for merged in (False, True):
            with self.subTest(merged=merged):
                self.setUp()
                head = self.revision_decided()
                writes = list(self.w.writes)
                self.w.close(merged=merged)                   # pull_request_target: no decision
                plan = self.agent.step()
                self.assertEqual([d.kind for d in plan.due], [dl.FIX])   # the decision is fresh
                self.assertEqual(self.w.writes, writes)       # but no push and no comment
                self.assertEqual(self.w.head, head)
                self.assertIn("not open", self.w.skipped[-1][1])

    def test_closed_or_merged_between_a_prepared_fix_and_its_push(self):
        for merged in (False, True):
            with self.subTest(merged=merged):
                self.setUp()
                head = self.revision_decided()
                writes = list(self.w.writes)
                self.agent.step(before_push=lambda w: w.close(merged=merged))
                self.assertEqual(self.w.writes, writes)
                self.assertEqual(self.w.head, head)
                self.assertEqual(len(self.w.discarded), 1)
                self.assertIn("not open", self.w.discarded[0][1])

    def test_closed_before_any_other_write(self):
        self.w.declare_stage()
        self.w.process()                                      # REVIEW_DUE would be due
        self.w.close()
        self.agent.step()
        self.assertEqual(self.w.writes, [])
        self.w.comment_event("created")
        self.cycle()
        self.assertEqual(self.status(), ga.BLOCKED)           # a closed PR is never evaluated ready
        self.assertEqual(self.w.writes, [])


class ImpersonationApprovalForcePushTests(Base):
    def test_owner_impersonation_through_an_app(self):
        self.start()
        self.w.owner("Looks fine to me.", app=CONNECTOR)
        self.cycle()
        self.assertEqual(self.status(), ga.BLOCKED)
        self.assertIn("impersonation", self.w.decision()["reasons"][0])
        self.assertEqual(self.writes(), [dl.REVIEW_DUE])

    def test_foreign_approval(self):
        self.start()
        self.request_review()
        self.w.codex_reviews(findings=False)
        self.w.approve(IMPL_USER)                              # an approval by a non-owner
        self.cycle()
        self.assertEqual(self.status(), ga.BLOCKED)
        self.assertIn("approval by an identity other than the owner",
                      self.w.decision()["reasons"][0])
        self.assertNotIn(dl.NOTIFY_OWNER, self.writes())

    def test_force_push(self):
        self.start()
        self.request_review()
        self.w.codex_reviews(findings=True)
        self.w.force_push()                                   # history rewritten by the branch
        self.cycle()
        self.assertEqual(self.status(), ga.BLOCKED)
        self.assertNotIn(dl.FIX, self.writes())


class SimulationIntegrityTests(Base):
    def test_writes_happen_only_through_due_actions(self):
        """Every write carries the key of a due action for its head."""
        self.start()
        self.request_review()
        self.w.codex_reviews(findings=False)
        self.cycle()
        for kind, key, head in self.w.writes:
            self.assertEqual(key, dl.action_key(kind, NUMBER, head))

    def test_pull_request_target_runs_never_carry_decisions(self):
        """As observed live: they fail at startup; delivery still works from
        workflow_run and issue_comment runs."""
        runs = [r["run"] for r in self.w.loop_runs]
        self.assertTrue(any(r["event"] == "pull_request_target" for r in runs))
        self.assertTrue(all(r["conclusion"] == "startup_failure" for r in runs
                            if r["event"] == "pull_request_target"))
        self.start()
        self.assertEqual(self.writes(), [dl.REVIEW_DUE])

    def test_loop_and_delivery_read_through_get_and_the_fixed_query_only(self):
        self.start()
        others = [(m, p) for m, p, _ in self.w.requests if m != "GET"]
        self.assertTrue(others)
        self.assertTrue(all(p == "/graphql" for _, p in others))


if __name__ == "__main__":
    unittest.main()
