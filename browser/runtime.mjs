import { createHash, randomUUID } from "node:crypto";
import { access, lstat, mkdir, readFile, realpath } from "node:fs/promises";
import { isAbsolute, resolve, relative, sep, extname } from "node:path";
import { browserPath, encoderSource } from "./engine.mjs";

const { chromium } = await import("playwright");

export const origin = "http://127.0.0.1:4173";
export const devices = {
  desktop: { width: 1440, height: 900, deviceScaleFactor: 1 },
  mobile: { width: 390, height: 844, deviceScaleFactor: 1, isMobile: true, hasTouch: true },
};
const defaultFixture = new URL("../templates/react/reference/account.json", import.meta.url);
const profileFields = ["name", "email", "title", "employer", "notifications"];
const assetMime = {
  ".css": "text/css; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".woff2": "font/woff2",
  ".woff": "font/woff",
  ".png": "image/png",
  ".webp": "image/webp",
  ".svg": "image/svg+xml",
};
const routes = new Set(["/", "/account", "/account/personal", "/account/professional", "/account/preferences"]);
const policy = [
  "default-src 'none'",
  "script-src 'self'",
  "style-src 'self'",
  "font-src 'self'",
  "img-src 'self' data:",
  "connect-src 'self'",
  "form-action 'none'",
  "frame-src 'none'",
  "object-src 'none'",
  "base-uri 'none'",
].join("; ");

export function privatePath(base, name) {
  const path = resolve(base, name);
  const suffix = relative(base, path);
  if (!suffix || suffix === ".." || suffix.startsWith(".." + sep) || isAbsolute(suffix)) {
    throw new Error("Artifact path is outside its assignment directory");
  }
  return path;
}

export async function launchBrowser({ headless = true } = {}) {
  const browser = await chromium.launch({
    headless,
    // Use Chromium's full renderer in headless runs, as used for the approved
    // fixture. The standalone headless shell can round text widths differently.
    channel: browserPath ? undefined : "chromium",
    executablePath: browserPath,
    args: ["--disable-background-networking", "--disable-dev-shm-usage"],
  });
  return {
    browser,
    environment: {
      chromium: browser.version(),
      pinned: !browserPath,
      video_encoder: encoderSource,
      platform: process.platform,
      architecture: process.arch,
      locale: "en-US",
      timezone: "UTC",
      fonts: ["DM Sans", "Instrument Serif"],
    },
  };
}

export async function prepareOutput(path) {
  if (typeof path !== "string" || !isAbsolute(path)) throw new Error("output_dir must be absolute");
  await mkdir(path, { recursive: true, mode: 0o700 });
  return realpath(path);
}

export async function checkBuild(path) {
  if (typeof path !== "string" || !isAbsolute(path)) throw new Error("build_dir must be absolute");
  const build = await realpath(path);
  await access(privatePath(build, "index.html"));
  return build;
}

async function readBuildFile(build, pathname) {
  const file = await realpath(privatePath(build, pathname));
  privatePath(build, relative(build, file));
  return readFile(file);
}

function acceptedPatch(body) {
  const keys = Object.keys(body);
  const allowed = {
    name: (value) => typeof value === "string" && value.trim() === value && value.length > 0 && value.length <= 100,
    email: (value) => typeof value === "string" && value.length <= 100 && /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(value),
    title: (value) => typeof value === "string" && value.trim() === value && value.length > 0 && value.length <= 100,
    employer: (value) => typeof value === "string" && value.trim() === value && value.length > 0 && value.length <= 100,
    notifications: (value) => typeof value === "boolean",
  };
  return keys.length > 0 && keys.every((key) => Object.hasOwn(allowed, key) && allowed[key](body[key]));
}

async function loadFixture(path, expectedDigest) {
  if (path !== undefined && (typeof path !== "string" || !isAbsolute(path))) {
    throw new Error("fixture_file must be absolute");
  }
  const source = path ?? defaultFixture;
  if (!(await lstat(source)).isFile()) throw new Error("Account fixture must be a regular file");
  const bytes = await readFile(source);
  if (expectedDigest !== undefined && createHash("sha256").update(bytes).digest("hex") !== expectedDigest) {
    throw new Error("Account fixture digest differs from the pinned QA input");
  }
  const fixture = JSON.parse(bytes);
  if (!fixture || typeof fixture !== "object" || Array.isArray(fixture) ||
      profileFields.some((key) => !Object.hasOwn(fixture, key)) || !acceptedPatch(fixture)) {
    throw new Error("Invalid account fixture");
  }
  return fixture;
}

