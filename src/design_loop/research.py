from __future__ import annotations

import hashlib
import json
import re
import struct
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from hashlib import file_digest
from os.path import relpath
from pathlib import Path, PurePosixPath
from typing import Annotated, Any, Literal
from uuid import NAMESPACE_URL, uuid5
from zipfile import is_zipfile

from pydantic import Field

from . import qa_traces
from .config import BriefInput, RunConfig, StudyInput
from .evaluation import (
    ACCESSIBILITY_KEYS,
    REQUIRED_GATE_KEYS,
    Assignment,
    AttemptRecord,
    FindingRecord,
    FirstImpression,
    ImpressionReview,
    Interview,
    RoundReport,
    assign_counted_attempts,
    compare_rounds,
    impression_needs_review,
    score_round,
    sort_findings,
)
from .models import (
    VALID_OUTCOMES,
    DesignChange,
    FidelityReport,
    GateCheck,
    Outcome,
    ParticipantAction,
    Persona,
    Positive,
    Record,
    SessionResult,
    Text,
)
from .reports import write_round_report

PILOT_CHECK = "profile.title.persisted"
PILOT_DESTINATION = "profile.professional.editor"
PILOT_EDITOR_SCREEN = "account.professional.editor"
StudyKind = Literal["iteration", "validation"]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class SessionBinding(Record):
    run: Text
    iteration: Text
    build_ref: Text
    build_digest: Digest
    assignment: Text
    profile: Text
    scenario: Text
    device: Text
    attempt: Positive
    session: Text
    kind: StudyKind
    adapter: Literal["scripted", "sdk", "host"]


class BrowserReceipt(Record):
    binding: SessionBinding
    outcome: Outcome
    actions: Annotated[int, Field(ge=0, strict=True)]
    events: list[dict[str, Any]]
    proof: dict[str, Any] | None = None
    first_impression: FirstImpression | None = None
    interview: Interview | None = None
    terminal: dict[str, Any] | None = None
    capture: dict[str, Any] | None = None
    destinations: list[Text] = Field(default_factory=list)
    destination_seen: bool | None = None
    artifact_paths: dict[Text, Text] = Field(default_factory=dict)
    environment: dict[str, Any] | None = None
    error: Text | None = None


class _GeneratedHoldoutOverlap(ValueError):
    """A generated validation edition collides with an approved development profile."""


HABITS = (
    ("Scans headings", "Moves on after an unexpected detour", "impatient"),
    ("Reads supporting text", "Checks the meaning of nearby labels", "deliberate"),
    ("Explores unfamiliar menus", "Uses familiar browser controls", "confident"),
    (
        "Pauses at account changes",
        "Looks for confirmation before continuing",
        "reassurance-seeking",
    ),
    (
        "Tries the most familiar option first",
        "Returns to the previous view when uncertain",
        "goal-directed",
    ),
    ("Checks one view at a time", "Revisits wording after an error", "methodical"),
)
EXPERTISE = (
    "uses many self-service sites",
    "has used a few account portals",
    "manages most accounts online",
)
TRUST = (
    "expects clear feedback",
    "looks for a recognizable account context",
    "trusts a clear confirmation",
)
PRICE = (
    "avoids unexpected fees",
    "will compare costs for an ongoing commitment",
    "checks that basic account changes are free",
)
ABANDONMENT = (
    "Repeated dead ends",
    "Unclear consequences for an account change",
    "No confirmation after trying again",
)


def _stable_id(*parts: object) -> str:
    return str(
        uuid5(
            NAMESPACE_URL, json.dumps(parts, separators=(",", ":"), ensure_ascii=False)
        )
    )


def _digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode()
    ).hexdigest()


