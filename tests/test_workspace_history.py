"""Controller review controls, critical regression and below-target fallback."""

from types import SimpleNamespace

import pytest
from test_research import _run

from design_loop import config, evaluation
from design_loop import workspace_history as history
from design_loop.adapters.build import ROOT
from design_loop.storage import ConflictError


@pytest.fixture(scope="module")
def reports(tmp_path_factory):
    root = tmp_path_factory.mktemp("ranking")
    cfg = config.load_config()
    example = ROOT / "examples/profile"
    inputs = (
        config.load_brief(example / "brief.yaml"),
        config.load_study(example / "study.yaml", cfg),
        cfg,
    )
    missed = _run(root / "missed", inputs, 1)
    good = _run(root / "good", inputs, 2)
    return missed, good


def test_first_comparison_does_not_count_parent_twice(monkeypatch, reports):
    missed, good = reports
    c = SimpleNamespace(iteration={"parent": "one"})
    monkeypatch.setattr(history, "prior", lambda c: [{"report": missed}])
    inputs = history.comparisons(c)
    assert inputs["history"] == [] and inputs["parent"] == inputs["best"] == missed
    comparison = evaluation.compare_rounds(
        good, inputs["parent"], config.load_config(), inputs["history"]
    )
    assert comparison.comparable and not comparison.review_reasons


def test_selection_keeps_an_earlier_winner_even_with_newer_high_score(reports):
    missed, good = reports
    blocker = missed.findings[0].model_copy(update={"severity": "critical"})
    parent = good.model_copy(update={"edition": 1, "build_ref": "old"})
    child = good.model_copy(update={"findings": [blocker], "build_ref": "new"})
    result = history.rank({"child": child, "parent": parent})
    assert result["candidate"] == "parent" and result["eligible"]
    assert result["alternatives"][0]["critical"] == 1
    assert history.rank({"child": good, "parent": parent})["candidate"] == "parent"


def test_unqualified_and_incomparable_candidates_cannot_start_validation(reports):
    missed, good = reports
    weak = history.rank({"one": missed})
    assert not weak["eligible"] and weak["candidate"] == "one"
    other = good.model_copy(update={"protocol": "other"})
    mixed = history.rank({"one": missed, "two": other})
    assert mixed["candidate"] is None and not mixed["eligible"]


@pytest.mark.parametrize(
    "target,revision", [("old", 2), ("current", 1), ("current", None)]
)
def test_review_requires_current_packet_and_revision(target, revision):
    c = SimpleNamespace(doc=lambda kind: {"id": "current", "rev": 2})
    with pytest.raises(ConflictError, match="target revision"):
        history.decide(c, {"target": target, "target_revision": revision})


@pytest.mark.parametrize(
    "invalid", ["defer", "reject", "orphaned", "unsubmitted", "wrong-build"]
)
def test_continue_requires_matching_approved_revision(monkeypatch, invalid):
    monkeypatch.setattr(history.penny, "edition", lambda *args: 1)
    finding = {
        "id": "promotion.destination-missed",
        "build_ref": "current",
        "acceptance_check": "discovery",
    }
    thread = {
        "thread_id": "thread",
        "finding_ref": finding["id"],
        "target_ref": "current",
        "status": "open",
    }
    disposition = {
        "response": "adapt",
        "thread_id": "thread",
        "proposal": "labels",
        "protected_impact": [],
        "finding_ref": finding["id"],
        "brief_id": "brief",
    }
    docs = {
        "feedback": {"threads": [thread], "dispositions": [disposition]},
        "findings": [finding],
        "brief_responses": [disposition],
    }
    c = SimpleNamespace(
        iid="i",
        root=None,
        source_commit="base",
        iteration={"number": 1},
        config=SimpleNamespace(max_iterations=2),
        read=lambda kind, *args: docs[kind],
    )
    data = {"change": "labels", "thread": "thread"}
    assert history._approval(c, data)["acceptance_check"] == "discovery"
    if invalid == "orphaned":
        thread["status"] = "orphaned"
    elif invalid == "wrong-build":
        thread["target_ref"] = "other"
    elif invalid == "unsubmitted":
        docs["brief_responses"] = []
    else:
        disposition["response"] = invalid
    with pytest.raises(ConflictError, match="answered discovery"):
        history._approval(c, data)
