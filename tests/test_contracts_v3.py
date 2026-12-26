import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from design_loop import contracts, models

PLAN_CONTRACTS = {
    "Envelope",
    "ProjectBrief",
    "CreativeBrief",
    "StudyPlan",
    "Persona",
    "Scenario",
    "Board",
    "Frame",
    "CanvasManifest",
    "DesignManifest",
    "InteractionSpec",
    "ClarificationRequest",
    "ClarificationResolution",
    "PrototypeManifest",
    "GateCheck",
    "FidelityReport",
    "ParticipantAction",
    "SessionResult",
    "ResearchFinding",
    "DesignChange",
    "ReviewThread",
    "Direction",
    "IterationManifest",
    "ReviewDecision",
}
CANVAS_FIXTURE = (
    Path(__file__).resolve().parents[1] / "examples/profile/design/canvas.json"
)
NOW = "2026-06-01T12:00:00+00:00"
ENVELOPE = {
    "version": 1,
    "id": "message-1",
    "correlation": "clarification-1",
    "run": "run-a",
    "iteration": "iteration-1",
    "sender": "engineer",
    "recipient": "designer",
    "kind": "clarification",
    "input_revision": 1,
    "at": NOW,
    "payload_ref": "document-1",
}
REVIEW = {
    "action": "choose_direction",
    "actor": "human",
    "target": "iteration-1",
    "target_revision": 4,
    "direction_ref": "direction-b",
    "rationale": "Use the clearer navigation labels.",
    "constraints": [],
    "at": NOW,
}


def test_schema_exports_named_contracts_and_bundle():
    bundle = json.loads(json.dumps(contracts.schema()))
    assert PLAN_CONTRACTS == set(bundle["$defs"]) == set(contracts.CONTRACTS)
    for name in PLAN_CONTRACTS:
        payload_schema = contracts.schema(name)
        assert payload_schema["title"] == name
        assert payload_schema["additionalProperties"] is False
    with pytest.raises(ValueError, match="unknown contract"):
        contracts.schema("UnknownPayload")


def test_named_schema_contains_new_contract_fields():
    assert "source_ref" in contracts.schema("ProjectBrief")["required"]
    assert "source_file" not in contracts.schema("ProjectBrief")["properties"]
    assert {"commit", "canvas_ref", "references_by_frame", "approval_ref"} <= set(
        contracts.schema("DesignManifest")["required"]
    )
    assert {"build_digest", "product_digest", "bundle_ref"} <= set(
        contracts.schema("PrototypeManifest")["required"]
    )
    assert {"state", "element"} <= set(contracts.schema("InteractionSpec")["required"])


@pytest.mark.parametrize(
    "change",
    [
        {"version": 2},
        {"version": True},
        {"version": "1"},
        {"input_revision": 0},
        {"input_revision": "1"},
        {"sender": "reviewer"},
        {"at": "2026-06-01T12:00:00"},
        {"extra": "unrecognized"},
    ],
)
def test_invalid_envelopes_are_rejected(change):
    assert contracts.Envelope.model_validate(ENVELOPE).input_revision == 1
    with pytest.raises(ValidationError):
        contracts.Envelope.model_validate(ENVELOPE | change)


def test_envelope_version_is_explicit():
    fields = {key: value for key, value in ENVELOPE.items() if key != "version"}
    with pytest.raises(ValidationError, match="version"):
        contracts.Envelope.model_validate(fields)


def test_canvas_contract_accepts_penny_and_other_valid_screen_inputs():
    data = json.loads(CANVAS_FIXTURE.read_text())
    penny = contracts.CanvasManifest.model_validate(data)
    data["frames"][0].update(
        {
            "screen": "checkout.start",
            "state": "anonymous",
            "device": "tablet",
            "width": 1024,
            "height": 768,
            "component": "CheckoutStart",
            "fixture_ref": "checkout.anonymous",
            "x": -50,
        }
    )
    checkout = contracts.CanvasManifest.model_validate(data)
    assert checkout.frames[0].component == "CheckoutStart"
    assert checkout.frames[0].x == -50
    assert penny.frames[0].component == "AccountOverview"


def test_canvas_identity_and_dimensions_are_validated():
    data = json.loads(CANVAS_FIXTURE.read_text())
    with pytest.raises(ValidationError, match="duplicate frame ID"):
        contracts.CanvasManifest.model_validate(data | {"frames": data["frames"] * 2})
    with pytest.raises(ValidationError, match="duplicate board ID"):
        contracts.CanvasManifest.model_validate(data | {"boards": data["boards"] * 2})
    data["frames"][1]["board"] = "missing"
    with pytest.raises(ValidationError, match="unknown board"):
        contracts.CanvasManifest.model_validate(data)
    data["frames"][1].update(board="current", width=0)
    with pytest.raises(ValidationError, match="width"):
        contracts.CanvasManifest.model_validate(data)


def test_fidelity_keeps_product_revision_and_roster_checks():
    passed = {
        "key": "visual",
        "required": True,
        "result": "pass",
        "evidence": ["image-1"],
        "reason": "Matches approved reference.",
    }
    payload = {
        "build_ref": "build-a",
        "design_ref": "design-a",
        "checks": [passed],
        "open_blockers": [],
    }
    report = contracts.FidelityReport.model_validate(payload)
    assert report.design_ref == "design-a"
    assert report.passed and report.covers({"visual"})
    assert not report.covers({"visual", "keyboard"})
    assert not contracts.FidelityReport.model_validate(
        payload | {"checks": [passed | {"result": "unavailable"}]}
    ).passed
    with pytest.raises(ValidationError, match="duplicate fidelity gate"):
        contracts.FidelityReport.model_validate(payload | {"checks": [passed, passed]})


def test_review_points_require_a_frame_and_finite_coordinates():
    thread = {
        "thread_id": "thread-a",
        "target_ref": "iteration-1",
        "frame_id": "overview-desktop",
        "element": None,
        "point": [22, 64.5],
        "message_refs": ["review-comment-a"],
        "finding_ref": None,
        "status": "open",
    }
    assert contracts.ReviewThread.model_validate(thread).point == (22, 64.5)
    for change in [
        {"frame_id": None},
        {"point": [22, float("inf")]},
        {"point": [-1, 1]},
    ]:
        with pytest.raises(ValidationError):
            contracts.ReviewThread.model_validate(thread | change)


def test_review_direction_requires_human_choice_and_revision():
    assert (
        contracts.ReviewDecision.model_validate(REVIEW).direction_ref == "direction-b"
    )
    for change in [
        {"actor": "controller"},
        {"direction_ref": None},
        {"target_revision": 0},
        {"target_revision": "4"},
    ]:
        with pytest.raises(ValidationError):
            contracts.ReviewDecision.model_validate(REVIEW | change)


def test_legacy_models_remain_compatible_and_separate():
    payload = {
        "name": "Old project",
        "product": "Penny",
        "audience": ["Account holders"],
        "assumptions": [],
        "user_goals": ["Edit profile"],
        "business_goals": ["Accurate details"],
        "journeys": ["Account overview"],
        "constraints": [],
        "source_file": "paper-1",
    }
    assert models.ProjectBrief.model_validate(payload).source_file == "paper-1"
    with pytest.raises(ValidationError):
        contracts.ProjectBrief.model_validate(payload)
    assert contracts.ParticipantAction is models.ParticipantAction
    assert contracts.SessionResult is models.SessionResult
