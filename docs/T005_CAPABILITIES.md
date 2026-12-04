# T-005 Stage 1: capability probes

Specification: `tasks/T-005.md` revision 3 (merged at `b6eb92bc2ba0beb71053b87d374150ee1e787bd2`),
criteria 1.1 to 1.5. Public repository `cooljudge72-lgtm/Orchestrator-public-test` only. This
record contains only public repository metadata: comment ids, times, SHAs, run ids.

A probe without evidence is recorded as **not verified**, never as passed.

## Verified capabilities carried over from the specification (V1 to V11)
| Id | Capability | Evidence |
|---|---|---|
| V1 | The implementer's session is woken by GitHub events on subscribed PRs | PRs #17 to #23 |
| V2 | The implementer has REST read/write (PRs, comments, runs, job logs, pushes to `pilot/*`); no GraphQL | PRs #20 to #23 opened through REST |
| V3 | Codex does not review on PR open; reviews start after an `@codex review` comment | PRs #18 to #22 |
| V4 | Codex output format and identity `chatgpt-codex-connector[bot]` (id 199175422) | T-003 and T-004 PRs |
| V5 | The Codex App posts comments as the owner (`performed_via_github_app` set) | Comments 7292927852, 7328250369, 7396366997 |
| V6 | REST review objects carry no `performed_via_github_app` field | `GET /pulls/{n}/reviews` |
| V7 | The App holds read/write on actions, contents, issues, pull requests, workflows | Owner verification on PR #20 |
| V8 | The read-only adapter works live with the workflow token | T-004 Stage 4, L1 to L2f |
| V9 | A workflow's state is readable through REST | `GET /actions/workflows` |
| V10 | Job logs are readable through REST; job summaries are not | T-004 Stage 4 |
| V11 | An owner-typed `@codex review` (no App) starts a Codex review | PR #23, comment 7396111112 |

## Probes
| Probe | Assumption | Procedure | Result |
|---|---|---|---|
| P1 | A1: Codex reviews when the **implementer** comments `@codex review` | The implementer posts exactly one comment, `@codex review` plus the review-request marker, on this PR; then waits up to 30 minutes for Codex state, a receipt or a review of that head | pending |
| P2 | A4: after the owner revokes the Codex App's user authorization (D-1), Codex still reviews when the implementer triggers it, and no new owner-attributed App activity appears | The owner performs D-1 and confirms on this PR; P1 is repeated on a new head of this PR | pending |
| P3 | A3: the owner is notified of an @-mention by the implementer | The implementer posts one test mention of the owner; the owner confirms on this PR whether the notification arrived | pending |

## Stop rule (criterion 1.5)
If P1 fails, T-005 stops after Stage 1 and the owner decides an alternative in a revised
specification. If P2 fails, activation remains blocked; Stages 2 to 4 proceed only on the owner's
explicit decision.

Live activation: **BLOCKED**.
