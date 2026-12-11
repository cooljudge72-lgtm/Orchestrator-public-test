# T-005 Stage 1: capability probes

Specification: `tasks/T-005.md` **revision 4** (merged at `aac8ef79cd549534f8db21b9e052eabdd57d9960`),
criteria 1.1 to 1.5. Revision 3 (merged at `b6eb92b`) was the basis for probe P1. Public repository
`cooljudge72-lgtm/Orchestrator-public-test` only. This record contains only public repository
metadata: comment ids, times, SHAs, run ids.

A probe without evidence is recorded as **not verified**, never as passed.

## Verified capabilities carried over from the specification (V1 to V11)
| Id | Capability | Evidence |
|---|---|---|
| V1 | The implementer's session is woken by GitHub events on subscribed PRs | PRs #17 to #23 |
| V2 | The implementer has REST read/write (PRs, comments, runs, job logs, pushes to `pilot/*`); no GraphQL | PRs #20 to #23 opened through REST |
| V3 | On PRs #18 to #22, Codex did not react to PR open; reviews started after an `@codex review` comment. **Refined by Stage 1:** since PR #23, Codex reacts to a PR opened by the implementer within seconds, but declines with "To use Codex here, create a Codex account and connect to github" | PRs #18 to #22; PR #23 comment 7395161205 (4 s after open); PR #24 comment 7418142860 (6 s after open) |
| V4 | Codex output format and identity `chatgpt-codex-connector[bot]` (id 199175422) | T-003 and T-004 PRs |
| V5 | The Codex App posts comments as the owner (`performed_via_github_app` set) | Comments 7292927852, 7328250369, 7396366997 |
| V6 | REST review objects carry no `performed_via_github_app` field | `GET /pulls/{n}/reviews` |
| V7 | The App holds read/write on actions, contents, issues, pull requests, workflows | Owner verification on PR #20 |
| V8 | The read-only adapter works live with the workflow token | T-004 Stage 4, L1 to L2f |
| V9 | A workflow's state is readable through REST | `GET /actions/workflows` |
| V10 | Job logs are readable through REST; job summaries are not | T-004 Stage 4 |
| V11 | An owner-typed `@codex review` (no App) starts a Codex review | PR #23, comment 7396111112 |

