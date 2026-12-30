import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import { once } from "node:events";
import { lstat, mkdir, readFile, realpath } from "node:fs/promises";
import { createRequire } from "node:module";
import { createServer } from "node:net";
import { dirname, join } from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { fileURLToPath, pathToFileURL } from "node:url";
import { launchBrowser } from "./runtime.mjs";

const canvas = "Penny";
const desktopId = "overview-desktop";
const mobileId = "overview-mobile";
const frameIds = [desktopId, mobileId];
const editorReadPaths = new Set([
  "/", "/favicon.svg", "/api/state", "/api/app", "/api/canvases", "/api/canvas",
  "/api/comments", "/api/components", "/api/routes", "/api/tokens", "/api/events",
]);

async function assertOutsideGit(root) {
  await assert.rejects(lstat(join(root, ".git")), { code: "ENOENT" }, "Proof workspace must have no Git metadata");
  for (let ancestor = dirname(root); ancestor !== "/"; ancestor = dirname(ancestor)) {
    const marker = join(ancestor, ".git");
    const metadata = await lstat(marker).catch(error => {
      if (error.code !== "ENOENT") throw error;
    });
    if (!metadata) continue;
    assert(metadata.isDirectory(), "Proof workspace is inside a Git worktree");
    // Some runners mount empty .git directories as permission boundaries.
    await assert.rejects(lstat(join(marker, "HEAD")), { code: "ENOENT" }, "Proof workspace is inside a Git repository");
  }
}

async function availablePorts() {
  const listeners = [createServer(), createServer()];
  try {
    return await Promise.all(listeners.map(async listener => {
      listener.listen(0, "127.0.0.1");
      await once(listener, "listening");
      return listener.address().port;
    }));
  } finally {
    await Promise.all(listeners.map(listener => new Promise(resolve => listener.close(resolve))));
  }
}

async function poll(check, description, timeout = 15_000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    const value = await check();
    if (value) return value;
    await delay(120);
  }
  throw new Error("Timed out waiting for " + description);
}

function child(cwd, env, entry, args) {
  const processHandle = spawn(process.execPath, [...entry, ...args], {
    cwd, env, stdio: ["ignore", "pipe", "pipe"],
  });
  let log = "";
  for (const stream of [processHandle.stdout, processHandle.stderr]) {
    stream.setEncoding("utf8").on("data", chunk => { log = (log + chunk).slice(-4000); });
  }
  let spawnError;
  processHandle.on("error", error => { spawnError = error; });
  return {
    check() {
      if (spawnError) throw spawnError;
      if (processHandle.exitCode !== null) {
        throw new Error("Proof service exited with code " + processHandle.exitCode);
      }
    },
    log: () => log,
    async stop() {
      if (processHandle.exitCode !== null || processHandle.signalCode !== null || spawnError) return;
      const stopped = once(processHandle, "exit");
      processHandle.kill("SIGTERM");
      const timeout = setTimeout(() => processHandle.kill("SIGKILL"), 2000);
      try { await stopped; } finally { clearTimeout(timeout); }
    },
  };
}

async function waitForService(service, url, headers = {}) {
  await poll(async () => {
    service.check();
    const response = await fetch(url, { headers, signal: AbortSignal.timeout(600) }).catch(() => null);
    await response?.body?.cancel();
    return response?.ok;
  }, url);
}

function permittedEditorWrite(path, request) {
  try {
    const body = request.postDataJSON();
    if (body?.canvas !== canvas) return false;
    if (path === "/api/selection") return Array.isArray(body.ids);
    return path === "/api/command" && body.op === "update_frame" &&
      Object.keys(body).every(key => ["op", "canvas", "frame", "x", "y"].includes(key)) &&
      frameIds.includes(body.frame) && Number.isSafeInteger(body.x) && Number.isSafeInteger(body.y);
  } catch {
    return false;
  }
}

async function installRoutes(context, editorOrigin, appOrigin, token) {
  await context.routeWebSocket("**/*", socket => socket.close());
  await context.route("**/*", async route => {
    const request = route.request();
    const url = new URL(request.url());
    const { pathname } = url;
    if (url.origin === appOrigin) {
      const allowed = request.method() === "GET" &&
        (/^\/(src|\.truecanvas|\.generated|node_modules|reference)\//.test(pathname) ||
          ["/", "/truecanvas/Penny", "/@vite/client"].includes(pathname));
      return allowed ? route.continue() : route.abort();
    }
    if (url.origin === editorOrigin) {
      const source = request.frame();
      const isMain = !source.parentFrame();
      const sourceAllowed = isMain && (
        source.url().startsWith(editorOrigin + "/") ||
        (pathname === "/" && request.isNavigationRequest())
      );
      const allowed = request.method() === "GET" && (
        editorReadPaths.has(pathname) || /^\/assets\/[\w.-]+$/.test(pathname)
      );
      if (sourceAllowed && (allowed || (request.method() === "POST" && permittedEditorWrite(pathname, request)))) {
        return route.continue({ headers: { ...request.headers(), "x-design-loop-editor": token } });
      }
    }
    return route.abort();
  });
}

