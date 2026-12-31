from __future__ import annotations

import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Sequence
from fractions import Fraction
from itertools import pairwise
from typing import Literal

from pydantic import Field

from .config import RunConfig, StudyInput
from .models import (
    VALID_OUTCOMES,
    Cohort,
    DesignChange,
    FidelityReport,
    GateCheck,
    Nonnegative,
    Persona,
    Positive,
    Record,
    ResearchFinding,
    Scenario,
    SessionResult,
    Text,
)

REQUIRED_GATE_KEYS = frozenset(
    {
        "coverage",
        "geometry",
        "visual_comparison",
        "runtime",
        "functionality",
        "accessibility",
        "readiness",
    }
)
ACCESSIBILITY_KEYS = frozenset(
    {"axe", "keyboard", "focus", "names", "targets", "contrast"}
)


class Assignment(Record):
    id: Text
    profile_id: Text
    persona: Persona
    device: Text
    cohort: Cohort
    scenario_id: Text
    scenario: Scenario
    slot: Nonnegative


class FirstImpression(Record):
    offering: Text
    audience: Text
    first_action: Text
    noticed: list[Text]


class Interview(Record):
    helped: Text
    confusion: Text
    needed: Text
    would_continue: bool
    trust_rating: int = Field(ge=1, le=5, strict=True)


class ImpressionReview(Record):
    reviewer: Text
    ambiguous: bool = False
    offering: bool
    audience: bool
    cues: list[Text]
    rationale: Text


class AttemptRecord(Record):
    attempt: Positive
    session_id: Text | None = None
    browser_context: Text | None = None
    result: SessionResult
    destinations: list[Text] = Field(default_factory=list)
    first_impression: FirstImpression | None = None
    first_impression_ref: Text | None = None
    impression_reviews: list[ImpressionReview] = Field(default_factory=list)
    impression_review_needed: bool = False
    interview: Interview | None = None
    artifacts: dict[Text, Text] = Field(default_factory=dict)
    screens: list[Text] = Field(default_factory=list)
    counted: bool = False
    diagnostic: Text | None = None


class Metric(Record):
    earned: float
    possible: Nonnegative
    score: float | None
    score_numerator: int | None
    score_denominator: Positive | None

    @property
    def exact_score(self) -> Fraction | None:
        if self.score_numerator is None or self.score_denominator is None:
            return None
        return Fraction(self.score_numerator, self.score_denominator)


class Scorecard(Record):
    metrics: dict[Text, Metric]
    aggregate: float | None
    aggregate_numerator: int | None
    aggregate_denominator: Positive | None
    coverage_complete: bool
    expected_assignments: Nonnegative
    counted_assignments: Nonnegative
    impressions: Nonnegative
    missing: list[Text]
    meets_targets: bool | None

    @property
    def exact_aggregate(self) -> Fraction | None:
        if self.aggregate_numerator is None or self.aggregate_denominator is None:
            return None
        return Fraction(self.aggregate_numerator, self.aggregate_denominator)


class RoundScores(Record):
    overall: Scorecard
    recurring: Scorecard | None
    fresh: Scorecard | None
    holdout: Scorecard | None


class FindingRecord(ResearchFinding):
    id: Text
    screens: list[Text] = Field(default_factory=list)
    opinions: list[Text] = Field(default_factory=list)


class Comparison(Record):
    comparable: bool
    previous_edition: Positive
    recurring_delta: float | None = None
    overall_delta: float | None = None
    lost_profiles: list[Text] = Field(default_factory=list)
    new_critical: list[Text] = Field(default_factory=list)
    review_reasons: list[Text] = Field(default_factory=list)


class RoundReport(Record):
    schema_version: Literal[1] = 1
    edition: Positive
    build_ref: Text | None
    protocol: Text
    kind: Literal["iteration", "validation"]
    participant_adapter: Literal["scripted", "sdk", "host"] = "scripted"
    inference: dict[str, object] | None = None
    scores: RoundScores
    gates: FidelityReport | None
    gate_passed: bool
    accessibility: list[GateCheck]
    assignments: list[Assignment]
    attempts: list[AttemptRecord]
    findings: list[FindingRecord]
    strengths: list[Text]
    dispositions: list[DesignChange]
    exclusions: list[Text]
    limitations: list[Text]
    comparisons: dict[Text, Comparison]
    qualifies: bool

    @property
    def critical_count(self) -> int:
        return sum(finding.severity == "critical" for finding in self.findings)

    @property
    def high_count(self) -> int:
        return sum(finding.severity == "high" for finding in self.findings)


