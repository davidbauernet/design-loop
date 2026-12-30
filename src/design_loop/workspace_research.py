"""Score a released Penny workspace and derive a brief from its sealed evidence."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from os.path import relpath
from pathlib import Path
from typing import TYPE_CHECKING

from . import contracts, evaluation, research, workspace_history
from .canvas import CanvasManifest
from .evaluation import Assignment, AttemptRecord, FindingRecord, RoundReport
from .models import FidelityReport, GateCheck, Nonnegative, Record, Text
from .storage import ConflictError, IntegrityError

if TYPE_CHECKING:
    from .workspace import Workspace


class FindingAnchor(Record):
    assignment_id: Text
    session_id: Text
    event_index: Nonnegative
    event_ref: Text
    screenshot_ref: Text
    video_ref: Text | None
    trace_ref: Text | None
    interview_ref: Text | None
    frame_id: Text
    point: tuple[Nonnegative, Nonnegative] | None


class WorkspaceFinding(contracts.ResearchFinding):
    id: Text
    screens: list[Text]
    opinions: list[Text]
    recommendation: Text
    anchors: list[FindingAnchor]
    contrary: list[FindingAnchor]


def _locked_development(c: Workspace, assignments: list[Assignment]) -> None:
    saved = c.read("roster", str(c.iteration["number"]))
    if saved is None or assignments != c.panel(c.iteration):
        raise ConflictError("synthesis requires the locked development roster")
    cohorts = {"recurring": set(), "fresh": set()}
    for assignment in assignments:
        if assignment.cohort not in cohorts:
            raise ConflictError("holdout profiles cannot enter development synthesis")
        cohorts[assignment.cohort].add(assignment.profile_id)
    if any(
        len(profiles) != getattr(c.config.panel, name)
        for name, profiles in cohorts.items()
    ):
        raise ConflictError(
            "development roster does not match the configured cohort sizes"
        )


def _qa_inputs(c: Workspace, archive=None):
    def read(kind):
        return archive[kind] if archive else c.read(kind, c.iid)

    release = read("readonly_qa" if c.config.mode == "research_only" else "release")
    saved = read("qa_receipt")
    if (
        not release
        or not saved
        or release["report"]
        != (archive["refs"]["fidelity"] if archive else c.doc("fidelity")["id"])
    ):
        raise ConflictError("synthesis requires a released, measured candidate")
    fidelity = contracts.FidelityReport.model_validate(read("fidelity"))
    details = saved["details"]
    summary = saved["summary"]
    binding = details["binding"]
    required = evaluation.REQUIRED_GATE_KEYS
    if (
        not fidelity.passed
        or not fidelity.covers(required)
        or len(fidelity.checks) != len(required)
        or fidelity.build_ref != release["commit"]
        or fidelity.design_ref != binding["design_ref"]
        or release["gates"] != {check.key: check.result for check in fidelity.checks}
        or any(
            release.get(key) != summary.get(key)
            for key in (
                "number",
                "commit",
                "prototype",
                "report",
                "qa_session",
                "build_digest",
                "qa_path",
            )
        )
        or binding["qa_session"] != release["qa_session"]
    ):
        raise IntegrityError(
            "release gate receipt disagrees with the measured candidate"
        )
    # The shared scorer expects the legacy name for the approved design digest.
    gates = FidelityReport(
        build_ref=fidelity.build_ref,
        snapshot=binding["design_snapshot"],
        checks=fidelity.checks,
        open_blockers=fidelity.open_blockers,
    )
    directory = c.ledger.artifacts.resolve(release["qa_path"])
    raw = research._artifact_json(research._evidence_file(directory, "result.json"))
    checks = [GateCheck.model_validate(item) for item in raw["accessibility_checks"]]
    receipt = {
        "binding": binding,
        "gates": gates.model_dump(),
        "accessibility": [check.model_dump() for check in checks],
        "reference_approval": details["approval"],
        "evidence": details["evidence"],
    }
    return release, directory, gates, checks, receipt


def _frames(manifest: CanvasManifest) -> dict[tuple[str, str], str]:
    indexed = {}
    for frame in manifest.frames:
        if frame.state not in {"signed-in", "editing"}:
            continue
        # The React app uses account.* in data-screen and the canvas
        # registry uses profile.* for account subsection keys.
        screen = frame.screen
        if screen.startswith("profile."):
            screen = "account." + screen.removeprefix("profile.")
        key = (frame.device, screen)
        if key in indexed:
            raise IntegrityError("approved screen is ambiguous on this device")
        indexed[key] = frame.id
    return indexed


def _project_ref(root: Path, directory: Path, name: str) -> str:
    path = research._evidence_file(directory, name)
    if not path.is_relative_to(root):
        raise IntegrityError("finding evidence must remain inside the project")
    return path.relative_to(root).as_posix()


def _anchor(
    root: Path,
    output: Path,
    frames: dict[tuple[str, str], str],
    receipt: research.BrowserReceipt,
    *,
    editor: bool,
    first: bool = False,
) -> FindingAnchor:
    bound = receipt.binding
    directory = research.attempt_directory(output, bound)
    assets = receipt.artifact_paths
    capture = receipt.capture or {}
    events = [
        (index, item)
        for index, item in enumerate(receipt.events, 1)
        if (bound.device, item["screen"]) in frames
    ]
    if editor:
        preferred = [
            (index, item)
            for index, item in events
            if item["screen"] == research.PILOT_EDITOR_SCREEN
        ]
        events = preferred or events
    if events:
        index, event = events[0 if first else -1]
        screen = event["screen"]
        screenshot = event["after"]
        # Click and hover coordinates describe the pre-action screenshot. Keep
        # its point only when that screenshot shows the same semantic frame.
        prior = (
            receipt.events[index - 2]["screen"]
            if index > 1
            else capture.get("start_screen")
        )
        if prior == screen and event["action"] in {"click", "hover"}:
            point = (event["x"], event["y"])
            screenshot = event["before"]
        else:
            point = None
        event_file = assets["events"]
    else:
        index, point = 0, None
        screen = capture.get("start_screen")
        screenshot = assets["initial"]
        event_file = assets.get("terminal") or assets["capture"]
    frame = frames.get((bound.device, screen))
    if frame is None:
        raise IntegrityError("recorded screen has no corresponding approved frame")

    def ref(key: str) -> str | None:
        return _project_ref(root, directory, assets[key]) if key in assets else None

    return FindingAnchor(
        assignment_id=bound.assignment,
        session_id=bound.session,
        event_index=index,
        event_ref=_project_ref(root, directory, event_file),
        screenshot_ref=_project_ref(root, directory, screenshot),
        video_ref=ref("video"),
        trace_ref=ref("trace"),
        interview_ref=ref("interview"),
        frame_id=frame,
        point=point,
    )


def _legacy(finding: WorkspaceFinding, output: Path, root: Path) -> FindingRecord:
    body = finding.model_dump(include=set(FindingRecord.model_fields))
    body["evidence"] = [relpath(root / path, output) for path in finding.evidence]
    return FindingRecord.model_validate(body)


def _brief(
    assignments: Sequence[Assignment],
    attempts: Sequence[AttemptRecord],
    receipts: dict[tuple[str, int], research.BrowserReceipt],
    frames: dict[tuple[str, str], str],
    root: Path,
    output: Path,
    build_ref: str,
) -> tuple[list[WorkspaceFinding], list[str]]:
    by_id = {assignment.id: assignment for assignment in assignments}
    scenarios: dict[str, list[AttemptRecord]] = defaultdict(list)
    for attempt in attempts:
        assignment = by_id[attempt.result.assignment]
        if assignment.scenario.required:
            scenarios[assignment.scenario_id].append(attempt)
    findings = []
    strengths = []

    def profiles(items: Sequence[AttemptRecord]) -> set[str]:
        return {by_id[item.result.assignment].profile_id for item in items}

    def receipt(item: AttemptRecord) -> research.BrowserReceipt:
        return receipts[(item.result.assignment, item.attempt)]

    for scenario, items in sorted(scenarios.items()):
        goal = by_id[items[0].result.assignment].scenario.goal
        counted = [item for item in items if item.counted]
        reached = [
            item
            for item in counted
            if set(by_id[item.result.assignment].scenario.destinations)
            <= set(item.destinations)
        ]
        verified = [item for item in counted if item.result.outcome == "verified"]
        defects = [item for item in items if item.result.outcome == "prototype_defect"]
        if verified:
            strengths.append(
                f"In {scenario}, {len(profiles(verified))} distinct scripted profiles "
                "saved the requested title, retained the employer and passed the reload check."
            )

        missed = [item for item in counted if item not in reached]
        unsuccessful = [item for item in reached if item not in verified]
        for key, affected, contrary in (
            ("destination-missed", missed, reached),
            ("outcome-unverified", unsuccessful, verified),
        ):
            if not affected:
                continue
            discovery = key == "destination-missed"
            opinions = [item.interview.confusion for item in affected if item.interview]
            anchors = [
                _anchor(root, output, frames, receipt(item), editor=not discovery)
                for item in affected
            ]
            counterexamples = [
                _anchor(root, output, frames, receipt(item), editor=True, first=True)
                for item in contrary
            ]
            count = len(profiles(affected))
            evidence = list(
                dict.fromkeys(
                    ref
                    for anchor in anchors
                    for ref in (
                        anchor.event_ref,
                        anchor.screenshot_ref,
                        anchor.interview_ref,
                    )
                    if ref is not None
                )
            )
            findings.append(
                WorkspaceFinding(
                    id=f"{scenario}.{key}",
                    build_ref=build_ref,
                    frame_ids=list(
                        dict.fromkeys(anchor.frame_id for anchor in anchors)
                    ),
                    goal=goal,
                    observation=(
                        "The required editor was never visited in these counted attempts."
                        if discovery
                        else "The editor was reached, but the saved fixture did not verify the requested title."
                    ),
                    category=(
                        "copy"
                        if opinions
                        and all("labels" in text.casefold() for text in opinions)
                        else "architecture"
                    )
                    if discovery
                    else "simulation",
                    affected=count,
                    eligible=len(profiles(counted)),
                    severity="high" if count >= 2 else "medium",
                    confidence="high" if count >= 2 else "medium",
                    owner="designer" if discovery else "researcher",
                    evidence=evidence,
                    acceptance_check=(
                        "Count unassisted visits to Professional Information for every eligible task in the retest."
                        if discovery
                        else "Verify the requested title and unchanged employer after reload for every successful retest attempt."
                    ),
                    screens=sorted(
                        {screen for item in affected for screen in item.screens}
                    ),
                    opinions=opinions,
                    recommendation=(
                        "Test clearer section wording while preserving the account layout and compare unassisted discovery."
                        if discovery
                        else "Retest title confirmation separately to distinguish interface friction from the scripted wrong entry."
                    ),
                    anchors=anchors,
                    contrary=counterexamples,
                )
            )

        if defects:
            findings.append(
                WorkspaceFinding(
                    id=f"{scenario}.prototype-defect",
                    build_ref=build_ref,
                    frame_ids=[],
                    goal=goal,
                    observation="The browser reported a prototype defect during a required journey.",
                    category="implementation",
                    affected=len(profiles(defects)),
                    eligible=len(profiles([*counted, *defects])),
                    severity="critical",
                    confidence="medium",
                    owner="engineer",
                    evidence=[
                        _project_ref(
                            root,
                            research.attempt_directory(output, receipt(item).binding),
                            "result.json",
                        )
                        for item in defects
                    ],
                    acceptance_check="Confirm the required journey passes QA and completes on a fresh released build.",
                    screens=[],
                    opinions=[],
                    recommendation="Inspect the recorded defect and retest any affected journey after repair.",
                    anchors=[],
                    contrary=[],
                )
            )
    ordered = evaluation.sort_findings(
        [_legacy(item, output, root) for item in findings]
    )
    by_key = {item.id: item for item in findings}
    return [by_key[item.id] for item in ordered], strengths


def synthesize(
    c: Workspace,
    assignments: list[Assignment],
    evidence: dict[str, list[dict]],
    output: Path,
    *,
    validation=None,
) -> tuple[RoundReport, list[dict]]:
    """Recompute one development or independent validation report without writing files."""
    if validation is None:
        _locked_development(c, assignments)
    elif (
        assignments != c.panel(c.iteration, holdout=True)
        or not assignments
        or any(a.cohort != "holdout" for a in assignments)
    ):
        raise ConflictError("validation requires the locked holdout roster")
    if c.config.agent_adapter != "scripted":
        raise ConflictError("workspace synthesis currently requires scripted fixtures")
    root = c.root.resolve()
    output = output.absolute()
    if output.resolve() != output or not output.is_relative_to(root):
        raise IntegrityError("round evidence path must remain inside the project")
    release, qa_directory, gates, checks, qa_receipt = _qa_inputs(c, validation)
    canvas = validation["canvas"] if validation else c.read("canvas", c.iid)
    frames = _frames(CanvasManifest.model_validate(canvas))
    records: list[WorkspaceFinding] = []

    def summarize(roster, attempts, gates):
        receipts = {
            (assignment_id, index): research.BrowserReceipt.model_validate(
                item["receipt"]
            )
            for assignment_id, items in evidence.items()
            for index, item in enumerate(items, 1)
        }
        findings, strengths = _brief(
            roster, attempts, receipts, frames, root, output, release["commit"]
        )
        records.extend(findings)
        return [_legacy(finding, output, root) for finding in findings], strengths, []

    study = c.study
    if c.config.mode == "research_only":
        from .workspace_readonly import scoped_study

        study = scoped_study(c)
    report = research.run_round(
        assignments=assignments,
        evidence=evidence,
        study=study,
        config=c.config,
        gates=gates,
        accessibility=checks,
        output_dir=output,
        edition=validation["number"] if validation else c.iteration["number"],
        **(
            {}
            if validation or c.config.mode == "research_only"
            else workspace_history.comparisons(c)
        ),
        run_id=c.rid,
        iteration_id=validation["iteration"] if validation else c.iid,
        build_ref=release["commit"],
        build_digest=release["build_digest"],
        kind="validation" if validation else "iteration",
        qa_receipt=qa_receipt,
        qa_directory=qa_directory,
        summarize=summarize,
        write_report=False,
        capture_interrupted=True,
    )
    return report, [finding.model_dump(mode="json") for finding in records]