async function expectEditorDenials(origin, token) {
  const denied = [
    { label: "state-without-token", path: "/api/state" },
    { label: "git", path: "/api/git/status", authenticated: true },
    { label: "mcp", path: "/mcp", authenticated: true },
    {
      label: "frame-resize", path: "/api/command", authenticated: true,
      body: { op: "update_frame", canvas, frame: mobileId, width: 200 },
    },
    { label: "open-file", path: "/api/open-file", authenticated: true, body: { file: "package.json" } },
  ];
  for (const { label, path, authenticated, body } of denied) {
    const headers = authenticated ? { "x-design-loop-editor": token } : {};
    if (body) headers["Content-Type"] = "application/json";
    const response = await fetch(origin + path, {
      method: body ? "POST" : "GET", headers, body: body ? JSON.stringify(body) : undefined,
      signal: AbortSignal.timeout(1500),
    });
    await response.body.cancel();
    assert.equal(response.status, 403, "Expected server to deny " + label);
  }
  return denied.map(({ label }) => label);
}

async function readLayout(workspace) {
  const require = createRequire(join(workspace, "package.json"));
  const { parseCanvas } = await import(pathToFileURL(require.resolve("truecanvas/core")).href);
  const file = join(workspace, ".generated", canvas + ".canvas.tsx");
  const parsed = parseCanvas(canvas, file, await readFile(file, "utf8"));
  assert.deepEqual(parsed.frames.map(frame => frame.props.name.value), frameIds);
  return Object.fromEntries(parsed.frames.map(({ props }) => [
    props.name.value, Object.fromEntries(["x", "y", "width", "height"].map(key => [key, props[key].value])),
  ]));
}

function iframeSelector(id) {
  return 'iframe[src*="frame=' + id + '"]';
}

async function verifyViewport(page, id, dimensions, seedName) {
  const frame = page.frameLocator(iframeSelector(id));
  const overview = frame.locator('[data-screen="account.overview"]');
  await overview.getByText(seedName, { exact: true }).waitFor({ timeout: 25_000 });
  const viewport = await overview.evaluate(async () => {
    await document.fonts.ready;
    return {
      width: innerWidth,
      height: innerHeight,
      fonts: document.fonts.check('16px "DM Sans"'),
    };
  });
  assert.equal(viewport.width, dimensions.width, id + " viewport width");
  assert.equal(viewport.height, dimensions.height, id + " viewport height");
  assert(viewport.fonts, id + " fonts did not settle");
  return viewport;
}

async function verifyRenderedLayout(page, layout) {
  return poll(async () => {
    const [desktop, mobile] = await Promise.all(
      frameIds.map(id => page.locator(iframeSelector(id)).boundingBox({ timeout: 5000 })),
    );
    assert(desktop && mobile, "Frames must have rendered bounds");
    const zoom = desktop.width / layout[desktopId].width;
    const dx = mobile.x - desktop.x;
    const dy = mobile.y - desktop.y;
    const within = (value, expected) => Math.abs(value - expected) < 2;
    return within(dx, (layout[mobileId].x - layout[desktopId].x) * zoom) &&
      within(dy, (layout[mobileId].y - layout[desktopId].y) * zoom) ?
      { zoom, dx, dy } : null;
  }, "editor layout to match generated frame positions", 5000);
}

async function saveInOneFrame(page, seedName) {
  await page.keyboard.press("p");
  const desktop = page.frameLocator(iframeSelector(desktopId));
  const mobile = page.frameLocator(iframeSelector(mobileId));
  await desktop.getByRole("link", { name: "Edit Profile" }).click();
  await desktop.getByLabel("Full name").fill("Canvas preview edit");
  await desktop.getByRole("button", { name: "Save changes" }).click();
  await desktop.getByText("Changes saved.", { exact: true }).waitFor();
  await desktop.getByRole("link", { name: "Back to profile" }).click();
  await desktop.getByText("Canvas preview edit", { exact: true }).waitFor();
  await mobile.getByText(seedName, { exact: true }).waitFor();
  await page.getByRole("button", { name: "Select" }).click();
}

