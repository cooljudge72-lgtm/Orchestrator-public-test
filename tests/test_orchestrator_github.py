"""SYNTHETIC tests for the read-only T-003 GitHub adapter (Stage 3).

All GitHub data below is synthetic; no network call is made.
"""

import base64
import copy
import json
import os
import tempfile
import unittest

from orchestrator import github_adapter as ga
from tests.fake_github import FakeGitHub, http_error

REPO, OWNER, IMPL = ga.PUBLIC_REPOSITORY, ga.REPOSITORY_OWNER, ga.IMPLEMENTER_LOGIN
HEAD, PRIOR, OTHER = "a" * 40, "b" * 40, "c" * 40
MAIN_SHA, TAG_SHA, BLOB = "d" * 40, "e" * 40, "9" * 40
NUMBER = 20
BOT = {"login": "chatgpt-codex-connector[bot]", "id": 199175422, "type": "Bot"}
TASK = {"task_id": "T-003", "agent": "claude", "branch": "pilot/T-003",
        "allowed_paths": ["orchestrator/__init__.py", "orchestrator/state.py",
                          "tests/test_orchestrator_state.py", "orchestrator/cycle.py",
                          "tests/test_orchestrator_cycle.py", "orchestrator/github_adapter.py",
                          "tests/test_orchestrator_github.py"],
        "max_revision_rounds": 2,
        # T-004 Stage 1 fixture extension (criterion 1.7): the real T-003 stages.
        "stages": {"1": ["orchestrator/__init__.py", "orchestrator/state.py",
                         "tests/test_orchestrator_state.py"],
                   "2": ["orchestrator/cycle.py", "tests/test_orchestrator_cycle.py"],
                   "3": ["orchestrator/github_adapter.py", "tests/test_orchestrator_github.py"]}}
META = {"task_id": "T-003", "agent": "claude", "repo": REPO, "actor": OWNER,
        "triggering_actor": OWNER, "workflow": ".github/workflows/claim-task.yml",
        "ref": "refs/heads/main", "sha": MAIN_SHA, "run_id": "555", "run_attempt": "1"}
CLAIM_RUN = {"id": 555, "repository": {"full_name": REPO}, "path": ".github/workflows/claim-task.yml",
             "event": "workflow_dispatch", "actor": {"login": OWNER},
             "triggering_actor": {"login": OWNER}, "head_branch": "main", "head_sha": MAIN_SHA,
             "run_attempt": 1, "display_title": "claim-task T-003", "status": "completed",
             "conclusion": "success", "updated_at": "2026-11-28T09:01:00Z"}
CI_RUN = {"id": 700, "path": ".github/workflows/tests.yml", "event": "pull_request",
          "head_sha": HEAD, "head_branch": "pilot/T-003", "repository": {"full_name": REPO},
          "head_repository": {"full_name": REPO}, "pull_requests": [{"number": NUMBER}],
          "run_attempt": 1, "status": "completed", "conclusion": "success",
          "created_at": "2026-11-28T10:01:00Z"}
JOB = {"id": 900, "run_id": 700, "run_attempt": 1, "head_sha": HEAD, "name": "unittest",
       "status": "completed", "conclusion": "success",
       "check_run_url": f"https://api.github.com/repos/{REPO}/check-runs/900"}
CHECK = {"id": 900, "name": "unittest", "head_sha": HEAD, "status": "completed",
         "conclusion": "success", "app": {"slug": "github-actions", "id": 15368}}
RULES = [{"type": "deletion"}, {"type": "non_fast_forward"},
         {"type": "pull_request", "parameters": {"required_approving_review_count": 1,
                                                 "dismiss_stale_reviews_on_push": True,
                                                 "require_last_push_approval": True}},
         {"type": "required_status_checks", "parameters": {"required_status_checks": [
             {"context": "unittest", "integration_id": 15368}]}}]
# T-004 Stage 2 fixture extension (criterion 1.7): every rule names the pinned
# ruleset, and the ruleset itself as a read-only identity sees it.
for _rule in RULES:
    _rule["ruleset_id"] = 27709028
RULESET = {"id": 27709028, "name": "Protect main", "target": "branch", "enforcement": "active",
           "updated_at": "2026-11-20T21:39:01.188Z", "current_user_can_bypass": "never"}
IMPL_USER = {"login": "forclaudeacc-maker", "id": 359213492, "type": "User"}


def branch_activity(branch, head):
    """A complete push history: the implementer created ``branch`` at ``head``."""
    return [{"id": 9001, "activity_type": "branch_creation", "ref": f"refs/heads/{branch}",
             "before": "0" * 40, "after": head, "timestamp": "2026-11-28T09:59:00Z",
             "actor": dict(IMPL_USER)}]


def state_comment(commit=HEAD, findings=False, unresolved=None, status="completed",
                  updated="2026-11-28T10:10:00Z", user=BOT, cid=501):
    unresolved = findings if unresolved is None else unresolved
    state = {"code_review": {"commit_sha": commit, "has_any_findings": findings,
                             "has_unresolved_findings": unresolved, "status": status}}
    return {"id": cid, "user": dict(user), "created_at": "2026-11-28T10:05:00Z",
            "updated_at": updated, "body": "<!-- codex-pull-request-review-summary -->\n"
            f"<!-- codex-review-state:v1 {json.dumps(state)} -->\nsummary"}


def receipt(prefix=HEAD[:10], created="2026-11-28T10:09:00Z", user=BOT, cid=502,
            text="Codex Review: Didn't find any major issues. Hooray!"):
    return {"id": cid, "user": dict(user), "created_at": created, "updated_at": created,
            "body": f"<!-- codex-review-receipt:v1 -->\n\n{text}\n\n**Reviewed commit:** `{prefix}`"}


def review(commit=HEAD, submitted="2026-11-28T10:08:00Z", user=BOT, rid=601):
    return {"id": rid, "user": dict(user), "state": "COMMENTED", "commit_id": commit,
            "submitted_at": submitted, "body": "### Codex Review"}


def declaration(body="ORCHESTRATOR-STAGE T-003 3", cid=510, user=None, app=None,
                created="2026-11-28T10:03:00Z", updated=None):
    """Owner stage declaration (T-004 criterion 1.1), posted directly and unedited."""
    return {"id": cid, "user": dict(user or {"login": OWNER, "type": "User"}),
            "performed_via_github_app": app, "created_at": created,
            "updated_at": updated or created, "body": body}


def make(**over):
    owner_trigger = {"id": 500, "user": {"login": OWNER, "type": "User"},
                     "created_at": "2026-11-28T10:04:00Z", "updated_at": "2026-11-28T10:04:00Z",
                     "body": "@codex review"}
    comments = over.pop("comments", [owner_trigger, state_comment(), receipt()])
    # T-004 fixture extension (criterion 1.7): a valid stage declaration is
    # appended (so existing positions are unchanged) unless one is present or
    # ``stage_declaration=None`` asks for none.
    decl = over.pop("stage_declaration", declaration())
    if (decl is not None and isinstance(comments, list)
            and not any(isinstance(c, dict) and c.get("id") == decl["id"] for c in comments)):
        comments = list(comments) + [decl]
    pr = {"number": NUMBER, "state": "open", "merged": False, "created_at": "2026-11-28T10:00:00Z",
          "changed_files": 2, "comments": len(comments), "commits": 1, "labels": [],
          "user": {"login": IMPL},
          "head": {"ref": "pilot/T-003", "sha": HEAD, "repo": {"full_name": REPO}},
          "base": {"ref": "main", "sha": MAIN_SHA}}
    f = {"owner": OWNER, "repo": REPO, "task": copy.deepcopy(TASK), "pr": pr,
         "pr_recheck": copy.deepcopy(pr), "rules": copy.deepcopy(RULES),
         "files": [{"filename": "orchestrator/github_adapter.py", "status": "added"},
                   {"filename": "tests/test_orchestrator_github.py", "status": "added"}],
         "comments": comments, "checks": [copy.deepcopy(CHECK)],
         "tests_yml_main": BLOB, "tests_yml_head": BLOB,
         "ci_runs": [copy.deepcopy(CI_RUN)], "ci_jobs": [copy.deepcopy(JOB)], "ci_jobs_for": (700, 1),
         "claim_ref": {"ref": "refs/lockcheck/task-T-003", "object": {"type": "tag", "sha": TAG_SHA}},
         "claim_tag": {"sha": TAG_SHA, "tag": "claim-T-003", "message": json.dumps(META) + "\n",
                       "object": {"type": "commit", "sha": MAIN_SHA}},
         "claim_run": copy.deepcopy(CLAIM_RUN), "reviews": [],
         "pr_commits": [{"sha": HEAD, "author": {"login": IMPL}, "committer": {"login": "web-flow"}}],
         "reviewer_permission": "none", "compare": {},
         "pr_timeline": [{"event": "committed", "sha": HEAD}],
         "branch_ci_runs": [copy.deepcopy(CI_RUN)]}
    f.update(over)
    if "edit_provenance" not in over:
        f["edit_provenance"] = provenance_for(f)
    if "comments_recheck" not in over:   # T-004 fixture extension: second REST read
        f["comments_recheck"] = copy.deepcopy(f["comments"])
    if "ruleset" not in over:            # T-004 Stage 2 fixture extension
        f["ruleset"] = copy.deepcopy(RULESET)
    if "branch_activity" not in over:
        f["branch_activity"] = branch_activity(pr["head"]["ref"], pr["head"]["sha"])
    return f


