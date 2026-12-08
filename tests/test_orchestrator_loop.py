"""SYNTHETIC tests for the T-005 Stage 2 event-triggered, read-only loop runner.

All GitHub data and event payloads below are synthetic; no network call is made.
"""

import contextlib
import copy
import datetime
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from orchestrator import github_adapter as ga
from orchestrator import loop
from tests import test_orchestrator_github as base
from tests.fake_github import http_error

REPO, OWNER, IMPL, NUMBER, HEAD = base.REPO, base.OWNER, base.IMPL, base.NUMBER, base.HEAD
TOKEN = "synthetic-token-1234567890"
MAIN = "f" * 40
NOW = datetime.datetime(2026, 12, 7, 12, 0, 30, 750000, tzinfo=datetime.timezone.utc)
STAMP = "2026-12-07T12:00:29Z"                    # whole seconds, one second early
APP = {"slug": "chatgpt-codex-connector", "id": 1144995}
OWNER_USER = {"login": OWNER, "type": "User"}
DECISION_KEYS = ["pr", "task", "head", "status", "reasons", "actions", "evaluated_at", "main_sha"]


def facts(**over):
    """The READY T-003 snapshot of the adapter tests, with the REST attribution
    field present on every owner comment (as GitHub returns it)."""
    f = base.make(**over)
    for name in ("comments", "comments_recheck"):
        for c in f[name]:
            if c.get("user", {}).get("login") == OWNER:
                c.setdefault("performed_via_github_app", None)
    return f


def refresh(f):
    """Keep the GraphQL edit records consistent after changing comments or reviews."""
    f["edit_provenance"] = base.provenance_for(f)
    f["comments_recheck"] = copy.deepcopy(f["comments"])
    f["pr"]["comments"] = f["pr_recheck"]["comments"] = len(f["comments"])
    return f


def client(f=None):
    f = f or facts()
    gh = base.GraphFake(f["edit_provenance"], repo=REPO)
    gh.routes.update(base.routes_for(f))
    return gh


def prt(action="synchronize", number=NUMBER, ref="pilot/T-003", head_repo=REPO):
    return {"action": action, "repository": {"full_name": REPO},
            "pull_request": {"number": number, "head": {"ref": ref, "repo": {"full_name": head_repo}}}}


def comment_event(action="created", number=NUMBER, on_pr=True):
    issue = {"number": number}
    if on_pr:
        issue["pull_request"] = {"url": f"https://api.github.com/repos/{REPO}/pulls/{number}"}
    return {"action": action, "repository": {"full_name": REPO}, "issue": issue}


def run_event(prs=None, branch="pilot/T-003", path=".github/workflows/tests.yml", head_repo=REPO):
    prs = [{"number": NUMBER, "head": {"ref": branch}}] if prs is None else prs
    return {"action": "completed", "repository": {"full_name": REPO},
            "workflow_run": {"path": path, "head_branch": branch, "pull_requests": prs,
                             "repository": {"full_name": REPO},
                             "head_repository": {"full_name": head_repo}}}


class Env:
    """A temporary checkout of main (``.git`` only) and an event payload file."""

    def __init__(self, test):
        tmp = tempfile.TemporaryDirectory()
        test.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.root = self.dir / "checkout"
        git = self.root / ".git"
        (git / "refs" / "heads").mkdir(parents=True)
        (git / "HEAD").write_text("ref: refs/heads/main\n")
        (git / "refs" / "heads" / "main").write_text(MAIN + "\n")
        self.summary = self.dir / "summary.md"

    def env(self, name="pull_request_target", payload=None, raw=None, **over):
        path = self.dir / "event.json"
        path.write_text(raw if raw is not None else json.dumps(payload if payload is not None
                                                               else prt()))
        e = {"GITHUB_TOKEN": TOKEN, "GITHUB_EVENT_NAME": name, "GITHUB_EVENT_PATH": str(path),
             "GITHUB_REPOSITORY": REPO, "GITHUB_STEP_SUMMARY": str(self.summary)}
        e.update(over)
        return {k: v for k, v in e.items() if v is not None}


