from __future__ import annotations

import html
import json
import os
import tempfile
from collections import Counter
from pathlib import Path
from urllib.parse import quote, urlsplit

from .evaluation import RoundReport, Scorecard


def _escape(value: object) -> str:
    return html.escape(str(value), quote=True)


def _link(reference: str, label: str | None = None) -> str:
    parsed = urlsplit(reference)
    text = _escape(label or reference)
    if parsed.scheme or parsed.netloc or reference.startswith("/") or "\\" in reference:
        return text
    return f'<a href="{_escape(quote(reference, safe="/.-_~"))}">{text}</a>'


def _table(headers: tuple[str, ...], rows: list[tuple[str, ...]]) -> str:
    headings = "".join(f'<th scope="col">{_escape(header)}</th>' for header in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows
    )
    return f"<div class=table><table><thead><tr>{headings}</tr></thead><tbody>{body}</tbody></table></div>"


def _list(items: list[str]) -> str:
    return (
        "<ul>" + "".join(f"<li>{item}</li>" for item in items) + "</ul>"
        if items
        else ""
    )


def _points(value: float | None) -> str:
    return "Withheld" if value is None else f"{value:.2f}".rstrip("0").rstrip(".")


def _score(title: str, score: Scorecard) -> str:
    rows = [
        (
            _escape(name.capitalize()),
            f"{metric.earned:.4g} / {metric.possible}",
            _points(metric.score),
        )
        for name, metric in score.metrics.items()
    ]
    verdict = (
        "Met"
        if score.meets_targets
        else "Below target"
        if score.meets_targets is False
        else "Withheld"
    )
    return (
        f"<h3>{_escape(title)}</h3><p>Aggregate <strong>{_points(score.aggregate)}</strong>. "
        f"Completion and comprehension targets <strong>{verdict.lower()}</strong>. "
        f"{score.counted_assignments} of {score.expected_assignments} required assignments counted, "
        f"with {score.impressions} independent first impressions.</p>"
        + _table(("Metric", "Earned / possible", "Points"), rows)
        + _list([_escape(reason) for reason in score.missing])
    )


def _sessions(report: RoundReport) -> str:
    matrix = []
    attempts = {}
    for attempt in report.attempts:
        attempts.setdefault(attempt.result.assignment, []).append(attempt)
    for assignment in report.assignments:
        for attempt in attempts.get(assignment.id, [None]):
            if attempt is None:
                matrix.append(
                    (
                        _escape(assignment.scenario_id),
                        _escape(assignment.persona.name),
                        _escape(assignment.device),
                        _escape(assignment.cohort),
                        "",
                        "Missing",
                        "",
                        "",
                        "",
                    )
                )
                continue
            evidence = " · ".join(
                _link(ref, key.replace("_", " ").capitalize())
                for key, ref in attempt.artifacts.items()
            )
            if not evidence:
                evidence = " · ".join(
                    _link(ref, "Attempt record") for ref in attempt.result.event_refs
                )
            diagnostic = (
                f"<br>{_escape(attempt.diagnostic)}" if attempt.diagnostic else ""
            )
            matrix.append(
                (
                    _escape(assignment.scenario_id),
                    _escape(assignment.persona.name),
                    _escape(assignment.device),
                    _escape(assignment.cohort),
                    str(attempt.attempt),
                    f"{_escape(attempt.result.outcome)}{diagnostic}",
                    str(attempt.result.actions),
                    "Yes" if attempt.counted else "No",
                    evidence,
                )
            )
    totals = Counter(
        attempt.result.outcome for attempt in report.attempts if not attempt.counted
    )
    excluded = ", ".join(f"{count} {kind}" for kind, count in sorted(totals.items()))
    reviews = [
        (
            _escape(attempt.result.assignment),
            _escape(review.reviewer),
            "Matched" if review.offering else "Unmatched",
            "Matched" if review.audience else "Unmatched",
            _escape(", ".join(review.cues)),
            _escape(review.rationale),
        )
        for attempt in report.attempts
        for review in attempt.impression_reviews
    ]
    return (
        (
            _table(
                (
                    "Task",
                    "Profile",
                    "Device",
                    "Cohort",
                    "Attempt",
                    "Outcome",
                    "Actions",
                    "Counted",
                    "Evidence",
                ),
                matrix,
            )
            if matrix
            else "<p>No browser assignments were available.</p>"
        )
        + (
            f"<p>Uncounted attempts include {_escape(excluded)}.</p>"
            if excluded
            else ""
        )
        + (
            "<h3>Independent first-impression reviews</h3>"
            + _table(
                ("Assignment", "Reviewer", "Offering", "Audience", "Cues", "Rationale"),
                reviews,
            )
            if reviews
            else ""
        )
    )


def _findings(report: RoundReport) -> str:
    changes = {change.finding_ref: change for change in report.dispositions}
    blocks = []
    for finding in report.findings:
        change = changes.get(finding.id)
        linked = " · ".join(_link(ref, Path(ref).name) for ref in finding.evidence)
        blocks.append(
            f'<article id="{_escape(finding.id)}"><h3>{_escape(finding.observation)}</h3>'
            f"<p>{_escape(finding.severity.capitalize())} severity, {_escape(finding.confidence)} confidence, "
            f"{finding.affected} of {finding.eligible} affected. Category {_escape(finding.category)}. "
            f"Owner {_escape(finding.owner)}.</p><p>{linked}</p>"
            + (
                f"<p>Screens {_escape(', '.join(finding.screens))}.</p>"
                if finding.screens
                else ""
            )
            + (
                "<h4>Simulated interview responses</h4>"
                + _list([_escape(opinion) for opinion in finding.opinions])
                if finding.opinions
                else ""
            )
            + f"<p><strong>Acceptance check.</strong> {_escape(finding.acceptance_check)}</p>"
            + (
                f"<p><strong>Scripted designer response, {_escape(change.response)}.</strong> {_escape(change.rationale)} "
                f"{_escape(change.proposal or '')}</p>"
                if change
                else ""
            )
            + "</article>"
        )
    return (
        "".join(blocks)
        if blocks
        else "<p>No actionable issues were identified in the available evidence.</p>"
    )


