"""Exercise two real Penny builds and an independent validation without credentials."""

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from design_loop import (
    cli,
    config,
    evaluation,
    release,
    workspace_history,
    workspace_panel,
    workspace_study,
)
from design_loop.adapters import agents, participant, workspace_session
from design_loop.storage import ConflictError, IntegrityError, Ledger, new_id
from design_loop.workspace import Workspace

MODEL = "accounts/fireworks/models/offline"


@pytest.mark.parametrize("scenario", ["promotion", "profile.promotion"])
@pytest.mark.parametrize("correct, expected", [(7, False), (8, True)])
def test_comprehension_retest_requires_locked_target(
    monkeypatch, scenario, correct, expected
):
    finding = {
        "id": f"{scenario}.comprehension",
        "build_ref": "parent-build",
        "affected": 2,
        "eligible": 8,
        "evidence": ["first-impression.json"],
        "acceptance_check": "Meet the locked comprehension target.",
    }
    baseline = evaluation._metric(6, 8).model_dump()
    docs = {
        "findings": [finding],
        "study_report": {
            "build_ref": "parent-build",
            "scores": {
                "overall": {
                    "coverage_complete": True,
                    "metrics": {"comprehension": baseline},
                }
            },
        },
    }
    c = SimpleNamespace(
        read=lambda kind, iid: docs[kind],
        iid="child",
        study=SimpleNamespace(
            rubric=SimpleNamespace(thresholds=config.Targets(comprehension=90))
        ),
        config=SimpleNamespace(targets=config.Targets(comprehension=80)),
    )
    monkeypatch.setattr(
        workspace_history, "choices", lambda *_: {"labels": "Clarify section names"}
    )
    request = {
        "change": "labels",
        "thread": None,
        "finding": finding["id"],
        "reason": "Retest the offering.",
    }
    with pytest.raises(ConflictError, match="metric"):
        workspace_history._model_revision(c, request | {"metric": "trust"}, [])
    plan = workspace_history._model_revision(c, request, [])
    assert plan["metric"] == "comprehension" and "90%" in plan["acceptance_check"]
    docs["revision"] = plan | {"parent": "parent", "baseline": baseline}
    report = SimpleNamespace(
        build_ref="child-build",
        comparisons={"parent": SimpleNamespace(comparable=True)},
        scores=SimpleNamespace(
            overall=SimpleNamespace(
                metrics={"comprehension": evaluation._metric(correct, 8)},
                coverage_complete=True,
            )
        ),
        findings=[SimpleNamespace(id=finding["id"], affected=8 - correct, eligible=8)]
        if correct < 8
        else [],
    )
    assert workspace_history.retest(c, report)["accepted"] is expected


def test_partial_baseline_cannot_pass_a_retest():
    docs = {
        "revision": {
            "parent": "parent",
            "metric": "trust",
            "baseline": evaluation._metric(1, 4).model_dump(),
            "disposition": {"finding_ref": "promotion.continuation"},
        },
        "study_report": {"scores": {"overall": {"coverage_complete": False}}},
        "findings": [{"id": "promotion.continuation", "affected": 1, "eligible": 1}],
    }
    c = SimpleNamespace(iid="child", read=lambda kind, iid: docs[kind])
    report = SimpleNamespace(
        build_ref="child-build",
        comparisons={"parent": SimpleNamespace(comparable=True)},
        scores=SimpleNamespace(
            overall=SimpleNamespace(
                metrics={"trust": evaluation._metric(32, 32)},
                coverage_complete=True,
            )
        ),
        findings=[],
    )
    result = workspace_history.retest(c, report)
    assert result["comparable"] and result["observed"]["score"] == 100
    assert result["accepted"] is None


