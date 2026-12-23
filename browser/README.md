# Penny browser worker

Build the fixture from the repository root with `npm --prefix templates/react ci` and
`PENNY_VERSION=1 npm --prefix templates/react run build`. Use `PENNY_VERSION=2` for
the second design. To exercise the geometry regression in a separate candidate, set
`PENNY_FAULT=displacement` while building version 1.

Install this package with `npm --prefix browser ci`. Run
`npx playwright install chromium` from this directory to install Playwright’s
locked Chromium revision. On Linux with system Chromium and FFmpeg available, the
worker can use those binaries when Playwright’s browser is missing. The browser
receipt identifies the Chromium version, whether it came from Playwright and the
encoder source. Set `DESIGN_LOOP_CHROMIUM_PATH` to select a reviewed Chromium binary
explicitly. The test runner's Chromium process needs access to local IPC sockets.

Open an existing production bundle interactively with
`node browser/preview.mjs /absolute/path/to/dist desktop`. The browser has its own
mock account. The preview closes and discards that account state when you close
Chromium.

## Controller protocol

Send one JSON object per line to `node browser/worker.mjs`. It replies with one
JSON object per line. Diagnostics go to standard error. Use absolute build and
private artifact directory paths. For a locked synthetic account, provide the
absolute path to its JSON as `fixture_file`.

| Command | Inputs | Reply |
| --- | --- | --- |
| `probe` | None | Browser environment |
| `qa` | `build_dir`, `output_dir`, `version`, optional `design_dir` and tolerances | Required gates, accessibility checklist, environment |
| `session` | `build_dir`, `output_dir`, `device`, `script`, first impression and interview | Observations, trusted outcome, proof and relative artifact paths |
| `open` | `build_dir`, `output_dir`, `device`, optional limits and goal | Private session handle and initial viewport |
| `impression` | Private `session` handle and `first_impression` | Plain-language goal |
| `act` | Private `session` handle and structured `action` | New viewport or terminal outcome |
| `finish` | Private `session` handle and `interview` | Recorded attempt and relative artifact paths |

A viewport contains a relative screenshot path, dimensions and an opaque token.
The controller keeps the handle and artifact path private and passes the rendered
viewport to its participant. Attach the latest token to each click and hover.
The worker permits up to three open contexts in a process and closes them on EOF.

The offline `session` scripts are `success`, `abandon` and `fail`. They exercise
visible UI through coordinate clicks and keyboard steps. Success comes from a fresh
application render and a runner-owned fixture read after reload. Each recording and
fixture namespace belongs to its assignment.

The checked-in visual references are calibrated render captures for the synthetic
fixture. An external study requires its own reviewed reference set. Each set has a
manifest with its revision, measured rectangles, image paths and any declared
mask regions. Run `npm --prefix browser test` for release gate, browser protocol,
recovery, isolation and regression checks.
