import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier

import pytest

from design_loop.budgets import (
    BudgetExhausted,
    RatesUnavailable,
    SessionBudget,
    estimate_model_cost,
    mark_cost_unknown,
    release_cost,
    reserve_cost,
    settle_cost,
    transient_retry_delay,
    usd_to_microdollars,
)
from design_loop.storage import (
    ConflictError,
    IntegrityError,
    LeaseError,
    Ledger,
    new_id,
)
from design_loop.storage.migrations import MIGRATIONS
from design_loop.transitions import (
    PHASE_EDGES,
    STATUS_EDGES,
    TransitionError,
    validate_change,
    validate_phase,
    validate_status,
)


class Clock:
    def __init__(self):
        self.at = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self):
        return self.at

    def advance(self, seconds):
        self.at += timedelta(seconds=seconds)


def start(ledger, mode="supervised"):
    project = ledger.create_project("Penny")
    branch, run = new_id(), new_id()
    with ledger.lease(project) as token:

        def apply(conn, _):
            conn.execute(
                "INSERT INTO branches VALUES (?,?,?,NULL,NULL)",
                (branch, project, "main"),
            )
            conn.execute(
                "INSERT INTO runs(id,branch,mode,phase,status,config,updated) "
                "VALUES (?,?,?,'INITIALIZED','RUNNING','{}',?)",
                (run, branch, mode, ledger.now()),
            )
            iteration = ledger.reserve_iteration(conn, run, source_file="Paper source")
            return {"run_id": run, "iteration": iteration}

        receipt = ledger.mutate(
            project_id=project,
            token=token,
            request_id=new_id(),
            inputs={"mode": mode},
            actor="human",
            reason="start",
            apply=apply,
        )
    return project, run, receipt["iteration"]


@pytest.fixture()
def project(tmp_path):
    clock = Clock()
    with Ledger(tmp_path / "penny", clock=clock) as ledger:
        project_id, run, iteration = start(ledger)
        yield ledger, project_id, run, iteration, clock


def checkpoint(ledger, project, run, apply, *, revision=None, request=None, token=None):
    if revision is None:
        revision = ledger.get_run(run)["revision"]

    def mutate(active_token):
        return ledger.mutate(
            project_id=project,
            run_id=run,
            expected_revision=revision,
            token=active_token,
            request_id=request or new_id(),
            inputs={"command": "test"},
            actor="controller",
            reason="test checkpoint",
            apply=apply,
        )

    if token is not None:
        return mutate(token)
    with ledger.lease(project) as active_token:
        return mutate(active_token)


def queue(ledger, project, run, iteration, steps=("paper-copy",)):
    def apply(conn, _):
        data = ledger.append_document(
            conn, run, "work", "input", "controller", {}, iteration_id=iteration
        )
        jobs = [
            ledger.queue_job(conn, run, step, "designer", data, iteration_id=iteration)
            for step in steps
        ]
        assert (
            ledger.queue_job(
                conn, run, steps[0], "designer", data, iteration_id=iteration
            )
            == jobs[0]
        )
        return {"jobs": jobs}

    return checkpoint(ledger, project, run, apply)["jobs"]


def test_migrations_and_roundtrip_from_v1(tmp_path):
    root = tmp_path / "legacy"
    root.mkdir()
    with sqlite3.connect(root / "ledger.sqlite") as conn:
        conn.executescript(MIGRATIONS[1])
        conn.execute("PRAGMA user_version=1")
        conn.execute(
            "INSERT INTO projects VALUES ('penny','Penny','2024-07-01T00:00:00+00:00')"
        )
    with Ledger(root) as ledger:
        assert ledger.conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert ledger.conn.execute("PRAGMA user_version").fetchone()[0] == max(
            MIGRATIONS
        )
        assert ledger.conn.execute("SELECT name FROM projects").fetchone()[0] == "Penny"
        assert ledger.conn.execute("SELECT count(*) FROM effects").fetchone()[0] == 0
    with Ledger(root) as ledger:
        assert ledger.conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_fenced_mutation_and_receipt_replay(project):
    ledger, project_id, run, _, clock = project
    request = new_id()

    def apply(conn, _):
        ledger.set_state(conn, run, phase="PREPARING_FILE", guard=True)
        return {"saved": True}

    receipt = checkpoint(ledger, project_id, run, apply, revision=0, request=request)
    assert receipt == {"run_id": run, "revision": 1, "saved": True}

    def unexpected(*_):
        pytest.fail(
            "a replayed request must return its stored result without running the callback"
        )

    with Ledger(ledger.root, clock=clock) as second:
        assert (
            checkpoint(second, project_id, run, unexpected, revision=0, request=request)
            == receipt
        )
        with pytest.raises(ConflictError, match="different inputs"):
            checkpoint(second, project_id, run, unexpected, revision=1, request=request)
        with pytest.raises(ConflictError, match="expected run revision"):
            checkpoint(second, project_id, run, unexpected, revision=0)
        assert (
            second.conn.execute("SELECT count(*) FROM transitions").fetchone()[0] == 1
        )
        assert second.get_run(run)["phase"] == "PREPARING_FILE"

    def unguarded(conn, _):
        conn.execute("UPDATE runs SET phase='DESIGNING' WHERE id=?", (run,))
        return {}

    with pytest.raises(TransitionError, match="without an authorized exit guard"):
        checkpoint(ledger, project_id, run, unguarded)
    assert ledger.get_run(run)["phase"] == "PREPARING_FILE"


