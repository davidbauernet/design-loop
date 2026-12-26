---
name: design-loop
description: Run the local Penny workspace pilot, inspect a design clarification and resume through the approved implementation handoff.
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

## Resolve a clarification

Present the pending clarification with its source revision, uncertainty and alternatives. Carry forward the exact decision and rationale from the authorized designer or human. Leave critical questions pending until the controller accepts an answer. Unrelated work may proceed through the actions listed by the controller.

The operator answer supplies the approved `destination` and `rationale`. The controller binds them to the question and records the `ClarificationResolution`. The following answer file is specific to the offline Penny demonstration.

```bash
design-loop answer RUN_ID CLR-001 --file examples/profile/workspace-answer.json --expected-revision N --request-id UUID --json
```

The Phase 2 workspace run stops at the implementation handoff after the answer. Report that checkpoint and any open work. A synthetic fixture decision provides no evidence of implementation, QA, study results or human approval.

## Recover or stop

Read the fresh run revision before each existing-run mutation and use a new request ID for a new action. Substitute the returned run ID and revision and a UUID in the examples.

```bash
design-loop pause RUN_ID --expected-revision N --request-id UUID --json
design-loop resume RUN_ID --expected-revision N --request-id UUID --json
design-loop cancel RUN_ID --reason "Operator stopped the pilot" --expected-revision N --request-id UUID --json
```

For a lost response, retry with the same request ID, revision and payload. Exit 3 indicates a checkpoint. On exit 4, inspect fresh status and inbox before issuing a different request. Keep the study and other jobs' artifacts outside participant inputs.

## Existing runs

Continue a legacy run using its recorded inputs and the legacy commands in the operator guide. Preserve its original evidence and reuse the pinned prompt version. For a live legacy request, check `design-loop doctor --live`, report outstanding blockers, and follow the authorized supervised handoff. Keep participant materials blinded and settle uncertain effects before issuing another write.
