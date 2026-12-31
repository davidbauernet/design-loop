# Historical audit of the file-based Penny pilot

This record predates the Truecanvas workspace. The scores, test counts and environment observations below belong to the original scripted pilot. For current procedures see [sandbox verification](README.md#github-actions-verification), the [single-participant observation](PHASE7.md) and the [supervised panel runbook](PHASE8.md). This audit establishes no live panel result or unattended capability.

**The Penny regression pilot passes offline. MASTER_PLAN.md §37 remains open for supervised live use.** The checkout contains a controller, a host bridge, a tool-free SDK participant driver and an isolated build adapter. The live connector, model account and isolated imported-build path still need external proof. The four offline modes ran with scripted responses.

## What changed

The issue numbers below follow the original implementation audit. Each row describes the scope of the evidence.

| Audit issue | Plan | Implementation and verification |
| --- | --- | --- |
| 1 · Reused sessions | §§13, 22–25 | Each attempt binds a run, iteration, assignment, build commit and digest, attempt number, session and browser context. The verifier checks the exact directory, persisted events and proof. Reusing a session or context fails. See `test_research.py`. |
| 2 · Missing evidence | §§14, 20, 23, 29 | The controller registers digests during production and checks the expected inventory before review and freeze. Removing a trace, measurement, result or HTML report blocked the decision at the original revision. The `verify` command checks registered files, candidate pins and score recomputation. |
| 3 · Wrong fork | §§4, 16, 20, 26 | A fork from edition 2 retained its parent content, bundle digest and reference digest even though its branch number restarted at 1. Node IDs are rebound to the child. Parent comparisons cross run boundaries. The editable fixture and immutable copy receipt are separate. |
| 4 · Reused holdout | §§21, 26 | Roster reservation compares profile identities and behavioral signatures across the project, including unfinished reservations. The fresh fork and earlier run had disjoint holdouts. Reservations are conservative and can retire unused profiles. |
| 5 · Live execution | §§7–10, 16–24 | **Partial.** Authenticated, revision-fenced work orders cover inspect, capability proof, whole-file copy or manual attachment, reconciliation, approved child edits, export, QA and semantic review. Local contract tests exercised lost receipts, source drift, role checks and pinned export bytes. The bridge depends on a connector operator. No authenticated end-to-end Paper or model run was performed. |
| 6 · Imported builds | §§14–15, 31 | **Partial.** A Linux adapter requires bubblewrap, private mounts, disabled networking, capped process trees and a delegated cgroup v2 subtree. Its probe checks canary access, sockets, CPU, memory and deadline enforcement. The installed host lacks the required writable delegation. The adapter refused the import before compilation. Shared Chromium also rejects imported bundles. |
| 7 · Invalid attempts | §§11–13, 22–23 | Dispatch is journaled before starting the worker. A rejected or interrupted attempt stays uncounted and diagnosable. Tests exercised interrupted dispatch, a replacement on the same candidate and 24 rejected attempts across eight assignments with two retries each. |
| 8 · Recovery windows | §§10–12, 28–29 | Git publication uses a durable intent and pinned refs. Tests interrupted checkout and ref publication and checked that operator edits survive. SQLite receipts survive failure of the convenience JSON mirror. Timeout status includes an enforced retry deadline. |
| 9 · Designer control | §§3–5, 17–19, 27 | Labels and overview guidance lead to different designs and rendered builds. Protected choices reject a conflicting revision. The history connects decisions, affected findings, approved checks and retest measurements. The pilot still supports the specified CLR-001 behavior and a bounded set of directions. Other behaviors need design, engineering and QA work. |
| 10 · Fidelity and repair | §§17–20, 29 | All 14 required states are measured on both devices. Approval is stored separately from baseline capture. A deliberate 8 px shift failed geometry, generated an engineering repair and passed on a replacement commit before session dispatch. Missing design or director approval stops automatic repair. Repeated failures escalate at the configured limit. The synthetic references are template renderings, so only real Paper exports can demonstrate live fidelity. |
| 11 · Participant independence | §§21–25 | **Partial.** The SDK path uses a fresh viewport session, locks the initial impression before the goal, records usage and routes ambiguous responses to independent researcher and QA jobs. Tests used simulated providers and canary inputs. Scripted outcomes provide no causal or human evidence. |
| 12 · Incomplete coverage | §§23, 25–27 | Exhausted retries produce a visible matrix without an aggregate. A failed save in research-only mode produced zero executable sessions and zero write effects. Missing holdout coverage withholds qualification and requires review. Ranking distinguishes an eligible selection from the strongest below-target build. |
| 13 · Costs and authority | §§9–12, 27–29 | Tests cover role, revision and attempt fences, reservation, settlement, uncertain charges, deadline enforcement and signals during a writer lease. The model is pinned at implementation. Browser limits are enforced in configuration. A pause stops further dispatch at a checkpoint. In-flight sessions can finish first. Actual provider billing still needs verification. |
| 14 · History and retention | §§6, 14–15, 24, 27 | The index links the approved design, checks, QA, Git rebuild instructions, reports, parent, validation, risks, decisions and retests. Status exposes attempts, elapsed time, reservations and remaining budget. Recording expiry starts on closure. Project maintenance retires eligible recordings and reports their absence. Backups need separate retention. |
| 15 · Installation | §§30–31, 35–37 | The build backend is pinned in the hashed Python lock. A clean checkout installed with cached wheels, both npm locks and editable installation without build isolation. Offline doctor built the prototype and exercised real browser QA. The system Chromium fallback was tested. A clean run with Playwright's pinned browser remains unverified. |

## Results reproduced from the restored project

| Panel | Counted | Verified task completions | Weighted score | Outcome |
| --- | ---: | ---: | ---: | --- |
| Main 001 | 8 | 6 | 81.25 | Below target |
| Main 002 | 8 | 8 | 98.75 | Selected |
| Main 002 validation | 8 | 8 | 98.75 | Synthetic thresholds met |
| Branch b 001, copied from 002 | 8 | 8 | 98.75 | Awaiting its own review |

The supervised run and fork were backed up and restored under a different root. The restored ledger verified 824 files for main and 340 for branch b, reproduced scores for both main iterations and validation, and reproduced the fork score. All local links from the project, run and report HTML resolved. The separate autonomous and creative-director demonstrations also reached completion and passed the scripted holdout. The read-only demonstration produced eight sessions and zero external effects.

## Test record

Across the verification runs, 66 non-browser-integration Python cases and three opt-in controller integration cases passed. The three integration cases exercised supervised development, validation and a fork, a failed and repaired candidate followed by invalid sessions, and a read-only study with no executable task. The standalone Node suite passed all ten cases using Chromium. Ruff checks and formatting passed.

The installed Paper connector advertises node duplication, file creation and export. It does not advertise a whole-file duplicate or copy operation. A manual operator copy with independent verification is the supported supervised fallback.

## Reproduction and outstanding proof

Follow [the operator guide](README.md) for installation, commands and scoped host credentials. The verification runtime used Python 3.12.14, SQLite 3.53.1, Node 24.22.3, system Chromium 156.0.8078.79 and system video encoding. The fixture browser requires local IPC. The offline doctor passed coverage, geometry, visual comparison, runtime, functionality, accessibility and readiness. The automated accessibility checks cover the specified interactions and do not certify WCAG compliance.

Run `DESIGN_LOOP_E2E=1 python -m pytest -q` and `npm --prefix browser test` for the regression suites. Use `design-loop verify RUN_ID` to compare the private files and recompute scores from the recorded attempt data. Expired media cannot be replayed. Run `design-loop doctor --legacy-host` to see outstanding file-based preflight checks without sending prompts.

For the remaining live proof, use an authorized disposable Paper source and destination. Demonstrate a whole-file copy with unchanged-parent readback and an interrupted receipt. Use manual duplication if the connector only supports node duplication. Run a supervised pilot against independently reviewed Paper exports with a configured model, verified pricing and a spending cap. Keep the host approvals and evidence separate from the regression fixture. Verify imported-source isolation on a delegated runner and provide an isolated browser before admitting imported bundles. The current Penny path retains JSX for review and builds the trusted implementation against approved renders. Unattended Paper operation remains disabled.
