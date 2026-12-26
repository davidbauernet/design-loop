"""Migration coverage using actual pre-workspace rows and foreign keys."""

import json
import sqlite3

import pytest

from design_loop.storage import (
    ConflictError,
    IntegrityError,
    LeaseError,
    Ledger,
    new_id,
)
from design_loop.storage.migrations import MIGRATIONS, migrate
from design_loop.transitions import TransitionError

AT = "2026-01-01T00:00:00+00:00"
BASE = "a" * 40
COMMIT = "b" * 40


def old_project(root):
    root.mkdir()
    path = root / "ledger.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA foreign_keys=ON")
        for number in (1, 2, 3):
            db.executescript(MIGRATIONS[number])
        db.execute("PRAGMA user_version=3")
        db.executescript(
            """
INSERT INTO projects VALUES ('project','Penny','2026-01-01T00:00:00+00:00');
INSERT INTO branches VALUES ('old-main','project','main',NULL,NULL);
INSERT INTO runs(id,branch,mode,phase,status,config,updated)
 VALUES ('done','old-main','supervised','COMPLETE','FINISHED','{}','2026-01-01T00:00:00+00:00');
INSERT INTO iterations(id,run,branch,number,copy_status,paper_file,state)
 VALUES ('prior','done','old-main',1,'created','original-paper-file','working');
INSERT INTO documents VALUES ('prior-manifest','done','prior','manifest','prior',1,'controller',
 '{"source":"original-paper-file"}','2026-01-01T00:00:00+00:00');
UPDATE iterations SET state='frozen',manifest='prior-manifest',git_commit='legacy-commit',
 finalized='2026-01-01T00:00:00+00:00' WHERE id='prior';
UPDATE branches SET head='prior' WHERE id='old-main';
INSERT INTO branches VALUES ('old-draft','project','draft','prior',NULL);
INSERT INTO runs(id,branch,mode,phase,status,revision,return_to,config,reason,updated,reserved)
 VALUES ('pending','old-draft','supervised','PREPARING_FILE','RUNNING',2,'PREPARING_FILE',
 '{}','awaiting copy receipt','2026-01-01T00:00:00+00:00',37);
INSERT INTO iterations(id,run,branch,number,parent,source_file,state,copy_status)
 VALUES ('incoming','pending','old-draft',1,'prior','original-paper-file','reserved','pending');
INSERT INTO documents VALUES ('old-work','pending','incoming','work','copy',1,'controller',
 '{"copy":"original-paper-file"}','2026-01-01T00:00:00+00:00');
INSERT INTO jobs(id,run,iteration,op_key,owner,status,input_doc,attempt)
 VALUES ('old-job','pending','incoming','old-op','designer','leased','old-work',1);
INSERT INTO effects VALUES ('old-job','paper-copy','original-paper-file','{}',1,'pending',NULL,
 '2026-01-01T00:00:00+00:00','2026-01-01T00:00:00+00:00');
INSERT INTO charges VALUES ('old-charge','old-job',NULL,37,NULL,'unknown');
INSERT INTO cli_receipts VALUES ('old-request','pending','fingerprint','{"queued":true}',0);
INSERT INTO transitions(run,rev,before_state,after_state,actor,reason,at)
 VALUES ('pending',2,'{"phase":"INITIALIZED","status":"RUNNING"}',
 '{"phase":"PREPARING_FILE","status":"RUNNING"}','controller','awaiting copy receipt',
 '2026-01-01T00:00:00+00:00');
"""
        )
    return path


