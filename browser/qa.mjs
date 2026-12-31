import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { lstat, readFile, writeFile } from "node:fs/promises";
import { isAbsolute } from "node:path";
import { fileURLToPath } from "node:url";
import axe from "axe-core";
import pixelmatch from "pixelmatch";
import { PNG } from "pngjs";
import { createContext, devices, origin, prepareOutput, privatePath } from "./runtime.mjs";

export const gateKeys = ["coverage", "geometry", "visual_comparison", "runtime", "functionality", "accessibility", "readiness"];
const sectionPaths = ["personal", "professional", "preferences"];
const routeFor = (section, editor = false) => "/account/" + section + (editor ? "?edit=1" : "");

const overviewGuidance = "Update your personal details, job information, and account preferences.";
const sectionLabels = (version) => version === 2 ? ["Personal Details", "Job & Employer", "Account Preferences"]
  : ["Personal Information", "Professional Information", "Account Preferences"];

export function requiredScreens(version) {
  const labels = sectionLabels(version);
  const editor = routeFor("professional", true);
  const tabs = sectionPaths.map((section) => "tab-" + section);
  const editorGeometry = ["account-link", "heading", "profile-panel", "tabs", "back", ...tabs];
  return [
    { id: "dashboard", path: "/", copy: ["Your money, in view.", "Budget summary", "Account"], geometry: ["account-link", "heading", "budget"] },
    {
      id: "overview", path: "/account",
      copy: ["Your profile", "Account overview", "Edit Profile", ...labels, ...(version === 3 ? [overviewGuidance] : [])],
      geometry: ["account-link", "heading", "edit-profile", "profile-panel",
        ...sectionPaths.map((section) => "section-" + section), ...(version === 3 ? ["overview-guidance"] : [])],
    },
    ...sectionPaths.flatMap((section, index) => [
      {
        id: section, path: routeFor(section), copy: ["Your profile", "Edit Profile", labels[index]],
        geometry: ["account-link", "heading", "edit-profile", "profile-panel", "tabs", ...tabs],
      },
      {
        id: section + "-editor", path: routeFor(section, true),
        copy: ["Edit profile", "Save changes", ...labels],
        geometry: [...editorGeometry, "save", ...(section === "professional" ? ["title", "employer"]
          : section === "personal" ? ["name", "email"] : ["notifications"])],
      },
    ]),
    { id: "loading", path: editor, copy: ["Loading your profile…"], geometry: [...editorGeometry, "loading"] },
    { id: "load-error", path: editor, copy: ["We couldn’t load your profile.", "Try again"], geometry: [...editorGeometry, "load-error", "load-retry"] },
    { id: "title-required", path: editor, copy: ["Enter a job title."], geometry: [...editorGeometry, "title", "title-error", "save"] },
    { id: "save-progress", path: editor, copy: ["Saving…"], geometry: [...editorGeometry, "title", "save"] },
    { id: "save-error", path: editor, copy: ["We couldn’t save your changes.", "Try saving again."], geometry: [...editorGeometry, "title", "save", "save-error"] },
    { id: "save-success", path: editor, copy: ["Changes saved."], geometry: [...editorGeometry, "title", "save", "save-status"] },
  ];
}

async function save(output, filename, data) {
  await writeFile(privatePath(output, filename), JSON.stringify(data, null, 2) + "\n", { mode: 0o600 });
  return filename;
}

function pauseFixtureRequest(page, method) {
  let release;
  const resume = new Promise((resolve) => { release = resolve; });
  const ready = page.route("**/api/profile", async (route) => {
    if (route.request().method() === method) await resume;
    await route.fallback();
  });
  return {
    ready,
    async release() {
      release();
      const selector = method === "GET" ? '[data-geometry="loading"]' : '[data-geometry="save"]:disabled';
      try {
        await page.locator(selector).waitFor({ state: "hidden" });
      } finally {
        await page.unroute("**/api/profile");
      }
    },
  };
}

export async function prepareScreen(runtime, screen) {
  const { page } = runtime;
  let pause;
  try {
    if (screen.id === "loading" || screen.id === "save-progress") {
      pause = pauseFixtureRequest(page, screen.id === "loading" ? "GET" : "PATCH");
      await pause.ready;
    }
    if (screen.id === "load-error" || screen.id === "save-error") {
      await page.route("**/api/profile", async (route) => {
        const expected = screen.id === "load-error" ? "GET" : "PATCH";
        if (route.request().method() === expected) {
          await route.fulfill({ status: 503, json: { error: "unavailable" } });
        } else await route.fallback();
      });
    }
    await runtime.open(screen.path);
    if (screen.id === "loading") {
      await page.locator('[data-geometry="loading"]').waitFor();
    } else if (screen.path !== "/") {
      await page.locator('[data-geometry="loading"]').waitFor({ state: "hidden" });
    }
    if (["title-required", "save-progress", "save-error", "save-success"].includes(screen.id)) {
      const title = page.getByRole("textbox", { name: "Job title" });
      await title.fill(screen.id === "title-required" ? "" : "Product Designer");
      await page.getByRole("button", { name: "Save changes" }).click();
    }
    const stateSelector = {
      "load-error": '[data-geometry="load-error"]',
      "title-required": '[data-geometry="title-error"]',
      "save-progress": '[data-geometry="save"]:disabled',
      "save-error": '[data-geometry="save-error"]',
      "save-success": '[data-geometry="save-status"]:has-text("Changes saved.")',
    }[screen.id];
    if (stateSelector) await page.locator(stateSelector).waitFor();
  } catch (error) {
    await pause?.release();
    await page.unroute("**/api/profile");
    throw error;
  }
  return async () => {
    await pause?.release();
    if (screen.id === "load-error" || screen.id === "save-error") await page.unroute("**/api/profile");
  };
}