class Offline:
    """Deterministic replies to public packets, with no DOM, fixture or agent fallback."""

    def __init__(self):
        self.calls = 0
        self.impressions = 0
        self.abandon = None

    async def invoke(self, view, output_type, max_tokens, *, model):
        self.calls += 1
        assert view.image.startswith("data:image/png;base64,")
        if view.stage == "impression":
            self.impressions += 1
            assert view.goal is None and view.history is None
            result = output_type(
                offering="personal budgeting",
                audience="people managing their own finances",
                first_action="Check my balance",
                noticed=["budget summary", "account link"],
            )
        elif view.stage == "action":
            assert view.goal and not view.action_feedback
            # Known viewport coordinates for this offline test of editions one and three.
            account, edit, tab, title, save = (
                [(1176, 39), (1094, 205), (582, 307), (513, 484), (391, 554)]
                if view.device == "desktop"
                else [(321, 33), (312, 155), (260, 232), (195, 440), (105, 597)]
            )

            def click(point):
                return {"action": "click", "x": point[0], "y": point[1]}

            step = [
                click(account),
                click(edit),
                click(tab),
                click(title),
                {"action": "key", "value": "Control+a"},
                {"action": "type", "value": "Product Designer"},
                click(save),
                {"action": "complete"},
            ][len(view.history)]
            if self.impressions == self.abandon and len(view.history) == 1:
                step = {"action": "abandon"}
            result = output_type(
                **step, observation="I see the form.", expectation="Save my title."
            )
        else:
            confident = self.impressions > 8
            result = output_type(
                helped="The title field",
                confusion="I was uncertain which section to open.",
                needed="A clearer overview",
                would_continue=confident,
                trust_rating=5 if confident else 2,
            )
        return agents.ModelCall(result, model, 100, 20, f"reply-{self.calls}")


def command(*args, expected=0):
    result, code = cli.dispatch(
        cli.parser().parse_args([str(a) for a in args] + ["--json"])
    )
    assert code == expected, result.get("reason", result)
    return result


def change(state, verb, *args, request=None, expected=0):
    return command(
        verb,
        state["run_id"],
        *args,
        "--expected-revision",
        state["revision"],
        "--request-id",
        request or new_id(),
        expected=expected,
    )


def panel(state, *, cap="1", request=None, expected=0):
    return change(
        state,
        "panel",
        "--model",
        MODEL,
        "--input-rate",
        "1",
        "--output-rate",
        "2",
        "--run-cap-usd",
        "3",
        "--panel-cap-usd",
        cap,
        "--approve",
        workspace_panel.APPROVAL,
        request=request,
        expected=expected,
    )


def grade(state, tmp_path, *, ambiguous=False):
    packet = command("semantic", state["run_id"])
    assert set(packet) == {"stage", "target", "rubric", "answers"}
    assert all(set(a) == {"id", "impression"} for a in packet["answers"])
    reviewer = "alex" if packet["stage"] == "initial" else "sam"
    submission = {
        "target": packet["target"],
        "reviewer": reviewer,
        "decisions": [
            {
                "id": a["id"],
                "offering": True,
                "audience": True,
                "cues": ["budget_summary", "account_entry"],
                "ambiguous": ambiguous and i == 0,
                "rationale": "The response names the intended audience, budgeting and both cues.",
            }
            for i, a in enumerate(packet["answers"])
        ],
    }
    path = tmp_path / "review.json"
    if reviewer == "sam":
        assert len(packet["answers"]) == 1
        path.write_text(json.dumps(submission | {"reviewer": "Alex"}))
        with pytest.raises(ConflictError, match="independent"):
            change(state, "semantic", "--file", path)
    path.write_text(json.dumps(submission))
    return change(state, "semantic", "--file", path)


def review(state, action, *args):
    packet = state["validation"] or state["research"]
    return change(
        state,
        "review",
        "--target",
        packet["review_id"],
        "--target-revision",
        packet["review_revision"],
        "--action",
        action,
        "--reason",
        "Review the confidence evidence against the saved checks.",
        *args,
    )