def run(test, env, gh, root):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = loop.main(env, client=gh, root=root, now=lambda: NOW)
    return code, out.getvalue()


def decision_lines(out):
    return [l for l in out.splitlines() if l.startswith(loop.DECISION_PREFIX)]


def decision(out):
    lines = decision_lines(out)
    assert len(lines) == 1, out
    return json.loads(lines[0][len(loop.DECISION_PREFIX):])


class Base(unittest.TestCase):
    def setUp(self):
        self.e = Env(self)

    def go(self, name="pull_request_target", payload=None, f=None, gh=None, **env):
        gh = gh or client(f)
        code, out = run(self, self.e.env(name, payload, **env), gh, self.e.root)
        return code, out, gh

    def decide(self, f=None, **kw):
        code, out, gh = self.go(f=f, **kw)
        self.assertEqual(code, 0, out)
        return decision(out)

    def assert_no_decision(self, code, out, gh, reads=False):
        self.assertEqual(code, 0, out)
        self.assertEqual(decision_lines(out), [])
        self.assertIn("## Orchestrator loop: no decision", out)
        if not reads:
            self.assertEqual(gh.requests, [])

    def assert_refused(self, code, out, gh):
        self.assertEqual(code, 2, out)
        self.assertEqual(decision_lines(out), [])
        self.assertIn("## Orchestrator loop: refused", out)
        self.assertEqual(gh.requests, [])