async function geometry(page, keys) {
  const boxes = await Promise.all(keys.map(async (key) => {
    const element = page.locator('[data-geometry="' + key + '"]');
    const box = (await element.count()) === 1 ? await element.boundingBox() : null;
    return [key, box ?? null];
  }));
  return Object.fromEntries(boxes);
}

export async function captureReference(browser, options) {
  const output = await prepareOutput(options.output_dir);
  const manifest = {
    fixture: "penny-offline-rendered-reference",
    version: options.version,
    mask_policy: "No dynamic areas are masked.",
    screens: {},
  };
  for (const device of Object.keys(devices)) {
    const runtime = await createContext(browser, { ...options, device, video: false, trace: false, expectedFixtureErrors: true });
    try {
      manifest.screens[device] = {};
      for (const screen of requiredScreens(options.version)) {
        const release = await prepareScreen(runtime, screen);
        const image = device + "-" + screen.id + ".png";
        await runtime.capture(image);
        manifest.screens[device][screen.id] = {
          image,
          rects: await geometry(runtime.page, screen.geometry),
          masks: [],
        };
        await release();
      }
    } finally {
      await runtime.close();
    }
  }
  await save(output, "manifest.json", manifest);
  return manifest;
}

export function compareImages(expected, actual, masks, threshold) {
  if (expected.width !== actual.width || expected.height !== actual.height) {
    throw new Error("Reference viewport and prototype viewport have different dimensions");
  }
  const { width, height } = expected;
  const diff = new PNG({ width, height });
  const mask = new PNG({ width, height });
  const area = new Uint8Array(width * height);
  for (const region of masks) {
    const { x, y, width: w, height: h, rationale } = region;
    if (![x, y, w, h].every(Number.isInteger) || Math.min(x, y) < 0 || w <= 0 || h <= 0 ||
        x + w > width || y + h > height || typeof rationale !== "string" || !rationale.trim()) {
      throw new Error("Reference contains an invalid mask region");
    }
    for (let row = y; row < y + h; row += 1) area.fill(1, row * width + x, row * width + x + w);
  }
  pixelmatch(expected.data, actual.data, diff.data, width, height, { threshold, includeAA: false, diffMask: true });
  let unmasked = width * height;
  let changed = 0;
  for (let index = 0; index < area.length; index += 1) {
    const alpha = index * 4 + 3;
    if (area[index]) {
      unmasked -= 1;
      diff.data[alpha] = 0;
      mask.data[alpha] = 255;
    } else if (diff.data[alpha]) {
      changed += 1;
    }
  }
  if (!unmasked) throw new Error("Reference masks cover the entire viewport");
  return { changed, unmasked, fraction: changed / unmasked, diff, mask };
}

async function auditScreen(page) {
  await page.evaluate(axe.source);
  const results = await page.evaluate(async () => {
    const axe = window.axe;
    const options = { runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"] } };
    const { violations, incomplete } = await axe.run(document, options);
    const summarize = (rules) => rules.map((rule) => ({
      id: rule.id,
      impact: rule.impact,
      help: rule.help,
      targets: rule.nodes.map((node) => node.target),
    }));
    function luminance(red, green, blue) {
      const linear = [red, green, blue].map((channel) => {
        const value = channel / 255;
        return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
      });
      return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2];
    }
    function solidColor(value) {
      const color = value.match(/^rgb\((\d+), (\d+), (\d+)\)$/);
      return color ? luminance(...color.slice(1).map(Number)) : null;
    }
    function measureContrast(target) {
      if (target.length !== 1 || typeof target[0] !== "string") return { target, result: "unavailable" };
      const element = document.querySelector(target[0]);
      if (!element) return { target, result: "unavailable" };
      const style = getComputedStyle(element);
      const text = solidColor(style.color);
      let background = null;
      for (let ancestor = element; ancestor; ancestor = ancestor.parentElement) {
        const ancestorStyle = getComputedStyle(ancestor);
        if (ancestorStyle.backgroundImage !== "none" || Number(ancestorStyle.opacity) !== 1) {
          return { target, result: "unavailable" };
        }
        if (background === null) {
          background = solidColor(ancestorStyle.backgroundColor);
          if (background === null && ancestorStyle.backgroundColor !== "rgba(0, 0, 0, 0)") {
            return { target, result: "unavailable" };
          }
        }
      }
      if (text === null || background === null) return { target, result: "unavailable" };
      const ratio = (Math.max(text, background) + 0.05) / (Math.min(text, background) + 0.05);
      const size = parseFloat(style.fontSize);
      const large = size >= 24 || (size >= 18.66 && Number(style.fontWeight) >= 700);
      const minimum = large ? 3 : 4.5;
      return { target, ratio, minimum, result: ratio >= minimum ? "pass" : "fail" };
    }
    const contrastReview = incomplete
      .filter((rule) => rule.id === "color-contrast")
      .flatMap((rule) => rule.nodes.map((node) => measureContrast(node.target)));
    const controls = [...document.querySelectorAll("main a, main button, main input, header a")];
    const smallTargets = controls.filter((element) => {
      const box = element.getBoundingClientRect();
      return box.width > 0 && box.height > 0 && Math.min(box.width, box.height) < 24;
    }).map((element) => element.getAttribute("id") || element.textContent.trim() || element.tagName);
    return { violations: summarize(violations), incomplete: summarize(incomplete), contrastReview, smallTargets };
  });
  return results;
}