def _metric(earned: Fraction | int, possible: int) -> Metric:
    exact = Fraction(earned * 100, possible) if possible else None
    return Metric(
        earned=float(earned),
        possible=possible,
        score=float(exact) if exact is not None else None,
        score_numerator=exact.numerator if exact is not None else None,
        score_denominator=exact.denominator if exact is not None else None,
    )


def _normalize(text: str) -> str:
    return " ".join(re.findall(r"\w+", unicodedata.normalize("NFKC", text).casefold()))


def _matches(answer: str, matches: list[str]) -> bool:
    return _normalize(answer) in {_normalize(match) for match in matches}


def impression_needs_review(impression: FirstImpression, study: StudyInput) -> bool:
    rubric = study.rubric
    return not (
        _matches(impression.offering, rubric.accepted_offering)
        and _matches(impression.audience, rubric.accepted_audience)
        and all(
            any(
                _matches(noticed, aliases) for aliases in rubric.essential_cues.values()
            )
            for noticed in impression.noticed
        )
    )


def _judge(attempt: AttemptRecord, study: StudyInput) -> tuple[bool, set[str]]:
    impression = attempt.first_impression
    if impression is None:
        raise ValueError("first impression evidence is absent")
    rubric = study.rubric
    if attempt.impression_reviews:
        last = attempt.impression_reviews[-1]
        if set(last.cues) - rubric.essential_cues.keys():
            raise ValueError("review claims a cue outside the locked rubric")
        if len({review.reviewer for review in attempt.impression_reviews}) != len(
            attempt.impression_reviews
        ):
            raise ValueError("semantic second review must be independent")
        if len(attempt.impression_reviews) > 2:
            raise ValueError(
                "semantic scoring allows only an initial and a second review"
            )
        return last.offering and last.audience, set(last.cues)
    offering = _matches(impression.offering, rubric.accepted_offering)
    audience = _matches(impression.audience, rubric.accepted_audience)
    cues = {
        key
        for key, equivalents in rubric.essential_cues.items()
        if any(_matches(noticed, equivalents) for noticed in impression.noticed)
    }
    return offering and audience, cues


def assign_counted_attempts(
    assignments: Sequence[Assignment],
    attempts: Sequence[AttemptRecord],
) -> list[AttemptRecord]:
    assignment_ids = {assignment.id for assignment in assignments}
    if len(assignment_ids) != len(assignments):
        raise ValueError("duplicate assignment IDs")
    by_id: dict[str, list[AttemptRecord]] = defaultdict(list)
    sessions: set[str] = set()
    contexts: set[str] = set()
    for attempt in attempts:
        if attempt.result.assignment not in assignment_ids:
            raise ValueError("attempt references an unknown assignment")
        if attempt.session_id is not None:
            if attempt.session_id in sessions:
                raise ValueError("browser session was reused across attempts")
            sessions.add(attempt.session_id)
        if attempt.result.outcome in VALID_OUTCOMES:
            if (
                not attempt.counted
                or not attempt.session_id
                or not attempt.browser_context
            ):
                raise ValueError(
                    "counted attempt needs a unique browser session and context"
                )
            if attempt.browser_context in contexts:
                raise ValueError("browser context was reused across attempts")
            contexts.add(attempt.browser_context)
        by_id[attempt.result.assignment].append(attempt)
    normalized = []
    for assignment_id in (assignment.id for assignment in assignments):
        attempts_for_assignment = sorted(
            by_id[assignment_id], key=lambda attempt: attempt.attempt
        )
        if [item.attempt for item in attempts_for_assignment] != list(
            range(1, len(attempts_for_assignment) + 1)
        ):
            raise ValueError(
                f"assignment {assignment_id} has a duplicate or missing attempt number"
            )
        counted = [
            attempt
            for attempt in attempts_for_assignment
            if attempt.result.outcome in VALID_OUTCOMES
        ]
        if len(counted) > 1:
            raise ValueError(
                f"assignment {assignment_id} has more than one scored attempt"
            )
        if counted and counted[0] is not attempts_for_assignment[-1]:
            raise ValueError(
                f"assignment {assignment_id} cannot be retried after a scored attempt"
            )
        normalized.extend(
            attempt.model_copy(
                update={"counted": attempt.result.outcome in VALID_OUTCOMES}
            )
            for attempt in attempts_for_assignment
        )
    return normalized


