---
name: design-loop
description: Run the local Penny workspace pilot, inspect a design clarification and verify the build and review blinded research evidence.
---

Work from the repository root after installing the locked dependencies in the operator guide. Use the controller CLI for durable changes. Read a run's status and inbox before acting.

## Start an offline workspace run

Use an approved product brief, creative brief and study. The explicit source reference selects the v3 lifecycle for the Penny fixture.

```bash
design-loop init --project penny --brief examples/profile/brief.yaml
design-loop start penny --offline --source-ref fixture:penny --study examples/profile/study.yaml --json
```

Use the returned run ID.

```bash
design-loop status RUN_ID --json
design-loop inbox RUN_ID --json
design-loop schema ClarificationResolution --json
design-loop schema --json
```

The fixture exercises source verification, a disposable working revision, durable job handoff and recovery. For an authoring sandbox exercise, pass `--sandbox-jobs` at start on a host where `design-loop sandbox probe --json` passes. If the probe fails, surface its reported blocker and keep sandboxed dispatch disabled.

The default is supervised. For research only, start with `--mode research_only` and an explicit source. Inspect coverage and exclusions before interpreting scores. For `--mode autonomous --sandbox-jobs`, supply only authorized answers and inspect any policy hold. An automatic choice may start reserved validation. For `--mode creative_director`, review both proposed editions with the operator before a choice.

## Resolve a clarification

Present the pending clarification with its source revision, uncertainty and alternatives. Carry forward the exact decision and rationale from the authorized designer or human. Leave critical questions pending until the controller accepts an answer. Unrelated work may proceed through the actions listed by the controller.

The operator answer supplies the approved `destination` and `rationale`. The controller binds them to the question and records the `ClarificationResolution`. The following answer file is specific to the offline Penny demonstration.

```bash
design-loop answer RUN_ID CLR-001 --file examples/profile/workspace-answer.json --expected-revision N --request-id UUID --json
```

In supervised and director runs the answer ends at the implementation handoff. Confirm the destination matches the approved references before proceeding. The Penny exercise requires Personal Information from the overview and the current tab from each section.

## Build and verify

Read the current revision and use a fresh request ID. Add `--repair-drill` to the build only for an explicit exercise of the 8 pixel regression and its repair.

```bash
design-loop build RUN_ID --expected-revision N --request-id UUID --json
design-loop verify RUN_ID --json
```

Report the verified commit, gate outcomes and evidence paths for each attempt. If blocked, inspect the reason and latest QA before resuming. Treat `TESTING` as readiness for a study. Keep synthetic approvals distinct from human decisions and study results.

## Study and review

From `TESTING`, run the approved offline study. Keep reserved profiles and scoring inputs private. At `AWAITING_REVIEW`, check the reported coverage, scores, excluded attempts and linked evidence.

```bash
design-loop study RUN_ID --expected-revision N --request-id UUID --json
design-loop report RUN_ID --open-index-path --json
design-loop report RUN_ID --finding FINDING_ID --json
```

Use the current review ID and run revision to import feedback from the matching tested page. Preview a brief before explicitly submitting it to the designer. Preserve the distinction between imported display names, operator actions and measured findings.

```bash
design-loop feedback RUN_ID --target REVIEW_ID --file Penny.comments.json --finding FINDING_ID --expected-revision N --request-id UUID --json
design-loop report RUN_ID --threads THREAD_ID --json
```

Consult the operator guide for the submission and disposition formats. Only record a designer response supplied for that brief. Resolving a thread grants no approval to alter the tested build.

## Archive and revise

Obtain an explicit decision on the current review packet. Use its review ID and review revision for the target and the run revision for the command. Refresh both after changes. Continue only for the approved labels proposal on the answered discovery thread. Run build and study again on the new child. Present the retest and comparisons before selection.

