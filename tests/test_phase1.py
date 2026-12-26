import os
from dataclasses import replace

import pytest

from design_loop import canvas_job, cli, config, controller, phase1
from design_loop.canvas import CanvasConflict, generate_canvas, read_manifest
from design_loop.storage import ConflictError, Ledger, new_id


@pytest.fixture
def leased(tmp_path):
    manifest = read_manifest(phase1.FIXTURE)
    with Ledger(tmp_path / "controller") as ledger:
        project = ledger.create_project("Penny")
        with ledger.lease(project) as token:
            run, iteration = phase1._fixture_run(ledger, project, token)
            lease = canvas_job.issue(ledger, token, run, iteration, manifest)
            yield ledger, token, lease, generate_canvas(manifest)


def test_proof_replays_once_without_touching_project_or_fixture(monkeypatch, tmp_path):
    projects = tmp_path / "private"
    monkeypatch.setenv("DESIGN_LOOP_PROJECTS", str(projects))
    before = phase1.FIXTURE.read_bytes()
    report, code = cli.dispatch(cli.parser().parse_args(["canvas", "proof", "--json"]))
    assert code == 0
    assert report["before"]["overview-mobile"] == [1520, 0]
    assert report["after"]["overview-mobile"] == [1600, 0]
    assert report["before"]["overview-desktop"] == report["after"]["overview-desktop"]
    assert report["request_replay_verified"] and report["render_inputs_unchanged"]
    assert report["editor"] == {} and report["mode"] == "synthetic-position"
    assert not projects.exists() and before == phase1.FIXTURE.read_bytes()


@pytest.mark.parametrize(
    "incident",
    [
        "pause",
        "expired",
        "other_job",
        "stale",
        "wrong_project_token",
        "wrong_attempt",
    ],
)
def test_controller_rejects_ineligible_proposals(leased, incident):
    ledger, token, lease, source = leased
    db = ledger.conn
    if incident == "pause":
        db.execute(
            "INSERT INTO control_requests VALUES(?,?,'pause','operator hold',?,NULL)",
            (new_id(), lease.run, lease.revision),
        )
    elif incident == "expired":
        db.execute("UPDATE jobs SET lease_until='2000-01-01' WHERE id=?", (lease.job,))
    elif incident == "other_job":
        another = ledger.queue_job(
            db, lease.run, "other", "designer", lease.base, iteration_id=lease.iteration
        )
        ledger.claim_job(db, lease.run, another, "designer")
        lease = replace(lease, job=another)
    elif incident == "stale":
        db.execute("UPDATE runs SET revision=revision+1 WHERE id=?", (lease.run,))
    elif incident == "wrong_project_token":
        token = new_id()
    elif incident == "wrong_attempt":
        lease = replace(lease, attempt=lease.attempt + 1)
    with pytest.raises(ConflictError):
        canvas_job.submit(ledger, token, lease, source, new_id())
    assert (
        ledger.latest_document(lease.run, "canvas", lease.iteration)["id"] == lease.base
    )
    assert (
        db.execute("SELECT COUNT(*) FROM job_replies WHERE accepted=1").fetchone()[0]
        == 0
    )


def test_source_changes_and_conflicting_replay_never_overwrite(leased):
    ledger, token, lease, source = leased
    with pytest.raises(CanvasConflict):
        canvas_job.submit(ledger, token, lease, source + "\nthrow Error();", new_id())
    request = new_id()
    moved = source.replace("x={1520}", "x={1640}")
    result = canvas_job.submit(ledger, token, lease, moved, request)
    with pytest.raises(ConflictError):
        canvas_job.submit(ledger, token, lease, source, request)
    assert (
        ledger.latest_document(lease.run, "canvas", lease.iteration)["id"]
        == result["document"]
    )


@pytest.mark.parametrize("change", ["link", "hardlink", "extra", "oversized"])
def test_harvest_only_expected_regular_output(tmp_path, change):
    out = tmp_path / "output"
    out.mkdir()
    target = out / phase1.BOARD_FILE
    secret = tmp_path / "secret"
    secret.write_text("private")
    if change == "link":
        target.symlink_to(secret)
    elif change == "hardlink":
        target.hardlink_to(secret)
    elif change == "extra":
        target.write_text("output")
        (out / "other").touch()
    else:
        target.write_bytes(b"X" * (phase1.MAX_SOURCE_BYTES + 1))
    with pytest.raises((ValueError, OSError)):
        phase1._read_output(out)


def test_doctor_distinguishes_blocker_from_editor_success(monkeypatch):
    monkeypatch.setattr(
        phase1.authoring,
        "probe",
        lambda _: {"available": False, "reason": "no delegation"},
    )
    monkeypatch.setattr(phase1, "canvas_proof", lambda editor: {"editor": editor})
    result, code = cli.dispatch(cli.parser().parse_args(["doctor", "--phase1"]))
    assert code == 5 and result["canvas"]["editor"]
    assert (
        not result["phase1_checks_passed"] and not result["untrusted_dispatch_enabled"]
    )
    assert result["sandbox"]["reason"] == "no delegation"


@pytest.mark.skipif(
    os.environ.get("DESIGN_LOOP_CANVAS_E2E") != "1", reason="opt-in real editor"
)
def test_actual_drag_reopens_in_a_new_editor():
    report = phase1.canvas_proof(editor=True)
    assert report["mode"] == "trusted-editor"
    assert report["before"]["overview-mobile"] != report["after"]["overview-mobile"]
    assert report["before"]["overview-desktop"] == report["after"]["overview-desktop"]
    assert report["render_inputs_unchanged"]
    assert set(report["editor"]) == {"drag", "reopen"}


def test_research_only_run_cannot_lease_a_layout_job(tmp_path):
    with Ledger(tmp_path / "controller") as ledger:
        project = ledger.create_project("Penny")
        with ledger.lease(project) as token:
            cfg = config.RunConfig(mode="research_only", agent_adapter="scripted")
            run = controller.create(
                ledger,
                token,
                project,
                new_id(),
                {"source_file": "fixture:penny"},
                config.load_brief(phase1.PROFILE / "brief.yaml"),
                cfg,
                config.load_study(phase1.PROFILE / "study.yaml", cfg),
            )
            iteration = controller.Controller(ledger, run, project, token).iid
            with pytest.raises(ConflictError, match="read-only"):
                canvas_job.issue(
                    ledger, token, run, iteration, read_manifest(phase1.FIXTURE)
                )
            assert ledger.latest_document(run, "canvas", iteration) is None
