#!/bin/bash
# Run only inside a fresh, delegated cgroup v2 service (see the Actions workflow).
set -euo pipefail
umask 077
suite=${1-all}
case "$suite" in
  all|core|integration|autonomous|creative_director|research_only|supervised) ;;
  *) echo "Unknown sandbox suite: $suite" >&2; exit 2 ;;
esac
if [[ $EUID == 0 ]]; then
  echo "The sandbox verification process must be unprivileged." >&2
  exit 1
fi
if ! grep -Eq '^NoNewPrivs:[[:space:]]+1$' /proc/self/status; then
  echo "The verification service must disable privilege escalation." >&2
  exit 1
fi

relative=$(awk -F: '$1 == "0" {print $3}' /proc/self/cgroup)
if [[ -z $relative || $relative == / || $relative != /*.service ]]; then
  echo "Expected a transient service with its own cgroup v2 subtree." >&2
  exit 1
fi
base="/sys/fs/cgroup$relative"
printf 'Runner uid=%s, delegated group=%s\n' "$EUID" "$base"
# Select the private copy inside the service, after systemd sets up PATH.
export PATH="/usr/lib/design-loop-ci:$PATH"
launcher=$(command -v bwrap || true)
if [[ $launcher != /usr/lib/design-loop-ci/bwrap || $(stat -c '%u:%g:%a' "$launcher") != 0:0:755 ]]; then
  echo "Expected the root-owned CI Bubblewrap launcher, found ${launcher:-none}" >&2
  exit 1
fi
echo "Sandbox launcher: $launcher"
bwrap --version
# Leave the delegated parent empty before enabling domain controllers. All
# descendants inherit membership in the controller leaf until moved by a probe.
mkdir "$base/controller"
echo "$$" > "$base/controller/cgroup.procs"
echo '+cpu +memory +pids' > "$base/cgroup.subtree_control"
cat "$base/cgroup.subtree_control"
export DESIGN_LOOP_BUILD_CGROUP="$base"
export DESIGN_LOOP_AUTHORING_E2E=1

# Exercise the service's own network policy outside the Bubblewrap namespace.
python3 -I scripts/verify_metadata_filter.py "${relative##*/}"

# The service has a clean environment. Confirm it sees the same Playwright
# cache as the installer and cannot silently certify a system browser.
export PLAYWRIGHT_BROWSERS_PATH="$HOME/.cache/ms-playwright"
node --input-type=module <<'JS'
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { lstatSync } from "node:fs";
import { chromiumVersion, linuxEncoder } from "./browser/engine.mjs";
import { launchBrowser } from "./browser/runtime.mjs";
const { browser, environment } = await launchBrowser();
await browser.close();
assert.equal(environment.pinned, true, "Expected the locked Playwright Chromium");
assert.ok(chromiumVersion, "Missing Playwright Chromium version");
assert.equal(environment.chromium, chromiumVersion, "Unexpected Chromium version");
assert.equal(environment.video_encoder, "playwright");
assert.ok(lstatSync(linuxEncoder).isFile(), "Expected the cached Playwright encoder");
const encoder = execFileSync(linuxEncoder, ["-version"], { encoding: "utf8", timeout: 5000 });
assert.match(encoder, /^ffmpeg version /);
console.log("Playwright Chromium:", environment.chromium, "encoder:", encoder.split("\n")[0]);
JS

out=test-results/phase1
mkdir -p "$out"
# Each matrix runner must prove its own isolation before starting any project.
run_mode() {
  .venv/bin/python scripts/phase6.py --mode "$1" --sandbox-jobs \
    | tee "$out/phase6-$1.json"
}
case "$suite" in
  core|integration|all)
    .venv/bin/design-loop doctor --phase1 --json | tee "$out/capabilities.json" ;;
  *)
    .venv/bin/design-loop sandbox probe --json | tee "$out/capabilities.json"
    run_mode "$suite"
    exit 0 ;;
esac

status=0
.venv/bin/python -m pytest -q tests/test_authoring.py tests/test_build.py \
  tests/test_contracts_v3.py tests/test_prompts_v3.py tests/test_migration_v3.py \
  tests/test_job_cli.py tests/test_workspace.py tests/test_workspace_backup.py \
  tests/test_penny_design.py tests/test_workspace_build.py tests/test_release.py \
  tests/test_research.py tests/test_fireworks_auth.py tests/test_fireworks_ci.py tests/test_verification_reuse.py tests/test_inference.py \
  tests/test_workspace_{research,session,feedback,report,semantic}.py \
  tests/test_workspace_{archive,revision,history,validation}.py tests/test_archive_views.py \
  tests/test_workspace_{automation,directions,readonly,presentation,index,live}.py \
  --junitxml="$out/sandbox.xml" || status=1
DESIGN_LOOP_CANVAS_E2E=1 .venv/bin/python -m pytest -q tests/test_penny_canvas_browser.py || status=1
node --test browser/test/canvas-guard.test.mjs || status=1
node --test --test-name-pattern='keyboard navigation' browser/test/worker.test.mjs || status=1
if [[ $suite == integration ]]; then
  exit "$status"
fi

# Only workspace job clients run under Bubblewrap. The pinned fixture build
# and independent browser checks run as the unprivileged service account.
if .venv/bin/python scripts/phase3.py --sandbox-jobs | tee "$out/phase3.json"; then
  # Before any scripted sessions, seal a single release for independent replay.
  if .venv/bin/python scripts/phase45.py --prepare "$out/phase3.json"; then
    # Exercise both winners on separate restores with a simulated provider.
    DESIGN_LOOP_PHASE45_BACKUP=test-results/penny-release DESIGN_LOOP_TEST_CHILD_WINNER=1 \
      .venv/bin/python -m pytest -q tests/test_workspace_inference.py \
      tests/test_workspace_{panel,loop,model_report}.py || status=1
  else
    status=1
  fi
  if .venv/bin/python scripts/phase4.py --phase3 "$out/phase3.json" | tee "$out/phase4.json" &&
    .venv/bin/python scripts/phase5.py --phase4 "$out/phase4.json" | tee "$out/phase5.json"; then
    .venv/bin/python scripts/phase6a.py --phase5 "$out/phase5.json" | tee "$out/phase6a.json" || status=1
  else
    status=1
  fi
else
  status=1
fi
# Running the script without arguments preserves the serial certification path.
if [[ $suite == all ]]; then
  for mode in autonomous creative_director research_only supervised; do
    run_mode "$mode" || status=1
  done
fi
exit "$status"
