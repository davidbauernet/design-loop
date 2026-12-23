"""Controller regressions for the implementation audit."""

import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from design_loop import cli, config, controller
from design_loop.adapters import build, paper
from design_loop.storage import ConflictError, Ledger

PROFILE = build.ROOT / "examples/profile"


def invoke(*args):
    return cli.dispatch(cli.parser().parse_args([str(a) for a in args]))


@pytest.fixture
def waiting(tmp_path, monkeypatch):
    monkeypatch.setenv("DESIGN_LOOP_PROJECTS", str(tmp_path))
    invoke("init", "--project", "p", "--brief", PROFILE / "brief.yaml")
    run, code = invoke("start", "p", "--study", PROFILE / "study.yaml", "--offline")
    assert code == 3
    assert run["phase"] == "AWAITING_CLARIFICATION"
    return run["run_id"], tmp_path / "p"


def test_interactive_replay_without_receipt_file(waiting, monkeypatch):
    rid, root = waiting

    def failed_mirror(*args):
        raise OSError("simulated failed write after checkpoint")

    with monkeypatch.context() as patch:
        patch.setattr(paper, "save", failed_mirror)
        result = invoke("pause", rid, "--request-id", "same")
    assert result[0]["status"] == "PAUSED"
    assert not (root / "receipts/same.json").exists()
    invoke("resume", rid)
    assert invoke("pause", rid, "--request-id", "same") == result
    with pytest.raises(ConflictError):
        invoke("cancel", rid, "--reason", "stop", "--request-id", "same")


@pytest.mark.parametrize(
    "command,status", [("pause", "PAUSED"), ("cancel", "CANCELLED")]
)
def test_operator_signal_during_writer_lease(waiting, command, status):
    rid, root = waiting
    with Ledger(root) as ledger:
        pid = ledger.project_for_run(rid)
        with ledger.lease(pid) as token:
            c = controller.Controller(ledger, rid, pid, token)
            args = ["--reason", "operator stop"] if command == "cancel" else []
            queued, code = invoke(command, rid, *args)
            assert code == 3 and queued["queued_control"] == command
            assert c.stop_requested()
            c.drive()
            assert not c.stop_requested()
            assert c.run["status"] == status
            if command == "cancel":
                assert c.iteration["state"] == "quarantined"


def test_timeout_keeps_deadline_and_checkpoint(waiting, monkeypatch):
    rid, _root = waiting

    def timed_out(*args, **kwargs):
        raise subprocess.TimeoutExpired("vite", 120)

    monkeypatch.setattr(build, "build", timed_out)
    result, code = invoke(
        "answer", rid, "CLR-001", "--file", PROFILE / "resolution.json"
    )
    assert code == 3 and result["status"] == "RETRY_PENDING"
    assert result["phase"] == "IMPLEMENTING" and result["retry"]["number"] == 1
    with pytest.raises(ConflictError, match="deadline"):
        invoke("resume", rid)


def test_retention_begins_on_closure(waiting, monkeypatch):
    rid, root = waiting
    with Ledger(root) as ledger:
        c = controller.Controller(ledger, rid, ledger.project_for_run(rid))
        folder = c.base / c.iid / "sessions/example"
        folder.mkdir(parents=True)
        (folder / "trace.zip").write_bytes(b"example")
        with ledger.transaction():
            c.seal(folder, c.iid)
        assert (
            c.db.execute(
                "SELECT expires FROM artifacts WHERE kind='recording'"
            ).fetchone()[0]
            is None
        )
    run, _ = invoke("cancel", rid, "--reason", "done")
    assert invoke("purge-expired", rid)[0]["removed"] == []
    later = (datetime.now(UTC) + timedelta(days=31)).isoformat()
    monkeypatch.setattr("design_loop.storage.ledger.utc_now", lambda: later)
    assert len(invoke("purge-expired", rid)[0]["removed"]) == 1
    assert "files have expired" in Path(run["artifact_paths"]["index"]).read_text()
    with Ledger(root) as ledger:
        ledger.artifacts.verify()