Revision 4 adds V12 (Codex declines the implementer's requests, from P1 below) and V13 (the ChatGPT
GitHub connector is the Codex App acting with the owner's user authorization) to the specification.

## Probes
| Probe | Assumption | Procedure (revision 4) | Result |
|---|---|---|---|
| P1 | A1: Codex reviews when the **implementer** comments `@codex review` | The implementer posts exactly one comment, `@codex review` plus the review-request marker, on this PR; then waits up to 30 minutes for Codex state, a receipt or a review of that head | **Failed: A1 is false** (V12). The implementer comment 7418147250 (2026-12-04T16:54:48Z, head `112d55d`, posted through the `claude` App) was answered 4 s later by Codex comment 7418148845: "To use Codex here, create a Codex account and connect to github". No Codex state comment, receipt or review for the head followed. **Addressed by revision 4:** the owner types the review request (Option 1, criterion 1.1); the implementer posts no further `@codex review` |
| P2 | A4 and A7: after the owner revokes the Codex App's user authorization (D-1), the connector can no longer post as the owner, and an owner-typed `@codex review` still starts a review | Criterion 1.2, on this PR, in order: (a) the owner performs D-1 and confirms in a directly typed comment that `chatgpt-codex-connector` is gone from Authorized GitHub Apps; (b) a deliberate test post through the connector fails, the error is recorded, and re-authorization is declined; (c) on a new head, an owner-typed `@codex review` starts a review; (d) no owner-attributed App comment appears on any open `pilot/*` or `spec/*` PR from D-1 on | **NOT VERIFIED.** D-1 has not been authorized or performed, so (a) to (d) produced no evidence. A4 and A7 are unverified, R-3 stays open, and activation stays blocked |
| P3 | A3: the owner is notified of an @-mention by the implementer | The implementer posts one test mention of the owner on this PR; the owner confirms on this PR whether the notification arrived | **Verified: A3 holds.** The implementer comment 7465357125 (2026-12-06T21:33:59Z, head `c28d2df`, posted through the `claude` App, no `@codex`) mentioned the owner once. The owner confirmed receipt in comment 7465459030 (2026-12-06T21:40:40Z), posted directly (`performed_via_github_app` null) and unedited, naming comment 7465357125 and head `c28d2df` |

## Outcome
- P1 failed; revision 4 adopts the owner-typed review request, so review requests stay one owner
  step per head.
- P3 verified: notices that mention the owner reach the owner through GitHub, in addition to the
  implementer's chat report.
- P2 not verified: A4, A7 and R-3 remain open.

Under criterion 1.5, Stages 2 to 4 start only after Stage 1 is merged and the owner authorizes them.
Without P2 verified by the affirmative evidence of criterion 1.2, activation stays blocked.

## Stop rule (criterion 1.5, revision 4)
- The P1 failure is resolved by revision 4 (Option 1). Stage 1 continues with P2 and P3.
- If P2 fails, activation remains blocked. Stages 2 to 4 may proceed only on the owner's explicit
  decision.
- If P3 fails, all notices are chat-only (A3).
- Stages 2 to 4 start only after Stage 1 is merged and the owner authorizes them.

## Revision 5 additions (criterion 1.6, P2 PR)
Specification revision 5 was merged at `5453cacc8a945a5f88d7e412a20792774c9a845d`. Stage 1 merged
(PR #24) with P2 not verified. Under criterion 1.6, P2 is completed on a later T-005 implementation
PR that changes this file. **This PR is that P2 PR**, and also the Stage 2 correction of criterion
2.7. The Stage 1 results above are unchanged.

### A2 (V14): verified
`issue_comment` events created by the Codex App trigger the loop. The runs below were all on PR
#31, on `main`, with conclusion `success`. Each run's actor is `chatgpt-codex-connector[bot]`
(type `Bot`), and each printed exactly one decision line for PR #31, head `c269b68`:

| Run | Created (UTC) | Triggering Codex comment | Decision (`evaluated_at`) |
|---|---|---|---|
| 48633128665 | 2026-12-10T19:51:42Z | state comment 7597181399 changed to running | `NEEDS_REVIEW` (19:51:52Z) |
| 48633389640 | 2026-12-10T19:53:02Z | receipt 7598514880 (created 19:52:58Z) | `READY_FOR_OWNER` (19:53:15Z) |
| 48633393245 | 2026-12-10T19:53:04Z | state comment 7597181399 changed to completed (19:53:00Z) | `READY_FOR_OWNER` (19:53:36Z) |

### P2 (A4, A7): in progress, **not verified**
Criterion 1.2's evidence rule applies unchanged: affirmative evidence only, and silence is never
evidence. The order follows criterion 1.6:

| Step | Who | Evidence | Status |
|---|---|---|---|
| D-1 | owner | revoke `chatgpt-codex-connector` under Settings → Applications → **Authorized GitHub Apps**; keep the App under Installed GitHub Apps | pending |
| (a) | owner | a directly typed comment on this PR confirming that the App no longer appears under Authorized GitHub Apps, with the time of D-1 | pending |
| (b) | owner | a deliberate test post through the ChatGPT connector on this PR fails; the owner records the error in a directly typed comment and declines any re-authorization | pending |
| record commit | implementer | this file records (a) and (b) with comment ids and times | pending |
| (c) = A4 | owner | an owner-typed `@codex review` on the record commit's head; the PR description records whether Codex started a review of that head | pending |
| (d) | implementer | through REST, from D-1 to the merge: no owner-login comment with `performed_via_github_app` set on any open `pilot/*` or `spec/*` PR; recorded in the PR description | pending |

A7 is verified only if (a), (b) and (d) hold, and A4 only by (c). Otherwise P2 is recorded as
failed or not verified, R-3 stays open, and activation stays blocked. The residual risks of
criterion 1.2 remain in all cases.

Live activation: **BLOCKED**.
