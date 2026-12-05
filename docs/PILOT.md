# Phase 2 pilot: assisted Claude–Codex collaboration

This pilot is **assisted, not autonomous**. No GitHub App, secret or paid API is used, so neither
agent runs inside GitHub Actions. GitHub enforces the lock, pull requests, the required `unittest`
check and branch protection; the agents act through access that already exists, on the owner's
explicit instruction; deterministic code judges the result. **Nothing merges automatically.**

## Roles

| Role | Who | Can |
|---|---|---|
| Owner | repository owner | claim tasks, relay verdicts, run the status check, merge |
| Implementer | Claude (interactive session, on instruction) | work on `pilot/<TASK_ID>` after a verified claim, open a PR |
| Reviewer | Codex (via the owner's Codex session) | review the PR diff; the owner posts its verdict verbatim |
| Status | `pilot-status` workflow (read-only) | report a verdict; cannot write, comment or merge |

## Procedure (each step needs owner approval)

1. Owner runs **claim-task** with `task_id` and `agent`. Expected `CLAIM T-001: ACQUIRED`. A second
   run for the same task reports `HELD` and fails, by design.
2. Claude confirms the claim exists, creates `pilot/<TASK_ID>` from `main`, changes only the files
   in `tasks/<TASK_ID>.json` → `allowed_paths`, runs the tests and opens a PR into `main`.
3. `unittest` runs on the PR (required by the ruleset).
4. Codex reviews the diff. The owner posts one new comment whose **first line** is exactly
   `CODEX-REVIEW <TASK_ID> <40-character head SHA> APPROVED` or `... CHANGES_REQUESTED`,
   followed by the findings. Do not edit verdict comments; post a new one instead.
5. On `CHANGES_REQUESTED`, Claude revises (at most `max_revision_rounds`, default 2). Every new
   commit voids earlier verdicts; a new verdict for the new head SHA is required.
6. Owner runs **pilot-status** with the PR number and reads the run summary.
7. On `READY_FOR_OWNER` the owner decides whether to merge. Nothing merges automatically.

## What `pilot-status` requires for READY_FOR_OWNER (fail closed)

All facts are collected for one PR snapshot; the PR is read again at the end and any change to its
head, base, state or counts gives `BLOCKED` (run the status again).

- **PR:** open, `merged` explicitly false, same repository, `pilot/<TASK_ID>` → `main`; the task
  definition is read from **main**, never from the PR.
- **Ruleset (read-only check):** `main` still has `pull_request`, `required_status_checks` with
  `unittest` from GitHub Actions (integration 15368), `non_fast_forward` and `deletion`.
- **Claim provenance:** `refs/lockcheck/task-<TASK_ID>` points at the annotated tag `claim-<TASK_ID>`;
  the tag targets exactly the commit recorded in its identity; that identity names run R; the
  Actions API shows R is the owner's (actor and triggering actor) manual `claim-task` run on `main`,
  **attempt 1**, with head SHA equal to the recorded SHA and run title `claim-task <TASK_ID>`,
  concluded `success`. `claim.py` exits 0 **only** when it created the claim, so a successful run
  titled for this task is the evidence that it acquired this claim. R must have finished
  (`updated_at`) before the PR was opened; run *creation* time is not used as proof.
- **Files:** the file list is complete (count equals the PR's `changed_files`), every path and every
  rename **source** is in `allowed_paths`, and only plain statuses are accepted (`copied` is refused).
- **Trusted CI:** `.github/workflows/tests.yml` is identical on `main` and on the head commit; the
  newest `tests.yml` `pull_request` run for the head commit is on the PR branch, in this repository,
  and associated with this PR; the jobs of its **current attempt** contain exactly one `unittest`
  job, on the head commit, whose check run (same id, from the GitHub Actions app 15368) succeeded.
  A check name and app alone are not trusted.
- **Verdict:** among owner-authored comments whose first line starts with `CODEX-REVIEW`, only the
  **newest** is considered. It must be valid: exact first line
  `CODEX-REVIEW <TASK_ID> <40-hex head SHA> APPROVED`, unedited, naming the **current** head.
  If the newest owner verdict is invalid, the status is `NEEDS_REVIEW`; an older approval is never
  restored. Revision rounds may not exceed `max_revision_rounds`.
- **Posted directly by the owner (B1):** a verdict comment must have `performed_via_github_app`
  present and `null`. Comments written through any GitHub App, including the Claude app acting with
  the owner's identity, are invalid verdicts: they cannot approve, cannot count as a revision round,
  and, being the newest owner-login verdict, prevent an older approval from becoming current.
- **Completeness:** files, comments, check runs, workflow runs and jobs are read through GitHub's
  `Link` pagination; counts must match `changed_files`, `comments` or `total_count`. Anything
  incomplete, missing or erroring gives `BLOCKED`.

## Manual merge procedure (owner, SHA-checked)

1. Run **pilot-status** for the PR and note the head SHA `X` in a `READY_FOR_OWNER` result.
2. Merge only if the PR's head is still `X`. Preferred, from your own machine:
   `gh pr merge <PR> --merge --match-head-commit X` (GitHub refuses the merge if the head moved).
   In the web UI, first confirm the latest commit shown on the PR is `X`.
3. If the head changed, do not merge: wait for tests, a new verdict for the new head and a new
   `READY_FOR_OWNER`.

## Pull request classes (governance amendment GOV-001)

Every pull request into `main` belongs to exactly one class. A PR that fits no class, or more than
one, is not merged.

| Class | Branch | May change | Merge gate |
|---|---|---|---|
| **Implementation** | `pilot/<TASK_ID>` | only the task's `allowed_paths` (and, for a staged task, only the declared stage's paths) | the full procedure above: claim, `pilot-status` `READY_FOR_OWNER`, stage gate, SHA-checked merge. Unchanged. |
| **Specification** | `spec/<TASK_ID>` or `spec/<TASK_ID>-<suffix>` (lowercase letters and digits) | only `tasks/<TASK_ID>.md` and/or `tasks/<TASK_ID>.json`, for the **same** task id as the branch, added or modified; no deletion or rename | the specification merge procedure below |
| **Governance** | the branch named in that PR's own bootstrap section | only **non-executable** governance documents, and only those the section names, chosen from `docs/PILOT.md`, `AGENTS.md` and `CLAUDE.md` | a one-time bootstrap section in the PR itself, **and** the owner's direct authorization (see "Owner authentication") naming that branch and those files, **and** steps 2 to 7 of the specification merge procedure with a `GOV-<nnn>` identifier |

A specification PR never changes code, tests, workflows, `lockcheck/`, other tasks' files,
`AGENTS.md`, `CLAUDE.md` or `docs/`. A PR that does is not a specification PR, whatever its branch
name. A bootstrap section written into a PR has no effect without the owner's direct authorization
for that PR; it cannot authorize itself.

**Executable changes are implementation PRs only.** Code, tests, `lockcheck/`, `.github/workflows/`
and any other executable file change only through an implementation PR: a task whose
`allowed_paths` list the files, a verified claim, `pilot-status` `READY_FOR_OWNER`, the stage gate
for staged tasks, and a SHA-checked merge (as T-004 Stage 3 added a workflow). Neither the
specification nor the governance class may change them. Rulesets are repository settings changed by
the owner, not pull-request content. `pilot-status` and the stage gate evaluate implementation PRs
only (they reject other branches by design); they are not weakened and not bypassed, because no
other class can change executable files.

## Specification merge procedure (owner, SHA-checked)

1. **Authorization.** The owner authorizes the specification PR for a named task directly: in the
   implementer's chat, or in a comment typed on github.com (see "Owner authentication" below).
2. **Scope check.** The PR's complete file list (`changed_files` equals the listed files) contains
   only the class's allowed files, and no file is deleted or renamed. The owner checks it on the
   PR's "Files changed" page before approving; the implementer reports the list with SHA-256 hashes.
3. **Ruleset.** `main`'s ruleset applies unchanged: pull request, one approval of the latest push,
   `unittest` from GitHub Actions (integration 15368), no bypass.
4. **Independent review.** Codex reviews the exact head: its review state names the head, is
   `completed` with `has_any_findings: false`, and its receipt names the head. Findings start a
   revision round.

   **Edit provenance of reviewer evidence (GOV-002, T-003 criterion 3.10).** Repository writers,
   including the implementer, can edit any PR comment or review, and an edited bot comment keeps its
   bot author. So step 4 is met only if every comment and review by Codex on the PR, including the
   review state comment and every receipt, was never edited, or every edit in its complete edit
   history was made by the pinned reviewer identity (`chatgpt-codex-connector[bot]`, id 199175422,
   type `Bot`). An edit by any other identity, a missing or unknown editor, or an edit history that
   cannot be shown complete (a further page, counts not matching) blocks. The owner checks this
   before the verdict with the fixed read-only query `EDIT_PROVENANCE_QUERY` in
   `orchestrator/github_adapter.py` (T-003 criterion 3.9), for example through `gh api graphql`, and
   applies the same rules as that adapter: the comment text read through REST must not be newer than
   the history, and a REST edit the history does not show blocks. Equal REST `created_at` and
   `updated_at` are never enough on their own, because REST shows no editor. The implementer reports
   the REST ids and times only as supporting data. Codex updates its state comment in place, so that
   comment is normally edited, and only by Codex.

   **Null-state rule (GOV-002).** If the review state names the head and is `completed`, but
   `has_any_findings` and `has_unresolved_findings` are both `null`, step 4 is met only when all of
   the following hold for that head, in addition to the edit-provenance rule above:
   1. a Codex receipt (a `codex-review-receipt:v1` comment by `chatgpt-codex-connector[bot]`),
      created after the head was pushed, names the head by its SHA or a prefix of at least 10 hex
      characters, and states that no issues were found;
   2. no receipt that names the head reports findings or suggestions;
   3. Codex left no pull-request review and no review comment whose `commit_id` is the head;
   4. the `unittest` check run on the head completed with conclusion `success`.

   The implementer reports this evidence in the PR (state comment id and text, receipt ids, the
   review and review-comment lists for the head, the check run), and the owner checks it before the
   verdict. In every other case step 4 is not met: a state naming another head, a status other than
   `completed`, a `true` flag, one flag `null` and the other not, a missing or unclear receipt, a
   receipt naming another head, or edit provenance that is not shown. Stated findings start a
   revision round. If the evidence is only missing or unclear, the owner may ask for a new review
   of the same head. This rule applies only to step 4 of this procedure. It does not change
   `pilot-status`, the implementation procedure or the revision limit.
5. **Revision limit.** At most 2 revision rounds per PR. A round is a distinct head that receives a
   valid owner `CODEX-REVIEW <TASK_ID> <head> CHANGES_REQUESTED` verdict. After the first and after
   the second such verdict, the corrected head is reviewed and may be approved. If a third distinct
   head receives `CHANGES_REQUESTED` (rounds greater than 2, as `pilot-status` counts them), the
   process is exhausted: the PR is closed unmerged as `BLOCKED`, and a new attempt needs a new owner
   authorization.
6. **Owner verdict.** The newest owner verdict is exactly `CODEX-REVIEW <TASK_ID> <head> APPROVED`
   for the current head, posted directly (`performed_via_github_app` present and `null`) and unedited.
7. **SHA-checked merge.** The owner approves and merges only while the PR head is still that head:
   `gh pr merge <PR> --merge --match-head-commit <head>`, or, in the web UI, after confirming the
   latest commit. Nothing merges automatically.

This procedure grants nothing beyond the specification files. It does not create a claim, change a
revision limit of an implementation PR, or authorize any implementation.

## Owner authentication and App impersonation (A7 evidence rule)

- **Valid owner authorization** is given only directly: in the implementer's chat, or in a comment
  typed on github.com, with `performed_via_github_app` present and `null`, and unedited.
- **Never authorization:** an owner-attributed comment posted through a GitHub App (for example the
  ChatGPT/Codex connector `chatgpt-codex-connector`). Such a comment is never a verdict, a stage
  declaration, a claim or an approval of anything. It may serve only as a review request.
- **Revoking an App's user authorization counts as done only on affirmative evidence**, both of:
  1. the owner states, in a directly typed comment on the PR concerned, that the App no longer
     appears under Settings → Applications → Authorized GitHub Apps; and
  2. after that, the owner deliberately asks the App to post a harmless test comment on that PR,
     and the attempt fails: no comment attributed to the owner through the App appears, and the
     owner records the App's error message. If the comment appears, the revocation is **not** done.
     If the App asks the owner to authorize it again, the owner declines; accepting re-opens the
     channel and voids the evidence.

  An observation period without App activity is **never** evidence that the channel is gone.
  Without both items, the channel is treated as live.
- **Residual risks (documented, not resolved by this rule):**
  - Pull-request reviews and merges carry no `performed_via_github_app` attribution through REST, so
    an approval or merge made through an App with the owner's user authorization would be
    indistinguishable from the owner's own. Approving or merging through the App has not been
    observed and is not tested (unsafe); the affirmative revocation evidence is the only control.
  - The evidence shows that comment posting fails; it cannot prove what other paths the App might
    have, and it holds only until the owner authorizes the App again.
  - The App **installation** (the reviewer bot) keeps its own write permissions. Its pushes are
    blocked for the Orchestrator by T-004 push provenance; the ruleset and the owner's approval
    remain the merge gate.

## Governance amendment GOV-001: bootstrap (one-time)

- **Scope:** exactly one pull request, branch `governance/pilot-spec-procedure` → `main`, opened by
  the implementer identity `forclaudeacc-maker` under the owner's decision of 2026-12-04
  ("Option 2 — a permanent governance solution").
- **Changes only** `docs/PILOT.md` (a non-executable governance document): this section, the three
  sections above, and the matching rows under "Enforced by GitHub vs. procedural" and "Known
  limitations". No code, test, workflow, `lockcheck/`, ruleset, `AGENTS.md`, `CLAUDE.md` or `tasks/`
  change.
- **Merge gate:** steps 2 to 7 of the specification merge procedure, with identifier `GOV-001`
  (verdict `CODEX-REVIEW GOV-001 <head> APPROVED`, posted directly), the revision limit of step 5,
  and a SHA-checked merge by the owner.
- **Ends** when that pull request is merged or closed. It grants nothing to any other PR. Any later
  governance change needs its own bootstrap section, authorized by the owner for that PR.

## Governance amendment GOV-002: bootstrap (one-time)

- **Scope:** exactly one pull request, branch `governance/codex-null-state` → `main`, opened by the
  implementer identity `forclaudeacc-maker` under the owner's authorization of 2026-12-05 ("GOV-002
  limited to docs/PILOT.md"), after two clean Codex receipts on PR #25 left the review state's
  finding flags `null`.
- **Changes only** `docs/PILOT.md` (a non-executable governance document): the edit-provenance rule
  and the null-state rule in step 4, this section, and one entry under "Known limitations". No
  code, test, workflow, `lockcheck/`, ruleset, `AGENTS.md`, `CLAUDE.md` or `tasks/` change.
- **Merge gate:** steps 2 to 7 of the specification merge procedure **as it reads on `main` before
  this pull request**, so step 4 requires `has_any_findings: false`, **plus** the edit-provenance
  rule added here, which only tightens step 4. The null-state rule added here does not apply to
  this pull request. Identifier `GOV-002` (verdict
  `CODEX-REVIEW GOV-002 <head> APPROVED`, posted directly), the revision limit of step 5, and a
  SHA-checked merge by the owner.
- **Ends** when that pull request is merged or closed. It grants nothing to any other PR.

## Enforced by GitHub vs. procedural

| Control | Enforced by |
|---|---|
| No direct push, force push or deletion on `main`; PR and `unittest` (GitHub Actions) required | GitHub ruleset |
| Job permissions (`contents: write` only in `claim-task` and `verify-lock`; read-only elsewhere) | GitHub Actions |
| Manual workflows run only for the owner on `main` | workflow `if:` conditions |
| One claim per task | GitHub create-reference (verified atomic) |
| Codex really reviewed; verdict relayed verbatim; merge only after `READY_FOR_OWNER` and SHA check | **Procedure (owner)** |
| Claude starts only after a claim and changes only allowed files | **Procedure**, checked afterwards by `pilot-status` |
| Specification PRs change only one task's `tasks/<TASK_ID>.md`/`.json`; Codex review, owner verdict and SHA check before merge | **Procedure (owner)**, plus the GitHub ruleset |
| Owner authorization only when given directly; App-posted owner comments never count; App revocation only on affirmative evidence | **Procedure (owner and implementer)** |

## Known limitations of this pilot

- **Permanent claims.** Claims are never deleted by automation. A claimed task stays claimed even if
  the work is abandoned; use a new task id (e.g. `T-002`) to retry. Only the owner can remove a
  claim manually (`git push origin :refs/lockcheck/task-T-001` from their own machine), which should
  be recorded and is outside this pilot's procedure.
- **Unreferenced tag objects.** Each claim attempt creates a tag object first; a losing attempt
  leaves it unreferenced (metadata only) until GitHub garbage-collects it.
- **`contents: write` is broad.** In `claim-task` and `verify-lock` the job token could also push to
  unprotected branches, create or delete tags and other refs, and update any branch the ruleset does
  not protect (including fast-forward updates). It is **not** incapable of changing branches; only
  the ruleset keeps it from changing `main`. The `refs/lockcheck/` limit is enforced by our code.
- **Merge-commit semantics.** `pull_request` runs test GitHub's merge of the head into the base *as
  it was when the run started*. If `main` moves later, the tested merge may differ from the final
  merge; the ruleset does not require branches to be up to date. Re-run the tests (or update the
  branch) before merging if `main` changed. This cannot be fully verified from the API.
- **Edit and delete metadata.** An edited verdict is detected only by `updated_at` differing from
  `created_at` (treated as invalid even if the edit was harmless). GitHub's REST API exposes no edit
  history, and a **deleted** comment simply disappears: deleting a newer verdict would make an older
  one the newest again. Only the owner can delete owner comments; do not delete verdicts.
- **Claim publication time** is bounded by the claim run's `updated_at`; if GitHub updates that field
  after completion, the check fails closed.
- **Ruleset bypass list** is not visible to the read-only status job; it was verified manually as
  empty and must not be changed.
- **Review identity.** The verdict is tied to the owner's account and the exact head SHA, not
  cryptographically to Codex.
- **B1 mitigation is partial, not identity separation.** While Claude works through the owner's
  GitHub identity, the `performed_via_github_app` check stops it from *creating* a valid verdict, but
  GitHub enforces nothing beyond that: the same identity can still **delete** an owner verdict
  (deletions leave no trace in the REST API), post an invalid verdict that blocks READY, and merge any
  PR whose required check passed. The check also relies on GitHub continuing to populate
  `performed_via_github_app` for app-made writes. Full separation needs a separate implementer
  account, owner approval required by the ruleset, and native PR reviews (migration stages B–E).
- The claim proves exclusivity per task, not which agent instance performed the work.
- **Specification PR scope is checked by people, not code.** `pilot-status` evaluates implementation
  PRs only, so a specification PR's file list is checked by the owner (step 2) and the reviewer. The
  ruleset still requires the PR, an approval and `unittest`.
- **App impersonation (GOV-001).** While a GitHub App holds the owner's user authorization, it can
  post comments as the owner (observed: `chatgpt-codex-connector`), and approvals or merges through
  it would be indistinguishable through REST. See "Owner authentication and App impersonation".
- **Null review state (GOV-002).** Codex sometimes completes a clean review without setting its
  finding flags (observed twice on PR #25, head `8017082`). The null-state rule then relies on the
  receipt's text and on the absence of Codex reviews for the head. The receipt's wording is not a
  stable interface, so an unclear receipt blocks rather than passes.
- **Reviewer-evidence provenance is checked by the owner, not code (GOV-002).** For specification
  and governance PRs the owner runs the fixed edit-provenance query; `pilot-status` does not. The
  query reads at most 100 comments, reviews and edits per item, so a longer PR or history blocks.
  A deleted comment leaves no trace in REST. Deletion cannot forge the state or a clean receipt,
  which must exist with Codex-only edit histories, but in the null-state path a deleted Codex
  review comment would escape condition 3; this residual risk is not resolved here.