export async function createContext(browser, options, initScript) {
  const appOrigin = options.isolatedOrigin ? `http://${randomUUID()}.localhost` : origin;
  const device = devices[options.device];
  if (!device) throw new Error("Unknown device");
  const build = await checkBuild(options.build_dir);
  const output = await prepareOutput(options.output_dir);
  const fixtureDigest = options.binding?.fixture_digest ?? options.fixture_digest;
  const startingFixture = Object.freeze({ ...await loadFixture(options.fixture_file, fixtureDigest) });
  const { width, height, ...deviceOptions } = device;
  const viewport = { width, height };
  const videoDir = privatePath(output, "recordings");
  const context = await browser.newContext({
    ...deviceOptions,
    viewport,
    locale: "en-US",
    timezoneId: "UTC",
    serviceWorkers: "block",
    acceptDownloads: false,
    reducedMotion: "reduce",
    recordVideo: options.video ? { dir: videoDir, size: viewport } : undefined,
  });
  let fixture = { ...startingFixture };
  let failSaves = options.failSaves ?? 0;
  let failLoads = options.failLoads ?? 0;
  const diagnostics = { brokenAssets: 0, unexpectedConsole: 0, pageErrors: 0, denied: 0, popups: 0, downloads: 0, saves: 0 };
  const headers = {
    "Content-Security-Policy": policy,
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
  };
  const fulfill = (route, response) => route.fulfill({ headers, ...response });
  let page;
  let closed = false;

  try {
    await context.route("**/*", async (route) => {
      const request = route.request();
      const url = new URL(request.url());
      const method = request.method();
      if (url.origin !== appOrigin || (method !== "GET" && method !== "PATCH")) {
        diagnostics.denied += 1;
        await route.abort("blockedbyclient");
        return;
      }
      if (url.pathname === "/api/profile") {
        if (method === "GET") {
          if (failLoads > 0) {
            failLoads -= 1;
            await fulfill(route, { status: 503, json: { error: "unavailable" } });
          } else {
            await fulfill(route, { json: fixture });
          }
          return;
        }
        let patch;
        try {
          patch = request.postDataJSON();
        } catch {
          await fulfill(route, { status: 400, json: { error: "invalid" } });
          return;
        }
        if (!patch || Array.isArray(patch) || typeof patch !== "object" || !acceptedPatch(patch)) {
          await fulfill(route, { status: 400, json: { error: "invalid" } });
          return;
        }
        if (failSaves > 0 || options.fault === "failed_save") {
          failSaves = Math.max(0, failSaves - 1);
          await fulfill(route, { status: 503, json: { error: "unavailable" } });
          return;
        }
        fixture = { ...fixture, ...patch };
        diagnostics.saves += 1;
        await fulfill(route, { json: fixture });
        return;
      }
      if (method !== "GET") {
        diagnostics.denied += 1;
        await route.abort("blockedbyclient");
        return;
      }
      if (routes.has(url.pathname) && request.isNavigationRequest()) {
        await fulfill(route, {
          status: 200,
          contentType: "text/html; charset=utf-8",
          body: await readBuildFile(build, "index.html"),
        });
        return;
      }
      const contentType = assetMime[extname(url.pathname)];
      if (contentType && /^\/assets\/[\w.-]+$/.test(url.pathname)) {
        try {
          if (options.fault === "broken_asset" && url.pathname.endsWith(".woff2")) throw new Error("missing font");
          await fulfill(route, {
            status: 200,
            contentType,
            body: await readBuildFile(build, url.pathname.slice(1)),
          });
        } catch {
          diagnostics.brokenAssets += 1;
          await fulfill(route, { status: 404, body: "Asset unavailable" });
        }
        return;
      }
      diagnostics.denied += 1;
      await route.abort("blockedbyclient");
    });
    await context.routeWebSocket("**/*", (socket) => {
      diagnostics.denied += 1;
      socket.close();
    });
    // QA supplies its pinned accessibility library before tracing starts.
    // The worker request cannot supply executable scripts.
    if (initScript) await context.addInitScript({ content: initScript });
    if (options.trace !== false) {
      await context.tracing.start({ screenshots: true, snapshots: true, sources: false });
    }
    page = await context.newPage();
    context.on("page", (popup) => {
      diagnostics.popups += 1;
      void popup.close().catch(() => {});
    });
    page.on("download", (download) => {
      diagnostics.downloads += 1;
      void download.cancel().catch(() => {});
    });
    page.on("pageerror", () => { diagnostics.pageErrors += 1; });
    page.on("console", (message) => {
      if (message.type() === "error" &&
          !(message.location().url === appOrigin + "/api/profile" && (options.failSaves || options.failLoads || options.expectedFixtureErrors))) {
        diagnostics.unexpectedConsole += 1;
      }
    });
    page.setDefaultTimeout(4000);
    page.setDefaultNavigationTimeout(5000);
    await page.clock.setFixedTime(new Date("2025-09-16T12:00:00Z"));

    return {
      context, page, output, viewport, diagnostics, startingFixture,
      readFixture: () => ({ ...fixture }),
      async open(path = "/") {
        if (!routes.has(path.split("?")[0])) throw new Error("Unknown start path");
        await page.goto(appOrigin + path, { waitUntil: "domcontentloaded" });
        await page.locator("main[data-screen]").waitFor();
      },
      async capture(name) {
        await page.evaluate(() => document.fonts.ready.then(() => null));
        await page.screenshot({ path: privatePath(output, name), animations: "disabled", scale: "css", caret: "hide" });
        return name;
      },
      async close() {
        if (closed) return;
        closed = true;
        const video = page.video();
        try {
          if (options.trace !== false) {
            await context.tracing.stop({ path: privatePath(output, "trace.zip") });
          }
        } finally {
          await context.close();
        }
        if (video) {
          await video.saveAs(privatePath(output, "video.webm"));
          await video.delete();
        }
      },
    };
  } catch (error) {
    await context.close();
    throw error;
  }
}
