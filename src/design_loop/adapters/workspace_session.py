"""Run scripted or blinded Penny participants through the same public browser protocol."""

from __future__ import annotations

import base64
import json
import os
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from time import monotonic

from .. import research
from ..config import Limits, default_devices
from ..evaluation import Assignment, FirstImpression, Interview
from ..models import ParticipantAction
from ..storage import ConflictError, IntegrityError, json_data, utc_now
from . import agents, build, participant, penny_workspace, workspace_build

# Only the deterministic fixture driver uses these calibrated landmarks. The
# participant channel receives rendered viewports and the same public packets as
# the model adapter, without selectors, route IDs or the verification predicate.
_LANDMARKS = (
    (
        "dashboard",
        "account-link",
        "The header shows Account.",
        "I can open my account.",
    ),
    (
        "overview",
        "edit-profile",
        "I see Edit Profile.",
        "I can update my details there.",
    ),
    (
        "personal-editor",
        "tab-professional",
        "One tab covers work information.",
        "It may contain my job title.",
    ),
    (
        "professional-editor",
        "title",
        "The form shows a job title field.",
        "I can edit it here.",
    ),
    (
        "professional-editor",
        "save",
        "I entered a title.",
        "Save should update my account.",
    ),
)
_INPUT_LOG = "participant-inputs.json"


def _candidate(folder: Path, binding: research.SessionBinding):
    folder = Path(os.path.abspath(folder))
    if not folder.is_dir() or folder.resolve() != folder:
        raise ConflictError(
            "participant candidate must be in a regular private directory"
        )
    data = workspace_build._read(folder / "candidate.json")
    info = json.loads(data)
    if not isinstance(info, dict):
        raise ConflictError("participant candidate manifest must be an object")
    recorded = {key: value for key, value in info.items() if key != "candidate_digest"}
    if (
        workspace_build._json(info) != data
        or workspace_build._digest(workspace_build._json(recorded))
        != info.get("candidate_digest")
        or info.get("source") != penny_workspace.SOURCE
        or info.get("version") != 1
        or info.get("fault") != ""
        or info.get("commit") != binding.build_ref
        or info.get("build_digest") != binding.build_digest
    ):
        raise ConflictError(
            "participant candidate does not match the pinned Penny release"
        )
    for name, key in (("dist", "build_digest"), ("reference", "reference_digest")):
        files = build.checksums(folder / name)
        if not files or workspace_build._digest(
            workspace_build._json(files)
        ) != info.get(key):
            raise ConflictError(
                f"participant candidate {name} differs from the pinned release"
            )
    fixture = workspace_build._read(folder / "account.json")
    if workspace_build._digest(fixture) != info.get("fixture_digest"):
        raise ConflictError("participant fixture differs from the pinned release")
    return folder, info


def _check_assignment(
    assignment: Assignment,
    binding: research.SessionBinding,
    *,
    validation_authorized=False,
):
    if (
        (
            binding.assignment,
            binding.profile,
            binding.scenario,
            binding.device,
            assignment.persona.device,
        )
        != (
            assignment.id,
            assignment.profile_id,
            assignment.scenario_id,
            assignment.device,
            assignment.device,
        )
        or binding.adapter not in {"scripted", "sdk"}
        # The one-participant live probe must never consume the reserved panel.
        # Only the separately authorized panel dispatcher enables SDK validation.
        or binding.kind
        != ("validation" if assignment.cohort == "holdout" else "iteration")
        or (
            binding.adapter == "sdk"
            and binding.kind != "iteration"
            and not validation_authorized
        )
        or assignment.scenario.fixture_ref != "profile.penny.v1"
        or assignment.scenario.start_path != "/"
        or assignment.scenario.outcome_check != research.PILOT_CHECK
        or assignment.scenario.destinations != [research.PILOT_DESTINATION]
    ):
        raise ConflictError(
            "participant assignment does not match the development or validation Penny fixture"
        )


def _clicks(folder: Path, assignment: Assignment, width: int, height: int):
    manifest = json.loads(workspace_build._read(folder / "reference/manifest.json"))
    rectangles = manifest["screens"][assignment.device]
    result = []
    for screen, element, observation, expectation in _LANDMARKS:
        box = rectangles[screen]["rects"][element]
        action = ParticipantAction(
            action="click",
            x=int(box["x"] + box["width"] / 2),
            y=int(box["y"] + box["height"] / 2),
            observation=observation,
            expectation=expectation,
        )
        action.check_viewport(width, height)
        result.append(action)
    return result


