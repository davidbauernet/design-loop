"""Read-only views over sealed artifact inventories. No repository checkout or build."""

from __future__ import annotations

import json
import os
from base64 import b64encode
from hashlib import sha256
from html import escape
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.parse import quote

from .adapters import build
from .archive_view_assets import COMPARE, GALLERY, STYLE
from .canvas import CanvasManifest
from .evaluation import RoundReport, _comparable
from .storage import IntegrityError
from .workspace_archive import _BROWSER, load
from .workspace_report import _board, _score, _table, anchor


def _label(scene):
    return f"Penny — {scene['branch']} — {scene['number']:03d}"


def _read(ledger, scene, name):
    path = ledger.artifacts.resolve(name)
    expected = scene["inventory"].get(name)
    if not expected or not path.is_file():
        raise IntegrityError(f"Missing archive file {name}")
    data = path.read_bytes()
    if sha256(data).hexdigest() != expected:
        raise IntegrityError(f"Corrupt archive file {name}")
    return data


def _verify_player(scene):
    # The mock API and state preparer are trusted controller code. Never run a
    # historical Node script from project storage or silently use a new adapter.
    for name in _BROWSER:
        path = build.BROWSER / name
        expected = scene["browser_digests"].get(name)
        if not path.is_file() or sha256(path.read_bytes()).hexdigest() != expected:
            raise IntegrityError(
                f"Archived playback requires the matching browser/{name}"
            )


def _run(ledger, scene, *, interactive, **options):
    _verify_player(scene)
    frames = CanvasManifest.model_validate(scene["canvas"]).frames
    if "frame" in options and not any(f.id == options["frame"] for f in frames):
        raise ValueError("Unknown archived frame")
    with TemporaryDirectory(prefix="archive-player-") as temp:
        # Serve only verified bundle bytes to archived code. Keep writes and
        # fixture state out of the archive and ignore unlisted asset names.
        root = Path(temp)
        dist = scene["bundle_path"]
        fixture = str(Path(dist).parent / "account.json")
        (root / "account.json").write_bytes(_read(ledger, scene, fixture))
        for name in scene["inventory"]:
            if name.startswith(dist + "/"):
                path = root / "dist" / Path(name).relative_to(dist)
                data = _read(ledger, scene, name)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
        options.update(
            interactive=interactive,
            edition=scene["edition"],
            label=f"{_label(scene)} · {scene['build_digest']}",
            frames=[
                {"id": f.id, "device": f.device, "reference": f.preview.reference}
                for f in frames
            ],
            runtime={
                "build_dir": str(root / "dist"),
                "output_dir": temp,
                "fixture_file": str(root / "account.json"),
                "fixture_digest": scene["inventory"][fixture],
            },
        )
        env = build.clean_env()
        env.setdefault(
            "PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache/ms-playwright")
        )
        env.update(HOME=temp, TMPDIR=temp)
        if interactive:
            env.update(
                {
                    k: os.environ[k]
                    for k in (
                        "DISPLAY",
                        "XAUTHORITY",
                        "WAYLAND_DISPLAY",
                        "XDG_RUNTIME_DIR",
                    )
                    if k in os.environ
                }
            )
        output = build.execute(
            ["node", str(build.BROWSER / "archive.mjs")],
            root,
            env=env,
            stdin=json.dumps(options),
            timeout=3600 if interactive else 45,
        )
        return dict(json.loads(output), fixture_digest=scene["inventory"][fixture])


def play(ledger, archive, frame, *, interactive=False):
    """Launch a verified scene supplied by workspace_archive.load(verify=True)."""
    result = _run(ledger, archive, frame=frame, interactive=interactive)
    expected = archive["inventory"].get(
        f"{archive['qa_path']}/{result['device']}/{result['screen']}.png"
    )
    return dict(
        result,
        iteration=archive["iteration"],
        build_digest=archive["build_digest"],
        qa_digest=expected,
        matches_qa=result["screenshot_digest"] == expected,
    )


