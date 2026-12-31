from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import Field, model_validator

from .models import (
    Cohort,
    CreativeBrief,
    Items,
    Mode,
    Nonnegative,
    Persona,
    Positive,
    ProjectBrief,
    Record,
    Scenario,
    Text,
)

Percent = Annotated[float, Field(ge=0, le=100, allow_inf_nan=False, strict=True)]
Fraction = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False, strict=True)]
PositiveNumber = Annotated[float, Field(gt=0, allow_inf_nan=False, strict=True)]
PositiveWeight = Annotated[int, Field(ge=0, le=100, strict=True)]


class PanelConfig(Record):
    recurring: Positive = 6
    fresh: Nonnegative = 2
    holdout: Positive = 8


class Device(Record):
    width: Positive
    height: Positive
    scale: PositiveNumber = 1


def default_devices() -> dict[str, Device]:
    return {
        "desktop": Device(width=1440, height=900),
        "mobile": Device(width=390, height=844),
    }


class BrowserConfig(Record):
    engine: Literal["chromium"] = "chromium"
    locale: Text = "en-US"
    timezone: Text = "UTC"
    record_video: bool = True
    trace: bool = True
    screenshots: bool = True


class Limits(Record):
    parallel_sessions: Positive = 3
    actions_per_task: Positive = Field(default=25, le=25)
    session_minutes: Positive = Field(default=15, le=15)
    session_retries: Nonnegative = 2
    transient_retries: Nonnegative = 2
    fidelity_repairs: Nonnegative = 3
    clarification_rounds: Positive = 3
    lease_seconds: Positive = 120
    heartbeat_seconds: Positive = 30
    max_output_tokens_per_call: Positive = 4096
    cost_limit_usd: PositiveNumber | None = None
    recording_retention_days: Positive = 30

    @model_validator(mode="after")
    def heartbeat(self) -> Limits:
        if self.heartbeat_seconds >= self.lease_seconds:
            raise ValueError("heartbeat must be shorter than the lease")
        return self


class Gates(Record):
    geometry_px: PositiveNumber = 4
    pixel_fraction: Fraction = 0.02
    pixelmatch_threshold: Fraction = 0.1
    critical_allowed: Literal[0] = 0
    accessibility: Literal["WCAG-2.2-AA"] = "WCAG-2.2-AA"


class Weights(Record):
    completion: PositiveWeight = 30
    comprehension: PositiveWeight = 15
    discovery: PositiveWeight = 15
    trust: PositiveWeight = 10
    efficiency: PositiveWeight = 10
    clarity: PositiveWeight = 10
    accessibility: PositiveWeight = 10

    @model_validator(mode="after")
    def total(self) -> Weights:
        if sum(self.model_dump().values()) != 100:
            raise ValueError("metric weights must total 100")
        return self


class Targets(Record):
    completion: Percent = 90
    comprehension: Percent = 90
    plateau_points: Percent = 3
    plateau_rounds: Positive = 2
    regression_points: Percent = 5


class RunConfig(Record):
    schema_version: Literal[1] = 1
    mode: Mode = "supervised"
    branch: Text = "main"
    paper_adapter: Literal["auto", "fixture", "offline", "host", "mcp", "direct"] = (
        "auto"
    )
    agent_adapter: Literal["sdk", "scripted", "host"] = "sdk"
    max_iterations: Positive = 3
    panel: PanelConfig = Field(default_factory=PanelConfig)
    devices: dict[Text, Device] = Field(default_factory=default_devices, min_length=1)
    browser: BrowserConfig = Field(default_factory=BrowserConfig)
    limits: Limits = Field(default_factory=Limits)
    gates: Gates = Field(default_factory=Gates)
    weights: Weights = Field(default_factory=Weights)
    targets: Targets = Field(default_factory=Targets)

    @model_validator(mode="after")
    def device_coverage(self) -> RunConfig:
        if not all(
            device.isascii() and device.replace("_", "").replace("-", "").isalnum()
            for device in self.devices
        ):
            raise ValueError("device keys must be safe identifiers")
        if self.panel.recurring < len(self.devices) or self.panel.holdout < len(
            self.devices
        ):
            raise ValueError(
                "recurring and holdout allocations must cover every configured device"
            )
        if self.panel.fresh and self.panel.fresh < len(self.devices):
            raise ValueError(
                "nonempty fresh allocation must cover every configured device"
            )
        if self.branch in {".", ".."} or "/" in self.branch or "\\" in self.branch:
            raise ValueError("branch must be a single safe path component")
        return self


class BriefInput(Record):
    product: ProjectBrief
    creative: CreativeBrief


