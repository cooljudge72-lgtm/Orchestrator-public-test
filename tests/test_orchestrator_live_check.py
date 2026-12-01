"""SYNTHETIC tests for the T-004 Stage 3 read-only live-check runner.

All GitHub data below is synthetic; no network call is made.
"""

import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from orchestrator import github_adapter as ga
from orchestrator import live_check as lc
from tests import test_orchestrator_github as base

TOKEN = "synthetic-token-1234567890"


def client(f=None):
    f = f or base.make()
    gh = base.GraphFake(f["edit_provenance"], repo=base.REPO)
    gh.routes.update(base.routes_for(f))
    return gh


def run(env, gh=None):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = lc.main(env, client=gh)
    return code, out.getvalue()


def env(**over):
    e = {"GITHUB_TOKEN": TOKEN, "PR_NUMBER": str(base.NUMBER), "TASK_ID": "T-003"}
    e.update(over)
    return {k: v for k, v in e.items() if v is not None}


class InputValidationTests(unittest.TestCase):
    def test_valid_inputs(self):
        for pr in ("1", "20", "999999"):
            self.assertEqual(lc.validate({"PR_NUMBER": pr, "TASK_ID": "T-004"}), (int(pr), "T-004", ""))

    def test_invalid_inputs_are_refused_without_reading(self):
        cases = [dict(PR_NUMBER=v) for v in ("0", "01", "1000000", "-1", "abc", "", " 20", "20 ",
                                             "2\n0", "２０", None)]
        cases += [dict(TASK_ID=v) for v in ("T-4", "t-004", "T-0040", "T-004\n", "", "pilot/T-004",
                                            "T-00a", None)]
        for change in cases:
            with self.subTest(change=change):
                gh = client()
                code, out = run(env(**change), gh)
                self.assertEqual(code, 2)
                self.assertIn("LIVE CHECK REFUSED", out)
                self.assertEqual(gh.requests, [])

    def test_missing_token_is_refused(self):
        for token in (None, ""):
            with self.subTest(token=token):
                with mock.patch.object(lc, "GitHub") as factory:
                    code, out = run(env(GITHUB_TOKEN=token))
                self.assertEqual(code, 2)
                self.assertIn("GITHUB_TOKEN is not set", out)
                factory.assert_not_called()