def test_directions_have_distinct_approved_content(tmp_path):
    file = paper.prepare(tmp_path, "working")
    labels = paper.design(file, 2)
    overview = paper.design(file, 3)
    assert labels["snapshot"] != overview["snapshot"]
    assert labels["inventory"]["text"][1] == "Job & Employer"
    assert overview["inventory"]["text"][:3] == file["inventory"]["text"]
    paper.publish(tmp_path, file, labels, "working")
    assert paper.readback(tmp_path, labels) == labels
    with pytest.raises(ValueError):
        paper.publish(tmp_path, file, overview, "working")


@pytest.mark.parametrize("limits", [{"actions_per_task": 26}, {"session_minutes": 16}])
def test_limits_match_browser(limits):
    with pytest.raises(ValueError):
        config.Limits(**limits)


@pytest.mark.skipif(
    os.getenv("DESIGN_LOOP_E2E") != "1",
    reason="production QA twice, with a deliberate 8px displacement on the first candidate",
)
def test_qa_repair_and_exhausted_sessions(waiting, monkeypatch):
    rid, root = waiting
    worker = build.worker
    releases = []

    def injected(command, *args, **kwargs):
        if command == "qa":
            if not releases:
                kwargs["fault"] = "displacement"
            result = worker(command, *args, **kwargs)
            releases.append(result)
            return result
        assert command == "session" and len(releases) == 2
        return {"outcome": "verified", "events": []}

    monkeypatch.setattr(build, "worker", injected)
    state, code = invoke(
        "answer", rid, "CLR-001", "--file", PROFILE / "resolution.json"
    )
    assert code == 3 and state["phase"] == "AWAITING_REVIEW", state["reason"]
    assert any(
        r["owner"] == "engineer" and r["gate"] == "geometry"
        for r in releases[0]["repair_routes"]
    )
    assert releases[0]["binding"]["build_ref"] != releases[1]["binding"]["build_ref"]
    assert not releases[1]["open_blockers"]
    packet = state["pending"][-1]
    assert packet["incomplete"] and packet["score"] is None
    assert packet["actions"] == ["finish"] and len(state["attempts"]) == 24
    assert not any(a["counted"] for a in state["attempts"])
    done, _ = invoke(
        "review", rid, "--action", "finish", "--reason", "record the missing coverage"
    )
    assert not done["selected"] and done["reason"] == "incomplete study"
    with Ledger(root) as db:
        db.artifacts.verify()
        assert (
            db.conn.execute("SELECT distinct build FROM assignments").fetchall()[0][0]
            == state["build"]
        )


def test_uncertain_cost_is_held_until_reconciled(waiting):
    from design_loop import budgets

    rid, root = waiting
    with Ledger(root) as ledger, ledger.transaction() as db:
        job = db.execute("SELECT id FROM jobs WHERE run=? LIMIT 1", (rid,)).fetchone()[
            0
        ]
        charge = budgets.reserve_cost(db, rid, job, 100, 200)
        budgets.mark_cost_unknown(db, charge)
    status, _ = invoke("status", rid)
    assert status["uncertain_charges"][0]["id"] == charge
    assert status["reserved_microdollars"] == 100
    settled, code = invoke(
        "reconcile-cost",
        rid,
        "--charge",
        charge,
        "--provider-ref",
        "synthetic-response",
        "--actual-microdollars",
        13,
        "--reason",
        "verified statement",
    )
    assert code == 0 and not settled["uncertain_charges"]
    assert settled["reserved_microdollars"] == 0 and settled["spent_microdollars"] == 13


@pytest.mark.skipif(
    os.getenv("DESIGN_LOOP_E2E") != "1",
    reason="real read-only QA with an unavailable task",
)
def test_research_only_rejects_non_executable_task(tmp_path, monkeypatch):
    monkeypatch.setenv("DESIGN_LOOP_PROJECTS", str(tmp_path))
    invoke("init", "--project", "p", "--brief", PROFILE / "brief.yaml")
    worker = build.worker

    def inject(command, *args, **kwargs):
        assert command == "qa"
        return worker(command, *args, **kwargs, fault="failed_save")

    monkeypatch.setattr(build, "worker", inject)
    state, code = invoke(
        "start",
        "p",
        "--study",
        PROFILE / "study.yaml",
        "--offline",
        "--mode",
        "research_only",
        "--source-file",
        "fixture:penny",
    )
    assert code == 0 and state["status"] == "FINISHED", state["reason"]
    with Ledger(tmp_path / "p") as db:
        c = controller.Controller(
            db, state["run_id"], db.project_for_run(state["run_id"])
        )
        assert c.read("coverage_only", c.iid)["unavailable"]
        assert not c.read("report", c.iid)["qualifies"]
        assert c.read("report", c.iid)["scores"]["overall"]["aggregate"] is None
        assert db.conn.execute("SELECT count(*) FROM effects").fetchone()[0] == 0
        assert db.conn.execute("SELECT count(*) FROM sessions").fetchone()[0] == 0
        c.audit_run()


