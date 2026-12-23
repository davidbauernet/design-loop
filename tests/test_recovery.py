"""The CLI must recover an external copy whose receipt was lost with its process."""

import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from uuid import uuid4

from design_loop.adapters.build import ROOT
from design_loop.storage import Ledger

PROFILE = ROOT / "examples/profile"

CRASH_AFTER_COPY = """
import os

from design_loop import cli
from design_loop.adapters import paper
from design_loop.storage import ledger as storage

# Lease time in the interrupted process is fixed so the fresh process can take it over immediately.
storage.utc_now = lambda: "2020-01-01T00:00:00.000000+00:00"

prepare = paper.prepare

def interrupted(*args, **kwargs):
    prepare(*args, **kwargs)
    os._exit(86)

paper.prepare = interrupted
raise SystemExit(cli.main())
"""


def cli_call(projects, *args, exit_code=0, interrupt=False):
    entrypoint = ["-c", CRASH_AFTER_COPY] if interrupt else ["-m", "design_loop.cli"]
    process = subprocess.run(
        [sys.executable, *entrypoint, *map(str, args), "--json"],
        cwd=ROOT,
        env=os.environ | {"DESIGN_LOOP_PROJECTS": str(projects)},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert process.returncode == exit_code, (process.stdout, process.stderr)
    return json.loads(process.stdout) if not interrupt else None


def test_resume_reconciles_offline_copy_once_and_restores_question(tmp_path):
    projects = tmp_path / "projects"
    cli_call(
        projects,
        "init",
        "--project",
        "penny",
        "--brief",
        PROFILE / "brief.yaml",
    )
    cli_call(
        projects,
        "start",
        "penny",
        "--study",
        PROFILE / "study.yaml",
        "--offline",
        "--source-file",
        "fixture:penny",
        "--request-id",
        uuid4().hex,
        exit_code=86,
        interrupt=True,
    )
    root = projects / "penny"
    (copy,) = (root / "paper").glob("*.json")
    original_copy_mtime = copy.stat().st_mtime_ns
    file_id = json.loads(copy.read_text())["file_id"]

    with Ledger(root) as ledger:
        run = ledger.conn.execute("SELECT * FROM runs").fetchone()
        run_id = run["id"]
        assert run["phase"] == "PREPARING_FILE"
        assert (
            ledger.conn.execute("SELECT paper_file FROM iterations").fetchone()[0]
            is None
        )
        effect = ledger.conn.execute("SELECT * FROM effects").fetchone()
        assert effect["kind"] == "duplicate"
        assert effect["status"] == "pending"
        assert effect["receipt"] is None
        assert (
            ledger.conn.execute(
                "SELECT status FROM jobs WHERE id=?", (effect["job"],)
            ).fetchone()[0]
            == "leased"
        )
        expires = datetime.fromisoformat(
            ledger.conn.execute("SELECT expires FROM controller_leases").fetchone()[0],
        )

    assert expires < datetime.now(UTC)
    resume_request = uuid4().hex
    waiting = cli_call(
        projects,
        "resume",
        run_id,
        "--expected-revision",
        run["revision"],
        "--request-id",
        resume_request,
        exit_code=3,
    )
    assert waiting["phase"] == "AWAITING_CLARIFICATION"
    assert waiting["file_id"] == file_id
    assert waiting["pending"][0]["key"] == "CLR-001"
    assert list((root / "paper").glob("*.json")) == [copy]
    assert copy.stat().st_mtime_ns == original_copy_mtime

    with Ledger(root) as ledger:
        assert ledger.conn.execute("SELECT count(*) FROM effects").fetchone()[0] == 1
        receipt = ledger.conn.execute("SELECT status,receipt FROM effects").fetchone()
        assert receipt["status"] == "applied"
        assert json.loads(receipt["receipt"])["file_id"] == file_id
        applied = ledger.conn.execute(
            "SELECT count(*) FROM effect_history WHERE status='applied'"
        ).fetchone()[0]
        assert applied == 1
        assert (
            ledger.conn.execute(
                "SELECT status FROM jobs WHERE id=?", (effect["job"],)
            ).fetchone()[0]
            == "completed"
        )
        backup = ledger.backup(tmp_path / "snapshot")

    restored_projects = tmp_path / "restored"
    restored_root = restored_projects / "penny"
    with Ledger.restore(backup, restored_root) as ledger:
        assert (restored_root / "project.json").is_file()
        assert (
            restored_root / copy.relative_to(root)
        ).read_bytes() == copy.read_bytes()
        assert (restored_root / "receipts" / f"{resume_request}.json").is_file()
        assert ledger.get_run(run_id)["revision"] == waiting["revision"]
    status = cli_call(restored_projects, "status", run_id)
    assert status["phase"] == "AWAITING_CLARIFICATION"
    assert status["pending"] == waiting["pending"]
    assert status["file_id"] == file_id
    assert status["artifact_paths"]["index"].startswith(str(restored_root))