class _Evidence:
    """Limit the shared report canvas to digest-checked, local stills."""

    def __init__(self, ledger, scene):
        self.ledger = ledger
        self.scene = scene
        self.images = {}
        self.unavailable = []
        self.manifest = CanvasManifest.model_validate(scene["canvas"])

    def link(self, name):
        try:
            _read(self.ledger, self.scene, name)
        except (OSError, ValueError, IntegrityError):
            self.unavailable.append(name)
            return ""
        return "../" + quote(name)

    def url(self, ref, scope):
        name = f"{self.scene['qa_path']}/{ref}"
        url = self.link(name)
        if url:
            self.images[url] = str(self.ledger.artifacts.resolve(name))
        return url

    def card(self):
        scene = self.scene
        decision = scene["decision"]
        link = self.link(scene["board_path"])
        report = (
            f'<a href="{link}">Research report</a>' if link else "Report unavailable"
        )
        notes = []
        for response in scene["feedback"].get("dispositions", []):
            finding = response.get("finding_ref")
            detail = ""
            if finding and link:
                detail = (
                    f'<a href="{link}#{anchor("finding", finding)}">View finding</a>'
                )
            notes.append(
                f"<p><b>{escape(response['response'].title())}</b> · "
                f"{escape(response['rationale'])} {escape(response.get('proposal') or '')} {detail}</p>"
            )
        check = scene.get("review_plan", {}).get("acceptance_check")
        if check:
            notes.append(f"<p><b>Retest</b> · {escape(check)}</p>")
        if retest := scene.get("retest"):
            before, after = retest["baseline"], retest["observed"]
            metric = escape(retest.get("metric", "discovery").capitalize())
            finding = (retest.get("disposition") or {}).get("finding_ref")
            detail = f" · {escape(finding)}" if finding else ""
            notes.append(
                f"<p><b>{metric} retest</b>{detail}<br>"
                f"{before['earned']:g}/{before['possible']} → {after['earned']:g}/{after['possible']} "
                f"on {escape(retest['change'])}</p>"
            )
        scores = scene["report"]["scores"]["overall"]
        score = "Weighted score · " + _score(scores["aggregate"])
        if link:
            score = f'<a href="{link}#study">{score}</a>'
        return f"""<article class="finding"><header><b>{escape(_label(scene))}</b>
          <strong>{report}</strong></header>
          <p>{escape(decision["action"].title())} · {escape(decision.get("rationale", ""))}</p>
          {"".join(notes)}
          <p>{score}</p>
          <small>Build <code>{escape(scene["build_digest"])}</code></small></article>"""