class EventParsingTests(Base):
    """Criteria 2.1 (PR selection) and 2.2 (payload parsing and validation)."""

    def test_each_trigger_yields_one_decision_for_the_pr(self):
        cases = [("pull_request_target", prt(a)) for a in sorted(loop.EVENTS["pull_request_target"])]
        cases += [("issue_comment", comment_event(a)) for a in sorted(loop.EVENTS["issue_comment"])]
        cases += [("workflow_run", run_event())]
        for name, payload in cases:
            with self.subTest(name=name, action=payload["action"]):
                d = self.decide(name=name, payload=payload)
                self.assertEqual((d["pr"], d["task"], d["head"], d["status"]),
                                 (NUMBER, "T-003", HEAD, ga.READY))

    def test_task_comes_from_the_head_branch(self):
        seen = []
        real = ga.evaluate

        def spy(f, **kw):
            seen.append(kw.get("task_id"))
            return real(f, **kw)
        for name, payload in (("pull_request_target", prt(ref="pilot/T-004")),
                              ("workflow_run", run_event(branch="pilot/T-004"))):
            with self.subTest(name=name), mock.patch.object(loop.ga, "evaluate", side_effect=spy):
                d = self.decide(name=name, payload=payload)
            self.assertEqual(seen[-1], "T-004")
            self.assertEqual(d["task"], "T-004")
            self.assertEqual(d["status"], ga.BLOCKED)        # the T-003 snapshot is not T-004's
        f = facts()
        f["pr"]["head"]["ref"] = "pilot/T-004"
        gh = client(f)
        with mock.patch.object(loop.ga, "evaluate", side_effect=spy):
            d = self.decide(name="issue_comment", payload=comment_event(), gh=gh)
        self.assertEqual((seen[-1], d["task"]), ("T-004", "T-004"))

    def test_comment_on_an_issue_gives_no_decision_and_reads_nothing(self):
        self.assert_no_decision(*self.go("issue_comment", comment_event(on_pr=False)))

    def test_fork_or_non_pilot_heads_give_no_decision(self):
        for payload in (prt(head_repo="someone/fork"), prt(ref="feature/x"),
                        prt(ref="pilot/T-3"), prt(ref="pilot/T-0030"), prt(ref="pilot/t-003"),
                        prt(ref=None), prt(head_repo=None)):
            with self.subTest(payload=payload["pull_request"]["head"]):
                self.assert_no_decision(*self.go(payload=payload))

    def test_issue_comment_reads_the_pr_once_to_select_it(self):
        f = facts()
        fork = copy.deepcopy(f["pr"])
        fork["head"]["repo"] = {"full_name": "someone/fork"}
        gh = client(f)
        gh.routes[f"/repos/{REPO}/pulls/{NUMBER}"] = fork
        code, out, gh = self.go("issue_comment", comment_event(), gh=gh)
        self.assert_no_decision(code, out, gh, reads=True)
        self.assertEqual(gh.requests, [("GET", f"/repos/{REPO}/pulls/{NUMBER}", None)])

    def test_unreadable_pr_on_comment_blocks_with_the_exception_type(self):
        gh = client()
        gh.routes[f"/repos/{REPO}/pulls/{NUMBER}"] = RuntimeError(f"boom {TOKEN}")
        code, out, _ = self.go("issue_comment", comment_event(), gh=gh)
        d = decision(out)
        self.assertEqual((d["pr"], d["task"], d["status"]), (NUMBER, "", ga.BLOCKED))
        self.assertEqual(d["reasons"], ["pull request could not be read: RuntimeError"])
        self.assertNotIn(TOKEN, out)

    def test_workflow_run_selection(self):
        two = [{"number": 20, "head": {"ref": "pilot/T-003"}}, {"number": 21, "head": {"ref": "pilot/T-003"}}]
        for payload in (run_event(prs=[]), run_event(prs=two), run_event(head_repo="someone/fork"),
                        run_event(prs=[{"number": NUMBER, "head": {"ref": "pilot/T-004"}}]),
                        run_event(branch="main", prs=[{"number": NUMBER, "head": {"ref": "main"}}])):
            with self.subTest(payload=payload["workflow_run"]):
                self.assert_no_decision(*self.go("workflow_run", payload))

    def test_workflow_run_of_another_workflow_is_refused(self):
        for payload in (run_event(path=".github/workflows/orchestrator-loop.yml"),
                        run_event(path=None)):
            bad = copy.deepcopy(payload)
            with self.subTest(path=bad["workflow_run"]["path"]):
                self.assert_refused(*self.go("workflow_run", bad))
        other = run_event()
        other["workflow_run"]["repository"] = {"full_name": "someone/fork"}
        self.assert_refused(*self.go("workflow_run", other))

    def test_invalid_environment_or_payload_is_refused_without_reading(self):
        wrong_repo = prt()
        wrong_repo["repository"] = {"full_name": "someone/other"}
        cases = [
            dict(name="push"), dict(name="pull_request"), dict(name="workflow_dispatch"),
            dict(GITHUB_REPOSITORY="someone/other"), dict(GITHUB_REPOSITORY=None),
            dict(GITHUB_EVENT_PATH=None), dict(GITHUB_EVENT_PATH=""),
            dict(GITHUB_EVENT_PATH="/nonexistent/event.json"),
            dict(payload=wrong_repo), dict(payload=prt(action="edited")),
            dict(payload=prt(action="assigned")), dict(name="issue_comment", payload=comment_event("pinned")),
            dict(raw="not json"), dict(raw="[1, 2]"), dict(raw='"text"'),
            dict(raw='{"action": "opened", "action": "closed"}'),
            dict(raw=json.dumps(prt()).replace('"number": 20', '"number": 20, "number": 21')),
            dict(GITHUB_TOKEN=None), dict(GITHUB_TOKEN=""),
        ]
        cases += [dict(payload=prt(number=n)) for n in (0, -1, 1000000, "20", 20.0, True, None)]
        cases += [dict(name="issue_comment", payload=comment_event(number=n)) for n in (0, "20", False)]
        for case in cases:
            case = dict(case)
            with self.subTest(case=case):
                name = case.pop("name", "pull_request_target")
                payload, raw = case.pop("payload", None), case.pop("raw", None)
                gh = client()
                if "GITHUB_TOKEN" in case:
                    with mock.patch.object(loop, "GitHub") as factory:
                        code, out = run(self, self.e.env(name, payload, raw=raw, **case), None, self.e.root)
                    factory.assert_not_called()
                    self.assertEqual(code, 2)
                    self.assertIn("GITHUB\\_TOKEN is not set", out)
                    continue
                code, out = run(self, self.e.env(name, payload, raw=raw, **case), gh, self.e.root)
                self.assert_refused(code, out, gh)

    def test_issue_comment_without_issue_and_pr_event_without_pr_are_refused(self):
        self.assert_refused(*self.go("issue_comment", {"action": "created",
                                                       "repository": {"full_name": REPO}}))
        self.assert_refused(*self.go("pull_request_target", {"action": "opened",
                                                             "repository": {"full_name": REPO}}))
        self.assert_refused(*self.go("workflow_run", {"action": "completed",
                                                      "repository": {"full_name": REPO}}))