async function measureDevice(browser, options, device, designDir, manifest, approval, approvedImages, tolerances) {
  const dir = device;
  const runtime = await createContext(browser, {
    ...options, output_dir: privatePath(options.output_dir, dir), device, video: false, expectedFixtureErrors: true,
  });
  const measured = { coverage: [], geometry: [], visual: [], runtime: [], accessibility: [] };
  const { page, output } = runtime;
  try {
    for (const screen of requiredScreens(options.version)) {
      let release;
      try {
        release = await prepareScreen(runtime, screen);
      } catch (error) {
        measured.coverage.push({ screen: screen.id, missing: screen.copy, reason: error.message.split("\n")[0] });
        measured.geometry.push({ screen: screen.id, comparisons: screen.geometry.map((key) => ({ key, result: "unavailable" })) });
        const failureImage = await runtime.capture(screen.id + ".png");
        measured.visual.push({ screen: screen.id, screenshot: dir + "/" + failureImage, result: "unavailable" });
        continue;
      }
      // The legacy fault fixture may inject this here. Workspace QA passes no
      // browser fault switch and measures the actual production CSS.
      if (options.fault === "displacement" && screen.id === "overview") {
        await page.locator("#edit-profile").evaluate((element) => { element.style.transform = "translateX(8px)"; });
      }
      const image = await runtime.capture(screen.id + ".png");
      const actualBoxes = await geometry(page, screen.geometry);
      const actualText = await page.locator("body").innerText();
      const missing = screen.copy.filter((value) => !actualText.includes(value));
      measured.coverage.push({ screen: screen.id, missing, screenshot: dir + "/" + image });

      const design = manifest?.screens?.[device]?.[screen.id];
      const comparisons = Object.entries(actualBoxes).map(([key, box]) => {
        const expected = design?.rects?.[key];
        const delta = expected && box ? Object.fromEntries(
          ["x", "y", "width", "height"].map((axis) => [axis, Math.abs(box[axis] - expected[axis])]),
        ) : null;
        return {
          key,
          expected: expected ?? null,
          actual: box,
          delta,
          result: !delta ? "unavailable" : Math.max(...Object.values(delta)) <= tolerances.geometry ? "pass" : "fail",
        };
      });
      measured.geometry.push({ screen: screen.id, comparisons });
      const comparison = { screen: screen.id, screenshot: dir + "/" + image, result: "unavailable" };
      if (design?.image) {
        try {
          if (typeof design.image !== "string" || !/^[a-z0-9][a-z0-9_.-]*\.png$/i.test(design.image)) {
            throw new Error("Invalid design reference image name");
          }
          const source = privatePath(designDir, design.image);
          const referenceName = screen.id + "-reference.png";
          const referenceBytes = await readRegular(source);
          if (approval.approved && sha256(referenceBytes) !== approvedImages[design.image]) {
            throw new Error("Reference image changed after approval verification");
          }
          await writeFile(privatePath(output, referenceName), referenceBytes);
          comparison.reference = dir + "/" + referenceName;
          const expected = PNG.sync.read(referenceBytes);
          const actual = PNG.sync.read(await readFile(privatePath(output, image)));
          const { diff, mask, ...metrics } = compareImages(expected, actual, design.masks ?? [], tolerances.threshold);
          const diffName = screen.id + "-diff.png";
          const maskName = screen.id + "-mask.png";
          await writeFile(privatePath(output, diffName), PNG.sync.write(diff));
          await writeFile(privatePath(output, maskName), PNG.sync.write(mask));
          Object.assign(comparison, metrics, {
            difference: dir + "/" + diffName,
            mask: dir + "/" + maskName,
            result: !approval.approved ? "unavailable" : metrics.fraction <= tolerances.pixels ? "pass" : "fail",
          });
        } catch (error) {
          comparison.reason = error.message;
        }
      }
      measured.visual.push(comparison);

      const dimensions = await page.evaluate(() => ({
        viewport: document.documentElement.clientWidth,
        document: document.documentElement.scrollWidth,
        height: document.documentElement.scrollHeight,
      }));
      measured.runtime.push({ screen: screen.id, horizontal_overflow: dimensions.document > dimensions.viewport, dimensions });
      measured.accessibility.push({ screen: screen.id, ...(await auditScreen(page)) });
      await release();
    }
  } finally {
    await runtime.close();
  }
  measured.diagnostics = runtime.diagnostics;
  return measured;
}