class Rubric(Record):
    accepted_offering: Items
    accepted_audience: Items
    essential_cues: dict[Text, Items] = Field(min_length=1)
    thresholds: Targets | None = None


class ProfileFixture(Record):
    cohort: Cohort
    slot: Nonnegative
    persona: Persona
    edition: Positive | None = None

    @model_validator(mode="after")
    def fixture_edition(self) -> ProfileFixture:
        if (self.cohort == "recurring") != (self.edition is None):
            raise ValueError("fresh and holdout fixtures require a panel edition")
        return self


class StudyInput(Record):
    schema_version: Literal[1] = 1
    scenarios: dict[Text, Scenario] = Field(min_length=1)
    rubric: Rubric
    required_devices: Items | None = None
    exclusions: list[Text] = Field(default_factory=list)
    profile_fixtures: dict[Text, ProfileFixture] = Field(default_factory=dict)

    @model_validator(mode="after")
    def unique_study_slots(self) -> StudyInput:
        if self.required_devices and len(set(self.required_devices)) != len(
            self.required_devices
        ):
            raise ValueError("duplicate required device")
        slots = {
            (fixture.cohort, fixture.edition, fixture.slot)
            for fixture in self.profile_fixtures.values()
        }
        if len(slots) != len(self.profile_fixtures):
            raise ValueError("duplicate fixture panel slot")
        behaviors = {
            fixture.persona.model_dump_json(exclude={"device", "evidence", "name"})
            for fixture in self.profile_fixtures.values()
        }
        if len(behaviors) != len(self.profile_fixtures):
            raise ValueError("duplicate behavioral profile across study fixtures")
        if (
            not any(scenario.required for scenario in self.scenarios.values())
            and not self.exclusions
        ):
            raise ValueError(
                "a study without required tasks must declare its coverage exclusions"
            )
        return self


DEFAULT_CONFIG = Path(__file__).resolve().parents[2] / "config" / "defaults.yaml"
INPUT_BYTE_LIMIT = 2_000_000


class UniqueKeyLoader(yaml.SafeLoader):
    pass


def _unique_mapping(loader: UniqueKeyLoader, node: yaml.MappingNode) -> dict[Any, Any]:
    loader.flatten_mapping(node)
    values: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node)
        if not isinstance(key, str) or key in values:
            raise ValueError(f"invalid or repeated configuration key {key!r}")
        values[key] = loader.construct_object(value_node)
    return values


UniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _unique_mapping
)


def _load_mapping(path: str | Path) -> dict[str, Any]:
    path = Path(path)
    with path.open("rb") as stream:
        body = stream.read(INPUT_BYTE_LIMIT + 1)
    if len(body) > INPUT_BYTE_LIMIT:
        raise ValueError(f"configuration exceeds {INPUT_BYTE_LIMIT} bytes")
    try:
        value = yaml.load(body, Loader=UniqueKeyLoader)
    except yaml.YAMLError as error:
        raise ValueError(f"invalid YAML in {path.name}") from error
    if not isinstance(value, dict):
        raise ValueError(f"{path.name} must contain a YAML mapping")  # noqa: TRY004
    return value


def _overlay(base: Mapping[str, Any], overrides: Mapping[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in overrides.items():
        previous = merged.get(key)
        merged[key] = (
            _overlay(previous, value)
            if isinstance(previous, Mapping) and isinstance(value, Mapping)
            else value
        )
    return merged


def load_config(
    path: str | Path | None = None, overrides: Mapping[str, Any] | None = None
) -> RunConfig:
    defaults = (
        _load_mapping(DEFAULT_CONFIG)
        if DEFAULT_CONFIG.is_file()
        else RunConfig().model_dump()
    )
    project = _load_mapping(path) if path is not None else {}
    return RunConfig.model_validate(
        _overlay(_overlay(defaults, project), overrides or {})
    )


def load_brief(path: str | Path) -> BriefInput:
    return BriefInput.model_validate(_load_mapping(path))


def load_study(path: str | Path, config: RunConfig) -> StudyInput:
    study = StudyInput.model_validate(_load_mapping(path))
    devices = set(study.required_devices or config.devices)
    if not devices.issubset(config.devices):
        raise ValueError("required study device is missing from the run configuration")
    if devices != set(config.devices) and not study.exclusions:
        raise ValueError("a device subset must declare its exclusions")
    for fixture in study.profile_fixtures.values():
        if fixture.persona.device not in devices or fixture.slot >= getattr(
            config.panel, fixture.cohort
        ):
            raise ValueError("profile fixture is outside the configured panel")
    return study