class ScriptedPenny:
    """Exercise the live protocol with calibrated offline responses and no browser tools."""

    def __init__(self, fixture: dict, clicks: list[ParticipantAction]):
        account, edit, professional, title, save = clicks
        self.impression = FirstImpression.model_validate(fixture["first_impression"])
        self.interview = Interview.model_validate(fixture["interview"])
        if fixture["script"] == "abandon":
            actions = [
                account,
                ParticipantAction(
                    action="abandon",
                    observation="I’m unsure where to find work details.",
                    expectation="I’ll leave my profile as it is.",
                ),
            ]
        else:
            actions = [
                account,
                edit,
                professional,
                title,
                ParticipantAction(
                    action="key",
                    value="Control+a",
                    observation="The job title field is focused.",
                    expectation="I can select its contents.",
                ),
                ParticipantAction(
                    action="type",
                    value="Designer"
                    if fixture["script"] == "fail"
                    else "Product Designer",
                    observation="The field contents are selected.",
                    expectation="Typing will replace the title.",
                ),
                save,
                ParticipantAction(
                    action="complete",
                    observation="I submitted the form.",
                    expectation="My new title should be saved.",
                ),
            ]
        self.actions = iter(actions)

    def __call__(self, view, output_type):
        if view.stage == "impression" and output_type is FirstImpression:
            return self.impression
        if view.stage == "action" and output_type is ParticipantAction:
            action = next(self.actions, None)
            if action is not None:
                return action
        if view.stage == "interview" and output_type is Interview:
            return self.interview
        raise participant.CaptureError(
            "scripted participant request was out of sequence"
        )


def _timestamp(value: str):
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise IntegrityError("participant input timestamp must be timezone-aware")
    return stamp


def verify_inputs(assignment: Assignment, raw: dict, directory: Path) -> None:
    """Reconstruct the public packet at every counted browser interaction."""
    try:
        _verify_inputs(assignment, raw, directory)
    except (KeyError, TypeError, ValueError, OSError, IndexError) as exc:
        raise IntegrityError(
            "participant input evidence is missing or malformed"
        ) from exc


