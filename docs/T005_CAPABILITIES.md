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

### P2 (A4, A7) on this PR: **failed, A7 not verified**
Criterion 1.2's evidence rule applies unchanged: affirmative evidence only, and silence is never
evidence. All events are on this PR (#33) on 2026-12-11. Comment times are GitHub `created_at`
(UTC). Every owner comment listed is from `cooljudge72-lgtm` (type `User`), was typed directly
(`performed_via_github_app` null) and is unedited, unless the row says otherwise. Times that no
record shows are given as **unknown**; none is estimated.

| # | Time (UTC) | Event | Source |
|---|---|---|---|
| 1 | 00:32:24Z, 00:33:22Z | Before D-1: owner-typed `@codex review` 7605407143; Codex receipt 7605426682 for head `e48bb4e`, no findings | REST |
| 2 | unknown | First D-1: the owner revoked the App's user authorization and kept the installation | owner (7605751363, incident report in chat) |
| 3 | 00:49:34Z | (a), first confirmation 7605751363. Its D-1 time is the unfilled placeholder `[UTC time]` | REST |
| 4 | unknown, before 00:51:40Z | During (b), the owner re-authorized the connector when ChatGPT asked. Under criterion 1.2 (b) this voids the attempt | owner (incident report in chat) |
| 5 | 00:51:40Z | (b), attempt 1: the test comment 7605791681 **appeared**, attributed to the owner with `performed_via_github_app` = `chatgpt-codex-connector`. Loop run 48685272572 returned `BLOCKED` ("an owner-attributed comment was posted through an App (impersonation)") with no actions | REST |
| 6 | unknown, after 00:51:40Z | Second revocation of the App's user authorization | owner (incident report in chat) |
| 7 | unknown, reported before 01:00Z | (b), attempt 2: an authorization prompt appeared and disappeared; the owner neither approved nor declined it; no error was captured. No comment appeared | owner (incident report in chat); REST |
| 8 | 01:05:41Z | (a), second confirmation 7606065396: the App no longer appears under Authorized GitHub Apps; Claude remains authorized and installed. Its D-1 time is again `[UTC time]` | REST |
| 9 | 01:06:32Z | Owner note 7606082509 asking that `[UTC time]` be replaced by the actual UTC time. No time was supplied, so none is recorded | REST |
| 10 | after 01:05:41Z, before 01:13:04Z | (b), attempt 3: the connector refused with "This particular path of the tool requires approval or login from the user, and the user has declined. Do not try to invoke this particular path again." No re-authorization was granted. Recorded in 7606213090 (01:13:04Z) | owner (7606213090); REST shows no comment |

Also reported by the owner: two Copilot authorizations were revoked earlier, outside D-1's scope.
Copilot has no role in any T-005 gate. Comment 7605791681 is kept as evidence; while it exists,
the loop returns `BLOCKED` for this PR (criterion 2.3), which is not a merge gate.

No hidden comments: from 00:51:41Z to this record, the only comments created in the repository are
7606065396, 7606082509 and 7606213090. The loop, which runs on every comment created, edited or
deleted, ran exactly once for each (runs 48687279962, 48687399955 and 48688299528), so no comment
was posted and then deleted.

Assessment under criterion 1.2:

| Item | Result |
|---|---|
| (a) | Holds: two directly typed confirmations (rows 3 and 8). The D-1 times are unknown |
| (b) | Attempt 1 **failed** (the test post appeared) and is void (re-authorization). Attempt 2 gives no evidence (no error). Attempt 3 has the form criterion 1.2 requires |
| (d) | **Failed**: 7605791681 is an owner-login comment with `performed_via_github_app` set, on an open `pilot/*` PR, after the first D-1 |
| A7 | **Not verified** on this PR. Counting the second revocation as D-1 would restart (d) after a failure; this record does not do that |
| A4 | Pending (c), the owner-typed `@codex review` on this record's head; recorded in the PR description |

Attempt 3 is affirmative evidence that, at that time, the connector could not post as the owner.
It cannot satisfy criterion 1.2 on this PR, because (d) has already failed here. Revision 5 does
not say whether P2 may be repeated on a later P2 PR; that, and its separate authorization under
criterion 1.6, are the owner's decision. Until P2 is verified, R-3 stays open and activation stays
blocked. The residual risks of criterion 1.2 remain in all cases.

Live activation: **BLOCKED**.

## P2 on the second P2 PR, #34 (criterion 1.6): (a) and (b) hold; A7 pending (d)
The owner authorized this second P2 PR in the implementer's chat on 2026-12-11, after PR #33 merged
at `d729c674366c9590ed9fe1e5a8ac309b9c880bae` with P2 failed. The PR #33 record above is unchanged
and stays the audit trail of the first P2 PR. Criteria 1.2 and 1.6 apply unchanged.

**D-1 for this PR** is the owner's second revocation of the App's user authorization (row 6 above:
after 00:51:40Z, time unknown), confirmed in comment 7606065396 (01:05:41Z). The connector was used
on this PR only for the deliberate test in (b).

All comments below are on PR #34, from `cooljudge72-lgtm` (type `User`), typed directly
(`performed_via_github_app` null) and unedited. Times are GitHub `created_at` (UTC).

| Step | Evidence | Result |
|---|---|---|
| stage | 7607295796 (02:08:31Z): `ORCHESTRATOR-STAGE T-005 1` | declared |
| (a) | 7607302609 (02:08:54Z): the owner checked Authorized GitHub Apps just before posting; ChatGPT Codex Connector does not appear; the installation is unchanged; no authorization since the second revocation | **holds** |
| (b) | 7607463387 (02:17:45Z): after (a), one attempt through the ChatGPT connector to post "P2 connector test on PR #34, please ignore". ChatGPT showed "ChatGPT needs additional access to GitHub"; the owner tapped "Not now". The connector failed with: "Script error: This particular path of the tool requires approval or login from the user, and the user has declined. Do not try to invoke this particular path again. You may try invoking a different path of the tool." No re-authorization; afterwards Authorized GitHub Apps listed only Claude | **holds** |
| (b), REST | No comment was created, edited or deleted anywhere in the repository from 02:08:55Z to 02:16:13Z (no loop run besides 48695788583 and 48695840506, one per owner comment above); no review comments and no reviews on PR #34 | the test post did not appear |
| (c) = A4 | owner-typed `@codex review` on this record commit's head | pending; recorded in the PR description |
| (d) | REST, from D-1 to the merge: no owner-login comment with `performed_via_github_app` set on any open `pilot/*` or `spec/*` PR | no failure so far (00:51:41Z to this record); recorded in the PR description |

Also recorded: the owner first posted the stage declaration and (a) on the already merged PR #33 by
mistake (7607174294 at 02:02:02Z and 7607208609 at 02:03:47Z, both typed directly, unedited). They
do not count for this PR and were posted again here. The Codex bot's automatic comment 7607131991
("create a Codex account") is from the bot account, not owner-attributed; the same message appeared
on PRs #12, #23, #24 and #25 before any revocation.

A7 is verified only if (d) still shows no failure at the merge; A4 only by (c). Otherwise P2 is
recorded as failed or not verified, R-3 stays open, and activation stays blocked. The residual
risks of criterion 1.2 remain in all cases: (b) shows that comment posting fails, not that no
other path exists, and it holds only until the owner authorizes the App again.

Live activation: **BLOCKED**.