export async function verifyBehavior(browser, options, device) {
  const evidenceDir = "behavior-" + device;
  const runtime = await createContext(browser, {
    ...options, output_dir: privatePath(options.output_dir, evidenceDir), device, video: false, failSaves: 1, failLoads: 1,
  });
  const { page, startingFixture } = runtime;
  const checks = [];
  async function check(key, predicate) {
    try {
      const details = await predicate();
      checks.push({ key, result: "pass", ...(details === undefined ? {} : { details }) });
    } catch (error) {
      checks.push({ key, result: "fail", reason: error.message.split("\n")[0] });
    }
  }
  const edit = () => page.getByRole("link", { name: "Edit Profile", exact: true });
  const saveButton = () => page.getByRole("button", { name: "Save changes" });
  const title = () => page.getByRole("textbox", { name: "Job title" });
  const employer = () => page.getByRole("textbox", { name: "Employer" });
  const account = () => page.getByRole("link", { name: "Account", exact: true });
  const back = () => page.getByRole("link", { name: /Back to profile/ });
  async function pathIs(path) {
    await page.waitForURL(origin + path);
    assert.equal(page.url(), origin + path);
  }
  const tabs = () => page.getByRole("navigation", { name: "Profile sections" });
  const currentTab = () => tabs().locator('[aria-current="page"]');
  // History updates precede React's route commit and focus effect. Observe
  // the actual focused element using the same bounded wait as the page.
  async function expectFocus(element) {
    try {
      await element.and(page.locator(":focus")).waitFor({ state: "attached" });
    } catch (error) {
      if (error.name !== "TimeoutError") throw error;
      // The evidence summary retains only the first line of a failed check.
      throw new Error(`Timed out waiting for keyboard focus on ${element}`, { cause: error });
    }
  }
  const labels = sectionLabels(options.version);
  async function editorIs(section) {
    const path = routeFor(section, true);
    await pathIs(path);
    const fieldName = {
      personal: "Full name",
      professional: "Job title",
      preferences: "Email me about my budget",
    }[section];
    await page.getByRole(section === "preferences" ? "checkbox" : "textbox", { name: fieldName }).waitFor();
    assert.deepEqual(await tabs().getByRole("link").allTextContents(), labels);
    const selected = labels[sectionPaths.indexOf(section)];
    assert.deepEqual(await currentTab().allTextContents(), [selected], "Expected one current editor tab");
    return { path, selected, field: fieldName };
  }

  try {
    await check("profile.load.recovery", async () => {
      await runtime.open("/");
      await account().click();
      await pathIs("/account");
      await page.getByRole("alert").getByText("We couldn’t load your profile.").waitFor();
      await page.getByRole("button", { name: "Try again" }).click();
      await page.getByText(startingFixture.email, { exact: true }).waitFor();
      await runtime.capture("recovered-load.png");
    });
    await check("account.entry", async () => {
      await runtime.open("/");
      await account().click();
      await pathIs("/account");
      await page.getByRole("heading", { name: "Account overview" }).waitFor();
    });
    await check("profile.overview.entry", async () => {
      await runtime.open("/account");
      if (options.fault === "wrong_destination") {
        await edit().evaluate((element) => {
          element.addEventListener("click", (event) => {
            event.preventDefault();
            event.stopPropagation();
            location.assign("/account/preferences?edit=1");
          }, { once: true });
        });
      }
      await edit().click();
      const entry = await editorIs("personal");
      await back().click();
      await pathIs("/account");
      if (options.fault === "missing_focus") {
        await expectFocus(edit());
        await edit().evaluate((element) => element.blur());
      }
      await check("profile.return.focus", async () => {
        await expectFocus(edit());
        return { path: "/account", focused: "edit-profile" };
      });
      return entry;
    });
    for (const [index, section] of sectionPaths.entries()) {
      await check("profile." + section + ".entry", async () => {
        await runtime.open("/account");
        await page.locator('[data-geometry="section-' + section + '"]').click();
        await pathIs(routeFor(section));
        await edit().click();
        const entry = await editorIs(section);
        await back().click();
        await pathIs(routeFor(section));
        await expectFocus(edit());
        return { ...entry, returnedTo: routeFor(section), focused: "edit-profile" };
      });
      await check("profile." + section + ".tab", async () => {
        const other = sectionPaths[(index + 1) % sectionPaths.length];
        await runtime.open(routeFor(other));
        const tab = page.locator('[data-geometry="tab-' + section + '"]');
        await tab.click();
        await pathIs(routeFor(section));
        await tab.and(currentTab()).waitFor();
        assert.equal(await tab.getAttribute("aria-current"), "page");
        await expectFocus(page.locator("main"));
        await runtime.open(routeFor(other, true));
        await tab.click();
        const editor = await editorIs(section);
        await expectFocus(page.locator("main"));
        return { readPath: routeFor(section), editor };
      });
      await check("profile." + section + ".back", async () => {
        await runtime.open(routeFor(section));
        await page.getByRole("link", { name: /Back to overview/ }).click();
        await pathIs("/account");
        await expectFocus(page.locator("main"));
        return { path: "/account", focused: "main" };
      });
    }
    await check("profile.navigation.history", async () => {
      await runtime.open("/account");
      await edit().click();
      await editorIs("personal");
      await page.getByRole("link", { name: /Professional Information|Job & Employer/ }).click();
      await editorIs("professional");
      await page.goBack();
      const returned = await editorIs("personal");
      await expectFocus(page.locator("main"));
      return returned;
    });
    await check("profile.loading", async () => {
      const screen = requiredScreens(options.version).find((item) => item.id === "loading");
      const done = await prepareScreen(runtime, screen);
      try {
        await page.getByRole("status").getByText("Loading your profile…").waitFor();
        assert.equal(await title().count(), 0);
        await runtime.capture("loading.png");
      } finally {
        await done();
      }
    });
    await check("title.input", async () => {
      await runtime.open(routeFor("professional", true));
      await title().fill("Product Designer");
      assert.equal(await title().inputValue(), "Product Designer");
      assert.equal(await title().getAttribute("required"), "");
      assert.deepEqual(runtime.readFixture(), startingFixture);
    });
    await check("profile.keyboard", async () => {
      await runtime.open("/account");
      await edit().focus();
      await page.keyboard.press("Enter");
      await editorIs("personal");
      await expectFocus(page.locator("main"));
      await page.getByRole("link", { name: /Professional Information|Job & Employer/ }).focus();
      await page.keyboard.press("Enter");
      await editorIs("professional");
      // Wait for the route's focus effect before moving into the form.
      await expectFocus(page.locator("main"));
      await title().focus();
      await expectFocus(title());
      await page.keyboard.press("Control+a");
      await page.keyboard.press("Backspace");
      assert.equal(await title().inputValue(), "", "Keyboard did not clear the job title");
      await page.keyboard.press("Tab");
      await expectFocus(employer());
      await page.keyboard.press("Tab");
      await expectFocus(saveButton());
      await page.keyboard.press("Enter");
      await check("title.required", async () => {
        await page.getByText("Enter a job title.").waitFor();
        await expectFocus(title());
        assert.deepEqual(runtime.readFixture(), startingFixture);
        await runtime.capture("validation.png");
      });
    });
    await check("profile.save.recovery", async () => {
      await runtime.open(routeFor("professional", true));
      await title().fill("Product Designer");
      await saveButton().click();
      await check("save.error", async () => {
        await page.getByRole("alert").getByText(/We couldn’t save/).waitFor();
        await expectFocus(page.getByRole("alert"));
        assert.equal(await title().inputValue(), "Product Designer");
        assert.deepEqual(runtime.readFixture(), startingFixture);
        await runtime.capture("failed-save.png");
        return { fixtureUnchanged: true, editRetained: true, focused: "save-error" };
      });
      await saveButton().click();
      await check("save.success", async () => {
        await page.getByText("Changes saved.").waitFor();
        assert.deepEqual(runtime.readFixture(), { ...startingFixture, title: "Product Designer" });
        await runtime.capture("saved.png");
        return { title: runtime.readFixture().title, employerUnchanged: true };
      });
      assert.equal(checks.find((row) => row.key === "save.error").result, "pass", "Save did not preserve the failed edit");
      assert.equal(checks.find((row) => row.key === "save.success").result, "pass", "Save retry did not succeed");
    });
    await check("profile.title.persisted", async () => {
      await page.reload();
      const entry = await editorIs("professional");
      assert.equal(await title().inputValue(), "Product Designer");
      assert.equal(await employer().inputValue(), startingFixture.employer);
      assert.deepEqual(runtime.readFixture(), { ...startingFixture, title: "Product Designer" });
      await runtime.capture("persisted.png");
      return { ...entry, reloaded: true, title: runtime.readFixture().title, employerUnchanged: true };
    });
  } finally {
    await runtime.close();
  }
  return { device, checks, trace: evidenceDir + "/trace.zip" };
}