def _verify_inputs(assignment, raw, directory):
    assets = raw["artifact_paths"]
    if assets["participant_inputs"] != _INPUT_LOG:
        raise IntegrityError("unexpected participant input log path")
    entries = research._artifact_json(research._evidence_file(directory, _INPUT_LOG))
    events = raw["events"]
    terminal = raw["terminal"]
    if not isinstance(entries, list):
        raise IntegrityError("invalid participant input log")
    sdk = raw["binding"]["adapter"] == "sdk"
    device = default_devices()[assignment.device]
    public = {
        "profile": json.dumps(research.public_profile(assignment), ensure_ascii=False),
        "device": assignment.device,
        "viewport": [device.width, device.height],
    }
    goal = research.public_goal(assignment)
    history = []
    latest = assets["initial"]
    locked = _timestamp(raw["capture"]["impression_at"])
    image_hashes: dict[str, str] = {}

    index = 0

    def check(stage, *, earliest=None, latest_time=None, feedback=None):
        nonlocal index
        row = entries[index]
        index += 1
        expected = public | {"stage": stage}
        if stage != "impression":
            expected |= goal | {"history": history[-10:]}
        if feedback is not None:
            expected["action_feedback"] = feedback
        if set(row) != {"at", "text", "viewport_sha256"} or row["text"] != expected:
            raise IntegrityError(
                f"participant {stage} packet contains unexpected content"
            )
        if latest not in image_hashes:
            image_hashes.update(research.evidence_digests(directory, [latest]))
        if row["viewport_sha256"] != image_hashes[latest]:
            raise IntegrityError(
                f"participant {stage} viewport differs from its screenshot"
            )
        at = _timestamp(row["at"])
        # Node records browser timestamps to millisecond precision.
        millis = at.replace(microsecond=at.microsecond // 1000 * 1000)
        if (earliest is not None and at < earliest) or (
            latest_time is not None and millis > latest_time
        ):
            raise IntegrityError(f"participant {stage} packet is out of order")
        return at

    check("impression", latest_time=locked)
    previous = locked
    repairs = set()
    proposals = events + [terminal] if terminal else events
    for event in proposals:
        observed = _timestamp(event["timestamp"])
        sent = check("action", earliest=previous, latest_time=observed)
        # A rejected proposal consumes a call, never an executed action. Only
        # a browser rejection replaces the frame and rotates its private token.
        while sdk and "action_feedback" in entries[index]["text"]:
            feedback = entries[index]["text"]["action_feedback"]
            if feedback == participant.BROWSER_FEEDBACK:
                kind = "browser"
                latest = "repair-1.png"
            elif feedback in (
                participant.FORMAT_FEEDBACK,
                participant.VIEWPORT_FEEDBACK,
            ):
                kind = "model"
            else:
                raise IntegrityError("unexpected participant repair feedback")
            if kind in repairs:
                raise IntegrityError("participant repair limit exceeded")
            repairs.add(kind)
            sent = check(
                "action", earliest=sent, latest_time=observed, feedback=feedback
            )
        before = event["screenshot"] if event is terminal else event["before"]
        if before != latest:
            raise IntegrityError(
                "participant action viewport differs from its prior screenshot"
            )
        history.append(
            {
                "action": event["action"],
                "observation": event["observation"][:300],
                "expectation": event["expectation"][:300],
            }
        )
        if event is not terminal:
            latest = event["after"]
        previous = observed
    if (
        not sdk
        and not terminal
        and raw["outcome"] == "limit"
        and index == len(entries) - 2
    ):
        # A scripted run can time out just before executing the next action.
        previous = check("action", earliest=previous)
    if index != len(entries) - 1:
        raise IntegrityError("participant inputs differ from the recorded actions")
    check("interview", earliest=previous)


def run(
    assignment: Assignment,
    binding: research.SessionBinding,
    folder: Path,
    output: Path,
    *,
    interrupt: bool = False,
    limits: Limits | None = None,
    calls: participant.Calls | None = None,
) -> dict:
    """Produce a raw attempt receipt. The controller journals and seals its result."""
    _check_assignment(
        assignment,
        binding,
        validation_authorized=isinstance(calls, participant.Calls)
        and calls.phase == "VALIDATING"
        and bool(calls.panel_ref),
    )
    if (binding.adapter == "sdk") != (calls is not None):
        raise ConflictError("participant adapter and inference channel do not match")
    folder, info = _candidate(folder, binding)
    output = Path(os.path.abspath(output))
    if output.resolve() != output or output.is_relative_to(folder):
        raise ConflictError(
            "participant output must be a new private attempt directory"
        )
    devices = default_devices()
    if assignment.device not in devices:
        raise ConflictError("unknown Penny viewport")
    device = devices[assignment.device]
    dimensions = (device.width, device.height)
    limits = limits or Limits()
    time_limit = limits.session_minutes * 60
    deadline = monotonic() + time_limit + 30

    def check():
        if monotonic() >= deadline:
            raise TimeoutError("participant browser exceeded its deadline")
        if calls is not None:
            calls.check()

    edition = workspace_build.candidate_edition(folder, info)
    if calls is None:
        fixture = research.scripted_inputs(assignment, edition=edition)
        respond = ScriptedPenny(fixture, _clicks(folder, assignment, *dimensions))
    else:
        respond = calls.call

    inputs = []

    def audited_call(view, output_type):
        text, image = agents.public_input(view)[0]["content"]
        png = base64.b64decode(image["image_url"].split(",", 1)[1], validate=True)
        inputs.append(
            {
                "at": utc_now(),
                "text": json.loads(text["text"]),
                "viewport_sha256": sha256(png).hexdigest(),
            }
        )
        return respond(view, output_type)

    output.mkdir(parents=True, mode=0o700)
    options = {
        "output_dir": str(output),
        "build_dir": str(folder / "dist"),
        "version": edition,
        "device": assignment.device,
        "fixture_file": str(folder / "account.json"),
        "fixture_digest": info["fixture_digest"],
        "start_path": assignment.scenario.start_path,
        "goal": assignment.scenario.goal,
        "action_limit": limits.actions_per_task,
        "time_limit_ms": time_limit * 1000,
        "trace": True,
        "video": True,
        "binding": binding.model_dump(mode="json"),
    }
    try:
        with participant.BrowserSession(check) as browser:
            opened = browser.request("open", **options)
            if interrupt:
                # Capture and close the actual context before the participant is invoked.
                receipt = browser.request("finish", session=opened["session"])
                receipt["error"] = (
                    "Intentional interruption after initial viewport and before first impression."
                )
            else:
                receipt = participant.run_session(
                    browser,
                    audited_call,
                    output,
                    assignment,
                    options,
                    dimensions,
                    opened=opened,
                )
    finally:
        # Preserve the public packets for interrupted inference as private
        # audit material. Only the controller can validate and count a receipt.
        with (output / _INPUT_LOG).open("x", encoding="utf-8") as stream:
            stream.write(json_data(inputs))
    _candidate(folder, binding)
    receipt["artifact_paths"]["participant_inputs"] = _INPUT_LOG
    return receipt