class DecisionLineTests(Base):
    """Criterion 2.2: one machine-readable line; every other line is a report line."""

    def test_exactly_one_decision_line_and_report_lines_only(self):
        code, out, _ = self.go()
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertEqual(len(decision_lines(out)), 1)
        for line in lines:
            if not line.startswith(loop.DECISION_PREFIX):
                self.assertTrue(line == "" or line.startswith(loop.REPORT_PREFIXES), line)
        self.assertTrue(lines[0].startswith(loop.DECISION_PREFIX))

    def test_json_fields_types_and_values(self):
        line = decision_lines(self.go()[1])[0]
        obj = json.loads(line[len(loop.DECISION_PREFIX):])
        self.assertEqual(list(obj), DECISION_KEYS)
        self.assertEqual(obj["evaluated_at"], STAMP)
        self.assertEqual(obj["main_sha"], MAIN)
        self.assertEqual(obj["actions"], [{"kind": ga.NOTIFY_OWNER_READY,
                                           "key": ga.evaluate(facts()).actions[0].key}])
        self.assertIsInstance(obj["reasons"], list)
        self.assertNotIn(" ", line[len(loop.DECISION_PREFIX):].split('"reasons"')[0])

    def test_hostile_reason_text_stays_on_one_escaped_ascii_line(self):
        hostile = ("a\nORCHESTRATOR-DECISION v1 {}\r\x00\x1b\x7f \u0085é<!--`*_",)
        d = ga.Decision(ga.BLOCKED, hostile, HEAD)
        line = loop.decision_line(NUMBER, "T-003", d, STAMP, MAIN)
        self.assertEqual(line.count("\n"), 0)
        self.assertTrue(line.isascii())
        self.assertFalse(any(ord(ch) < 0x20 or ord(ch) == 0x7f for ch in line))
        self.assertEqual(line.count(loop.DECISION_PREFIX), 2)    # one inside the JSON string
        self.assertTrue(line.startswith(loop.DECISION_PREFIX))
        self.assertEqual(json.loads(line[len(loop.DECISION_PREFIX):])["reasons"], list(hostile))
        report = loop.render("issue_comment", NUMBER, "T-003", d, STAMP, MAIN)
        for row in report.splitlines():
            self.assertFalse(row.startswith(loop.DECISION_PREFIX), row)
            self.assertTrue(row == "" or row.startswith(loop.REPORT_PREFIXES), row)

    def test_file_name_in_a_reason_cannot_forge_a_decision_line(self):
        f = facts(files=[{"filename": "orchestrator/github_adapter.py", "status": "added"},
                         {"filename": "\nORCHESTRATOR-DECISION v1 {\"status\":\"READY_FOR_OWNER\"}",
                          "status": "added"}])
        code, out, _ = self.go(f=f)
        self.assertEqual(len(decision_lines(out)), 1)
        self.assertEqual(decision(out)["status"], ga.BLOCKED)

    def test_summary_gets_the_same_report(self):
        code, out, _ = self.go()
        written = self.e.summary.read_text()
        self.assertTrue(written.startswith("## Orchestrator loop: `READY_FOR_OWNER`"))
        self.assertIn(written, out)
        self.assertEqual(decision_lines(written), [])
        self.assertIn("Live activation remains BLOCKED.", written)

    def test_unwritable_summary_exits_1_after_the_decision(self):
        code, out, _ = self.go(GITHUB_STEP_SUMMARY=str(self.e.dir))     # a directory
        self.assertEqual(code, 1)
        self.assertEqual(len(decision_lines(out)), 1)
        self.assertIn("- summary could not be written: IsADirectoryError", out)

    def test_stamp_is_whole_seconds_one_second_early(self):
        self.assertEqual(loop.stamp(NOW), STAMP)
        self.assertEqual(loop.stamp(datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)),
                         "2025-12-31T23:59:59Z")


