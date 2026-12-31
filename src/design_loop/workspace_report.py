"""Portable, read-only views of approved workspace research evidence."""

from __future__ import annotations

import json
import os
import re
from collections import Counter, defaultdict
from datetime import UTC, datetime
from hashlib import sha256
from html import escape
from math import isfinite
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile
from urllib.parse import quote, urlsplit

from .canvas import CanvasManifest, Frame
from .evaluation import RoundReport
from .workspace_report_assets import SCRIPT, STYLE

_LINK_TYPES = {".json", ".png", ".webm", ".zip"}
_METRICS = (
    "completion",
    "comprehension",
    "discovery",
    "trust",
    "efficiency",
    "clarity",
    "accessibility",
)


def _esc(value: object) -> str:
    return escape(str(value))


def anchor(prefix: str, value: str) -> str:
    """Create a stable fragment for a report record."""
    key = (
        value
        if re.fullmatch(r"[A-Za-z0-9_.-]+", value)
        else sha256(value.encode()).hexdigest()[:24]
    )
    return f"{prefix}-{key}"


class Evidence:
    def __init__(self, output: Path, qa: Path, sessions: Path):
        self.output = output.resolve()
        self.roots = {"qa": qa.resolve(), "sessions": sessions.resolve()}

    def resolve(self, ref: object, scope: str | None = None) -> Path | None:
        if (
            not isinstance(ref, str)
            or len(ref) > 4096
            or any(ord(c) < 32 for c in ref)
            or "\\" in ref
        ):
            return None
        try:
            url = urlsplit(ref)
        except ValueError:
            return None
        relative = PurePosixPath(url.path)
        if (
            url.scheme
            or url.netloc
            or url.query
            or url.fragment
            or relative.is_absolute()
            or relative.suffix not in _LINK_TYPES
        ):
            return None
        if ".." in relative.parts:
            # Existing RoundReport references use the canonical reports directory.
            report_dir = self.roots["sessions"].parent / "reports"
            normalized = Path(os.path.abspath(report_dir / relative))
            try:
                if (
                    normalized.resolve(strict=True) == normalized
                    and normalized.is_file()
                    and any(
                        (scope is None or scope == role)
                        and normalized.is_relative_to(root)
                        for role, root in self.roots.items()
                    )
                ):
                    return normalized
            except (OSError, RuntimeError):
                pass
            return None
        for role, root in self.roots.items():
            if scope and role != scope:
                continue
            parts = relative.parts
            if root.name in parts:
                i = len(parts) - 1 - parts[::-1].index(root.name)
                prefix, parts = parts[:i], parts[i + 1 :]
                # A project-relative path must name this same approved root.
                if (
                    prefix
                    and set(prefix) != {".."}
                    and (*prefix, root.name) != root.parts[-(len(prefix) + 1) :]
                ):
                    continue
            if not parts or ".." in parts:
                continue
            path = root.joinpath(*parts)
            try:
                if path.resolve(strict=True) == path and path.is_file():
                    return path
            except (OSError, RuntimeError):
                continue
        return None

    def url(self, ref: object, scope: str | None = None) -> str:
        path = self.resolve(ref, scope)
        return (
            quote(os.path.relpath(path, start=self.output), safe="/._~-")
            if path
            else ""
        )

    def link(self, ref: object, label: str, scope: str | None = None) -> str:
        href = self.url(ref, scope)
        if not href:
            return f'<span class="unavailable">{_esc(label)} unavailable</span>'
        return f'<a href="{href}">{_esc(label)}</a>'

    def data(self, ref: object, scope: str | None = None):
        path = self.resolve(ref, scope)
        if path and path.suffix == ".json":
            try:
                with path.open("rb") as stream:
                    payload = stream.read(2_000_001)
                if len(payload) <= 2_000_000:
                    return json.loads(payload)
            except (OSError, ValueError, RecursionError):
                pass
        return None


def _score(value: float | None) -> str:
    return "Withheld" if value is None else f"{value:.2f}".rstrip("0").rstrip(".")


def _label(value: str) -> str:
    return value.replace("_", " ").replace("-", " ").capitalize()


