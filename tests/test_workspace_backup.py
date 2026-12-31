"""Restore a workspace handoff without the original Git working directory."""

import json
import os

import pytest

from design_loop import cli
from design_loop.adapters import build
from design_loop.adapters import penny_workspace as penny
from design_loop.storage import IntegrityError, Ledger, new_id

PROFILE = build.ROOT / "examples/profile"


def command(*args):
    return cli.dispatch(
        cli.parser().parse_args([str(arg) for arg in args] + ["--json"])
    )


@pytest.fixture
def checkpoint(tmp_path, monkeypatch):
    projects = tmp_path / "projects"
    monkeypatch.setenv("DESIGN_LOOP_PROJECTS", str(projects))
    command("init", "--project", "penny", "--brief", PROFILE / "brief.yaml")
    state, code = command(
        "start",
        "penny",
        "--offline",
        "--source-ref",
        penny.SOURCE,
        "--study",
        PROFILE / "study.yaml",
    )
    assert code == 3 and state["phase"] == "AWAITING_CLARIFICATION"
    return projects / "penny", state


def test_restored_workspace_answers_the_same_question(
    checkpoint, tmp_path, monkeypatch
):
    project, original = checkpoint
    repo = project / "repository"
    build._git(repo, "pack-refs", "--all", "--prune")
    build._git(repo, "repack", "-ad")
    assert (repo / ".git/packed-refs").is_file()
    assert not list((repo / ".git/refs").rglob("penny"))
    assert list((repo / ".git/objects/pack").glob("*.pack"))

    with Ledger(project) as ledger:
        backup = ledger.backup(tmp_path / "backup")
    restore_root = tmp_path / "restored" / "penny"
    with Ledger.restore(backup, restore_root) as restored:
        repo = restored.root / "repository"
        assert (repo / ".git/refs").is_dir()
        assert build._git_ref(repo, penny.REF) == original["base_commit"]
        assert build._git(repo, "remote") == ""
        assert restored.conn.execute("PRAGMA foreign_key_check").fetchall() == []

    monkeypatch.setenv("DESIGN_LOOP_PROJECTS", str(restore_root.parent))
    state, _ = command("status", original["run_id"])
    assert state["pending"] == original["pending"]
    assert state["revision"] == original["revision"]
    assert state["artifact_paths"]["repository"] == str(repo)
    request = new_id()
    answer = (
        "answer",
        state["run_id"],
        state["pending"][0]["key"],
        "--file",
        PROFILE / "workspace-answer.json",
        "--expected-revision",
        state["revision"],
        "--request-id",
        request,
    )
    result, code = command(*answer)
    assert code == 0 and result["handoff"]
    assert result["pending"] == []
    assert command(*answer) == (result, 0)
    with Ledger(project) as source:
        assert source.get_run(original["run_id"])["phase"] == "AWAITING_CLARIFICATION"
    with Ledger(restore_root) as restored:
        resolution = restored.latest_document(
            original["run_id"], "resolution", original["active_iteration"]
        )
        assert resolution["id"] == result["handoff"]["resolution_ref"]
        assert (
            json.loads(resolution["body"])["request_ref"]
            == original["pending"][0]["request_ref"]
        )


@pytest.mark.parametrize(
    "entry_kind", ["symlink", "hardlink", "fifo", "alternate", "lock"]
)
def test_backup_rejects_unsafe_repository_entries(checkpoint, tmp_path, entry_kind):
    project, _ = checkpoint
    metadata = project / "repository" / ".git"
    target = tmp_path / "canary"
    target.write_text("outside repository")
    candidate = metadata / "unexpected"
    expected = "single regular file"
    if entry_kind == "symlink":
        candidate.symlink_to(target)
    elif entry_kind == "hardlink":
        candidate.hardlink_to(target)
    elif entry_kind == "fifo":
        os.mkfifo(candidate)
    elif entry_kind == "alternate":
        candidate = metadata / "objects" / "info" / "alternates"
        candidate.parent.mkdir(exist_ok=True)
        candidate.write_text(str(target) + "\n")
        expected = "indirection"
    else:
        (metadata / "index.lock").touch()
        expected = "locked workspace repository"
    with Ledger(project) as ledger, pytest.raises(IntegrityError, match=expected):
        ledger.backup(tmp_path / "backup")
    assert not (tmp_path / "backup").exists()
    assert target.read_text() == "outside repository"


@pytest.mark.parametrize(
    ("corruption", "error"),
    [
        ("noncanonical", "invalid path"),
        ("extra", "differ from the inventory"),
        ("changed", "digest check"),
        ("omitted", "standalone workspace repository"),
    ],
)
def test_restore_rejects_corrupt_repository_inventory(
    checkpoint, tmp_path, corruption, error
):
    project, _ = checkpoint
    with Ledger(project) as ledger:
        backup = ledger.backup(tmp_path / "backup")
    index_file = backup / "artifact-index.json"
    index = json.loads(index_file.read_text())
    head = "repository/.git/HEAD"
    if corruption == "noncanonical":
        index["files"]["repository//.git/HEAD"] = index["files"].pop(head)
    elif corruption == "extra":
        (backup / "repository/.git/config.worktree").touch()
    elif corruption == "changed":
        (backup / head).write_text("ref: refs/heads/undeclared\n")
    else:
        (backup / "repository").rename(tmp_path / "omitted")
        index["files"] = {
            name: digest
            for name, digest in index["files"].items()
            if not name.startswith("repository/")
        }
    index_file.write_text(json.dumps(index))
    target = tmp_path / "restore"
    with pytest.raises(IntegrityError, match=error):
        Ledger.restore(backup, target)
    assert not target.exists()


def test_split_backup_pins_shared_files_and_rejects_conflicting_sources(
    checkpoint, tmp_path
):
    project, _ = checkpoint
    (project / "runs").mkdir(exist_ok=True)
    shared = "runs/shared.txt"
    changed = "runs/changed.txt"
    (project / shared).write_text("same")
    (project / changed).write_text("before")
    with Ledger(project) as ledger:
        base = ledger.backup(tmp_path / "release")
        (project / changed).write_text("after")
        delta = ledger.backup(tmp_path / "session", base=base)
        other = ledger.backup(tmp_path / "other")
    assert not (delta / shared).exists()
    assert (delta / changed).read_text() == "after"
    with Ledger.restore(delta, tmp_path / "ok", base=base) as restored:
        assert (restored.root / shared).read_text() == "same"
        assert (restored.root / changed).read_text() == "after"

    target = tmp_path / "invalid"
    for invalid in (None, other, delta):
        with pytest.raises(IntegrityError):
            Ledger.restore(delta, target, base=invalid)
        assert not target.exists()
    (delta / shared).write_text("same")
    with pytest.raises(IntegrityError):
        Ledger.restore(delta, target, base=base)
    (delta / shared).unlink()
    (base / shared).write_text("altered")
    with pytest.raises(IntegrityError):
        Ledger.restore(delta, target, base=base)
    assert not target.exists()