def _scorecard(
    roster: Sequence[Assignment],
    counted: dict[str, AttemptRecord],
    study: StudyInput,
    config: RunConfig,
    accessibility: Sequence[GateCheck],
    expected_cohorts: Sequence[Cohort],
) -> Scorecard:
    required = [assignment for assignment in roster if assignment.scenario.required]
    present = [
        (assignment, counted[assignment.id])
        for assignment in required
        if assignment.id in counted
    ]
    missing = [
        f"No valid attempt for {assignment.id}"
        for assignment in required
        if assignment.id not in counted
    ]
    required_scenarios = {
        key for key, scenario in study.scenarios.items() if scenario.required
    }
    expected_assignments = sum(
        getattr(config.panel, cohort) for cohort in expected_cohorts
    ) * len(required_scenarios)
    if len(required) != expected_assignments:
        missing.append(
            f"Locked roster expects {expected_assignments} required assignments, found {len(required)}"
        )
    devices = set(study.required_devices or config.devices)
    for cohort in expected_cohorts:
        scheduled = [
            assignment for assignment in required if assignment.cohort == cohort
        ]
        if not scheduled:
            continue
        profiles = {assignment.profile_id for assignment in scheduled}
        if (
            len(profiles) != getattr(config.panel, cohort)
            or {assignment.device for assignment in scheduled} != devices
        ):
            missing.append(
                f"{cohort.capitalize()} profile or device coverage differs from the locked roster"
            )
        for profile in sorted(profiles):
            if {
                assignment.scenario_id
                for assignment in scheduled
                if assignment.profile_id == profile
            } != required_scenarios:
                missing.append(f"Required task coverage is missing for {profile}")
    required_profiles = {assignment.profile_id for assignment in required}
    impressions: dict[str, AttemptRecord] = {}
    for assignment, attempt in present:
        if attempt.first_impression is not None and attempt.first_impression_ref:
            impressions.setdefault(assignment.profile_id, attempt)
    missing.extend(
        f"No first impression for {profile}"
        for profile in sorted(required_profiles - impressions.keys())
    )
    pending_reviews = {
        profile
        for profile, attempt in impressions.items()
        if attempt.impression_review_needed and len(attempt.impression_reviews) != 2
    }
    missing.extend(
        f"Awaiting independent first-impression reviews for {profile}"
        for profile in sorted(pending_reviews)
    )
    judgments = [
        _judge(attempt, study)
        for profile, attempt in impressions.items()
        if profile not in pending_reviews
    ]
    ratings = [
        attempt.result.trust_rating
        for _, attempt in present
        if attempt.result.trust_rating is not None
    ]
    if len(ratings) != len(present):
        missing.append("Trust ratings are missing from one or more scored attempts")
    available_checks = {check.key: check for check in accessibility}
    if len(available_checks) != len(accessibility):
        raise ValueError("duplicate applicable accessibility checks")
    missing_checks = ACCESSIBILITY_KEYS - available_checks.keys()
    if missing_checks:
        missing.append(
            f"Missing accessibility checks: {', '.join(sorted(missing_checks))}"
        )

    verified = [
        (assignment, attempt)
        for assignment, attempt in present
        if attempt.result.outcome == "verified"
    ]
    efficiency = sum(
        (
            min(
                Fraction(1),
                Fraction(
                    assignment.scenario.action_baseline, max(1, attempt.result.actions)
                ),
            )
            for assignment, attempt in verified
        ),
        start=Fraction(0),
    )
    found = sum(
        len(set(assignment.scenario.destinations).intersection(attempt.destinations))
        for assignment, attempt in present
    )
    metrics = {
        "completion": _metric(len(verified), len(present)),
        "comprehension": _metric(
            sum(correct for correct, _ in judgments), len(judgments)
        ),
        "discovery": _metric(
            found,
            sum(len(assignment.scenario.destinations) for assignment, _ in present),
        ),
        "trust": _metric(sum(rating - 1 for rating in ratings), 4 * len(ratings)),
        "efficiency": _metric(efficiency, len(present)),
        "clarity": _metric(
            sum(len(cues) for _, cues in judgments),
            len(judgments) * len(study.rubric.essential_cues),
        ),
        "accessibility": _metric(
            sum(check.result == "pass" for check in accessibility), len(accessibility)
        ),
    }
    missing.extend(
        f"No denominator for {name}"
        for name, metric in metrics.items()
        if not metric.possible
    )
    weighted = None
    targets_met = None
    if not missing:
        weighted = sum(
            (
                Fraction(weight, 100) * metrics[name].exact_score
                for name, weight in config.weights.model_dump().items()
            ),
            start=Fraction(0),
        )
        targets = study.rubric.thresholds or config.targets
        targets_met = metrics["completion"].exact_score >= Fraction(
            str(targets.completion)
        ) and metrics["comprehension"].exact_score >= Fraction(
            str(targets.comprehension)
        )
    return Scorecard(
        metrics=metrics,
        aggregate=float(weighted) if weighted is not None else None,
        aggregate_numerator=weighted.numerator if weighted is not None else None,
        aggregate_denominator=weighted.denominator if weighted is not None else None,
        coverage_complete=not missing,
        expected_assignments=expected_assignments,
        counted_assignments=len(present),
        impressions=len(judgments),
        missing=missing,
        meets_targets=targets_met,
    )