def _items(values: list) -> str:
    return (
        "<ul>" + "".join(f"<li>{_esc(value)}</li>" for value in values) + "</ul>"
        if values
        else ""
    )


def _table(headers: tuple[str, ...], rows: list[tuple]) -> str:
    head = "".join(f'<th scope="col">{_esc(header)}</th>' for header in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows
    )
    return f'<div class="table"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def _kpi(label: str, value: str, detail: str) -> str:
    return f'<div class="kpi"><p>{_esc(label)}</p><strong>{_esc(value)}</strong><small>{_esc(detail)}</small></div>'


def _metrics(report: RoundReport) -> str:
    groups = [
        (title, group)
        for title, group in (
            ("Overall", report.scores.overall),
            ("Recurring", report.scores.recurring),
            ("Fresh", report.scores.fresh),
            ("Holdout", report.scores.holdout),
        )
        if group is not None
    ]
    rows: list[tuple] = [
        (
            "Weighted score",
            *[
                f"<strong>{_score(group.aggregate)}</strong><small>{group.counted_assignments}/{group.expected_assignments} required · {group.impressions} impressions</small>"
                for _, group in groups
            ],
        )
    ]
    for key in _METRICS:
        values = []
        for _, group in groups:
            metric = group.metrics.get(key)
            values.append(
                f"<strong>{_score(metric.score)}</strong><small>{metric.earned:.4g} / {metric.possible}</small>"
                if metric
                else "Unavailable"
            )
        rows.append((_label(key), *values))
    missing = [
        f"{title} · {reason}" for title, group in groups for reason in group.missing
    ]
    return _table(("Measure", *[title for title, _ in groups]), rows) + _items(missing)


def _inference(data):
    if not data:
        return ""

    def usd(key):
        return f"${data[key] / 1_000_000:.6f}"

    return f"""<h3>Model and panel costs</h3>
    <p>{_esc(data["provider"])} · <code>{_esc(data["model"])}</code> · {
        _esc(data["calls"])
    } requests</p>
    <p>USD per million tokens · {_esc(data["input_rate"])} input · {
        _esc(data["output_rate"])
    } output</p>
    {
        _table(
            ("Settled", "Outstanding", "Panel cap", "Run cap"),
            [
                tuple(
                    usd(key)
                    for key in (
                        "spent_microdollars",
                        "reserved_microdollars",
                        "panel_cap_microdollars",
                        "run_cap_microdollars",
                    )
                )
            ],
        )
    }
    <small>Uncertain charges · {
        _esc(data["unknown"])
    }. Outstanding reservations consume the cap.
    Participant prompt digest · <code>{_esc(data["prompt_digest"])}</code></small>"""


def _judgments(report, evidence):
    if not report.inference:
        return ""
    rows = []
    for attempt in report.attempts:
        for index, review in enumerate(attempt.impression_reviews, 1):
            rows.append(
                (
                    evidence.link(
                        attempt.first_impression_ref, attempt.session_id, "sessions"
                    ),
                    f"{index} · {_esc(review.reviewer)}"
                    + (" · flagged" if review.ambiguous else ""),
                    "Yes" if review.offering else "No",
                    "Yes" if review.audience else "No",
                    _esc(", ".join(review.cues)) or "None",
                    _esc(review.rationale),
                )
            )
    if not rows:
        return '<p class="note">No eligible first impressions were available for review.</p>'
    return (
        "<h3>Blinded first-impression reviews</h3>"
        "<p>Reviewer identities were attested by the operator. A second judgment resolves a non-exact or flagged answer. Only the final judgment counts.</p>"
        + _table(
            (
                "Session · answer",
                "Review",
                "Offering",
                "Audience",
                "Credited cues",
                "Rationale",
            ),
            rows,
        )
    )


