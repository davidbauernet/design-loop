import { randomUUID } from "node:crypto";
import { writeFile } from "node:fs/promises";
import { createContext, origin, privatePath } from "./runtime.mjs";

const allowedKeys = new Set([
  "Tab", "Shift+Tab", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight",
  "Enter", "Escape", "Space", "Backspace", "Control+a", "Meta+a",
]);
const allowedActions = new Set(["click", "scroll", "type", "key", "hover", "back", "wait", "complete", "abandon"]);
const defaultGoal = "You’ve been promoted and want your account to show your new position as Product Designer.";
const targetTitle = "Product Designer";
const destination = "profile.professional.editor";
const maxRepairs = 2;
const textField = 'input:not([type="checkbox"]):not([type="radio"]):not([readonly]):not([disabled]), textarea:not([readonly]):not([disabled]), [contenteditable="true"]';

export class InvalidAction extends Error {}

async function saveJson(output, name, value) {
  await writeFile(privatePath(output, name), JSON.stringify(value, null, 2) + "\n", { mode: 0o600, flag: "wx" });
  return name;
}

function validateAction(action, latest, requiredToken, editable) {
  if (!action || typeof action !== "object" || !allowedActions.has(action.action)) throw new InvalidAction("Unknown action");
  const supported = new Set(["action", "x", "y", "value", "observation", "expectation", "viewport_token"]);
  if (Object.keys(action).some((key) => !supported.has(key))) throw new InvalidAction("Unexpected action property");
  const { x, y, value, observation, expectation } = action;
  if (typeof observation !== "string" || typeof expectation !== "string" ||
      !observation.trim() || !expectation.trim() || observation.length > 1200 || expectation.length > 1200) {
    throw new InvalidAction("Action requires a short observation and expectation");
  }
  const coordinates = action.action === "click" || action.action === "hover";
  if (coordinates) {
    if (action.viewport_token !== requiredToken) throw new InvalidAction("Viewport changed; use the latest screenshot");
    if (!Number.isInteger(x) || !Number.isInteger(y) || x < 0 || y < 0 || x >= latest.width || y >= latest.height) {
      throw new InvalidAction("Coordinates must be inside the viewport");
    }
  } else if (x != null || y != null) {
    throw new InvalidAction("Unexpected coordinates");
  }
  if (action.action === "type" && (typeof value !== "string" || !value.length || value.length > 500 || !editable)) {
    throw new InvalidAction("Type up to 500 characters into a focused editable field");
  }
  if (action.action === "key" && (!allowedKeys.has(value) || (value.endsWith("+a") && !editable))) {
    throw new InvalidAction("Key is unavailable in the current focus");
  }
  if (action.action === "wait" &&
      (typeof value !== "string" || !/^\d{3,4}$/.test(value) || Number(value) < 100 || Number(value) > 2000)) {
    throw new InvalidAction("Wait must be 100–2000 milliseconds");
  }
  if (action.action === "scroll" &&
      (typeof value !== "string" || !/^[+-]?\d{1,4}$/.test(value) || Math.abs(Number(value)) > latest.height)) {
    throw new InvalidAction("Scroll at most one viewport height");
  }
  if (!["type", "key", "wait", "scroll"].includes(action.action) && value != null) {
    throw new InvalidAction("Unexpected action value");
  }
}

