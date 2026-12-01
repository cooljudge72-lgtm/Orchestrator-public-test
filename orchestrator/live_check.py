"""Read-only live check of one pull request (T-004 Stage 3, blocker L-1).

Run as ``python -m orchestrator.live_check`` with ``GITHUB_TOKEN``,
``PR_NUMBER`` and ``TASK_ID`` in the environment. It validates the inputs,
wraps the ``lockcheck`` GitHub client in ``ReadOnlyGitHub`` (GET plus the one
fixed GraphQL query), reads the pull request's facts once and evaluates them
with the adapter. It uses no ledger and delivers nothing: it only reports the
decision (status, head, reasons) and the keys of the actions the loop *would*
request, to standard output and, if ``GITHUB_STEP_SUMMARY`` is set, to that
file. It never prints the token; errors are reported by exception type only.

Exit codes: 0 when a decision was reported (whatever it is), 1 when the
report could not be written to the summary file, 2 when the inputs are
invalid (nothing is read). Running it activates nothing.
"""

import os
import re
import sys

from lockcheck.github_api import GitHub
from orchestrator import github_adapter as ga

PR_NUMBER = re.compile(r"[1-9][0-9]{0,5}")          # 1..999999
TASK_ID = re.compile(r"T-[0-9]{3}")


def validate(env):
    """(pr_number, task_id, problem); problem is '' when the inputs are valid."""
    raw_pr, raw_task = env.get("PR_NUMBER"), env.get("TASK_ID")
    if not isinstance(raw_pr, str) or not PR_NUMBER.fullmatch(raw_pr):
        return None, None, "PR_NUMBER must be a number from 1 to 999999"
    if not isinstance(raw_task, str) or not TASK_ID.fullmatch(raw_task):
        return None, None, "TASK_ID must look like T-123"
    return int(raw_pr), raw_task, ""


def _clean(text):
    """One line, no backticks, so report text cannot break the summary."""
    return " ".join(str(text).replace("`", "'").split())


# Markdown characters that can start emphasis, links, images, tables, headings
# or code; each is shown literally after a backslash.
_MARKDOWN = re.compile(r"([\\`*_\[\]~|!#])")


def _literal(text):
    """Reason text as literal Markdown: HTML is entity-escaped (so a comment
    such as ``<!--`` or a tag cannot hide or add content) and Markdown syntax
    characters are backslash-escaped (so no link, image, emphasis, heading or
    table cell is formed). Reasons can contain repository data, for example
    a changed file name in a file-scope rejection."""
    text = _clean(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return _MARKDOWN.sub(r"\\\1", text)


def render(decision, number, task_id):
    lines = [f"## Orchestrator live check: `{_clean(decision.status)}`", ""]
    lines += [f"- {_literal(reason)}" for reason in decision.reasons] or ["- (no reason given)"]
    actions = [f"`{_clean(a.kind)} {_clean(a.key)}`" for a in decision.actions] or ["none"]
    lines += ["", "| Detail | Value |", "|---|---|",
              f"| task | `{task_id}` |",
              f"| pull request | `{number}` |",
              f"| head | `{_clean(decision.head_sha) or '-'}` |",
              f"| would request | {', '.join(actions)} |", "",
              "Read-only: nothing was written, delivered or recorded. "
              "Live activation remains BLOCKED.", ""]
    return "\n".join(lines)


def main(env=os.environ, client=None):
    number, task_id, problem = validate(env)
    if problem:
        print(f"LIVE CHECK REFUSED: {problem}")
        return 2
    if client is None:
        token = env.get("GITHUB_TOKEN")
        if not isinstance(token, str) or not token:
            print("LIVE CHECK REFUSED: GITHUB_TOKEN is not set")
            return 2
        client = GitHub(token)
    gh = ga.ReadOnlyGitHub(client)
    try:
        decision = ga.evaluate(ga.fetch_facts(gh, number), task_id=task_id)
    except Exception as exc:                      # noqa: BLE001 - fail closed on any error
        decision = ga.Decision(ga.BLOCKED, (f"facts could not be read: {type(exc).__name__}",))
    report = render(decision, number, task_id)
    print(report)
    summary = env.get("GITHUB_STEP_SUMMARY")
    if summary:
        try:
            with open(summary, "a", encoding="utf-8") as fh:
                fh.write(report)
        except OSError as exc:
            print(f"LIVE CHECK: summary could not be written: {type(exc).__name__}")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
