// Controller-only archive player. No listening socket, session capture or scoring.
import { createHash } from "node:crypto";
import { json } from "node:stream/consumers";
import { createContext, launchBrowser } from "./runtime.mjs";
import { prepareScreen, requiredScreens } from "./qa.mjs";

async function play(browser, options, id) {
  const frame = options.frames.find((item) => item.id === id);
  const screen = requiredScreens(options.edition).find((item) => item.id === frame?.reference);
  if (!screen) throw new Error("Unknown archived frame");
  const runtime = await createContext(browser, {
    ...options.runtime,
    device: frame.device,
    isolatedOrigin: true,
    trace: false,
    video: false,
    expectedFixtureErrors: true,
  });
  const { page, diagnostics } = runtime;
  try {
    const release = await prepareScreen(runtime, screen);
    const text = await page.locator("body").innerText();
    if (screen.copy.some((value) => !text.includes(value))) throw new Error("Archived state differs from QA");
    await page.evaluate(() => document.fonts.ready.then(() => null));
    const image = await page.screenshot({ animations: "disabled", scale: "css", caret: "hide" });
    if (diagnostics.denied || diagnostics.brokenAssets || diagnostics.pageErrors || diagnostics.unexpectedConsole) {
      throw new Error("Archive encountered a blocked request or runtime error");
    }
    const result = {
      frame: id, screen: screen.id, device: frame.device, origin: new URL(page.url()).origin,
      route: screen.path, screenshot_digest: createHash("sha256").update(image).digest("hex"),
      diagnostics, viewport: runtime.viewport,
    };
    if (options.interactive) {
      await page.evaluate((label) => { document.title = label; }, options.label);
      // Leave transient progress states visible before allowing the request to complete.
      if (["save-progress", "loading"].includes(screen.id)) await page.waitForTimeout(1400);
      await release();
      if (!page.isClosed()) await page.waitForEvent("close", { timeout: 0 });
    } else await release();
    return result;
  } finally {
    await runtime.close();
  }
}

async function gallery(browser, options) {
  const context = await browser.newContext({ serviceWorkers: "block", acceptDownloads: false });
  const page = await context.newPage();
  const url = "http://127.0.0.1:4173/views/index.html";
  const images = new Map(Object.entries(options.images).map(([src, path]) => [new URL(src, url).href, path]));
  await context.route("**/*", async (route) => {
    const request = route.request().url();
    if (request === url) return route.fulfill({ contentType: "text/html; charset=utf-8", body: options.html });
    if (images.has(request)) return route.fulfill({ contentType: "image/png", path: images.get(request) });
    await route.abort();
  });
  // Only this trusted page has a binding. Each archived app gets a new context
  // with its own allowlisted mock API and no route back to this page.
  let active = false;
  let count = 0;
  await page.exposeBinding("playArchive", async ({ frame }, id) => {
    if (active || frame !== page.mainFrame() || frame.url().split("#")[0] !== url) return false;
    active = true;
    try {
      await play(browser, options, id);
      count++;
      return true;
    } finally {
      active = false;
    }
  });
  await page.goto(url);
  await page.waitForEvent("close", { timeout: 0 });
  return { launches: count };
}

const options = await json(process.stdin);
const { browser, environment } = await launchBrowser({ headless: !options.interactive });
try {
  const result = options.html ? await gallery(browser, options) : await play(browser, options, options.frame);
  console.log(JSON.stringify({ ...result, environment }));
} finally {
  await browser.close();
}