def test_concurrent_leases_and_expiry_rollback(project):
    ledger, project_id, run, _, clock = project
    token = ledger.acquire_lease(project_id, seconds=10)
    with Ledger(ledger.root, clock=clock) as second:
        with pytest.raises(LeaseError, match="another controller"):
            second.acquire_lease(project_id)

        def apply(conn, _):
            ledger.append_document(conn, run, "work", "timed", "controller", {})
            clock.advance(11)
            return {}

        with pytest.raises(LeaseError, match="unexpired"):
            checkpoint(ledger, project_id, run, apply, token=token)
        ledger.release_lease(project_id, token)
        replacement = second.acquire_lease(project_id)
        assert project_id in second.taken_over
        assert replacement != token
        ledger.release_lease(project_id, token)
        second.renew_lease(project_id, replacement)
        assert second.get_run(run)["revision"] == 0
        assert second.latest_document(run, "work", "timed") is None


def test_frozen_history_and_single_counted_session(project):
    ledger, project_id, run, iteration, _ = project

    def apply(conn, _):
        conn.execute(
            "UPDATE iterations SET state='working',copy_status='verified',paper_file='copy' WHERE id=?",
            (iteration,),
        )
        manifest = ledger.append_document(
            conn, run, "manifest", iteration, "controller", {}, iteration_id=iteration
        )
        ledger.freeze_iteration(conn, run, iteration, manifest, git_commit="abc")
        with pytest.raises(sqlite3.IntegrityError, match="frozen iteration"):
            conn.execute(
                "UPDATE iterations SET paper_file='moved' WHERE id=?", (iteration,)
            )
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("DELETE FROM documents WHERE id=?", (manifest,))
        assignment = new_id()
        persona = ledger.append_document(
            conn, run, "persona", "alice", "controller", {}
        )
        scenario = ledger.append_document(
            conn, run, "scenario", "save", "controller", {}
        )
        conn.execute(
            "INSERT INTO assignments VALUES (?,?, 'abc',?,?,'fresh','mobile')",
            (assignment, iteration, persona, scenario),
        )
        result = ledger.append_document(
            conn, run, "result", assignment, "controller", {}
        )
        conn.execute(
            "INSERT INTO sessions VALUES (?,?,1,'verified',1,?)",
            (new_id(), assignment, result),
        )
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
            conn.execute(
                "INSERT INTO sessions VALUES (?,?,2,'verified',1,?)",
                (new_id(), assignment, result),
            )
        child = ledger.reserve_iteration(conn, run)
        child_row = conn.execute(
            "SELECT parent,source_file FROM iterations WHERE id=?", (child,)
        ).fetchone()
        assert tuple(child_row) == (iteration, "copy")
        return {"child": child}

    child = checkpoint(ledger, project_id, run, apply)["child"]

    def cancel(conn, _):
        ledger.set_state(conn, run, status="CANCELLED", reason="stop pilot")
        return {}

    checkpoint(ledger, project_id, run, cancel)
    states = dict(ledger.conn.execute("SELECT id,state FROM iterations"))
    assert states[iteration] == "frozen"
    assert states[child] == "quarantined"
    assert ledger.get_run(run)["phase"] == "INITIALIZED"


def test_readonly_iteration_cannot_claim_a_managed_file(tmp_path):
    with Ledger(tmp_path) as ledger:
        _, run, iteration = start(ledger, "research_only")
        row = ledger.conn.execute(
            "SELECT copy_status FROM iterations WHERE id=?", (iteration,)
        ).fetchone()
        assert row["copy_status"] == "readonly"
        with (
            pytest.raises(sqlite3.IntegrityError, match="read-only"),
            ledger.transaction() as conn,
        ):
            conn.execute(
                "UPDATE iterations SET copy_status='verified',paper_file='source' WHERE id=?",
                (iteration,),
            )
        assert ledger.get_run(run)["mode"] == "research_only"