def score_round(
    assignments: Sequence[Assignment],
    attempts: Sequence[AttemptRecord],
    study: StudyInput,
    config: RunConfig,
    accessibility: Sequence[GateCheck | dict],
    *,
    holdout: bool = False,
) -> RoundScores:
    logical_keys = {(item.profile_id, item.scenario_id) for item in assignments}
    if len(logical_keys) != len(assignments):
        raise ValueError(
            "a profile can only receive one assignment per scenario and build"
        )
    profiles: dict[str, tuple[str, Cohort]] = {}
    for item in assignments:
        if study.scenarios.get(item.scenario_id) != item.scenario:
            raise ValueError("assignment differs from the locked scenario")
        identity = (item.device, item.cohort)
        if (
            item.persona.device != item.device
            or profiles.setdefault(item.profile_id, identity) != identity
        ):
            raise ValueError(
                "a profile changed device or crossed cohorts within a round"
            )
    if len({attempt.result.build_ref for attempt in attempts}) > 1:
        raise ValueError("scoring cannot pool attempts from different candidate builds")
    checked = [GateCheck.model_validate(check) for check in accessibility]
    normalized = assign_counted_attempts(assignments, attempts)
    counted = {
        attempt.result.assignment: attempt for attempt in normalized if attempt.counted
    }
    cohorts = {}
    for cohort in ("recurring", "fresh", "holdout"):
        roster = [
            assignment for assignment in assignments if assignment.cohort == cohort
        ]
        cohorts[cohort] = (
            _scorecard(roster, counted, study, config, checked, [cohort])
            if roster
            else None
        )
    overall_cohorts = (
        ["holdout"]
        if holdout or cohorts["holdout"]
        else ["recurring"] + (["fresh"] if config.panel.fresh else [])
    )
    if cohorts["holdout"] and (cohorts["recurring"] or cohorts["fresh"]):
        raise ValueError("holdout results cannot be pooled with tested cohorts")
    return RoundScores(
        overall=_scorecard(
            assignments, counted, study, config, checked, overall_cohorts
        ),
        **cohorts,
    )


def sort_findings(findings: Sequence[FindingRecord]) -> list[FindingRecord]:
    severities = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    confidence = {"high": 0, "medium": 1, "low": 2}
    return sorted(
        findings,
        key=lambda item: (
            severities[item.severity],
            -Fraction(item.affected, item.eligible),
            confidence[item.confidence],
            item.id,
        ),
    )


def _cohort_mix(report: RoundReport) -> Counter:
    return Counter(
        (assignment.cohort, assignment.device, assignment.scenario_id)
        for assignment in report.assignments
        if assignment.scenario.required
    )


def _recurring_roster(report: RoundReport) -> set[tuple[str, str, str]]:
    return {
        (assignment.profile_id, assignment.device, assignment.scenario_id)
        for assignment in report.assignments
        if assignment.cohort == "recurring" and assignment.scenario.required
    }


