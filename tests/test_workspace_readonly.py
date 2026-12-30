"""End-to-end read-only controller checks, including interrupted private preparation."""

from pathlib import Path

import pytest
import yaml
from test_workspace import PROFILE, command, mutation

from design_loop import release, workspace_readonly
from design_loop.adapters import build
from design_loop.adapters import penny_workspace as penny
from design_loop.storage import ConflictError, IntegrityError, Ledger, new_id
from design_loop.workspace import Workspace


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("DESIGN_LOOP_PROJECTS", str(tmp_path))
    brief = tmp_path / "brief.yaml"
    brief.write_text(
        (PROFILE / "brief.yaml")
        .read_text()
        .replace("source_file: null", "source_ref: fixture:penny")
    )
    command("init", "--project", "penny", "--brief", brief)
    return tmp_path / "penny"


def _start(study, *flags):
    return command(
        "start",
        "penny",
        "--offline",
        "--mode",
        "research_only",
        "--study",
        study,
        *flags,
    )


def _scope(tmp_path, *, mixed=False):
    data = yaml.safe_load((PROFILE / "study.yaml").read_text())
    data["exclusions"] = ["External account changes <unavailable>"]
    task = data["scenarios"]["promotion"]
    if not mixed:
        data["scenarios"].clear()
    data["scenarios"]["other"] = {**task, "outcome_check": "profile.salary.persisted"}
    data["scenarios"]["settings"] = {**task, "start_path": "/settings"}
    data["scenarios"]["login"] = {**task, "destinations": ["account.signin"]}
    path = tmp_path / "study.yaml"
    path.write_text(yaml.safe_dump(data))
    return path


def test_requires_explicit_pin(project, tmp_path):
    with pytest.raises(ValueError, match="pinned"):
        _start(_scope(tmp_path))
    assert not (project / "repository").exists()


def test_no_executable_tasks_recover_and_seal_only_coverage(
    project, tmp_path, monkeypatch
):
    study = _scope(tmp_path)
    commit = penny.pin(project)
    repo = project / "repository"
    refs = build._git(repo, "show-ref")

    def interrupt(*args):
        raise RuntimeError("interrupted coverage publication")

    with monkeypatch.context() as patch:
        patch.setattr(release, "_seal", interrupt)
        blocked, code = _start(study, "--source-ref", penny.SOURCE)
    assert code == 5 and blocked["phase"] == "FINALIZING"
    assert not blocked["coverage"]
    with pytest.raises(ConflictError):
        mutation(blocked, "build")
    request = new_id()
    state, code = mutation(blocked, "resume", request=request)
    assert mutation(blocked, "resume", request=request) == (state, 0)
    assert code == 0 and state["status"] == "FINISHED"
    assert not state["next_actions"]
    for key in (
        "research",
        "handoff",
        "latest_qa",
        "release",
        "selection",
        "validation",
    ):
        assert state[key] is None
    coverage = state["coverage"]
    assert coverage["outcome"] == "research_only"
    assert coverage["source_commit"] == commit and coverage["source_unchanged"]
    assert coverage["executable"] == [] and coverage["research_index"] is None
    assert set(coverage["unavailable"]) == {"other", "settings", "login"}
    assert "profile.salary.persisted" in " ".join(coverage["unknown"])
    assert build._git(repo, "show-ref") == refs
    rid = state["run_id"]
    assert command("verify", rid)[0]["verified"]
    result, code = command("report", rid)
    assert code == 0 and result["coverage"] == coverage
    path = Path(result["path"])
    assert path == project / coverage["index"]
    assert "&lt;unavailable&gt;" in path.read_text()
    with Ledger(project) as ledger:
        db = ledger.conn
        assert db.execute("SELECT access FROM iterations").fetchone()[0] == "readonly"
        assert db.execute("SELECT head FROM branches").fetchone()[0] is None
        assert not db.execute("SELECT 1 FROM assignments").fetchone()
        assert not db.execute("SELECT 1 FROM jobs").fetchone()
        assert not db.execute(
            "SELECT 1 FROM documents WHERE kind IN ('decision','resolution','release','candidate','validation','design','study_report')"
        ).fetchone()
    path.write_text("edited")
    with pytest.raises(IntegrityError):
        command("verify", rid)


