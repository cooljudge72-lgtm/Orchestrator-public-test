"""SYNTHETIC tests for the T-004 Stage 1 stage-scope gate (blocker G-1).

All data below is synthetic; no network call is made.
"""

import copy
import json
import os
import unittest

from orchestrator import stage_scope as ss

OWNER = "owner-x"
TASK_ID = "T-009"
STAGES = {"1": ["a/one.py", "tests/test_one.py"],
          "2": ["a/two.py"],
          "3": ["a/three.py", "docs/three.md"]}
TASK = {"task_id": TASK_ID, "allowed_paths": [p for k in ("1", "2", "3") for p in STAGES[k]],
        "stages": STAGES}
T = "2026-11-29T10:00:00Z"


def decl(cid, stage, task=TASK_ID, **change):
    c = {"id": cid, "user": {"login": OWNER, "type": "User"}, "performed_via_github_app": None,
         "created_at": T, "updated_at": T, "body": f"ORCHESTRATOR-STAGE {task} {stage}"}
    c.update(change)
    return c


def record(cid, login=OWNER, typename="User", **change):
    r = {"databaseId": cid, "author": {"__typename": typename, "login": login, "databaseId": 7},
         "lastEditedAt": None, "editor": None,
         "userContentEdits": {"totalCount": 0, "pageInfo": {"hasNextPage": False}, "nodes": []}}
    r.update(change)
    return r


def records_for(comments):
    return [record(c["id"], login=c["user"]["login"]) for c in comments
            if isinstance(c, dict) and isinstance(c.get("user"), dict)]


def files(*names, **renames):
    out = [{"filename": n, "status": "modified"} for n in names]
    out += [{"filename": new, "previous_filename": old, "status": "renamed"}
            for old, new in renames.get("renamed", [])]
    return out


_DEFAULT = object()


def gate(comments, changed, task=_DEFAULT, records=None, task_id=TASK_ID, recheck=_DEFAULT):
    task = copy.deepcopy(TASK) if task is _DEFAULT else task
    records = records_for(comments) if records is None else records
    # Second REST read (revision 2): identical unless a test says otherwise.
    recheck = copy.deepcopy(comments) if recheck is _DEFAULT else recheck
    return ss.stage_scope_problem(task, changed, comments, records, OWNER, task_id,
                                  comments_recheck=recheck)


class PassingTests(unittest.TestCase):
    def test_stage_paths_and_earlier_stage_paths_pass(self):
        self.assertEqual(gate([decl(1, 3)], files("a/three.py", "a/one.py")), (3, ""))
        self.assertEqual(gate([decl(1, 1)], files("tests/test_one.py")), (1, ""))

    def test_other_comments_are_ignored(self):
        noise = [{"id": 5, "user": {"login": "someone", "type": "User"},
                  "body": "ORCHESTRATOR-STAGE T-009 3", "created_at": T, "updated_at": T},
                 {"id": 6, "user": {"login": OWNER, "type": "User"}, "body": "@codex review",
                  "created_at": T, "updated_at": T},
                 {"id": 8, "user": {"login": OWNER, "type": "User"},
                  "body": "Please see ORCHESTRATOR-STAGE T-009 3", "created_at": T,
                  "updated_at": T}]
        self.assertEqual(gate(noise + [decl(7, 2)], files("a/two.py")), (2, ""))

    def test_increasing_declarations_use_the_newest(self):
        self.assertEqual(gate([decl(1, 1), decl(2, 1), decl(3, 3)], files("a/three.py")), (3, ""))

    def test_trailing_whitespace_is_allowed(self):
        self.assertEqual(gate([decl(1, 2, body="ORCHESTRATOR-STAGE T-009 2\n\n")],
                              files("a/two.py")), (2, ""))


