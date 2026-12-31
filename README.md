# Design loop

Use the [Phase 8 operator guide](PHASE8.md) for a supervised Penny study with model participants, blinded human scoring, revision, retest and independent validation. To rehearse the workflow without credentials, run the [Phase 6 exercises](#phase-6-modes-and-review) or [operate the scripted controller step by step](#phase-2-workspace-controller). [Phase 7](PHASE7.md) covers a separate one-participant probe. See the [master plan](MASTER_PLAN.md) for the milestones.

**Scope.** The three Penny editions cover the original design, clearer labels and added overview guidance. They use a trusted React fixture and mock accounts. Model observations can suggest hypotheses for human research. Scripted tests check the workflow and scoring arithmetic. Neither predicts customer behavior. The [earlier Penny pilot](#try-the-pilot) and [historical audit](VERIFICATION.md) cover the legacy file workflow.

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

The editable install reads prompts, templates, fixtures and worker code from the checkout. The worker uses the full Playwright Chromium build for headless QA to preserve fractional text widths. Install it with the command above. On Linux with system Chromium and ffmpeg it can use those binaries if the browser download is unavailable. To choose an executable explicitly, set `DESIGN_LOOP_CHROMIUM_PATH`. Check the reported browser version and pin status. A different font renderer or browser can fail visual QA. Inspect evidence before changing any reference.

## Phase 8 supervised model panels

Follow [PHASE8.md](PHASE8.md) from a fresh sandboxed supervised project. After a verified build, inspect the target references and QA before choosing `panel`. Each paid dispatch needs a local Fireworks key, confirmed model and token rates, separate panel and run caps and an explicit human authorization at the current revision. The controller stops for blinded `semantic` review when judgments are needed. A revision requires another build and a separate authorization. Selection can send an earlier winner to the reserved holdout.

Use one authoritative project throughout. `resume` cannot spend money. The local panel path is disabled in GitHub Actions. The regression suite uses a simulated provider and supplies no live panel results.

## Phase 7 supervised inference

The [Fireworks runbook](PHASE7.md) covers identity checks, model selection, cost approval and offline replay. Start with `design-loop doctor --live --json`. This verifies the Truecanvas editor, checks isolation and reports the current Fireworks configuration. Catalog verification requires an authorized GitHub Actions context. It never sends a model prompt. Local checks can therefore show a working editor alongside blocked identity or isolation. The separate Actions jobs check those capabilities on their own runners.

The `study` and `validate` commands remain scripted for the Truecanvas fixture. Pushes and pull requests have no Fireworks identity permission. A separately approved manual workflow can use a **single** blinded development participant on an isolated copy of the verified release. A run with this dispatch cannot start a panel, select a winner or use holdout profiles. Review the results with `status`, `report`, `verify` and `index`. Keep the project private.

## Phase 6 modes and review

Each exercise creates a private project and prints a JSON summary. The exercises simulate the operator on disposable data, run actual production builds and browser sessions, verify scores and regenerate the same index from an offline restore. Use the [step-by-step instructions](#phase-2-workspace-controller) for personal decisions.

```sh
python scripts/phase6.py --mode supervised
python scripts/phase6.py --mode creative_director
python scripts/phase6.py --mode research_only
design-loop sandbox probe --json
python scripts/phase6.py --mode autonomous --sandbox-jobs
```

For a manual run, add the mode to the Truecanvas start command with `--offline --source-ref fixture:penny --study examples/profile/study.yaml`. Use a fresh project or branch per run.

| Mode | Operator checkpoints |
|---|---|
| `supervised` (default) | Answer CLR-001, request a build and study, then review each report. Continue an approved thread, redirect to an available edition, select an eligible winner or finish with a reason. |
| `creative_director` | At the first discovery failure, open `directions.index` relative to the project root. Compare the two approved desktop and mobile previews. A new child requires an explicit choice. Rejection keeps the run open. Requesting changes creates a new packet with additional preview states. Finish to stop, or select a qualifying retest for validation. |
| `research_only` | Pin the registered fixture or use `--from-iteration ITERATION_ID --branch NAME` in its project. The controller builds in a private repository and reports coverage, exclusions and unknown behavior. It does not issue authoring jobs, publish a candidate or consume validation profiles. |
| `autonomous` | Requires `--sandbox-jobs` and working isolation at start and resume. Answer CLR-001 explicitly. The controller runs the scripted build and study, can apply the fixture's approved discovery-label revision, ranks eligible builds and dispatches a separate holdout after automatic selection. Review `automation_hold` or a failed validation before acting. Unavailable isolation or uncertain charges block execution. |

The automatic policy is specific to the scripted Penny fixture. Approved job clients run in isolated shells. Builds and browser checks run as the trusted operator. General agent dispatch, live model costs and unattended host operation remain unverified.

### Review and present

Use the latest `research.review_id` and `research.review_revision` for walkthroughs and supervised redirects. For creative actions, use `directions.target` and `directions.revision`. Every mutation also requires the current run revision and a fresh request UUID. Choose the appropriate action independently and refresh status after it.

```sh
design-loop walkthrough RUN_ID --file examples/profile/walkthrough.json --target REVIEW_ID --target-revision N --expected-revision N --request-id UUID --json
design-loop review RUN_ID --action redirect --direction overview --protect section-labels --reason "Explain the sections without renaming them" --target REVIEW_ID --target-revision N --expected-revision N --request-id UUID --json
design-loop review RUN_ID --action reject_directions --reason "Show more states" --target PACKET_ID --target-revision N --expected-revision N --request-id UUID --json
design-loop review RUN_ID --action request_changes --reason "Include the saved state" --target PACKET_ID --target-revision N --expected-revision N --request-id UUID --json
design-loop review RUN_ID --action choose_direction --direction labels --reason "Make the job destination explicit" --target PACKET_ID --target-revision N --expected-revision N --request-id UUID --json
design-loop verify RUN_ID --json
design-loop index RUN_ID --json
```

The [walkthrough example](examples/profile/walkthrough.json) mixes approved frames, a note, a metric, a decision and a brief excerpt. Set card coordinates in canvas units and list frame or card IDs in presentation order. Open `walkthrough.index` under the project root. Presentation controls step through the order and return to the original viewport. A feedback edit marks the prior tour as historical. Review material stays outside participant builds.

Redirects may add protections with repeated `--protect` flags for `section-labels`, `overview-copy`, `employer` and `dashboard`. A conflicting revision fails before publication. The controller freezes the tested parent before applying the authorized child change. The available proposals are the two bundled editions. A new concept needs new approved assets and behavior checks.

Open the local HTML file at `path` in the index command's JSON response. It links private evidence, decisions, comparisons, costs in microdollars, limitations and any reserved results. After restore, rerun `verify` and `index` to check the evidence and regenerate links in the new location. Keep the entire project private.

## Phase 6A independent validation

Run `python scripts/phase6a.py` to exercise a fresh scripted Penny project from the initial brief through validation. Add `--sandbox-jobs` on a provisioned host. To continue a completed Phase 5 exercise, use `python scripts/phase6a.py --phase5 PATH_TO_PHASE5_JSON` in the same project environment. This consumes that exercise's reserved panel. The drill interrupts collection after the first committed attempt, resumes with fresh browser contexts, rejects duplicate dispatch and verifies a restored backup.

For normal use, inspect the selection at `VALIDATING` and run the following commands with the current revision and a new UUID. Validation tests the exact selected archive, including when an earlier version wins. This supervised step uses the eight reserved synthetic profiles on the default Penny study. It does not rebuild the prototype.

```sh
design-loop status RUN_ID --json
design-loop validate RUN_ID --expected-revision N --request-id UUID --json
design-loop report RUN_ID --json
design-loop verify RUN_ID --json
```

Open `validation.path` from the report for the separate holdout evidence. The original development report remains at `path`. Verification checks the selected archive and recomputes validation from the recorded attempts. In a blocked run inspect the reason and resume with the current revision. Retry a lost response with the original request ID and inputs.

A pass ends at `COMPLETE`. A missed threshold or critical issue requires review. Incomplete coverage withholds the aggregate. In either case the run returns to `AWAITING_REVIEW`. Use `validation.review_id` and `validation.review_revision` from status to close it after review. The outcome stays visible. Further testing requires a fresh run with a new reservation.

```sh
design-loop review RUN_ID --action finish --target VALIDATION_REVIEW_ID --target-revision REVIEW_REV --reason "Reviewed the holdout findings" --expected-revision N --request-id UUID --json
```

## Phase 5 archives and retesting

Run `python scripts/phase5.py` from the repository root. On a provisioned sandbox host, add `--sandbox-jobs`. To continue the same private project from a completed Phase 4 exercise, pass `--phase4 PATH_TO_PHASE4_JSON` instead. This consumes the review checkpoint and creates an editorial fork. The script supplies synthetic operator decisions only for the demonstration.

The exercise deliberately loses a Git publication receipt and resumes without republishing. It freezes main/001, revises the section labels, repeats production QA and runs eight new browser sessions. It compares both archives, forks the older one, changes a component and token in the fork's disposable source copy and exercises Save and reset in a restored project. It also checks that removing a bundle from the restore disables playback while leaving the gallery usable.

### Approve a revision

At `AWAITING_REVIEW`, inspect `status` and `report`. Use `research.review_id` and `research.review_revision` for the target and the top-level `revision` for the run. Refresh these after each mutation. The supported change is Penny's clearer labels for a discovery finding with an accepted or adapted designer response on a submitted brief. Obtain the operator's approval before continuing.

```sh
design-loop review RUN_ID --action continue --thread THREAD_ID --change labels --target REVIEW_ID --target-revision REVIEW_REV --reason "Retest clearer section labels" --expected-revision N --request-id UUID --json
design-loop build RUN_ID --expected-revision N --request-id UUID --json
design-loop study RUN_ID --expected-revision N --request-id UUID --json
design-loop report RUN_ID --json
design-loop review RUN_ID --action select --candidate ITERATION_ID --target REVIEW_ID --target-revision REVIEW_REV --reason "Select for independent validation" --expected-revision N --request-id UUID --json
```

The child preserves CLR-001 and links the previous decision, discussion, acceptance check and observed discovery counts. Inspect `research.retest` and `research.comparisons`. Only the leading eligible version in the run can enter `VALIDATING`. The selection records each alternative and keeps the branch head at the newest frozen iteration. Use [independent validation](#phase-6a-independent-validation) for the separate holdout. To archive the tested release and close development without validation, use `--action finish` with the same review fences and omit `--candidate`.

### Inspect or fork an archive

```sh
design-loop archive list penny --json
design-loop archive show ITERATION_ID --json
design-loop archive compare PARENT_ID ITERATION_ID --json
design-loop archive play ITERATION_ID --frame overview-mobile --json
design-loop start penny --from-iteration ITERATION_ID --branch editorial --offline --study examples/profile/study.yaml --json
```

Open the local HTML path in `index` for the gallery or comparison. Add `--interactive` to `show` on a desktop to double-click a frame into a fresh browser context, or to `play` to interact directly. Headless playback reports the screenshot digest and whether it matches the QA still. Transient states can differ. Playback needs the matching controller browser scripts, Chromium and the saved production bundle. It performs no rebuild. Missing or modified evidence disables playback. Use the original controller revision to inspect older archives if the playback scripts change.

Forking requires a fresh branch name. Keep `--sandbox-jobs` for projects started with sandboxing. Compiling a child needs the installed locked dependencies. New builds also pin their installed dependency digest. Older Phase 4 parents retain the checks recorded at build time. Only the controller publishes branch and archive refs. For interrupted publication, inspect status and resume with a new request ID. A conflicting ref blocks publication and requires inspection.

## Phase 4 research and review

Run the complete local demonstration in a fresh private Penny project. It includes the Phase 3 repair drill, eight scripted assignments, one intentional interruption and a synthetic comment and designer response. On a provisioned host, add `--sandbox-jobs` for the authoring shells. The controller runs trusted browser workers separately.

```sh
python scripts/phase4.py
```

To continue an existing [Phase 3](#phase-3-edit-profile) run at `TESTING`, use the commands below with its current revision and a fresh UUID. The ordinary study has no injected interruption. Add `--retry-drill` to the initial study request to exercise recovery.

```sh
design-loop study RUN_ID --expected-revision N --request-id UUID --json
design-loop report RUN_ID --open-index-path --json
design-loop verify RUN_ID --json
```

The controller verifies the exact production bundle and uses the roster locked before design. The development panel has six recurring profiles and two fresh profiles. The eight validation profiles remain reserved. Each browser context starts with a fresh account. The scripted participant sees its profile and viewport first. Only after the impression is recorded does it receive the goal. Scripted action choices use predetermined landmarks. Scores exercise the protocol and cannot predict customer behavior.

The run stops at `AWAITING_REVIEW`. Open the local HTML file returned in `path` and keep the project tree intact for relative links. The report separates counted attempts from interruptions, links findings to recorded evidence and shows gate and cohort results. Missing coverage withholds the aggregate. Verification recomputes the study from the sealed receipts. A verified study may miss its targets.

### Reviewing a finding

Use `design-loop report RUN_ID --finding FINDING_ID --json` for an evidence link. Import a one-thread export from the tested Penny page with the matching frame name. Replace `REVIEW_ID` with the current `research.review_id` from status. Omit `--finding` for independent reviewer comments or multi-thread files. Read the revision and review ID again after each change.

```sh
design-loop feedback RUN_ID --target REVIEW_ID --file Penny.comments.json --finding FINDING_ID --request-id UUID --expected-revision N --json
design-loop report RUN_ID --threads THREAD_ID --json
design-loop feedback RUN_ID --target REVIEW_ID --file submit.json --request-id UUID --expected-revision N --json
```

The preview accepts comma-separated open thread IDs. To send the reviewed brief to the local designer inbox, save only its `submit` object as `submit.json` and issue the last command. The preview digest prevents submitting an edited or stale selection. The import preserves source attribution, original frame-local coordinates and replies. An unknown frame needs explicit reattachment.

Use the same feedback command with a JSON file named `action.json` for subsequent operations. Sample payloads follow.

```json
{"action":"reply","thread_id":"THREAD_ID","text":"Please preserve the existing save behavior."}
```

```json
{"action":"disposition","thread_id":"THREAD_ID","brief_id":"BRIEF_ID","response":"adapt","rationale":"Keep the layout stable.","proposal":"Test clearer labels on both devices."}
```

The operator records the designer's response using the brief ID from `report`. Allowed responses are `accept`, `adapt`, `defer` and `reject`. Use `resolve` or `reopen` with a thread ID, or `reattach` with a thread ID, frame ID, x and y coordinates for an orphan. Every change creates a new review snapshot. Comments and dispositions leave the measured build, scores and decision authority unchanged. See [Phase 5](#phase-5-archives-and-retesting) for approving a child revision.

## Phase 3 Edit Profile

After installation, run the complete offline exercise from the repository root. Each invocation creates a private Penny project under the configured projects directory. Set `DESIGN_LOOP_PROJECTS` to choose a different parent.

```sh
python scripts/phase3.py
```

1. The controller pins the [Edit Profile canvas](examples/profile/design/edit-profile.canvas.json), 14 states at each of two viewports, and checks the independent reference screenshots against the fixture approval. The engineer raises CLR-001. The exercise pauses and resumes before the scripted designer replies. Edit Profile opens Personal Information from the overview and keeps the current tab when opened from a section.
2. After the engineer acknowledges the revised interaction spec, the exercise compiles a production candidate with an intentional 8 CSS pixel shift. Chromium measures it against the 4 pixel tolerance on both devices. The controller saves the failed evidence and routes the defect to engineering.
3. A separate build removes the shift. Chromium repeats all seven gates with the same approved inputs and fresh mock accounts. The controller verifies both attempts and prints JSON with the run ID, commits, digests, measured offsets and project-relative evidence paths. `TESTING` marks readiness for a study. All decisions and approvals in this exercise are synthetic.

For an interactive run, follow the [handoff instructions](#phase-2-workspace-controller) through the sample answer, then use the new revision and a fresh UUID.

```sh
design-loop build RUN_ID --expected-revision N --request-id UUID --json
design-loop verify RUN_ID --json
```

The default build uses the clean implementation. To reproduce the failure, add `--repair-drill` to the initial build request. Only the known geometry failure qualifies for scripted repair. Use a fresh run for the expanded fixture if the existing handoff predates its additional references. Verification rechecks the stored files, Git revisions and QA measurements without rebuilding. Inspect each attempt's `qa_path` for measurements, screenshots, diffs and video, and `bundle_path` for the compiled app. Workspace QA keeps full traces for failed or unavailable check groups and trace summaries for passing groups. Participant traces remain intact. See [Phase 7](PHASE7.md) for replay instructions.

Use `python scripts/phase3.py --sandbox-jobs` on a [provisioned host](#phase-1-proofs) to require isolated role shells. The unprivileged controller builds the trusted, pinned Penny source and runs browser QA outside those shells. General untrusted code execution remains disabled.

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

The controller saves the answer and new interaction specification in one transaction. The engineer returns a handoff tied to the specific design, resolution and spec. Exit 0 with a handoff ends this demonstration in `IMPLEMENTING`. Continue with the [Phase 3 build and verification commands](#phase-3-edit-profile). The sample answer carries no authority on real projects.

### Execution and recovery

- Add `--sandbox-jobs` to the start command on a host with the [Phase 1 prerequisites](#phase-1-proofs). This runs the fixed job commands inside isolated shells. Missing containment blocks the run with exit 5. The response includes the run ID and reason. Restore the missing capability and use `resume` with the current revision and a new request ID. Without the flag, only the bundled trusted fixture runs locally. Both modes keep general untrusted dispatch disabled.
- The job CLI reads its authorized canvas and emits one bounded proposal. Its role, lease, attempt, base and allowed operation come from controller state. The controller validates the document again and commits only the typed result. This flow uses `design.submit`, `clarification.ask`, an explicit answer, and `prototype.submit` for a handoff. The designer can stage layout proposals in the client. Phase 1 tests layout acceptance separately. There is no general file import or arbitrary code publication in the handoff.
- `pause`, `resume`, `cancel`, `build` and `answer` require the current revision and a UUID. A busy writer holds the project lease. Read status again after it releases the lease. Use `--branch NAME` for a separate run on an unused branch. Use `design-loop schema --json` for the contract bundle.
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
  tests/test_canvas.py tests/test_penny_canvas_browser.py tests/test_phase1.py tests/test_authoring.py tests/test_job_cli.py tests/test_workspace.py
```

### GitHub Actions verification

[Sandbox verification](.github/workflows/sandbox-verification.yml) requires full certification on the configured phase branches (including `phase7-inference`) and relevant pull requests. Manual runs offer shorter feedback cycles. Select an operation on a branch that contains this workflow.

| Operation | What runs | Can certify a release? |
| --- | --- | --- |
| `smoke` | Provision one runner and inspect OS, architecture, AppArmor and cgroup prerequisites without checking out code. | No |
| `development` | Contract, prompt, evidence, blinded scoring, authentication and workflow tests plus the canvas guard. No Chromium or Linux sandbox required. | No |
| `integration` | Real isolation and editor probes, the workspace test suite, canvas browser checks and keyboard regression. Stops before the scripted projects. | No |
| `sandbox` (default) | Integration checks, release and study exercises, offline inference, archives, holdout validation and all four operating modes. | Yes |

For a single change, run the relevant test directly. For broader feedback with the locked Python environment and Node installed, run the same development checks locally.

```sh
.venv/bin/python -m pytest -q tests/test_fireworks_ci.py
bash scripts/verify-development.sh
```

### Selecting a sandbox runner

RunsOn Flex is the default for the owner's configured pushes and owner-authored, same-repository pull requests triggered by the owner. Forks and other contributors use GitHub-hosted Ubuntu 24.04. Phase 7 Fireworks authentication, paid verification, the single-participant session and offline replay always stay on GitHub-hosted runners.

For manual smoke, development, integration or full sandbox checks, the owner can leave `runner=runson` selected on `main` or `phase-7c-runson-flex`. A GitHub-hosted job checks the exact branch name, including case, before provisioning Flex. For other branches or a one-off fallback, select **github** under **Actions → Sandbox verification → Run workflow**. The equivalent fresh hosted check on `main` is

```sh
gh workflow run sandbox-verification.yml --ref main -f operation=sandbox -f runner=github
```

Each Flex job requests a new Ubuntu 24.04 x64 VM in Ohio with 2 vCPUs, 8 GiB RAM and a 40 GiB gp3 root disk. The account's Free plan permits on-demand `m7i-flex.large`. Recheck eligibility before changing families or enabling Spot. Keep SSH and warm pools disabled and the 60-minute instance limit in place.

To route automatic checks to GitHub during a Flex outage, set the repository variable `SANDBOX_RUNNER` to `github`. Remove the variable to restore Flex. Manual dispatches follow the selected runner independently.

**Public repository control.** A contributor can edit workflow labels or add another workflow. Require approval for **all external contributors** in GitHub Actions settings before allowing untrusted PR workflows to run. Review the exact proposed commit, including workflow changes and code run by privileged steps, before approving. Protect the default branch and restrict write access to trusted maintainers. The workflow selector alone cannot enforce those rules. Keep the RunsOn App restricted to this repository.

For costs, compare each job's RunsOn estimate with AWS billing. Include public IPv4 and the persistent worker separately. The daily $2 budget is an alert, not a cap. In the AWS Organizations management account, verify that the user-defined cost allocation tag `stack` is active and that reports include `stack=design-loop-runs-on`.

### Reusing full verification

For automatic pushes and same-repository pull requests, the workflow checks the last 20 runs from the past 24 hours. A successful full sandbox run can cover an identical Git tree, even if a merge changed the commit ID. Pull requests use the proposed merge contents. All tracked files count, including the workflow, scripts, locks and documentation.

The lookup requires the original five successful suites, the final gate and unexpired diagnostics matching the provider, Ubuntu image version, architecture and kernel. Flex also checks the AMI, local EC2 identity, actor, runner group, per-job labels and distinct instances. Missing identity forces fresh checks. If a newer full run on the same tree has an ineligible actor, triggering actor or dispatch branch, Flex requires fresh checks even if that run succeeded.

A hit skips all five suites and links the original run in the workflow summary. Reuse never resets the 24-hour limit. A newer matching full failure, cancellation, missing evidence or lookup error requires fresh checks. Forks and reruns always take the fresh path.

To force a fresh full verification, choose **Actions → Sandbox verification → Run workflow** and leave `operation` set to `sandbox`. Manual checks and approved Fireworks sessions always run independently. Reuse grants no credentials and cannot produce a participant checkpoint.

### Full certification

Full verification schedules five independent jobs. The `core` job runs integration and the ordered Phase 3 through 6A exercises. It also tests single-participant inference and both model panel selection outcomes on separate restores of a verified Phase 3 checkpoint with simulated providers. The four Phase 6 modes each start a separate project on their own runner. GitHub can run them concurrently when capacity allows. The `verify` job requires the entire matrix to succeed. Other jobs continue collecting diagnostics if one fails. Parallel runs can consume more total runner minutes because each job installs its own dependencies.

Each sandbox runner installs a root-owned copy of Bubblewrap at `/usr/lib/design-loop-ci/bwrap` and loads an AppArmor profile that permits namespace creation for that copy. The host-wide restriction stays in place. A temporary systemd service delegates CPU, memory and process controllers to the unprivileged checkout owner with privilege escalation disabled. The [verification script](scripts/verify-sandbox.sh) checks the launcher path, owner and permissions, then probes isolation before running a project. In a provisioned service, invoking the script without arguments preserves the full serial run.

Before Chromium starts, the service checks that its live systemd policy denies both cloud metadata addresses and a loopback test address. It checks every parent slice up to `-.slice` for allow rules that override those denials. It must reach a listener on `127.0.0.1` and fail to reach one on `127.0.0.2`. This tests enforcement without querying the metadata service. The preflight then checks the running Chromium version against the locked Playwright package and runs its cached FFmpeg executable.

Inspect `workspace-isolation-<suite>-<attempt>-<fingerprint>` for the runner's capability report, service log and suite outputs. Only `core` prepares the pre-study checkpoint and only an approved participant dispatch uploads it. The offline jobs have no Fireworks identity. See [Phase 7](PHASE7.md) for evidence retention and replay.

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

## Legacy file-based host workflow

Use the approved Penny source, a designated disposable destination and a separate identity for each host role. Run `doctor --legacy-host` for a capability report. Without explicit `--probe-model` it sends no model request. The optional vision probe is billable. After a supervised disposable run, `doctor --legacy-host --probe-model --proof-run RUN_ID` checks that run's local evidence, model response, configured prices and isolation capability. A prior export alone cannot prove the current connector session is authenticated.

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
design-loop doctor --legacy-host
```

The last command reports blockers when live prerequisites remain unverified. It does not send prompts, expose keys or mutate the Paper workspace. See [the operator skill](.agents/skills/design-loop/SKILL.md) for review and handoff instructions.

## Acknowledgements

Thanks to [RunsOn](https://runs-on.com) for providing a free non-commercial license for our GitHub Actions runners.
