"""Phase 2 acceptance checks, with separate opt-in kernel integration."""

import json
import os
from dataclasses import replace

import pytest

from design_loop import cli, job_cli, workspace
from design_loop.adapters import authoring, build
from design_loop.adapters import penny_workspace as penny
from design_loop.storage import ConflictError, LeaseError, Ledger, new_id

PROFILE = build.ROOT / "examples/profile"
ANSWER = PROFILE / "workspace-answer.json"


def command(*args):
    return cli.dispatch(
        cli.parser().parse_args([str(arg) for arg in args] + ["--json"])
    )


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("DESIGN_LOOP_PROJECTS", str(tmp_path))
    command("init", "--project", "penny", "--brief", PROFILE / "brief.yaml")
    return tmp_path / "penny"


def start(*flags):
    return command(
        "start",
        "penny",
        "--offline",
        "--source-ref",
        penny.SOURCE,
        "--study",
        PROFILE / "study.yaml",
        *flags,
    )


def mutation(state, verb, *args, request=None):
    return command(
        verb,
        state["run_id"],
        *args,
        "--expected-revision",
        state["revision"],
        "--request-id",
        request or new_id(),
    )


def verify_handoff(project, sandboxed):
    flags = ["--sandbox-jobs"] if sandboxed else []
    request = new_id()
    state, code = start(*flags, "--request-id", request)
    assert code == 3 and state["phase"] == "AWAITING_CLARIFICATION"
    assert state["execution"] == (
        "sandboxed-fixture" if sandboxed else "scripted-fixture"
    )
    assert state["untrusted_dispatch_enabled"] is False
    rid = state["run_id"]
    assert start(*flags, "--request-id", request) == (state, code)
    question = state["pending"][0]
    assert question["blocking"] and question["key"] == "CLR-001"
    paused, code = mutation(state, "pause")
    assert code == 3 and paused["status"] == "PAUSED"
    assert command("inbox", rid)[0]["pending"] == [question]
    with pytest.raises(ConflictError):
        mutation(paused, "answer", "CLR-001", "--file", ANSWER)
    resumed, code = mutation(paused, "resume")
    assert code == 3 and resumed["pending"] == [question]
    with pytest.raises(ConflictError):
        mutation(state, "answer", "CLR-001", "--file", ANSWER)
    answer_id = new_id()

    def answer(key="CLR-001"):
        return mutation(resumed, "answer", key, "--file", ANSWER, request=answer_id)

    result, code = answer()
    assert code == 0 and answer() == (result, 0)
    with pytest.raises(ConflictError):
        answer("CLR-002")
    assert result["phase"] == "IMPLEMENTING" and result["pending"] == []
    with Ledger(project) as ledger:
        db = ledger.conn
        row = ledger.latest_document(rid, "resolution", state["active_iteration"])
        assert row["id"] == result["handoff"]["resolution_ref"]
        resolution = json.loads(row["body"])
        assert resolution["request_ref"] == question["request_ref"]
        assert resolution["decided_by"] == "human"
        assert resolution["spec_ref"] == result["handoff"]["spec_ref"]
        assert (
            db.execute("SELECT count(*) FROM documents WHERE kind='spec'").fetchone()[0]
            == 2
        )
        assert (
            db.execute("SELECT count(*) FROM messages WHERE ack IS NULL").fetchone()[0]
            == 0
        )
        assert (
            db.execute("SELECT count(*) FROM jobs WHERE status='completed'").fetchone()[
                0
            ]
            == 3
        )
        assert not db.execute("SELECT 1 FROM controller_leases").fetchone()
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        assert build._git_ref(project / "repository", penny.REF) == state["base_commit"]
        assert build._git(project / "repository", "remote") == ""
    return result


def test_offline_restart_keeps_unanswered_question_and_replays_once(project):
    verify_handoff(project, False)


@pytest.mark.skipif(
    os.environ.get("DESIGN_LOOP_AUTHORING_E2E") != "1",
    reason="requires Linux isolation",
)
def test_sandboxed_workspace_handoff(project):
    verify_handoff(project, True)


def test_strict_run_never_falls_back_to_host(project, monkeypatch):
    def unavailable(*a):
        raise authoring.SandboxUnavailable("test missing cgroup")

    monkeypatch.setattr(authoring, "require", unavailable)
    monkeypatch.setattr(
        job_cli, "run_fixture", lambda *a, **kw: pytest.fail("host fallback")
    )
    state, code = start("--sandbox-jobs")
    assert code == 5 and state["status"] == "BLOCKED" and state["run_id"]
    assert "test missing cgroup" in state["reason"]
    blocked, code = mutation(state, "resume")
    assert code == 5 and blocked["status"] == "BLOCKED"
    assert mutation(blocked, "cancel", "--reason", "no isolation")[1] == 0
    with Ledger(project) as ledger:
        assert not ledger.conn.execute("SELECT 1 FROM jobs").fetchone()


