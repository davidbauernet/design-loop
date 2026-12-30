"""Exercise real Git and SQLite across interrupted archive transactions."""

import json
import shutil

import pytest

from design_loop import cli, release, workspace
from design_loop import workspace_archive as archive
from design_loop.adapters import build, workspace_build
from design_loop.storage import ConflictError, IntegrityError, Ledger, new_id

PROFILE = build.ROOT / "examples/profile"


def _command(*args):
    return cli.dispatch(cli.parser().parse_args([str(a) for a in args] + ["--json"]))[0]


def _stage(c):
    rid, path, ledger = c.rid, c.root, c.ledger

    def compile_fixture(work, scratch, environment):
        (work / "dist").mkdir()
        (work / "dist/index.html").write_text("immutable tested bundle")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            workspace_build,
            "_environment",
            lambda work, fault, edition: {"settings": {"PENNY_VERSION": str(edition)}},
        )
        patch.setattr(workspace_build, "_compile", compile_fixture)
        c.advance(None, "prepare candidate", lambda: release.begin(c, False))
        release.compile_candidate(c)
        iid = c.iid
        info = c.read("candidate", iid)["info"]
        prefix = f"runs/{rid}/{iid}/candidates/1"
        index = f"runs/{rid}/{iid}/review/index.html"
        board = path / index
        board.parent.mkdir()
        board.write_text("review board")
        ledger.artifacts.register(c.db, rid, "review", index, iteration_id=iid)
        c.put(
            "release",
            iid,
            {
                "commit": info["commit"],
                "build_digest": info["build_digest"],
                "bundle_path": prefix + "/build/dist",
                "qa_path": prefix + "/qa",
                "report": c.put("fidelity", iid, {}),
                "prototype": c.doc("prototype")["id"],
            },
        )
        c.put(
            "board",
            iid,
            {
                "index": index,
                "build_ref": info["commit"],
                "feedback": c.put("feedback", iid, {"threads": [], "dispositions": []}),
                "report_ref": c.put(
                    "study_report",
                    iid,
                    {
                        "build_ref": info["commit"],
                        "scores": {
                            "overall": {"metrics": {"discovery": {"score": 75}}}
                        },
                    },
                ),
            },
        )
        c.put("decision", iid, {"action": "continue"})
        c.put("review_plan", iid, {"change": "labels"})
        for kind in ("findings", "qa_receipt"):
            c.put(kind, iid, {})
        c.db.execute("UPDATE runs SET phase='FINALIZING' WHERE id=?", (rid,))


@pytest.fixture(scope="module")
def staged(tmp_path_factory):
    """Use the real candidate publisher with a tiny fixture in place of Vite and QA."""
    root = tmp_path_factory.mktemp("archive")
    path = root / "penny"

    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("DESIGN_LOOP_PROJECTS", str(root))
        _command("init", "--project", "penny", "--brief", PROFILE / "brief.yaml")
        state = _command(
            "start",
            "penny",
            "--source-ref",
            "fixture:penny",
            "--offline",
            "--study",
            PROFILE / "study.yaml",
        )
        rid = state["run_id"]
        _command(
            "answer",
            rid,
            "CLR-001",
            "--file",
            PROFILE / "workspace-answer.json",
            "--request-id",
            new_id(),
            "--expected-revision",
            state["revision"],
        )
        with Ledger(path) as ledger:
            pid = ledger.project_for_run(rid)
            with ledger.lease(pid) as token:
                c = workspace.Workspace(ledger, rid, pid, token)
                _stage(c)
    return path, rid


@pytest.fixture
def current(staged, tmp_path):
    path, rid = staged
    with Ledger(shutil.copytree(path, tmp_path / "penny")) as ledger:
        pid = ledger.project_for_run(rid)
        with ledger.lease(pid) as token:
            yield workspace.Workspace(ledger, rid, pid, token)


@pytest.mark.parametrize("published", [True, False])
def test_restart_reconciles_an_interruption_on_either_side_of_git(
    current, monkeypatch, published
):
    c = current
    repo = c.root / "repository"
    publish = archive._publish
    calls = []

    def interrupt(repo, intent):
        if published:
            publish(repo, intent)
        raise RuntimeError("interrupted")

    def retry(repo, intent):
        calls.append(intent)
        publish(repo, intent)

    monkeypatch.setattr(archive, "_publish", interrupt)
    with pytest.raises(RuntimeError, match="interrupted"):
        archive.freeze(c)
    assert c.iteration["state"] == "working"
    assert archive.list_archives(c.ledger) == []
    intent = json.loads(
        c.db.execute(
            "SELECT intent FROM effects WHERE kind='archive.publish'"
        ).fetchone()[0]
    )
    assert intent["manifest_digest"] and intent["expected"] is None
    for ref in ("branch_ref", "archive_ref"):
        assert build._git_ref(repo, intent[ref]) == (
            intent["commit"] if published else None
        )

    c.advance(None, "recover", lambda: c.ledger.recover_jobs(c.db, c.rid, force=True))
    monkeypatch.setattr(archive, "_publish", retry)
    scene = archive.freeze(c)
    assert scene == archive.freeze(c) == archive.load(c.ledger, c.iid)
    assert calls == ([] if published else [intent])
    assert c.run["phase"] == "FINALIZING" and c.iteration["state"] == "frozen"
    assert c.db.execute("SELECT head FROM branches").fetchone()[0] == c.iid
    assert (
        c.db.execute(
            "SELECT COUNT(*) FROM documents WHERE kind='archive_receipt'"
        ).fetchone()[0]
        == 1
    )
    assert scene["commit"] == scene["candidate_commit"] == scene["manifest"]["commit"]
    assert build._git_ref(repo, "refs/heads/main") == scene["commit"]
    assert build._git_ref(repo, scene["archive_ref"]) == scene["commit"]


