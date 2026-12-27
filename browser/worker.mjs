import { randomUUID } from "node:crypto";
import { createInterface } from "node:readline";
import { runQa } from "./qa.mjs";
import { launchBrowser } from "./runtime.mjs";
import { scriptedSession, startSession } from "./session.mjs";

const input = createInterface({ input: process.stdin, crlfDelay: Infinity });
const sessions = new Map();
let engine;

async function handle(request) {
  if (!request || typeof request !== "object" || Array.isArray(request)) throw new Error("Request must be a JSON object");
  if (!["probe", "qa", "session", "open", "impression", "act", "finish", "close"].includes(request.command)) {
    throw new Error("Unknown browser worker command");
  }
  engine ??= await launchBrowser();
  switch (request.command) {
    case "probe":
      return { available: true, environment: engine.environment };
    case "qa": {
      const result = await runQa(engine.browser, request);
      return { ...result, environment: engine.environment };
    }
    case "session":
      return { ...(await scriptedSession(engine.browser, request)), environment: engine.environment };
    case "open": {
      if (sessions.size >= 3) throw new Error("Browser session limit reached");
      const context = await startSession(engine.browser, request);
      const session = randomUUID();
      sessions.set(session, context);
      return { session, ...context.viewport() };
    }
    default: {
      const session = sessions.get(request.session);
      if (!session) throw new Error("Unknown or closed browser session");
      if (request.command === "impression") return session.lockImpression(request.first_impression);
      if (request.command === "act") return session.act(request.action);
      const result = await session.finish(request.interview);
      sessions.delete(request.session);
      return { ...result, environment: engine.environment };
    }
  }
}

try {
  for await (const line of input) {
    if (!line.trim()) continue;
    try {
      const response = await handle(JSON.parse(line));
      process.stdout.write(JSON.stringify(response) + "\n");
    } catch (error) {
      process.stderr.write("Browser worker: " + error.message + "\n");
      process.stdout.write(JSON.stringify({ error: error.message.split("\n")[0] }) + "\n");
      process.exitCode = 1;
    }
  }
} finally {
  await Promise.allSettled([...sessions.values()].map((session) => session.finish()));
  await engine?.browser.close();
}
