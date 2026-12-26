# Design loop

Start with the [Phase 2 workspace controller](#phase-2-workspace-controller) for the Truecanvas handoff in [the master plan](MASTER_PLAN.md). The [Phase 1 proofs](#phase-1-proofs) verify the editor and OS sandbox independently. The [earlier Penny pilot](#try-the-pilot) still uses the file workflow.

**Scope.** The three Penny editions cover the original design, clearer labels and added overview guidance. The offline pilot exercises real browser interactions with scripted synthetic responses and mock accounts. The results test the workflow and scoring arithmetic. They cannot predict human behavior. The supervised host and SDK paths are implemented for Penny and still require live verification. See [the audit follow-up](VERIFICATION.md).

## Install

Use Linux, Python 3.12, SQLite 3.38+ with JSON, Git, Node 22.12+ and npm. The build uses `prlimit` from util-linux. Use an unprivileged account. Install Chromium system libraries in the environment ahead of time.

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --require-hashes -r requirements.lock
python -m pip install --no-build-isolation --no-deps -e .
npm ci --prefix browser
npm ci --prefix templates/react
(cd browser && npx playwright install chromium)
design-loop doctor --offline
```

The editable install reads prompts, templates, fixtures and worker code from the checkout. The worker prefers Playwright's locked browser. On Linux with system Chromium and ffmpeg it can use those binaries if the browser download is unavailable. To choose an executable explicitly, set `DESIGN_LOOP_CHROMIUM_PATH`. Check the reported browser version and pin status. A different font renderer or browser can fail visual QA. Inspect evidence before changing any reference.

## Phase 2 workspace controller

The [operator skill](.agents/skills/design-loop/SKILL.md) walks through the supervised Penny handoff. Run the commands below from an editable checkout. The fixture uses synthetic approvals and fixed worker replies. It never calls a model or publishes a build.

```sh
design-loop init --project penny-workspace --brief examples/profile/brief.yaml
design-loop start penny-workspace --offline --source-ref fixture:penny --study examples/profile/study.yaml --json
```

The start command returns exit 3 at `AWAITING_CLARIFICATION`. The engineer has asked which tab Edit Profile should open. Reopen the run from another process using the returned run ID. The question stays open through a pause or restart.

```sh
design-loop status RUN_ID --json
design-loop inbox RUN_ID --json
design-loop schema ClarificationRequest --json
```

For this demonstration only, use the synthetic resolution below. Replace `N` with the current revision and `UUID` with a fresh request ID. Repeat an identical request after a lost response. Changed inputs or an obsolete revision return exit 4.

```sh
design-loop answer RUN_ID CLR-001 --file examples/profile/workspace-answer.json --expected-revision N --request-id UUID --json
```

The controller saves the answer and new interaction specification in one transaction. The engineer returns a handoff tied to the specific design, resolution and spec. Exit 0 with a handoff ends this demonstration in `IMPLEMENTING`. Building the product and verifying the affected interactions belong to Phase 3. The sample answer carries no authority on real projects.

### Execution and recovery

- Add `--sandbox-jobs` to the start command on a host with the [Phase 1 prerequisites](#phase-1-proofs). This runs the fixed job commands inside isolated shells. Missing containment blocks the run with exit 5. The response includes the run ID and reason. Restore the missing capability and use `resume` with the current revision and a new request ID. Without the flag, only the bundled trusted fixture runs locally. Both modes keep general untrusted dispatch disabled.
- The job CLI reads its authorized canvas and emits one bounded proposal. Its role, lease, attempt, base and allowed operation come from controller state. The controller validates the document again and commits only the typed result. This flow uses `design.submit`, `clarification.ask`, an explicit answer, and `prototype.submit` for a handoff. The designer can stage layout proposals in the client. Phase 1 tests layout acceptance separately. There is no general file import or arbitrary code publication in the handoff.
- `pause`, `resume`, `cancel` and `answer` require the current revision and a UUID. A busy writer holds the project lease. Read status again after it releases the lease. Use `--branch NAME` for a separate run on an unused branch. Use `design-loop schema --json` for the contract bundle.
- On first open, schema migration 4 preserves previous histories and marks migrated runs read-only. Unfinished legacy runs become blocked, with their original phase and reason in history. Save a backup before upgrading. A migrated screenshot or a file copy supplies no evidence of a tested workspace build. The earlier pilot commands remain available for new compatibility runs.

## Phase 1 proofs

After installation, run these commands independently. They require no model credentials, account, project directory or external publication.

| Command | What it checks |
|---|---|
| `design-loop canvas proof --json` | Generate the two Penny artboards, simulate a coordinate change, parse it with Truecanvas and verify a single accepted revision after retry and database reopen |
| `design-loop canvas proof --editor --json` | Use Chromium and the real local editor to check both viewports, save a fixture change in one frame, drag the mobile frame and reopen in a fresh editor |
| `design-loop sandbox probe --json` | Check the imported-build boundary, then run fixed designer and engineer shell probes with disposable canaries |
| `design-loop doctor --phase1 --json` | Run both the real editor and sandbox checks and report the results separately. Exit 5 if either is unavailable or fails |

**Canvas scope.** The [manifest](examples/profile/design/canvas.json) supports the signed-in account overview at 1440 × 900 and 390 × 844. The adapter emits literal frames named by stable ID. It parses edits without executing submitted TSX and compares the entire source outside the two position attributes. Only the controller can accept a proposal. It checks the job, iteration, revision, lease, pause state and base document in SQLite. Accepted coordinates survive a database reopen inside the proof. The test discards the temporary database and both editor copies on exit. The checked-in manifest stays unchanged.

**Execution boundary.** The editor test runs only bundled, trusted code. It copies the fixture into a private workspace, uses separate Vite and Truecanvas entry points and confines browser traffic to the two local services. A process-local HTTP guard for Truecanvas 0.8.0 requires a fresh capability and limits commands to selection and frame placement. The test checks denial of Git, MCP, resizing and file opening. Recheck the guard before upgrading Truecanvas. The production entry point and participant browser do not launch the editor.

**Sandbox requirements.** Use an unprivileged Linux account with Bubblewrap, Bash, Node, `prlimit`, user namespaces and a delegated cgroup v2 subtree. Set `DESIGN_LOOP_BUILD_CGROUP` to its absolute path under `/sys/fs/cgroup` with CPU, memory and process controllers enabled. The probe requires memory and swap limits and process-tree cleanup via `cgroup.kill`. If the prerequisite probe fails, no authoring shell starts. A successful editor proof alone cannot establish OS isolation. These commands never enable untrusted agent dispatch.

Run the default regression suites with `python -m pytest -q` and `npm --prefix browser test`. For strict integration checks on a provisioned runner use the following command. An unavailable sandbox fails the strict check.

```sh
DESIGN_LOOP_CANVAS_E2E=1 DESIGN_LOOP_AUTHORING_E2E=1 python -m pytest -q \
  tests/test_canvas.py tests/test_phase1.py tests/test_authoring.py tests/test_job_cli.py tests/test_workspace.py
```

### GitHub Actions verification

[Sandbox verification](.github/workflows/sandbox-verification.yml) runs on pushes to `phase1-truecanvas` and `phase2-controller` and on relevant pull requests. It also supports manual dispatch once the workflow is on the default branch. On Ubuntu runners that restrict unprivileged user namespaces, the workflow loads a temporary AppArmor profile that permits namespace creation for a root-owned copy of Bubblewrap. The host-wide restriction stays in place. Each run requests a temporary systemd service with delegated CPU, memory and process controllers. The service runs as the checkout owner with privilege escalation disabled. Its [verification script](scripts/verify-sandbox.sh) keeps the controller in a separate leaf so the probes can create and clean up bounded child cgroups.

Check the `workspace-isolation-*` artifact for the combined editor and sandbox capability report, strict sandbox and workspace handoff test results and service log. A missing controller or failed probe blocks verification. The workflow requests read-only repository access and never enables untrusted agent dispatch.

## Try the pilot

```sh
python scripts/pilot.py --mode supervised
```

The script creates a new private project, supplies the demonstration answer and scripted review decisions, tests two releases and runs a separate holdout. It prints each checkpoint and the final HTML path. Other fixture modes are `autonomous`, `creative_director` and `research_only`. Each invocation gets a new project unless you pass `--project NAME`.

To make the decisions yourself, run the following commands individually. Replace RUN_ID with the ID from start. Exit code 3 means the controller saved a checkpoint and is waiting for intervention.

```sh
design-loop init --project penny --brief examples/profile/brief.yaml --config config/defaults.yaml
design-loop start penny --offline --mode supervised --study examples/profile/study.yaml
design-loop inbox RUN_ID
design-loop answer RUN_ID CLR-001 --file examples/profile/resolution.json
design-loop report RUN_ID --open-index-path
design-loop review RUN_ID --action continue --reason "Retest clearer section labels"
design-loop review RUN_ID --action select --reason "Check the qualifying revision on a fresh panel"
design-loop status RUN_ID --json
```

The first wait is the designer question about which profile section opens. The designer may revise the rationale and attribution in the sample answer. The supported behavior, screens and checks remain those in `examples/profile/resolution.json`. A different behavior requires new interaction checks and an implementation. In director mode provide `--direction labels` or `--direction overview` with a continuation. Labels change the section names. Overview adds guidance and retains the original labels. For supervised redirection, use `--action redirect --direction overview --protect section-labels`. Repeat `--protect` to preserve the dashboard, employer, overview copy or section labels. A conflicting direction is rejected. Each continuation creates a separate Git commit and design ID. In research-only mode pass `--source-file fixture:penny` and use a fresh project. To fork a frozen iteration in the same project pass `--from-iteration ITERATION_ID --branch NAME`.

Every command accepts `--json`. For automated mutations of existing runs also pass `--request-id UUID --expected-revision N` using the revision from the latest status. Replay a lost request with the original arguments. For a different action, read a fresh revision and allocate another request ID. Codes are 0 for success, 2 for invalid input, 3 for intervention, 4 for conflict and 5 for execution failure. Use `--help` for command flags. Pause and cancel can queue while the writer is busy. The controller checks signals at phase and session batch boundaries, so already running work may take time to finish. Inspect `queued_control` in status. Resume observes retry deadlines. A pending review still needs a decision.

## Inspect evidence and recover

The default project root is `projects/`. Set `DESIGN_LOOP_PROJECTS` to choose another private directory. Each project contains a ledger, offline file inventory, prototype Git objects, command receipts and a run-level index. Open the returned HTML path locally. Per-iteration directories contain the design snapshot, interaction specs, build digests, QA measurements, traces, screenshots, recordings, session proof, reports and manifest. Holdout evidence lives in a separate validation directory. Keep raw artifacts private.

To rebuild a tested version in an empty directory, read its commit from the index and its edition from the exported design-loop.json. Replace COMMIT and the project name below.

```sh
mkdir -p scratch/rebuild
git -C projects/penny/prototype archive COMMIT | tar -x -C scratch/rebuild
(cd scratch/rebuild && npm ci && PENNY_VERSION=$(node -p "require('./design-loop.json').edition") npm run build)
```

Back up at a stopped checkpoint. Restore to a fresh project root outside the active project tree to avoid duplicate run IDs.

```python
from design_loop.storage import Ledger

with Ledger("projects/penny") as project:
    project.backup("backups/penny")
with Ledger.restore("backups/penny", "restored/penny") as restored:
    restored.artifacts.verify()
```

Set `DESIGN_LOOP_PROJECTS=restored` before resuming the restored run. If a controller was killed, wait for its lease to expire. Inspect status and use `resume` to reconcile. A damaged inventory, changed bundle or missing evidence needs inspection. Never substitute a passing score.

Use `design-loop verify RUN_ID` to check the sealed files, Git tags, candidate inputs and recorded scores for every reported iteration. This also lists the number of retired files. A restored project must retain the separate prototype Git repository. Existing runs without the required evidence seals cannot acquire them by revisiting a review. Preserve those runs as historical records and start a fresh study.

Run `design-loop purge-expired RUN_ID` for project-wide retention maintenance. The default 30-day clock starts at closure. The command records expiry before deleting eligible recording files and refreshes the history pages. Keep the private backups on an appropriate retention schedule too.

## Supervised host workflow

Use the approved Penny source, a designated disposable destination and a separate identity for each host role. Run `doctor --live` for a capability report. Without explicit `--probe-model` it sends no model request. The optional vision probe is billable. After a supervised disposable run, `doctor --live --probe-model --proof-run RUN_ID` checks that run's local evidence, model response, configured prices and isolation capability. A prior export alone cannot prove the current connector session is authenticated.

1. Configure `DESIGN_LOOP_MODEL`, `OPENAI_API_KEY`, `DESIGN_LOOP_MODEL_MAX_INPUT_TOKENS`, `DESIGN_LOOP_INPUT_USD_PER_MILLION` and `DESIGN_LOOP_OUTPUT_USD_PER_MILLION` through the operator environment. Set a cost cap in the project YAML. Calls with a cap require a bounded price estimate. `--offline --agent-adapter sdk` uses the local Penny design with **billable** participants. The default `--offline` run uses scripts.
2. Supply `DESIGN_LOOP_PAPER_DESTINATION` before the capability job. Set `DESIGN_LOOP_PAPER_PROBE_SOURCE` only for an approved disposable whole-file probe. Initialize a separate project and start with `--mode supervised --source-file FILE_ID` and the study. Omit `--offline` for host work. The CLI coordinates authenticated connector operators. It has no direct connector login or unattended write path.
3. Provision distinct SHA-256 verifiers in `DESIGN_LOOP_HOST_<ROLE>_TOKEN_SHA256` for the controller, designer, QA and researcher roles. Inject the corresponding secret as `DESIGN_LOOP_HOST_TOKEN` only in the designated operator process. Keep the ledger and environment private. These are local operator checks within a trusted workspace.
4. Inspect `inbox`. Claim with `claim RUN_ID --job JOB --actor ROLE`. Use the returned work order and evidence schema to perform only the assigned operation. Submit with `submit RUN_ID --job JOB --actor ROLE --attempt N --file RECEIPT.json`. The receipt contains version 1, job, attempt, input_revision, actor, kind and evidence. Copy those identifiers from the claim and set kind to the work order's kind. For semantic judgments, send only the blinded work order to each reviewer.
5. A native copy requires demonstrated whole-file capability and disposable copy equivalence. If the connector only duplicates nodes, wait for the manual-copy request. Duplicate the entire file in the approved destination with the requested name, then use `attach-copy RUN_ID --file-id CHILD --destination DESTINATION`. The QA operator must verify the child and unchanged parent. Reconcile lost receipts before repeating any write. Only approved child text changes are allowed. The host records inspected JSX and screenshot bytes. The calibrated template is tested against the approved Paper renders. Uploaded JSX is retained for inspection.
6. For an uncertain model charge, check the provider statement. Use `reconcile-cost RUN_ID --charge ID --provider-ref REF --actual-microdollars N --reason REASON` only after verification. Unknown charges retain their reservations. A null cap allows spending and does not imply zero cost.

Untrusted source compilation requires Linux, bubblewrap and a delegated writable cgroup v2 subtree with CPU, memory and process controls, optionally identified by `DESIGN_LOOP_BUILD_CGROUP`. The probe tests private mounts, host socket and network isolation, and process-tree limits. Failed probes disable imported builds. The shared offline Chromium worker also rejects imported bundles. The trusted fixture path remains available.

## Tests

```sh
python -m pytest
npm --prefix browser test
DESIGN_LOOP_E2E=1 python -m pytest
design-loop doctor --live
```

The last command reports blockers when live prerequisites remain unverified. It does not send prompts, expose keys or mutate the Paper workspace. See [the operator skill](.agents/skills/design-loop/SKILL.md) for review and handoff instructions.