def _publish(ledger, title, content, script, unavailable):
    warning = ""
    if unavailable:
        missing = "".join(f"<li>{escape(name)}</li>" for name in unavailable)
        warning = f"<details><summary>Some evidence is unavailable</summary><ul>{missing}</ul></details>"
    digest = b64encode(sha256(script.encode()).digest()).decode()
    html = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'sha256-{digest}'; img-src 'self' file:; base-uri 'none'; form-action 'none'">
    <title>{escape(title)}</title><style>{STYLE}</style></head><body>
    <header class="top"><div class="brand">penny<span>.</span></div>
    <span>Frozen archive · Read only · Simulated evidence</span></header>
    <main><div class="hero"><h1>{escape(title)}</h1></div>{warning}{content}</main>
    <script>{script}</script></body></html>"""
    target = ledger.artifacts.resolve(
        "archive-views/" + sha256(html.encode()).hexdigest() + ".html"
    )
    target.parent.mkdir(mode=0o700, exist_ok=True)
    with NamedTemporaryFile(
        dir=target.parent, mode="w", encoding="utf-8", delete=False
    ) as output:
        output.write(html)
    os.replace(output.name, target)
    return str(target), html


def show(ledger, archive, *, interactive=False):
    evidence = _Evidence(ledger, archive)
    iid = archive["iteration"]
    unavailable = evidence.unavailable
    try:
        verified = load(ledger, iid)
        _verify_player(verified)
    except (OSError, ValueError, RuntimeError) as exc:
        if interactive:
            raise
        unavailable.append(str(exc))
        verified = None
    board = _board(evidence.manifest, evidence, [], [])
    if verified:
        launch = f"""<div class="launch" data-iteration="{escape(iid)}">
        <button id="launch" hidden>Play selected frame</button>
        <span id="instructions">Double-click a frame for its playback command.</span>
        <code id="command"></code><output id="result"></output></div>"""
    else:
        launch = (
            "<p>Playback unavailable. Inspect verified stills and reports below.</p>"
        )
    content = f"""<div id="board">{board}</div>{launch}
    {evidence.card()}<details><summary>Fork this revision</summary>
    <code>design-loop start {escape(ledger.root.name)} --from-iteration {escape(iid)} --branch NAME --offline --study FILE</code></details>"""
    index, html = _publish(ledger, _label(archive), content, GALLERY, unavailable)
    result = {
        "iteration": iid,
        "index": index,
        "playable": verified is not None,
        "frames": len(evidence.manifest.frames),
        "unavailable": unavailable,
    }
    if interactive:
        result.update(
            _run(ledger, verified, interactive=True, html=html, images=evidence.images)
        )
    return result


def _metrics(left, right):
    a, b = (RoundReport.model_validate(s["report"]) for s in (left, right))
    comparable = _comparable(b, a) and a.participant_adapter == b.participant_adapter
    measures = {}
    for key in ("overall", "recurring"):
        first, second = getattr(a.scores, key), getattr(b.scores, key)
        if first and second:
            measures[key] = (first.aggregate, second.aggregate)
    for key, first in a.scores.overall.metrics.items():
        second = b.scores.overall.metrics.get(key)
        measures[key] = (first.score, second.score if second else None)
    rows, delta = [], {}
    for key, (before, after) in measures.items():
        value = after - before if comparable and None not in (before, after) else None
        delta[key] = value
        rows.append(
            (
                escape(key.title()),
                _score(before),
                _score(after),
                "—" if value is None else f"{value:+.2f}",
            )
        )
    return (
        comparable,
        delta,
        _table(("Measure", "Left", "Right", "Change (points)"), rows),
    )


def _frames(evidence):
    result = {}
    for frame in evidence.manifest.frames:
        key = (frame.screen, frame.state, frame.device)
        if key in result:
            raise ValueError("Ambiguous screen, state and device in archived canvas")
        result[key] = frame
    return result


def compare(ledger, left, right):
    """Match by stable semantics, independently of frame labels, IDs or layout."""
    a, b = _Evidence(ledger, left), _Evidence(ledger, right)
    before, after = _frames(a), _frames(b)
    options, pairs = [], []
    for key in dict.fromkeys((*before, *after)):
        x, y = before.get(key), after.get(key)
        status = "added" if not x else "removed" if not y else "matched"
        pairs.append(
            {
                "screen": key[0],
                "state": key[1],
                "device": key[2],
                "status": status,
                "left": x.id if x else None,
                "right": y.id if y else None,
            }
        )
        src = [
            item.url(f"{frame.device}/{frame.preview.reference}.png", "qa")
            if frame
            else ""
            for item, frame in ((a, x), (b, y))
        ]
        frame = x or y
        suffix = "" if status == "matched" else " · " + status.title()
        options.append(
            f'<option data-left="{src[0]}" data-right="{src[1]}" data-width="{frame.width}" data-height="{frame.height}">{escape(frame.title)} · {frame.device.title()}{suffix}</option>'
        )
    comparable, delta, table = _metrics(left, right)
    notice = (
        ""
        if comparable
        else '<p class="tag fail">Incomparable protocols or cohorts · Changes withheld</p>'
    )
    counts = {
        key: sum(p["status"] == key for p in pairs)
        for key in ("matched", "added", "removed")
    }
    panes = "".join(
        f"""<div><div class="board-foot">{escape(_label(scene))}
        <a hidden>Full size</a></div><div class="viewport"><div class="world">
        <img alt="{escape(_label(scene))}" loading="lazy"></div><span>Frame unavailable</span></div></div>"""
        for scene in (left, right)
    )
    content = f"""<div class="board-shell"><div class="board-tools">
    <select id="pair" aria-label="Frame pair">{"".join(options)}</select>
    <span>{counts["matched"]} matched · {counts["added"]} added · {counts["removed"]} removed</span>
    <div class="segments"><button id="diff" aria-pressed="false">Difference</button>
    <button id="fit">Fit</button><button id="out" aria-label="Zoom out">−</button>
    <output id="zoom-level"></output><button id="in" aria-label="Zoom in">+</button></div>
    </div><div class="pairs">{panes}</div>
    <div class="board-foot" id="diff-note" hidden>Black pixels are unchanged. Brighter pixels show larger changes.</div></div>
    <section><h2>Decisions</h2><div class="finding-grid">{a.card()}{b.card()}</div></section>
    <section><h2>Study results</h2>{notice}{table}</section>"""
    unavailable = a.unavailable + b.unavailable
    index, _ = _publish(ledger, "Compare iterations", content, COMPARE, unavailable)
    return dict(
        index=index,
        left=left["iteration"],
        right=right["iteration"],
        comparable=comparable,
        changes=delta,
        pairs=pairs,
        unavailable=unavailable,
        **counts,
    )