def _persona(
    brief: BriefInput, cohort: str, edition: int, slot: int, device: str
) -> Persona:
    offset = {"recurring": 0, "fresh": 12, "holdout": 120}[cohort]
    index = offset + (edition - 1) * 23 + slot
    scanning, navigation, patience = HABITS[index % len(HABITS)]
    motivation = brief.product.user_goals[(index // 2) % len(brief.product.user_goals)]
    group = brief.product.audience[index % len(brief.product.audience)]
    return Persona(
        name=f"Profile {index + 1}",
        motivation=motivation,
        background=f"One plausible prospective user from this audience group: {group}",
        habits=[scanning, navigation],
        expertise=EXPERTISE[(index // 6) % len(EXPERTISE)],
        patience=patience,
        trust=TRUST[(index // 18) % len(TRUST)],
        price_sensitivity=PRICE[(index // 54) % len(PRICE)],
        device=device,
        abandonment=[ABANDONMENT[(index // 162 + slot) % len(ABANDONMENT)]],
        evidence=[
            "Behavioral traits inferred from the audience brief for this synthetic profile."
        ],
    )


def _behavior(persona: Persona) -> str:
    comparable = persona.model_dump(exclude={"name", "device", "evidence"})
    for key, value in comparable.items():
        if isinstance(value, list):
            comparable[key] = sorted(
                " ".join(item.casefold().split()) for item in value
            )
        else:
            comparable[key] = " ".join(value.casefold().split())
    return _digest(comparable)


def make_panel(
    brief: BriefInput,
    study: StudyInput,
    config: RunConfig,
    *,
    iteration: int = 1,
    holdout: bool = False,
    validation: int = 1,
    run_key: str = "",
    development: Sequence[Assignment] | None = None,
) -> list[Assignment]:
    if iteration < 1 or validation < 1:
        raise ValueError("panel editions must be positive")
    devices = list(study.required_devices or config.devices)
    if not devices or not set(devices).issubset(config.devices):
        raise ValueError("study devices must match the configured devices")
    if any(
        scenario.outcome_check != PILOT_CHECK for scenario in study.scenarios.values()
    ):
        raise ValueError("unknown trusted outcome check")
    for scenario in study.scenarios.values():
        if set(scenario.destinations) != {PILOT_DESTINATION}:
            raise ValueError(
                "scenario destinations must use the trusted screen registry"
            )
        if re.match(
            r"^(?:click|tap|press|select|open|choose|navigate to)\b",
            scenario.goal,
            re.IGNORECASE,
        ):
            raise ValueError(
                "public scenario goal must avoid instructions to use a specific path"
            )
    cohorts = ("holdout",) if holdout else ("recurring", "fresh")
    fixtures = {
        (item.cohort, item.edition, item.slot): (key, item.persona)
        for key, item in study.profile_fixtures.items()
    }
    fingerprint = _digest(brief.product.model_dump(mode="json"))
    if holdout and development is None:
        development = [
            assignment
            for number in range(1, max(iteration, config.max_iterations) + 1)
            for assignment in make_panel(brief, study, config, iteration=number)
        ]
    development_ids = {item.profile_id for item in development or ()}
    development_behaviors = {_behavior(item.persona) for item in development or ()}
    seen_behaviors: set[str] = set()
    seen_ids: set[str] = set()
    assignments: list[Assignment] = []
    for cohort in cohorts:
        cohort_edition = (
            1
            if cohort == "recurring"
            else validation
            if cohort == "holdout"
            else iteration
        )
        for slot in range(getattr(config.panel, cohort)):
            device = devices[slot % len(devices)]
            fixture = fixtures.get(
                (cohort, None if cohort == "recurring" else cohort_edition, slot)
            )
            if fixture is not None:
                profile_id, persona = fixture
                if persona.device != device:
                    raise ValueError(
                        f"profile fixture {profile_id} does not match its allocated device"
                    )
            else:
                profile_id = _stable_id(
                    "design-loop-persona",
                    fingerprint,
                    cohort,
                    cohort_edition,
                    slot,
                    device,
                )
                persona = _persona(brief, cohort, cohort_edition, slot, device)
            behavior = _behavior(persona)
            if behavior in seen_behaviors or profile_id in seen_ids:
                raise ValueError("duplicate behavior profile")
            if holdout and (
                behavior in development_behaviors or profile_id in development_ids
            ):
                if fixture is not None:
                    raise ValueError(
                        "holdout behavioral profile overlaps the development roster"
                    )
                raise _GeneratedHoldoutOverlap(
                    "holdout behavioral profile overlaps the development roster"
                )
            seen_behaviors.add(behavior)
            seen_ids.add(profile_id)
            for scenario_id, scenario in study.scenarios.items():
                assignment_id = _stable_id(
                    "design-loop-assignment",
                    run_key,
                    iteration,
                    validation,
                    profile_id,
                    scenario_id,
                    device,
                )
                assignments.append(
                    Assignment(
                        id=assignment_id,
                        profile_id=profile_id,
                        persona=persona,
                        cohort=cohort,
                        device=device,
                        scenario_id=scenario_id,
                        scenario=scenario,
                        slot=slot,
                    )
                )
    return assignments


def _past_profiles(controller, *, holdout_only=False) -> tuple[set[str], set[str]]:
    # Locked rosters are append-only and retain profiles reserved before an interrupted run.
    profiles: set[str] = set()
    behaviors: set[str] = set()
    for record in controller.db.execute(
        """SELECT d.body FROM documents d JOIN runs r ON r.id=d.run
           JOIN branches b ON b.id=r.branch WHERE b.project=? AND d.kind='roster'
           AND (?=0 OR d.logical_key='holdout')""",
        (controller.pid, holdout_only),
    ):
        for item in json.loads(record["body"]):
            assignment = Assignment.model_validate(item)
            profiles.add(assignment.profile_id)
            behaviors.add(_behavior(assignment.persona))
    # Older pilot ledgers can lack a roster document but retain their assigned persona.
    for record in controller.db.execute(
        """SELECT d.body FROM assignments a JOIN documents d ON d.id=a.persona
           JOIN runs r ON r.id=d.run JOIN branches b ON b.id=r.branch
           WHERE b.project=? AND (?=0 OR a.cohort='holdout')""",
        (controller.pid, holdout_only),
    ):
        behaviors.add(_behavior(Persona.model_validate_json(record["body"])))
    return profiles, behaviors


def check_development_panel(controller, panel: Sequence[Assignment]) -> None:
    profiles, behaviors = _past_profiles(controller, holdout_only=True)
    if any(
        item.profile_id in profiles or _behavior(item.persona) in behaviors
        for item in panel
    ):
        raise ValueError(
            "development roster overlaps a previously reserved holdout profile"
        )


def reserve_holdout(controller, iteration: int, development_panels) -> list[Assignment]:
    """Select an unused matched panel. The caller commits its roster under the project lease."""
    profiles, behaviors = _past_profiles(controller)
    development = [item for panel in development_panels.values() for item in panel]
    for validation in range(1, 10_001):
        try:
            panel = make_panel(
                controller.brief,
                controller.study,
                controller.config,
                iteration=iteration,
                holdout=True,
                validation=validation,
                run_key=controller.rid,
                development=development,
            )
        except _GeneratedHoldoutOverlap:
            continue
        if all(
            item.profile_id not in profiles and _behavior(item.persona) not in behaviors
            for item in panel
        ):
            return panel
    raise ValueError(
        "the project has no unused holdout profiles with the required coverage"
    )


def public_profile(assignment: Assignment) -> dict[str, Any]:
    """Project only profile details. The transport adds the neutral URL and viewport."""
    return assignment.persona.model_dump(exclude={"evidence"}, mode="json")


def public_goal(assignment: Assignment) -> dict[str, Any]:
    """Disclose this packet only after the first impression has been saved."""
    return {
        "goal": assignment.scenario.goal,
        "inputs": dict(assignment.scenario.synthetic_inputs),
    }


def scripted_inputs(assignment: Assignment, edition: int) -> dict[str, Any]:
    """Deterministic pilot responses kept inside the trusted fixture runner."""
    first_round = edition == 1 and assignment.cohort != "holdout"
    script = "success"
    if first_round and assignment.cohort == "fresh" and assignment.slot < 2:
        script = ("abandon", "fail")[assignment.slot]
    offering = "Personal budgeting"
    audience = (
        "People managing their own finances"
        if script != "abandon"
        else "Small business owners"
    )
    noticed = ["Budget summary", "Account entry point"] if script == "success" else []
    impression = FirstImpression(
        offering=offering,
        audience=audience,
        first_action="I would look at the overview to get my bearings.",
        noticed=noticed,
    )
    interview = Interview(
        helped="The account controls were visible on the dashboard.",
        confusion={
            "success": "I found the place to update my job title.",
            "abandon": "The section labels did not tell me where to change my position.",
            "fail": "I reached the job details but did not realize I had entered the wrong title.",
        }[script],
        needed="Confirmation that my other account details would stay as they were.",
        would_continue=script != "abandon",
        trust_rating=4 + int(not first_round and assignment.slot % 2 == 0),
    )
    return {
        "script": script,
        "first_impression": impression.model_dump(),
        "interview": interview.model_dump(),
    }


def _evidence_file(directory: Path, name: str) -> Path:
    relative = PurePosixPath(name)
    if (
        relative.is_absolute()
        or not relative.parts
        or ".." in relative.parts
        or str(relative) != name
        or "\\" in name
        or ":" in name
    ):
        raise ValueError(f"invalid evidence path: {name}")
    path = directory.joinpath(*relative.parts)
    if (
        not path.resolve().is_relative_to(directory.absolute())
        or path.resolve() != path.absolute()
    ):
        raise ValueError(f"evidence path crosses a symbolic link: {name}")
    if not path.is_file() or path.stat().st_size == 0:
        raise ValueError(f"required evidence is missing or empty: {name}")
    return path


def evidence_digests(directory: Path, files: Sequence[str]) -> dict[str, str]:
    evidence = {}
    for name in sorted(set(files)):
        with _evidence_file(directory, name).open("rb") as stream:
            evidence[name] = file_digest(stream, "sha256").hexdigest()
    return evidence


def _artifact_json(path: Path, size_limit: int = 2_000_000) -> Any:
    if not path.is_file() or path.stat().st_size > size_limit:
        raise ValueError(f"JSON evidence file is missing or too large: {path.name}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError) as exc:
        raise ValueError(f"JSON evidence could not be read: {path.name}") from exc


def _proof_matches(proof: dict[str, Any]) -> bool:
    return (
        proof.get("verified") is True
        and proof.get("reloaded") is True
        and proof.get("title") == "Product Designer"
        and proof.get("starting_title") == "Analyst"
        and proof.get("employer") == proof.get("starting_employer") == "Juniper Studio"
    )


def session_binding(
    assignment,
    *,
    run,
    iteration,
    build_ref,
    build_digest,
    attempt,
    session,
    kind,
    adapter,
):
    return SessionBinding(
        run=run,
        iteration=iteration,
        build_ref=build_ref,
        build_digest=build_digest,
        assignment=assignment.id,
        profile=assignment.profile_id,
        scenario=assignment.scenario_id,
        device=assignment.device,
        attempt=attempt,
        session=session,
        kind=kind,
        adapter=adapter,
    )


def attempt_directory(output_dir: Path, binding: SessionBinding) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", binding.assignment):
        raise ValueError("invalid assignment directory")
    return (
        output_dir.parent
        / "sessions"
        / binding.assignment
        / f"attempt-{binding.attempt}"
    )


def _check_media(path: Path, viewport: tuple[int, int] | None = None) -> None:
    with path.open("rb") as stream:
        signature = stream.read(24)
    if path.suffix == ".png" and (
        len(signature) != 24
        or not signature.startswith(b"\x89PNG\r\n\x1a\n")
        or signature[12:16] != b"IHDR"
        or (viewport is not None and struct.unpack(">II", signature[16:24]) != viewport)
    ):
        raise ValueError(f"invalid screenshot: {path.name}")
    if path.suffix == ".webm" and not signature.startswith(b"\x1a\x45\xdf\xa3"):
        raise ValueError(f"invalid browser video: {path.name}")
    if path.suffix == ".zip" and not is_zipfile(path):
        raise ValueError(f"invalid Playwright trace: {path.name}")


def _session_artifacts(
    receipt: BrowserReceipt, directory: Path, config: RunConfig, start_path: str
) -> tuple[set[str], list[str]]:
    files = receipt.artifact_paths
    required = {
        "binding",
        "capture",
        "initial",
        "events",
        "first_impression",
        "interview",
    }
    if config.browser.trace:
        required.add("trace")
    if config.browser.record_video:
        required.add("video")
    if receipt.outcome in {"verified", "failed"}:
        required.add("proof")
    if receipt.outcome == "verified":
        required.add("reload")
    if receipt.outcome in {"failed", "abandoned"} or receipt.terminal is not None:
        required.add("terminal")
    if missing := sorted(required - files.keys()):
        raise ValueError(
            f"browser receipt is missing required artifacts: {', '.join(missing)}"
        )
    if len(set(files.values())) != len(files):
        raise ValueError("browser receipt reuses an artifact for multiple purposes")
    for key, suffix in {
        "initial": ".png",
        "reload": ".png",
        "trace": ".zip",
        "video": ".webm",
    }.items():
        if key in files and not files[key].endswith(suffix):
            raise ValueError(f"invalid file type for browser {key}")

    capture = receipt.capture or {}
    device = config.devices[receipt.binding.device]
    viewport = (device.width, device.height)
    if (
        capture.get("session") != receipt.binding.session
        or not isinstance(capture.get("context"), str)
        or not capture["context"]
        or capture.get("outcome") != receipt.outcome
        or capture.get("start_path") != start_path
        or not isinstance(capture.get("start_screen"), str)
        or not capture["start_screen"]
        or (capture.get("width"), capture.get("height")) != viewport
        or type(capture.get("elapsed_ms")) is not int
        or capture["elapsed_ms"] < 0
        or receipt.first_impression is None
        or receipt.interview is None
    ):
        raise ValueError(
            "browser context, impression, interview or terminal state is missing or mismatched"
        )
    if (
        receipt.actions != len(receipt.events)
        or receipt.actions > config.limits.actions_per_task
    ):
        raise ValueError(
            "executed action count disagrees with browser events or limits"
        )
    if receipt.outcome == "limit" and not (
        receipt.actions == config.limits.actions_per_task
        or (
            receipt.binding.adapter == "scripted"
            and capture["elapsed_ms"] >= config.limits.session_minutes * 60_000
        )
    ):
        raise ValueError("browser limit outcome has no matching reached limit")

    expected_json = {
        "binding": receipt.binding.model_dump(mode="json"),
        "events": receipt.events,
        "capture": capture,
        "first_impression": receipt.first_impression.model_dump(mode="json"),
        "interview": receipt.interview.model_dump(mode="json"),
    }
    if "proof" in files:
        expected_json["proof"] = receipt.proof
    if "terminal" in files:
        expected_json["terminal"] = receipt.terminal
    for key, expected in expected_json.items():
        if _artifact_json(_evidence_file(directory, files[key])) != expected:
            raise ValueError(f"persisted browser {key} disagrees with the receipt")

    if receipt.outcome == "verified" and not _proof_matches(receipt.proof or {}):
        raise ValueError("verified session lacks independently checked outcome proof")
    if (
        receipt.outcome == "failed"
        and (receipt.proof or {}).get("verified") is not False
    ):
        raise ValueError("failed session lacks a negative outcome proof")
    terminal = receipt.terminal or {}
    if receipt.outcome in {"abandoned", "failed"} and terminal.get("action") != (
        "abandon" if receipt.outcome == "abandoned" else "complete"
    ):
        raise ValueError("outcome disagrees with the recorded terminal action")

    try:
        timestamp = datetime.fromisoformat(capture["impression_at"])
        if timestamp.utcoffset() is None:
            raise ValueError("timestamp must include timezone")
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError("first impression was not locked before the task") from exc
    screenshots = [files["initial"]]
    for index, event in enumerate(receipt.events, 1):
        if (
            event.get("id") != f"action-{index:03d}"
            or event.get("session") != receipt.binding.session
            or event.get("action")
            not in {"click", "scroll", "type", "key", "hover", "back", "wait"}
            or not isinstance(event.get("screen"), str)
            or not event["screen"]
            or not isinstance(event.get("path"), str)
            or not event["path"].startswith("/")
            or type(event.get("scroll_depth")) is not int
            or event.get("after") != f"action-{index:03d}.png"
            or not isinstance(event.get("before"), str)
            or not (
                event["before"] == screenshots[-1]
                or re.fullmatch(r"repair-[1-9][0-9]*\.png", event["before"])
            )
        ):
            raise ValueError(
                "persisted events are invalid, out of order or from another browser context"
            )
        action = ParticipantAction.model_validate(
            {
                key: value
                for key, value in event.items()
                if key in ParticipantAction.model_fields
            }
        )
        action.check_viewport(*viewport)
        observed_at = datetime.fromisoformat(event.get("timestamp", ""))
        if observed_at < timestamp:
            raise ValueError(
                "browser action predates the locked first impression or earlier action"
            )
        timestamp = observed_at
        screenshots.extend((event["before"], event["after"]))
    if terminal:
        if (
            terminal.get("session") != receipt.binding.session
            or terminal.get("action") not in {"complete", "abandon"}
            or not isinstance(terminal.get("screenshot"), str)
            or datetime.fromisoformat(terminal.get("timestamp", "")) < timestamp
        ):
            raise ValueError(
                "terminal action is incomplete or belongs to another browser context"
            )
        screenshots.append(terminal["screenshot"])
    for name in set(screenshots + list(files.values())):
        _check_media(_evidence_file(directory, name), viewport)
    return set(screenshots + list(files.values())), screenshots


def _interrupted_capture(
    receipt: BrowserReceipt, directory: Path, config: RunConfig, start_path: str
) -> set[str]:
    """Seal the genuine partial recording from an interrupted pre-task session."""
    assets = receipt.artifact_paths
    required = {"binding", "capture", "events", "initial", "interview"}
    if config.browser.trace:
        required.add("trace")
    if config.browser.record_video:
        required.add("video")
    allowed = required | {"trace", "video", "participant_inputs"}
    capture = receipt.capture or {}
    size = config.devices[receipt.binding.device]
    if (
        not required <= assets.keys() <= allowed
        or len(set(assets.values())) != len(assets)
        or receipt.actions
        or receipt.events
        or receipt.first_impression is not None
        or receipt.interview is not None
        or receipt.destinations
        or receipt.destination_seen
        or receipt.proof is not None
        or receipt.terminal is not None
        or capture.get("session") != receipt.binding.session
        or capture.get("outcome") != receipt.outcome
        or capture.get("start_path") != start_path
        or not capture.get("start_screen")
        or not capture.get("context")
        or (capture.get("width"), capture.get("height")) != (size.width, size.height)
        or type(capture.get("elapsed_ms")) is not int
        or capture["elapsed_ms"] < 0
    ):
        raise ValueError("partial browser capture differs from the interrupted attempt")
    expected = {
        "binding": receipt.binding.model_dump(mode="json"),
        "capture": capture,
        "events": [],
        "interview": None,
    }
    if "participant_inputs" in assets:
        expected["participant_inputs"] = []
    for key, value in expected.items():
        if _artifact_json(_evidence_file(directory, assets[key])) != value:
            raise ValueError(f"interrupted browser {key} disagrees with its receipt")
    for key, suffix in ("initial", ".png"), ("trace", ".zip"), ("video", ".webm"):
        if key in assets:
            if not assets[key].endswith(suffix):
                raise ValueError(f"invalid file type for interrupted browser {key}")
            _check_media(
                _evidence_file(directory, assets[key]), (size.width, size.height)
            )
    return set(assets.values())


def validate_attempt(
    assignment: Assignment,
    raw: Mapping[str, Any],
    binding: SessionBinding,
    output_dir: Path,
    config: RunConfig,
    *,
    sealed: bool = True,
    capture_interrupted: bool = False,
) -> tuple[AttemptRecord, dict[str, str]]:
    """Check the private work order, recorded browser evidence and immutable receipt."""
    payload = raw["receipt"] if sealed else raw
    receipt = BrowserReceipt.model_validate(payload)
    if receipt.binding != binding:
        raise ValueError(
            "browser receipt belongs to a different run, build, assignment or attempt"
        )
    directory = attempt_directory(output_dir, binding)
    prefix = f"../sessions/{assignment.id}/attempt-{binding.attempt}/"
    if _artifact_json(_evidence_file(directory, "result.json")) != payload:
        raise ValueError("persisted browser result disagrees with the receipt")
    counted = receipt.outcome in VALID_OUTCOMES
    if counted:
        files, screenshots = _session_artifacts(
            receipt, directory, config, assignment.scenario.start_path
        )
        artifacts = {
            key: prefix + value for key, value in receipt.artifact_paths.items()
        }
    else:
        files, screenshots = set(), []
        artifacts = {}
        if (
            capture_interrupted
            and receipt.outcome == "interrupted"
            and receipt.capture
            and receipt.capture.get("impression_at") is None
        ):
            files = _interrupted_capture(
                receipt, directory, config, assignment.scenario.start_path
            )
            artifacts = {
                key: prefix + value for key, value in receipt.artifact_paths.items()
            }
        if (directory / "worker-receipt.json").is_file():
            files.add("worker-receipt.json")
            artifacts["rejected_receipt"] = prefix + "worker-receipt.json"
    hashes = evidence_digests(directory, ["result.json", *files])
    if sealed and raw.get("evidence") != hashes:
        raise ValueError(
            "missing or changed browser evidence since the attempt was recorded"
        )
    artifacts["receipt"] = prefix + "result.json"
    screens = (
        list(dict.fromkeys(event["screen"] for event in receipt.events))
        if counted
        else []
    )
    destinations = [PILOT_DESTINATION] if PILOT_EDITOR_SCREEN in screens else []
    if counted and (
        receipt.destinations != destinations
        or receipt.destination_seen != bool(destinations)
    ):
        raise ValueError("claimed destinations disagree with recorded browser screens")
    event_refs = [prefix + screenshot for screenshot in screenshots]
    event_refs.extend(
        artifacts[key] for key in ("events", "receipt") if key in artifacts
    )
    result = SessionResult(
        assignment=binding.assignment,
        build_ref=binding.build_ref,
        outcome=receipt.outcome,
        actions=receipt.actions if counted else 0,
        proof_ref=artifacts.get("proof"),
        interview_ref=artifacts.get("interview"),
        event_refs=list(dict.fromkeys(event_refs)),
        trust_rating=receipt.interview.trust_rating
        if counted and receipt.interview
        else None,
    )
    return AttemptRecord(
        attempt=binding.attempt,
        session_id=binding.session,
        browser_context=(receipt.capture or {}).get("context") if counted else None,
        result=result,
        destinations=destinations,
        first_impression=receipt.first_impression if counted else None,
        first_impression_ref=artifacts.get("first_impression"),
        interview=receipt.interview if counted else None,
        artifacts=artifacts,
        screens=screens,
        diagnostic=receipt.error,
        counted=counted,
    ), hashes


def _finding_evidence(attempts: Sequence[AttemptRecord]) -> list[str]:
    references = []
    for attempt in attempts:
        screenshot = next(
            (
                ref
                for ref in reversed(attempt.result.event_refs)
                if ref.endswith(".png") and ref != attempt.artifacts.get("initial")
            ),
            None,
        )
        if screenshot:
            references.append(screenshot)
        references.extend(attempt.result.event_refs[-2:])
        references.extend(
            attempt.artifacts[key]
            for key in ("trace", "interview")
            if key in attempt.artifacts
        )
    return list(dict.fromkeys(references))


def _synthesize(
    assignments: Sequence[Assignment],
    attempts: Sequence[AttemptRecord],
    gates: FidelityReport | None,
) -> tuple[list[FindingRecord], list[str], list[DesignChange]]:
    by_assignment = {assignment.id: assignment for assignment in assignments}
    eligible: dict[str, set[str]] = defaultdict(set)
    missed: dict[str, list[AttemptRecord]] = defaultdict(list)
    unsuccessful: dict[str, list[AttemptRecord]] = defaultdict(list)
    defects: dict[str, list[AttemptRecord]] = defaultdict(list)
    disposition: list[DesignChange] = []
    findings: list[FindingRecord] = []
    goals = {assignment.scenario_id: assignment.scenario for assignment in assignments}
    counted = [
        attempt
        for attempt in attempts
        if attempt.counted
        and by_assignment[attempt.result.assignment].scenario.required
    ]
    successes = {
        by_assignment[attempt.result.assignment].profile_id
        for attempt in counted
        if attempt.result.outcome == "verified"
    }
    for attempt in attempts:
        assignment = by_assignment[attempt.result.assignment]
        if not assignment.scenario.required:
            continue
        if attempt.result.outcome == "prototype_defect":
            defects[assignment.scenario_id].append(attempt)
        if not attempt.counted:
            continue
        eligible[assignment.scenario_id].add(assignment.profile_id)
        if set(assignment.scenario.destinations) - set(attempt.destinations):
            missed[assignment.scenario_id].append(attempt)
        elif attempt.result.outcome != "verified":
            unsuccessful[assignment.scenario_id].append(attempt)

    for scenario_id, items in missed.items():
        affected = {by_assignment[item.result.assignment].profile_id for item in items}
        key = f"{scenario_id}.destination-missed"
        opinions = [item.interview.confusion for item in items if item.interview]
        findings.append(
            FindingRecord(
                id=key,
                goal=goals[scenario_id].goal,
                observation="The required editor was never visited in these counted attempts.",
                category="copy"
                if opinions
                and all("labels" in opinion.casefold() for opinion in opinions)
                else "architecture",
                affected=len(affected),
                eligible=len(eligible[scenario_id]),
                severity="high" if len(affected) >= 2 else "medium",
                confidence="high" if len(affected) >= 2 else "medium",
                owner="designer",
                evidence=_finding_evidence(items),
                opinions=opinions,
                screens=sorted({screen for item in items for screen in item.screens}),
                acceptance_check="Every required assignment reaches the required editor without assistance.",
            )
        )
        disposition.append(
            DesignChange(
                finding_ref=key,
                response="adapt",
                rationale="Preserve the account layout and make the location of job details easier to identify.",
                proposal="Clarify the wording on section labels and retest unassisted discovery.",
                protected_impact=[],
                verification_ref=None,
            )
        )

    for scenario_id, items in unsuccessful.items():
        affected = {by_assignment[item.result.assignment].profile_id for item in items}
        key = f"{scenario_id}.outcome-unverified"
        findings.append(
            FindingRecord(
                id=key,
                goal=goals[scenario_id].goal,
                observation="The required editor was reached, but the trusted check did not confirm the requested update.",
                category="simulation",
                affected=len(affected),
                eligible=len(eligible[scenario_id]),
                severity="high" if len(affected) >= 2 else "medium",
                confidence="high" if len(affected) >= 2 else "medium",
                owner="researcher",
                evidence=_finding_evidence(items),
                opinions=[item.interview.confusion for item in items if item.interview],
                screens=sorted({screen for item in items for screen in item.screens}),
                acceptance_check="Verify the saved title and unchanged employer after reload in the next study.",
            )
        )
        disposition.append(
            DesignChange(
                finding_ref=key,
                response="defer",
                rationale="The observed error merits a retest to distinguish user friction from fixture behavior.",
                proposal=None,
                protected_impact=[],
                verification_ref=None,
            )
        )

    for scenario_id, items in defects.items():
        affected = {by_assignment[item.result.assignment].profile_id for item in items}
        key = f"{scenario_id}.prototype-defect"
        findings.append(
            FindingRecord(
                id=key,
                goal=goals[scenario_id].goal,
                observation="The required journey encountered a prototype defect and the affected attempts were invalidated.",
                category="implementation",
                affected=len(affected),
                eligible=len(eligible[scenario_id] | affected),
                severity="critical",
                confidence="high",
                owner="engineer",
                evidence=_finding_evidence(items),
                screens=sorted({screen for item in items for screen in item.screens}),
                acceptance_check="Repair the defect, pass the required checks and rerun the study on a new pinned build.",
            )
        )
        disposition.append(
            DesignChange(
                finding_ref=key,
                response="accept",
                rationale="The required journey must be usable before scored release.",
                proposal="Repair and verify the required journey.",
                protected_impact=[],
                verification_ref=None,
            )
        )

    if gates:
        for check in gates.checks:
            if (
                check.required
                and check.result != "pass"
                and check.key in {"accessibility", "runtime", "functionality"}
            ):
                key = f"gate.{check.key}"
                findings.append(
                    FindingRecord(
                        id=key,
                        goal="Use the required journey safely with the supported controls.",
                        observation=check.reason,
                        category="implementation",
                        affected=0,
                        eligible=max(1, len(assignments)),
                        severity="critical",
                        confidence="high",
                        owner="engineer",
                        evidence=check.evidence,
                        acceptance_check=f"Resolve and pass the {check.key} gate before release.",
                    )
                )
                disposition.append(
                    DesignChange(
                        finding_ref=key,
                        response="accept",
                        rationale="Mandatory release evidence is unresolved.",
                        proposal=f"Repair and rerun the {check.key} check.",
                        protected_impact=[],
                        verification_ref=None,
                    )
                )

    strengths = (
        [
            f"{len(successes)} distinct profiles completed a required task with independently verified state."
        ]
        if successes
        else []
    )
    if successes and missed:
        strengths.append(
            "Successful paths show that the account entry and the existing editor worked for some profiles."
        )
    return sort_findings(findings), strengths, disposition


QA_MEASUREMENTS = {
    "coverage": "coverage.json",
    "geometry": "geometry.json",
    "visual_comparison": "visual.json",
    "runtime": "runtime.json",
    "functionality": "functionality.json",
    "accessibility": "accessibility.json",
    "readiness": "readiness.json",
}
QA_SCREENS = {
    "dashboard",
    "overview",
    "personal",
    "personal-editor",
    "professional",
    "professional-editor",
    "preferences",
    "preferences-editor",
    "loading",
    "load-error",
    "title-required",
    "save-progress",
    "save-error",
    "save-success",
}


def qa_evidence(
    directory: Path,
    gates: FidelityReport,
    checks: Sequence[GateCheck],
    devices: Sequence[str],
) -> dict[str, str]:
    by_key = {check.key: check for check in gates.checks}
    if not gates.covers(REQUIRED_GATE_KEYS) or (
        len(checks) != len(ACCESSIBILITY_KEYS)
        or {check.key for check in checks if check.required} != ACCESSIBILITY_KEYS
    ):
        raise ValueError("incomplete required QA roster")
    names = {"qa-binding.json", "result.json"}
    for key, name in QA_MEASUREMENTS.items():
        if name not in by_key[key].evidence:
            raise ValueError(f"QA {key} check omits its required measurements")
    for check in [*gates.checks, *checks]:
        names.update(check.evidence)
    result = _artifact_json(_evidence_file(directory, "result.json"))
    names.add("isolation-a/video.webm")
    if "qa_trace_policy" not in result:
        # Existing receipts name the original recordings and must still verify.
        names.update(f"behavior-{device}/trace.zip" for device in devices)
        names.add("isolation-a/trace.zip")
    else:
        if result["qa_trace_policy"] != qa_traces.POLICY:
            raise ValueError("unknown QA trace policy")
        for context, filename in qa_traces.recordings(gates.checks, devices):
            name = f"{context}/{filename}"
            names.add(name)
            if filename != "trace.zip":
                summary = qa_traces.Summary.model_validate(
                    _artifact_json(_evidence_file(directory, name))
                )
                if (
                    summary.context != context
                    or summary.qa_session != result["binding"]["qa_session"]
                ):
                    raise ValueError("QA trace summary belongs to another recording")
    if by_key["readiness"].result == "pass":
        names.add("isolation-b/isolated.png")
    for name in QA_MEASUREMENTS.values():
        data = _artifact_json(_evidence_file(directory, name))
        if not data:
            raise ValueError(f"QA measurement is empty: {name}")

    visual = _artifact_json(directory / "visual.json")
    comparisons = visual.get("devices", []) if isinstance(visual, dict) else []
    if len(comparisons) != len(devices) or any(
        not isinstance(rows, list)
        or not QA_SCREENS.issubset({row.get("screen") for row in rows})
        for rows in comparisons
    ):
        raise ValueError(
            "QA visual measurements omit required screen or device coverage"
        )
    for rows in comparisons:
        for comparison in rows:
            paths = (
                ("screenshot", "reference", "difference", "mask")
                if comparison.get("result") == "pass"
                else ("screenshot",)
            )
            for key in paths:
                if not isinstance(comparison.get(key), str) or not comparison[
                    key
                ].endswith(".png"):
                    raise ValueError(f"QA visual comparison is missing {key}")
                names.add(comparison[key])
    for name in names:
        _check_media(_evidence_file(directory, name))
    return evidence_digests(directory, sorted(names))


def validate_qa(
    directory: Path,
    receipt: Mapping[str, Any],
    *,
    build_ref,
    build_digest,
    run_id,
    iteration_id,
    devices,
) -> None:
    expected = {
        "run": run_id,
        "iteration": iteration_id,
        "build_ref": build_ref,
        "build_digest": build_digest,
    }
    binding = receipt.get("binding", {})
    if not all(
        binding.get(key) == value for key, value in expected.items()
    ) or not binding.get("qa_session"):
        raise ValueError("QA receipt belongs to a different run, build or iteration")
    raw = _artifact_json(_evidence_file(directory, "result.json"))
    if (
        raw.get("binding") != binding
        or _artifact_json(_evidence_file(directory, "qa-binding.json")) != binding
    ):
        raise ValueError("QA result was not produced for the pinned build")
    gates = FidelityReport.model_validate(receipt.get("gates"))
    checks = [
        GateCheck.model_validate(check) for check in receipt.get("accessibility", [])
    ]
    approval = receipt.get("reference_approval") or {}
    visual = _artifact_json(_evidence_file(directory, "visual.json"))
    if visual.get("approval") != approval:
        raise ValueError(
            "visual measurements and QA verdict reference different approvals"
        )
    if gates.passed and (
        approval.get("approved") is not True
        or not approval.get("reviewer")
        or approval.get("kind") not in {"synthetic", "paper"}
        or not re.fullmatch(r"[0-9a-f]{64}", approval.get("manifest_sha256", ""))
    ):
        raise ValueError(
            "QA cannot pass without a separate approval of the reference images"
        )
    if (
        gates.build_ref != build_ref
        or gates.snapshot != binding.get("design_snapshot")
        or raw.get("checks") != [check.model_dump() for check in gates.checks]
        or raw.get("accessibility_checks") != [check.model_dump() for check in checks]
        or raw.get("open_blockers") != gates.open_blockers
        or raw.get("reference_approval") != receipt.get("reference_approval")
    ):
        raise ValueError("persisted QA measurements disagree with the release verdict")
    if receipt.get("evidence") != qa_evidence(directory, gates, checks, devices):
        raise ValueError("QA evidence is missing or changed since release")


def _qa_artifacts(
    checks: Sequence[GateCheck], output_dir: Path, qa_dir: Path
) -> list[GateCheck]:
    return [
        check.model_copy(
            update={
                "evidence": [
                    relpath(_evidence_file(qa_dir, name), output_dir)
                    for name in check.evidence
                ],
            }
        )
        for check in checks
    ]


def run_round(
    *,
    assignments: Sequence[Assignment],
    evidence: Mapping[str, Mapping | Sequence[Mapping]],
    study: StudyInput,
    config: RunConfig,
    gates: FidelityReport | dict | None,
    accessibility: Sequence[GateCheck | dict] = (),
    output_dir: str | Path,
    edition: int,
    parent: RoundReport | None = None,
    best: RoundReport | None = None,
    history: Sequence[RoundReport] = (),
    build_ref: str | None = None,
    build_digest: str | None = None,
    run_id: str | None = None,
    iteration_id: str | None = None,
    kind: StudyKind | None = None,
    qa_receipt: Mapping[str, Any] | None = None,
    inference: dict[str, Any] | None = None,
    impression_reviews: Mapping[str, Sequence[ImpressionReview | Mapping]]
    | None = None,
    required_gate_keys: frozenset[str] = REQUIRED_GATE_KEYS,
    qa_directory: Path | None = None,
    summarize: Callable[
        [Sequence[Assignment], Sequence[AttemptRecord], FidelityReport | None],
        tuple[list[FindingRecord], list[str], list[DesignChange]],
    ]
    | None = None,
    write_report: bool = True,
    capture_interrupted: bool = False,
) -> RoundReport:
    directory = Path(output_dir)
    if write_report:
        directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    assignment_index = {assignment.id: assignment for assignment in assignments}
    if set(evidence) - assignment_index.keys():
        raise ValueError("browser evidence includes an unassigned participant")
    cohorts = {assignment.cohort for assignment in assignments}
    kind = kind or ("validation" if cohorts == {"holdout"} else "iteration")
    if cohorts and (
        (kind == "validation" and cohorts != {"holdout"})
        or (kind == "iteration" and "holdout" in cohorts)
    ):
        raise ValueError("holdout evidence cannot be mixed with tested participants")
    if (qa_receipt or evidence) and not all(
        [build_ref, build_digest, run_id, iteration_id]
    ):
        raise ValueError(
            "QA and session evidence require a pinned run, build and iteration"
        )
    qa = None
    checks = []
    if qa_receipt is not None:
        qa_dir = qa_directory or (
            directory.parent.parent / "qa"
            if kind == "validation"
            else directory.parent / "qa"
        )
        validate_qa(
            qa_dir,
            qa_receipt,
            build_ref=build_ref,
            build_digest=build_digest,
            run_id=run_id,
            iteration_id=iteration_id,
            devices=list(config.devices),
        )
        qa = FidelityReport.model_validate(gates)
        checks = [GateCheck.model_validate(check) for check in accessibility]
        if qa.model_dump() != qa_receipt.get("gates") or [
            check.model_dump() for check in checks
        ] != qa_receipt.get("accessibility"):
            raise ValueError(
                "supplied QA verdict disagrees with the pinned release evidence"
            )
        qa = qa.model_copy(
            update={"checks": _qa_artifacts(qa.checks, directory, qa_dir)}
        )
        checks = _qa_artifacts(checks, directory, qa_dir)
    elif gates is not None or accessibility:
        raise ValueError("a QA verdict cannot be scored without its persisted evidence")
    attempts: list[AttemptRecord] = []
    for assignment_id, raw_items in evidence.items():
        items = [raw_items] if isinstance(raw_items, Mapping) else raw_items
        if len(items) > config.limits.session_retries + 1:
            raise ValueError("attempt count exceeds the approved session retry limit")
        assignment = assignment_index[assignment_id]
        for attempt_number, raw_attempt in enumerate(items, 1):
            supplied = BrowserReceipt.model_validate(raw_attempt.get("receipt"))
            binding = session_binding(
                assignment,
                run=run_id,
                iteration=iteration_id,
                build_ref=build_ref,
                build_digest=build_digest,
                attempt=attempt_number,
                session=supplied.binding.session,
                kind=kind,
                adapter=config.agent_adapter,
            )
            attempt, _ = validate_attempt(
                assignment,
                raw_attempt,
                binding,
                directory,
                config,
                capture_interrupted=capture_interrupted,
            )
            attempts.append(attempt)
    attempts = assign_counted_attempts(assignments, attempts)
    remaining_reviews = dict(impression_reviews or {})
    first_impressions = set()
    for index, attempt in enumerate(attempts):
        assignment = assignment_index[attempt.result.assignment]
        if (
            config.agent_adapter != "sdk"
            or not attempt.counted
            or not assignment.scenario.required
            or assignment.profile_id in first_impressions
            or attempt.first_impression is None
        ):
            continue
        first_impressions.add(assignment.profile_id)
        needed = impression_needs_review(attempt.first_impression, study)
        reviews = [
            ImpressionReview.model_validate(review)
            for review in remaining_reviews.pop(assignment.id, [])
        ]
        if inference is not None:
            needed = needed or bool(reviews and reviews[0].ambiguous)
            if len(reviews) != (2 if needed else 1) or reviews[-1].ambiguous:
                raise ValueError("missing resolved human semantic review")
        elif reviews and not needed:
            raise ValueError(
                "semantic review does not match an ambiguous first impression"
            )
        if len(reviews) > 2 or len({review.reviewer for review in reviews}) != len(
            reviews
        ):
            raise ValueError(
                "semantic reviews must come from two independent reviewers"
            )
        attempts[index] = attempt.model_copy(
            update={"impression_review_needed": needed, "impression_reviews": reviews}
        )
    if remaining_reviews:
        raise ValueError(
            "semantic review does not belong to a counted first impression"
        )
    scores = score_round(
        assignments, attempts, study, config, checks, holdout=kind == "validation"
    )
    findings, strengths, dispositions = (summarize or _synthesize)(
        assignments, attempts, qa
    )
    gate_passed = bool(
        qa
        and qa.passed
        and qa.covers(required_gate_keys)
        and all(check.result == "pass" for check in checks if check.required)
    )
    critical = any(finding.severity == "critical" for finding in findings)
    limitations = [
        "Scripted synthetic outcomes and mock accounts verify the pilot workflow and scoring arithmetic."
        if config.agent_adapter == "scripted"
        else "Independent simulated participants used mock accounts. These observations provide hypotheses for human research."
    ]
    if not scores.overall.coverage_complete:
        limitations.append(
            "Required evidence coverage is incomplete. The aggregate and qualification verdict are withheld."
        )
    if not gate_passed:
        limitations.append("Mandatory build gates did not pass or were missing.")
    if config.mode == "research_only":
        limitations.append(
            "Read-only research coverage. Source design changes and scored release are out of scope."
        )
    if attempts:
        limitations.append(
            f"Raw replay recordings may expire {config.limits.recording_retention_days} days after the run closes."
        )
    protocol = _digest(
        {
            "study": study.model_dump(mode="json", exclude={"profile_fixtures"}),
            "devices": {
                name: value.model_dump(mode="json")
                for name, value in config.devices.items()
            },
            "browser": config.browser.model_dump(
                mode="json", exclude={"record_video", "trace", "screenshots"}
            ),
            "action_limit": config.limits.actions_per_task,
            "participant_adapter": config.agent_adapter,
            **(
                {
                    "model_protocol": inference["protocol_digest"],
                    "semantic_policy": "blinded-human-v1",
                }
                if inference is not None
                else {}
            ),
            "weights": config.weights.model_dump(mode="json"),
            "targets": (study.rubric.thresholds or config.targets).model_dump(
                mode="json"
            ),
        }
    )
    report = RoundReport(
        edition=edition,
        build_ref=build_ref,
        protocol=protocol,
        kind=kind,
        participant_adapter=config.agent_adapter,
        inference=inference,
        scores=scores,
        gates=qa,
        gate_passed=gate_passed,
        accessibility=checks,
        assignments=list(assignments),
        attempts=attempts,
        findings=findings,
        strengths=strengths,
        dispositions=dispositions,
        exclusions=study.exclusions,
        limitations=limitations,
        comparisons={},
        qualifies=bool(
            gate_passed
            and scores.overall.meets_targets
            and not critical
            and config.mode != "research_only"
        ),
    )
    comparisons = {}
    if parent:
        comparisons["parent"] = compare_rounds(report, parent, config, history)
    if best:
        comparisons["best"] = compare_rounds(report, best, config)
    if comparisons:
        report = report.model_copy(update={"comparisons": comparisons})
    if write_report:
        write_round_report(report, directory)
    return report
