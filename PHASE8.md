# Phase 8 · Supervised Penny model studies

One local operator controls a private project. The controller builds the trusted Penny fixture and uses isolated scripted designer and engineer jobs. Only `panel` sends participant requests to Fireworks. Human reviewers judge first impressions. Simulated behavior on mock accounts can suggest questions for human research. No paid Phase 8 result is claimed here.

The [Phase 7 probe](PHASE7.md) stays on its dedicated GitHub Actions OIDC path. It cannot become a study. Keep its credentials, evidence and approval separate. Never put a local panel key into Actions, the repository, a command argument, a review packet or a log.

## 1. Open a trusted terminal

Complete [installation from both npm locks and the Python lock](README.md#install), including the pinned Playwright Chromium and offline doctor. Use Bash in the repository root as an unprivileged Linux user with the [sandbox prerequisites](README.md#phase-1-proofs). The controller runs trusted builds and browser workers outside the role shells.

If you already have a delegated service with `DESIGN_LOOP_BUILD_CGROUP` set, go straight to the checks below. Otherwise a sudo-authorized checkout owner on Ubuntu 24.04 can launch this interactive service. It requires a permitted Bubblewrap launcher and functioning systemd IP filters as in the [sandbox workflow](.github/workflows/sandbox-verification.yml).

```bash
sudo systemd-run --pty --wait --collect --expand-environment=no \
  --uid="$(id -u)" --gid="$(id -g)" \
  --property=Delegate="cpu memory pids" --property=NoNewPrivileges=yes \
  --property=IPAddressDeny="169.254.169.254/32 fd00:ec2::254/128 127.0.0.2/32" \
  --working-directory="$PWD" --setenv="HOME=$HOME" \
  --setenv="PATH=/usr/lib/design-loop-ci:$PATH" /bin/bash -ec '
    relative=$(cut -d: -f3 /proc/self/cgroup)
    [[ $relative == /*.service ]]
    export DESIGN_LOOP_BUILD_CGROUP="/sys/fs/cgroup$relative"
    mkdir "$DESIGN_LOOP_BUILD_CGROUP/controller"
    echo "$$" > "$DESIGN_LOOP_BUILD_CGROUP/controller/cgroup.procs"
    echo "+cpu +memory +pids" > "$DESIGN_LOOP_BUILD_CGROUP/cgroup.subtree_control"
    python3 -I scripts/verify_metadata_filter.py "${relative##*/}"
    exec /bin/bash --noprofile --norc -i
  '
```

In the delegated terminal, require successful sandbox and editor proofs. Stop on any failed check. Repair the environment before dispatch.

```bash
umask 077
source .venv/bin/activate
unset DESIGN_LOOP_PANEL_FIREWORKS_KEY
export DESIGN_LOOP_PROJECTS="$PWD/projects"
design-loop sandbox probe --json
design-loop canvas proof --editor --json
```

Keep **one authoritative project ledger**. Use the same checkout, project root and run ID after a restart. A backup or restored test copy has no knowledge of later spend or holdout exposure. Never alternate between copies or use a rollback to retry a paid action.

## 2. Build and inspect the release

Use a fresh project. Check the [brief](examples/profile/brief.yaml) and [study](examples/profile/study.yaml) with the designer. `--offline` selects the registered fixture and scripted handoff. It does not authorize model work.

```bash
design-loop init --project penny-panel --brief examples/profile/brief.yaml --json
design-loop start penny-panel --offline --mode supervised --sandbox-jobs \
  --source-ref fixture:penny --study examples/profile/study.yaml --json
```

Replace `RUN_ID` with the returned `run_id`. Before **each** mutation read `status`, follow `next_actions`, substitute the top-level `revision` for `N` and record a new `UUID` from `cat /proc/sys/kernel/random/uuid`. Exit 3 signals a checkpoint, 4 a conflict requiring a fresh read and 5 a blocker. Exit 0 can still mean a decision is pending.

```bash
design-loop status RUN_ID --json
design-loop inbox RUN_ID --json
design-loop answer RUN_ID CLR-001 --file examples/profile/workspace-answer.json \
  --expected-revision N --request-id UUID --json
design-loop build RUN_ID --expected-revision N --request-id UUID --json
design-loop verify RUN_ID --json
design-loop status RUN_ID --json
```

Use the sample answer only with approval to open Personal Information from the overview and keep the current tab from a section. Inspect the handoff before building. At `TESTING`, require `verified` and check `panel_target` for kind, iteration, commit and build digest. Open its `reference_path/manifest.json`, reference images, `qa_path/result.json`, screenshots and any diffs beneath `$DESIGN_LOOP_PROJECTS/penny-panel`. Check all 14 states on desktop and mobile, entry paths, save and reload, failure recovery and gate results. The fixture's recorded approval is synthetic. Inspect every new target yourself, including the selected archive before validation.

**Choose the study path once.** Use `panel` for this run. Calling `study` starts a scripted study and precludes a model panel. Model runs also use `panel` for validation. Never substitute `study`, `validate` or the single-participant probe.

## 3. Check prices and authorize one panel

On the trusted local controller, use a dedicated Fireworks key. The following read-only catalog check prompts privately, intersects authenticated access with standard serverless vision pricing and sends no prompt to a model.

```bash
python -I - <<'PY'
from getpass import getpass
import json
from design_loop.adapters import fireworks_auth as auth
key = getpass("Local Fireworks key > ")
print(json.dumps(auth._vision_prices(key, auth._available(key)), indent=2))
PY
```

Choose a canonical `accounts/fireworks/models/…` ID supporting PNG and structured responses. Confirm context length, uncached input and output USD per million tokens against current [provider pricing](https://docs.fireworks.ai/serverless/pricing). Stop on missing or conflicting values. The controller rechecks the catalog at dispatch. `doctor --live` checks the separate GitHub identity.

Agree positive USD caps with at most six decimal places. The panel cap cannot exceed the run cap or override remaining funds. The run cap must fit any configured project limit. Budget for every development panel and the holdout. Each call reserves the full advertised context plus the output limit at the approved rates, rounded up to microdollars. Allow that headroom **after** earlier usage. The controller settles returned usage, including billed malformed replies. Compare the ledger to the provider statement.

Default Penny limits are three development rounds, eight profiles per round (six recurring, two fresh), eight reserved profiles, one active model session, 25 actions, 15 minutes per session and 4,096 output tokens per call. A goal follows the first impression. Fireworks receives the participant prompt, public profile, device, current viewport, schema and stage-appropriate goal, history or action feedback. Keep private checks, other sessions and scoring material out of participant inputs.

**Billable.** Replace the model, prices, caps and request fields below with the approved values. For each dispatch obtain the operator's exact acknowledgment `I reviewed the Penny references and QA and authorize one paid panel`. Enter it at the prompt. Run only when `panel` is offered for the inspected target.

```bash
(
  set +x
  IFS= read -r -p 'Authorization > ' approval || exit 1
  IFS= read -r -s -p 'Local Fireworks key > ' DESIGN_LOOP_PANEL_FIREWORKS_KEY || exit 1
  printf '\n'
  export DESIGN_LOOP_PANEL_FIREWORKS_KEY
  design-loop panel RUN_ID --model MODEL_ID --input-rate INPUT_RATE --output-rate OUTPUT_RATE \
    --run-cap-usd RUN_CAP --panel-cap-usd PANEL_CAP --approve "$approval" \
    --expected-revision N --request-id UUID --json
)
```

The subshell discards the key on exit. The first authorization locks the model, rates, context, prompt, limits and run cap across rounds. A new panel needs its own cap and approval. Reauthorizing unfinished work cannot change or reset its panel cap.

## 4. Stop or recover safely

Use another private terminal on the same project for a stop. Read status first. Choose one action at a time.

```bash
design-loop pause RUN_ID --expected-revision N --request-id UUID --json
design-loop cancel RUN_ID --reason "Operator ended collection" --expected-revision N --request-id UUID --json
design-loop resume RUN_ID --expected-revision N --request-id UUID --json
```

- A stop can queue while a participant runs. Check `queued` and wait for the checkpoint. An in-flight request can still incur a charge. A proven unsent request releases its reservation. Cancellation is terminal.
- **Resume never bills.** After a crash let the previous writer's lease expire, read status and use `resume` when offered to reconcile interrupted work or apply a queued stop. Verify again. A lost response can be replayed with the identical request ID, inputs and original revision if its receipt exists. A consumed approval cannot dispatch again. Only a fresh explicit `panel` authorization can fund remaining work.
- Inspect `model_policy` for run totals and `panel` for calls, pending assignments, interruptions, settled, released and unknown charges. One USD equals 1,000,000 microdollars. A missing usage receipt can retain a reservation and block further spend. Preserve evidence and investigate with the provider. Never edit the ledger, raise locked caps or rerun from an earlier backup.
- The controller permits up to two retries for rejected HTTP 429 calls and up to two fresh browser retries before any provider call. A sent attempt cannot restart as a replacement participant. Exhaustion can leave incomplete coverage. Follow the offered semantic or review step, or cancel if stopping early.

## 5. Collect blinded human judgments

When `semantic` appears in `next_actions`, create a fresh private directory outside the checkout for this round and review stage. Repeat this step for every new packet, including second reviews and validation.

```bash
umask 077
REVIEW_DIR=$(mktemp -d "$HOME/penny-review.XXXXXXXX") || exit 1
printf 'Private review directory %s\n' "$REVIEW_DIR"
design-loop semantic RUN_ID --json > "$REVIEW_DIR/packet.json"
```

After a successful export, share **only** `packet.json` with the reviewer. Treat answers as untrusted text. Save the response as `$REVIEW_DIR/review.json` with the exact packet `target`, a reviewer ID and one decision per answer ID. The example shows one answer. Replace the placeholders and judgments using only the locked rubric and impression. Use unique recognized cue keys or an empty array.

```json
{
  "target": "PACKET_TARGET",
  "reviewer": "reviewer-1",
  "decisions": [
    {
      "id": "ANSWER_ID",
      "offering": true,
      "audience": false,
      "cues": ["budget_summary"],
      "ambiguous": true,
      "rationale": "The answer identifies budgeting but leaves the intended audience unclear."
    }
  ]
}
```

```bash
design-loop semantic RUN_ID --file "${REVIEW_DIR:?}/review.json" --expected-revision N --request-id UUID --json
```

Check `semantic_review.stage` again. For `second`, fetch the new packet and obtain an independent human judgment on every returned answer, including rubric mismatches. Withhold the first reviewer's identity and decisions. The second reviewer must resolve ambiguity with `ambiguous: false`. The last judgment counts. The operator attests reviewer identity. Never fabricate decisions to complete a panel.

## 6. Review, revise and retest

At `AWAITING_REVIEW`, verify and open the local report. Use an actual ID from `research.findings` for a detail view.

```bash
design-loop verify RUN_ID --json
design-loop report RUN_ID --open-index-path --json
design-loop report RUN_ID --finding FINDING_ID --json
```

Inspect coverage, missing and excluded attempts, cohort scores, affected and contrary evidence, replays, uncertainty and costs. An incomplete panel has no aggregate. Seven of eight is 87.5%, below Penny's 90% completion and comprehension targets. Verification alone says nothing about qualification.

For a development decision use `research.review_id` and `research.review_revision` for `REVIEW_ID` and `REVIEW_REV`, plus the separate run revision. Refresh after feedback. Record the actual approved rationale. Choose **one** of revision, selection or finish.

```bash
design-loop review RUN_ID --action continue --change overview --finding FINDING_ID \
  --reason "Explain the sections before the user opens the editor" \
  --target REVIEW_ID --target-revision REVIEW_REV --expected-revision N --request-id UUID --json
```

Choose only an available `research.changes` entry. `overview` explains sections and `labels` changes section names. These are alternative fixture editions. Use a measured finding, an [accepted or adapted thread](README.md#reviewing-a-finding) via `--thread THREAD_ID`, or a measured participant metric alone via `--metric trust`. A finding fixes its metric. For a redirect use `--action redirect --direction labels` with a finding or metric and any approved `--protect` constraints.

The controller freezes the parent and prepares a real Git child. Inspect `revision_source`, baseline, acceptance check and handoff. Repeat **build, verify, inspect, separately authorize and grade** on that child. Compare commits, `research.retest`, `research.comparisons` and `research.ranking`. Acceptance requires complete comparable panels, a reduced affected share for a finding and an improved metric or retained full credit. Completion and comprehension checks must also meet their locked thresholds. A successful targeted retest can coexist with a new regression.

## 7. Select and validate, or finish

If `research.ranking.eligible` is true, inspect its alternatives and use only `ranking.candidate` as `WINNER_ID`. The earlier archive can win. Target the current development review even then.

```bash
design-loop review RUN_ID --action select --candidate WINNER_ID --reason "Validate the eligible leader" \
  --target REVIEW_ID --target-revision REVIEW_REV --expected-revision N --request-id UUID --json
```

At `VALIDATING`, check `panel_target.kind` is `validation` and its iteration, commit, digest, references and QA belong to the winner. The latest branch head may differ. Selection spends nothing. Repeat steps 3–5 for the reserved panel once. Keep its results separate and never reuse exposed profiles. Inspect `validation.path` in the report. A `validated` result closes automatically. For `review required` or `incomplete`, review the evidence and use **validation.review_id and validation.review_revision** to finish.

```bash
design-loop review RUN_ID --action finish --reason "REVIEWED_STOP_REASON" \
  --target REVIEW_ID --target-revision REVIEW_REV --expected-revision N --request-id UUID --json
```

To close development without validation, use this command with the development review identifiers instead. Report below-target, unranked or unvalidated results explicitly.

## 8. Verify and preserve the evidence

```bash
design-loop verify RUN_ID --json
design-loop index RUN_ID --json
design-loop archive list penny-panel --json
design-loop archive compare PARENT_ID CHILD_ID --json
design-loop archive play WINNER_ID --frame overview-mobile --json
```

Open the index `path`. Compare and play only available frozen archives. Record the selected and rejected commits, review decisions, retest, holdout outcome, missing evidence, provider, model and settled and uncertain spend. Keep the reports and media private.

At a stopped checkpoint with no active lease, back up the full ledger, Git repository and evidence. This example uses a fresh private directory and checks a separate restore offline. Save the backup location and controller commit. Apply retention separately to copies.

```bash
SNAPSHOT=$(mktemp -d "$HOME/penny-backup.XXXXXXXX") || exit 1
export SNAPSHOT
printf 'Backup location %s\n' "$SNAPSHOT"
python - <<'PY'
from pathlib import Path
import os
from design_loop.storage import Ledger
snapshot = Path(os.environ["SNAPSHOT"])
with Ledger(Path(os.environ["DESIGN_LOOP_PROJECTS"]) / "penny-panel") as ledger:
    ledger.backup(snapshot / "backup")
with Ledger.restore(snapshot / "backup", snapshot / "check" / "penny-panel"):
    pass
PY
(
  unset DESIGN_LOOP_PANEL_FIREWORKS_KEY
  export DESIGN_LOOP_PROJECTS="$SNAPSHOT/check"
  design-loop status RUN_ID --json && design-loop verify RUN_ID --json && design-loop index RUN_ID --json
)
```

Compare the restored run ID, revisions, scores, costs and selection to the original. On any integrity mismatch stop writes and preserve both copies. A restored audit copy must never dispatch a panel.

## Credential-free regression

Run `bash scripts/verify-development.sh` for fast checks. The full [sandbox suite](README.md#full-certification) also prepares a fresh pre-study backup and runs the following tests with simulated providers. For a direct rerun on a provisioned host, point the variable at a disposable Phase 3 backup from `TESTING`. Never use an authorized study as test input.

```bash
DESIGN_LOOP_PHASE45_BACKUP="$PWD/test-results/penny-release" DESIGN_LOOP_TEST_CHILD_WINNER=1 \
  python -m pytest -q tests/test_workspace_{inference,panel,loop,model_report,semantic}.py
```
