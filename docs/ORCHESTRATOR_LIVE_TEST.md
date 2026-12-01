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
| L1 | #17, T-003 | merged PR | `BLOCKED` because the PR is not open; no "facts could not be read" | pending | | | |
| L2a | Stage 4 PR, T-004 | no stage declaration | `BLOCKED`, stage scope: no declaration | pending | | | |
| L2b | Stage 4 PR, T-004 | owner declares stage 1 | `BLOCKED`, stage scope: `docs/ORCHESTRATOR_LIVE_TEST.md` outside stages 1..1 | pending | | | |
| L2c | Stage 4 PR, T-004 | owner declares stage 4, before review | `NEEDS_REVIEW` or `WAITING` | pending | | | |
| L2d1 | Stage 4 PR, T-004 | owner adds `orchestrator-paused` | `PAUSED` | pending | | | |
| L2d2 | Stage 4 PR, T-004 | owner removes the label | the L2c decision again | pending | | | |
| L2e | Stage 4 PR, T-004 | Codex review with findings, if one occurs | `NEEDS_REVISION` with one `REQUEST_FIX` key; the verdict is not reused after a new push | pending | | | |
| L2f | Stage 4 PR, T-004 | clean Codex review, green CI | `READY_FOR_OWNER`, matching `pilot-status` on the same head after the owner's verdict | pending | | | |

## Pass rule (criteria 4.3 and 4.4)
Every observed decision must match. A mismatch or a failed read stops the test: it is reported and
nothing is activated. A Stage 4 PR contains no code. A needed fix goes through a separately
authorized correction PR, after which a new Stage 4 attempt collects all evidence again from L2a.
Runs on the final head, which this file cannot contain, are listed in the PR description.

## Not covered (decided separately by the owner)
A-1 (trigger and delivery of `REQUEST_FIX` and `NOTIFY_OWNER_READY`), R-3 (the Codex App's write
permissions to approve, merge and edit comments) and the owner's activation decision.

Live activation: **BLOCKED**.