def _gates(report: RoundReport) -> str:
    if report.gates is None:
        return "<p>No pinned release gate evidence was available.</p>"
    groups = (
        ("Mandatory release checks", report.gates.checks),
        ("Applicable accessibility checks", report.accessibility),
    )
    sections = []
    for title, checks in groups:
        rows = [
            (
                _escape(check.key),
                _escape(check.result),
                _escape(check.reason),
                " · ".join(_link(ref, Path(ref).name) for ref in check.evidence),
            )
            for check in checks
        ]
        if rows:
            sections.append(
                f"<h3>{title}</h3>"
                + _table(("Check", "Result", "Evidence summary", "Artifacts"), rows)
            )
    return "".join(sections) + _list(
        [_escape(blocker) for blocker in report.gates.open_blockers]
    )


def _comparisons(report: RoundReport) -> str:
    blocks = []
    for name, comparison in report.comparisons.items():
        summary = "Comparable" if comparison.comparable else "Incomparable"
        if comparison.recurring_delta is not None:
            summary += (
                f". Recurring change {_points(comparison.recurring_delta)} points"
            )
        if comparison.overall_delta is not None:
            summary += f". Overall change {_points(comparison.overall_delta)} points"
        blocks.append(
            f"<p>{_escape(name.capitalize())} {comparison.previous_edition:03d}. {_escape(summary)}.</p>"
            + _list([_escape(reason) for reason in comparison.review_reasons])
        )
    return (
        "".join(blocks)
        if blocks
        else "<p>No comparable previous report was provided.</p>"
    )


_STYLE = """
:root{color-scheme:light;background:#f5f5ed;color:#21281f;font-family:system-ui,sans-serif;line-height:1.55}
body{max-width:1120px;margin:auto;padding:48px 28px 64px}
header{border-bottom:3px solid #303c29;margin-bottom:42px;padding-bottom:16px}
h1,h2,h3,h4{line-height:1.22} h1{font-family:Georgia,serif;font-size:clamp(2.6rem,7vw,5rem);font-weight:normal;margin:0 0 6px}
h2{margin-top:42px} h3{margin-top:26px} article{border-top:1px solid #aeb7a7;margin-top:24px}
a{color:#23502e;text-underline-offset:3px} .table{overflow:auto} table{border-collapse:collapse;width:100%;background:#fffff9}
td,th{border-bottom:1px solid #d0d8cb;padding:10px;text-align:left;vertical-align:top} th{background:#e6ebdf}
code{overflow-wrap:anywhere} @media(max-width:670px){body{padding:24px 16px}table{min-width:500px}}
"""


def _render(report: RoundReport) -> str:
    kind = "Holdout validation" if report.kind == "validation" else "Study report"
    title = f"{kind} {report.edition:03d}"
    if report.qualifies:
        verdict = "Passed the qualification criteria"
    elif report.scores.overall.meets_targets is None or not report.gate_passed:
        verdict = "Incomplete qualification evidence"
    elif report.scores.overall.meets_targets is False:
        verdict = "Below target"
    else:
        verdict = "Review required"
    sections = [_score("Overall", report.scores.overall)]
    for name in ("recurring", "fresh", "holdout"):
        scorecard = getattr(report.scores, name)
        if scorecard is not None:
            sections.append(_score(name.capitalize(), scorecard))
    build = (
        f"<p>Build <code>{_escape(report.build_ref)}</code></p>"
        if report.build_ref
        else ""
    )
    return (
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{_escape(title)}</title><style>{_STYLE}</style><body><main><header>"
        f"<h1>{_escape(title)}</h1><p><strong>{_escape(verdict)}</strong>.</p>{build}</header>"
        + _list([_escape(item) for item in report.limitations + report.exclusions])
        + '<p><a href="report.json">Study data</a> · <a href="dispositions.json">Designer responses</a></p>'
        + "<section><h2>Task matrix</h2>"
        + _sessions(report)
        + "</section>"
        + "<section><h2>Scores</h2>"
        + "".join(sections)
        + "</section>"
        + "<section><h2>Build gates</h2>"
        + _gates(report)
        + "</section>"
        + "<section><h2>Findings and revision brief</h2>"
        + _findings(report)
        + "</section>"
        + "<section><h2>Strengths to preserve</h2>"
        + (
            _list([_escape(strength) for strength in report.strengths])
            or "<p>No strengths were established from counted outcomes.</p>"
        )
        + "</section><section><h2>Comparisons</h2>"
        + _comparisons(report)
        + "</section></main></body></html>"
    )


def _replace(path: Path, contents: str) -> None:
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def write_round_report(report: RoundReport, directory: str | Path) -> Path:
    directory = Path(directory)
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    _replace(directory / "report.json", report.model_dump_json(indent=2) + "\n")
    _replace(
        directory / "dispositions.json",
        json.dumps(
            [change.model_dump(mode="json") for change in report.dispositions],
            indent=2,
        )
        + "\n",
    )
    path = directory / "report.html"
    _replace(path, _render(report))
    return path
