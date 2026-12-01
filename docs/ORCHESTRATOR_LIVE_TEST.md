# T-004 Stage 4: live read-only integration test of the Orchestrator

Specification: `tasks/T-004.md` revision 2, criteria 4.1 to 4.4. Public repository
`cooljudge72-lgtm/Orchestrator-public-test` only.

Every run is an owner-dispatched `orchestrator-live-check` workflow run on `main`. The workflow is
read-only and delivers nothing. This report records only public metadata of this repository: PR
numbers, commit SHAs, workflow run ids and decisions. A checkpoint that did not occur is recorded
as **not observed**, never as passed. Running these checks activates nothing.

## Code under test (`main` at `0d7bb32af7145b1fe4ebc3be127380862258abbf`)
| File | SHA-256 |
|---|---|
| `.github/workflows/orchestrator-live-check.yml` | `913867953e2bb6a5e8ee8ae463494fdb337c70d9508597e848c6111871b03c82` |
| `orchestrator/live_check.py` | `30ec19abf7b2e20b4b2a5a1e4202f9c4be611db98cceb22b76fe648fb1b505d9` |
| `orchestrator/github_adapter.py` | `6a3c2a10369dd766314d237d79fe5d9502f57bab36718b795b32585d20ad626f` |
| `orchestrator/stage_scope.py` | `c601dcecc550106357aa81875ed4289f9e0d4e0bb9f4b70354d52a911d83be4e` |
| `orchestrator/provenance.py` | `5463c33ded8a010cbc46373f644f328174e870d40834d1c795085144f74b0f31` |

## Checkpoints and results
| Id | Subject (PR, task) | Condition | Expected decision | Run id | Head | Observed | Match |
|---|---|---|---|---|---|---|---|
| L1 | #17, T-003 | merged PR | `BLOCKED` because the PR is not open; no "facts could not be read" | 46747059916 | `b86f1e7` | `BLOCKED`: pull request is not open (or already merged) | yes |
| L2a | #22, T-004 | no stage declaration | `BLOCKED`, stage scope: no declaration | 46747139079 | `0b4dcd6` | `BLOCKED`: stage scope: no owner stage declaration (ORCHESTRATOR-STAGE) on the pull request | yes |
| L2b | #22, T-004 | owner declares stage 1 (comment 7326119476) | `BLOCKED`, stage scope: `docs/ORCHESTRATOR_LIVE_TEST.md` outside stages 1..1 | 46748341619 | `0b4dcd6` | `BLOCKED`: stage scope: path outside stages 1..1: `docs/ORCHESTRATOR_LIVE_TEST.md` | yes |
| L2c | #22, T-004 | owner declares stage 4 (comment 7326462490), before review | `NEEDS_REVIEW` or `WAITING` | 46750887201 | `0b4dcd6` | `NEEDS_REVIEW`: no completed reviewer verdict for the head | yes |
| L2d1 | #22, T-004 | owner added `orchestrator-paused` (22:04:17Z) | `PAUSED` | 46756673623, 46756798562 | `0b4dcd6` | `PAUSED`: pull request carries the 'orchestrator-paused' label (both runs) | yes |
| L2d2 | #22, T-004 | owner removed the label (22:14:31Z) | the L2c decision again | 46758561181, 46759025923 | `0b4dcd6` | `NEEDS_REVIEW`: no completed reviewer verdict for the head (both runs) | yes |
| L2e | #22, T-004 | Codex review with findings, if one occurs | `NEEDS_REVISION` with one `REQUEST_FIX` key; the verdict is not reused after a new push | pending | | | |
| L2f | #22, T-004 | clean Codex review, green CI | `READY_FOR_OWNER`, matching `pilot-status` on the same head after the owner's verdict | pending | | | |

All runs above are owner-dispatched (`cooljudge72-lgtm`, `workflow_dispatch`) on `main` at
`0d7bb32`, with conclusion `success`, on 2026-12-01. Observed text is copied from each run's
summary as rendered (the summary escapes Markdown characters such as `_`). L2e and L2f follow
the Codex review of this PR's final head.

## What the observations show
- **L1:** the runner reads every fact before deciding, so this decision proves that every live read
  succeeded with the workflow token. That includes the REST reads, the fixed GraphQL edit-provenance
  query, the second comment read, the branch activity history, the reviewer permission and the
  pinned ruleset. A failed read would report "facts could not be read".
- **L2a:** the ruleset pin, including `current_user_can_bypass == "never"` for the workflow token,
  runs before the stage gate, so it passed live.
- **L2b:** the owner declaration was accepted as valid (unedited, posted directly, fresh in both REST
  reads and in GraphQL), and the path rule rejected the stage 4 path. The summary shows the escaped
  Markdown of the Stage 3 fix.
- **L2c and L2d2:** the stage gate, push provenance (complete implementer-only history ending at the
  head), reviewer provenance, edit provenance and head history all passed live. The decision
  stopped only at the missing reviewer verdict.
- **L2d1:** the kill switch worked; the label pauses every evaluation.

## Pass rule (criteria 4.3 and 4.4)
Every observed decision must match. A mismatch or a failed read stops the test: it is reported and
nothing is activated. A Stage 4 PR contains no code. A needed fix goes through a separately
authorized correction PR, after which a new Stage 4 attempt collects all evidence again from L2a.
Runs on the final head, which this file cannot contain, are listed in the PR description.

## Not covered (decided separately by the owner)
A-1 (trigger and delivery of `REQUEST_FIX` and `NOTIFY_OWNER_READY`), R-3 (the Codex App's write
permissions to approve, merge and edit comments) and the owner's activation decision.

Live activation: **BLOCKED**.