@pytest.fixture
def checkpoint(tmp_path, monkeypatch):
    backup = os.getenv("DESIGN_LOOP_PHASE45_BACKUP")
    if not backup:
        pytest.skip("needs a verified Phase 3 checkpoint")
    projects = tmp_path / "projects"
    root = projects / "penny"
    monkeypatch.setenv("DESIGN_LOOP_PROJECTS", str(projects))
    with Ledger.restore(backup, root) as ledger:
        (rid,) = ledger.conn.execute("SELECT id FROM runs").fetchone()
        isolated = Workspace(ledger, rid, ledger.project_for_run(rid)).sandboxed

    provider = Offline()
    authorize = workspace_panel.authorize
    monkeypatch.setattr(
        workspace_panel,
        "authorize",
        lambda c, data: authorize(
            c,
            data,
            provider=provider,
            settings=participant.ModelSettings(MODEL, 1000, "1", "2"),
        ),
    )
    monkeypatch.setattr(
        workspace_session,
        "_clicks",
        lambda *_: pytest.fail("scripted participant invoked"),
    )
    if not isolated:
        # This machine can exercise trusted fixtures only. Keep real sandboxed jobs in CI.
        monkeypatch.setattr(Workspace, "sandboxed", property(lambda _: True))
    return rid, root, provider, isolated


@pytest.mark.parametrize("signal", ["pause", "cancel"])
def test_stop_during_panel(checkpoint, monkeypatch, signal):
    rid, root, provider, _ = checkpoint
    checkpoint_step = Workspace.checkpoint

    def stop(self, reason, *args, **kwargs):
        result = checkpoint_step(self, reason, *args, **kwargs)
        if reason == "journal browser dispatch":
            state = command("status", rid)
            flags = (
                ["--reason", "Operator stopped collection"]
                if signal == "cancel"
                else []
            )
            queued = change(state, signal, *flags, expected=3)
            assert queued["queued"] == signal
        return result

    monkeypatch.setattr(Workspace, "checkpoint", stop)
    result = panel(command("status", rid), expected=3 if signal == "pause" else 0)
    assert result["status"] == ("PAUSED" if signal == "pause" else "CANCELLED")
    if signal == "pause":
        resumed = change(result, "resume")
        assert "panel" in resumed["next_actions"]
        assert resumed["phase"] == "TESTING" and not resumed["research"]
    else:
        assert result["next_actions"] == []
        with Ledger(root) as ledger, pytest.raises(ConflictError, match="not active"):
            release.verify(Workspace(ledger, rid, ledger.project_for_run(rid)))
        with pytest.raises(ConflictError):
            panel(result)
    assert provider.calls == 0
    assert command("verify", rid)["verified"]


@pytest.mark.parametrize("feedback", [False, True])
def test_cancel_during_board_publication(tmp_path, checkpoint, monkeypatch, feedback):
    rid, root, provider, _ = checkpoint
    # One complete attempt leaves too little budget for the second.
    collected = panel(command("status", rid), cap="0.010312")
    assert collected["semantic_review"]["pending"] == 1
    if feedback:
        reviewed = grade(collected, tmp_path)
        original = reviewed["research"]["index"]
        assert (root / original).is_file()
        comments = tmp_path / "Penny.comments.json"
        comments.write_text(
            json.dumps(
                {
                    "version": 1,
                    "threads": [
                        {
                            "id": "t1",
                            "frame": "overview-mobile",
                            "x": 278,
                            "y": 204,
                            "resolved": False,
                            "createdAt": 1,
                            "messages": [
                                {
                                    "id": "m1",
                                    "author": {"kind": "user", "name": "Reviewer"},
                                    "at": 1,
                                    "text": "Explain the sections.",
                                }
                            ],
                        }
                    ],
                }
            )
        )

    class Crash(BaseException):
        pass

    def crash(_):
        raise Crash

    with monkeypatch.context() as patch, pytest.raises(Crash):
        patch.setattr(workspace_study, "publish", crash)
        if feedback:
            change(
                reviewed,
                "feedback",
                "--target",
                reviewed["research"]["review_id"],
                "--file",
                comments,
            )
        else:
            grade(collected, tmp_path)
    interrupted = command("status", rid)
    assert interrupted["phase"] == "AWAITING_REVIEW"
    assert interrupted["research"]["index"] is None
    assert "review" not in interrupted["next_actions"]
    cancelled = change(interrupted, "cancel", "--reason", "Close without a board")
    assert cancelled["status"] == "CANCELLED"
    checked = command("verify", rid)
    assert checked["verified"] and checked["research"]["counted"] == 1
    report = command("report", rid, "--open-index-path")
    assert report["research"] == checked["research"]
    assert report["research"]["index"] is None and not report["scored_study"]
    html = Path(report["pilot"]["path"]).read_text()
    if feedback:
        assert original not in html
    assert provider.impressions == 1
    with Ledger(root) as ledger, ledger.transaction() as db:
        db.execute("UPDATE charges SET actual=actual+1")
    with pytest.raises(IntegrityError):
        command("verify", rid)


