"""SYNTHETIC tests for T-004 Stage 2: push provenance (R-1) and ruleset pin (R-2).

All data below is synthetic; no network call is made.
"""

import copy
import unittest

from orchestrator import provenance as pv

BRANCH = "pilot/T-009"
REF = f"refs/heads/{BRANCH}"
A, B, C, D = "a" * 40, "b" * 40, "c" * 40, "d" * 40
ZERO = "0" * 40
IMPL = {"login": pv.IMPLEMENTER_LOGIN, "id": pv.IMPLEMENTER_ID, "type": "User"}


def rec(rid, kind, before, after, ts, actor=None, ref=REF):
    return {"id": rid, "activity_type": kind, "ref": ref, "before": before, "after": after,
            "timestamp": ts, "actor": dict(actor or IMPL)}


def history():
    """Newest first: created at A, pushed B, then C (e.g. a fast-forward merge)."""
    return [rec(3, "push", B, C, "2026-11-29T12:00:00Z"),
            rec(2, "push", A, B, "2026-11-29T11:00:00Z"),
            rec(1, "branch_creation", ZERO, A, "2026-11-29T10:00:00Z")]


def check(activity, head=C):
    return pv.push_problem(activity, BRANCH, head)


class PushProvenanceTests(unittest.TestCase):
    def assertBlocked(self, activity, contains, head=C):
        problem = check(activity, head)
        self.assertTrue(problem)
        self.assertIn(contains, problem)

    def test_implementer_only_history_passes(self):
        self.assertEqual(check(history()), "")
        self.assertEqual(check([rec(1, "branch_creation", ZERO, A, "2026-11-29T10:00:00Z")], A), "")

    def test_equal_timestamps_are_allowed(self):
        h = history()
        h[0]["timestamp"] = h[1]["timestamp"]
        self.assertEqual(check(h), "")

    def test_push_by_anyone_else_blocks(self):
        others = {
            "reviewer bot": {"login": "chatgpt-codex-connector[bot]", "id": 199175422, "type": "Bot"},
            "owner": {"login": "owner-x", "id": 7, "type": "User"},
            "other user": {"login": "someone", "id": 8, "type": "User"},
            "login only matches": {"login": pv.IMPLEMENTER_LOGIN, "id": 9, "type": "User"},
            "id only matches": {"login": "renamed", "id": pv.IMPLEMENTER_ID, "type": "User"},
            "bot type": dict(IMPL, type="Bot"),
            "string id": dict(IMPL, id=str(pv.IMPLEMENTER_ID)),
            "no actor": None,
        }
        for name, actor in others.items():
            for index in range(3):
                with self.subTest(actor=name, record=index):
                    h = history()
                    h[index]["actor"] = actor
                    self.assertBlocked(h, "not made by the pinned implementer")

    def test_force_push_and_deletion_block(self):
        for kind in ("force_push", "branch_deletion"):
            with self.subTest(kind=kind):
                h = history()
                h[0]["activity_type"] = kind
                self.assertBlocked(h, kind)

    def test_deleted_and_recreated_branch_blocks(self):
        h = [rec(5, "branch_creation", ZERO, D, "2026-11-29T14:00:00Z"),
             rec(4, "branch_deletion", C, ZERO, "2026-11-29T13:00:00Z")] + history()
        self.assertBlocked(h, "branch_deletion", head=D)

    def test_unexpected_record_types_block(self):
        for kind in ("pr_merge", "merge_queue_merge", "unknown", None):
            with self.subTest(kind=kind):
                h = history()
                h[1]["activity_type"] = kind
                self.assertBlocked(h, "unexpected")

    def test_incomplete_history_blocks(self):
        # Truncated: the creation record is missing.
        self.assertBlocked(history()[:2], "no single, oldest branch creation")
        # A middle record is missing: the chain breaks.
        h = history()
        del h[1]
        self.assertBlocked(h, "broken before/after chain")

    def test_creation_must_be_single_oldest_and_from_zero(self):
        h = history()
        h[1]["activity_type"] = "branch_creation"
        self.assertBlocked(h, "single, oldest branch creation")
        h = history()
        h[2]["before"] = D
        self.assertBlocked(h, "branch creation record is malformed")
        h = list(reversed(history()))                    # creation first: wrong order
        self.assertTrue(check(h))

    def test_out_of_order_history_blocks(self):
        h = history()
        h[0]["timestamp"] = "2026-11-29T10:30:00Z"
        self.assertBlocked(h, "not in order")

    def test_newest_push_must_be_the_head(self):
        self.assertBlocked(history(), "not the pull request head", head=D)
        self.assertBlocked(history(), "not the pull request head", head=B)

    def test_malformed_records_block(self):
        cases = {
            "other ref": ("ref", "refs/heads/main", "another ref"),
            "string id": ("id", "3", "ids"),
            "bad time": ("timestamp", "yesterday", "times"),
            "missing time": ("timestamp", None, "times"),
            "short after": ("after", "abc", "commits"),
            "upper before": ("before", B.upper(), "commits"),
        }
        for name, (key, value, contains) in cases.items():
            with self.subTest(case=name):
                h = history()
                h[0][key] = value
                self.assertBlocked(h, contains)
        h = history()
        h[1]["id"] = h[0]["id"]
        self.assertBlocked(h, "duplicate ids")

    def test_missing_or_malformed_history_blocks(self):
        for activity in (None, [], "x", [1], [None]):
            with self.subTest(activity=activity):
                self.assertTrue(check(activity))

    def test_activity_path_is_encoded_and_newest_first(self):
        self.assertEqual(pv.activity_path("o/r", "pilot/T-004"),
                         "/repos/o/r/activity?ref=refs%2Fheads%2Fpilot%2FT-004&direction=desc")


