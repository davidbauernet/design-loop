"""Decision priority and fail-closed automatic job dispatch."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from design_loop import cli
from design_loop import workspace_automation as policy
from design_loop.adapters import build
from design_loop.storage import ConflictError, new_id


def command(*args):
    return cli.dispatch(cli.parser().parse_args([*map(str, args), "--json"]))


def test_autonomous_checks_isolation_at_start_and_resume(monkeypatch, tmp_path):
    monkeypatch.setenv("DESIGN_LOOP_PROJECTS", str(tmp_path))
    profile = build.ROOT / "examples/profile"
    command("init", "--project", "penny", "--brief", profile / "brief.yaml")
    args = [
        "start",
        "penny",
        "--mode",
        "autonomous",
        "--source-ref",
        "fixture:penny",
        "--offline",
        "--study",
        profile / "study.yaml",
    ]
    with pytest.raises(ValueError, match="sandbox-jobs"):
        command(*args)

    def unavailable(_):
        raise RuntimeError("no delegated cgroup")

    monkeypatch.setattr(policy.authoring, "require", unavailable)
    state, code = command(*args, "--sandbox-jobs")
    assert code == 5 and state["status"] == "BLOCKED"
    assert state["reason"] == "no delegated cgroup"
    resumed, code = command(
        "resume",
        state["run_id"],
        "--expected-revision",
        state["revision"],
        "--request-id",
        new_id(),
    )
    assert code == 5 and resumed["reason"] == "no delegated cgroup"
    assert not resumed["handoff"] and not resumed["research"]


@pytest.mark.parametrize("spent,uncertain", [(0, 1), (1000000, 0)])
def test_no_dispatch_when_charge_unknown_or_cap_reached(monkeypatch, spent, uncertain):
    c = SimpleNamespace(
        config=SimpleNamespace(
            agent_adapter="scripted", limits=SimpleNamespace(cost_limit_usd=1)
        ),
        sandboxed=True,
        db=Mock(),
        rid="run",
    )
    c.db.execute.return_value.fetchone.return_value = (spent, uncertain)
    monkeypatch.setattr(policy.authoring, "require", lambda _: None)
    with pytest.raises(ConflictError, match="cost limit"):
        policy.require(c)


@pytest.fixture
def report():
    return {
        "gate_passed": True,
        "scores": {"overall": {"coverage_complete": True}},
        "findings": [],
        "comparisons": {},
    }


@pytest.mark.parametrize(
    "trigger",
    ["coverage", "gate", "critical", "incomparable", "plateau", "decline", "journey"],
)
def test_evidence_holds_override_selection_and_round_limit(report, trigger):
    if trigger == "coverage":
        report["scores"]["overall"]["coverage_complete"] = False
    elif trigger == "gate":
        report["gate_passed"] = False
    elif trigger == "critical":
        report["findings"].append({"severity": "critical"})
    else:
        report["comparisons"]["parent"] = {
            "comparable": trigger != "incomparable",
            "review_reasons": [] if trigger == "incomparable" else [trigger],
        }
    action, reason = policy.rule(
        report, {"candidate": "earlier", "eligible": True}, last=True, can_revise=True
    )
    assert action is None and reason


@pytest.mark.parametrize(
    "candidate,eligible,last,approved,expected",
    [
        ("earlier", True, True, False, "select"),
        ("current", False, True, True, "finish"),
        ("current", False, False, True, "continue"),
        ("current", False, False, False, None),
        (None, False, True, True, None),
    ],
)
def test_section_26_rule(report, candidate, eligible, last, approved, expected):
    assert (
        policy.rule(
            report,
            {"candidate": candidate, "eligible": eligible},
            last=last,
            can_revise=approved,
        )[0]
        == expected
    )
