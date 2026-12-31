import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync } from "node:fs";
import { createRequire } from "node:module";
import { homedir, tmpdir } from "node:os";
import { dirname, join } from "node:path";

const require = createRequire(import.meta.url);
const packagePath = dirname(require.resolve("playwright-core/package.json"));
const revisions = JSON.parse(readFileSync(join(packagePath, "browsers.json"), "utf8")).browsers;
const chromium = revisions.find((browser) => browser.name === "chromium");
const ffmpeg = revisions.find((browser) => browser.name === "ffmpeg");
const configuredCache = process.env.PLAYWRIGHT_BROWSERS_PATH;
const cache = configuredCache === "0"
  ? join(packagePath, ".local-browsers")
  : configuredCache || join(process.env.XDG_CACHE_HOME || join(homedir(), ".cache"), "ms-playwright");
const pinnedInstalled = existsSync(join(cache, "chromium-" + chromium.revision));
export const chromiumVersion = chromium.browserVersion;
export const linuxEncoder = join(cache, "ffmpeg-" + ffmpeg.revision, "ffmpeg-linux");
const systemChromium = "/usr/bin/chromium";
const systemEncoder = "/usr/bin/ffmpeg";
const systemAvailable = process.platform === "linux" && existsSync(systemChromium) && existsSync(systemEncoder);

export const browserPath = process.env.DESIGN_LOOP_CHROMIUM_PATH ||
  (!pinnedInstalled && systemAvailable ? systemChromium : undefined);

if (browserPath && systemAvailable && !existsSync(join(cache, "ffmpeg-" + ffmpeg.revision))) {
  const localCache = mkdtempSync(join(tmpdir(), "design-loop-video-"));
  const encoderDirectory = join(localCache, "ffmpeg-" + ffmpeg.revision);
  mkdirSync(encoderDirectory);
  symlinkSync(systemEncoder, join(encoderDirectory, "ffmpeg-linux"));
  process.env.PLAYWRIGHT_BROWSERS_PATH = localCache;
  process.on("exit", () => rmSync(localCache, { force: true, recursive: true }));
}

export const encoderSource = browserPath && systemAvailable &&
  !existsSync(join(cache, "ffmpeg-" + ffmpeg.revision)) ? "system" : "playwright";
