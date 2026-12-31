// Preload only in the disposable Truecanvas 0.8.0 CLI process. Its HTTP server
// has no route configuration. Keep Git, MCP, source access and arbitrary edits
// unreachable even to other loopback clients during the trusted fixture test.
import http from "node:http";
import { isMainThread } from "node:worker_threads";

const token = process.env.DESIGN_LOOP_EDITOR_TOKEN;
if (isMainThread && (!token || token.length < 32)) throw new Error("Missing editor proof capability");
delete process.env.DESIGN_LOOP_EDITOR_TOKEN;

const reads = new Set([
  "/", "/favicon.svg", "/api/state", "/api/app", "/api/canvases", "/api/events",
  "/api/components", "/api/routes", "/api/tokens",
]);

function permittedRead(url) {
  if (reads.has(url.pathname) || /^\/assets\/[\w.-]+$/.test(url.pathname)) return true;
  if (url.pathname === "/api/canvas") return url.searchParams.get("name") === "Penny";
  return url.pathname === "/api/comments" && url.searchParams.get("canvas") === "Penny";
}

function permittedWrite(path, body) {
  if (body?.canvas !== "Penny") return false;
  if (path === "/api/selection") {
    return Object.keys(body).every(k => ["canvas", "ids"].includes(k)) &&
      Array.isArray(body.ids) && body.ids.every(id => typeof id === "string");
  }
  return path === "/api/command" && body.op === "update_frame" &&
    Object.keys(body).every(k => ["op", "canvas", "frame", "x", "y"].includes(k)) &&
    ["overview-mobile", "overview-desktop"].includes(body.frame) &&
    [body.x, body.y].every(Number.isSafeInteger);
}

const createServer = http.createServer;
// Truecanvas inherits --import in its component catalog worker. The HTTP
// listener and the capability belong exclusively to the main thread.
function guardedServer(handler) {
  if (typeof handler !== "function") throw new Error("Unsupported editor server");
  return createServer(async (req, res) => {
    const reject = () => res.writeHead(403, { "Content-Type": "application/json" })
      .end('{"error":"Outside editor proof scope"}');
    if (req.headers["x-design-loop-editor"] !== token) return reject();
    delete req.headers["x-design-loop-editor"];
    try {
      const url = new URL(req.url, "http://localhost");
      if (req.method === "GET" && permittedRead(url)) return handler(req, res);
      if (req.method !== "POST" || !["/api/command", "/api/selection"].includes(url.pathname)) return reject();
      const chunks = [];
      let size = 0;
      for await (const chunk of req) {
        size += chunk.length;
        if (size > 4096) return reject();
        chunks.push(chunk);
      }
      const bytes = Buffer.concat(chunks);
      if (!permittedWrite(url.pathname, JSON.parse(bytes))) return reject();
      // The pinned editor's readJson consumes the request via async iteration.
      req[Symbol.asyncIterator] = async function* () { yield bytes; };
      return handler(req, res);
    } catch {
      return reject();
    }
  });
}

if (isMainThread) http.createServer = guardedServer;