```bash
design-loop review RUN_ID --action continue --thread THREAD_ID --change labels --target REVIEW_ID --target-revision N --reason "Retest the approved labels" --expected-revision N --request-id UUID --json
design-loop review RUN_ID --action select --candidate ITERATION_ID --target REVIEW_ID --target-revision N --reason "Select for independent validation" --expected-revision N --request-id UUID --json
design-loop archive list penny --json
design-loop archive show ITERATION_ID --json
design-loop archive compare PARENT_ID ITERATION_ID --json
design-loop archive play ITERATION_ID --frame overview-mobile --json
design-loop start penny --from-iteration ITERATION_ID --branch editorial --offline --study examples/profile/study.yaml --json
```

Select only the eligible winner authorized for validation. Report the pending holdout separately. An explicit finish decision closes development without validation. Fork on a new branch and preserve the parent's sandbox setting. During interrupted publication, resume from the recorded intent. Never move refs manually or substitute a current app for missing evidence.

## Validate the selected archive

At `VALIDATING`, confirm the selected iteration and remaining budget. The following command consumes the reserved synthetic profiles once. Run it only for an authorized validation. Keep development and validation results separate.

```bash
design-loop validate RUN_ID --expected-revision N --request-id UUID --json
```

Verify the run and inspect `validation.path` in the report. Report the outcome and coverage. Use resume for interrupted work. A missed target, critical issue or incomplete panel requires human review. Close only with an explicit finish decision against the validation review ID and revision. Never reuse the exposed panel.

## Recover or stop

Read the fresh run revision before each existing-run mutation and use a new request ID for a new action. Substitute the returned run ID and revision and a UUID in the examples.

```bash
design-loop pause RUN_ID --expected-revision N --request-id UUID --json
design-loop resume RUN_ID --expected-revision N --request-id UUID --json
design-loop cancel RUN_ID --reason "Operator stopped the pilot" --expected-revision N --request-id UUID --json
```

For a lost response, retry with the same request ID, revision and payload. Exit 3 indicates a checkpoint. On exit 4, inspect fresh status and inbox before issuing a different request. Keep the study and other jobs' artifacts outside participant inputs.

## Existing runs

Continue a legacy run using its recorded inputs and the legacy commands in the operator guide. Preserve its original evidence and reuse the pinned prompt version. For a live legacy request, check `design-loop doctor --legacy-host`, report outstanding blockers, and follow the authorized supervised handoff. Keep participant materials blinded and settle uncertain effects before issuing another write.


## Present the evidence and record direction

At a development review, target the current feedback revision for a walkthrough or a supervised redirect. Use the directions packet ID and revision for director actions. Treat these as alternatives. Require an explicit operator decision and rationale. Refresh status after each operation. Rejection leaves revision paused. A request for changes produces a new packet and invalidates prior choices.

```bash
design-loop walkthrough RUN_ID --file examples/profile/walkthrough.json --target REVIEW_ID --target-revision N --expected-revision N --request-id UUID --json
design-loop review RUN_ID --action redirect --direction overview --protect section-labels --reason "Explain the sections" --target REVIEW_ID --target-revision N --expected-revision N --request-id UUID --json
design-loop review RUN_ID --action choose_direction --direction labels --reason "Clarify section names" --target PACKET_ID --target-revision N --expected-revision N --request-id UUID --json
design-loop index RUN_ID --json
```

Keep the generated walkthrough and index local. Include the verified outcome, recorded and uncertain charges, exclusions and any missing isolation proof in the handoff.

## Inspect a supervised Fireworks trial

Read the Phase 7 runbook before any provider work. Use `design-loop doctor --live --json` for a nonbillable preflight. Fireworks identity is restricted to an approved manual GitHub Actions deployment. Keep ordinary workspace studies and validation scripted. Never change a deployment policy or request a paid session as part of verification.

For a restored trial, inspect `status`, `verify`, `report --open-index-path` and `index` with the run ID. Report the provider, pinned model, outcome, cap, settled charges and any uncertain reservations. One blinded participant provides protocol evidence only. Resume can seal an interrupted attempt. It cannot start a new paid session.