class DeclarationTests(unittest.TestCase):
    def blocked(self, comments, changed=None, records=None, contains=""):
        stage, problem = gate(comments, changed or files("a/three.py"), records=records)
        self.assertIsNone(stage)
        self.assertTrue(problem)
        self.assertIn(contains, problem)

    def test_missing_declaration_blocks(self):
        self.blocked([], contains="no owner stage declaration")

    def test_non_owner_declaration_does_not_count(self):
        other = decl(1, 3, user={"login": "implementer", "type": "User"})
        self.blocked([other], contains="no owner stage declaration")

    def test_malformed_declarations_block(self):
        for body in ("ORCHESTRATOR-STAGE T-009 03", "ORCHESTRATOR-STAGE T-009 0",
                     "ORCHESTRATOR-STAGE  T-009 3", "ORCHESTRATOR-STAGE T-009 3 please",
                     "ORCHESTRATOR-STAGE T-009 3\nextra line", "ORCHESTRATOR-STAGE T-9 3",
                     "ORCHESTRATOR-STAGE T-009", "ORCHESTRATOR-STAGET-009 3",
                     "ORCHESTRATOR-STAGE t-009 3", "ORCHESTRATOR-STAGE T-009 3.0"):
            with self.subTest(body=body):
                self.blocked([decl(1, 3, body=body)], contains="malformed")

    def test_wrong_task_and_unknown_stage_block(self):
        self.blocked([decl(1, 3, task="T-008")], contains="another task")
        self.blocked([decl(1, 4)], contains="unknown stage")

    def test_app_posted_declarations_block(self):
        self.blocked([decl(1, 3, performed_via_github_app={"id": 1, "slug": "claude"})],
                     contains="not posted directly")
        missing = decl(1, 3)
        del missing["performed_via_github_app"]
        self.blocked([missing], contains="not posted directly")

    def test_non_user_owner_account_blocks(self):
        self.blocked([decl(1, 3, user={"login": OWNER, "type": "Bot"})], contains="user account")

    def test_rest_edited_or_bad_times_block(self):
        for change in ({"updated_at": "2026-11-29T10:05:00Z"}, {"created_at": None},
                       {"created_at": "yesterday", "updated_at": "yesterday"}):
            with self.subTest(change=change):
                self.blocked([decl(1, 3, **change)], contains="edited or has no valid times")

    def test_graphql_edit_history_blocks(self):
        edits = {"totalCount": 1, "pageInfo": {"hasNextPage": False},
                 "nodes": [{"editor": {"__typename": "User", "login": OWNER}}]}
        cases = {
            "last edited": record(1, lastEditedAt="2026-11-29T10:05:00Z"),
            "editor": record(1, editor={"__typename": "User", "login": OWNER}),
            "edit history": record(1, userContentEdits=edits),
            "history next page": record(1, userContentEdits={
                "totalCount": 0, "pageInfo": {"hasNextPage": True}, "nodes": []}),
            "history count": record(1, userContentEdits={
                "totalCount": 2, "pageInfo": {"hasNextPage": False}, "nodes": []}),
            "history missing": record(1, userContentEdits=None),
        }
        for name, rec in cases.items():
            with self.subTest(case=name):
                self.blocked([decl(1, 3)], records=[rec], contains="edit history")

    def test_missing_or_mismatched_provenance_record_blocks(self):
        cases = {
            "missing": [],
            "duplicate": [record(1), record(1)],
            "other author": [record(1, login="implementer")],
            "bot author": [record(1, typename="Bot")],
        }
        for name, recs in cases.items():
            with self.subTest(case=name):
                self.blocked([decl(1, 3)], records=recs, contains="provenance record")

    def test_invalid_older_declaration_blocks(self):
        self.blocked([decl(1, 3, updated_at="2026-11-29T11:00:00Z"), decl(2, 3)],
                     contains="declaration 1")
        self.blocked([decl(1, 3, body="ORCHESTRATOR-STAGE T-009 3 (draft)"), decl(2, 3)],
                     contains="declaration 1")

    def test_decreasing_declarations_block(self):
        self.blocked([decl(1, 3), decl(2, 1)], changed=files("a/one.py"), contains="lowers")
        self.blocked([decl(1, 2), decl(2, 3), decl(3, 2)], changed=files("a/two.py"),
                     contains="lowers")

    def test_order_is_by_comment_id_not_list_position(self):
        # Listed out of order: ids 2 (stage 1) then 1 (stage 3) means 3 -> 1: lowers.
        self.blocked([decl(2, 1), decl(1, 3)], changed=files("a/one.py"), contains="lowers")
        self.assertEqual(gate([decl(2, 3), decl(1, 1)], files("a/three.py")), (3, ""))

    def test_deleting_declarations_only_tightens_or_blocks(self):
        full = [decl(1, 1), decl(2, 2), decl(3, 3)]
        three = files("a/three.py")
        self.assertEqual(gate(full, three), (3, ""))
        # Newest removed: the effective stage drops to 2 and the stage-3 path blocks.
        stage, problem = gate(full[:2], three)
        self.assertIsNone(stage)
        self.assertIn("outside stages 1..2", problem)
        # Middle removed: unchanged.
        self.assertEqual(gate([full[0], full[2]], three), (3, ""))
        # All removed: blocked.
        self.assertIsNone(gate([], three)[0])

    def test_duplicate_or_invalid_ids_block(self):
        self.blocked([decl(1, 3), decl(1, 3)], records=[record(1)], contains="duplicate ids")
        self.blocked([decl("1", 3)], contains="no valid id")
        self.blocked([decl(True, 3)], contains="no valid id")

    def test_malformed_inputs_block(self):
        for comments, records in (("x", []), ([1], []), ([decl(1, 3)], "x"), ([decl(1, 3)], [1])):
            with self.subTest(comments=comments, records=records):
                self.assertIsNone(gate(comments, files("a/three.py"), records=records)[0])


