import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { createContext, launchBrowser } from "./runtime.mjs";

const [build, device = "desktop"] = process.argv.slice(2);
if (!build || !["desktop", "mobile"].includes(device)) {
  console.error("Usage: node browser/preview.mjs /path/to/dist [desktop|mobile]");
  process.exitCode = 2;
} else {
  const output = await mkdtemp(join(tmpdir(), "penny-preview-"));
  let browser;
  let runtime;
  try {
    ({ browser } = await launchBrowser({ headless: false }));
    runtime = await createContext(browser, {
      build_dir: resolve(build),
      output_dir: output,
      device,
      trace: false,
      video: false,
    });
    await runtime.open();
    console.log("Penny is open in Chromium. Close the window to end this fixture session.");
    await new Promise((done) => {
      runtime.page.once("close", done);
      browser.once("disconnected", done);
      process.once("SIGINT", done);
      process.once("SIGTERM", done);
    });
  } finally {
    await browser?.close();
    await rm(output, { recursive: true, force: true });
  }
}