def _comparable(current: RoundReport, prior: RoundReport) -> bool:
    return (
        current.kind == prior.kind == "iteration"
        and current.protocol == prior.protocol
        and _cohort_mix(current) == _cohort_mix(prior)
        and _recurring_roster(current) == _recurring_roster(prior)
    )


def _successful_recurring(report: RoundReport) -> set[tuple[str, str]]:
    successful = {
        attempt.result.assignment
        for attempt in report.attempts
        if attempt.counted and attempt.result.outcome == "verified"
    }
    return {
        (assignment.profile_id, assignment.scenario_id)
        for assignment in report.assignments
        if assignment.cohort == "recurring"
        and assignment.scenario.required
        and assignment.id in successful
    }


def _failed_recurring(report: RoundReport) -> set[tuple[str, str]]:
    failed = {
        attempt.result.assignment
        for attempt in report.attempts
        if attempt.counted and attempt.result.outcome != "verified"
    }
    return {
        (assignment.profile_id, assignment.scenario_id)
        for assignment in report.assignments
        if assignment.cohort == "recurring"
        and assignment.scenario.required
        and assignment.id in failed
    }


def _delta(current: Scorecard | None, prior: Scorecard | None) -> Fraction | None:
    if (
        current is None
        or prior is None
        or current.exact_aggregate is None
        or prior.exact_aggregate is None
    ):
        return None
    return current.exact_aggregate - prior.exact_aggregate


def compare_rounds(
    current: RoundReport,
    previous: RoundReport,
    config: RunConfig,
    history: Sequence[RoundReport] = (),
) -> Comparison:
    comparable = _comparable(current, previous)
    prior_critical = {
        finding.id for finding in previous.findings if finding.severity == "critical"
    }
    new_critical = [
        finding.id
        for finding in current.findings
        if finding.severity == "critical" and finding.id not in prior_critical
    ]
    reasons = ["New critical issue"] if new_critical else []
    if not comparable:
        return Comparison(
            comparable=False,
            previous_edition=previous.edition,
            new_critical=new_critical,
            review_reasons=reasons + ["Study protocols or matching cohorts differ"],
        )
    recurring_delta = _delta(current.scores.recurring, previous.scores.recurring)
    full_delta = _delta(current.scores.overall, previous.scores.overall)
    lost = _successful_recurring(previous).intersection(_failed_recurring(current))
    lost_profiles = sorted({profile for profile, _ in lost})
    if recurring_delta is not None and recurring_delta <= -Fraction(
        str(config.targets.regression_points)
    ):
        reasons.append("Recurring aggregate dropped by the regression threshold")
    if any(count >= 2 for count in Counter(scenario for _, scenario in lost).values()):
        reasons.append(
            "Two or more recurring profiles lost the same previously successful required journey"
        )
    if not reasons:
        series = [*history, previous, current]
        pairs = list(pairwise(series))[-config.targets.plateau_rounds :]
        deltas = [
            _delta(new.scores.recurring, old.scores.recurring)
            if _comparable(new, old)
            else None
            for old, new in pairs
        ]
        threshold = Fraction(str(config.targets.plateau_points))
        if len(deltas) == config.targets.plateau_rounds and all(
            change is not None and change < threshold for change in deltas
        ):
            reasons.append(
                "Recurring aggregate plateaued for the configured number of rounds"
            )
    return Comparison(
        comparable=True,
        previous_edition=previous.edition,
        recurring_delta=float(recurring_delta) if recurring_delta is not None else None,
        overall_delta=float(full_delta) if full_delta is not None else None,
        lost_profiles=lost_profiles,
        new_critical=new_critical,
        review_reasons=reasons,
    )


def rank_candidates(reports: Sequence[RoundReport]) -> list[RoundReport]:
    candidates = [report for report in reports if report.kind == "iteration"]
    if candidates and any(
        not _comparable(report, candidates[0]) for report in candidates
    ):
        return []
    measured = [
        report
        for report in candidates
        if report.scores.overall.exact_aggregate is not None
    ]
    eligible = [
        report
        for report in measured
        if report.qualifies and report.gate_passed and not report.critical_count
    ]
    pool = eligible or measured
    return sorted(
        pool,
        key=lambda report: (
            -report.scores.overall.exact_aggregate,
            -report.scores.overall.metrics["completion"].exact_score,
            report.high_count,
            report.edition,
        ),
    )