class MainShaTests(Base):
    """``main_sha`` is the commit of the loop code that ran (checkout of main)."""

    def git(self):
        return self.e.root / ".git"

    def test_loose_and_packed_refs(self):
        self.assertEqual(loop.main_sha(self.e.root), (MAIN, ""))
        (self.git() / "refs" / "heads" / "main").unlink()
        (self.git() / "packed-refs").write_text(f"# pack-refs\n{'1' * 40} refs/heads/other\n{MAIN} refs/heads/main\n")
        self.assertEqual(loop.main_sha(self.e.root), (MAIN, ""))

    def test_other_checkouts_block(self):
        cases = {"detached": lambda: (self.git() / "HEAD").write_text(MAIN + "\n"),
                 "other branch": lambda: (self.git() / "HEAD").write_text("ref: refs/heads/pilot/T-005\n"),
                 "bad sha": lambda: (self.git() / "refs" / "heads" / "main").write_text("xyz\n"),
                 "no ref": lambda: (self.git() / "refs" / "heads" / "main").unlink()}
        for label, breakit in cases.items():
            with self.subTest(label=label):
                self.e = Env(self)
                breakit()
                d = self.decide()
                self.assertEqual((d["status"], d["main_sha"]), (ga.BLOCKED, ""))
        self.e = Env(self)
        d = self.decide(gh=client())
        self.assertEqual(d["status"], ga.READY)

    def test_missing_checkout_blocks_without_reading_facts(self):
        gh = client()
        code, out = run(self, self.e.env(), gh, self.e.dir / "nowhere")
        d = decision(out)
        self.assertEqual(d["status"], ga.BLOCKED)
        self.assertIn("loop code commit could not be read", d["reasons"][0])
        self.assertEqual(gh.requests, [])


class OwnerImpersonationTests(Base):
    """Criterion 2.3."""

    def test_owner_comment_through_an_app_blocks(self):
        f = facts()
        f["comments"][0]["performed_via_github_app"] = APP
        d = self.decide(f=refresh(f))
        self.assertEqual(d["status"], ga.BLOCKED)
        self.assertIn("impersonation", d["reasons"][0])

    def test_missing_attribution_on_an_owner_comment_blocks(self):
        f = facts()
        del f["comments"][0]["performed_via_github_app"]
        self.assertEqual(self.decide(f=refresh(f))["status"], ga.BLOCKED)

    def test_second_comment_read_is_checked_too(self):
        f = facts()
        f["comments_recheck"][0]["performed_via_github_app"] = APP
        self.assertEqual(loop.loop_problem(f)[:30], "an owner-attributed comment wa")

    def test_app_comments_by_others_do_not_block(self):
        f = facts()
        f["comments"].append({"id": 520, "user": {"login": IMPL, "type": "User"},
                              "performed_via_github_app": {"slug": "claude"},
                              "created_at": "2026-11-28T10:04:30Z",
                              "updated_at": "2026-11-28T10:04:30Z", "body": "a note"})
        self.assertEqual(self.decide(f=refresh(f))["status"], ga.READY)

    def test_impersonation_overrides_pause(self):
        f = facts()
        f["comments"][0]["performed_via_github_app"] = APP
        refresh(f)
        for snap in ("pr", "pr_recheck"):
            f[snap]["labels"] = [{"name": ga.PAUSE_LABEL}]
        self.assertEqual(ga.evaluate(f).status, ga.PAUSED)
        self.assertEqual(self.decide(f=f)["status"], ga.BLOCKED)


def unlabeled(user=OWNER_USER, label=ga.PAUSE_LABEL, app=None, keep_app=True):
    event = {"event": "unlabeled", "actor": copy.deepcopy(user), "label": {"name": label},
             "created_at": "2026-11-28T10:06:00Z"}
    if keep_app:
        event["performed_via_github_app"] = app
    return event


