import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { launchBrowser } from "../browser/runtime.mjs";

const [origin, manifestPath] = process.argv.slice(2);
const manifest = JSON.parse(await readFile(manifestPath, "utf8"));
const expected = {
  overview: '[data-screen="account.overview"] [data-geometry="edit-profile"]',
  dashboard: '[data-geometry="budget"]',
  personal: '[data-screen="account.personal"] [data-geometry="edit-profile"]',
  "personal-editor": '[data-screen="account.personal.editor"] [data-geometry="name"]',
  professional: '[data-screen="account.professional"] [data-geometry="edit-profile"]',
  "professional-editor": '[data-screen="account.professional.editor"] [data-geometry="title"]',
  preferences: '[data-screen="account.preferences"] [data-geometry="edit-profile"]',
  "preferences-editor": '[data-screen="account.preferences.editor"] [data-geometry="notifications"]',
  loading: '[data-geometry="loading"]',
  "load-error": '[data-geometry="load-error"]',
  "title-required": '[data-geometry="title-error"]',
  "save-progress": '[data-geometry="save"]:disabled',
  "save-error": '[data-geometry="save-error"]',
  "save-success": '[data-geometry="save-status"]:has-text("Changes saved.")',
};

const { browser } = await launchBrowser();
try {
  const observed = await Promise.all(["desktop", "mobile"].map(async device => {
    const frames = manifest.frames.filter(frame => frame.device === device);
    const { width, height } = frames[0];
    const context = await browser.newContext({
      viewport: { width, height }, serviceWorkers: "block", acceptDownloads: false,
    });
    const denied = [];
    await context.routeWebSocket("**/*", socket => socket.close());
    await context.route("**/*", route => {
      if (new URL(route.request().url()).origin === origin) return route.continue();
      denied.push(new URL(route.request().url()).origin);
      return route.abort();
    });
    const page = await context.newPage();
    page.setDefaultTimeout(10000);
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    try {
      for (const frame of frames) {
        const id = frame.id.slice(0, -device.length - 1);
        await page.goto(`${origin}/truecanvas/Penny?frame=${frame.id}`);
        try {
          await page.locator(expected[id]).waitFor();
        } catch (error) {
          throw new Error(`${frame.id} did not render. ${errors.join(" ")} ${await page.locator("body").innerText()}`, { cause: error });
        }
        assert.deepEqual(await page.evaluate(async () => {
          await document.fonts.ready;
          return [innerWidth, innerHeight, document.fonts.check('16px "DM Sans"')];
        }), [frame.width, frame.height, true], frame.id);
      }
      assert.deepEqual(errors, []);
      assert.deepEqual(denied, []);
    } finally {
      await context.close();
    }
    return [device, frames.length];
  }));
  console.log(JSON.stringify(Object.fromEntries(observed)));
} finally {
  await browser.close();
}
