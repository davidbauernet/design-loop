# Phase 7 · One blinded Penny participant

The [manual workflow](.github/workflows/sandbox-verification.yml) defaults to full offline certification with `sandbox`. The [shorter development and integration checks](README.md#github-actions-verification) cannot certify a build or authorize a participant. No push, pull request or scheduled job receives Fireworks identity permissions. Phase 6 runs on its own scripted project. The participant job consumes a copy made before the first study. One simulated participant supplies protocol evidence only.

## Verified observation

[Session #17](https://github.com/davidbauernet/design-loop/actions/runs/52870200711) recorded one blinded Penny participant using `accounts/fireworks/models/glm-5p3-flash`. The participant completed eight browser actions over ten model calls. The ledger settled $0.005142 with no outstanding reservation. [Offline replay #22](https://github.com/davidbauernet/design-loop/actions/runs/52905218755) verified 402 artifacts and confirmed that the observation counted. The study remains unscored.

Use `operation=replay` with `evidence_run=52870200711` to recheck the existing observation while the artifact is retained. No further paid session is needed for this milestone.

## Deployment boundary

Only automatic checks can [reuse a recent full verification](README.md#reusing-full-verification). A manual sandbox dispatch always runs fresh. A paid dispatch requires its own five suites and its own verified pre-study checkpoint.

The GitHub environment was migrated from `phase4.5-fireworks` to `phase7-inference`. Keep the single exact branch policy. A push to the integration branch tests the sandbox, browser, simulated inference, archives and Phase 6 modes without granting Fireworks access. Confirm the Fireworks trust conditions independently with the provider administrator. The GitHub helper cannot change the provider binding.

## Verify the identity first

Use `phase7-inference` in `davidbauernet/design-loop`. The `fireworks-inference` GitHub environment should admit only that exact branch, with no tag patterns. Prefer required independent reviewers and prevent bypass when supported by the repository plan and staffing. Ensure the Fireworks binding also restricts the repository, event, environment and trusted ref. A check inside a workflow cannot protect against a different workflow on an untrusted branch.

```sh
bash scripts/fireworks-environment.sh
gh workflow run sandbox-verification.yml --ref phase7-inference -f operation=fireworks-auth
gh run list --branch phase7-inference --event workflow_dispatch
gh run view RUN_ID --log
```

The first command reads the environment and checks its exact deployment policy. To provision an existing empty environment, an administrator with GitHub CLI `administration:write` may use `bash scripts/fireworks-environment.sh --configure`. It refuses to replace existing rules, requests disabled admin bypass and prints GitHub's resulting settings. Check the returned bypass value and reviewer rules separately. An installation token can lack this permission even for a repository owner.

Both manual jobs check the exact deployment branch before requesting credentials. The auth-only job runs isolated Python using the standard library. It requests GitHub's OIDC token for `https://api.fireworks.ai`, checks the dispatch context and sends the JWT in an RFC 8693 JSON grant to `https://api.fireworks.ai/inference/v1/oauth/token`. Fireworks validates the signed token against `accounts/davidbauernet/workloadIdentityBindings/design-loop-github`, configured for service account `design-loop`. There is no static key or token output.

Require both a successful exchange and a bearer-authenticated `GET /inference/v1/models`. The separate `GET /v1/serverless/models` check intersects that inventory with standard vision routes and reports uncached input and output USD per million tokens. A catalog failure after authentication is distinct from an exchange failure. Neither check sends a prompt.

## Local preflight

`design-loop doctor --live --json` runs the editor round trip and the isolation probe. It checks the selected model, rates and cap and can read the authenticated catalog in the trusted workflow context. It never sends a prompt or looks for a Paper export. Missing prerequisites return exit 5. Local shells generally lack GitHub OIDC. For a split deployment, inspect the separate Actions sandbox and authentication results. Do not export GitHub identity tokens into an interactive shell. The legacy file controller has a separate `doctor --legacy-host` command.

Configure `DESIGN_LOOP_MODEL`, `DESIGN_LOOP_INPUT_USD_PER_MILLION`, `DESIGN_LOOP_OUTPUT_USD_PER_MILLION` and `DESIGN_LOOP_CAP_USD` for the diagnostic. The cap must be positive, have at most six decimal places and cover the full first reservation. Live dispatch gets these values from explicit workflow inputs. An override that differs from the authorized participant model blocks that dispatch.

The shared worker adapter accepts explicit model IDs, then role-specific defaults such as `DESIGN_LOOP_PARTICIPANT_MODEL` or `DESIGN_LOOP_DESIGNER_MODEL`, then `DESIGN_LOOP_MODEL`. Only the participant path is enabled in this experiment. Each dispatch pins the participant prompt revision, provider, model, input ceiling, token prices, session limit, assignment and release.

## Model decision

This provisional table comes from the [models.dev Fireworks catalog snapshot](https://github.com/anomalyco/models.dev/tree/b57ee5863cc0a4a1a48e8e06049c7e9e8f1c5a60/providers/fireworks-ai/models/accounts/fireworks/models) of 2026-12-30. It covers standard PNG input routes with structured output. Confirm availability and rates using the authenticated listing and [Fireworks pricing](https://docs.fireworks.ai/serverless/pricing) before authorizing a session. IDs below take the prefix `accounts/fireworks/models/`. Prices exclude cache discounts and special routing tiers.

| Model ID suffix | Input USD / 1M | Output USD / 1M |
| --- | ---: | ---: |
| glm-5p3-flash | 0.15 | 0.50 |
| minimax-m3p1-flash | 0.15 | 0.60 |
| nemotron-3p5-super-vl | 0.20 | 0.50 |
| kimi-k3p2-flash | 0.30 | 1.20 |
| minimax-m3 | 0.30 | 1.20 |
| minimax-m4 | 0.80 | 3.10 |
| muse-spark-open | 1.25 | 4.25 |
| glm-5p4 | 1.40 | 4.40 |
| qwen4-max | 1.50 | 4.50 |
| qwen3p8-max | 2.00 | 6.00 |
| kimi-k3p1-pro | 2.00 | 10.00 |
| kimi-k3 | 3.00 | 15.00 |

Start with GLM 5.3 Flash if confirmed. It offers the lowest listed standard input and output rates and supports PNG and schema-constrained responses. Its reasoning consumes output tokens. Screenshot localization accuracy remains unmeasured. At these rates, 30,000 total input tokens including images and 10,000 total output tokens would cost $0.0095. A 1,048,576-token context and 4,096-token output cap require a conservative $0.159335 reservation before each call. A proposed $0.25 session cap leaves room for earlier usage while each next call is reserved. No price or model is selected by default.

## Authorize a single run

After reviewing the successful independent authentication run, model, prices and spend limit, an operator can select `fireworks-session` in a **new** manual dispatch. Supply a canonical model ID, `input_rate`, `output_rate`, `cap_usd` and the explicit approval phrase shown on the form. This is billable. Reruns cannot repeat a paid session. A new dispatch creates a new project and a separate spend limit.

1. The identity job checks federation independently. Each sandbox runner probes containment without OIDC permissions. The `core` runner creates the only pre-study checkpoint before exercising the scripted panel. Four more runners test the Phase 6 modes on independent projects. The offline provider test uses its own restored copy.
2. The participant job requires successful authentication and a successful `verify` result across all five suites. It verifies the GitHub deployment policy. It restores the checkpoint, exchanges a fresh token in memory and checks exact rates, context and availability again. The controller reserves the full context plus the output limit before each call and settles from returned usage at the approved rates. Review the provider statement for discounts and uncertain charges. Transport failures retain reservations and stop the session. There are no automatic model or session retries.
3. Only the first locked development assignment runs. The fresh browser receives no credentials. The provider sees the participant prompt, current schema, profile, device and screenshot. The controller records the impression before disclosing the goal. Subsequent requests contain only public task details, bounded history, permitted repair feedback and the current viewport. No landmark lookup, DOM tools, navigation instructions, scoring, fixture checks or holdout data are available to the model.
4. The existing browser enforces actions and checks the mock account independently. The receipt retains the existing `sdk` adapter discriminator. The separate `inference_dispatch` document records the provider, model, rates, prompt digest and limits. The run remains at `TESTING` with a single assignment. It cannot dispatch a scripted panel or claim a full study score.

## Recheck the evidence offline

You can replay the saved evidence on a fresh runner without downloading it locally. Supply the numeric Actions run ID from the original session URL. The read-only job checks the source workflow, branch and each archive digest, then restores the ledger and audits the release, participant and charges. It prints only a summary. It has no Fireworks identity and cannot issue model requests through the session workflow.

```sh
gh workflow run sandbox-verification.yml --ref phase7-inference -f operation=replay -f evidence_run=ACTIONS_RUN_ID
```

Keep both private artifacts from the same Actions run. Each expires seven days after its upload. Download both before the earlier expiry and apply the same retention limits to local copies.

- `penny-release` contains the verified build, Git objects and QA measurements. Workspace QA keeps both recordings for any check group with a failed or unavailable gate. Passing groups keep a digest, byte size and event counts per recording alongside the measurements and screenshots. You cannot replay a passing QA trace from its summary.
- `participant-evidence` contains the updated ledger, charges, full participant trace, video, screenshots, public input log and other new or changed files. Failed attempts may have partial evidence. The version 2 index pins the SHA-256 of the release index. Restore checks each inherited file against the inventory before publishing a project.

Extract each archive to its own directory. Run the offline audit or restore to a fresh project for inspection. Older standalone backups (index version 1) work without `--base` or the Python `base` argument.

```sh
python scripts/phase45.py --replay participant-evidence --base penny-release
python -c 'from design_loop.storage import Ledger
with Ledger.restore("participant-evidence", "projects/participant", base="penny-release") as ledger:
    print(ledger.conn.execute("SELECT id FROM runs").fetchone()[0])'
design-loop status RUN_ID --json
design-loop verify RUN_ID --json
design-loop report RUN_ID --open-index-path --json
design-loop index RUN_ID --json
```

The index records a single unscored attempt, including provider, model, prompt digest, outcome, charges, outstanding reservations and remaining cap. A participant who gives up or fails the task can still provide a valid observation. If an attempt was interrupted and status offers `resume`, resuming seals the surviving evidence without a new model call. An approval consumed before dispatch remains spent. Investigate unresolved charges before authorizing any new session.

Use `design-loop doctor --live --proof-run RUN_ID --json` to check the restored participant result together with current capabilities. A historical receipt cannot authenticate the current environment.

Verification checks the release, assignment, attempt binding, evidence digests, ordered public packets, journal events and model usage. It requires no model credentials. Test the provider independently with `python -m pytest -q tests/test_fireworks_auth.py tests/test_inference.py tests/test_workspace_session.py`. The sandbox workflow also runs `tests/test_workspace_inference.py` against the checkpoint with a network-free provider, including a malformed action, a simulated outage, a capped dispatch and a changed charge.

For the credential-free integration test, set `DESIGN_LOOP_PHASE45_BACKUP` to the absolute path of a fresh Phase 3 ledger backup at `TESTING`, then run `python -m pytest -q tests/test_workspace_inference.py tests/test_workspace_live.py`. The inherited checkpoint variable and `scripts/phase45.py` entry point retain their Phase 4.5 names for compatibility. These tests use a simulated transport and never authorize a paid session.
