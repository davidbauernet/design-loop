from __future__ import annotations

from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

Text = Annotated[str, Field(min_length=1)]
Items = Annotated[list[Text], Field(min_length=1)]
Positive = Annotated[int, Field(gt=0, strict=True)]
Nonnegative = Annotated[int, Field(ge=0, strict=True)]
Role = Literal[
    "human",
    "controller",
    "designer",
    "engineer",
    "generator",
    "participant",
    "qa",
    "researcher",
]
Mode = Literal["supervised", "autonomous", "creative_director", "research_only"]
Cohort = Literal["recurring", "fresh", "holdout"]
Outcome = Literal[
    "verified",
    "failed",
    "abandoned",
    "limit",
    "prototype_defect",
    "infrastructure",
    "interrupted",
    "excluded",
]
VALID_OUTCOMES = frozenset({"verified", "failed", "abandoned", "limit"})


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, frozen=True)


class Envelope(Record):
    version: Literal[1]
    id: Text
    correlation: Text
    run: Text
    iteration: Text | None
    sender: Role
    recipient: Role
    kind: Text
    input_revision: Positive
    at: AwareDatetime
    payload_ref: Text


class ProjectBrief(Record):
    name: Text
    product: Text
    audience: Items
    assumptions: list[Text]
    user_goals: Items
    business_goals: Items
    journeys: Items
    constraints: list[Text]
    source_file: Text | None


class CreativeBrief(Record):
    principles: Items
    references: list[Text]
    protected: list[Text]
    freedom: Text
    approved_by: Text


class StudyPlan(Record):
    scenario_ids: Items
    required_devices: Items
    profile_ids: Items
    holdout_ids: Items
    rubric_ref: Text
    config_ref: Text
    model_refs: Items
    exclusions: list[Text]

    @model_validator(mode="after")
    def disjoint(self) -> StudyPlan:
        ids = self.profile_ids + self.holdout_ids
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate or exposed holdout")
        for values in (self.scenario_ids, self.required_devices):
            if len(set(values)) != len(values):
                raise ValueError("duplicate study plan references")
        return self


class Persona(Record):
    name: Text
    motivation: Text
    background: Text
    habits: Items
    expertise: Text
    patience: Text
    trust: Text
    price_sensitivity: Text
    device: Text
    abandonment: Items
    evidence: list[Text]


class Scenario(Record):
    goal: Text
    start_path: Text
    fixture_ref: Text
    required: bool
    outcome_check: Text
    destinations: Items
    action_baseline: Positive
    synthetic_inputs: dict[Text, Text] = Field(default_factory=dict)

    @model_validator(mode="after")
    def local_start(self) -> Scenario:
        if (
            not self.start_path.startswith("/")
            or self.start_path.startswith("//")
            or "\\" in self.start_path
            or ".." in self.start_path.split("/")
        ):
            raise ValueError("scenario start must use a safe local path")
        if len(set(self.destinations)) != len(self.destinations):
            raise ValueError("duplicate required destination")
        return self


class Screen(Record):
    key: Text
    node: Text
    page: Text
    state: Text
    width: Positive
    height: Positive
    screenshot_ref: Text
    jsx_ref: Text


class DesignManifest(Record):
    file_id: Text
    url: Text
    snapshot: Text
    screens: list[Screen] = Field(min_length=1)
    inventory_ref: Text
    node_map_ref: Text

    @model_validator(mode="after")
    def screen_keys(self) -> DesignManifest:
        if len({screen.key for screen in self.screens}) != len(self.screens):
            raise ValueError("duplicate design screen keys")
        return self


class InteractionSpec(Record):
    screen: Text
    element: Text
    node: Text
    trigger: Text
    preconditions: list[Text]
    action: Text
    destination: Text | None
    feedback: Text
    return_behavior: Text
    check: Text


class ClarificationRequest(Record):
    key: Text
    file_id: Text
    screen: Text
    node: Text
    question: Text
    ambiguity: Text
    alternatives: Items
    blocking: bool
    blocked_jobs: list[Text]


class ClarificationResolution(Record):
    request_ref: Text
    decision: Text
    rationale: Text
    decided_by: Literal["designer", "human"]
    spec_ref: Text
    changed_screens: list[Text]
    checks: Items


class PrototypeManifest(Record):
    design_ref: Text
    spec_ref: Text
    commit: Text
    lock_digest: Text
    fixture_ref: Text
    environment_ref: Text
    build_digest: Text
    setup_ref: Text


class GateCheck(Record):
    key: Text
    required: bool
    result: Literal["pass", "fail", "unavailable"]
    evidence: Items
    reason: Text


class FidelityReport(Record):
    build_ref: Text
    snapshot: Text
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


class ParticipantAction(Record):
    action: Literal[
        "click", "scroll", "type", "key", "hover", "back", "wait", "complete", "abandon"
    ]
    x: Nonnegative | None = None
    y: Nonnegative | None = None
    value: Text | None = None
    observation: Text
    expectation: Text

    @model_validator(mode="after")
    def arguments(self) -> ParticipantAction:
        if self.action in ("click", "hover"):
            if self.x is None or self.y is None:
                raise ValueError("viewport coordinate required")
        elif self.x is not None or self.y is not None:
            raise ValueError("unexpected coordinates")
        if (self.action in ("type", "key", "scroll", "wait")) != (
            self.value is not None
        ):
            raise ValueError("invalid value")
        return self

    def check_viewport(self, width: int, height: int) -> None:
        if (
            self.x is not None
            and self.y is not None
            and (self.x >= width or self.y >= height)
        ):
            raise ValueError("coordinate lies outside the live viewport")


class SessionResult(Record):
    assignment: Text
    build_ref: Text
    outcome: Outcome
    actions: Nonnegative
    proof_ref: Text | None
    interview_ref: Text | None
    event_refs: Items
    trust_rating: Annotated[int, Field(ge=1, le=5, strict=True)] | None

    @model_validator(mode="after")
    def proof(self) -> SessionResult:
        if self.outcome == "verified" and not self.proof_ref:
            raise ValueError("verified outcome needs independent evidence")
        return self


class ResearchFinding(Record):
    goal: Text
    observation: Text
    category: Literal[
        "design", "copy", "architecture", "implementation", "product", "simulation"
    ]
    affected: Nonnegative
    eligible: Positive
    severity: Literal["critical", "high", "medium", "low"]
    confidence: Literal["high", "medium", "low"]
    owner: Role
    evidence: Items
    acceptance_check: Text

    @model_validator(mode="after")
    def denominator(self) -> ResearchFinding:
        if self.affected > self.eligible:
            raise ValueError("invalid count")
        return self


class DesignChange(Record):
    finding_ref: Text
    response: Literal["accept", "adapt", "defer", "reject"]
    rationale: Text
    proposal: Text | None
    protected_impact: list[Text]
    verification_ref: Text | None


class IterationManifest(Record):
    spec_ref: Text | None = None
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
        "continue", "redirect", "select", "finish", "extend", "approve", "decline"
    ]
    actor: Literal["human", "controller"]
    target: Text
    rationale: Text
    constraints: list[Text]
    at: AwareDatetime