def actor(user):
    """GraphQL actor for a REST user (bots drop the [bot] suffix in GraphQL)."""
    user = user if isinstance(user, dict) else {}
    login = str(user.get("login", ""))
    if user.get("type") == "Bot":
        return {"__typename": "Bot", "login": login.replace("[bot]", ""),
                "databaseId": user.get("id")}
    return {"__typename": "User", "login": login, "databaseId": user.get("id")}


def node(item):
    """GraphQL record consistent with the REST item: a REST edit (updated_at
    after created_at) appears as an edit by the author in the history."""
    who = actor(item.get("user"))
    edited = item.get("updated_at") not in (None, item.get("created_at"))
    edits = [{"editor": who}, {"editor": who}] if edited else []
    return {"databaseId": item.get("id"), "author": who,
            "lastEditedAt": item.get("updated_at") if edited else None,
            "editor": who if edited else None,
            "userContentEdits": {"totalCount": len(edits), "pageInfo": {"hasNextPage": False},
                                 "nodes": edits}}


def provenance_for(f):
    def conn(items):
        nodes = [node(i) for i in items or [] if isinstance(i, dict)]
        return {"totalCount": len(nodes), "pageInfo": {"hasNextPage": False}, "nodes": nodes}
    comments = f.get("comments") if isinstance(f.get("comments"), list) else []
    reviews = f.get("reviews") if isinstance(f.get("reviews"), list) else []
    return {"data": {"repository": {"pullRequest": {"comments": conn(comments),
                                                     "reviews": conn(reviews)}}}}


_LAST = object()


def edit(f, kind, item_id, editors, last=_LAST):
    """Mark a record as edited by ``editors`` (GraphQL actors), consistently
    in both snapshots (the REST comment's updated_at moves with the edit)."""
    pull = f["edit_provenance"]["data"]["repository"]["pullRequest"]
    rec = next(n for n in pull[kind]["nodes"] if n["databaseId"] == item_id)
    rec["lastEditedAt"] = "2026-11-28T10:30:00Z"
    for item in f.get(kind) or []:
        if isinstance(item, dict) and item.get("id") == item_id and kind == "comments":
            item["updated_at"] = "2026-11-28T10:30:00Z"
    rec["editor"] = editors[-1] if last is _LAST else last
    rec["userContentEdits"] = {"totalCount": len(editors), "pageInfo": {"hasNextPage": False},
                               "nodes": [{"editor": e} for e in editors]}
    return f


BOT_ACTOR = actor(BOT)
IMPL_ACTOR = {"__typename": "User", "login": IMPL, "databaseId": 359213492}


class GraphFake(FakeGitHub):
    """FakeGitHub that also answers the one fixed GraphQL query."""

    def __init__(self, provenance, **kw):
        super().__init__(**kw)
        self.provenance = provenance

    def request(self, method, path, body=None):
        if method == "POST" and path == "/graphql":
            self.requests.append((method, path, body))
            return self.provenance, {}
        return super().request(method, path, body)


def with_commits(f, shas):
    """Set a complete, consistent commit history ending at the PR head."""
    f["pr_commits"] = [{"sha": sha, "author": {"login": IMPL}} for sha in shas]
    f["pr"]["commits"] = f["pr_recheck"]["commits"] = len(shas)
    f["pr_timeline"] = [{"event": "committed", "sha": sha} for sha in shas]
    return f


def status(f, **kw):
    return ga.evaluate(f, **kw).status


class ReadyPathTests(unittest.TestCase):
    def test_ready_with_one_idempotent_notification(self):
        d = ga.evaluate(make())
        self.assertEqual(d.status, ga.READY, d.reasons)
        self.assertEqual(d.head_sha, HEAD)
        self.assertEqual([a.kind for a in d.actions], [ga.NOTIFY_OWNER_READY])
        self.assertEqual(d.actions[0].key, ga.evaluate(make()).actions[0].key)

    def test_only_request_kinds_exist(self):
        kinds = {v for k, v in vars(ga).items() if k in ("REQUEST_FIX", "NOTIFY_OWNER_READY")}
        self.assertEqual(kinds, {"REQUEST_FIX", "NOTIFY_OWNER_READY"})
        self.assertFalse(any("merge" in k.lower() or "approve" in k.lower()
                             for k in vars(ga) if k.isupper()))


class PauseAndRepositoryTests(unittest.TestCase):
    def test_pause_label_stops_everything(self):
        f = make()
        f["pr"]["labels"] = [{"name": "orchestrator-paused"}]
        d = ga.evaluate(f)
        self.assertEqual(d.status, ga.PAUSED)
        self.assertEqual(d.actions, ())

    def test_wrong_repository_blocks(self):
        self.assertEqual(status(make(repo="someone/Orchestrator-public-test")), ga.BLOCKED)
        self.assertEqual(status(make(), repo="cooljudge72-lgtm/private-judicial"), ga.BLOCKED)
        self.assertEqual(status(make(owner="someone")), ga.BLOCKED)


class ReusedPilotStatusChecksTests(unittest.TestCase):
    def test_missing_claim_blocks(self):
        self.assertEqual(status(make(claim_ref=None)), ga.BLOCKED)

    def test_claim_created_after_pr_blocks(self):
        f = make()
        f["claim_run"]["updated_at"] = "2026-11-28T11:00:00Z"
        self.assertEqual(status(f), ga.BLOCKED)

    def test_file_outside_allowlist_blocks(self):
        f = make()
        f["files"][0]["filename"] = ".github/workflows/x.yml"
        self.assertEqual(status(f), ga.BLOCKED)

    def test_pr_changed_during_collection_blocks(self):
        f = make()
        f["pr_recheck"]["head"]["sha"] = OTHER
        self.assertEqual(status(f), ga.BLOCKED)

    def test_ci_waiting_and_failed(self):
        f = make()
        f["ci_runs"][0]["status"] = "in_progress"
        self.assertEqual(status(f), ga.WAITING)
        f = make()
        f["ci_jobs"][0]["conclusion"] = "failure"
        d = ga.evaluate(f)
        self.assertEqual(d.status, ga.NEEDS_REVISION)
        self.assertEqual(d.actions, ())


class ApprovalGateTests(unittest.TestCase):
    def test_owner_approval_gate_is_a_precondition(self):
        for key, value in (("required_approving_review_count", 0),
                           ("required_approving_review_count", True),
                           ("dismiss_stale_reviews_on_push", False),
                           ("require_last_push_approval", None)):
            with self.subTest(key=key, value=value):
                f = make()
                f["rules"][2]["parameters"][key] = value
                self.assertEqual(status(f), ga.BLOCKED)


class ReviewerProvenanceTests(unittest.TestCase):
    def test_impersonated_reviewer_is_ignored(self):
        for user in ({**BOT, "id": 1}, {**BOT, "type": "User"},
                     {"login": IMPL, "id": 359213492, "type": "User"},
                     {"login": OWNER, "id": 345892891, "type": "User"}):
            with self.subTest(user=user):
                f = make(comments=[state_comment(user=user), receipt(user=user)])
                self.assertEqual(status(f), ga.NEEDS_REVIEW)

    def test_reviewer_with_push_access_blocks(self):
        for perm in ("write", "maintain", "admin", None, "unknown"):
            with self.subTest(permission=perm):
                self.assertEqual(status(make(reviewer_permission=perm)), ga.BLOCKED)

    def test_commit_attributed_to_reviewer_blocks(self):
        for field in ("author", "committer"):
            with self.subTest(field=field):
                f = make()
                f["pr_commits"][0][field] = {"login": BOT["login"]}
                self.assertEqual(status(f), ga.BLOCKED)

    def test_self_review_configuration_blocks(self):
        self.assertEqual(status(make(), implementer=BOT["login"]), ga.BLOCKED)
        f = make()
        f["pr"]["user"] = f["pr_recheck"]["user"] = {"login": BOT["login"]}
        self.assertEqual(status(f), ga.BLOCKED)

    def test_incomplete_commit_list_blocks(self):
        self.assertEqual(status(make(pr_commits=[])), ga.BLOCKED)


class ExactHeadTests(unittest.TestCase):
    def test_stale_or_incomplete_verdict_is_not_accepted(self):
        cases = {
            "old commit": [state_comment(commit=PRIOR), receipt()],
            "running": [state_comment(status="running"), receipt()],
            "state before head": [state_comment(updated="2026-11-28T10:00:30Z"), receipt()],
            "receipt other commit": [state_comment(), receipt(prefix=PRIOR[:10])],
            "receipt before head": [state_comment(), receipt(created="2026-11-28T10:00:30Z")],
            "no receipt": [state_comment()],
            "no state": [receipt()],
        }
        for name, comments in cases.items():
            with self.subTest(case=name):
                f = make(comments=comments)
                if name == "receipt other commit":
                    with_commits(f, [PRIOR, HEAD])
                    f["compare"] = {PRIOR: "ahead"}
                self.assertEqual(status(f), ga.NEEDS_REVIEW)

    def test_no_trusted_ci_time_waits(self):
        f = make()
        del f["ci_runs"][0]["created_at"]
        self.assertEqual(status(f), ga.WAITING)

    def test_malformed_reviewer_state_blocks(self):
        bad = state_comment()
        bad["body"] = "<!-- codex-review-state:v1 {not json} -->"
        for comments in ([state_comment(findings="no"), receipt()],
                         [state_comment(findings=False, unresolved=True), receipt()],
                         [bad, receipt()],
                         [state_comment(), state_comment(cid=503), receipt()]):
            with self.subTest(comments=len(comments)):
                self.assertEqual(status(make(comments=comments)), ga.BLOCKED)

    def test_no_findings_state_contradicted_by_review_blocks(self):
        self.assertEqual(status(make(reviews=[review()])), ga.BLOCKED)