export async function startSession(browser, options) {
  const actionLimit = options.action_limit ?? 25;
  const timeLimit = options.time_limit_ms ?? 15 * 60_000;
  if (!Number.isInteger(actionLimit) || actionLimit < 1 || actionLimit > 25 ||
      !Number.isInteger(timeLimit) || timeLimit < 1 || timeLimit > 15 * 60_000) {
    throw new Error("Invalid session limits");
  }
  const runtime = await createContext(browser, { ...options, video: options.video !== false });
  const { page, viewport, output, startingFixture } = runtime;
  const session = options.binding?.session ?? randomUUID();
  const contextId = randomUUID();
  const started = performance.now();
  const events = [];
  const artifacts = {};
  const destinations = [];
  let viewportToken = randomUUID();
  let latestScreenshot;
  let startPath;
  let startScreen;
  let impression;
  let impressionStored = false;
  let impressionAt;
  let outcome;
  let proof;
  let terminal;
  let badCommands = 0;
  let result;

  function publicViewport() {
    return { screenshot: latestScreenshot, width: viewport.width, height: viewport.height, viewport_token: viewportToken };
  }

  function savedTarget(fixture) {
    return runtime.diagnostics.saves > 0 && startingFixture.title !== targetTitle &&
      fixture.title === targetTitle && fixture.employer === startingFixture.employer;
  }

  async function verify() {
    const firstRead = runtime.readFixture();
    let reloaded = false;
    let reloadMatches = false;
    if (savedTarget(firstRead)) {
      await page.reload({ waitUntil: "domcontentloaded" });
      reloaded = true;
      const visibleTitle = page.getByRole("textbox", { name: "Job title" });
      if ((await page.locator("main[data-screen]").getAttribute("data-screen")) === "account.professional.editor") {
        await visibleTitle.waitFor();
        const visibleEmployer = page.getByRole("textbox", { name: "Employer" });
        reloadMatches = await visibleTitle.inputValue() === firstRead.title &&
          await visibleEmployer.inputValue() === startingFixture.employer;
      }
      artifacts.reload = await runtime.capture("reload.png");
    }
    const confirmed = runtime.readFixture();
    const verified = reloaded && reloadMatches && savedTarget(confirmed);
    proof = {
      verified,
      title: confirmed.title,
      employer: confirmed.employer,
      starting_title: startingFixture.title,
      starting_employer: startingFixture.employer,
      reloaded,
      artifact: "proof.json",
    };
    artifacts.proof = await saveJson(output, proof.artifact, proof);
    return verified;
  }

  try {
    await runtime.open(options.start_path ?? "/");
    const initialUrl = new URL(page.url());
    startPath = initialUrl.pathname + initialUrl.search;
    startScreen = await page.locator("main[data-screen]").getAttribute("data-screen");
    if (options.binding) artifacts.binding = await saveJson(output, "session-binding.json", options.binding);
    latestScreenshot = await runtime.capture("initial.png");
    artifacts.initial = latestScreenshot;
  } catch (error) {
    await runtime.close();
    throw error;
  }

  return {
    viewport: publicViewport,
    async lockImpression(value) {
      if (impressionStored) throw new Error("First impression was already recorded");
      impression = value ?? null;
      impressionStored = true;
      artifacts.first_impression = await saveJson(output, "first-impression.json", impression);
      impressionAt = new Date().toISOString();
      return { goal: options.goal ?? defaultGoal };
    },
    async act(action) {
      if (!impressionStored) throw new Error("Record a first impression before taking actions");
      if (outcome) return { ...publicViewport(), outcome };
      if (performance.now() - started > timeLimit) {
        outcome = options.binding?.adapter === "sdk" ? "infrastructure" : "limit";
        return { ...publicViewport(), outcome, executed: false };
      }
      let editable = false;
      if (action?.action === "type" || (action?.action === "key" && ["Control+a", "Meta+a"].includes(action.value))) {
        editable = await page.evaluate((selector) => Boolean(document.activeElement?.matches(selector)), textField);
      }
      try {
        validateAction(action, viewport, viewportToken, editable);
      } catch (error) {
        if (!(error instanceof InvalidAction)) throw error;
        badCommands += 1;
        if (badCommands >= maxRepairs) {
          outcome = "infrastructure";
          return { ...publicViewport(), outcome, error: error.message };
        }
        latestScreenshot = await runtime.capture("repair-" + badCommands + ".png");
        viewportToken = randomUUID();
        return { ...publicViewport(), error: error.message };
      }

      switch (action.action) {
        case "complete":
        case "abandon":
          terminal = {
            session,
            action: action.action,
            observation: action.observation,
            expectation: action.expectation,
            screenshot: latestScreenshot,
            timestamp: new Date().toISOString(),
          };
          if (action.action === "abandon") {
            outcome = "abandoned";
          } else {
            outcome = await verify() ? "verified" : "failed";
          }
          return { ...publicViewport(), outcome };
        case "click":
          await page.mouse.click(action.x, action.y);
          break;
        case "hover":
          await page.mouse.move(action.x, action.y);
          break;
        case "type":
          await page.keyboard.insertText(action.value);
          break;
        case "key":
          await page.keyboard.press(action.value);
          break;
        case "scroll":
          await page.mouse.wheel(0, Number(action.value));
          break;
        case "back":
          if (new URL(page.url()).origin === origin) {
            await page.goBack({ waitUntil: "domcontentloaded" });
          }
          break;
        case "wait":
          await new Promise((resolve) => setTimeout(resolve, Number(action.value)));
          break;
      }

      const before = latestScreenshot;
      const eventId = "action-" + String(events.length + 1).padStart(3, "0");
      await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      latestScreenshot = await runtime.capture(eventId + ".png");
      viewportToken = randomUUID();
      const screen = await page.locator("main[data-screen]").getAttribute("data-screen");
      if (screen === "account.professional.editor" && !destinations.includes(destination)) destinations.push(destination);
      const { viewport_token: ignored, ...record } = action;
      events.push({
        ...record,
        session,
        id: eventId,
        before,
        after: latestScreenshot,
        path: new URL(page.url()).pathname,
        screen,
        timestamp: new Date().toISOString(),
        scroll_depth: Math.round(await page.evaluate(() => window.scrollY)),
      });

      const fixture = runtime.readFixture();
      if (savedTarget(fixture)) {
        outcome = await verify() ? "verified" : "prototype_defect";
      } else if (runtime.diagnostics.brokenAssets || runtime.diagnostics.pageErrors || runtime.diagnostics.unexpectedConsole) {
        outcome = "prototype_defect";
      } else if (events.length >= actionLimit) {
        outcome = await verify() ? "verified" : "limit";
      } else if (performance.now() - started > timeLimit) {
        outcome = await verify() ? "verified" : options.binding?.adapter === "sdk" ? "infrastructure" : "limit";
      }
      return { ...publicViewport(), ...(outcome ? { outcome } : {}) };
    },
    async finish(interview = null, unfinishedOutcome = "interrupted") {
      if (result) return result;
      outcome ??= unfinishedOutcome;
      artifacts.events = await saveJson(output, "events.json", events);
      artifacts.interview = await saveJson(output, "interview.json", interview);
      if (terminal) artifacts.terminal = await saveJson(output, "terminal.json", terminal);
      const capture = {
        session, context: contextId, outcome, impression_at: impressionAt ?? null,
        start_path: startPath, start_screen: startScreen,
        width: viewport.width, height: viewport.height,
        elapsed_ms: Math.floor(performance.now() - started),
      };
      artifacts.capture = await saveJson(output, "capture.json", capture);
      await runtime.close();
      if (options.trace !== false) artifacts.trace = "trace.zip";
      if (options.video !== false) artifacts.video = "video.webm";
      result = {
        ...(options.binding ? { binding: options.binding } : {}),
        capture,
        outcome, actions: events.length, proof: proof ?? null, events, interview, first_impression: impression ?? null,
        terminal: terminal ?? null,
        destination_seen: destinations.includes(destination), destinations, artifact_paths: artifacts,
      };
      return result;
    },
    page,
  };
}