@pytest.mark.parametrize("queued", [False, True])
def test_offline_stop_after_crash(checkpoint, monkeypatch, queued):
    rid, _, provider, _ = checkpoint
    checkpoint_step = Workspace.checkpoint

    class SimulatedCrash(BaseException):
        pass

    def crash(self, reason, *args, **kwargs):
        result = checkpoint_step(self, reason, *args, **kwargs)
        if reason == "journal browser dispatch":
            if not queued:
                raise SimulatedCrash
            assert (
                change(command("status", rid), "pause", expected=3)["queued"] == "pause"
            )
        if reason == "record browser attempt":
            raise SimulatedCrash
        return result

    with monkeypatch.context() as patch:
        patch.setattr(Workspace, "checkpoint", crash)
        with pytest.raises(SimulatedCrash):
            panel(command("status", rid))
    state = command("status", rid)
    if queued:
        assert state["next_actions"] == ["resume"] and state["queued"] == "pause"
        assert state["panel"]["pending"] == 8 and not state["panel"]["interrupted"]
        with pytest.raises(ConflictError):
            panel(state)
        state = change(state, "resume", expected=3)
        assert state["status"] == "PAUSED"
    else:
        assert state["panel"]["interrupted"] == 1
    cancelled = change(state, "cancel", "--reason", "Close interrupted panel")
    assert cancelled["status"] == "CANCELLED" and not cancelled["panel"]["interrupted"]
    assert command("verify", rid)["verified"]
    report = command("report", rid, "--open-index-path")
    assert not report["scored_study"] and report["panel"]["pending"] == 8
    assert Path(report["pilot"]["path"]).is_file()
    assert provider.calls == 0