async function verifyReadiness(browser, options) {
  const main = await createContext(browser, {
    ...options, device: "desktop", output_dir: privatePath(options.output_dir, "isolation-a"), video: true,
  });
  let other;
  let reset;
  const checks = [];
  async function check(key, operation) {
    try {
      await operation();
      checks.push({ key, result: "pass" });
    } catch (error) {
      checks.push({ key, result: "fail", reason: error.message.split("\n")[0] });
    }
  }
  try {
    const secondFixture = await save(options.output_dir, "readiness-account-b.json", {
      ...main.startingFixture, name: "Robin Test", email: "mock-account-b@example.invalid", title: "Independent test account",
    });
    other = await createContext(browser, {
      ...options, binding: undefined, fixture_file: privatePath(options.output_dir, secondFixture),
      fault: undefined, device: "desktop", output_dir: privatePath(options.output_dir, "isolation-b"), video: false,
    });
    await check("two_session_isolation", async () => {
      await main.open(routeFor("professional", true));
      await main.page.evaluate(() => {
        localStorage.setItem("isolation", "only-in-a");
        document.cookie = "isolation=only-in-a; SameSite=Strict";
      });
      await main.page.getByRole("textbox", { name: "Job title" }).fill("private A canary");
      await main.page.getByRole("button", { name: "Save changes" }).click();
      await main.page.getByText("Changes saved.").waitFor();
      assert.equal(main.readFixture().title, "private A canary");
      await other.open(routeFor("professional", true));
      const isolated = await other.page.evaluate(() => ({
        storage: localStorage.getItem("isolation"),
        cookie: document.cookie.includes("only-in-a"),
      }));
      assert.deepEqual(isolated, { storage: null, cookie: false });
      assert.deepEqual(other.readFixture(), other.startingFixture);
      assert.notEqual(other.startingFixture.email, main.startingFixture.email);
      assert.equal(await other.page.getByRole("textbox", { name: "Job title" }).inputValue(), other.startingFixture.title);
      await other.page.getByRole("textbox", { name: "Job title" }).fill("private B canary");
      await other.page.getByRole("button", { name: "Save changes" }).click();
      await other.page.getByText("Changes saved.").waitFor();
      assert.equal(other.readFixture().title, "private B canary");
      assert.equal(main.readFixture().title, "private A canary");
      await other.capture("isolated.png");
    });
    await check("fresh_fixture_reset", async () => {
      reset = await createContext(browser, {
        ...options, device: "desktop", output_dir: privatePath(options.output_dir, "isolation-reset"),
        trace: false, video: false,
      });
      await reset.open(routeFor("professional", true));
      assert.equal(
        await reset.page.getByRole("textbox", { name: "Job title" }).inputValue(),
        main.startingFixture.title,
      );
      assert.deepEqual(reset.readFixture(), main.startingFixture);
      assert.equal(await reset.page.evaluate(() => localStorage.getItem("isolation")), null);
      await reset.capture("reset.png");
    });
    await check("outbound_network_block", async () => {
      await assert.rejects(main.page.goto("https://example.invalid/"));
      assert.ok(main.diagnostics.denied > 0, "Network guard did not intercept the request");
    });
  } finally {
    await Promise.all([main.close(), other?.close(), reset?.close()]);
  }
  await check("recording_smoke_test", async () => {
    const recordings = ["isolation-a/trace.zip", "isolation-a/video.webm", "isolation-b/isolated.png"];
    const sizes = await Promise.all(recordings.map(async (file) => (await readFile(privatePath(options.output_dir, file))).length));
    assert.ok(sizes.every((size) => size > 0));
  });
  return checks;
}