def _sessions(report: RoundReport, evidence: Evidence) -> str:
    attempts = defaultdict(list)
    for attempt in report.attempts:
        attempts[attempt.result.assignment].append(attempt)
    rows: list[tuple] = []
    opinions = []
    for assignment in report.assignments:
        identity = tuple(
            _esc(value)
            for value in (
                assignment.scenario_id,
                assignment.persona.name,
                assignment.device,
                assignment.cohort,
            )
        )
        for attempt in attempts.get(assignment.id, [None]):
            if attempt is None:
                rows.append(
                    (*identity, "—", "Missing", "—", "No", "Evidence unavailable")
                )
                continue
            result = attempt.result
            links = " · ".join(
                evidence.link(attempt.artifacts[key], label, "sessions")
                for key, label in (
                    ("initial", "Initial view"),
                    ("first_impression", "First impression"),
                    ("interview", "Interview"),
                    ("events", "Events"),
                    ("video", "Replay"),
                    ("trace", "Trace"),
                    ("proof", "Proof"),
                    ("receipt", "Receipt"),
                )
                if key in attempt.artifacts
            )
            note = (
                f"<small>{_esc(attempt.diagnostic)}</small>"
                if attempt.diagnostic
                else ""
            )
            rows.append(
                (
                    *identity,
                    attempt.attempt,
                    f"{_esc(_label(result.outcome))}{note}",
                    result.actions,
                    "Yes" if attempt.counted else "No",
                    links or "Evidence unavailable",
                )
            )
            impression, interview = attempt.first_impression, attempt.interview
            quotes = (
                [
                    (
                        "First impression",
                        impression.offering + " · " + impression.audience,
                    ),
                    (
                        "First action",
                        impression.first_action,
                    ),
                    (
                        "Noticed",
                        " · ".join(impression.noticed) or "None reported",
                    ),
                ]
                if impression
                else []
            )
            if interview:
                quotes += [
                    ("Helped", interview.helped),
                    ("Confusing", interview.confusion),
                    ("Needs", interview.needed),
                    ("Confidence", f"{interview.trust_rating}/5"),
                    ("Would continue", "Yes" if interview.would_continue else "No"),
                ]
            if quotes:
                details = "".join(
                    f"<dt>{_esc(key)}</dt><dd>{_esc(value)}</dd>"
                    for key, value in quotes
                )
                opinions.append(
                    f"<details><summary>{_esc(assignment.persona.name)} · {_esc(assignment.device)} · Attempt {attempt.attempt}</summary>"
                    f"<dl>{details}</dl></details>"
                )
    counts = Counter(
        attempt.result.outcome for attempt in report.attempts if not attempt.counted
    )
    excluded = [
        f"{count} {_label(kind).lower()}" for kind, count in sorted(counts.items())
    ]
    status = (
        f"Uncounted attempts · {', '.join(excluded)}."
        if excluded
        else "No recorded attempts were excluded."
    )
    return (
        _table(
            (
                "Task",
                "Profile",
                "Device",
                "Cohort",
                "Attempt",
                "Outcome",
                "Counted",
                "Evidence",
            ),
            rows,
        )
        + f'<p class="note">{_esc(status)}</p>'
        + _items(report.exclusions)
        + ("<h3>Simulated opinions</h3>" + "".join(opinions) if opinions else "")
    )


def _gates(report: RoundReport, evidence: Evidence) -> str:
    if report.gates is None:
        return '<p class="note">QA gate evidence is unavailable.</p>'
    return _table(
        ("Gate", "Result", "Reason", "Evidence"),
        [
            (
                _esc(_label(check.key)),
                f'<span class="tag {_esc(check.result)}">{_esc(_label(check.result))}</span>',
                _esc(check.reason),
                " · ".join(
                    evidence.link(ref, Path(ref).name, "qa") for ref in check.evidence
                ),
            )
            for check in [*report.gates.checks, *report.accessibility]
        ],
    )


def _frame_links(evidence: Evidence, frame: Frame) -> list[str]:
    key = frame.preview.reference
    return [
        evidence.url(f"{frame.device}/{key}{suffix}.png", "qa")
        for suffix in ("", "-reference", "-diff")
    ]


def _point(frame: Frame, value: object) -> tuple[float, float] | None:
    if (
        isinstance(value, (list, tuple))
        and len(value) == 2
        and all(
            type(n) in (int, float)
            and abs(n) <= max(frame.width, frame.height)
            and isfinite(n)
            for n in value
        )
        and 0 <= value[0] <= frame.width
        and 0 <= value[1] <= frame.height
    ):
        return value[0] / frame.width, value[1] / frame.height
    return None