class ChangesRequestedTests(unittest.TestCase):
    def test_findings_on_head_request_one_fix(self):
        f = make(comments=[state_comment(findings=True)], reviews=[review()])
        d = ga.evaluate(f)
        self.assertEqual(d.status, ga.NEEDS_REVISION, d.reasons)
        self.assertEqual([(a.kind, a.sources) for a in d.actions], [(ga.REQUEST_FIX, ("601",))])

    def test_findings_without_posted_review_wait(self):
        f = make(comments=[state_comment(findings=True)])
        self.assertEqual(status(f), ga.NEEDS_REVIEW)

    def test_review_before_head_became_current_is_stale(self):
        f = make(comments=[state_comment(findings=True)],
                 reviews=[review(submitted="2026-11-28T10:00:30Z")])
        self.assertEqual(status(f), ga.NEEDS_REVIEW)


class RevisionCapTests(unittest.TestCase):
    def history(self, prior_heads, current_findings=True):
        reviews = [review(commit=sha, submitted=f"2026-11-28T09:{10 + i:02d}:00Z", rid=700 + i)
                   for i, sha in enumerate(prior_heads)]
        if current_findings:
            reviews.append(review())
        f = make(comments=[state_comment(findings=current_findings)], reviews=reviews,
                 compare={sha: "ahead" for sha in prior_heads})
        return f

    def test_second_round_allowed(self):
        self.assertEqual(status(self.history([PRIOR])), ga.NEEDS_REVISION)

    def test_third_change_request_blocks(self):
        self.assertEqual(status(self.history([PRIOR, OTHER])), ga.BLOCKED)


class AbaTests(unittest.TestCase):
    def test_reverted_head_blocks(self):
        reviews = [review(commit=HEAD, submitted="2026-11-28T09:10:00Z", rid=701),
                   review(commit=PRIOR, submitted="2026-11-28T09:20:00Z", rid=702)]
        f = make(comments=[state_comment(findings=True)], reviews=reviews,
                 compare={PRIOR: "ahead"})
        self.assertEqual(status(f), ga.BLOCKED)

    def test_head_must_descend_from_previously_reviewed_head(self):
        for compare in ({PRIOR: "behind"}, {PRIOR: "diverged"}, {PRIOR: "identical"}, {}):
            with self.subTest(compare=compare):
                f = make(reviews=[review(commit=PRIOR, submitted="2026-11-28T09:10:00Z", rid=701)],
                         compare=compare)
                self.assertEqual(status(f), ga.BLOCKED)
        f = make(comments=[state_comment(findings=True)],
                 reviews=[review(commit=PRIOR, submitted="2026-11-28T09:10:00Z", rid=701), review()],
                 compare={PRIOR: "ahead"})
        self.assertEqual(status(f), ga.NEEDS_REVISION)

    def test_unknown_or_ambiguous_receipt_commit_blocks(self):
        self.assertEqual(status(make(comments=[state_comment(), receipt(prefix="1234567")])),
                         ga.BLOCKED)
        twin = HEAD[:10] + "f" * 30
        f = with_commits(make(), [twin, HEAD])
        self.assertEqual(status(f), ga.BLOCKED)


class MalformedFactsTests(unittest.TestCase):
    def test_malformed_facts_block_without_raising(self):
        for facts in (None, {}, {"error": "x"}, make(pr=None), make(reviews=["x"]),
                      make(comments=[None, 1])):
            with self.subTest(facts=repr(facts)[:40]):
                self.assertEqual(status(facts), ga.BLOCKED)


def routes_for(f):
    enc = base64.b64encode(json.dumps(TASK).encode()).decode()
    r = {
        f"/repos/{REPO}/pulls/{NUMBER}": f["pr"],
        f"/repos/{REPO}/contents/tasks/T-003.json?ref=main": {"content": enc},
        f"/repos/{REPO}/rules/branches/main": f["rules"],
        f"/repos/{REPO}/pulls/{NUMBER}/files?per_page=100": f["files"],
        f"/repos/{REPO}/issues/{NUMBER}/comments?per_page=100": f["comments"],
        f"/repos/{REPO}/commits/{HEAD}/check-runs?per_page=100":
            {"check_runs": f["checks"], "total_count": len(f["checks"])},
        f"/repos/{REPO}/contents/.github/workflows/tests.yml?ref=main": {"type": "file", "sha": BLOB},
        f"/repos/{REPO}/contents/.github/workflows/tests.yml?ref={HEAD}": {"type": "file", "sha": BLOB},
        f"/repos/{REPO}/actions/workflows/tests.yml/runs?event=pull_request&head_sha={HEAD}&per_page=100":
            {"workflow_runs": f["ci_runs"], "total_count": len(f["ci_runs"])},
        f"/repos/{REPO}/actions/runs/700/attempts/1/jobs?per_page=100":
            {"jobs": f["ci_jobs"], "total_count": len(f["ci_jobs"])},
        f"/repos/{REPO}/git/ref/lockcheck/task-T-003": f["claim_ref"],
        f"/repos/{REPO}/git/tags/{TAG_SHA}": f["claim_tag"],
        f"/repos/{REPO}/actions/runs/555": f["claim_run"],
        f"/repos/{REPO}/pulls/{NUMBER}/reviews?per_page=100": f["reviews"],
        f"/repos/{REPO}/pulls/{NUMBER}/commits?per_page=100": f["pr_commits"],
        f"/repos/{REPO}/collaborators/{BOT['login']}/permission": http_error(404, "Not Found"),
        f"/repos/{REPO}/issues/{NUMBER}/timeline?per_page=100": f["pr_timeline"],
        f"/repos/{REPO}/actions/workflows/tests.yml/runs?event=pull_request&branch=pilot%2FT-003&per_page=100":
            {"workflow_runs": f["branch_ci_runs"], "total_count": len(f["branch_ci_runs"])},
        # T-004 Stage 2 fixture extension: read-only routes.
        f"/repos/{REPO}/activity?ref=refs%2Fheads%2Fpilot%2FT-003&direction=desc&per_page=100":
            f["branch_activity"],
        f"/repos/{REPO}/rulesets/27709028": f["ruleset"],
    }
    return r