function gate(key, result, evidence, reason) {
  return { key, required: true, result, evidence, reason };
}

function resultFor(items) {
  return items.includes("fail") ? "fail" : !items.length || items.includes("unavailable") ? "unavailable" : "pass";
}

const interactionRows = [
  ["account.entry", "dashboard", "account", "account.overview"],
  ["profile.overview.entry", "account.overview", "profile.edit", "profile.personal"],
  ...sectionPaths.flatMap((name) => {
    const screen = "profile." + name;
    return [
      [screen + ".entry", screen, "profile.edit", screen],
      [screen + ".tab", screen, "tab." + name, screen],
      [screen + ".back", screen, "back", "account.overview"],
    ];
  }),
  ["title.input", "profile.professional.editor", "title", null],
  ["title.required", "title.required", "state", null],
  ["save.success", "profile.professional.editor", "save", null],
  ["save.success", "save.success", "state", null],
  ["save.error", "save.error", "state", null],
  ["profile.loading", "profile.loading", "state", null],
  ["profile.load.recovery", "profile.loading", "retry", null],
  ["profile.keyboard", "profile.professional.editor", "keyboard", null],
  ["profile.navigation.history", "profile.professional.editor", "history", "profile.personal.editor"],
];

function checkSpecification(options, behavior) {
  const expected = new Map(interactionRows.map((row) => [JSON.stringify(row), row]));
  const issues = [];
  const rows = options.interaction_spec;
  if (rows === undefined && !options.binding) {
    return {
      source: "built-in fixture contract",
      issues,
      interactions: interactionRows.map(([check, screen, element]) => ({ check, screen, element })),
    };
  }
  const seen = new Set();
  if (!Array.isArray(rows)) {
    return { source: "approved interaction specification", issues: ["missing required specification"], interactions: [] };
  }
  const interactions = rows.map((row) => {
    const { check, screen, element, node, destination } = row ?? {};
    const key = JSON.stringify([check, screen, element, destination]);
    const designNode = options.design_nodes?.[screen + "." + element];
    if (!expected.has(key) || seen.has(key) || typeof node !== "string" || !node || node !== designNode) {
      issues.push("invalid or repeated interaction binding: " + screen + "." + element + " (" + check + ")");
    }
    seen.add(key);
    return {
      check, screen, element, node, destination,
      devices: behavior.map(({ device, checks }) => ({ device, result: checks.find((item) => item.key === check)?.result ?? "unavailable" })),
    };
  });
  for (const [key, row] of expected) {
    if (!seen.has(key)) issues.push("missing required interaction: " + row[1] + "." + row[2] + " (" + row[0] + ")");
  }
  return { source: "approved interaction specification", issues, interactions };
}

const sha256 = (content) => createHash("sha256").update(content).digest("hex");

async function readRegular(path) {
  if (!(await lstat(path)).isFile()) throw new Error("Reference must be a regular file");
  return readFile(path);
}

