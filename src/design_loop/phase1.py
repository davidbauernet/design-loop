"""Offline capability checks. Only the bundled Penny fixture may start an editor."""

import json
import os
import shutil
import stat
from pathlib import Path
from tempfile import TemporaryDirectory

from . import canvas_job, config, controller
from .adapters import authoring, build
from .canvas import (
    MAX_SOURCE_BYTES,
    CanvasManifest,
    generate_canvas,
    layout_digest,
    manifest_digest,
    read_manifest,
    render_input_digest,
)
from .storage import Ledger, new_id

PROFILE = build.ROOT / "examples/profile"
FIXTURE = PROFILE / "design/canvas.json"
BOARD_FILE = "Penny.canvas.tsx"


def _fixture_run(ledger, project, token):
    cfg = config.RunConfig(agent_adapter="scripted")
    run = controller.create(
        ledger,
        token,
        project,
        new_id(),
        {},
        config.load_brief(PROFILE / "brief.yaml"),
        cfg,
        config.load_study(PROFILE / "study.yaml", cfg),
    )
    return run, controller.Controller(ledger, run, project, token).iid


def _read_output(directory: Path) -> str:
    """Accept exactly one bounded regular file after stopping the editor."""
    fd = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if os.listdir(fd) != [BOARD_FILE]:
            raise ValueError("unexpected canvas output inventory")
        board = os.open(
            BOARD_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd
        )
        with os.fdopen(board, "rb") as stream:
            info = os.fstat(board)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("canvas output must be a single regular file")
            data = stream.read(MAX_SOURCE_BYTES + 1)
            if len(data) > MAX_SOURCE_BYTES:
                raise ValueError("canvas output exceeds size limit")
            return data.decode("utf-8")
    finally:
        os.close(fd)


def _editor(work: Path, manifest: CanvasManifest, mode: str):
    # Start from trusted inputs on every launch. Never run the returned edit.
    work.mkdir()
    for name in (
        "index.html",
        "package.json",
        "tsconfig.json",
        "truecanvas.config.json",
    ):
        shutil.copyfile(build.TEMPLATE / name, work / name)
    # Truecanvas discovers its plugin in the standard Vite config filename.
    shutil.copyfile(build.TEMPLATE / "vite.canvas.config.mts", work / "vite.config.ts")
    (work / "reference").mkdir()
    shutil.copyfile(
        build.TEMPLATE / "reference/account.json", work / "reference/account.json"
    )
    for name in ("src", "node_modules"):
        shutil.copytree(build.TEMPLATE / name, work / name, symlinks=True)
    generated = work / ".generated"
    generated.mkdir()
    (generated / BOARD_FILE).write_text(generate_canvas(manifest))
    home = work / ".home"
    home.mkdir()
    env = build.clean_env() | {
        "HOME": str(home),
        "GIT_CEILING_DIRECTORIES": str(work.parent),
    }
    # The test harness needs the pinned browser even with an empty HOME. The
    # two dev servers receive their own small environment without this path.
    cache = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    env.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(cache / "ms-playwright"))
    result = build.execute(
        ["node", str(build.BROWSER / "canvas-proof.mjs"), str(work), mode],
        work,
        env=env,
        timeout=90,
    )
    return _read_output(generated), json.loads(result)


def canvas_proof(editor=False):
    manifest = read_manifest(FIXTURE)
    observations = {}
    with TemporaryDirectory(prefix="design-loop-canvas-") as tmp:
        root = Path(tmp)
        with Ledger(root / "controller") as ledger:
            project = ledger.create_project("Penny")
            with ledger.lease(project, seconds=180) as token:
                run, iteration = _fixture_run(ledger, project, token)
                lease = canvas_job.issue(ledger, token, run, iteration, manifest)
                if editor:
                    edit, observations["drag"] = _editor(
                        root / "drag", manifest, "drag"
                    )
                else:
                    edit = generate_canvas(manifest).replace("x={1520}", "x={1600}", 1)
                request = new_id()
                receipt = canvas_job.submit(ledger, token, lease, edit, request)
                if canvas_job.submit(ledger, token, lease, edit, request) != receipt:
                    raise RuntimeError("request replay changed the canvas receipt")

        # Reopen SQLite, materialize the accepted document and regenerate from JSON.
        with Ledger(root / "controller") as ledger:
            doc = ledger.latest_document(run, "canvas", iteration)
            if doc["id"] != receipt["document"] or doc["rev"] != 2:
                raise RuntimeError("expected one accepted canvas revision")
            path = root / "canvas.json"
            path.write_text(doc["body"])
            reopened = read_manifest(path)
        if (
            manifest_digest(reopened) != receipt["manifest"]
            or render_input_digest(manifest) != render_input_digest(reopened)
            or layout_digest(manifest) == layout_digest(reopened)
        ):
            raise RuntimeError("expected a verified layout-only change")
        if editor:
            source, observations["reopen"] = _editor(
                root / "reopen", reopened, "reopen"
            )
            if source != generate_canvas(reopened):
                raise RuntimeError("unexpected edit during reopen")
    return {
        "fixture": "penny",
        "mode": "trusted-editor" if editor else "synthetic-position",
        "before": _positions(manifest),
        "after": _positions(reopened),
        "layout_changed": True,
        "render_inputs_unchanged": True,
        "manifest_digest": receipt["manifest"],
        "request_replay_verified": True,
        "editor": observations,
    }


def _positions(manifest: CanvasManifest):
    return {f.id: [f.x, f.y] for f in manifest.frames}


def sandbox_proof():
    result = authoring.probe(build.TEMPLATE / "node_modules")
    return result, 0 if result["available"] else 5


def doctor():
    sandbox, status = sandbox_proof()
    try:
        canvas = canvas_proof(editor=True)
    except (OSError, ValueError, RuntimeError) as exc:
        canvas = {"error": str(exc)}
        status = 5
    return {
        "canvas": canvas,
        "sandbox": sandbox,
        "phase1_checks_passed": status == 0,
        "untrusted_dispatch_enabled": False,
    }, status