def test_migration_preserves_old_source_manifest_and_unresolved_effect(tmp_path):
    root = tmp_path / "legacy"
    old_project(root)
    with Ledger(root) as ledger:
        migrated = ledger.get_run("pending")
        assert migrated["phase"] == migrated["return_to"] == "PREPARING_WORKSPACE"
        assert migrated["status"] == "BLOCKED"
        assert migrated["revision"] == 3
        assert migrated["legacy_readonly"] == 1
        assert migrated["reserved"] == 37
        assert ledger.get_run("done")["status"] == "FINISHED"
        assert ledger.get_run("done")["legacy_readonly"] == 1
        prior = ledger.conn.execute(
            "SELECT * FROM iterations WHERE id='prior'"
        ).fetchone()
        assert prior["paper_file"] == "original-paper-file"
        assert prior["git_commit"] == "legacy-commit"
        assert prior["base_commit"] is prior["source_ref"] is None
        original = ledger.latest_document("done", "manifest", "prior")
        assert original["body"] == '{"source":"original-paper-file"}'
        assert (
            ledger.conn.execute("SELECT status FROM effects").fetchone()[0] == "pending"
        )
        assert (
            ledger.conn.execute("SELECT response FROM cli_receipts").fetchone()[0]
            == '{"queued":true}'
        )
        transitions = ledger.conn.execute(
            "SELECT * FROM transitions WHERE run='pending' ORDER BY rev"
        ).fetchall()
        assert [revision["rev"] for revision in transitions] == [2, 3]
        assert json.loads(transitions[0]["after_state"])["phase"] == "PREPARING_FILE"
        assert json.loads(transitions[1]["before_state"]) == json.loads(
            transitions[0]["after_state"]
        )
        assert json.loads(transitions[1]["after_state"])["status"] == "BLOCKED"
        assert "Previous reason: awaiting copy receipt" in transitions[1]["reason"]
        assert ledger.conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert ledger.conn.execute("PRAGMA foreign_key_check").fetchall() == []

        with (
            ledger.lease("project") as token,
            pytest.raises(ConflictError, match="read-only"),
        ):
            ledger.mutate(
                project_id="project",
                run_id="pending",
                expected_revision=3,
                token=token,
                request_id=new_id(),
                inputs={"command": "resume"},
                actor="controller",
                reason="resume",
                apply=lambda *_: pytest.fail(
                    "legacy callback must remain undispatched"
                ),
            )
        with (
            pytest.raises(ConflictError, match="read-only"),
            ledger.transaction() as db,
        ):
            ledger.finish_job(db, "pending", "old-job", "designer", 1)
        with (
            pytest.raises(sqlite3.IntegrityError, match="read-only"),
            ledger.transaction() as db,
        ):
            db.execute("UPDATE iterations SET state='quarantined' WHERE id='incoming'")
        with (
            pytest.raises(sqlite3.IntegrityError, match="read-only"),
            ledger.transaction() as db,
        ):
            db.execute("UPDATE runs SET legacy_readonly=0 WHERE id='pending'")

    with Ledger(root) as ledger:
        assert ledger.get_run("pending")["revision"] == 3
        assert (
            ledger.conn.execute("SELECT count(*) FROM transitions").fetchone()[0] == 2
        )


def test_migration_waits_for_live_legacy_lease_without_partial_ddl(tmp_path):
    root = tmp_path / "legacy"
    path = old_project(root)
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO controller_leases VALUES ('project','old-token','2999-01-01T00:00:00+00:00')"
        )
    with pytest.raises(LeaseError, match="active legacy controller"):
        Ledger(root)
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3
        assert (
            db.execute("SELECT phase FROM runs WHERE id='pending'").fetchone()[0]
            == "PREPARING_FILE"
        )
        db.execute("DELETE FROM controller_leases")
    with Ledger(root) as ledger:
        assert ledger.get_run("pending")["status"] == "BLOCKED"


def test_invalid_foreign_keys_roll_back_schema_migration(tmp_path):
    root = tmp_path / "legacy"
    path = old_project(root)
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA foreign_keys=OFF")
        db.execute("UPDATE jobs SET input_doc='missing' WHERE id='old-job'")
        db.commit()
        db.execute("PRAGMA foreign_keys=ON")
        with pytest.raises(IntegrityError, match="foreign key"):
            migrate(db)
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3
        assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert db.execute("PRAGMA legacy_alter_table").fetchone()[0] == 0
        assert (
            db.execute("SELECT phase FROM runs WHERE id='pending'").fetchone()[0]
            == "PREPARING_FILE"
        )


