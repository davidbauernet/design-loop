"""Separate the holdout from development and bind it to the nominated archive."""

import json
from types import SimpleNamespace

import pytest
from test_research import _evidence
from test_workspace_history import reports as reports  # noqa: PLC0414 - pytest fixture
from test_workspace_research import tested as tested  # noqa: PLC0414 - pytest fixture

from design_loop import config, research, workspace_history, workspace_research
from design_loop import workspace_validation as validation
from design_loop.adapters.build import ROOT
from design_loop.storage import ConflictError, IntegrityError


@pytest.fixture
def holdout(tested):
    c, development, _, _ = tested
    brief = config.load_brief(ROOT / "examples/profile/brief.yaml")
    panel = research.make_panel(brief, c.study, c.config, holdout=True, run_key=c.rid)
    c.panel = lambda iteration, holdout=False: panel if holdout else development
    c.ledger.latest_document = lambda *args: {"rev": 1, "id": "reservation"}
    c.db = SimpleNamespace(
        execute=lambda *args: [
            {"body": json.dumps([a.model_dump(mode="json") for a in development])}
        ]
    )
    archive = {
        k: c.read(k, c.iid) for k in ("release", "qa_receipt", "fidelity", "canvas")
    }
    archive.update(
        iteration=c.iid,
        number=1,
        refs={"fidelity": "fidelity-ref"},
        study_plan={"holdout_ids": [a.profile_id for a in panel]},
    )
    return c, archive, panel


@pytest.mark.parametrize("condition", ["success", "miss", "incomplete"])
def test_holdout_scores_are_independent(holdout, condition, monkeypatch):
    c, scene, panel = holdout
    root = c.root / "validation"
    assert validation._panel(c, scene)[0] == panel
    original = research.scripted_inputs

    def misses(a, edition):
        if a.slot == 0 and condition == "miss":
            return original(a.model_copy(update={"cohort": "fresh"}), edition)
        return original(a, edition)

    monkeypatch.setattr(research, "scripted_inputs", misses)
    evidence = {
        a.id: [
            _evidence(
                a,
                1,
                root,
                c.config,
                kind="validation",
                outcome="infrastructure"
                if a.slot == 0 and condition == "incomplete"
                else None,
            )
        ]
        for a in panel
    }
    report, _ = workspace_research.synthesize(
        c, panel, evidence, root / "reports", validation=scene
    )
    assert report.kind == "validation" and not report.comparisons
    assert report.scores.holdout == report.scores.overall
    assert report.scores.recurring is None and report.scores.fresh is None
    assert (
        validation.outcome(report)
        == {
            "success": "validated",
            "miss": "review required",
            "incomplete": "incomplete",
        }[condition]
    )
    if condition == "incomplete":
        assert report.scores.overall.aggregate is None
    else:
        assert report.scores.overall.metrics["completion"].earned == (
            8 if condition == "success" else 7
        )
    with pytest.raises(ConflictError, match="locked holdout"):
        workspace_research.synthesize(
            c, c.panel(c.iteration), evidence, root / "reports", validation=scene
        )


@pytest.mark.parametrize(
    "change",
    ["profile", "behavior", "cohort", "duplicate", "device", "missing", "replaced"],
)
def test_mismatched_or_exposed_profiles_fail_closed(holdout, change):
    c, scene, panel = holdout
    first = c.panel(c.iteration)[0]
    if change == "profile":
        scene["study_plan"]["holdout_ids"][0] = first.profile_id
        panel[0] = panel[0].model_copy(update={"profile_id": first.profile_id})
    if change == "behavior":
        panel[0] = panel[0].model_copy(update={"persona": first.persona})
    if change == "cohort":
        panel[0] = panel[0].model_copy(update={"cohort": "fresh"})
    if change == "duplicate":
        panel[1] = panel[0]
    if change == "device":
        panel[0] = panel[0].model_copy(update={"device": "mobile"})
    if change == "missing":
        panel.pop()
    if change == "replaced":
        c.ledger.latest_document = lambda *args: {"rev": 2, "id": "other"}
    with pytest.raises(IntegrityError):
        validation._panel(c, scene)


