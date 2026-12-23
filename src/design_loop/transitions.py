"""Legal workflow and operational state transitions."""

from collections.abc import Mapping
from types import MappingProxyType


class TransitionError(ValueError):
    """The requested state change is illegal or lacks its exit guard."""


PHASE_EDGES: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "INITIALIZED": frozenset({"PREPARING_FILE"}),
        "PREPARING_FILE": frozenset({"DESIGNING", "IMPLEMENTING"}),
        "DESIGNING": frozenset({"IMPLEMENTING"}),
        "IMPLEMENTING": frozenset({"VERIFYING", "AWAITING_CLARIFICATION"}),
        "AWAITING_CLARIFICATION": frozenset({"IMPLEMENTING", "DESIGNING"}),
        "VERIFYING": frozenset(
            {"TESTING", "IMPLEMENTING", "DESIGNING", "AWAITING_CLARIFICATION"}
        ),
        "TESTING": frozenset(
            {"SYNTHESIZING", "VERIFYING", "IMPLEMENTING", "DESIGNING"}
        ),
        "SYNTHESIZING": frozenset({"AWAITING_REVIEW", "FINALIZING"}),
        "AWAITING_REVIEW": frozenset({"FINALIZING", "PREPARING_FILE", "COMPLETE"}),
        "FINALIZING": frozenset({"PREPARING_FILE", "VALIDATING", "COMPLETE"}),
        "VALIDATING": frozenset({"COMPLETE", "AWAITING_REVIEW"}),
        "COMPLETE": frozenset(),
    }
)

TERMINAL_STATUSES = frozenset({"FAILED", "CANCELLED", "FINISHED"})

STATUS_EDGES: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "RUNNING": frozenset(
            {
                "PAUSED",
                "RETRY_PENDING",
                "BLOCKED",
                "BUDGET_EXHAUSTED",
                "RECOVERING",
                "FAILED",
                "CANCELLED",
                "FINISHED",
            }
        ),
        "PAUSED": frozenset({"RUNNING", "RECOVERING", "CANCELLED"}),
        "RETRY_PENDING": frozenset({"RECOVERING", "CANCELLED"}),
        "BLOCKED": frozenset({"RECOVERING", "CANCELLED"}),
        "BUDGET_EXHAUSTED": frozenset({"RECOVERING", "CANCELLED"}),
        "RECOVERING": frozenset(
            {
                "RUNNING",
                "PAUSED",
                "BLOCKED",
                "RETRY_PENDING",
                "BUDGET_EXHAUSTED",
                "FAILED",
                "CANCELLED",
            }
        ),
        **{status: frozenset() for status in TERMINAL_STATUSES},
    }
)


def phase_destinations(phase: str, mode: str) -> frozenset[str]:
    choices = PHASE_EDGES[phase]
    if mode == "research_only":
        choices = choices - {"DESIGNING"}
        if phase == "VERIFYING":
            choices = choices | {"SYNTHESIZING"}
    elif phase == "PREPARING_FILE":
        choices = choices - {"IMPLEMENTING"}
    return choices


def validate_phase(before: str, after: str, mode: str, *, guard: bool = False) -> None:
    if before not in PHASE_EDGES or after not in PHASE_EDGES:
        raise TransitionError(f"unknown phase in {before} → {after}")
    if mode == "research_only" and after == "DESIGNING":
        raise TransitionError("research-only runs cannot enter DESIGNING")
    if before == after:
        return
    if after not in phase_destinations(before, mode):
        raise TransitionError(f"illegal {mode} phase edge {before} → {after}")
    if not guard:
        raise TransitionError(f"phase exit guard is unsatisfied for {before} → {after}")


def validate_status(before: str, after: str, phase: str) -> None:
    if before not in STATUS_EDGES or after not in STATUS_EDGES:
        raise TransitionError(f"unknown status in {before} → {after}")
    if after == "FINISHED" and phase != "COMPLETE":
        raise TransitionError("FINISHED requires the COMPLETE phase")
    if before != after and after not in STATUS_EDGES[before]:
        raise TransitionError(f"illegal status edge {before} → {after}")


def validate_change(
    before_phase: str,
    before_status: str,
    after_phase: str,
    after_status: str,
    mode: str,
    *,
    guard: bool = False,
) -> None:
    validate_status(before_status, after_status, after_phase)
    validate_phase(before_phase, after_phase, mode, guard=guard)
    if (
        before_phase != after_phase
        and before_status != "RUNNING"
        and (before_status, after_status, before_phase)
        != ("PAUSED", "RUNNING", "AWAITING_REVIEW")
    ):
        raise TransitionError(f"phase cannot advance while {before_status}")
    if after_status in {"FAILED", "CANCELLED"} and before_phase != after_phase:
        raise TransitionError("early closure must preserve the interrupted phase")