class ReportTests(unittest.TestCase):
    def test_ready_decision_is_reported_with_would_request_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            summary = Path(tmp) / "summary.md"
            code, out = run(env(GITHUB_STEP_SUMMARY=str(summary)), client())
            self.assertEqual(code, 0)
            self.assertIn("## Orchestrator live check: `READY_FOR_OWNER`", out)
            self.assertIn(f"| head | `{base.HEAD}` |", out)
            self.assertIn("| would request | `NOTIFY_OWNER_READY ", out)
            self.assertIn("Live activation remains BLOCKED.", out)
            self.assertEqual(summary.read_text(), out.rstrip("\n") + "\n")

    def test_summary_is_appended_not_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            summary = Path(tmp) / "summary.md"
            summary.write_text("earlier step\n")
            run(env(GITHUB_STEP_SUMMARY=str(summary)), client())
            self.assertTrue(summary.read_text().startswith("earlier step\n## Orchestrator live check"))

    def test_blocked_decision_is_reported_with_exit_zero(self):
        code, out = run(env(TASK_ID="T-004"), client())
        self.assertEqual(code, 0)
        self.assertIn("`BLOCKED`", out)
        self.assertIn("not the T-004 task", out)
        self.assertIn("| would request | none |", out)

    def test_unwritable_summary_fails_without_details(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run(env(GITHUB_STEP_SUMMARY=tmp), client())   # a directory
        self.assertEqual(code, 1)
        self.assertIn("summary could not be written: IsADirectoryError", out)

    def test_report_text_cannot_break_the_summary(self):
        d = ga.Decision(ga.BLOCKED, ("a `quoted`\nline",), "a" * 40)
        text = lc.render(d, 7, "T-009")
        self.assertIn("- a 'quoted' line", text)
        self.assertEqual(text.count("`"), 2 * 4)


class MarkupEscapingTests(unittest.TestCase):
    """PR #21 review: reasons can carry repository data (a changed file name
    in a file-scope rejection) and must render as literal text."""

    def report_for_file(self, name):
        f = base.make(files=[{"filename": "orchestrator/github_adapter.py", "status": "added"},
                             {"filename": name, "status": "added"}])
        with tempfile.TemporaryDirectory() as tmp:
            summary = Path(tmp) / "summary.md"
            code, out = run(env(GITHUB_STEP_SUMMARY=str(summary)), client(f))
            written = summary.read_text()
        self.assertEqual(code, 0)
        self.assertEqual(written, out.rstrip("\n") + "\n")
        self.assertIn("`BLOCKED`", out)
        return out

    def test_html_comment_in_a_rejected_file_name_is_escaped(self):
        out = self.report_for_file("<!--")
        self.assertIn("- file outside the task's allowed paths: &lt;\\!--", out)
        self.assertNotIn("<!--", out)
        self.assertIn("| would request | none |", out)          # details still visible

    def test_link_tag_and_table_markup_in_a_rejected_file_name_is_escaped(self):
        out = self.report_for_file("[x](http://e) <b>|*y*_z_#")
        self.assertIn("\\[x\\](http://e) &lt;b&gt;\\|\\*y\\*\\_z\\_\\#", out)
        for raw in ("[x](", "<b>", ">|", "*y*", "_z_"):
            self.assertNotIn(raw, out)

    def test_no_reason_line_carries_active_markup(self):
        hostile = ("<!-- hide", "<script>x</script>", "[l](http://e)", "![i](http://e/i.png)",
                   "*e* _e_ ~~s~~", "# heading", "a | b", "&amp; &lt;", "back\\slash")
        text = lc.render(ga.Decision(ga.BLOCKED, hostile, "a" * 40), 7, "T-009")
        reasons = [line[2:] for line in text.splitlines() if line.startswith("- ")]
        self.assertEqual(len(reasons), len(hostile))
        import re
        for line in reasons:
            with self.subTest(line=line):
                self.assertNotRegex(line, r"[<>]")
                self.assertNotRegex(line, r"(?<!\\)[\[\]*_~|!#`]")
                self.assertNotRegex(line, r"&(?!amp;|lt;|gt;)")


class FailClosedAndSecretTests(unittest.TestCase):
    def test_read_errors_block_and_never_print_the_token(self):
        class Failing:
            requests = []

            def request(self, method, path, body=None):
                raise RuntimeError(f"boom with Authorization: Bearer {TOKEN} at {path}")
        with tempfile.TemporaryDirectory() as tmp:
            summary = Path(tmp) / "summary.md"
            code, out = run(env(GITHUB_STEP_SUMMARY=str(summary)), Failing())
            written = summary.read_text()
        self.assertEqual(code, 0)
        self.assertIn("`BLOCKED`", out)
        self.assertIn("facts could not be read: RuntimeError", out)
        for text in (out, written):
            self.assertNotIn(TOKEN, text)
            self.assertNotIn("Bearer", text)

    def test_http_errors_block(self):
        f = base.make()
        gh = client(f)
        gh.routes[f"/repos/{base.REPO}/rulesets/27709028"] = base.http_error(403, "Forbidden")
        code, out = run(env(), gh)
        self.assertEqual(code, 0)
        self.assertIn("facts could not be read: HTTPError", out)


class ReadOnlyTests(unittest.TestCase):
    def test_only_get_and_the_fixed_query_are_sent(self):
        gh = client()
        self.assertEqual(run(env(), gh)[0], 0)
        others = [r for r in gh.requests if r[0] != "GET"]
        self.assertEqual(others, [("POST", "/graphql", {
            "query": ga.EDIT_PROVENANCE_QUERY,
            "variables": {"owner": "cooljudge72-lgtm", "name": "Orchestrator-public-test",
                          "number": base.NUMBER}})])

    def test_client_is_wrapped_in_the_read_only_guard(self):
        seen = []
        real = ga.ReadOnlyGitHub

        def spy(inner):
            seen.append(inner)
            return real(inner)
        with mock.patch.object(lc, "GitHub", return_value="raw-client") as factory, \
                mock.patch.object(lc.ga, "ReadOnlyGitHub", side_effect=spy), \
                mock.patch.object(lc.ga, "fetch_facts", side_effect=RuntimeError("stop")):
            code, out = run(env(), None)
        factory.assert_called_once_with(TOKEN)
        self.assertEqual(seen, ["raw-client"])
        self.assertIn("facts could not be read: RuntimeError", out)

    def test_a_write_attempt_is_refused_by_the_guard(self):
        guard = ga.ReadOnlyGitHub(client())
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            with self.subTest(method=method):
                with self.assertRaises(ga.ReadOnlyViolation):
                    guard.request(method, f"/repos/{base.REPO}/issues/{base.NUMBER}/comments")

    def test_runner_has_no_ledger_or_delivery(self):
        src = Path(lc.__file__).read_text()
        for name in ("ActionLedger", "run_once", "acknowledge", "persist_pending", "urlopen",
                     "requests.", "subprocess"):
            self.assertNotIn(name, src, name)

    def test_module_entry_point(self):
        src = Path(lc.__file__).read_text()
        self.assertIn('if __name__ == "__main__":\n    sys.exit(main())', src)


if __name__ == "__main__":
    unittest.main()