def _review_card(card, manifest, evidence):
    """Only styled emphasis/code is recognized in notes. All markup is escaped."""
    cid = anchor("card", card["id"])
    x, y = card["x"], card["y"]
    title = _esc(card["heading"])
    kind = card["kind"]
    label = title if kind.title() == title else kind.title() + " · " + title
    value = _esc(card["value"])
    if kind == "note":
        value = re.sub(r"\*\*([^*\n]+)\*\*", r"<strong>\1</strong>", value)
        value = re.sub(r"\x60([^\x60\n]+)\x60", r"<code>\1</code>", value)
    image = ""
    if kind == "image":
        frame = next(f for f in manifest.frames if f.id == card["ref"])
        image = _frame_links(evidence, frame)[0]
        body = (
            f'<img src="{image}" loading="lazy" alt="{title}">'
            if image
            else "Image unavailable"
        )
    else:
        body = f'<div class="copy">{value}</div>'
    return (
        (
            f'<article class="artboard tour-card {kind}" id="{cid}" data-x="{x}" data-y="{y}" data-w="460" data-h="420" '
            f'data-title="{label}" data-tested="{image}" data-approved="{image}" data-diff="{image}" '
            f'style="left:{x}px;top:{y}px;width:460px;height:420px">'
            f'<p class="eyebrow">{kind}</p><h3>{title}</h3>{body}</article>'
        ),
        f'<option value="{cid}">{label}</option>',
    )


