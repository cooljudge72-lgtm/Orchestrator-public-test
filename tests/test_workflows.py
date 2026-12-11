"""Static safety checks on the workflows and on the code's write surface (no YAML library needed)."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WF = ROOT / ".github" / "workflows"
PINNED = re.compile(r"uses: [\w.-]+/[\w.-]+@[0-9a-f]{40}(\s|$)")
ALLOWED = {"tests.yml", "verify-lock.yml", "claim-task.yml", "pilot-status.yml",
           "orchestrator-live-check.yml",                  # T-004 Stage 3 (read-only)
           "orchestrator-loop.yml"}                        # T-005 Stage 2 (read-only)
MANUAL_ONLY = ("verify-lock.yml", "claim-task.yml", "pilot-status.yml",
               "orchestrator-live-check.yml")


def code(name):
    """Workflow text without comment lines, so explanations cannot satisfy or break a check."""
    lines = (WF / name).read_text().splitlines()
    return "\n".join(l.split(" #", 1)[0] for l in lines if not l.lstrip().startswith("#")) + "\n"


def triggers(name):
    return code(name).split("\non:", 1)[1].split("\npermissions:", 1)[0]


class TestWorkflows(unittest.TestCase):
    def test_only_expected_workflows(self):
        names = {p.name for p in WF.glob("*.y*ml")}
        self.assertIn("tests.yml", names)
        self.assertTrue(names <= ALLOWED, names)

    def test_every_action_pinned_to_full_sha(self):
        for path in WF.glob("*.yml"):
            for line in path.read_text().splitlines():
                if "uses:" in line:
                    self.assertRegex(line.strip() + "\n", PINNED, f"{path.name}: {line.strip()}")

    def test_tests_workflow_is_read_only(self):
        text = code("tests.yml")
        self.assertNotIn("write", text)
        self.assertIn("contents: read", text)
        self.assertIn("persist-credentials: false", text)

    def test_privileged_workflows_are_manual_only(self):
        for name in MANUAL_ONLY:
            if (WF / name).exists():
                lines = [l.strip() for l in triggers(name).splitlines() if l.strip() and not l.startswith("      ")]
                self.assertEqual(lines[0], "workflow_dispatch:", name)
                self.assertNotRegex(triggers(name), r"(?m)^  (push|pull_request\w*|schedule|issues|issue_comment|workflow_run):")

    def test_contents_write_only_in_lock_and_claim(self):
        for path in WF.glob("*.yml"):
            text = code(path.name)
            count = text.count("contents: write")
            expected = 1 if path.name in ("verify-lock.yml", "claim-task.yml") else 0
            self.assertEqual(count, expected, path.name)
            if expected:
                self.assertIn("\npermissions: {}\n", text, path.name)       # nothing by default

    def test_nothing_can_merge_or_comment(self):
        for path in WF.glob("*.yml"):
            text = code(path.name)
            for perm in ("pull-requests: write", "issues: write", "actions: write", "checks: write", "statuses: write"):
                self.assertNotIn(perm, text, f"{path.name}: {perm}")
        for py in (ROOT / "lockcheck").glob("*.py"):
            src = py.read_text()
            self.assertNotRegex(src, r"/merge\b|\"PUT\"|'PUT'", py.name)

    def test_manual_workflows_require_owner_as_actor_and_triggering_actor(self):
        for name in MANUAL_ONLY:
            if (WF / name).exists():
                text = code(name)
                for guard in ("github.ref == 'refs/heads/main'", "github.actor == github.repository_owner",
                              "github.triggering_actor == github.repository_owner"):
                    self.assertIn(guard, text, f"{name}: {guard}")

    @unittest.skipUnless((WF / "verify-lock.yml").exists(), "verify-lock.yml not present")
    def test_lock_workflow_is_isolated(self):
        text = code("verify-lock.yml")
        self.assertIn("github.ref == 'refs/heads/main'", text)
        self.assertIn("github.actor == github.repository_owner", text)
        self.assertIn("persist-credentials: false", text)
        self.assertNotIn("secrets.", text)

    @unittest.skipUnless((WF / "claim-task.yml").exists(), "claim-task.yml not present")
    def test_claim_workflow_guards(self):
        text = code("claim-task.yml")
        for guard in ("github.ref == 'refs/heads/main'", "github.actor == github.repository_owner",
                      "github.triggering_actor == github.repository_owner", "persist-credentials: false",
                      "python -m lockcheck.claim"):
            self.assertIn(guard, text)
        self.assertIn("\nrun-name: claim-task ${{ inputs.task_id }}\n", text)   # links run to its claim
        self.assertNotIn("secrets.", text)

    @unittest.skipUnless((WF / "pilot-status.yml").exists(), "pilot-status.yml not present")
    def test_status_workflow_is_read_only(self):
        text = code("pilot-status.yml")
        self.assertNotIn("write", text)
        self.assertIn("python -m lockcheck.pilot_status", text)

    @unittest.skipUnless((WF / "orchestrator-live-check.yml").exists(), "live check not present")
    def test_live_check_workflow_is_read_only(self):
        """T-004 criterion 3.2."""
        name = "orchestrator-live-check.yml"
        text = code(name)
        self.assertNotIn("write", text)
        self.assertIn("\npermissions: {}\n", text)                  # nothing by default
        job = text.split("\n    permissions:\n", 1)[1].split("\n    steps:", 1)[0]
        granted = sorted(l.strip() for l in job.splitlines() if l.strip())
        self.assertEqual(granted, ["actions: read", "checks: read", "contents: read",
                                   "issues: read", "pull-requests: read"])
        self.assertEqual(text.count("permissions:"), 2)
        self.assertIn("timeout-minutes: 5", text)
        self.assertIn("persist-credentials: false", text)
        self.assertIn("run: python -m orchestrator.live_check", text)
        self.assertEqual(triggers(name).split(), ["workflow_dispatch:", "inputs:", "pr_number:",
                         "description:", "Pull", "request", "number", "to", "evaluate",
                         "required:", "true", "type:", "string", "task_id:", "description:",
                         "Task", "id", "of", "the", "pull", "request,", "for", "example",
                         "T-004", "required:", "true", "type:", "string"])
        self.assertEqual(re.findall(r"\$\{\{\s*([\w.]+)\s*\}\}", text.split("\n    steps:", 1)[1]),
                         ["github.token", "inputs.pr_number", "inputs.task_id"])
        self.assertNotIn("secrets.", text)

    @unittest.skipUnless((WF / "orchestrator-loop.yml").exists(), "loop workflow not present")
    def test_loop_workflow_is_read_only(self):
        """T-005 criterion 2.1 (triggers as amended by revision 5, criterion 2.7)."""
        name = "orchestrator-loop.yml"
        text = code(name)
        # Only the Design 1 triggers of revision 5, with exactly these types.
        self.assertEqual(triggers(name).split(), [
            "issue_comment:", "types:", "[created,", "edited,", "deleted]",
            "workflow_run:", "workflows:", "[tests]", "types:", "[completed]"])
        for trigger in ("pull_request_target", "pull_request:", "push:", "schedule:"):
            self.assertNotIn(trigger, triggers(name), trigger)
        # Nothing by default; one job, which reads only.
        self.assertNotIn("write", text)
        self.assertIn("\npermissions: {}\n", text)
        self.assertEqual(text.count("permissions:"), 2)
        jobs = text.split("\njobs:\n", 1)[1]
        self.assertEqual(re.findall(r"(?m)^  ([\w-]+):\s*$", jobs), ["evaluate"])
        job = jobs.split("\n    permissions:\n", 1)[1].split("\n    steps:", 1)[0]
        granted = sorted(l.strip() for l in job.splitlines() if l.strip())
        self.assertEqual(granted, ["actions: read", "checks: read", "contents: read",
                                   "issues: read", "pull-requests: read"])
        # main only: one checkout, a fixed ref, no credentials kept, never the PR head.
        steps = jobs.split("\n    steps:", 1)[1]
        self.assertEqual(steps.count("actions/checkout@"), 1)
        self.assertEqual(re.findall(r"\n\s+ref:\s*(.*)", text), ["main"])
        self.assertIn("persist-credentials: false", steps)
        for head in ("head.sha", "head.ref", "head_sha", "head_branch", "github.sha",
                     "github.head_ref", "refs/pull", "repository:"):
            self.assertNotIn(head, text, head)
        # Timeout and one concurrency group per PR (actions are pinned: checked above).
        self.assertIn("\n    timeout-minutes: 5\n", jobs)
        concurrency = text.split("\nconcurrency:\n", 1)[1].split("\njobs:", 1)[0]
        self.assertIn("group: orchestrator-loop-${{ github.event.issue.number || "
                      "github.event.workflow_run.pull_requests[0].number || github.run_id }}",
                      concurrency)
        self.assertNotIn("pull_request.number", concurrency)
        self.assertIn("cancel-in-progress: false", concurrency)
        # No secret but github.token; no event value reaches a shell or the environment.
        self.assertNotIn("secrets.", text)
        self.assertEqual(re.findall(r"\$\{\{\s*([^}]*?)\s*\}\}", steps), ["github.token"])
        self.assertNotIn("github.event", steps)
        self.assertEqual([l.strip() for l in steps.splitlines() if l.strip().startswith("run:")],
                         ["run: python -m orchestrator.loop"])
        self.assertIn("if: github.repository == 'cooljudge72-lgtm/Orchestrator-public-test'", jobs)

    def test_inputs_never_interpolated_into_shell(self):
        for path in WF.glob("*.yml"):
            for line in code(path.name).splitlines():
                if line.strip().startswith("run:"):
                    self.assertNotRegex(line, r"\$\{\{\s*(inputs\.|github\.event\.)", f"{path.name}: {line.strip()}")

    def test_no_agent_actions(self):
        for path in WF.glob("*.yml"):
            text = code(path.name).lower()
            for action in ("anthropics/", "claude-code-action", "openai/", "codex-action", "secrets."):
                self.assertNotIn(action, text, f"{path.name} uses {action}")


if __name__ == "__main__":
    unittest.main()