export async function referenceApproval(designDir, manifest, manifestBytes) {
  const blocked = (reason) => ({ approved: false, reason });
  if (!manifest) return blocked("reference manifest is unavailable");
  const approval = await readRegular(privatePath(designDir, "approval.json")).then(JSON.parse).catch(() => null);
  if (!approval || approval.decision !== "approved" || typeof approval.reviewer !== "string" ||
      !approval.reviewer.trim() || !["synthetic", "paper"].includes(approval.kind) ||
      (manifest.fixture === "penny-offline-rendered-reference") !== (approval.kind === "synthetic")) {
    return blocked("a separate reviewer approval is required");
  }
  const digest = sha256(manifestBytes);
  if (approval.manifest_sha256 !== digest) return blocked("approved manifest digest differs from the reference");
  const images = Object.values(manifest.screens ?? {}).flatMap((screens) => Object.values(screens ?? {}).map((screen) => screen?.image));
  if (images.length !== new Set(images).size || images.length !== Object.keys(approval.images ?? {}).length) {
    return blocked("reference images must have individual reviewer-approved digests");
  }
  for (const name of images) {
    if (typeof name !== "string" || !/^[a-z0-9][a-z0-9_.-]*\.png$/i.test(name)) {
      return blocked("reference image name is invalid");
    }
    const path = privatePath(designDir, name);
    const info = await lstat(path).catch(() => null);
    if (!info?.isFile() || sha256(await readFile(path)) !== approval.images[name]) {
      return blocked("approved image digest differs from the reference: " + name);
    }
  }
  return { approved: true, reviewer: approval.reviewer, kind: approval.kind, manifest_sha256: digest, images: approval.images };
}

function missingReferences(manifest, screens) {
  const missing = [];
  for (const device of Object.keys(devices)) {
    for (const screen of screens) {
      const reference = manifest?.screens?.[device]?.[screen.id];
      const absent = screen.geometry.filter((key) => {
        const rect = reference?.rects?.[key];
        return !rect || ["x", "y", "width", "height"].some((axis) => !Number.isFinite(rect[axis]));
      });
      if (!reference?.image || absent.length) missing.push({ device, screen: screen.id, elements: absent });
    }
  }
  return missing;
}

export function repairRoutes(checks, { missing, specification, approval, constraints }) {
  return checks.filter((check) => check.result !== "pass").map(({ key, result }) => {
    let owner = "engineer";
    let reason = "The production candidate failed a required check.";
    if ((key === "coverage" && specification.issues.length) ||
        (["coverage", "geometry", "visual_comparison"].includes(key) && missing.length)) {
      owner = "designer";
      reason = "Required design states, element measurements, or interaction bindings are missing.";
    } else if ((key === "visual_comparison" && !approval.approved) || (key === "coverage" && constraints.length)) {
      owner = "director";
      reason = key === "coverage" ? "A blocking product constraint needs a decision." : approval.reason;
    } else if (result === "unavailable") {
      reason = "The required prototype evidence is unavailable.";
    }
    return { owner, role: owner, gate: key, reason };
  });
}