def _board(
    manifest: CanvasManifest,
    evidence: Evidence,
    findings: list[dict],
    threads: list[dict],
    walkthrough: dict | None = None,
) -> str:
    indexed: dict[str, list[tuple]] = defaultdict(list)
    for i, finding in enumerate(findings, 1):
        anchors = {
            item.get("frame_id"): item.get("point")
            for item in reversed(finding.get("anchors", []))
        }
        for fid in finding.get("frame_ids", []):
            indexed[fid].append(
                (
                    anchor("finding", finding["id"]),
                    "issue",
                    finding.get("observation", "Finding"),
                    anchors.get(fid),
                    i,
                )
            )
    for i, thread in enumerate(threads, 1):
        if thread.get("frame_id") and thread.get("status") != "orphaned":
            indexed[thread["frame_id"]].append(
                (
                    anchor("thread", thread["thread_id"]),
                    "comment",
                    f"Review thread {i}",
                    thread.get("point"),
                    i,
                )
            )
    artboards, options = [], []
    for frame in manifest.frames:
        fid = anchor("frame", frame.id)
        tested, approved, difference = _frame_links(evidence, frame)
        pins = []
        for index, (target, group, title, point, display) in enumerate(
            indexed[frame.id]
        ):
            location = _point(frame, point)
            x, y = location or (
                max(0.05, 0.95 - (index % 5) * 0.08),
                min(0.9, 0.1 + (index // 5) * 0.1),
            )
            name = title if location else title + " · Artboard pin"
            pins.append(
                f'<a class="pin {group}" href="#{target}" data-pin="{target}" title="{_esc(name)}" '
                f'aria-label="{_esc(name)}" style="left:{100 * x:.5f}%;top:{100 * y:.5f}%">{display}</a>'
            )
        title = f"{frame.title} · {_label(frame.device)}"
        options.append(f'<option value="{fid}">{_esc(title)}</option>')
        artboards.append(
            f'<article class="artboard" id="{fid}" data-x="{frame.x}" data-y="{frame.y}" '
            f'data-w="{frame.width}" data-h="{frame.height}" data-title="{_esc(title)}" '
            f'data-tested="{tested}" data-approved="{approved}" data-diff="{difference}" '
            f'style="left:{frame.x}px;top:{frame.y}px;width:{frame.width}px;height:{frame.height}px">'
            f'<a class="artboard-name" href="#{fid}">{_esc(title)}</a>'
            f'<img alt="{_esc(title)}" loading="lazy" decoding="async" width="{frame.width}" height="{frame.height}">'
            '<span class="image-missing">Image unavailable</span>'
            + "".join(pins)
            + "</article>"
        )

    count = len(artboards)
    if walkthrough:
        items = {
            f.id: (board, option)
            for f, board, option in zip(
                manifest.frames, artboards, options, strict=True
            )
        }
        for card in walkthrough["cards"]:
            items[card["id"]] = _review_card(card, manifest, evidence)
        order = walkthrough["order"]
        count = len(order)
        ordered = [items.pop(key) for key in order] + list(items.values())
        artboards, options = zip(*ordered, strict=True)
    marker = " data-tour" if walkthrough else ""
    return f"""<div class="board-shell" id="board-shell" data-steps="{count}"{marker}>
      <div class="board-tools" aria-label="Canvas controls">
        <label class="sr" for="frame-select">Focus artboard</label><select id="frame-select">{"".join(options)}</select>
        <div role="group" aria-label="Screenshot layer" class="segments">
          <button type="button" data-layer="tested" aria-pressed="true">Tested</button>
          <button type="button" data-layer="approved" aria-pressed="false">Approved</button>
          <button type="button" data-layer="diff" aria-pressed="false">Difference</button>
        </div>
        <div role="group" aria-label="Zoom" class="segments">
          <button type="button" id="zoom-out" aria-label="Zoom out">−</button><output id="zoom-level">100%</output>
          <button type="button" id="zoom-in" aria-label="Zoom in">+</button>
        </div>
        <button type="button" id="fit-frame">Fit frame</button>
        <button type="button" id="fit-all">Fit all</button>
        <button type="button" id="pin-toggle" aria-pressed="true">Pins</button>
        <button type="button" id="present" aria-pressed="false">Present</button>
      </div>
      <div id="viewport" class="viewport" role="region" tabindex="0" aria-label="Penny artboards. Drag to pan. Use arrow keys to pan and plus or minus to zoom.">
        <div id="world" class="world">{"".join(artboards)}</div>
      </div>
      <div class="board-foot">
        <div><button type="button" id="frame-prev" aria-label="Previous frame">‹</button>
        <button type="button" id="frame-next" aria-label="Next frame">›</button>
        <span id="frame-description" aria-live="polite"></span></div>
        <a id="full-image" hidden>Open full-resolution image ↗</a>
      </div>
    </div>"""


def _event(item: dict, evidence: Evidence) -> str:
    data = evidence.data(item.get("event_ref"), "sessions")
    index = item.get("event_index")
    if isinstance(data, list) and type(index) is int and 1 <= index <= len(data):
        event = data[index - 1]
        if isinstance(event, dict):
            fields = [event.get("action"), event.get("screen"), event.get("path")]
            text = " · ".join(str(field) for field in fields if field)
            return f"<p><strong>Recorded action {index}</strong> {_esc(text)}</p>"
    return ""


def _finding_replay(item: dict, evidence: Evidence, frames: dict[str, Frame]) -> str:
    screenshot = evidence.url(item.get("screenshot_ref"), "sessions")
    video = evidence.url(item.get("video_ref"), "sessions")
    links = [
        evidence.link(item.get(key), label, "sessions")
        for key, label in (
            ("screenshot_ref", "Action image"),
            (
                "event_ref",
                "First impression"
                if str(item.get("event_ref")).endswith("first-impression.json")
                else "Event log",
            ),
            ("video_ref", "Replay"),
            ("trace_ref", "Trace"),
            ("interview_ref", "Interview"),
        )
        if item.get(key)
    ]
    frame_id = item.get("frame_id")
    if frame_id:
        links.insert(0, f'<a href="#{anchor("frame", frame_id)}">Focus artboard</a>')
    img = (
        f'<a href="{screenshot}"><img src="{screenshot}" loading="lazy" decoding="async" alt="Participant viewport at the linked action"></a>'
        if screenshot
        else ""
    )
    replay = (
        f'<video controls preload="none" src="{video}" aria-label="Simulated session replay"></video>'
        if video
        else ""
    )
    frame = frames.get(frame_id)
    label = [
        f"Action {item['event_index']}"
        if item.get("event_index")
        else "Session evidence"
    ]
    if frame:
        label.append(f"{frame.title} · {_label(frame.device)}")
    if session := item.get("session_id"):
        label.append(f"Session {session[:8]}")
    return (
        f'<details class="evidence"><summary>{_esc(" · ".join(label))}</summary>'
        + _event(item, evidence)
        + img
        + f'<div class="links">{" · ".join(links)}</div>'
        + replay
        + "</details>"
    )


def _date(value: object) -> str:
    if type(value) is int:
        try:
            return datetime.fromtimestamp(value / 1000, UTC).strftime(
                "%Y-%m-%d %H:%M UTC"
            )
        except (OverflowError, OSError, ValueError):
            return "Time unavailable"
    return str(value or "Time unavailable")


def _thread(thread: dict, dispositions: list[dict]) -> str:
    tid = thread["thread_id"]
    status = thread.get("status", "open")
    frame_id = thread.get("frame_id")
    location = (
        f'<a href="#{anchor("frame", frame_id)}">Focus artboard</a>'
        if frame_id and status != "orphaned"
        else ""
    )
    messages = "".join(
        f'<div class="message"><p><strong>{_esc(message.get("author", "Reviewer"))}</strong> '
        f"<small>{_esc(_date(message.get('at')))} · {_esc(_label(message.get('origin', 'operator')))}</small></p>"
        f'<p class="comment-text">{_esc(message.get("text", ""))}</p></div>'
        for message in thread.get("messages", [])
    )
    history = [
        f"{_label(row.get('status', 'open'))} by {row.get('author', 'Reviewer')} · {_date(row.get('at'))}"
        for row in thread.get("history", [])
    ]
    audit = (
        f"<details><summary>Resolution history</summary>{_items(history)}</details>"
        if history
        else ""
    )
    choices = "".join(
        '<div class="decision">'
        f"<strong>{_esc(_label(item.get('response', 'pending')))}</strong> <small>{_esc(item.get('actor', 'Designer'))}</small>"
        f"<p>{_esc(item.get('rationale', ''))}</p>"
        + (f"<p>{_esc(item['proposal'])}</p>" if item.get("proposal") else "")
        + _items(item.get("protected_impact", []))
        + (
            f"<small>Retest reference {_esc(item['verification_ref'])}</small>"
            if item.get("verification_ref")
            else "<small>Retest pending</small>"
        )
        + "</div>"
        for item in dispositions
        if item.get("thread_id") == tid
    )
    return (
        f'<article class="thread" id="{anchor("thread", tid)}"><header><strong>Review thread</strong>'
        f'<span class="tag">{_esc(_label(status))}</span>{location}</header>{messages}{audit}{choices}</article>'
    )


def _finding(
    item: dict,
    manifest: CanvasManifest,
    evidence: Evidence,
    threads: list[dict],
    dispositions: list[dict],
) -> str:
    fid = item["id"]
    frames = {frame.id: frame for frame in manifest.frames}
    devices = sorted(
        {frames[frame].device for frame in item.get("frame_ids", []) if frame in frames}
    )
    linked = [thread for thread in threads if thread.get("finding_ref") == fid]
    statuses = sorted({thread.get("status", "open") for thread in linked}) or ["open"]
    severity = item.get("severity", "low")
    links = [
        f'<a href="#{anchor("frame", frame)}">{_esc(frames[frame].title)} · {_esc(_label(frames[frame].device))}</a>'
        for frame in item.get("frame_ids", [])
        if frame in frames
    ]
    contrary = item.get("contrary", [])
    contrary_section = (
        f'<details class="contrary"><summary>Contrary evidence · {len(contrary)}</summary>'
        + "".join(_finding_replay(other, evidence, frames) for other in contrary)
        + "</details>"
        if contrary
        else ""
    )
    return f'''<article class="finding" id="{anchor("finding", fid)}" data-finding
      data-severity="{_esc(severity)}" data-devices="{_esc(" ".join(devices))}" data-goal="{_esc(item.get("goal", ""))}"
      data-status="{_esc(" ".join(statuses))}">
      <header><span class="tag {_esc(severity)}">{_esc(_label(severity))}</span>
        <span>{_esc(_label(item.get("confidence", "low")))} confidence</span>
        <strong>{_esc(item.get("affected", 0))}/{_esc(item.get("eligible", 0))} affected</strong></header>
      <p class="goal">{_esc(item.get("goal", ""))}</p>
      <h3>{_esc(item.get("observation", "Finding"))}</h3>
      <div class="links">{" · ".join(links)}</div>
      <p>{_esc(_label(item.get("category", "unclassified")))} · Owner {_esc(_label(item.get("owner", "unassigned")))}</p>
      <p><strong>Proposed revision</strong> {_esc(item.get("recommendation", ""))}</p>
      <p><strong>Acceptance check</strong> {_esc(item.get("acceptance_check", ""))}</p>
      {"".join(_finding_replay(sample, evidence, frames) for sample in item.get("anchors", []))}
      {contrary_section}
      {("<h4>Simulated opinions</h4>" + _items(item["opinions"])) if item.get("opinions") else ""}
      {"".join(_thread(thread, dispositions) for thread in linked)}
    </article>'''


def _comparisons(report: RoundReport) -> str:
    if not report.comparisons:
        return '<p class="note">No comparable earlier round is available.</p>'
    return _table(
        (
            "Baseline",
            "Comparable",
            "Recurring change",
            "Overall change",
            "Review triggers",
        ),
        [
            (
                _esc(f"{title} · Edition {comparison.previous_edition}"),
                "Yes" if comparison.comparable else "No",
                "—"
                if comparison.recurring_delta is None
                else f"{comparison.recurring_delta:+.2f}",
                "—"
                if comparison.overall_delta is None
                else f"{comparison.overall_delta:+.2f}",
                _items(comparison.review_reasons),
            )
            for title, comparison in report.comparisons.items()
        ],
    )


def render(
    output: Path,
    *,
    report: RoundReport,
    findings: list[dict],
    threads: list[dict],
    dispositions: list[dict],
    canvas: dict,
    qa: Path,
    sessions: Path,
    selected_archive: dict | None = None,
    walkthrough: dict | None = None,
) -> None:
    """Publish a portable page beside the referenced private workspace evidence."""
    manifest = CanvasManifest.model_validate(canvas)
    evidence = Evidence(output, qa, sessions)
    score = report.scores.overall
    completion = score.metrics.get("completion")
    build = report.build_ref or "Unreleased"
    qualification = (
        "Targets met"
        if report.qualifies
        else "Study incomplete"
        if not score.coverage_complete
        else "Review required"
    )
    finding_ids = {item["id"] for item in findings}
    goals = sorted({str(item.get("goal", "")) for item in findings if item.get("goal")})
    controls = (
        '<div class="filters">'
        '<label>Severity<select id="severity"><option value="">All</option><option>Critical</option><option>High</option><option>Medium</option><option>Low</option></select></label>'
        '<label>Device<select id="device"><option value="">All</option><option>Desktop</option><option>Mobile</option></select></label>'
        '<label>Status<select id="status"><option value="">All</option><option>Open</option><option>Resolved</option><option>Orphaned</option></select></label>'
        '<label>Goal<select id="goal"><option value="">All</option>'
        + "".join(f"<option>{_esc(goal)}</option>" for goal in goals)
        + '</select></label><output id="filter-count" aria-live="polite"></output></div>'
    )
    cards = "".join(
        _finding(item, manifest, evidence, threads, dispositions) for item in findings
    )
    unlinked = [
        _thread(thread, dispositions)
        for thread in threads
        if thread.get("finding_ref") not in finding_ids
    ]
    kpis = "".join(
        (
            _kpi("Weighted result", _score(score.aggregate), qualification),
            _kpi(
                "Verified completion",
                _score(completion.score) + "%"
                if completion and completion.score is not None
                else "Withheld",
                f"{completion.earned:.0f} of {completion.possible} eligible"
                if completion
                else "Evidence unavailable",
            ),
            _kpi(
                "Required attempts",
                f"{score.counted_assignments}/{score.expected_assignments}",
                f"{score.impressions} first impressions",
            ),
            _kpi(
                "Release QA",
                "Passed" if report.gate_passed else "Held",
                "Tested production build",
            ),
        )
    )
    limitations = report.limitations or [
        "Simulated evidence should be followed up with human research."
    ]
    adapter = (
        "Scripted simulation"
        if report.participant_adapter == "scripted"
        else "Model simulation"
    )
    heading = "Edit Profile research"
    description = "Review the exact screens and evidence from this Penny study."
    if walkthrough:
        heading = _esc(walkthrough["title"])
        description = f"Walkthrough · {len(walkthrough['order'])} steps. Select Present to follow the saved sequence."
    if selected_archive:
        heading = "Independent validation"
        description = (
            f"Reserved profiles tested {_esc(selected_archive['branch'])} / {selected_archive['number']:03d}. "
            "These results are separate from development. "
            f'<a href="{quote(os.path.relpath(selected_archive["board"], start=output))}">View the selected development study</a>'
        )
    page = f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src 'self' file:; media-src 'self' file:; base-uri 'none'; form-action 'none'">
<title>Penny · {heading}</title><style>{STYLE}</style></head>
<body>
<a class="skip" href="#main">Skip to the research report</a>
<header class="top"><div class="brand">penny<span>.</span></div><nav aria-label="Report sections">
<a href="#board">Board</a><a href="#findings">Findings</a><a href="#study">Study</a><a href="#quality">QA</a>
</nav><span class="private">Local review</span></header>
<main id="main">
<section class="hero" aria-labelledby="page-title"><div class="hero-text">
<p class="eyebrow">{_esc(adapter)} · {_esc(_label(report.kind))} {report.edition:02d}</p>
<h1 id="page-title">{heading}</h1>
<p>{description}</p>
</div><div class="build"><span>Production revision</span><code title="{_esc(build)}">{_esc(build[:12])}</code></div></section>
<div class="metrics">{kpis}</div>
<section id="board" aria-labelledby="board-title">
<div class="section-head"><div><p class="eyebrow">Tested and approved</p><h2 id="board-title">Research board</h2></div>
<span>{len(manifest.frames)} artboards</span></div>
{_board(manifest, evidence, findings, threads, walkthrough)}
<noscript><p class="note">Enable JavaScript to explore the artboards. Evidence, findings and metrics below remain available.</p></noscript>
</section>
<section id="findings" aria-labelledby="findings-title"><div class="section-head"><div><p class="eyebrow">Evidence to revision</p><h2 id="findings-title">Findings</h2></div><span>{len(findings)} recorded</span></div>
{controls if cards else '<p class="note">No evidence-backed findings were recorded.</p>'}
<div class="finding-grid">{cards}</div>
{("<h3>Other review threads</h3>" + "".join(unlinked)) if unlinked else ""}
{("<h3>Strengths to preserve</h3>" + _items(report.strengths)) if report.strengths else ""}
</section>
<section id="study" aria-labelledby="study-title"><div class="section-head"><div><p class="eyebrow">Locked study protocol</p><h2 id="study-title">Study results</h2></div><span>{_esc(adapter)}</span></div>
{_metrics(report)}
{_inference(report.inference)}
<h3>Task matrix</h3>{_sessions(report, evidence)}
{_judgments(report, evidence)}
<h3>Comparison</h3>{_comparisons(report)}
<h3>Limitations</h3>{_items(limitations)}</section>
<section id="quality" aria-labelledby="quality-title"><div class="section-head"><div><p class="eyebrow">Release evidence</p><h2 id="quality-title">Quality gates</h2></div></div>{_gates(report, evidence)}</section>
</main>
<footer>Private evidence from simulated sessions. Review decisions are recorded through the controller.</footer>
<script>{SCRIPT}</script>
</body></html>'''
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=output, delete=False
        ) as temporary:
            path = Path(temporary.name)
            temporary.write(page)
        path.replace(output / "index.html")
    finally:
        if path:
            path.unlink(missing_ok=True)