def test_restart_recovers_copy_between_effect_and_receipt(project):
    ledger, project_id, run, iteration, clock = project
    (job,) = queue(ledger, project_id, run, iteration)
    token = ledger.acquire_lease(project_id, seconds=2)

    def intent(conn, _):
        leased = ledger.claim_job(conn, run, job, "designer", seconds=20)
        ledger.begin_effect(
            conn,
            run,
            job,
            leased["attempt"],
            kind="copy",
            target="child",
            intent={"source": "p"},
        )
        return {}

    checkpoint(ledger, project_id, run, intent, token=token)
    destination = ledger.root / "external-paper-copy"
    with destination.open("x") as file:
        file.write("child ID")
    clock.advance(3)
    with (
        Ledger(ledger.root, clock=clock) as recovered,
        recovered.lease(project_id) as replacement,
    ):
        assert project_id in recovered.taken_over

        def reconcile(conn, _):
            assert recovered.recover_jobs(conn, run, force=True) == [job]
            with pytest.raises(ConflictError, match="not ready"):
                recovered.claim_job(conn, run, job, "designer")
            assert not recovered.finish_job(
                conn, run, job, "designer", 1, receipt={"file_id": "late reply"}
            )
            recovered.resolve_effect(
                conn,
                run,
                job,
                outcome="applied",
                receipt={"file_id": destination.read_text()},
            )
            recovered.finish_reconciled_job(conn, run, job)
            return {}

        checkpoint(recovered, project_id, run, reconcile, token=replacement)
        assert (
            recovered.conn.execute(
                "SELECT status FROM jobs WHERE id=?", (job,)
            ).fetchone()[0]
            == "completed"
        )
        assert recovered.conn.execute(
            "SELECT ack FROM messages WHERE job=?", (job,)
        ).fetchone()[0]
        accepted = [
            row[0]
            for row in recovered.conn.execute(
                "SELECT accepted FROM job_replies ORDER BY seq"
            )
        ]
        assert accepted == [0, 1]
        states = [
            row[0]
            for row in recovered.conn.execute(
                "SELECT status FROM effect_history ORDER BY seq"
            )
        ]
        assert states == ["pending", "unknown", "applied"]
        assert destination.read_text() == "child ID"


def test_job_retry_deadline_and_attempt_fencing(project):
    ledger, project_id, run, iteration, clock = project
    (job,) = queue(ledger, project_id, run, iteration, ("qa",))
    with ledger.lease(project_id) as token:

        def first(conn, _):
            row = ledger.claim_job(conn, run, job, "designer")
            ledger.retry_job(
                conn,
                run,
                job,
                error="throttled",
                attempt=row["attempt"],
                delay_seconds=8,
            )
            with pytest.raises(ConflictError, match="deadline"):
                ledger.claim_job(conn, run, job, "designer")
            return {}

        checkpoint(ledger, project_id, run, first, token=token)
        clock.advance(8)

        def second(conn, _):
            row = ledger.claim_job(conn, run, job, "designer", max_attempts=2)
            assert row["attempt"] == 2
            assert not ledger.finish_job(
                conn, run, job, "designer", 1, receipt={"stale": True}
            )
            assert ledger.finish_job(
                conn, run, job, "designer", 2, receipt={"ok": True}
            )
            with pytest.raises(ConflictError, match="cannot be retried"):
                ledger.retry_job(conn, run, job, error="operator retry")
            return {}

        checkpoint(ledger, project_id, run, second, token=token)


def test_artifact_install_backup_and_corruption_detection(project, tmp_path):
    ledger, project_id, run, iteration, clock = project
    path = "runs/report.html"

    def apply(conn, _):
        with pytest.raises(ValueError, match="project-relative"):
            ledger.artifacts.write(conn, run, "report", "../../escape", "no")
        identifier = ledger.artifacts.write(
            conn, run, "report", path, "trace", iteration_id=iteration
        )
        assert (
            ledger.artifacts.write(
                conn, run, "report", path, "trace", iteration_id=iteration
            )
            == identifier
        )
        ledger.artifacts.write(
            conn, run, "recording", "runs/raw", b"video", expires=clock.at
        )
        return {}

    checkpoint(ledger, project_id, run, apply)
    with ledger.lease(project_id) as token:
        assert ledger.artifacts.purge_expired(project_id, token) == ["runs/raw"]
        with pytest.raises(LeaseError, match="stopped controller"):
            ledger.backup(tmp_path / "active")
    assert ledger.artifacts.verify() == [path]
    working_files = {
        "project.json": '{"project":"Penny"}',
        "paper/file.json": '{"file_id":"paper-123"}',
        "receipts/request.json": '{"response":"saved"}',
        "prototype/.git/HEAD": "ref: refs/heads/main\n",
    }
    for name, content in working_files.items():
        working = ledger.root / name
        working.parent.mkdir(parents=True, exist_ok=True)
        working.write_text(content)
    backup = ledger.backup(tmp_path / "backup")
    assert not (backup / "runs/raw").exists()
    with Ledger.restore(backup, tmp_path / "restored") as restored:
        assert restored.artifacts.verify() == [path]
        assert restored.get_run(run)["revision"] == 1
        assert json.loads((backup / "artifact-index.json").read_text())["artifacts"][0][
            "expired_at"
        ]
        for name, content in working_files.items():
            assert (restored.root / name).read_text() == content
    (backup / path).write_text("bad")
    with pytest.raises(IntegrityError, match="digest check"):
        Ledger.restore(backup, tmp_path / "corrupt")
    assert not (tmp_path / "corrupt").exists()


