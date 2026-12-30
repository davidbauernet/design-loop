# Phase 4.5 · One blinded Penny participant

The [manual workflow](.github/workflows/sandbox-verification.yml) has three operations. Its default, `sandbox`, runs the offline checks. No push, pull request or scheduled job receives Fireworks identity permissions. Keep live verification separate from the scripted Phase 4 board. One simulated participant supplies protocol evidence only.

## Verify the identity first

Use `phase4.5-fireworks` in `davidbauernet/design-loop`. The `fireworks-inference` GitHub environment should admit only that exact branch, with no tag patterns. Prefer required independent reviewers and prevent bypass when supported by the repository plan and staffing. Ensure the Fireworks binding also restricts the repository, event, environment and trusted ref. A check inside a workflow cannot protect against a different workflow on an untrusted branch.

```sh
bash scripts/fireworks-environment.sh
gh workflow run sandbox-verification.yml --ref phase4.5-fireworks -f operation=fireworks-auth
gh run list --branch phase4.5-fireworks --event workflow_dispatch
gh run view RUN_ID --log
```

The first command reads the environment and checks its exact deployment policy. To provision an existing empty environment, an administrator with GitHub CLI `administration:write` may use `bash scripts/fireworks-environment.sh --configure`. It refuses to replace existing rules, requests disabled admin bypass and prints GitHub's resulting settings. Check the returned bypass value and reviewer rules separately. An installation token can lack this permission even for a repository owner.

The auth-only job runs isolated Python using the standard library. It requests GitHub's OIDC token for `https://api.fireworks.ai`, checks the dispatch context and sends the JWT in an RFC 8693 JSON grant to `https://api.fireworks.ai/inference/v1/oauth/token`. Fireworks validates the signed token against `accounts/davidbauernet/workloadIdentityBindings/design-loop-github`, configured for service account `design-loop`. There is no static key or token output.

Require both a successful exchange and a bearer-authenticated `GET /inference/v1/models`. The separate `GET /v1/serverless/models` check intersects that inventory with standard vision routes and reports uncached input and output USD per million tokens. A catalog failure after authentication is distinct from an exchange failure. Neither check sends a prompt.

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

1. The identity job checks federation independently. The sandbox job has no OIDC permissions. It probes containment, runs the locked Penny release and saves a pre-study checkpoint before exercising the scripted panel on a separate state. The offline provider test uses its own restored copy.
2. The participant job requires both jobs to succeed and verifies the GitHub deployment policy. It restores the checkpoint, exchanges a fresh token in memory and checks exact rates, context and availability again. The controller reserves the full context plus the output limit before each call and settles from returned usage at the approved rates. Review the provider statement for discounts and uncertain charges. Transport failures retain reservations and stop the session. There are no automatic model or session retries.
3. Only the first locked development assignment runs. The fresh browser receives no credentials. The provider sees the participant prompt, current schema, profile, device and screenshot. The controller records the impression before disclosing the goal. Subsequent requests contain only public task details, bounded history, permitted repair feedback and the current viewport. No landmark lookup, DOM tools, navigation instructions, scoring, fixture checks or holdout data are available to the model.
4. The existing browser enforces actions and checks the mock account independently. The receipt retains the existing `sdk` adapter discriminator. The separate `inference_dispatch` document records the provider, model, rates, prompt digest and limits. The run remains at `TESTING` with a single assignment. It cannot dispatch a scripted panel or claim a full study score.

## Recheck the evidence offline

The private `participant-evidence` artifact contains a ledger backup including screenshots, trace, video, public input log and charges for a completed attempt. Failed attempts may have only partial evidence. GitHub retains this artifact for seven days and the pre-study checkpoint for one day. Treat downloaded copies as private research material with the same retention limits. Restore into a new directory before verification.

```sh
python -c 'from design_loop.storage import Ledger
with Ledger.restore("participant-evidence", "projects/participant") as ledger:
    print(ledger.conn.execute("SELECT id FROM runs").fetchone()[0])'
design-loop verify RUN_ID --json
```

Verification checks the release, assignment, attempt binding, evidence digests, ordered public packets, journal events and model usage. It requires no model credentials. Test the provider independently with `python -m pytest -q tests/test_fireworks_auth.py tests/test_inference.py tests/test_workspace_session.py`. The sandbox workflow also runs `tests/test_workspace_inference.py` against the checkpoint with a network-free provider, including a malformed action, a simulated outage, a capped dispatch and a changed charge.