class FreshnessTests(unittest.TestCase):
    """PR #19 review: owner comments must be current in both reads before
    declarations are picked out."""

    def setUp(self):
        self.ordinary = {"id": 6, "user": {"login": OWNER, "type": "User"},
                         "performed_via_github_app": None, "body": "@codex review",
                         "created_at": T, "updated_at": T}
        self.comments = [self.ordinary, decl(7, 3)]

    def test_consistent_reads_pass(self):
        self.assertEqual(gate(self.comments, files("a/three.py")), (3, ""))

    def test_ordinary_comment_edited_between_reads_blocks(self):
        # REST still shows "@codex review"; GraphQL already shows a newer edit
        # (for example into "ORCHESTRATOR-STAGE T-009 1").
        recs = records_for(self.comments)
        recs[0]["lastEditedAt"] = "2026-11-29T10:05:00Z"
        stage, problem = gate(self.comments, files("a/three.py"), records=recs)
        self.assertIsNone(stage)
        self.assertEqual(problem, "owner comment 6 has an edit history newer than the REST read")

    def test_edit_already_in_the_rest_version_passes(self):
        edited = dict(self.ordinary, updated_at="2026-11-29T10:05:00Z")
        recs = records_for([edited, decl(7, 3)])
        recs[0]["lastEditedAt"] = "2026-11-29T10:05:00Z"
        self.assertEqual(gate([edited, decl(7, 3)], files("a/three.py"), records=recs), (3, ""))

    def test_owner_comment_only_in_graphql_blocks(self):
        recs = records_for(self.comments) + [record(9)]
        stage, problem = gate(self.comments, files("a/three.py"), records=recs)
        self.assertIsNone(stage)
        self.assertEqual(problem, "owner comments differ between the REST and GraphQL reads")

    def test_owner_comment_missing_from_graphql_blocks(self):
        recs = records_for(self.comments)[1:]
        stage, problem = gate(self.comments, files("a/three.py"), records=recs)
        self.assertIsNone(stage)
        self.assertEqual(problem, "owner comment 6 has no matching provenance record")

    def test_invalid_edit_times_block(self):
        for last, updated in (("soon", T), (5, T), ("2026-11-29T10:05:00Z", None),
                              ("2026-11-29T10:05:00Z", "later")):
            with self.subTest(last=last, updated=updated):
                ordinary = dict(self.ordinary, updated_at=updated)
                recs = records_for([ordinary, decl(7, 3)])
                recs[0]["lastEditedAt"] = last
                self.assertIsNone(gate([ordinary, decl(7, 3)], files("a/three.py"),
                                       records=recs)[0])

    def test_other_users_comments_are_not_part_of_this_check(self):
        other = {"id": 8, "user": {"login": "someone", "type": "User"}, "body": "hi",
                 "created_at": T, "updated_at": T}
        recs = records_for(self.comments)   # no record for the other user's comment
        self.assertEqual(gate(self.comments + [other], files("a/three.py"), records=recs),
                         (3, ""))


