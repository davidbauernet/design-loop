import assert from "node:assert/strict";
import { once } from "node:events";
import http from "node:http";
import { test } from "node:test";

test("editor guard shares only Penny reads and position changes with its client", async () => {
  const token = "phase-one-disposable-test-token-only";
  process.env.DESIGN_LOOP_EDITOR_TOKEN = token;
  await import("../canvas-guard.mjs");
  assert.equal(process.env.DESIGN_LOOP_EDITOR_TOKEN, undefined);

  const forwarded = [];
  const server = http.createServer(async (req, res) => {
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    forwarded.push({
      path: req.url,
      body: chunks.length ? JSON.parse(Buffer.concat(chunks)) : null,
      token: req.headers["x-design-loop-editor"],
    });
    res.writeHead(200).end("fixture");
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const origin = `http://127.0.0.1:${server.address().port}`;
  const headers = { "x-design-loop-editor": token };
  const command = {
    canvas: "Penny",
    op: "update_frame",
    frame: "overview-mobile",
    x: 1600,
    y: -10,
  };
  const request = async (path, options) => {
    const response = await fetch(origin + path, options);
    await response.text();
    return response.status;
  };
  const post = (body) => ({ method: "POST", headers, body: JSON.stringify(body) });

  try {
    assert.equal(await request("/api/state"), 403);
    assert.equal(await request("/api/state", { headers: { "x-design-loop-editor": "wrong" } }), 403);
    for (const path of ["/mcp", "/api/git/status", "/api/canvas?name=Other"]) {
      assert.equal(await request(path, { headers }), 403, path);
    }
    for (const path of ["/mcp", "/api/git/commit", "/api/open-file"]) {
      assert.equal(await request(path, post(command)), 403, path);
    }
    assert.equal(await request("/api/command", post({ ...command, width: 1440 })), 403);
    assert.equal(await request("/api/canvas?name=Penny", { headers }), 200);
    assert.equal(await request("/api/command", post(command)), 200);
    assert.deepEqual(forwarded, [
      { path: "/api/canvas?name=Penny", body: null, token: undefined },
      { path: "/api/command", body: command, token: undefined },
    ]);
  } finally {
    await new Promise((resolve, reject) => {
      server.close((error) => error ? reject(error) : resolve());
    });
  }
});