def test_untrusted_reply_fenced_by_channel_and_current_revision(project):
    state, _ = start()
    with Ledger(project) as ledger:
        rid = state["run_id"]
        pid = ledger.project_for_run(rid)
        with ledger.lease(pid) as token:
            c = workspace.Workspace(ledger, rid, pid, token)
            channel = c.claim()
            body = json.loads(ANSWER.read_text())
            req = job_cli.JobRequest(
                1, "clarification.answer", {"key": "CLR-001", "document": body}
            )
            for change in (
                {"role": "engineer"},
                {"attempt": 3},
                {"iteration": new_id()},
                {"base": new_id()},
                {"digest": "0" * 64},
                {"job": new_id(), "run": new_id()},
            ):
                with pytest.raises(ConflictError):
                    c.submit(replace(channel, **change), req, new_id())
            with pytest.raises(ConflictError):
                c.submit(channel, replace(req, op="prototype.submit"), new_id())
            with pytest.raises(ValueError):
                c.submit(
                    channel,
                    replace(
                        req,
                        args={
                            "key": "CLR-001",
                            "document": body | {"decided_by": "human"},
                        },
                    ),
                    new_id(),
                )
            ledger.conn.execute(
                "UPDATE jobs SET lease_until='2000' WHERE id=?", (channel.job,)
            )
            with pytest.raises(LeaseError):
                c.submit(channel, req, new_id())
            fresh = c.claim()
            with pytest.raises(ConflictError):
                c.submit(channel, req, new_id())
            receipt_id = new_id()
            receipt = c.submit(fresh, req, receipt_id)
            assert c.submit(fresh, req, receipt_id) == receipt
            with pytest.raises(ConflictError):
                c.submit(
                    fresh,
                    replace(req, args={"key": "CLR-002", "document": body}),
                    receipt_id,
                )
            assert c.read("resolution", c.iid)["decided_by"] == "designer"
            c.drive()
            assert c.status()["handoff"]


def test_lost_worker_recovery_fences_old_reply(project, monkeypatch):
    old = []

    def crash(self, channel):
        old.append(channel)
        raise SystemExit("simulated interruption")

    request = new_id()
    with monkeypatch.context() as m:
        m.setattr(workspace.Workspace, "execute", crash)
        with pytest.raises(SystemExit):
            start("--request-id", request)
    state, code = start("--request-id", request)
    assert code == 3 and state["run_id"] == old[0].run
    with Ledger(project) as ledger:
        assert (
            ledger.conn.execute(
                "SELECT status FROM jobs WHERE id=?", (old[0].job,)
            ).fetchone()[0]
            == "cancelled"
        )
        assert ledger.conn.execute("SELECT count(*) FROM runs").fetchone()[0] == 1
        assert ledger.conn.execute(
            "SELECT 1 FROM transitions WHERE after_state LIKE '%RECOVERING%'"
        ).fetchone()
        assert (
            ledger.conn.execute(
                "SELECT count(*) FROM documents WHERE kind='question'"
            ).fetchone()[0]
            == 1
        )


def test_denied_operator_mutations_and_cancel(project):
    state, _ = start()
    with pytest.raises(ValueError):
        command("pause", state["run_id"])
    with pytest.raises(ValueError):
        mutation(state, "claim", "--job", new_id(), "--actor", "designer")
    with pytest.raises(ConflictError):
        mutation(state, "answer", "CLR-002", "--file", ANSWER)
    closed, code = mutation(state, "cancel", "--reason", "stop")
    assert code == 0 and closed["status"] == "CANCELLED" and not closed["next_actions"]
    with pytest.raises(ConflictError):
        mutation(closed, "resume")


def test_snapshot_is_independent_of_current_template_and_ref_drift_blocks_answer(
    project, monkeypatch
):
    state, _ = start()
    with monkeypatch.context() as m:
        m.setattr(penny, "TEMPLATE", project / "intentionally-absent")
        m.setattr(penny, "CANVAS", project / "intentionally-absent")
        manifest, _, refs = penny.snapshot(project, state["base_commit"])
        assert set(refs) == {f.id for f in manifest.frames}
    repo = project / "repository"
    changed = build._git(
        repo,
        "commit-tree",
        build._git(repo, "rev-parse", penny.REF + "^{tree}"),
        "-p",
        state["base_commit"],
        "-m",
        "simulate unrelated controller write",
    )
    build._git(repo, "update-ref", penny.REF, changed, state["base_commit"])
    with pytest.raises(ConflictError, match="base changed"):
        mutation(state, "answer", "CLR-001", "--file", ANSWER)
    assert command("status", state["run_id"])[0]["revision"] == state["revision"]
    assert build._git_ref(repo, penny.REF) == changed


def test_lost_operator_response_after_committing_answer(project, monkeypatch):
    state, _ = start()
    request = new_id()

    def crash(self):
        raise SystemExit("answer committed before handoff")

    with monkeypatch.context() as m:
        m.setattr(workspace.Workspace, "drive", crash)
        with pytest.raises(SystemExit):
            mutation(state, "answer", "CLR-001", "--file", ANSWER, request=request)
    result, code = mutation(
        state, "answer", "CLR-001", "--file", ANSWER, request=request
    )
    assert code == 0 and result["handoff"]
    with Ledger(project) as ledger:
        assert (
            ledger.conn.execute(
                "SELECT count(*) FROM documents WHERE kind='resolution'"
            ).fetchone()[0]
            == 1
        )