export async function runQa(browser, options) {
  if (![1, 2, 3].includes(options.version)) throw new Error("Unknown reference version");
  if (options.binding && ![options.design_dir, options.fixture_file].every(
    (path) => typeof path === "string" && isAbsolute(path)
  )) {
    throw new Error("Bound QA requires pinned design_dir and fixture_file paths");
  }
  const output = await prepareOutput(options.output_dir);
  if (options.binding) await save(output, "qa-binding.json", options.binding);
  const designDir = options.design_dir ?? fileURLToPath(new URL("../templates/react/reference/v" + options.version, import.meta.url));
  const manifestBytes = await readRegular(privatePath(designDir, "manifest.json")).catch(() => null);
  let manifest = null;
  try {
    if (manifestBytes) manifest = JSON.parse(manifestBytes);
  } catch {
    // Missing or unreadable references remain a required design blocker.
  }
  if (manifest && manifest.version !== options.version) throw new Error("Reference revision does not match candidate");
  const tolerances = {
    geometry: options.geometry_px ?? 4,
    pixels: options.pixel_fraction ?? 0.02,
    threshold: options.pixelmatch_threshold ?? 0.1,
  };
  const faults = ["displacement", "broken_asset", "wrong_destination", "missing_focus", "failed_save"];
  if (options.fault && !faults.includes(options.fault)) throw new Error("Unknown QA fault");
  if (!Number.isFinite(tolerances.geometry) || tolerances.geometry < 0 ||
      ![tolerances.pixels, tolerances.threshold].every((value) => Number.isFinite(value) && value >= 0 && value <= 1)) {
    throw new Error("Invalid comparison tolerances");
  }
  const { images: approvedImages, ...approval } = await referenceApproval(designDir, manifest, manifestBytes);
  const screens = requiredScreens(options.version);
  const missing = missingReferences(manifest, screens);
  const constraints = options.blocking_product_constraints ?? [];
  if (!Array.isArray(constraints)) throw new Error("Product constraints must be a list");
  const settings = { ...options, output_dir: output };
  const deviceNames = Object.keys(devices);
  const measurements = await Promise.all(deviceNames.map((device) => measureDevice(
    browser, settings, device, designDir, manifest, approval, approvedImages, tolerances,
  )));
  const behavior = await Promise.all(deviceNames.map((device) => verifyBehavior(browser, settings, device)));
  const readiness = await verifyReadiness(browser, { ...settings, fault: undefined });
  const specification = checkSpecification(settings, behavior);
  const coverage = await save(output, "coverage.json", {
    devices: measurements.map((item) => item.coverage), specification, missing_design: missing,
    blocking_product_constraints: constraints,
  });
  const displacements = measurements.flatMap(({ geometry }, index) => geometry.flatMap(
    ({ screen, comparisons }) => comparisons.filter(({ result }) => result === "fail").map(
      ({ key, ...measurement }) => ({ device: deviceNames[index], screen, element: key, ...measurement }),
    ),
  ));
  const geometryFile = await save(output, "geometry.json", {
    tolerance_css_px: tolerances.geometry, device_order: deviceNames,
    devices: measurements.map((item) => item.geometry), displacements,
  });
  const visual = await save(output, "visual.json", {
    threshold: tolerances.threshold,
    fraction_limit: tolerances.pixels,
    reviewer_approved: approval.approved,
    approval,
    reference_source: manifest?.fixture ?? "unavailable",
    devices: measurements.map((item) => item.visual),
  });
  const runtime = await save(output, "runtime.json", measurements.map((item, index) => ({
    device: deviceNames[index], layout: item.runtime, diagnostics: item.diagnostics,
  })));
  const functionality = await save(output, "functionality.json", behavior);
  const accessibility = await save(output, "accessibility.json", measurements.map((item) => item.accessibility));
  const readinessFile = await save(output, "readiness.json", readiness);
  const reports = measurements.flatMap((item) => item.accessibility);
  const behaviorChecks = behavior.flatMap((item) => item.checks);
  const behaviorPass = (key) => behaviorChecks.filter((check) => check.key === key).length === deviceNames.length &&
    behaviorChecks.filter((check) => check.key === key).every((check) => check.result === "pass");
  const violations = reports.flatMap((report) => report.violations);
  const scoped = (result) => result ? "pass" : "fail";
  const unresolvedRules = reports.flatMap((report) => report.incomplete).filter((rule) => rule.id !== "color-contrast");
  const contrast = reports.flatMap((report) => report.contrastReview).map((review) => review.result);
  const axeResult = violations.length ? "fail" :
    unresolvedRules.length || reports.length !== deviceNames.length * screens.length ? "unavailable" : "pass";
  const accessibilityChecks = [
    gate("axe", axeResult, [accessibility], "WCAG A/AA rules across required screen and device pairs"),
    gate("keyboard", scoped(behaviorPass("profile.keyboard")), [functionality], "Keyboard navigation, validation and form activation"),
    gate("focus", scoped(behaviorPass("profile.return.focus") && behaviorPass("profile.keyboard")), [functionality], "Focus after opening an editor, returning and invalid submission"),
    gate("names", scoped(!violations.some((item) => /name|label/.test(item.id))), [accessibility], "Interactive names and associated form labels"),
    gate("targets", scoped(reports.every((report) => report.smallTargets.length === 0)), [accessibility], "Interactive targets at least 24 by 24 CSS pixels"),
    gate("contrast", resultFor([...contrast, scoped(!violations.some((item) => item.id === "color-contrast"))]), [accessibility], "Applicable text contrast and computed review of inconclusive axe targets"),
  ];
  const checks = [
    gate("coverage", missing.length || specification.issues.length ? "unavailable" :
      scoped(!constraints.length && measurements.every((item) => item.coverage.every((screen) => screen.missing.length === 0))),
      [coverage], "Approved routes, states, interaction bindings and copy"),
    gate("geometry", resultFor(measurements.flatMap((item) => item.geometry.flatMap((screen) => screen.comparisons.map((box) => box.result)))), [geometryFile], "Per-axis bounding boxes across required devices"),
    gate("visual_comparison", resultFor(measurements.flatMap((item) => item.visual.map((screen) => screen.result))), [visual], "Per-viewport comparison with approved synthetic design references and declared masks"),
    gate("runtime", resultFor(measurements.map((item) => (
      item.diagnostics.brokenAssets || item.diagnostics.unexpectedConsole || item.diagnostics.pageErrors ||
        item.runtime.some((screen) => screen.horizontal_overflow) ? "fail" :
        item.runtime.length !== screens.length ? "unavailable" : "pass"
    ))), [runtime], "Asset requests, console and horizontal overflow"),
    gate("functionality", resultFor([...behaviorChecks.map((check) => check.result),
      ...interactionRows.map(([key]) => behaviorPass(key) ? "pass" : "fail")]), [functionality, ...behavior.map((item) => item.trace)], "Resolved entry paths, browser Back, validation, recovery and persisted title"),
    gate("accessibility", resultFor(accessibilityChecks.map((check) => check.result)), [accessibility, functionality], "Automated accessibility checks and scoped keyboard, focus, name, target and contrast checks"),
    gate("readiness", resultFor(readiness.map((check) => check.result)), [
      readinessFile, "isolation-a/trace.zip", "isolation-a/video.webm",
      ...(readiness.some((check) => check.key === "fresh_fixture_reset" && check.result === "pass") ? ["isolation-reset/reset.png"] : []),
    ], "Fixture isolation and reset, network denial and recordings"),
  ];
  return {
    checks,
    open_blockers: checks.filter((check) => check.result !== "pass").map((check) => check.key),
    accessibility_checks: accessibilityChecks,
    reference_approval: approval,
    binding: options.binding,
    repair_routes: repairRoutes(checks, { missing, specification, approval, constraints }),
  };
}
