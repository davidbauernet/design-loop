"""Optional Chromium smoke test of the complete canvas via the Truecanvas host."""

import json
import os
import shutil
import socket
import subprocess
import time
from pathlib import Path
from urllib.request import urlopen

import pytest

from design_loop.adapters.build import ROOT, TEMPLATE, clean_env
from design_loop.adapters.penny_workspace import EDIT_PROFILE_CANVAS
from design_loop.canvas import generate_canvas, read_manifest

HOST = """
import { createRoot } from "react-dom/client";
import { TruecanvasHost } from "truecanvas/host";
import Penny from "../.generated/Penny.canvas";
const frame = new URLSearchParams(location.search).get("frame");
createRoot(document.getElementById("tc-root")!).render(
  <TruecanvasHost canvas="Penny" frame={frame} theme="light"
    darkMode={{strategy: "class", value: "dark"}} canvases={{Penny}} />
);
"""


@pytest.mark.parametrize(
    "pinned,encoder,version,cached,success",
    [
        (True, "playwright", "141.0.7390.37", "working", True),
        (False, "playwright", "141.0.7390.37", "working", False),
        (True, "system", "141.0.7390.37", "working", False),
        (True, "playwright", "156.0.8078.79", "working", False),
        (True, "playwright", "141.0.7390.37", "missing", False),
        (True, "playwright", "141.0.7390.37", "broken", False),
        (True, "playwright", "141.0.7390.37", "not-executable", False),
    ],
)
def test_service_requires_playwright_browser_and_encoder(
    tmp_path, pinned, encoder, version, cached, success
):
    if not shutil.which("node"):
        pytest.skip("browser preflight requires Node")
    script = (ROOT / "scripts/verify-sandbox.sh").read_text()
    start = script.index("export PLAYWRIGHT_BROWSERS_PATH=")
    probe = script[start : script.index("out=test-results/phase1")]
    package = tmp_path / "browser/node_modules/playwright-core"
    package.mkdir(parents=True)
    (package / "package.json").write_text("{}")
    (package / "browsers.json").write_text(
        json.dumps(
            {
                "browsers": [
                    {
                        "name": "chromium",
                        "browserVersion": "141.0.7390.37",
                        "revision": "1194",
                    },
                    {"name": "ffmpeg", "revision": "1011"},
                ]
            }
        )
    )
    shutil.copyfile(ROOT / "browser/engine.mjs", tmp_path / "browser/engine.mjs")
    cache = tmp_path / ".cache/ms-playwright"
    (cache / "chromium-1194").mkdir(parents=True)
    binary = cache / "ffmpeg-1011/ffmpeg-linux"
    binary.parent.mkdir()
    if cached != "missing":
        cmd = "exit 1" if cached == "broken" else "echo 'ffmpeg version fixture'"
        binary.write_text("#!/bin/sh\n" + cmd + "\n")
        if cached != "not-executable":
            binary.chmod(0o755)
    receipt = json.dumps(
        {"pinned": pinned, "video_encoder": encoder, "chromium": version}
    )
    (tmp_path / "browser/runtime.mjs").write_text(
        "export async function launchBrowser() {"
        "  return { browser: { close() {} }, environment: " + receipt + " };"
        "}"
    )
    result = subprocess.run(
        ["bash", "-ec", probe],
        cwd=tmp_path,
        env={**os.environ, "HOME": str(tmp_path)},
        check=False,
        capture_output=True,
        timeout=10,
    )
    assert (result.returncode == 0) == success, result.stderr


@pytest.mark.skipif(
    os.environ.get("DESIGN_LOOP_CANVAS_E2E") != "1",
    reason="enable the browser smoke with DESIGN_LOOP_CANVAS_E2E=1",
)
def test_render_all_penny_canvas_frames(tmp_path):
    for name in (
        "package.json",
        "tsconfig.json",
        "truecanvas.config.json",
        "vite.canvas.config.mts",
        "index.html",
    ):
        shutil.copyfile(TEMPLATE / name, tmp_path / name)
    for name in ("src", "node_modules"):
        shutil.copytree(TEMPLATE / name, tmp_path / name, symlinks=True)
    (tmp_path / "reference").mkdir()
    shutil.copyfile(
        TEMPLATE / "reference/account.json", tmp_path / "reference/account.json"
    )
    (tmp_path / ".generated").mkdir()
    (tmp_path / ".truecanvas").mkdir()
    (tmp_path / ".truecanvas/entry.tsx").write_text(HOST)
    canvases = generate_canvas(read_manifest(EDIT_PROFILE_CANVAS))
    (tmp_path / ".generated/Penny.canvas.tsx").write_text(canvases)

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    env = clean_env() | {"HOME": str(tmp_path)}
    env.setdefault(
        "PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache/ms-playwright")
    )
    with (
        (tmp_path / "vite.log").open("w+") as log,
        subprocess.Popen(
            [
                "node",
                "node_modules/vite/bin/vite.js",
                "--config",
                "vite.canvas.config.mts",
                "--port",
                str(port),
            ],
            cwd=tmp_path,
            env=env,
            stdout=log,
            stderr=log,
        ) as server,
    ):
        try:
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline and server.poll() is None:
                try:
                    with urlopen(origin, timeout=1) as response:
                        if response.status == 200:
                            break
                except OSError:
                    time.sleep(0.1)
            else:
                log.seek(0)
                pytest.fail("Penny frame server was unavailable. " + log.read())
            result = subprocess.run(
                [
                    "node",
                    str(ROOT / "scripts/penny-frame-smoke.mjs"),
                    origin,
                    str(EDIT_PROFILE_CANVAS),
                ],
                cwd=ROOT,
                env=env,
                timeout=90,
                capture_output=True,
                text=True,
                check=False,
            )
            assert result.returncode == 0, result.stderr
            assert json.loads(result.stdout) == {"desktop": 14, "mobile": 14}
        finally:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