@pytest.mark.parametrize(
    "earlier",
    [True, False] if os.getenv("DESIGN_LOOP_TEST_CHILD_WINNER") == "1" else [True],
)
def test_penny_model_loop(tmp_path, monkeypatch, checkpoint, earlier):
    rid, root, provider, isolated = checkpoint
    if earlier:
        # The child resolves a confidence issue but loses a required save.
        provider.abandon = 9
    state = command("status", rid)
    key = new_id()
    first = panel(state, request=key)
    assert first == panel(state, request=key)
    assert first["semantic_review"]["pending"] == 8
    assert first["research"] is None and provider.impressions == 8
    assert command("verify", rid)["verified"]
    first = grade(first, tmp_path, ambiguous=True)
    assert first["semantic_review"]["stage"] == "second"
    first = grade(first, tmp_path)
    report = first["research"]
    assert report["counted"] == 8 and report["metrics"]["completion"] == 100
    assert "promotion.continuation" in report["findings"]
    assert "promotion.destination-missed" not in report["findings"]
    assert not any(".detour-" in finding for finding in report["findings"])
    with pytest.raises(ConflictError):
        review(first, "continue", "--change", "labels", "--finding", "foreign")
    with monkeypatch.context() as child:
        if not isolated:
            child.setattr(Workspace, "sandboxed", property(lambda _: False))
        next_build = review(
            first,
            "continue",
            "--change",
            "overview",
            "--finding",
            "promotion.continuation",
        )
    assert next_build["parent"] == first["active_iteration"]
    assert next_build["base_commit"] == first["release"]["commit"]
    assert next_build["handoff"] and "build" in next_build["next_actions"]
    child = change(next_build, "build")
    assert child["release"]["commit"] != first["release"]["commit"]
    assert "study" not in child["next_actions"]
    with pytest.raises(ConflictError):
        change(child, "study")
    second = grade(panel(child), tmp_path)
    retest = second["research"]["retest"]
    assert retest["observed"]["score"] == 100 and retest["baseline"]["score"] == 25
    assert retest["accepted"] and retest["comparable"]
    assert second["research"]["metrics"]["completion"] == (87.5 if earlier else 100)
    assert second["research"]["qualifies"] is (not earlier)
    winner, rejected = (first, second) if earlier else (second, first)
    assert second["research"]["ranking"]["candidate"] == winner["active_iteration"]
    with pytest.raises(ConflictError):
        review(second, "select", "--candidate", rejected["active_iteration"])
    selected = review(second, "select", "--candidate", winner["active_iteration"])
    assert selected["phase"] == "VALIDATING" and selected["validation"] is None
    assert "validate" not in selected["next_actions"] and provider.impressions == 16
    target = selected["panel_target"]
    assert target["commit"] == winner["release"]["commit"]
    assert target["iteration"] == winner["active_iteration"]
    assert target["kind"] == "validation"
    assert (root / target["reference_path"] / "manifest.json").is_file()
    assert (root / target["qa_path"] / "result.json").is_file()
    with Ledger(root) as ledger:
        ledger.backup(tmp_path / "selected")
    validation = panel(selected)
    assert validation["semantic_review"]["pending"] == 8
    assert "panel" not in validation["next_actions"]
    result = grade(validation, tmp_path)
    assert result["status"] == "FINISHED" and result["phase"] == "COMPLETE"
    assert result["validation"]["outcome"] == "validated"
    assert result["validation"]["commit"] == winner["release"]["commit"]
    assert result["validation"]["iteration"] == winner["active_iteration"]
    assert result["research"] == second["research"]
    assert result["validation"]["counted"] == 8 and provider.impressions == 24
    with Ledger(root) as ledger:
        ledger.backup(tmp_path / "finished", base=tmp_path / "selected")
    restored = tmp_path / "restored"
    monkeypatch.setenv("DESIGN_LOOP_PROJECTS", str(restored))
    with Ledger.restore(
        tmp_path / "finished", restored / "penny", base=tmp_path / "selected"
    ) as ledger:
        assert command("verify", rid)["validation"] == result["validation"]
        view = command("index", rid)
        assert Path(view["path"]).is_file()
        assert command("status", rid)["revision"] == result["revision"]
        with ledger.transaction() as db:
            db.execute(
                "UPDATE charges SET actual=actual+1 WHERE rowid=(SELECT max(rowid) FROM charges)"
            )
        with pytest.raises(IntegrityError):
            command("verify", rid)
    # Independent branch of this NONBILLABLE test only. A truncated panel cannot pass.
    limited = tmp_path / "limited"
    monkeypatch.setenv("DESIGN_LOOP_PROJECTS", str(limited))
    with Ledger.restore(tmp_path / "selected", limited / "penny"):
        incomplete = panel(selected, cap="0.009192")
        assert incomplete["phase"] == "AWAITING_REVIEW"
        assert incomplete["validation"]["outcome"] == "incomplete"
        assert incomplete["validation"]["aggregate"] is None
        with pytest.raises(ConflictError):
            panel(incomplete)
        closed = review(incomplete, "finish")
        assert closed["status"] == "FINISHED"
        assert command("verify", rid)["selection"]["outcome"] == "incomplete"

    # The same offline controller must also withhold success for complete
    # validation evidence that falls below a required threshold.
    _below_target(tmp_path / "selected", tmp_path, monkeypatch, provider)


def _below_target(backup, tmp_path, monkeypatch, provider):
    failed = tmp_path / "below-target"
    monkeypatch.setenv("DESIGN_LOOP_PROJECTS", str(failed))
    with Ledger.restore(backup, failed / "penny") as ledger:
        (rid,) = ledger.conn.execute("SELECT id FROM runs").fetchone()
        provider.abandon = provider.impressions + 1
        missed = grade(panel(command("status", rid)), tmp_path)
        assert missed["phase"] == "AWAITING_REVIEW"
        assert missed["validation"]["outcome"] == "review required"
        assert missed["validation"]["coverage_complete"]
        assert missed["validation"]["metrics"]["completion"] == 87.5
        with pytest.raises(ConflictError):
            review(missed, "continue", "--change", "labels", "--metric", "trust")
        closed = review(missed, "finish")
        assert closed["status"] == "FINISHED"
        assert command("verify", rid)["selection"]["outcome"] == "review required"
