import { resolve } from "node:path";
import { captureReference } from "./qa.mjs";
import { launchBrowser } from "./runtime.mjs";

const [versionString, build, output] = process.argv.slice(2);
const version = Number(versionString);
if (![1, 2, 3].includes(version) || !build || !output) {
  console.error("Usage: npm --prefix browser run calibrate -- 1 /path/to/dist /path/to/reference/v1");
  process.exitCode = 2;
} else {
  const { browser, environment } = await launchBrowser();
  try {
    await captureReference(browser, { version, build_dir: resolve(build), output_dir: resolve(output) });
    console.log(JSON.stringify(environment));
  } finally {
    await browser.close();
  }
}