def test_model_pin_survives_an_operator_change(tmp_path, monkeypatch):
    monkeypatch.setenv("DESIGN_LOOP_PROJECTS", str(tmp_path))
    monkeypatch.setenv("DESIGN_LOOP_MODEL", "test-model-a")
    invoke("init", "--project", "sdk", "--brief", PROFILE / "brief.yaml")
    state, _ = invoke(
        "start",
        "sdk",
        "--offline",
        "--agent-adapter",
        "sdk",
        "--study",
        PROFILE / "study.yaml",
    )
    with Ledger(tmp_path / "sdk") as db:
        pid = db.project_for_run(state["run_id"])
        with db.lease(pid) as token:
            c = controller.Controller(db, state["run_id"], pid, token)
            assert c.participant_model() == "test-model-a"
            monkeypatch.setenv("DESIGN_LOOP_MODEL", "test-model-b")
            with pytest.raises(ValueError, match="locked study"):
                c.participant_model()


def test_protected_changes_limit_the_available_directions():
    assert set(controller.available_directions(1, ["section-labels"])) == {"overview"}
    assert set(controller.available_directions(1, ["overview-copy"])) == {"labels"}
    assert not controller.available_directions(2, ["overview-copy"])
    assert not controller.available_directions(3, ["section-labels"])


def test_semantic_cli_claim_is_blind_even_on_replay(tmp_path, monkeypatch):
    import hashlib
    import json

    from design_loop import host_flow
    from design_loop.storage import new_id

    monkeypatch.setenv("DESIGN_LOOP_PROJECTS", str(tmp_path))
    token = new_id()
    monkeypatch.setenv("DESIGN_LOOP_HOST_TOKEN", token)
    monkeypatch.setenv(
        "DESIGN_LOOP_HOST_RESEARCHER_TOKEN_SHA256",
        hashlib.sha256(token.encode()).hexdigest(),
    )
    cfg = config.RunConfig(paper_adapter="fixture", agent_adapter="sdk")
    brief = config.load_brief(PROFILE / "brief.yaml")
    study = config.load_study(PROFILE / "study.yaml", cfg)
    with Ledger(tmp_path / "p") as db:
        pid = db.create_project("p")
        with db.lease(pid) as lease:
            rid = controller.create(db, lease, pid, new_id(), {}, brief, cfg, study)
            c = controller.Controller(db, rid, pid, lease)
            for phase in (
                "PREPARING_FILE",
                "DESIGNING",
                "IMPLEMENTING",
                "VERIFYING",
                "TESTING",
            ):
                c.advance(phase, "create isolated review")
            host_flow._queue(
                c,
                "impression-review",
                impression={
                    "offering": "Planner",
                    "audience": "Individuals",
                    "first_action": "Read",
                    "noticed": ["Summary"],
                },
                accepted_offering=study.rubric.accepted_offering,
                accepted_audience=study.rubric.accepted_audience,
                essential_cues=study.rubric.essential_cues,
            )
            job = c.status()["pending"][0]["id"]
            iid = c.iid
    args = (
        "claim",
        rid,
        "--job",
        job,
        "--actor",
        "researcher",
        "--request-id",
        "blinded",
    )
    result, code = invoke(*args)
    assert code == 0 and result["work_order"]["kind"] == "impression-review"
    assert invoke(*args) == (result, 0)
    assert all(
        s not in json.dumps(result)
        for s in (
            iid,
            rid,
            token,
            "artifact_paths",
            "active_iteration",
            "selected",
            "cohort",
        )
    )
    monkeypatch.delenv("DESIGN_LOOP_HOST_TOKEN")
    with pytest.raises(ConflictError):
        invoke(*args)