const phrases = {
  success: [
    ["I see Account in the header.", "My profile should be in my account."],
    ["There’s an Edit Profile button.", "I can update my details there."],
    ["There’s a section related to work.", "It probably has my job title."],
    ["The job title still says Analyst.", "I can edit this field."],
    ["The job title field is focused.", "I can replace the existing title."],
    ["The existing title is selected.", "I’ll enter my new job title."],
    ["The new title is entered.", "Saving should update my account."],
  ],
};

export async function scriptedSession(browser, options) {
  if (!["success", "fail", "abandon"].includes(options.script)) throw new Error("Unknown participant script");
  const session = await startSession(browser, options);
  let last;
  const act = async (action) => {
    if (last?.outcome) return;
    last = await session.act(action);
    if (last.error) throw new Error("Script could not execute observed action: " + last.error);
  };
  const click = async (locator, index) => {
    if (last?.outcome) return;
    await locator.waitFor();
    const box = await locator.boundingBox();
    const packet = session.viewport();
    if (!box) throw new Error("Scripted control has no visible geometry");
    const [observation, expectation] = phrases.success[index];
    await act({
      action: "click",
      x: Math.floor(box.x + box.width / 2),
      y: Math.floor(box.y + box.height / 2),
      observation,
      expectation,
      viewport_token: packet.viewport_token,
    });
  };
  const keys = (action, value, index) => {
    const [observation, expectation] = phrases.success[index];
    return act({ action, value, observation, expectation });
  };

  try {
    await session.lockImpression(options.first_impression);
    const { page } = session;
    await click(page.getByRole("link", { name: "Account", exact: true }), 0);
    if (options.script === "abandon") {
      await act({ action: "abandon", observation: "I’m unsure where to find work details.", expectation: "I’ll leave my profile as it is." });
    } else {
      await click(page.getByRole("link", { name: "Edit Profile", exact: true }), 1);
      await click(page.getByRole("link", { name: /Professional Information|Job & Employer/ }), 2);
      await click(page.getByRole("textbox", { name: "Job title" }), 3);
      await keys("key", "Control+a", 4);
      await keys("type", options.script === "fail" ? "Designer" : targetTitle, 5);
      await click(page.getByRole("button", { name: "Save changes" }), 6);
      await act({ action: "complete", observation: "I submitted the form.", expectation: "My new title should be saved." });
    }
    return await session.finish(options.interview);
  } catch (error) {
    await session.finish(options.interview, "infrastructure");
    throw error;
  }
}
