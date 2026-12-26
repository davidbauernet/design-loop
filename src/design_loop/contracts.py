"""Data contracts for the plan's v3 workflow.

The legacy pilot continues to import its contracts from `models`. Workflows
validate reference ownership, current revisions and actor authority separately.
"""

from __future__ import annotations

from types import MappingProxyType
from typing import Annotated, Literal

from pydantic import AwareDatetime, Field, field_validator, model_validator
from pydantic.json_schema import models_json_schema

from .models import (
    ClarificationResolution,
    CreativeBrief,
    DesignChange,
    GateCheck,
    Items,
    ParticipantAction,
    Persona,
    Positive,
    Record,
    Scenario,
    SessionResult,
    StudyPlan,
    Text,
)
from .models import Envelope as LegacyEnvelope
from .models import ResearchFinding as LegacyResearchFinding


class Envelope(LegacyEnvelope):
    @field_validator("version", mode="before")
    @classmethod
    def integer_version(cls, version: object) -> object:
        if type(version) is not int:
            raise ValueError("envelope version must be an integer")
        return version


class ProjectBrief(Record):
    name: Text
    product: Text
    audience: Items
    assumptions: list[Text]
    user_goals: Items
    business_goals: Items
    journeys: Items
    constraints: list[Text]
    source_ref: Text | None


class Board(Record):
    id: Text
    title: Text


Position = Annotated[int, Field(strict=True, ge=-(2**53 - 1), le=2**53 - 1)]


class Frame(Record):
    id: Text
    board: Text
    title: Text
    screen: Text
    state: Text
    device: Text
    width: Positive
    height: Positive
    x: Position
    y: Position
    component: Text
    fixture_ref: Text


class CanvasManifest(Record):
    version: Literal[1]
    boards: tuple[Board, ...] = Field(min_length=1)
    frames: tuple[Frame, ...]

    @field_validator("version", mode="before")
    @classmethod
    def integer_version(cls, version: object) -> object:
        if type(version) is not int:
            raise ValueError("canvas version must be an integer")
        return version

    @model_validator(mode="after")
    def references(self) -> CanvasManifest:
        board_ids = {board.id for board in self.boards}
        if len(board_ids) != len(self.boards):
            raise ValueError("duplicate board ID")
        if len({frame.id for frame in self.frames}) != len(self.frames):
            raise ValueError("duplicate frame ID")
        if any(frame.board not in board_ids for frame in self.frames):
            raise ValueError("frame references an unknown board")
        return self


class DesignManifest(Record):
    commit: Text
    canvas_ref: Text
    layout_digest: Text
    design_digest: Text
    inventory_ref: Text
    element_map_ref: Text
    references_by_frame: dict[Text, Text] = Field(min_length=1)
    approval_ref: Text


class InteractionSpec(Record):
    screen: Text
    element: Text
    state: Text
    trigger: Text
    preconditions: list[Text]
    action: Text
    destination: Text | None
    feedback: Text
    return_behavior: Text
    check: Text


class ClarificationRequest(Record):
    key: Text
    design_ref: Text
    frame_id: Text
    element: Text | None
    question: Text
    ambiguity: Text
    alternatives: Items
    blocking: bool
    blocked_jobs: list[Text]


class PrototypeManifest(Record):
    design_ref: Text
    spec_ref: Text
    commit: Text
    lock_digest: Text
    fixture_ref: Text
    environment_ref: Text
    product_digest: Text
    build_digest: Text
    bundle_ref: Text
    setup_ref: Text


class FidelityReport(Record):
    build_ref: Text
    design_ref: Text
    checks: list[GateCheck] = Field(min_length=1)
    open_blockers: list[Text]

    @model_validator(mode="after")
    def distinct_checks(self) -> FidelityReport:
        if len({check.key for check in self.checks}) != len(self.checks):
            raise ValueError("duplicate fidelity gate keys")
        return self

    @property
    def passed(self) -> bool:
        required = [check for check in self.checks if check.required]
        return (
            bool(required)
            and not self.open_blockers
            and all(check.result == "pass" for check in required)
        )

    def covers(self, keys: set[str] | frozenset[str]) -> bool:
        return keys.issubset({check.key for check in self.checks if check.required})


class ResearchFinding(LegacyResearchFinding):
    build_ref: Text
    frame_ids: list[Text]


Point = Annotated[float, Field(ge=0, allow_inf_nan=False, strict=True)]


class ReviewThread(Record):
    thread_id: Text
    target_ref: Text
    frame_id: Text | None
    element: Text | None
    point: tuple[Point, Point] | None
    message_refs: Items
    finding_ref: Text | None
    status: Literal["open", "resolved", "orphaned"]

    @model_validator(mode="after")
    def anchor(self) -> ReviewThread:
        if self.frame_id is None and (
            self.element is not None or self.point is not None
        ):
            raise ValueError("a point or element anchor requires a frame ID")
        return self


class Direction(Record):
    preview_refs: Items
    finding_refs: list[Text]
    rationale: Text
    expected_benefit: Text
    tradeoffs: Items
    protected_impact: list[Text]
    acceptance_check: Text


class IterationManifest(Record):
    iteration: Text
    commit: Text
    canvas_ref: Text
    spec_ref: Text
    review_ref: Text
    branch: Text
    number: Positive
    parent: Text | None
    design_ref: Text
    build_ref: Text | None
    study_ref: Text
    gate_ref: Text | None
    report_ref: Text
    session_refs: list[Text]
    decision_refs: list[Text]
    artifact_index: Text


class ReviewDecision(Record):
    action: Literal[
        "continue",
        "redirect",
        "select",
        "finish",
        "extend",
        "approve",
        "decline",
        "choose_direction",
        "request_changes",
        "reject_directions",
    ]
    actor: Literal["human", "controller"]
    target: Text
    target_revision: Positive
    direction_ref: Text | None
    rationale: Text
    constraints: list[Text]
    at: AwareDatetime

    @model_validator(mode="after")
    def direction_choice(self) -> ReviewDecision:
        if self.action == "choose_direction" and self.direction_ref is None:
            raise ValueError("a chosen direction requires a direction reference")
        if self.actor != "human" and self.action in {
            "choose_direction",
            "request_changes",
            "reject_directions",
            "extend",
        }:
            raise ValueError("only a human can direct creative review or extend limits")
        return self


CONTRACTS = MappingProxyType(
    {
        model.__name__: model
        for model in (
            Envelope,
            ProjectBrief,
            CreativeBrief,
            StudyPlan,
            Persona,
            Scenario,
            Board,
            Frame,
            CanvasManifest,
            DesignManifest,
            InteractionSpec,
            ClarificationRequest,
            ClarificationResolution,
            PrototypeManifest,
            GateCheck,
            FidelityReport,
            ParticipantAction,
            SessionResult,
            ResearchFinding,
            DesignChange,
            ReviewThread,
            Direction,
            IterationManifest,
            ReviewDecision,
        )
    }
)


def schema(name: str | None = None) -> dict:
    """Return a named contract schema or a bundle of all v3 schemas in `$defs`."""
    if name is not None:
        model = CONTRACTS.get(name)
        if model is None:
            raise ValueError(f"unknown contract {name!r}")
        return model.model_json_schema()

    _, bundle = models_json_schema(
        [(model, "validation") for model in CONTRACTS.values()],
        title="Design Loop v3 contracts",
    )
    return bundle