class FetchAndLedgerTests(unittest.TestCase):
    def client(self, f=None):
        f = f or make()
        gh = GraphFake(f["edit_provenance"], repo=REPO)
        gh.routes.update(routes_for(f))
        return gh

    def test_fetch_is_get_only_plus_the_fixed_query(self):
        gh = self.client()
        d = ga.evaluate(ga.fetch_facts(gh, NUMBER))
        self.assertEqual(d.status, ga.READY, d.reasons)
        posts = [r for r in gh.requests if r[0] != "GET"]
        self.assertEqual(posts, [("POST", "/graphql", {
            "query": ga.EDIT_PROVENANCE_QUERY,
            "variables": {"owner": "cooljudge72-lgtm", "name": "Orchestrator-public-test",
                          "number": NUMBER}})])

    def test_read_only_guard_refuses_writes(self):
        ro = ga.ReadOnlyGitHub(self.client())
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            with self.subTest(method=method):
                with self.assertRaises(ga.ReadOnlyViolation):
                    ro.request(method, f"/repos/{REPO}/pulls/{NUMBER}/merge")
        with self.assertRaises(ga.ReadOnlyViolation):
            ro.request("GET", "/x", body={"a": 1})

    def test_restart_after_acknowledgement_does_not_repeat_notification(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = ga.ActionLedger(tmp)
            d1, new1 = ga.run_once(self.client(), NUMBER, first)
            self.assertTrue(first.acknowledge(new1[0].key))   # delivered
            first.close()
            second = ga.ActionLedger(tmp)            # simulated restart
            d2, new2 = ga.run_once(self.client(), NUMBER, second)
            second.close()
            self.assertEqual((d1.status, d2.status), (ga.READY, ga.READY))
            self.assertEqual(len(new1), 1)
            self.assertEqual(new2, ())

    def test_concurrent_ledgers_acknowledge_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = ga.ActionLedger(tmp), ga.ActionLedger(tmp)
            key = "f" * 64
            a.persist_pending(key)
            b.persist_pending(key)                  # idempotent, no error
            self.assertEqual([a.acknowledge(key), b.acknowledge(key)], [True, False])
            a.close()
            b.close()

    def test_ledger_rejects_bad_keys_and_symlinked_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = ga.ActionLedger(tmp)
            for key in ("", "../x", "F" * 64, 123, None, "f" * 63):
                for method in (ledger.persist_pending, ledger.acknowledge,
                               ledger.is_acknowledged):
                    with self.subTest(key=key, method=method.__name__):
                        with self.assertRaises(ValueError):
                            method(key)
            ledger.close()
            link = os.path.join(tmp, "link")
            os.symlink(tmp, link)
            with self.assertRaises(OSError):
                ga.ActionLedger(link)

    def test_fetch_failure_blocks(self):
        gh = self.client()
        del gh.routes[f"/repos/{REPO}/pulls/{NUMBER}/reviews?per_page=100"]
        with tempfile.TemporaryDirectory() as tmp:
            ledger = ga.ActionLedger(tmp)
            d, new = ga.run_once(gh, NUMBER, ledger)
            ledger.close()
            self.assertEqual(d.status, ga.BLOCKED)
            self.assertEqual(new, ())
            self.assertEqual(os.listdir(os.path.join(tmp, "pending")), [])

    def test_blocked_or_waiting_records_nothing(self):
        f = make()
        f["ci_runs"][0]["status"] = "in_progress"
        with tempfile.TemporaryDirectory() as tmp:
            ledger = ga.ActionLedger(tmp)
            d, new = ga.run_once(self.client(f), NUMBER, ledger)
            ledger.close()
            self.assertEqual((d.status, new), (ga.WAITING, ()))
            self.assertEqual(os.listdir(os.path.join(tmp, "pending")), [])



# ---------------------------------------------------------------------------
# Revision round 1: regression tests for the Codex findings on PR #15.
# ---------------------------------------------------------------------------


class FinalSnapshotPauseTests(unittest.TestCase):
    """P1: the pause label is honoured on the final PR snapshot too."""

    def test_pause_added_during_collection_pauses(self):
        f = make()
        f["pr_recheck"]["labels"] = [{"name": "orchestrator-paused"}]
        d = ga.evaluate(f)
        self.assertEqual((d.status, d.actions), (ga.PAUSED, ()))

    def test_label_change_or_missing_labels_block(self):
        f = make()
        f["pr_recheck"]["labels"] = [{"name": "something-else"}]
        self.assertEqual(status(f), ga.BLOCKED)
        for snapshot in ("pr", "pr_recheck"):
            with self.subTest(snapshot=snapshot):
                f = make()
                f[snapshot]["labels"] = None
                self.assertEqual(status(f), ga.BLOCKED)


class SingleTaskTests(unittest.TestCase):
    """P1: only the T-003 task, branch and claim are accepted."""

    def test_other_task_is_blocked(self):
        f = make()
        f["task"] = dict(TASK, task_id="T-004", branch="pilot/T-004")
        for snapshot in ("pr", "pr_recheck"):
            f[snapshot]["head"]["ref"] = "pilot/T-004"
        f["claim_ref"]["ref"] = "refs/lockcheck/task-T-004"
        d = ga.evaluate(f)
        self.assertEqual(d.status, ga.BLOCKED)
        self.assertIn("T-003", d.reasons[0])

    def test_each_mismatch_alone_blocks(self):
        cases = {
            "task id": lambda f: f["task"].update(task_id="T-004"),
            "task branch": lambda f: f["task"].update(branch="pilot/T-004"),
            "pr branch": lambda f: f["pr"]["head"].update(ref="pilot/T-004"),
            "claim ref": lambda f: f["claim_ref"].update(ref="refs/lockcheck/task-T-004"),
        }
        for name, change in cases.items():
            with self.subTest(case=name):
                f = make()
                change(f)
                self.assertEqual(status(f), ga.BLOCKED)


class HeadHistoryTests(unittest.TestCase):
    """P1: A->B->A is caught from the authoritative, complete PR timeline,
    even when the intermediate head was neither reviewed nor tested."""

    def test_untested_unreviewed_intermediate_head_is_caught(self):
        # A (=HEAD) was reviewed and tested; B was pushed and replaced before
        # any review or CI run; A was restored. Only the timeline shows it.
        f = make()
        f["pr_timeline"] = [{"event": "committed", "sha": HEAD},
                            {"event": "committed", "sha": PRIOR},
                            {"event": "head_ref_force_pushed"}]
        self.assertEqual(status(f), ga.BLOCKED)

    def test_every_head_rewrite_event_blocks(self):
        for event in ("head_ref_force_pushed", "head_ref_deleted", "head_ref_restored",
                      "reopened"):
            with self.subTest(event=event):
                f = make()
                f["pr_timeline"].append({"event": event})
                self.assertEqual(status(f), ga.BLOCKED)

    def test_incomplete_or_inconsistent_history_blocks(self):
        cases = {
            "timeline missing": lambda f: f.update(pr_timeline=None),
            "timeline malformed": lambda f: f.update(pr_timeline=[None]),
            "head commit not in timeline": lambda f: f.update(pr_timeline=[]),
            "unknown commit in timeline": lambda f: f["pr_timeline"].append(
                {"event": "committed", "sha": OTHER}),
            "duplicate commit event": lambda f: f["pr_timeline"].append(
                {"event": "committed", "sha": HEAD}),
            "head not last commit": lambda f: with_commits(f, [HEAD, PRIOR]),
            "branch CI history missing": lambda f: f.update(branch_ci_runs=[]),
            "branch CI bad time": lambda f: f["branch_ci_runs"][0].update(created_at="x"),
        }
        for name, change in cases.items():
            with self.subTest(case=name):
                f = make()
                change(f)
                self.assertEqual(status(f), ga.BLOCKED)

    def test_newer_ci_run_for_other_head_blocks(self):
        f = make()
        f["branch_ci_runs"].append(dict(CI_RUN, id=701, head_sha=PRIOR,
                                        created_at="2026-11-28T10:02:00Z"))
        self.assertEqual(status(f), ga.BLOCKED)

    def test_fast_forward_history_is_accepted(self):
        f = with_commits(make(), [PRIOR, HEAD])
        f["branch_ci_runs"].insert(0, dict(CI_RUN, id=699, head_sha=PRIOR,
                                           created_at="2026-11-28T09:50:00Z"))
        self.assertEqual(status(f), ga.READY)


class StableKeyTests(unittest.TestCase):
    """P2: one action identity per head, however much evidence accumulates."""

    def test_extra_receipt_keeps_notification_key(self):
        base = ga.evaluate(make()).actions[0]
        more = make(comments=make()["comments"] + [receipt(cid=503, created="2026-11-28T10:20:00Z")])
        again = ga.evaluate(more).actions[0]
        self.assertEqual(again.key, base.key)
        self.assertNotEqual(again.sources, base.sources)

    def test_extra_review_keeps_fix_key(self):
        one = make(comments=[state_comment(findings=True)], reviews=[review()])
        two = make(comments=[state_comment(findings=True)],
                   reviews=[review(), review(rid=602, submitted="2026-11-28T10:15:00Z")])
        self.assertEqual(ga.evaluate(one).actions[0].key, ga.evaluate(two).actions[0].key)

    def test_repeated_review_after_restart_does_not_renotify(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = make()
            gh = GraphFake(base["edit_provenance"], repo=REPO)
            gh.routes.update(routes_for(base))
            ledger = ga.ActionLedger(tmp)
            _, first = ga.run_once(gh, NUMBER, ledger)
            ledger.acknowledge(first[0].key)           # delivered
            ledger.close()
            more = make(comments=make()["comments"] + [receipt(cid=503, created="2026-11-28T10:20:00Z")])
            gh2 = GraphFake(more["edit_provenance"], repo=REPO)
            gh2.routes.update(routes_for(more))
            ledger = ga.ActionLedger(tmp)              # restart
            d, second = ga.run_once(gh2, NUMBER, ledger)
            ledger.close()
            self.assertEqual((len(first), d.status, second), (1, ga.READY, ()))

    def test_different_heads_get_different_keys(self):
        f = make()
        k1 = ga.evaluate(f).actions[0].key
        self.assertNotEqual(k1, ga._key(ga.NOTIFY_OWNER_READY, REPO, NUMBER, PRIOR))



# ---------------------------------------------------------------------------
# Revision round 2: two-phase ledger, at-least-once delivery (Codex P2).
# ---------------------------------------------------------------------------


class TwoPhaseLedgerTests(unittest.TestCase):
    def client(self, f=None):
        f = f or make()
        gh = GraphFake(f["edit_provenance"], repo=REPO)
        gh.routes.update(routes_for(f))
        return gh

    def test_action_is_pending_before_it_is_issued(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = ga.ActionLedger(tmp)
            _, actions = ga.run_once(self.client(), NUMBER, ledger)
            self.assertEqual(len(actions), 1)
            self.assertIn(actions[0].key, os.listdir(os.path.join(tmp, "pending")))
            self.assertEqual(ledger.unacknowledged(), [actions[0].key])
            self.assertFalse(ledger.is_acknowledged(actions[0].key))
            ledger.close()

    def test_crash_before_delivery_is_retried_after_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = ga.ActionLedger(tmp)
            _, first = ga.run_once(self.client(), NUMBER, ledger)
            ledger.close()                          # crash: never delivered or acknowledged
            ledger = ga.ActionLedger(tmp)           # restart
            _, retry = ga.run_once(self.client(), NUMBER, ledger)
            self.assertEqual([a.key for a in retry], [a.key for a in first])
            ledger.acknowledge(retry[0].key)
            ledger.close()
            ledger = ga.ActionLedger(tmp)           # restart after delivery
            _, after = ga.run_once(self.client(), NUMBER, ledger)
            ledger.close()
            self.assertEqual(after, ())

    def test_failed_delivery_is_retried(self):
        delivered = []

        def deliver(action, fail):
            if fail:
                raise OSError("synthetic delivery failure")
            delivered.append(action.key)

        with tempfile.TemporaryDirectory() as tmp:
            ledger = ga.ActionLedger(tmp)
            for fail in (True, False):
                _, actions = ga.run_once(self.client(), NUMBER, ledger)
                self.assertEqual(len(actions), 1)
                try:
                    deliver(actions[0], fail)
                except OSError:
                    continue                        # not acknowledged
                ledger.acknowledge(actions[0].key)
            _, actions = ga.run_once(self.client(), NUMBER, ledger)
            ledger.close()
        self.assertEqual(len(delivered), 1)
        self.assertEqual(actions, ())

    def test_fix_request_is_retried_until_acknowledged(self):
        f = make(comments=[state_comment(findings=True)], reviews=[review()])
        with tempfile.TemporaryDirectory() as tmp:
            ledger = ga.ActionLedger(tmp)
            _, a1 = ga.run_once(self.client(f), NUMBER, ledger)
            _, a2 = ga.run_once(self.client(f), NUMBER, ledger)
            self.assertEqual([x.kind for x in a1], [ga.REQUEST_FIX])
            self.assertEqual([x.key for x in a2], [x.key for x in a1])
            ledger.acknowledge(a1[0].key)
            _, a3 = ga.run_once(self.client(f), NUMBER, ledger)
            ledger.close()
            self.assertEqual(a3, ())

    def test_acknowledgement_persists_across_restarts_and_repeated_reviews(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = ga.ActionLedger(tmp)
            _, first = ga.run_once(self.client(), NUMBER, ledger)
            ledger.acknowledge(first[0].key)
            ledger.close()
            more = make(comments=make()["comments"] + [receipt(cid=503, created="2026-11-28T10:20:00Z")])
            for _ in range(3):
                ledger = ga.ActionLedger(tmp)
                _, again = ga.run_once(self.client(more), NUMBER, ledger)
                self.assertTrue(ledger.is_acknowledged(first[0].key))
                ledger.close()
                self.assertEqual(again, ())

    def test_acknowledging_is_idempotent_and_requires_issue(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = ga.ActionLedger(tmp)
            key = "e" * 64
            with self.assertRaises(ValueError):
                ledger.acknowledge(key)             # never issued
            ledger.persist_pending(key)
            self.assertEqual([ledger.acknowledge(key), ledger.acknowledge(key)], [True, False])
            self.assertEqual(ledger.unacknowledged(), [])
            ledger.close()

    def test_concurrent_acknowledgements_record_exactly_once(self):
        import threading
        with tempfile.TemporaryDirectory() as tmp:
            key = "d" * 64
            setup = ga.ActionLedger(tmp)
            setup.persist_pending(key)
            setup.close()
            ledgers = [ga.ActionLedger(tmp) for _ in range(8)]
            barrier, results = threading.Barrier(len(ledgers)), []

            def worker(ledger):
                barrier.wait()
                results.append(ledger.acknowledge(key))

            threads = [threading.Thread(target=worker, args=(l,)) for l in ledgers]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            for l in ledgers:
                l.close()
            self.assertEqual(sorted(results), [False] * 7 + [True])

    def test_concurrent_runs_issue_the_same_stable_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = ga.ActionLedger(tmp), ga.ActionLedger(tmp)
            _, x = ga.run_once(self.client(), NUMBER, a)
            _, y = ga.run_once(self.client(), NUMBER, b)
            # At-least-once: both may deliver; the receiver deduplicates by key.
            self.assertEqual([k.key for k in x], [k.key for k in y])
            self.assertEqual(a.unacknowledged(), [x[0].key])
            a.close()
            b.close()

    def test_pending_action_of_an_old_head_is_not_reissued(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = ga.ActionLedger(tmp)
            stale = ga._key(ga.NOTIFY_OWNER_READY, REPO, NUMBER, PRIOR)
            ledger.persist_pending(stale)
            _, actions = ga.run_once(self.client(), NUMBER, ledger)
            ledger.close()
            self.assertNotIn(stale, [a.key for a in actions])
            self.assertEqual([a.head_sha for a in actions], [HEAD])

    def test_symlinked_ledger_subdirectory_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            other = os.path.join(tmp, "other")
            os.mkdir(other)
            root = os.path.join(tmp, "ledger")
            os.mkdir(root)
            os.symlink(other, os.path.join(root, "pending"))
            with self.assertRaises(OSError):
                ga.ActionLedger(root)
            self.assertEqual(os.listdir(other), [])

    def test_documentation_states_at_least_once(self):
        doc = ga.ActionLedger.__doc__
        self.assertIn("AT-LEAST-ONCE", doc)
        self.assertIn("never exactly-once", doc)
        self.assertIn("idempotency key", doc)



# ---------------------------------------------------------------------------
# Stage 3 attempt 2: the five consolidated Codex findings on PR #15.
# ---------------------------------------------------------------------------


class GraphQLGuardTests(unittest.TestCase):
    """Criterion 3.9: only the one fixed, read-only GraphQL query is allowed."""

    def body(self, **change):
        b = {"query": ga.EDIT_PROVENANCE_QUERY,
             "variables": {"owner": "cooljudge72-lgtm", "name": "Orchestrator-public-test",
                           "number": NUMBER}}
        b.update(change)
        return b

    def guard(self):
        return ga.ReadOnlyGitHub(GraphFake({"data": {}}, repo=REPO))

    def test_fixed_query_is_allowed(self):
        self.assertEqual(self.guard().call("POST", "/graphql", self.body()), {"data": {}})

    def test_query_is_read_only_text(self):
        q = ga.EDIT_PROVENANCE_QUERY
        self.assertTrue(q.startswith("query EditProvenance("))
        self.assertNotIn("mutation", q.lower())
        self.assertNotIn("subscription", q.lower())

    def test_anything_else_is_refused(self):
        bad = [
            ("POST", "/graphql", self.body(query="mutation { deleteRef(input: {}) { clientMutationId } }")),
            ("POST", "/graphql", self.body(query=ga.EDIT_PROVENANCE_QUERY + " ")),
            ("POST", "/graphql", self.body(query="subscription { x }")),
            ("POST", "/graphql", self.body(variables={"owner": "a", "name": "b", "number": 1, "x": 1})),
            ("POST", "/graphql", self.body(variables={"owner": "a", "name": "b", "number": "1"})),
            ("POST", "/graphql", self.body(variables={"owner": "a", "name": "b", "number": True})),
            ("POST", "/graphql", self.body(variables={"owner": "a", "name": "b", "number": 0})),
            ("POST", "/graphql", dict(self.body(), operationName="x")),
            ("POST", "/graphql", None),
            ("POST", f"/repos/{REPO}/pulls/{NUMBER}/merge", self.body()),
            ("PUT", "/graphql", self.body()),
            ("GET", "/graphql", self.body()),
        ]
        for method, path, body in bad:
            with self.subTest(method=method, path=path, body=repr(body)[:60]):
                with self.assertRaises(ga.ReadOnlyViolation):
                    self.guard().request(method, path, body)


class EditProvenanceTests(unittest.TestCase):
    """Finding 1 / criterion 3.10: edits by anyone but the reviewer block."""

    def test_unedited_reviewer_evidence_is_accepted(self):
        self.assertEqual(status(make()), ga.READY)

    def test_edit_by_another_identity_blocks_each_kind_of_evidence(self):
        cases = {
            "state comment": lambda: edit(make(), "comments", 501, [BOT_ACTOR, IMPL_ACTOR]),
            "receipt": lambda: edit(make(), "comments", 502, [BOT_ACTOR, IMPL_ACTOR]),
            "review": lambda: edit(make(comments=[state_comment(findings=True)],
                                        reviews=[review()]),
                                   "reviews", 601, [BOT_ACTOR, IMPL_ACTOR]),
            "earlier edit by writer, last by bot": lambda: edit(
                make(), "comments", 502, [BOT_ACTOR, IMPL_ACTOR, BOT_ACTOR]),
        }
        for name, build in cases.items():
            with self.subTest(case=name):
                self.assertEqual(status(build()), ga.BLOCKED)

    def test_edit_by_the_reviewer_itself_is_accepted(self):
        self.assertEqual(status(edit(make(), "comments", 501, [BOT_ACTOR, BOT_ACTOR])),
                         ga.READY)

    def test_unknown_or_inconsistent_editor_blocks(self):
        cases = {
            "editor unknown": lambda: edit(make(), "comments", 501, [BOT_ACTOR], last=None),
            "ghost edit entry": lambda: edit(make(), "comments", 501, [None]),
            # 502 (the receipt) is unedited in both snapshots.
            "editor without edit time": lambda: self._set(make(), 502, editor=BOT_ACTOR),
            "edits without edit time": lambda: self._set(
                make(), 502, userContentEdits={"totalCount": 1, "pageInfo": {"hasNextPage": False},
                                               "nodes": [{"editor": BOT_ACTOR}]}),
            "user typed as reviewer": lambda: edit(make(), "comments", 501,
                                                   [dict(BOT_ACTOR, __typename="User")]),
            "wrong reviewer id": lambda: edit(make(), "comments", 501,
                                              [dict(BOT_ACTOR, databaseId=1)]),
        }
        for name, build in cases.items():
            with self.subTest(case=name):
                self.assertEqual(status(build()), ga.BLOCKED)

    def _set(self, f, item_id, **fields):
        for rec in f["edit_provenance"]["data"]["repository"]["pullRequest"]["comments"]["nodes"]:
            if rec["databaseId"] == item_id:
                rec.update(fields)
        return f

    def test_incomplete_or_missing_provenance_blocks(self):
        def pull(f):
            return f["edit_provenance"]["data"]["repository"]["pullRequest"]
        cases = {
            "missing": lambda f: f.update(edit_provenance=None),
            "graphql errors": lambda f: f["edit_provenance"].update(errors=[{"message": "x"}]),
            "comments next page": lambda f: pull(f)["comments"]["pageInfo"].update(hasNextPage=True),
            "reviews count mismatch": lambda f: pull(f)["reviews"].update(totalCount=5),
            "edit history next page": lambda f: pull(f)["comments"]["nodes"][1][
                "userContentEdits"]["pageInfo"].update(hasNextPage=True),
            "edit history count mismatch": lambda f: pull(f)["comments"]["nodes"][1][
                "userContentEdits"].update(totalCount=3),
            "record missing": lambda f: pull(f)["comments"]["nodes"].pop(1),
            "author mismatch": lambda f: pull(f)["comments"]["nodes"][1].update(author=IMPL_ACTOR),
        }
        for name, change in cases.items():
            with self.subTest(case=name):
                f = make()
                change(f)
                if name == "record missing":
                    pull(f)["comments"]["totalCount"] -= 1
                self.assertEqual(status(f), ga.BLOCKED)


class ReceiptBindingTests(unittest.TestCase):
    """Finding 2: a receipt must have exactly one reviewed-commit binding."""

    def test_several_bindings_block(self):
        for second in (PRIOR[:10], HEAD[:10]):
            with self.subTest(second=second):
                r = receipt()
                r["body"] += f"\n**Reviewed commit:** `{second}`"
                f = with_commits(make(comments=[state_comment(), r]), [PRIOR, HEAD])
                f["compare"] = {PRIOR: "ahead"}
                self.assertEqual(status(f), ga.BLOCKED)

    def test_receipt_without_binding_blocks(self):
        r = receipt()
        r["body"] = r["body"].replace("**Reviewed commit:**", "Reviewed:")
        self.assertEqual(status(make(comments=[state_comment(), r])), ga.BLOCKED)


class StateJsonTests(unittest.TestCase):
    """Findings 3 and 5: duplicate keys and several markers block."""

    def test_duplicate_keys_block(self):
        bodies = [
            '{"code_review": {"commit_sha": "%s", "has_any_findings": true, '
            '"has_any_findings": false, "has_unresolved_findings": false, '
            '"status": "completed"}}' % HEAD,
            '{"code_review": {"commit_sha": "%s", "has_any_findings": false, '
            '"has_unresolved_findings": false, "status": "completed"}, '
            '"code_review": {"commit_sha": "%s", "has_any_findings": false, '
            '"has_unresolved_findings": false, "status": "completed"}}' % (PRIOR, HEAD),
        ]
        for raw in bodies:
            with self.subTest(raw=raw[:50]):
                st = state_comment()
                st["body"] = f"<!-- codex-review-state:v1 {raw} -->"
                self.assertEqual(status(make(comments=[st, receipt()])), ga.BLOCKED)

    def test_several_markers_in_one_comment_block(self):
        clean, dirty = state_comment(), state_comment(findings=True)
        clean["body"] += "\n" + dirty["body"]
        self.assertEqual(status(make(comments=[clean, receipt()])), ga.BLOCKED)


class LedgerDurabilityTests(unittest.TestCase):
    """Finding 4: new ledger subdirectories are made durable before use."""

    def test_root_is_fsynced_after_creating_subdirectories(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            calls = []
            real = os.fsync

            def spy(fd):
                calls.append(fd)
                return real(fd)

            with mock.patch.object(ga.os, "fsync", spy):
                ledger = ga.ActionLedger(tmp)
            try:
                self.assertIn(ledger._root, calls)
                self.assertTrue(os.path.isdir(os.path.join(tmp, "pending")))
                self.assertTrue(os.path.isdir(os.path.join(tmp, "acked")))
            finally:
                ledger.close()

    def test_fsync_failure_fails_closed(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(ga.os, "fsync", side_effect=OSError("synthetic")):
                with self.assertRaises(OSError):
                    ga.ActionLedger(tmp)



# ---------------------------------------------------------------------------
# PR #17 revision round 1: the three findings of the review of 779e955.
# ---------------------------------------------------------------------------


def graph_pull(f):
    return f["edit_provenance"]["data"]["repository"]["pullRequest"]


class SnapshotConsistencyTests(unittest.TestCase):
    """P1: REST evidence and the later GraphQL snapshot must agree."""

    def test_consistent_snapshots_are_accepted(self):
        self.assertEqual(status(make()), ga.READY)

    def test_review_posted_between_the_two_reads_blocks(self):
        f = make()
        extra = node(review(rid=777, submitted="2026-11-28T10:40:00Z"))
        graph_pull(f)["reviews"]["nodes"].append(extra)
        graph_pull(f)["reviews"]["totalCount"] += 1
        d = ga.evaluate(f)
        self.assertEqual((d.status, d.actions), (ga.BLOCKED, ()))

    def test_reviewer_comment_only_in_graphql_blocks(self):
        f = make()
        extra = node(receipt(cid=777, created="2026-11-28T10:40:00Z"))
        graph_pull(f)["comments"]["nodes"].append(extra)
        graph_pull(f)["comments"]["totalCount"] += 1
        self.assertEqual(status(f), ga.BLOCKED)

    def test_reviewer_item_only_in_rest_blocks(self):
        f = make()
        graph_pull(f)["comments"]["nodes"] = [n for n in graph_pull(f)["comments"]["nodes"]
                                             if n["databaseId"] != 502]
        graph_pull(f)["comments"]["totalCount"] -= 1
        self.assertEqual(status(f), ga.BLOCKED)

    def test_summary_edited_after_rest_read_blocks(self):
        f = make()
        rec = next(n for n in graph_pull(f)["comments"]["nodes"] if n["databaseId"] == 501)
        rec["lastEditedAt"] = "2026-11-28T10:45:00Z"          # newer than REST updated_at
        rec["userContentEdits"]["nodes"].append({"editor": BOT_ACTOR})
        rec["userContentEdits"]["totalCount"] += 1
        self.assertEqual(status(f), ga.BLOCKED)

    def test_rest_edit_missing_from_history_blocks(self):
        f = make()
        rec = next(n for n in graph_pull(f)["comments"]["nodes"] if n["databaseId"] == 501)
        rec.update(lastEditedAt=None, editor=None,
                   userContentEdits={"totalCount": 0, "pageInfo": {"hasNextPage": False},
                                     "nodes": []})
        self.assertEqual(status(f), ga.BLOCKED)

    def test_invalid_rest_times_block(self):
        st = state_comment()
        st["updated_at"] = "yesterday"
        self.assertEqual(status(make(comments=[st, receipt()])), ga.BLOCKED)


class StrictMarkerTests(unittest.TestCase):
    """P1: every state marker counts, whatever its payload."""

    def test_malformed_extra_marker_in_same_comment_blocks(self):
        for extra in ("[]", "not json", "", "{"):
            with self.subTest(extra=extra):
                st = state_comment()
                st["body"] += f"\n<!-- codex-review-state:v1 {extra} -->"
                self.assertEqual(status(make(comments=[st, receipt()])), ga.BLOCKED)

    def test_malformed_extra_marker_in_separate_comment_blocks(self):
        other = receipt(cid=503, created="2026-11-28T10:09:30Z")
        other["body"] = "<!-- codex-review-state:v1 [] -->"
        self.assertEqual(status(make(comments=[state_comment(), receipt(), other])),
                         ga.BLOCKED)

    def test_single_marker_with_non_object_payload_blocks(self):
        for payload in ("[]", "null", "1", '"x"'):
            with self.subTest(payload=payload):
                st = state_comment()
                st["body"] = f"<!-- codex-review-state:v1 {payload} -->"
                self.assertEqual(status(make(comments=[st, receipt()])), ga.BLOCKED)

    def test_marker_text_from_other_users_is_ignored(self):
        noise = {"id": 600, "user": {"login": IMPL, "id": 359213492, "type": "User"},
                 "created_at": "2026-11-28T10:06:00Z", "updated_at": "2026-11-28T10:06:00Z",
                 "body": "<!-- codex-review-state:v1 [] -->"}
        self.assertEqual(status(make(comments=[state_comment(), receipt(), noise])), ga.READY)


class DurablePendingTests(unittest.TestCase):
    """P2: an existing pending record is synced before it is relied on."""

    def client(self, f=None):
        f = f or make()
        gh = GraphFake(f["edit_provenance"], repo=REPO)
        gh.routes.update(routes_for(f))
        return gh

    def test_existing_record_is_synced_before_use(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            ledger = ga.ActionLedger(tmp)
            key = "c" * 64
            # Another process created the record but has not synced it yet.
            open(os.path.join(tmp, "pending", key), "w").close()
            calls = []
            real = os.fsync
            with mock.patch.object(ga.os, "fsync", lambda fd: (calls.append(fd), real(fd))[1]):
                ledger.persist_pending(key)
            self.assertGreaterEqual(len(calls), 2)          # the record and its directory
            self.assertIn(ledger._pending, calls)
            ledger.close()

    def test_failed_sync_issues_nothing_and_is_retried(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            ledger = ga.ActionLedger(tmp)
            with mock.patch.object(ga.os, "fsync", side_effect=OSError("synthetic")):
                d1, a1 = ga.run_once(self.client(), NUMBER, ledger)
                d2, a2 = ga.run_once(self.client(), NUMBER, ledger)   # record exists now
            self.assertEqual((d1.status, a1), (ga.BLOCKED, ()))
            self.assertEqual((d2.status, a2), (ga.BLOCKED, ()))
            d3, a3 = ga.run_once(self.client(), NUMBER, ledger)       # sync works again
            ledger.close()
            self.assertEqual((d3.status, len(a3)), (ga.READY, 1))

    def test_symlinked_pending_record_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = ga.ActionLedger(tmp)
            key = "b" * 64
            target = os.path.join(tmp, "elsewhere")
            open(target, "w").close()
            os.symlink(target, os.path.join(tmp, "pending", key))
            with self.assertRaises(OSError):
                ledger.persist_pending(key)
            ledger.close()

    def test_concurrent_creation_both_sync(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = ga.ActionLedger(tmp), ga.ActionLedger(tmp)
            key = "a" * 64
            a.persist_pending(key)
            b.persist_pending(key)                  # existing record: synced, no error
            self.assertEqual(a.unacknowledged(), [key])
            a.close()
            b.close()


if __name__ == "__main__":
    unittest.main()


# -- T-004 Stage 1: stage-scope gate (G-1) and task parameter --------------

T004 = json.load(open(os.path.join(os.path.dirname(__file__), "..", "tasks", "T-004.json")))


def make_task(task_id="T-004", stage=1, task=None, files=None):
    """A consistent synthetic snapshot for another task (default: the real
    T-004 manifest, Stage 1 files)."""
    task = copy.deepcopy(task or T004)
    task["task_id"], task["branch"] = task_id, f"pilot/{task_id}"
    files = files or [{"filename": p, "status": "added"} for p in task["stages"][str(stage)][:2]]
    f = make(stage_declaration=declaration(f"ORCHESTRATOR-STAGE {task_id} {stage}"), files=files)
    f["task"] = task
    for snapshot in ("pr", "pr_recheck"):
        f[snapshot]["head"]["ref"] = task["branch"]
        f[snapshot]["changed_files"] = len(files)
    f["claim_ref"]["ref"] = f"refs/lockcheck/task-{task_id}"
    f["claim_tag"]["tag"] = f"claim-{task_id}"
    f["claim_tag"]["message"] = json.dumps(dict(META, task_id=task_id)) + "\n"
    f["claim_run"]["display_title"] = f"claim-task {task_id}"
    for run in f["ci_runs"] + f["branch_ci_runs"]:
        run["head_branch"] = task["branch"]
    f["branch_activity"] = branch_activity(task["branch"], HEAD)   # Stage 2 extension
    return f


class StageScopeGateTests(unittest.TestCase):
    """T-004 criteria 1.1-1.5 through the adapter."""

    def assertBlockedByStage(self, f, contains="", **kw):
        d = ga.evaluate(f, **kw)
        self.assertEqual(d.status, ga.BLOCKED, d.reasons)
        self.assertTrue(d.reasons[0].startswith("stage scope: "), d.reasons)
        self.assertIn(contains, d.reasons[0])
        self.assertEqual(d.actions, ())
        return d

    def test_valid_declaration_passes(self):
        self.assertEqual(status(make()), ga.READY)

    def test_missing_declaration_blocks(self):
        self.assertBlockedByStage(make(stage_declaration=None), "no owner stage declaration")

    def test_declared_stage_must_cover_the_changed_paths(self):
        f = make(stage_declaration=declaration("ORCHESTRATOR-STAGE T-003 2"))
        self.assertBlockedByStage(f, "outside stages 1..2: orchestrator/github_adapter.py")

    def test_lowered_declaration_blocks(self):
        f = make(stage_declaration=None,
                 comments=make()["comments"][:-1]
                 + [declaration(cid=510), declaration("ORCHESTRATOR-STAGE T-003 1", cid=520)])
        self.assertBlockedByStage(f, "lowers")

    def test_deleting_the_newest_declaration_only_tightens(self):
        both = make()["comments"][:-1] + [declaration("ORCHESTRATOR-STAGE T-003 2", cid=505),
                                         declaration(cid=510)]
        self.assertEqual(status(make(stage_declaration=None, comments=both)), ga.READY)
        self.assertBlockedByStage(make(stage_declaration=None, comments=both[:-1]),
                                  "outside stages 1..2")

    def test_invalid_declarations_block(self):
        cases = {
            "app-posted": declaration(app={"id": 1, "slug": "claude"}),
            "edited": declaration(updated="2026-11-28T10:30:00Z"),
            "wrong task": declaration("ORCHESTRATOR-STAGE T-004 3"),
            "unknown stage": declaration("ORCHESTRATOR-STAGE T-003 4"),
            "malformed": declaration("ORCHESTRATOR-STAGE T-003 3 thanks"),
        }
        for name, decl in cases.items():
            with self.subTest(case=name):
                self.assertBlockedByStage(make(stage_declaration=decl))

    def test_non_owner_declaration_does_not_count(self):
        impl = declaration(user={"login": IMPL, "type": "User"})
        self.assertBlockedByStage(make(stage_declaration=impl), "no owner stage declaration")

    def test_declaration_deleted_or_edited_between_reads_blocks(self):
        f = make()
        graph_pull(f)["comments"]["nodes"] = [n for n in graph_pull(f)["comments"]["nodes"]
                                              if n["databaseId"] != 510]
        graph_pull(f)["comments"]["totalCount"] -= 1
        self.assertBlockedByStage(f, "provenance record")
        f = make()
        rec = next(n for n in graph_pull(f)["comments"]["nodes"] if n["databaseId"] == 510)
        rec["lastEditedAt"] = "2026-11-28T10:30:00Z"
        self.assertBlockedByStage(f, "edit history")

    def test_owner_comment_edited_between_reads_blocks(self):
        # PR #19 review: the owner's "@codex review" (id 500) is edited after
        # the REST read, e.g. into a lower declaration; GraphQL shows the edit.
        f = make()
        self.assertEqual(status(f), ga.READY)
        rec = next(n for n in graph_pull(f)["comments"]["nodes"] if n["databaseId"] == 500)
        rec["lastEditedAt"] = "2026-11-28T10:30:00Z"
        self.assertBlockedByStage(f, "owner comment 500 has an edit history newer")

    def test_owner_comment_appearing_between_reads_blocks(self):
        f = make()
        extra = node(declaration("ORCHESTRATOR-STAGE T-003 1", cid=540))
        graph_pull(f)["comments"]["nodes"].append(extra)
        graph_pull(f)["comments"]["totalCount"] += 1
        self.assertBlockedByStage(f, "differ between the REST and GraphQL reads")

    def test_owner_comment_edited_in_the_same_second_blocks(self):
        # PR #19 review 2, the Codex example: REST shows the owner's comment
        # 500 unedited; GraphQL shows one edit at the same second.
        f = make()
        rec = next(n for n in graph_pull(f)["comments"]["nodes"] if n["databaseId"] == 500)
        rec["lastEditedAt"] = "2026-11-28T10:04:00Z"
        rec["editor"] = {"__typename": "User", "login": OWNER, "databaseId": 1}
        rec["userContentEdits"] = {"totalCount": 1, "pageInfo": {"hasNextPage": False},
                                   "nodes": [{"editor": rec["editor"]}]}
        self.assertBlockedByStage(f, "owner comment 500 has an edit history the REST read")

    def test_owner_comment_changed_between_the_two_rest_reads_blocks(self):
        f = make()
        f["comments_recheck"][0]["body"] = "ORCHESTRATOR-STAGE T-003 1"   # comment 500
        self.assertBlockedByStage(f, "changed between the two REST reads")
        f = make()
        del f["comments_recheck"]
        self.assertBlockedByStage(f, "second comment read is missing")

    def test_fetch_reads_comments_again_after_graphql(self):
        f = make()
        gh = GraphFake(f["edit_provenance"], repo=REPO)
        gh.routes.update(routes_for(f))
        d = ga.evaluate(ga.fetch_facts(gh, NUMBER))
        self.assertEqual(d.status, ga.READY, d.reasons)
        path = f"/repos/{REPO}/issues/{NUMBER}/comments?per_page=100"
        reads = [i for i, r in enumerate(gh.requests) if r[0] == "GET" and r[1] == path]
        graphql = [i for i, r in enumerate(gh.requests) if r[0] == "POST"]
        self.assertEqual(len(reads), 2)
        self.assertEqual(len(graphql), 1)
        self.assertLess(reads[0], graphql[0])
        self.assertGreater(reads[1], graphql[0])

    def test_incomplete_comment_provenance_blocks(self):
        for change in (lambda f: graph_pull(f)["comments"]["pageInfo"].update(hasNextPage=True),
                       lambda f: f.update(edit_provenance={"errors": [{"message": "x"}]})):
            f = make()
            change(f)
            d = ga.evaluate(f)
            self.assertEqual(d.status, ga.BLOCKED)
            self.assertEqual(d.reasons[0], "edit provenance of comments is incomplete")

    def test_manifest_defects_block(self):
        for change in (lambda t: t.pop("stages"),
                       lambda t: t["stages"].pop("2"),
                       lambda t: t["stages"]["3"].append("orchestrator/state.py")):
            f = make()
            change(f["task"])
            self.assertBlockedByStage(f)

    def test_gate_precedes_reviewer_evidence_and_waiting(self):
        bad = declaration("ORCHESTRATOR-STAGE T-003 2")
        # Reviewer findings would request a fix: the gate blocks first, no action.
        fix = dict(comments=[state_comment(findings=True)], reviews=[review()])
        self.assertEqual(status(make(**fix)), ga.NEEDS_REVISION)
        self.assertBlockedByStage(make(stage_declaration=bad, **fix))
        # CI still running would otherwise give WAITING.
        for decl, expected in ((declaration(), ga.WAITING), (bad, ga.BLOCKED)):
            f = make(stage_declaration=decl)
            f["ci_runs"][0]["status"] = "in_progress"
            self.assertEqual(status(f), expected)
        # An otherwise READY snapshot gives no notification.
        self.assertBlockedByStage(make(stage_declaration=bad))

    def test_owner_verdict_is_not_a_declaration(self):
        verdict = {"id": 530, "user": {"login": OWNER, "type": "User"},
                   "performed_via_github_app": None, "created_at": "2026-11-28T10:11:00Z",
                   "updated_at": "2026-11-28T10:11:00Z",
                   "body": f"CODEX-REVIEW T-003 {HEAD} APPROVED"}
        f = make(comments=make()["comments"] + [verdict])
        self.assertEqual(status(f), ga.READY)


class TaskParameterTests(unittest.TestCase):
    """T-004 criterion 1.6: the task is configuration; one task per run."""

    def test_configured_task_is_accepted(self):
        d = ga.evaluate(make_task(), task_id="T-004")
        self.assertEqual(d.status, ga.READY, d.reasons)

    def test_real_t004_manifest_enforces_its_stages(self):
        later = [{"filename": "orchestrator/stage_scope.py", "status": "added"},
                 {"filename": "orchestrator/provenance.py", "status": "added"}]
        d = ga.evaluate(make_task(files=later), task_id="T-004")
        self.assertEqual(d.status, ga.BLOCKED)
        self.assertIn("outside stages 1..1: orchestrator/provenance.py", d.reasons[0])
        self.assertEqual(status(make_task(stage=2, files=later), task_id="T-004"), ga.READY)

    def test_default_task_is_t003(self):
        d = ga.evaluate(make_task())
        self.assertEqual(d.status, ga.BLOCKED)
        self.assertIn("T-003", d.reasons[0])
        self.assertEqual(status(make(), task_id="T-003"), ga.READY)

    def test_configuration_must_match_the_snapshot(self):
        d = ga.evaluate(make(), task_id="T-004")
        self.assertEqual(d.status, ga.BLOCKED)
        self.assertIn("not the T-004 task", d.reasons[0])

    def test_invalid_task_ids_block(self):
        for task_id in ("T-4", "t-004", "T-0040", "T-004\n", "", None, 4, "pilot/T-004"):
            with self.subTest(task_id=task_id):
                d = ga.evaluate(make(), task_id=task_id)
                self.assertEqual(d.status, ga.BLOCKED)
                self.assertEqual(d.reasons[0], "configured task id is invalid")

    def test_run_once_passes_the_task_id_to_evaluation(self):
        gh = GraphFake(make()["edit_provenance"], repo=REPO)
        gh.routes.update(routes_for(make()))
        with tempfile.TemporaryDirectory() as tmp:
            ledger = ga.ActionLedger(tmp)
            d, actions = ga.run_once(gh, NUMBER, ledger, task_id="T-004")
            self.assertEqual(d.status, ga.BLOCKED)
            self.assertEqual(actions, ())
            d, actions = ga.run_once(gh, NUMBER, ledger, task_id="T-003")
            self.assertEqual(d.status, ga.READY, d.reasons)
            self.assertEqual(len(actions), 1)

    def test_fetched_manifest_without_stages_blocks(self):
        f = make()
        gh = GraphFake(f["edit_provenance"], repo=REPO)
        gh.routes.update(routes_for(f))
        bare = {k: v for k, v in TASK.items() if k != "stages"}
        gh.routes[f"/repos/{REPO}/contents/tasks/T-003.json?ref=main"] = {
            "content": base64.b64encode(json.dumps(bare).encode()).decode()}
        d = ga.evaluate(ga.fetch_facts(gh, NUMBER))
        self.assertEqual(d.status, ga.BLOCKED)
        self.assertIn("no stages", d.reasons[0])


# -- T-004 Stage 2: push provenance (R-1) and ruleset pin (R-2) -------------

class PushProvenanceGateTests(unittest.TestCase):
    """T-004 criteria 2.1 and 2.2 through the adapter."""

    def assertBlockedBy(self, f, prefix, contains=""):
        d = ga.evaluate(f)
        self.assertEqual(d.status, ga.BLOCKED, d.reasons)
        self.assertTrue(d.reasons[0].startswith(prefix), d.reasons)
        self.assertIn(contains, d.reasons[0])
        self.assertEqual(d.actions, ())

    def test_implementer_history_passes(self):
        f = make()
        f["branch_activity"] = [
            {"id": 9003, "activity_type": "push", "ref": "refs/heads/pilot/T-003", "before": PRIOR,
             "after": HEAD, "timestamp": "2026-11-28T10:00:30Z", "actor": dict(IMPL_USER)},
            {"id": 9001, "activity_type": "branch_creation", "ref": "refs/heads/pilot/T-003",
             "before": "0" * 40, "after": PRIOR, "timestamp": "2026-11-28T09:59:00Z",
             "actor": dict(IMPL_USER)}]
        self.assertEqual(status(f), ga.READY)

    def test_push_by_the_reviewer_or_owner_blocks(self):
        for actor in (dict(BOT), {"login": OWNER, "id": 345892891, "type": "User"}):
            with self.subTest(actor=actor["login"]):
                f = make()
                f["branch_activity"][0]["actor"] = actor
                self.assertBlockedBy(f, "push provenance: ", "pinned implementer")

    def test_force_push_or_missing_history_blocks(self):
        f = make()
        f["branch_activity"][0]["activity_type"] = "force_push"
        self.assertBlockedBy(f, "push provenance: ", "force_push")
        self.assertBlockedBy(make(branch_activity=[]), "push provenance: ", "missing")

    def test_history_must_end_at_the_head(self):
        f = make()
        f["branch_activity"][0]["after"] = OTHER
        self.assertBlockedBy(f, "push provenance: ", "not the pull request head")

    def test_push_check_precedes_verdicts_and_waiting(self):
        bad = branch_activity("pilot/T-003", OTHER)
        fix = dict(comments=[state_comment(findings=True)], reviews=[review()])
        self.assertEqual(status(make(**fix)), ga.NEEDS_REVISION)
        self.assertBlockedBy(make(branch_activity=bad, **fix), "push provenance: ")
        f = make(branch_activity=bad)
        f["ci_runs"][0]["status"] = "in_progress"
        self.assertBlockedBy(f, "push provenance: ")

    def test_reviewer_identity_checks_still_come_first(self):
        d = ga.evaluate(make(), implementer=BOT["login"])
        self.assertEqual(d.status, ga.BLOCKED)
        self.assertIn("reviewer identity equals", d.reasons[0])


class RulesetPinGateTests(unittest.TestCase):
    """T-004 criterion 2.4 through the adapter."""

    def assertBlockedByRuleset(self, f, contains):
        d = ga.evaluate(f)
        self.assertEqual(d.status, ga.BLOCKED, d.reasons)
        self.assertTrue(d.reasons[0].startswith("ruleset: "), d.reasons)
        self.assertIn(contains, d.reasons[0])
        self.assertEqual(d.actions, ())

    def test_changed_or_bypassable_ruleset_blocks(self):
        cases = {
            "updated_at": ("updated_at", "2026-12-01T00:00:00.000Z", "changed since"),
            "bypass": ("current_user_can_bypass", "always", "can bypass"),
            "inactive": ("enforcement", "evaluate", "not active"),
            "bypass actors": ("bypass_actors", [{"actor_id": 1}], "bypass actors"),
        }
        for name, (key, value, contains) in cases.items():
            with self.subTest(case=name):
                f = make()
                f["ruleset"][key] = value
                self.assertBlockedByRuleset(f, contains)

    def test_rules_from_another_ruleset_block(self):
        f = make()
        for rule in f["rules"]:
            if rule["type"] == "pull_request":
                rule["ruleset_id"] = 1
        self.assertBlockedByRuleset(f, "pull_request rule for main")

    def test_unreadable_ruleset_blocks(self):
        self.assertBlockedByRuleset(make(ruleset=None), "could not be read")

    def test_ruleset_check_precedes_verdicts(self):
        fix = dict(comments=[state_comment(findings=True)], reviews=[review()])
        f = make(**fix)
        f["ruleset"]["updated_at"] = "2026-12-01T00:00:00.000Z"
        self.assertBlockedByRuleset(f, "changed since")


class Stage2FetchTests(unittest.TestCase):
    def client(self, f):
        gh = GraphFake(f["edit_provenance"], repo=REPO)
        gh.routes.update(routes_for(f))
        return gh

    def test_fetch_reads_activity_and_ruleset_with_get_only(self):
        f = make()
        gh = self.client(f)
        d = ga.evaluate(ga.fetch_facts(gh, NUMBER))
        self.assertEqual(d.status, ga.READY, d.reasons)
        gets = [r[1] for r in gh.requests if r[0] == "GET"]
        self.assertIn(f"/repos/{REPO}/rulesets/27709028", gets)
        self.assertIn(f"/repos/{REPO}/activity?ref=refs%2Fheads%2Fpilot%2FT-003&direction=desc"
                      "&per_page=100", gets)
        self.assertEqual([r for r in gh.requests if r[0] not in ("GET", "POST")], [])

    def test_fetched_changed_ruleset_blocks(self):
        f = make()
        gh = self.client(f)
        gh.routes[f"/repos/{REPO}/rulesets/27709028"] = dict(
            RULESET, updated_at="2026-12-01T00:00:00.000Z")
        d = ga.evaluate(ga.fetch_facts(gh, NUMBER))
        self.assertEqual(d.status, ga.BLOCKED)
        self.assertIn("changed since", d.reasons[0])

    def test_unreadable_activity_or_ruleset_blocks_run_once(self):
        for path in (f"/repos/{REPO}/activity?ref=refs%2Fheads%2Fpilot%2FT-003&direction=desc"
                     "&per_page=100", f"/repos/{REPO}/rulesets/27709028"):
            with self.subTest(path=path):
                f = make()
                gh = self.client(f)
                gh.routes[path] = http_error(403, "Forbidden")
                with tempfile.TemporaryDirectory() as tmp:
                    d, actions = ga.run_once(gh, NUMBER, ga.ActionLedger(tmp))
                self.assertEqual(d.status, ga.BLOCKED)
                self.assertIn("facts could not be read", d.reasons[0])
                self.assertEqual(actions, ())
