---
name: openspec-stack-apply
description: Apply an OpenSpec change in one session with one tested gh stack layer per implementation group, publish PRs ready for review, and batch review feedback. Use when the user wants an OpenSpec change implemented as stacked PRs.
---

# OpenSpec Stack Apply

Implement the change in this session, building one tested layer per implementation group.
Publish the stack ready for review, handle automated review feedback, then hand the PRs to
the user for external review. Local LLM review is opt-in.

## Run to completion

A user's invocation of this skill is an explicit request to implement the whole
change as stacked PRs, one PR per group. It meets repository rules that allow
multi-group work on explicit request. Output such as "stop after the assigned
group" describes the default single-group mode, not this run. A narrower scope
set by the user still binds, as do all other repository rules. If the repository
forbids stacked work, or the user did not ask for stacked PRs, ask first.

A group is **eligible** when it is in the user's scope, its prerequisites are
met, and repository rules allow working on it now. If the repository requires
groups to be completed in order, stop at the first blocked or incomplete group
instead of skipping it.

Work in one turn until the stack is published and review handling below is done.
Setup, a commit, or a finished layer is not a stopping point. End the turn early
only when:

- the next step needs the user's answer and no eligible group remains;
- a tool or access failure persists after the handling in "Before starting";
- a step below says to stop;
- the review wait limits below are reached.

Leave blocked tasks unchecked and list them in the handoff. If a check fails
because of this change, fix it. If it looks unrelated, rerun it once; if it
still fails, continue only where repository rules allow. Report it as failed and
do not bypass a required publication gate.

Before you end the turn, reread the tasks file. If an unchecked task is in an
eligible group, keep working. When told to continue, do the same.

## Before starting

1. Select the named change, an unambiguous one from context, or the sole active
   change in `openspec list --json`; otherwise ask.
2. Run `openspec status --change "<change>" --json` and
   `openspec instructions apply --change "<change>" --json`. Read every
   `contextFiles` path, repository agent instructions, and required checks.
   If apply is blocked, report the prerequisite and stop.
3. Check `gh auth status` and `gh stack --version`. If the extension is missing,
   ask the user to run `gh extension install github/gh-stack`.
   Enable `git config rerere.enabled true`. With several remotes, pass
   `--remote <name>` or ensure `remote.pushDefault`.
   If `gh` or `git` fails, handle it by cause:
   - Transient network error: retry.
   - Sandbox restriction on an authorized command: request escalation once, if
     the harness allows it. Respect a denial. A sandbox can make a valid token
     look invalid, so this applies to `gh auth status` too.
   - Expired or invalid credentials: ask the user to reauthenticate.

   `rerere` is optional: if enabling it fails, continue without it.
4. Require a clean working tree; preserve user changes and ask if it is dirty.
5. Resume an existing stack with `gh stack view --json`: reuse its layers and
   resume at the first layer with an unchecked assigned task. Check the existing stack once
   before extending it; reopen tasks whose behavior is broken or unverified.

Read the proposal, design, and specs once. Identify which group owns each rule
and which later groups extend earlier behavior. Pin preserved APIs, constants,
and formats with tests in group 1. Keep these notes brief; use the tasks file
for completion markers and PR bodies for validation details.

**Preflight before the first implementation layer:** run
`openspec validate "<change>" --type change --strict --no-interactive`.
Inspect the exit status and every diagnostic; unrelated green checks do not
prove strict validity. Map pending groups to observable acceptance checks and
identify any unresolved decisions *per group*. Escalate genuine product choices,
leave affected groups pending, and continue independent groups whose contracts
are settled when repository policy permits. Fix only behavior-neutral formatting
and delta-syntax errors in the change's spec files, without changing requirement
meaning. If policy requires a separate planning/documentation PR, create it
when authorized; pause only the groups that depend on its changes until it
merges. Do not publish the stack as ready while strict validation is failing.
Never rewrite approved requirements or completed tasks to pass preflight.
Then start or resume the first eligible unfinished layer in the same turn.

## Build the stack

Treat each top-level task section as one group and plan layers in task order. Identify the observable behavior each implementation
group delivers and the contracts it consumes from earlier groups. Attach a
verification-only section to the layer it checks, or to the top layer for
cumulative checks. Give it a separate layer when its tests warrant independent
review, or when repository rules limit each PR to one numbered group. Track its original task IDs and mark them complete after the checks pass.
List attached task IDs in the owning PR body so a resumed run can recover the mapping. Name newly created group branches `<change>/<n>-<group-slug>`. When reusing an existing branch for the bottom layer, keep its current name.

Visit planned layers in order, skipping a layer only when all its assigned tasks
are complete, including attached verification tasks.

1. If the layer exists, check out its branch with `gh stack checkout <branch>`.
   For the first layer, reuse the current worktree and branch when the branch is
   intended for this change, is clean, and is based on `<trunk>`. Exclude
   detached HEAD, trunk itself, branches belonging to another stack or PR, and
   branches with unrelated commits. Inspect the diff and PR target before
   adoption; preserve unrelated work. Adopt a suitable branch with
   `gh stack init --base <trunk> <current-branch>`; do not create a duplicate
   bottom branch. If there is no suitable branch, create the first layer with
   `gh stack init --base <trunk> <branch>`. For each
   later layer, create its child branch with `gh stack add <branch>`. `<trunk>`
   is a local branch name such as `main`, not `origin/main`. Pass explicit
   branch names to avoid prompts. Exit 9 means Stacked PRs are unavailable:
   report it and stop.