def test_validation_uses_earlier_winner_and_rejects_selection_drift(
    reports, monkeypatch
):
    missed, good = reports
    old = good.model_copy(update={"edition": 1, "build_ref": "old-build"})
    child = good.model_copy(
        update={
            "findings": [missed.findings[0].model_copy(update={"severity": "critical"})]
        }
    )
    assert validation.outcome(child) == "review required"
    ranking = workspace_history.rank({"one": old, "two": child})
    cfg = config.RunConfig(agent_adapter="scripted")
    study = config.load_study(ROOT / "examples/profile/study.yaml", cfg)
    choice = {**ranking, "decision_ref": "select", "outcome": "awaiting validation"}
    c = SimpleNamespace(
        config=cfg, study=study, rid="run", iid="two", read=lambda *args: choice
    )
    prior = {
        "iteration": "one",
        "run_id": "run",
        "report": old,
        "config": cfg.model_dump(mode="json"),
        "study": study.model_dump(mode="json"),
    }
    head = {
        "iteration": "two",
        "report": child,
        "decision": {
            "action": "select",
            "direction_ref": "one",
            "actor": "human",
            "target": "review",
        },
        "review_plan": {"ranking": ranking},
        "refs": {"decision": "select", "feedback": "review"},
    }
    monkeypatch.setattr(workspace_history, "prior", lambda c: [prior])
    assert validation.selected(c, head) is prior
    choice["candidate"] = "two"
    with pytest.raises(IntegrityError, match="eligible winner"):
        validation.selected(c, head)


def test_holdout_cannot_be_consumed_twice():
    c = SimpleNamespace(
        run={"phase": "VALIDATING"}, iid="i", read=lambda *args: {"iteration": "i"}
    )
    with pytest.raises(ConflictError, match="unused"):
        validation.begin(c)


@pytest.mark.parametrize(
    "field,value",
    [
        ("action", "select"),
        ("target", "development"),
        ("target_revision", 2),
        ("reason", " "),
    ],
)
def test_failed_validation_requires_fenced_closure(field, value, monkeypatch):
    packet = {
        "review_id": "validation",
        "review_revision": 1,
        "outcome": "review required",
    }
    monkeypatch.setattr(validation, "summary", lambda c: packet)
    command = {
        "action": "finish",
        "target": "validation",
        "target_revision": 1,
        "reason": "acknowledged",
        "change": None,
        "candidate": None,
        "thread": None,
    }
    command[field] = value
    with pytest.raises(ConflictError, match="current validation review"):
        validation.finish(None, command)


def test_controller_selection_requires_authorized_automatic_review(
    reports, monkeypatch
):
    from design_loop.workspace_automation import POLICY

    cfg = config.RunConfig(agent_adapter="scripted", mode="autonomous")
    study = config.load_study(ROOT / "examples/profile/study.yaml", cfg)
    report = reports[1].model_dump(mode="json")
    ranking = workspace_history.rank({"winner": report})
    choice = {**ranking, "decision_ref": "select", "outcome": "awaiting validation"}
    c = SimpleNamespace(
        config=cfg,
        study=study,
        rid="run",
        iid="winner",
        sandboxed=True,
        read=lambda *args: choice,
    )
    head = {
        "iteration": "winner",
        "run_id": "run",
        "report": report,
        "config": cfg.model_dump(mode="json"),
        "study": study.model_dump(mode="json"),
        "decision": {
            "action": "select",
            "direction_ref": "winner",
            "actor": "controller",
            "target": "review",
        },
        "review_plan": {
            "ranking": ranking,
            "automation": POLICY,
            "report_ref": "evidence",
        },
        "refs": {
            "decision": "select",
            "feedback": "review",
            "study_report": "evidence",
        },
    }
    monkeypatch.setattr(workspace_history, "prior", lambda c: [])
    assert validation.selected(c, head) is head
    for change in [{"automation": "invented"}, {"report_ref": "other"}]:
        with pytest.raises(IntegrityError, match="eligible winner"):
            validation.selected(
                c, {**head, "review_plan": {**head["review_plan"], **change}}
            )
    c.sandboxed = False
    with pytest.raises(IntegrityError, match="eligible winner"):
        validation.selected(c, head)