def new_workspace_run(db, project, branch, mode="supervised", origin=None):
    db.execute(
        "INSERT INTO branches VALUES (?,?,?,?,NULL)", (branch, project, branch, origin)
    )
    run = new_id()
    db.execute(
        "INSERT INTO runs (id,branch,mode,phase,status,config,updated,workflow_version) "
        "VALUES (?,?,?,'INITIALIZED','RUNNING','{}',?,3)",
        (run, branch, mode, AT),
    )
    return run


def test_workspace_reserve_activate_freeze_and_verified_fork(tmp_path):
    with Ledger(tmp_path / "new") as ledger:
        project = ledger.create_project("Penny")
        with ledger.transaction() as db:
            run = new_workspace_run(db, project, "main")
            with pytest.raises(ValueError, match="full Git object ID"):
                ledger.reserve_iteration(db, run, base_commit="master")
            iteration = ledger.reserve_iteration(db, run, base_commit=BASE)
            with pytest.raises(TransitionError, match="unknown phase"):
                ledger.set_state(db, run, phase="PREPARING_FILE", guard=True)
            ledger.set_state(db, run, phase="PREPARING_WORKSPACE", guard=True)
            with pytest.raises(TransitionError, match="illegal"):
                ledger.set_state(db, run, phase="IMPLEMENTING", guard=True)
            with pytest.raises(ValueError, match="workspace identifier"):
                ledger.activate_workspace(db, run, iteration, "../outside")
            ledger.activate_workspace(db, run, iteration, "job-workspace")
            ledger.activate_workspace(db, run, iteration, "job-workspace")
            with pytest.raises(ConflictError, match="reserved"):
                ledger.activate_workspace(db, run, iteration, "another-workspace")
            with pytest.raises(sqlite3.IntegrityError, match="immutable"):
                db.execute(
                    "UPDATE iterations SET base_commit=? WHERE id=?",
                    (COMMIT, iteration),
                )
            manifest = ledger.append_document(
                db, run, "manifest", iteration, "controller", {}, iteration_id=iteration
            )
            with pytest.raises(ConflictError, match="verified Git commit"):
                ledger.freeze_iteration(db, run, iteration, manifest, git_commit="main")
            ledger.freeze_iteration(db, run, iteration, manifest, git_commit=COMMIT)
            fork = new_workspace_run(db, project, "fork", origin=iteration)
            with pytest.raises(ConflictError, match="verified frozen parent"):
                ledger.reserve_iteration(db, fork, parent=iteration, base_commit=BASE)
            child = ledger.reserve_iteration(
                db, fork, parent=iteration, base_commit=COMMIT
            )
            row = db.execute("SELECT * FROM iterations WHERE id=?", (child,)).fetchone()
            assert row["parent"] == iteration
            assert row["base_commit"] == COMMIT
            assert row["access"] == "authoring"
            assert row["paper_file"] is row["source_file"] is None


def test_workspace_research_only_source_access_and_cancel(tmp_path):
    with Ledger(tmp_path / "new") as ledger:
        project = ledger.create_project("Penny")
        with ledger.transaction() as db:
            run = new_workspace_run(db, project, "study", mode="research_only")
            with pytest.raises(ValueError, match="verified source reference"):
                ledger.reserve_iteration(db, run, base_commit=BASE)
            iteration = ledger.reserve_iteration(
                db, run, source_ref=BASE, base_commit=BASE
            )
            ledger.set_state(db, run, phase="PREPARING_WORKSPACE", guard=True)
            with pytest.raises(TransitionError, match="research-only"):
                ledger.set_state(db, run, phase="DESIGNING", guard=True)
            ledger.set_state(db, run, phase="IMPLEMENTING", guard=True)
            ledger.activate_workspace(db, run, iteration, "evaluation")
            with pytest.raises(sqlite3.IntegrityError, match="immutable"):
                db.execute(
                    "UPDATE iterations SET access='authoring' WHERE id=?", (iteration,)
                )
            ledger.set_state(db, run, status="CANCELLED")
            row = db.execute(
                "SELECT * FROM iterations WHERE id=?", (iteration,)
            ).fetchone()
            assert row["state"] == "quarantined"
            assert row["access"] == "readonly"
            assert row["source_ref"] == BASE