2. For a reproducible bug, run a focused regression test before changing
   production code. Confirm it fails on the reported behavior, then run it
   again after the fix.
   Complete this layer’s pending tasks and test its rules, including prose constraints
   and interactions with earlier groups. Choose cases that distinguish the
   required behavior from plausible shortcuts.
3. Run the required checks for the stack so far and fix failures.
   Use the repository's check command if available. Validate each layer against
   its actual PR base: the selected remote's freshly fetched trunk ref (or its
   pinned base SHA) for the bottom layer, and the immediate parent for each
   child. Verify bases again after restacking; do not replace per-layer checks
   with a cumulative top-layer check.
4. Mark completed tasks `- [x]` and commit code, tests, and task updates together.
   Leave tasks needing unavailable stakeholder decisions or external results
   unchecked; continue with other groups only if they are eligible.
5. Start the next eligible layer in the same turn. A commit is not a handoff. After the
   last layer, go to "Publish ready for review".

When a resumed edit changes a layer beneath existing branches, restack and
rerun checks on the affected layers. Use the same procedure when a later group
exposes an earlier defect on its owning layer:
`gh stack checkout <branch>`, commit, `gh stack rebase --upstack`, rerun checks,
then `gh stack top`. On exit 3, resolve unambiguous conflicts, `git add`, and
`gh stack rebase --continue`; otherwise abort and ask. Ask about spec conflicts
rather than changing the required behavior to fit the implementation.

## Publish ready for review

1. Perform a bounded **cross-layer integration self-review** against the
   approved contracts and cumulative stack diff. Follow interactions where
   one layer consumes or changes assumptions established by another, and
   identify plausible failures that individual layer tests could miss.
   Select risk areas from the actual requirements and changes, not a fixed
   checklist or evaluation fixture. For confirmed findings, identify the
   owning layer, add a distinguishing regression test where appropriate,
   fix there, restack, and rerun checks. Summarize checked interactions,
   executed checks, and remaining limits in the top PR body and handoff.
   This does not replace independent review or require a reviewer subagent
   unless the user opts in.
2. Run repository checks and repeat
   `openspec validate "<change>" --type change --strict --no-interactive`
   on the final contents. Inspect each layer's diff against its parent to
   confirm it contains only its own changes and remains understandable.
3. Run `gh stack submit --auto --open`. This creates PRs ready for review;
   this invocation authorizes publication without another
   readiness confirmation. Merging and archiving remain with the user.
4. Use `gh pr edit` to give each PR its group title and a concise body explaining
   the behavior, dependency on the PR below, and tests/checks run. Link the
   relevant OpenSpec artifacts so an external reviewer can find the contract.
   Include the step 1 self-review summary in the top PR's body.

## Batch review feedback

Use one monotonic ten-minute deadline for the entire pushed stack. Snapshot each
PR's head, checks, statuses, and configured review sources before waiting.
Run listeners concurrently and nonblocking, consuming stdout and stderr, so
all PRs can be monitored and reconciled during the same window. Subscribe to
`com.github.pull_request.check_suite.status.changed.v1`,
`com.github.pull_request.review.submitted.v1`, and
`com.github.pull_request.head.changed.v1`; state changes may also be useful.
Use `gh event listen --resource <PR URL> --event <event-type> --follow --timeout <remaining>`
with repeated `--event` flags. Where streaming is unavailable, use bounded
one-shot waits or polling: `stacked-pr-feedback`'s `scripts/pr_status.py --stack <top> --wait --timeout <remaining>`
polls the whole stack and also serves as the periodic reconcile read. GitHub CLI 2.105.0 or later and account access are
required; unsupported commands or 403 responses trigger polling fallback.

Events prompt a fresh read, not a conclusion. Reconcile all heads, checks,
statuses, conversation comments, and configured review sources periodically
(every 30–60 seconds), even while listeners work: some updates emit no event.
Read again after attachment, reconnection, each event, and on every exit or
timeout. Invalidate evidence for changed heads. Never restart the shared
clock for a PR, event, or reconnection. Stop early when all configured analyses
are terminal; cancel listeners and clean up on completion or failure. Exit 8
means the listener timed out, not that analysis passed or the PR failed.
`pr_status.py --wait` exits 9 when it settles with unhandled feedback from
people; every wait, however it ends, is followed by a feedback collection.
Subscriptions can persist after exit and are limited; clean up only those
created and owned by this run when appropriate. Report pending or unavailable
analysis distinctly; neither is a clean result.

Use `stacked-pr-feedback` in **auto** mode to collect and triage the stack's
feedback, fix confirmed in-scope defects on their owning layers, restack, check,
push, and reply in one batch. This workflow authorizes those fixes and replies.
Use its local LLM review mode only if the user requests it. Give the reviewer
the spec path, base and tip commit IDs, and the cross-layer contracts to inspect. If the skill is
unavailable, report feedback handling as pending.

Use the repository's configured tools for review findings not posted as GitHub
comments. Include them in the same ownership and triage process, deduplicated
by source identifier. Report their dispositions and any access limitations.
Reply to demonstrably incorrect findings with evidence. Spec changes,
unresolved product decisions, and conflicting requirements wait for the user;
do not suppress them to make a check pass.

After fixes, check analysis at the new heads. Allow up to two repair batches;
then report anything still open or pending. Repository-required checks and
reviews still apply, but this workflow adds no independent-review gate.

## Handoff

List PRs bottom to top with their dependencies, checks, review findings fixed,
and outstanding decisions or results. Report review status at the heads actually
analyzed, including heads invalidated by restacking. Give the user the PR links
for their external review and leave the top branch checked out. When the user
returns review findings, use `stacked-pr-feedback` to handle them across the
stack under the authorization given in that request.