@pytest.mark.parametrize("ref", ["branch_ref", "archive_ref"])
def test_competing_ref_rejects_entire_transaction(current, monkeypatch, ref):
    c = current
    publish = archive._publish
    repo = c.root / "repository"
    base = c.iteration["base_commit"]

    def race(repo, intent):
        build._git(repo, "update-ref", intent[ref], base)
        publish(repo, intent)

    monkeypatch.setattr(archive, "_publish", race)
    with pytest.raises(RuntimeError):
        archive.freeze(c)
    with pytest.raises(ConflictError, match="conflicts"):
        archive.freeze(c)
    assert build._git_ref(repo, "refs/heads/main") == (
        base if ref == "branch_ref" else None
    )
    assert build._git_ref(repo, f"refs/design-loop/iterations/{c.iid}") == (
        base if ref == "archive_ref" else None
    )
    assert c.iteration["state"] == "working"
    assert c.db.execute("SELECT head FROM branches").fetchone()[0] is None


def test_still_and_report_discovery_survives_broken_bundle(current):
    c = current
    scene = archive.freeze(c)
    c.put("feedback", c.iid, {"threads": ["new overlay"]})
    (c.root / scene["bundle_path"] / "index.html").write_text("replaced")
    with pytest.raises(IntegrityError, match="corrupt archive file"):
        archive.load(c.ledger, c.iid)
    assert archive.list_archives(c.ledger) == [scene]
    assert scene["feedback"] == {"threads": [], "dispositions": []}
    assert scene["board_path"] in scene["inventory"]


def test_moved_archive_ref_cannot_be_consumed(current):
    c = current
    scene = archive.freeze(c)
    build._git(
        c.root / "repository",
        "update-ref",
        scene["archive_ref"],
        c.iteration["base_commit"],
    )
    with pytest.raises(IntegrityError, match="protected archive ref"):
        archive.load(c.ledger, c.iid)


def test_continue_then_fork_earlier_archive_preserves_both_main_commits(current):
    c = current
    repo = c.root / "repository"
    first = archive.freeze(c)
    c.drive()
    _stage(c)
    second = archive.freeze(c)
    assert second["number"] == 2 and second["parent"] == first["iteration"]
    assert second["edition"] == 2 and first["edition"] == 1
    assert second["revision"]["decision_ref"] == first["refs"]["decision"]

    rid = workspace.create(
        c.ledger,
        c.pid,
        c.token,
        new_id(),
        {
            "cfg": c.config.model_copy(update={"branch": "editorial"}),
            "brief": c.brief,
            "study": c.study,
            "sandbox_jobs": False,
            "from_iteration": first["iteration"],
        },
    )
    fork = workspace.Workspace(c.ledger, rid, c.pid, c.token)
    fork.drive()
    _stage(fork)
    third = archive.freeze(fork)
    assert third["number"] == third["edition"] == 1
    assert third["parent"] == first["iteration"]
    assert build._git_ref(repo, "refs/heads/editorial") == third["commit"]
    assert build._git_ref(repo, "refs/heads/main") == second["commit"]
    assert archive.load(c.ledger, first["iteration"]) == first


def test_symbolic_archive_ref_never_counts_as_a_fixed_commit(current):
    scene = archive.freeze(current)
    build._git(
        current.root / "repository",
        "symbolic-ref",
        scene["archive_ref"],
        "refs/heads/main",
    )
    with pytest.raises(IntegrityError, match="direct Git refs"):
        archive.load(current.ledger, current.iid)


def test_retry_preserves_conflict_when_review_changed(current, monkeypatch):
    c = current

    def interrupt(repo, intent):
        raise RuntimeError("interrupted before Git")

    with monkeypatch.context() as patch:
        patch.setattr(archive, "_publish", interrupt)
        with pytest.raises(RuntimeError, match="interrupted before Git"):
            archive.freeze(c)
    c.put("decision", c.iid, {"action": "select"})
    with pytest.raises(ConflictError, match="input changed after intent: decision"):
        archive.freeze(c)
    assert build._git_ref(c.root / "repository", "refs/heads/main") is None


def test_archive_receipt_is_required_even_for_discovery(current):
    c = current
    archive.freeze(c)
    c.db.execute("UPDATE effects SET receipt='{}' WHERE kind='archive.publish'")
    with pytest.raises(IntegrityError, match="receipt differs"):
        archive.load(c.ledger, c.iid, verify=False)


def test_restored_archive_has_the_same_verified_identity(staged, tmp_path):
    root, rid = staged
    with Ledger(shutil.copytree(root, tmp_path / "copy")) as ledger:
        pid = ledger.project_for_run(rid)
        with ledger.lease(pid) as token:
            scene = archive.freeze(workspace.Workspace(ledger, rid, pid, token))
        backup = ledger.backup(tmp_path / "checkpoint")
    with Ledger.restore(backup, tmp_path / "restored") as ledger:
        assert archive.load(ledger, scene["iteration"]) == scene