class PauseIntegrityTests(Base):
    """Criterion 2.4."""

    def with_events(self, *events):
        f = facts()
        f["pr_timeline"] = f["pr_timeline"] + list(events)
        return f

    def test_pause_label_pauses(self):
        f = facts()
        for snap in ("pr", "pr_recheck"):
            f[snap]["labels"] = [{"name": ga.PAUSE_LABEL}]
        self.assertEqual(self.decide(f=f)["status"], ga.PAUSED)

    def test_owner_removal_counts(self):
        f = self.with_events({"event": "labeled", "actor": {"login": IMPL, "type": "User"},
                              "label": {"name": ga.PAUSE_LABEL}, "performed_via_github_app": None},
                             unlabeled())
        self.assertEqual(self.decide(f=f)["status"], ga.READY)

    def test_removal_by_anyone_else_blocks(self):
        for event in (unlabeled({"login": IMPL, "type": "User"}),
                      unlabeled({"login": "chatgpt-codex-connector[bot]", "type": "Bot"}),
                      unlabeled({"login": OWNER, "type": "Bot"}),
                      unlabeled(app=APP), unlabeled(keep_app=False),
                      unlabeled(user=None), {"event": "unlabeled", "label": {"name": ga.PAUSE_LABEL}}):
            with self.subTest(event=event):
                d = self.decide(f=self.with_events(event))
                self.assertEqual(d["status"], ga.BLOCKED)
                self.assertIn("removed by someone other than the owner", d["reasons"][0])

    def test_other_labels_may_be_removed_by_anyone(self):
        f = self.with_events(unlabeled({"login": IMPL, "type": "User"}, label="documentation"))
        self.assertEqual(self.decide(f=f)["status"], ga.READY)

    def test_malformed_label_or_timeline_blocks(self):
        bad = facts()
        bad["pr_timeline"] = bad["pr_timeline"] + [{"event": "unlabeled", "actor": OWNER_USER,
                                                    "performed_via_github_app": None}]
        self.assertIn("no label name", loop.loop_problem(bad))
        for timeline in (None, "x", [1]):
            f = facts()
            f["pr_timeline"] = timeline
            self.assertEqual(loop.loop_problem(f), "pull request timeline is missing or malformed")

    def test_disabled_workflow_is_a_stage_3_check(self):
        """A disabled workflow cannot run, so the runner has nothing to report;
        the delivery agent reads the workflow state before every write (Stage 3)."""
        self.assertNotIn("actions/workflows/orchestrator-loop", Path(loop.__file__).read_text())


def approval(user, state="APPROVED", rid=650):
    return {"id": rid, "user": copy.deepcopy(user), "state": state, "commit_id": HEAD,
            "submitted_at": "2026-11-28T10:11:00Z", "body": ""}


class ForeignApprovalTests(Base):
    """Criterion 2.5."""

    def with_reviews(self, *reviews):
        f = facts()
        f["reviews"] = list(reviews)
        return refresh(f)

    def test_approval_by_anyone_but_the_owner_blocks(self):
        for user in ({"login": IMPL, "type": "User"}, {"login": "someone", "type": "User"},
                     {"login": "github-actions[bot]", "type": "Bot"}, {"login": OWNER, "type": "Bot"},
                     None):
            for state in ("APPROVED", "approved"):
                with self.subTest(user=user, state=state):
                    d = self.decide(f=self.with_reviews(approval(user, state)))
                    self.assertEqual(d["status"], ga.BLOCKED)
                    self.assertIn("approval by an identity other than the owner", d["reasons"][0])

    def test_owner_approval_and_other_review_states_do_not_block(self):
        f = self.with_reviews(approval(OWNER_USER), approval({"login": IMPL, "type": "User"},
                                                             "DISMISSED", 651),
                              approval({"login": "someone", "type": "User"}, "COMMENTED", 652))
        self.assertEqual(loop.loop_problem(f), "")

    def test_review_without_state_blocks(self):
        f = self.with_reviews(approval(OWNER_USER, None))
        self.assertEqual(loop.loop_problem(f), "a review has no state")