class TimestampBoundaryTests(unittest.TestCase):
    """PR #19 review 2: GitHub times have one-second resolution, so an edit in
    the same second as the REST read shows an equal, not a later, time."""

    S0, S1, S2 = "2026-11-29T10:00:00Z", "2026-11-29T10:00:01Z", "2026-11-29T10:00:02Z"
    ONE_EDIT = {"totalCount": 1, "pageInfo": {"hasNextPage": False},
                "nodes": [{"editor": {"__typename": "User", "login": OWNER}}]}

    def ordinary(self, updated=None):
        return {"id": 6, "user": {"login": OWNER, "type": "User"},
                "performed_via_github_app": None, "body": "@codex review",
                "created_at": self.S0, "updated_at": updated or self.S0}

    def run_gate(self, comment, last=None, editor=None, edits=None, recheck=_DEFAULT):
        comments = [comment, decl(7, 3)]
        recs = records_for(comments)
        recs[0]["lastEditedAt"], recs[0]["editor"] = last, editor
        if edits is not None:
            recs[0]["userContentEdits"] = edits
        return gate(comments, files("a/three.py"), records=recs, recheck=recheck)

    def assertBlocked(self, result, contains):
        self.assertIsNone(result[0])
        self.assertIn(contains, result[1])

    def test_unedited_in_rest_with_equal_time_edit_blocks(self):
        # The Codex example: lastEditedAt equals the REST time, one edit recorded.
        result = self.run_gate(self.ordinary(), last=self.S0, editor={"login": OWNER},
                               edits=self.ONE_EDIT)
        self.assertBlocked(result, "owner comment 6 has an edit history the REST read does not show")

    def test_unedited_in_rest_with_any_edit_evidence_blocks(self):
        cases = {
            "equal time only": dict(last=self.S0),
            "editor only": dict(editor={"login": OWNER}),
            "history only": dict(edits=self.ONE_EDIT),
            "incomplete history": dict(edits={"totalCount": 0, "pageInfo": {"hasNextPage": True},
                                              "nodes": []}),
            "earlier time": dict(last="2026-11-29T09:59:59Z"),
        }
        for name, kw in cases.items():
            with self.subTest(case=name):
                self.assertBlocked(self.run_gate(self.ordinary(), **kw), "edit history")

    def test_edited_in_rest_boundaries(self):
        edited = self.ordinary(updated=self.S1)
        # Edit one second before or equal to the REST time is the version REST read.
        for last in (self.S0, self.S1):
            with self.subTest(last=last):
                self.assertEqual(self.run_gate(edited, last=last, editor={"login": OWNER},
                                               edits=self.ONE_EDIT), (3, ""))
        # One second later is newer than the REST read.
        self.assertBlocked(self.run_gate(edited, last=self.S2, editor={"login": OWNER},
                                         edits=self.ONE_EDIT), "newer than the REST read")

    def test_same_second_edit_of_an_edited_comment_is_caught_by_the_second_read(self):
        edited = self.ordinary(updated=self.S1)
        later = dict(edited, body="ORCHESTRATOR-STAGE T-009 1")   # same second, new text
        result = self.run_gate(edited, last=self.S1, editor={"login": OWNER}, edits=self.ONE_EDIT,
                               recheck=[later, decl(7, 3)])
        self.assertBlocked(result, "changed between the two REST reads")

    def test_second_read_differences_block(self):
        base = [self.ordinary(), decl(7, 3)]
        cases = {
            "updated time": [dict(base[0], updated_at=self.S1), base[1]],
            "author type": [dict(base[0], user={"login": OWNER, "type": "Bot"}), base[1]],
            "app": [dict(base[0], performed_via_github_app={"id": 1}), base[1]],
            "app key removed": [{k: v for k, v in base[0].items()
                                 if k != "performed_via_github_app"}, base[1]],
            "comment only in second read": base + [decl(9, 3)],
            "comment missing from second read": base[1:],
        }
        for name, recheck in cases.items():
            with self.subTest(case=name):
                self.assertBlocked(gate(base, files("a/three.py"), recheck=recheck),
                                   "changed between the two REST reads")

    def test_malformed_second_read_blocks(self):
        base = [self.ordinary(), decl(7, 3)]
        for recheck in (None, "x", [1], [decl(7, 3), decl(7, 3)], [decl("7", 3)]):
            with self.subTest(recheck=recheck):
                self.assertIsNone(gate(base, files("a/three.py"), recheck=recheck)[0])

    def test_other_users_comments_may_change_between_reads(self):
        other = {"id": 8, "user": {"login": "someone", "type": "User"}, "body": "hi",
                 "created_at": self.S0, "updated_at": self.S0}
        base = [self.ordinary(), decl(7, 3), other]
        recheck = [self.ordinary(), decl(7, 3), dict(other, body="edited", updated_at=self.S1)]
        recs = records_for(base[:2])
        self.assertEqual(gate(base, files("a/three.py"), records=recs, recheck=recheck), (3, ""))


