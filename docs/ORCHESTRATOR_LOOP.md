# Orchestrator loop: delivery procedure (T-005 Stage 3)

Specification: `tasks/T-005.md` revision 4, Design 2 and criteria 3.1 to 3.6. Public repository
`cooljudge72-lgtm/Orchestrator-public-test` only.

## Activation
- Delivery happens only for a task the owner names in an **explicit activation statement for that
  task**, typed in the implementer's chat or directly on github.com. Without that statement, the
  delivery agent reads and reports, and writes nothing.
- Activation for any task also requires the conditions in the specification's "Activation"
  section: all four stages merged, the owner-typed review channel in use, P3 recorded, D-1 done and
  P2 verified by affirmative evidence, and the owner's explicit approval.
- Live activation is **BLOCKED** until then. Merging this stage activates nothing.

## Roles
| Role | Who | Does |
|---|---|---|
| Evaluator | `orchestrator-loop` workflow (Stage 2) | prints one `ORCHESTRATOR-DECISION v1` line per run, read-only |
| Delivery agent | the implementer's Claude session (`forclaudeacc-maker`) | the three writes below, only when `orchestrator/delivery.py` says they are due |
| Reviewer | Codex (`chatgpt-codex-connector[bot]`) | reviews when the owner types the request |
| Owner | `cooljudge72-lgtm` | stage declaration, review request, pause, final verdict, approval, merge |

## Wake-ups
1. The PR subscription of the agent's session (V1): Codex comments and reviews, owner comments, CI
   completion, merge and close.
2. One check-in about 10 minutes after each of the agent's own writes, because its own write
   starts a loop run whose decision it then reads.

No polling beyond these. A missed event is recovered by the next one, since all state is read
back from GitHub.

## What the agent does on each wake-up
1. `python -m orchestrator.delivery plan <PR>` (read-only). It retrieves the decision (criterion
   3.1) and plans the due actions (criterion 3.2). Any failure, ambiguity or stale evidence prints
   "nothing is due".
2. For each due action, immediately before the write:
   - run `plan` again, so the head and the markers are read again;
   - run `python -m orchestrator.delivery recheck <PR> <head>`. It must print `"ok": true`: the PR
     is open and unmerged, its head is the decided head, it carries no `orchestrator-paused`
     label, no one but the owner (acting directly) ever removed that label, and the loop workflow
     is `active`.
3. Only then write, exactly once per key.

## Write surface (Design 2; nothing else)
| Due action | When (planner) | Write | Done evidence |
|---|---|---|---|
| `REVIEW_DUE` | decision `NEEDS_REVIEW`, no Codex state, receipt or review for the head, no marker with the key | one comment: `@`owner mention, a request to type the review request directly on github.com, marker `<!-- orchestrator-review-due:v1 <key> -->`. It never contains `@codex`. The same notice appears in the chat report. | an implementer comment with that marker |
| `FIX` | decision `NEEDS_REVISION` with a `REQUEST_FIX` key for the current head, within the round limit, and no valid owner `CHANGES_REQUESTED` on the head | implement the fix, run `python -m unittest discover -s tests -t . -v`, then `recheck` again, then push to `pilot/<TASK_ID>` | a newer head of the PR that descends from the decided head |
| `NOTIFY_OWNER` | decision `READY_FOR_OWNER`, no marker with the key | one comment: `@`owner mention and the owner's remaining steps (own `CODEX-REVIEW <TASK_ID> <head> APPROVED`, `pilot-status`, approval, SHA-checked merge), marker `<!-- orchestrator-notify:v1 <key> -->` | an implementer comment with that marker |

Keys are stable per (kind, repository, PR, head). Only markers in comments by the implementer
count as done evidence.

### Fixes
- Prepare the fix on a local commit whose ancestry contains the decided head
  (`fast_forward_problem` must return nothing for `git rev-list <new commit>`).
- Push with a plain `git push origin HEAD:pilot/<TASK_ID>`; never force.
- After the fix is implemented and tested, run `recheck` again immediately before the push. If it
  fails, discard the prepared fix unpushed.

### Notices are gate-inert
Notices start with an @-mention and carry an HTML marker. They are never parsed as a verdict
(`pilot-status` reads only owner comments whose first line is a verdict), a stage declaration
(only owner comments whose first line starts with `ORCHESTRATOR-STAGE`), or reviewer evidence
(only the pinned Codex identity).

## Correction rounds
- A round is a distinct head with Codex findings **or** a valid owner `CHANGES_REQUESTED`
  verdict (posted directly and unedited). Both are counted together.
- At most `max_revision_rounds` rounds (2 for T-005). More gives `BLOCKED`, and nothing is due.
- An automatic round needs no owner verdict or chat authorization; it is authorized by the owner's
  activation statement for the task.
- A valid owner `CHANGES_REQUESTED` on the current head stops automatic delivery for that head:
  no `FIX` is due. The agent reports the owner's request in chat, and the owner directs the fix.
- `READY_FOR_OWNER` never replaces the owner's final verdict, `pilot-status` or the ruleset.

## Stop conditions (nothing is written)
- The PR is closed or merged, or its head changed (checked again before every write and before a
  push).
- The PR carries `orchestrator-paused`, or the loop workflow is disabled (treated as `PAUSED`).
- The `orchestrator-paused` label was ever removed by anyone but the owner acting directly (loop
  rule 2.4, applied by the agent when planning and before every write).
- No trusted decision: no successful `orchestrator-loop` run on `main` whose single `evaluate`
  job log has exactly one decision line naming the PR among the newest 50 completed runs; several
  decision lines; malformed or duplicate-key JSON; another PR, task or head.
- A loop run of any PR is queued or in progress.
- The decision is stale: `evaluated_at` is older than the head's push, the latest comment
  `updated_at` or the latest review `submitted_at`, or `main_sha` is not the current `main`.
- The decision is `BLOCKED`, `PAUSED` or `WAITING`, or it is for an older head. `BLOCKED` is
  reported once in chat, with no write.
- The round limit is exceeded, or the owner posted `CHANGES_REQUESTED` on the head.
- Any read fails.

## Recovery
The agent keeps no local state. After a crash, a restart or in a new session, `plan` gives the
same due actions, because markers and heads are read back from GitHub. Delivery is at-least-once;
a duplicate marker from a race is harmless because the key deduplicates it.

## Known limits
- GitHub lists `pull_request_target` runs with the PR branch as `head_branch`, so under criterion
  3.1 (`head_branch` is `main`) those runs are never decision sources. Decisions come from
  `issue_comment` and `workflow_run` runs. Whether a `workflow_run` run that follows a PR's `tests`
  run is listed on `main` is to be observed in Stage 4.
- Label events reach the loop only as `pull_request_target` runs, which never give a trusted
  decision, so an earlier decision stays fresh after a label change. The agent therefore checks the
  label itself before every write and refuses if anyone but the owner, acting directly, removed
  the pause label (found by the Stage 4 simulation).
- An untrusted or failed run is skipped. If it was the run for a comment deletion, the deletion is
  not reflected until the next trusted run. Pushes, comments and reviews are covered by the
  freshness check; close, merge, pause and a disabled workflow by the pre-write re-check.
- The delivery module reads through `gh api` (GET only, this repository only). It cannot write.

Live activation: **BLOCKED**.