class FailClosedTests(Base):
    def test_adapter_block_keeps_its_reason(self):
        f = facts()
        f["comments"][0]["performed_via_github_app"] = APP
        f["pr"]["state"] = f["pr_recheck"]["state"] = "closed"
        d = self.decide(f=refresh(f), payload=prt("closed"))
        self.assertEqual(d["status"], ga.BLOCKED)
        self.assertNotIn("impersonation", d["reasons"][0])

    def test_closed_pr_gives_a_fresh_blocked_decision(self):
        f = facts()
        f["pr"]["state"] = f["pr_recheck"]["state"] = "closed"
        d = self.decide(f=f, payload=prt("closed"))
        self.assertEqual((d["status"], d["evaluated_at"]), (ga.BLOCKED, STAMP))

    def test_read_errors_block_with_the_exception_type_only(self):
        gh = client()
        gh.routes[f"/repos/{REPO}/rulesets/27709028"] = http_error(403, f"token {TOKEN}")
        code, out, _ = self.go(gh=gh)
        d = decision(out)
        self.assertEqual(d["reasons"], ["facts could not be read: HTTPError"])
        self.assertNotIn(TOKEN, out + self.e.summary.read_text())

    def test_malformed_facts_never_raise(self):
        decision_ = ga.Decision(ga.READY, ("ok",), HEAD)
        for f in ({}, {"comments": [], "comments_recheck": [], "pr_timeline": [], "reviews": "x"},
                  "not a dict"):
            with self.subTest(f=f):
                self.assertEqual(loop.apply_loop_rules(decision_, f).status, ga.BLOCKED)
        with mock.patch.object(loop, "loop_problem", side_effect=KeyError("x")):
            d = loop.apply_loop_rules(decision_, facts())
        self.assertEqual(d.reasons, ("loop rules could not be applied: KeyError",))


class ReadOnlyTests(Base):
    """The read-only guard: GET plus the one fixed GraphQL query, nothing else."""

    def test_only_get_and_the_fixed_query_are_sent(self):
        for name, payload in (("pull_request_target", prt()), ("issue_comment", comment_event()),
                              ("workflow_run", run_event())):
            with self.subTest(name=name):
                code, out, gh = self.go(name, payload)
                others = [r for r in gh.requests if r[0] != "GET"]
                self.assertEqual(others, [("POST", "/graphql", {
                    "query": ga.EDIT_PROVENANCE_QUERY,
                    "variables": {"owner": "cooljudge72-lgtm", "name": "Orchestrator-public-test",
                                  "number": NUMBER}})])
                self.assertTrue(all(body is None for m, _, body in gh.requests if m == "GET"))

    def test_client_is_wrapped_in_the_read_only_guard(self):
        seen, real = [], ga.ReadOnlyGitHub

        def spy(inner):
            seen.append(inner)
            return real(inner)
        with mock.patch.object(loop, "GitHub", return_value="raw-client") as factory, \
                mock.patch.object(loop.ga, "ReadOnlyGitHub", side_effect=spy), \
                mock.patch.object(loop.ga, "fetch_facts", side_effect=RuntimeError("stop")):
            code, out = run(self, self.e.env(), None, self.e.root)
        factory.assert_called_once_with(TOKEN)
        self.assertEqual(seen, ["raw-client"])
        self.assertEqual(decision(out)["reasons"], ["facts could not be read: RuntimeError"])

    def test_a_write_through_the_guard_is_refused(self):
        guard = ga.ReadOnlyGitHub(client())
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            with self.subTest(method=method):
                with self.assertRaises(ga.ReadOnlyViolation):
                    guard.request(method, f"/repos/{REPO}/issues/{NUMBER}/comments", {"body": "x"})

    def test_runner_has_no_ledger_delivery_or_process(self):
        src = Path(loop.__file__).read_text()
        for name in ("ActionLedger", "run_once", "acknowledge", "persist_pending", "urlopen",
                     "requests.", "subprocess", "os.system", '"POST"', '"PUT"', '"PATCH"',
                     '"DELETE"'):
            self.assertNotIn(name, src, name)

    def test_module_entry_point(self):
        src = Path(loop.__file__).read_text()
        self.assertIn('if __name__ == "__main__":\n    sys.exit(main())', src)


if __name__ == "__main__":
    unittest.main()