async function dragFrame(page, workspace, initial) {
  const label = page.getByText(mobileId, { exact: true }).last();
  const bounds = await label.boundingBox({ timeout: 5000 });
  assert(bounds, "Mobile frame label is not visible");
  const x = bounds.x + Math.min(20, bounds.width / 2);
  const y = bounds.y + bounds.height / 2;
  await page.mouse.move(x, y);
  await page.mouse.down();
  await page.mouse.move(x + 25, y + 58, { steps: 14 });
  // Truecanvas rewrites the file in place. Read it only after the editor has
  // acknowledged the drag, so polling cannot observe a truncated canvas.
  const [saved] = await Promise.all([
    page.waitForResponse(response => {
      const request = response.request();
      return new URL(response.url()).pathname === "/api/command" &&
        request.method() === "POST" && request.postDataJSON()?.frame === mobileId;
    }),
    page.mouse.up(),
  ]);
  assert(saved.ok(), "Truecanvas rejected the mobile drag");
  return poll(async () => {
    const layout = await readLayout(workspace);
    assert.deepEqual(layout[desktopId], initial[desktopId], "Desktop moved during mobile drag");
    return layout[mobileId].x !== initial[mobileId].x && layout[mobileId].y !== initial[mobileId].y && layout;
  }, "editor to save the mobile drag", 8000);
}

async function run(workspace, mode) {
  assert(["drag", "reopen"].includes(mode), "Use drag or reopen");
  const root = await realpath(workspace);
  await assertOutsideGit(root);
  const initial = await readLayout(root);
  const seed = JSON.parse(await readFile(join(root, "reference", "account.json"), "utf8"));
  const home = join(root, ".proof-home");
  await mkdir(home, { recursive: true, mode: 0o700 });
  const env = {
    PATH: "/usr/bin:/bin", HOME: home, TMPDIR: home, XDG_CONFIG_HOME: home, XDG_CACHE_HOME: home,
    GIT_CEILING_DIRECTORIES: dirname(root),
  };
  const [appPort, editorPort] = await availablePorts();
  const host = "127.0.0.1";
  const appOrigin = "http://" + host + ":" + appPort;
  const editorOrigin = "http://" + host + ":" + editorPort;
  const token = randomUUID();
  const guard = fileURLToPath(new URL("./canvas-guard.mjs", import.meta.url));
  const app = child(root, env, ["node_modules/vite/bin/vite.js"], [
    "--config", "vite.config.ts", "--host", host, "--port", String(appPort),
  ]);
  let editor;
  let browser;
  const errors = [];
  const failedRequests = [];
  try {
    await waitForService(app, appOrigin + "/");
    for (const path of ["/__open-in-editor", "/mcp", "/api/profile"]) {
      const response = await fetch(appOrigin + path, { signal: AbortSignal.timeout(1500) });
      await response.body.cancel();
      assert.equal(response.status, 403, "Expected fixture app to deny " + path);
    }
    editor = child(root, { ...env, DESIGN_LOOP_EDITOR_TOKEN: token }, [
      "--import", guard, "node_modules/truecanvas/dist/cli.js",
    ], ["dev", "--no-next", "--no-open", "--port", String(editorPort), "--app", appOrigin]);
    await waitForService(editor, editorOrigin + "/api/state", { "x-design-loop-editor": token });
    const denied = await expectEditorDenials(editorOrigin, token);
    const launched = await launchBrowser();
    browser = launched.browser;
    const context = await browser.newContext({
      viewport: { width: 1400, height: 860 }, serviceWorkers: "block", acceptDownloads: false,
    });
    await installRoutes(context, editorOrigin, appOrigin, token);
    const page = await context.newPage();
    page.setDefaultTimeout(8000);
    page.on("pageerror", error => errors.push(error.message));
    page.on("requestfailed", request => failedRequests.push(
      request.failure().errorText + " " + new URL(request.url()).pathname,
    ));
    page.on("response", response => {
      if (response.status() >= 400) failedRequests.push(response.status() + " " + new URL(response.url()).pathname);
    });
    page.on("popup", popup => popup.close());
    await page.goto(editorOrigin, { waitUntil: "domcontentloaded" });
    const viewports = Object.fromEntries(await Promise.all(frameIds.map(async id => [
      id, await verifyViewport(page, id, initial[id], seed.name),
    ])));
    const rendered = await verifyRenderedLayout(page, initial);
    let layout = initial;
    if (mode === "drag") {
      await saveInOneFrame(page, seed.name);
      layout = await dragFrame(page, root, initial);
    }
    assert.deepEqual(errors, [], "Unexpected errors while rendering the editor or frames");
    return {
      mode, viewports, initial, layout, rendered, isolatedPreviewSave: mode === "drag",
      deniedEditorOperations: denied, chromium: launched.environment.chromium,
    };
  } catch (error) {
    if (errors.length) console.error(errors.join("\n"));
    if (failedRequests.length) console.error("Failed browser requests", failedRequests.slice(-20));
    if (editor?.log()) console.error(editor.log());
    if (app.log()) console.error(app.log());
    throw error;
  } finally {
    try {
      await browser?.close();
    } finally {
      await Promise.all([app.stop(), editor?.stop()]);
    }
  }
}

const [workspace, mode] = process.argv.slice(2);
console.log(JSON.stringify(await run(workspace, mode)));