class ManifestTests(unittest.TestCase):
    def blocked(self, task, contains):
        stage, problem = gate([decl(1, 1)], files("a/one.py"), task=task)
        self.assertIsNone(stage)
        self.assertIn(contains, problem)

    def test_every_manifest_defect_blocks(self):
        def t(**change):
            task = copy.deepcopy(TASK)
            task.update(change)
            return task
        allowed = TASK["allowed_paths"]
        cases = [
            ("missing", None, "missing"),
            ("not a dict", [], "missing"),
            (None, t(allowed_paths=None), "allowed_paths"),
            (None, t(allowed_paths=[]), "allowed_paths"),
            (None, t(allowed_paths=allowed + [allowed[0]]), "allowed_paths"),
            (None, t(allowed_paths=allowed[:-1] + [7]), "allowed_paths"),
            (None, t(stages=None), "no stages"),
            (None, t(stages={}), "no stages"),
            (None, t(stages={"1": STAGES["1"], "3": STAGES["2"] + STAGES["3"]}), "1..k"),
            (None, t(stages={"0": STAGES["1"], "1": STAGES["2"], "2": STAGES["3"]}), "1..k"),
            (None, t(stages={"01": STAGES["1"], "2": STAGES["2"], "3": STAGES["3"]}), "1..k"),
            (None, t(stages=dict(STAGES, **{"2": []})), "stage 2 is malformed"),
            (None, t(stages=dict(STAGES, **{"2": "a/two.py"})), "stage 2 is malformed"),
            (None, t(stages=dict(STAGES, **{"2": ["a/two.py", "a/two.py"]})), "malformed"),
            (None, t(stages=dict(STAGES, **{"2": ["a/two.py", 3]})), "malformed"),
            (None, t(stages=dict(STAGES, **{"2": ["a/two.py", "a/one.py"]})), "overlap"),
            (None, t(stages=dict(STAGES, **{"3": ["a/three.py"]})), "exactly allowed_paths"),
            (None, t(stages=dict(STAGES, **{"3": STAGES["3"] + ["extra.py"]})),
             "exactly allowed_paths"),
        ]
        for name, task, contains in cases:
            with self.subTest(case=name or contains):
                self.blocked(task, contains)


class RealManifestTests(unittest.TestCase):
    def test_merged_task_manifests_are_valid(self):
        root = os.path.join(os.path.dirname(__file__), "..", "tasks")
        for name, count in (("T-003.json", 3), ("T-004.json", 4)):
            with self.subTest(manifest=name):
                with open(os.path.join(root, name), encoding="utf-8") as fh:
                    stages, problem = ss.manifest_stages(json.load(fh))
                self.assertEqual(problem, "")
                self.assertEqual(sorted(stages), list(range(1, count + 1)))


class PathRuleTests(unittest.TestCase):
    def test_path_of_a_later_stage_blocks(self):
        stage, problem = gate([decl(1, 2)], files("a/two.py", "a/three.py"))
        self.assertIsNone(stage)
        self.assertEqual(problem, "path outside stages 1..2: a/three.py")

    def test_path_outside_the_manifest_blocks(self):
        self.assertIn("unlisted.py", gate([decl(1, 3)], files("a/three.py", "unlisted.py"))[1])

    def test_rename_source_must_be_permitted(self):
        stage, problem = gate([decl(1, 2)], files(renamed=[("a/three.py", "a/two.py")]))
        self.assertIsNone(stage)
        self.assertIn("a/three.py", problem)
        self.assertEqual(gate([decl(1, 2)], files(renamed=[("a/one.py", "a/two.py")])), (2, ""))

    def test_a_path_of_the_declared_stage_is_required(self):
        stage, problem = gate([decl(1, 3)], files("a/one.py", "a/two.py"))
        self.assertIsNone(stage)
        self.assertEqual(problem, "no changed path belongs to stage 3")

    def test_first_offending_path_is_named(self):
        problem = gate([decl(1, 1)], files("a/one.py", "a/two.py", "a/three.py"))[1]
        self.assertEqual(problem, "path outside stages 1..1: a/two.py")

    def test_malformed_file_lists_block(self):
        for changed in (None, [], ["a/one.py"], [{"filename": ""}], [{"status": "added"}],
                        [{"filename": "a/two.py", "previous_filename": None}]):
            with self.subTest(changed=changed):
                stage, problem = gate([decl(1, 2)], changed)
                self.assertIsNone(stage)
                self.assertIn("malformed", problem)


if __name__ == "__main__":
    unittest.main()