RULESET = {"id": pv.RULESET_ID, "name": "Protect main", "target": "branch",
           "enforcement": "active", "updated_at": pv.RULESET_UPDATED_AT,
           "current_user_can_bypass": "never"}
RULES = [{"type": "deletion", "ruleset_id": pv.RULESET_ID},
         {"type": "non_fast_forward", "ruleset_id": pv.RULESET_ID},
         {"type": "pull_request", "ruleset_id": pv.RULESET_ID},
         {"type": "required_status_checks", "ruleset_id": pv.RULESET_ID}]


class RulesetPinTests(unittest.TestCase):
    def assertBlocked(self, ruleset, rules, contains):
        problem = pv.ruleset_problem(ruleset, rules)
        self.assertTrue(problem)
        self.assertIn(contains, problem)

    def test_pinned_values_are_the_verified_ones(self):
        self.assertEqual(pv.RULESET_ID, 27709028)
        self.assertEqual(pv.RULESET_UPDATED_AT, "2026-11-20T21:39:01.188Z")
        self.assertEqual((pv.IMPLEMENTER_LOGIN, pv.IMPLEMENTER_ID), ("forclaudeacc-maker", 359213492))

    def test_unchanged_ruleset_passes(self):
        self.assertEqual(pv.ruleset_problem(copy.deepcopy(RULESET), copy.deepcopy(RULES)), "")
        visible = dict(RULESET, bypass_actors=[])
        self.assertEqual(pv.ruleset_problem(visible, copy.deepcopy(RULES)), "")

    def test_every_ruleset_field_mismatch_or_omission_blocks(self):
        cases = [
            ("id", 1, "id does not match"), ("id", str(pv.RULESET_ID), "id does not match"),
            ("id", None, "id does not match"),
            ("enforcement", "evaluate", "not active"), ("enforcement", "disabled", "not active"),
            ("enforcement", None, "not active"),
            ("updated_at", "2026-11-20T21:39:01.189Z", "changed since"),
            ("updated_at", "2026-11-20T21:39:01Z", "changed since"),
            ("updated_at", None, "changed since"),
            ("current_user_can_bypass", "always", "can bypass"),
            ("current_user_can_bypass", "pull_requests_only", "can bypass"),
            ("current_user_can_bypass", None, "can bypass"),
            ("bypass_actors", [{"actor_id": 5, "actor_type": "RepositoryRole"}], "bypass actors"),
            ("bypass_actors", None, "bypass actors"),
        ]
        for key, value, contains in cases:
            with self.subTest(key=key, value=value):
                ruleset = copy.deepcopy(RULESET)
                if value is None and key != "bypass_actors":
                    ruleset.pop(key, None)
                else:
                    ruleset[key] = value
                self.assertBlocked(ruleset, copy.deepcopy(RULES), contains)

    def test_ruleset_unreadable_blocks(self):
        for ruleset in (None, [], "x"):
            with self.subTest(ruleset=ruleset):
                self.assertBlocked(ruleset, copy.deepcopy(RULES), "could not be read")

    def test_rules_must_come_from_the_pinned_ruleset(self):
        def rules(change):
            r = copy.deepcopy(RULES)
            change(r)
            return r
        cases = {
            "no pull_request rule": (lambda r: r.pop(2), "no pull_request rule"),
            "no status check rule": (lambda r: r.pop(3), "no required_status_checks rule"),
            "pull_request from another ruleset": (
                lambda r: r[2].update(ruleset_id=1), "does not come from the pinned ruleset"),
            "extra status check rule from another ruleset": (
                lambda r: r.append({"type": "required_status_checks", "ruleset_id": 2}),
                "does not come from the pinned ruleset"),
            "missing ruleset id": (lambda r: r[3].pop("ruleset_id"),
                                   "does not come from the pinned ruleset"),
            "string ruleset id": (lambda r: r[2].update(ruleset_id=str(pv.RULESET_ID)),
                                  "does not come from the pinned ruleset"),
        }
        for name, (change, contains) in cases.items():
            with self.subTest(case=name):
                self.assertBlocked(copy.deepcopy(RULESET), rules(change), contains)
        for bad in (None, "x", [1]):
            with self.subTest(rules=bad):
                self.assertBlocked(copy.deepcopy(RULESET), bad, "malformed")

    def test_other_rules_from_other_rulesets_are_allowed(self):
        extra = copy.deepcopy(RULES) + [{"type": "creation", "ruleset_id": 99}]
        self.assertEqual(pv.ruleset_problem(copy.deepcopy(RULESET), extra), "")


class HonestDocumentationTests(unittest.TestCase):
    def test_module_does_not_claim_the_reviewer_cannot_push(self):
        doc = pv.__doc__
        self.assertIn("write\naccess must be assumed", doc)
        self.assertNotIn("reviewer cannot push", doc.lower())
        self.assertIn("cannot prove the owner's check", doc)


if __name__ == "__main__":
    unittest.main()