def test_concurrent_reservations_keep_unknown_charge_reserved(project):
    ledger, project_id, run, iteration, clock = project
    jobs = queue(ledger, project_id, run, iteration, ("design", "engineering"))
    barrier = Barrier(2)

    def attempt(job):
        with Ledger(ledger.root, clock=clock) as worker:
            barrier.wait(timeout=10)
            try:
                with worker.transaction() as conn:
                    return reserve_cost(conn, run, job, 60, 100)
            except BudgetExhausted:
                return None

    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(attempt, jobs)
    charge = first or second
    assert (first is None) != (second is None)
    assert ledger.get_run(run)["reserved"] == 60
    with ledger.transaction() as conn:
        mark_cost_unknown(conn, charge)
        with pytest.raises(ConflictError, match="until resolved"):
            release_cost(conn, charge)
        with pytest.raises(RatesUnavailable):
            reserve_cost(conn, run, jobs[0], None, 100)
        settle_cost(conn, charge, 23, provider_ref="provider-charge-001")
        settle_cost(conn, charge, 23, provider_ref="provider-charge-001")
    assert ledger.get_run(run)["reserved"] == 0
    assert ledger.get_run(run)["spent"] == 23


def test_independent_limits():
    assert usd_to_microdollars("1.0000001") == 1_000_001
    assert estimate_model_cost(200, 100, 1, 5) == 700
    assert transient_retry_delay(1, random_fraction=0) == 2
    assert transient_retry_delay(2, random_fraction=0, retry_after=10) == 10
    with pytest.raises(BudgetExhausted, match="transient retry"):
        transient_retry_delay(3)
    budget = SessionBudget(2, 10)
    budget.use_action(1)
    budget.use_action(9.9)
    with pytest.raises(BudgetExhausted, match="session action"):
        budget.use_action(9.9)
    with pytest.raises(BudgetExhausted, match="session time"):
        budget.check(10)


@pytest.mark.parametrize(
    "mode", ["supervised", "autonomous", "creative_director", "research_only"]
)
def test_phase_edges(mode):
    for before, exits in PHASE_EDGES.items():
        for after in PHASE_EDGES:
            if mode == "research_only":
                legal = after != "DESIGNING" and (
                    before == after
                    or after in exits
                    or (before, after) == ("VERIFYING", "SYNTHESIZING")
                )
            else:
                legal = (before == after or after in exits) and (before, after) != (
                    "PREPARING_FILE",
                    "IMPLEMENTING",
                )
            if legal:
                validate_phase(before, after, mode, guard=True)
                if before != after:
                    with pytest.raises(TransitionError, match="guard"):
                        validate_phase(before, after, mode)
            else:
                with pytest.raises(TransitionError):
                    validate_phase(before, after, mode, guard=True)


def test_status_edges_and_review_hold():
    for before, exits in STATUS_EDGES.items():
        for after in STATUS_EDGES:
            if before == after or after in exits:
                validate_status(before, after, "COMPLETE")
            else:
                with pytest.raises(TransitionError):
                    validate_status(before, after, "COMPLETE")
    with pytest.raises(TransitionError, match="COMPLETE"):
        validate_status("RUNNING", "FINISHED", "FINALIZING")
    with pytest.raises(TransitionError, match="while PAUSED"):
        validate_change(
            "AWAITING_REVIEW",
            "PAUSED",
            "FINALIZING",
            "PAUSED",
            "supervised",
            guard=True,
        )
    validate_change(
        "AWAITING_REVIEW", "PAUSED", "FINALIZING", "RUNNING", "supervised", guard=True
    )