def test_mixed_scope_isolated_private_build_and_recovery(
    project, tmp_path, monkeypatch
):
    commit = penny.pin(project)
    origin = project / "repository"
    refs = build._git(origin, "show-ref")
    attempts = []

    def interrupt(root, folder, **kwargs):
        attempts.append((root, folder, kwargs))
        raise RuntimeError("interrupted private build")

    monkeypatch.setattr(release.workspace_build, "build_candidate", interrupt)
    state, code = _start(_scope(tmp_path, mixed=True), "--source-ref", penny.SOURCE)
    assert code == 5 and state["phase"] == "IMPLEMENTING"
    rid = state["run_id"]
    root = project / "runs" / rid / state["active_iteration"]
    assert attempts[0][0] == root and attempts[0][1].is_relative_to(root)
    assert attempts[0][2]["base_commit"] == commit
    assert "interpretation" in attempts[0][2]["interaction_spec"]
    assert "resolution" not in attempts[0][2]["interaction_spec"]
    assert penny.verify_base(root, commit) == root / "repository"
    assert not (root / "repository/.git/objects/info/alternates").exists()
    assert build._git(root / "repository", "remote") == ""
    with Ledger(project) as ledger:
        c = Workspace(ledger, rid, ledger.project_for_run(rid))
        assert {a.scenario_id for a in c.panel(c.iteration)} == {"promotion"}
        assert len(workspace_readonly.scoped_study(c).exclusions) == 4
        assert not c.read("roster", "holdout")
        with pytest.raises(ConflictError):
            release.begin(c, False)
    resumed, code = mutation(state, "resume")
    assert code == 5 and attempts[1] == attempts[0]
    assert build._git(origin, "show-ref") == refs
    # A displaced private pin must block recovery, without writing to its source.
    build._git(root / "repository", "update-ref", "-d", penny.REF, commit)
    retried, code = mutation(resumed, "resume")
    assert code == 5 and len(attempts) == 2
    assert "base changed" in retried["reason"]
    assert build._git(origin, "show-ref") == refs


def test_failed_private_qa_never_dispatches_or_repairs(project, monkeypatch):
    """A failed measurement may explain an exclusion, never authorize the panel."""
    from design_loop import contracts, workspace_qa
    from design_loop.adapters import workspace_build

    def candidate(root, folder, **kwargs):
        folder.mkdir(parents=True)
        for file in (
            "account.json",
            "environment.json",
            "candidate.json",
            "inputs.json",
        ):
            (folder / file).write_text("{}")
        return kwargs | dict.fromkeys(
            (
                "lock_digest",
                "product_digest",
                "build_digest",
                "commit",
                "reference_digest",
                "fixture_digest",
            ),
            "a" * 40,
        )

    def measure(production, qa, *args, **kwargs):
        qa.mkdir(parents=True)
        (qa / "result.json").write_text("{}")

    def inspect(qa, binding, *args):
        report = contracts.FidelityReport(
            build_ref=binding["build_ref"],
            design_ref=binding["design_ref"],
            open_blockers=["geometry unavailable"],
            checks=[
                {
                    "key": "geometry",
                    "required": True,
                    "result": "unavailable",
                    "evidence": ["result.json"],
                    "reason": "geometry unavailable",
                }
            ],
        )
        return report, {"offsets_px": {}, "repair_routes": []}

    monkeypatch.setattr(workspace_build, "build_candidate", candidate)
    monkeypatch.setattr(workspace_build, "verify_candidate", lambda *a, **kw: None)
    monkeypatch.setattr(workspace_build, "candidate_edition", lambda *a: 1)
    monkeypatch.setattr(workspace_qa, "measure", measure)
    monkeypatch.setattr(workspace_qa, "inspect", inspect)
    state, code = _start(PROFILE / "study.yaml", "--source-ref", penny.SOURCE)
    assert code == 0 and state["phase"] == "COMPLETE"
    assert state["latest_qa"]["gates"] == {"geometry": "unavailable"}
    assert state["coverage"]["executable"] == []
    assert "geometry unavailable" in state["coverage"]["unavailable"]["promotion"]
    assert not state["release"] and not state["repair"] and not state["research"]
    assert command("verify", state["run_id"])[0]["verified"]
    with Ledger(project) as ledger:
        c = Workspace(ledger, state["run_id"], ledger.project_for_run(state["run_id"]))
        assert not c.read("study_dispatch", c.iid)
        with pytest.raises(IntegrityError):
            release.verify(c)
