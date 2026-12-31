import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { createHash } from "node:crypto";
import { copyFile, mkdir, mkdtemp, readFile, rm, stat, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { after, before, test } from "node:test";
import { promisify } from "node:util";
import { PNG } from "pngjs";
import { compareImages, gateKeys, referenceApproval, repairRoutes, runQa, verifyBehavior } from "../qa.mjs";
import { createContext, launchBrowser, privatePath } from "../runtime.mjs";
import { scriptedSession, startSession } from "../session.mjs";

const exec = promisify(execFile);
const template = fileURLToPath(new URL("../../templates/react", import.meta.url));
let root;
let browser;

function settings(version, directory, fault) {
  return {
    version,
    build_dir: join(root, "build-" + version + (fault === "displacement" ? "-displacement" : "")),
    output_dir: join(root, directory),
  };
}

before(async () => {
  root = await mkdtemp(join(tmpdir(), "penny-browser-tests-"));
  ({ browser } = await launchBrowser());
  for (const [version, fault] of [[1, ""], [2, ""], [1, "displacement"]]) {
    await exec("npm", ["run", "build", "--", "--outDir", settings(version, "unused", fault).build_dir], {
      cwd: template,
      env: { ...process.env, PENNY_VERSION: String(version), PENNY_FAULT: fault },
    });
  }
});

after(async () => {
  await browser?.close();
  if (root) await rm(root, { recursive: true, force: true });
});

test("pixel comparison excludes only declared masks and rejects an empty denominator", () => {
  const first = new PNG({ width: 2, height: 1 });
  const second = new PNG({ width: 2, height: 1 });
  first.data.fill(255);
  second.data.fill(255);
  second.data.set([0, 0, 0, 255], 0);
  assert.equal(compareImages(first, second, [], 0.1).fraction, 0.5);
  const dynamic = { x: 0, y: 0, width: 1, height: 1, rationale: "Fixture clock" };
  assert.equal(compareImages(first, second, [dynamic], 0.1).fraction, 0);
  assert.throws(() => compareImages(first, second, [{ ...dynamic, width: 2 }], 0.1), /entire viewport/);
  assert.throws(() => compareImages(first, second, [{ ...dynamic, rationale: "" }], 0.1), /invalid mask/);
  assert.throws(() => privatePath("/penny/session-a", "../session-b/canary"), /outside/);
});

test("both production builds satisfy the complete offline release gate roster", async () => {
  for (const version of [1, 2]) {
    const options = settings(version, "qa-" + version);
    const report = await runQa(browser, options);
    assert.deepEqual(report.checks.map((check) => check.key), gateKeys);
    assert.deepEqual(report.open_blockers, []);
    assert.ok(report.accessibility_checks.every((check) => check.result === "pass"));
    const evidence = new Set(report.checks.flatMap((check) => check.evidence));
    for (const link of evidence) assert.ok((await stat(join(options.output_dir, link))).size > 0);
    const behavior = JSON.parse(await readFile(join(options.output_dir, "functionality.json"), "utf8"));
    for (const { checks } of behavior) {
      assert.deepEqual(checks.find(({ key }) => key === "profile.overview.entry").details, {
        path: "/account/personal?edit=1",
        selected: version === 2 ? "Personal Details" : "Personal Information",
        field: "Full name",
      });
      for (const section of ["personal", "professional", "preferences"]) {
        const entry = checks.find(({ key }) => key === "profile." + section + ".entry");
        assert.equal(entry.details.path, "/account/" + section + "?edit=1");
        assert.equal(entry.details.returnedTo, "/account/" + section);
        assert.equal(entry.details.focused, "edit-profile");
        const tab = checks.find(({ key }) => key === "profile." + section + ".tab");
        assert.equal(tab.details.editor.path, entry.details.path);
      }
      const failedSave = checks.find(({ key }) => key === "save.error").details;
      assert.deepEqual(failedSave, { fixtureUnchanged: true, editRetained: true, focused: "save-error" });
      const saved = checks.find(({ key }) => key === "profile.title.persisted").details;
      assert.equal(saved.reloaded, true);
      assert.equal(saved.title, "Product Designer");
      assert.equal(saved.employerUnchanged, true);
    }
    const readiness = JSON.parse(await readFile(join(options.output_dir, "readiness.json"), "utf8"));
    assert.equal(readiness.find(({ key }) => key === "fresh_fixture_reset").result, "pass");
  }
});

test("the overview direction keeps section names and passes on desktop and mobile", async () => {
  const options = settings(3, "qa-overview-direction");
  await exec("npm", ["run", "build", "--", "--outDir", options.build_dir], {
    cwd: template,
    env: { ...process.env, PENNY_VERSION: "3" },
  });
  const report = await runQa(browser, options);
  assert.deepEqual(report.open_blockers, []);
  assert.equal(report.reference_approval.kind, "synthetic");
  const coverage = JSON.parse(await readFile(join(options.output_dir, "coverage.json"), "utf8"));
  for (const device of coverage.devices) {
    for (const id of ["loading", "load-error", "title-required", "save-progress", "save-error", "save-success"]) {
      assert.deepEqual(device.find((screen) => screen.screen === id).missing, []);
    }
  }
});

test("a captured baseline needs independent approval and changed images invalidate it", async () => {
  const folder = join(root, "reference-approval");
  await mkdir(folder);
  const filename = "desktop-dashboard.png";
  const manifest = {
    fixture: "penny-offline-rendered-reference",
    reviewer_approved: true,
    screens: { desktop: { dashboard: { image: filename } } },
  };
  const bytes = Buffer.from(JSON.stringify(manifest));
  await copyFile(join(template, "reference", "v1", filename), join(folder, filename));
  const sha256 = (value) => createHash("sha256").update(value).digest("hex");
  assert.equal((await referenceApproval(folder, manifest, bytes)).approved, false);
  await writeFile(join(folder, "approval.json"), JSON.stringify({
    decision: "approved", reviewer: "QA reviewer", kind: "synthetic", manifest_sha256: sha256(bytes),
    images: { [filename]: sha256(await readFile(join(folder, filename))) },
  }));
  assert.equal((await referenceApproval(folder, manifest, bytes)).approved, true);
  await writeFile(join(folder, filename), "changed image");
  assert.equal((await referenceApproval(folder, manifest, bytes)).approved, false);
});

test("QA routes missing design, missing approval, and broken behavior to their respective owners", () => {
  const checks = [
    { key: "coverage", result: "unavailable" },
    { key: "visual_comparison", result: "unavailable" },
    { key: "functionality", result: "fail" },
  ];
  const routes = repairRoutes(checks, {
    missing: [], specification: { issues: ["missing interaction control"] },
    approval: { approved: false, reason: "missing reviewer approval" }, constraints: [],
  });
  assert.deepEqual(routes.map(({ gate, owner }) => [gate, owner]), [
    ["coverage", "designer"], ["visual_comparison", "director"], ["functionality", "engineer"],
  ]);
});

test("an 8 px production regression blocks release and captures the measured displacement", async () => {
  const options = settings(1, "qa-displacement", "displacement");
  // settings() selects the faulty production dist. The QA worker gets no fault override.
  const report = await runQa(browser, options);
  assert.deepEqual(report.open_blockers, ["geometry"]);
  assert.equal(report.repair_routes.find((route) => route.gate === "geometry").owner, "engineer");
  const evidence = JSON.parse(await readFile(join(options.output_dir, "geometry.json"), "utf8"));
  assert.equal(evidence.tolerance_css_px, 4);
  const displaced = evidence.displacements.filter(
    ({ screen, element }) => screen === "overview" && element === "edit-profile",
  );
  assert.deepEqual(displaced.map(({ device }) => device), ["desktop", "mobile"]);
  for (const row of displaced) {
    assert.deepEqual(row.delta, { x: 8, y: 0, width: 0, height: 0 });
    assert.equal(row.actual.x - row.expected.x, 8);
  }
});

test("bound QA requires explicit approved reference and fixture paths", async () => {
  await assert.rejects(runQa(browser, {
    ...settings(1, "unbound-reference"), binding: { run: "penny" },
  }), /pinned design_dir and fixture_file/);
});

test("browser context checks the selected fixture digest before dispatch", async () => {
  const fixture = {
    name: "Quinn Hart", email: "quinn@example.invalid", title: "Writer",
    employer: "Test Studio", notifications: false,
  };
  const bytes = JSON.stringify(fixture);
  const fixtureFile = join(root, "pinned-account.json");
  await writeFile(fixtureFile, bytes);
  const options = {
    ...settings(1, "pinned-account"),
    fixture_file: fixtureFile,
    binding: { fixture_digest: createHash("sha256").update(bytes).digest("hex") },
    device: "desktop", trace: false,
  };
  const runtime = await createContext(browser, options);
  try {
    await runtime.open("/account/professional");
    await runtime.page.getByText(fixture.employer, { exact: true }).waitFor();
    assert.deepEqual(runtime.readFixture(), fixture);
  } finally {
    await runtime.close();
  }
  await writeFile(fixtureFile, JSON.stringify({ ...fixture, employer: "Changed after approval" }));
  await assert.rejects(createContext(browser, options), /fixture digest differs/);
});

test("keyboard navigation waits for the professional editor's route focus", async () => {
  const transitions = [];
  const delayedBrowser = {
    async newContext(options) {
      const context = await browser.newContext(options);
      await context.exposeFunction("recordFocus", (id) => transitions.push(id));
      await context.addInitScript(() => {
        document.addEventListener("keydown", (event) => {
          if (event.key !== "Enter" || event.target.dataset.geometry !== "tab-professional") return;
          // Let the new fields render before the navigation effect moves focus.
          const main = document.querySelector("main");
          main.focus = function (...args) {
            delete this.focus;
            setTimeout(() => this.focus(...args), 200);
          };
          document.addEventListener("focusin", ({ target }) => window.recordFocus(target.id));
        });
      });
      return context;
    },
  };
  const result = await verifyBehavior(delayedBrowser, settings(1, "late-focus"), "desktop");
  assert.deepEqual(transitions.slice(0, 2), ["main", "title"]);
  for (const key of ["profile.keyboard", "title.required"]) {
    const check = result.checks.find((row) => row.key === key);
    assert.equal(check?.result, "pass", check?.reason);
  }
});

test("broken assets, wrong destination, lost return focus, and failed save each leave evidence", async () => {
  const broken = await createContext(browser, {
    ...settings(1, "broken-asset"), device: "desktop", trace: false, fault: "broken_asset",
  });
  try {
    await broken.open();
    await broken.capture("broken.png");
    assert.ok(broken.diagnostics.brokenAssets > 0);
  } finally {
    await broken.close();
  }
  const faults = [
    ["wrong_destination", "profile.overview.entry"],
    ["missing_focus", "profile.return.focus"],
    ["failed_save", "profile.save.recovery"],
  ];
  for (const [fault, check] of faults) {
    const options = { ...settings(1, fault), fault };
    const behavior = await verifyBehavior(browser, options, "desktop");
    assert.equal(behavior.checks.find((row) => row.key === check).result, "fail");
    assert.ok((await stat(join(options.output_dir, behavior.trace))).size > 0);
  }
});

test("two versions produce verified desktop and mobile playbacks, including completion on the action limit", async () => {
  for (const [version, device] of [[1, "desktop"], [2, "mobile"]]) {
    const options = {
      ...settings(version, "session-" + version),
      device,
      script: "success",
      action_limit: 7,
      first_impression: { offering: "Personal budgeting" },
      interview: { trust_rating: 5 },
    };
    const result = await scriptedSession(browser, options);
    assert.equal(result.outcome, "verified");
    assert.equal(result.actions, 7);
    assert.equal(result.proof.title, "Product Designer");
    assert.equal(result.proof.employer, "Juniper Studio");
    assert.deepEqual(result.destinations, ["profile.professional.editor"]);
    const artifacts = new Set([
      ...Object.values(result.artifact_paths),
      ...result.events.flatMap((event) => [event.before, event.after]),
    ]);
    for (const link of artifacts) assert.ok((await stat(join(options.output_dir, link))).size > 0);
  }
});

test("false completion, abandonment, and action limits remain distinct", async () => {
  for (const [script, limit, expected, actions] of [
    ["fail", 25, "failed", 7],
    ["abandon", 25, "abandoned", 1],
    ["success", 2, "limit", 2],
  ]) {
    const result = await scriptedSession(browser, {
      ...settings(1, expected), device: "desktop", script, action_limit: limit, video: false,
    });
    assert.equal(result.outcome, expected);
    assert.equal(result.actions, actions);
    assert.notEqual(result.proof?.verified, true);
  }
});

test("agent access starts with a viewport and rejects stale coordinates and over-limit input", async () => {
  const session = await startSession(browser, {
    ...settings(1, "protocol"), device: "mobile", video: false,
    secret_canary: "hidden-goal-and-other-agent-context",
  });
  try {
    const original = session.viewport();
    assert.deepEqual(Object.keys(original).sort(), ["height", "screenshot", "viewport_token", "width"]);
    const action = { action: "click", x: 378, y: 24, observation: "Top bar", expectation: "Account" };
    await assert.rejects(session.act(action), /first impression/);
    assert.deepEqual(Object.keys(await session.lockImpression({ offering: "Budgeting" })), ["goal"]);
    const repaired = await session.act({ ...action, viewport_token: "outdated" });
    assert.match(repaired.error, /Viewport changed/);
    assert.notEqual(repaired.viewport_token, original.viewport_token);
    assert.ok((await stat(join(root, "protocol", repaired.screenshot))).size > 0);
    const invalid = await session.act({ ...action, x: 390, viewport_token: repaired.viewport_token });
    assert.equal(invalid.outcome, "infrastructure");
    assert.equal((await session.finish()).actions, 0);
  } finally {
    await session.finish();
  }
});
