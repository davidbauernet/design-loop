from __future__ import annotations

import json
import shutil
import struct
import zlib
from pathlib import Path
from zipfile import ZipFile

import pytest
from pydantic import ValidationError

from design_loop import config, evaluation, models, research

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "profile"


@pytest.fixture
def inputs():
    cfg = config.load_config()
    return (
        config.load_brief(EXAMPLE / "brief.yaml"),
        config.load_study(EXAMPLE / "study.yaml", cfg),
        cfg,
    )


def _save(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")


def _checks(keys):
    return [
        models.GateCheck(
            key=key,
            required=True,
            result="pass",
            evidence=[research.QA_MEASUREMENTS.get(key, "accessibility.json")],
            reason="Passed fixture check",
        )
        for key in sorted(keys)
    ]


def _png(path, width=1440, height=900):
    def chunk(name, data):
        return (
            struct.pack(">I", len(data))
            + name
            + data
            + struct.pack(">I", zlib.crc32(name + data))
        )

    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(b"\x00" * (width * height + height)))
        + chunk(b"IEND", b"")
    )


def _trace(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(path, "w") as archive:
        archive.writestr("trace.trace", "{}\n")


def _evidence(
    assignment,
    edition,
    base,
    cfg,
    *,
    attempt=1,
    kind="iteration",
    outcome=None,
    binding=None,
    directory=None,
):
    binding = binding or research.session_binding(
        assignment,
        run="test",
        iteration="iteration",
        build_ref=f"build-{edition}",
        build_digest="a" * 64,
        attempt=attempt,
        session=f"{assignment.id}-{attempt}",
        kind=kind,
        adapter=cfg.agent_adapter,
    )
    directory = directory or research.attempt_directory(base / "reports", binding)
    directory.mkdir(parents=True, exist_ok=True)
    if outcome is not None:
        result = {
            "binding": binding.model_dump(),
            "outcome": outcome,
            "actions": 0,
            "events": [],
            "error": "worker disconnected",
        }
        _save(directory / "result.json", result)
        return {
            "receipt": result,
            "evidence": research.evidence_digests(directory, ["result.json"]),
        }
    packet = research.scripted_inputs(assignment, edition)
    script = packet["script"]
    visits_editor = script != "abandon"
    outcome = {"success": "verified", "fail": "failed", "abandon": "abandoned"}[script]
    actions = 7 if visits_editor else 1
    device = cfg.devices[assignment.device]
    timestamp = "2025-09-16T12:00:01Z"
    events = [
        {
            "id": f"action-{i + 1:03d}",
            "session": binding.session,
            "action": "click",
            "x": 1,
            "y": 1,
            "observation": "Saw an account control",
            "expectation": "Open the account screen",
            "path": "/account",
            "screen": research.PILOT_EDITOR_SCREEN
            if visits_editor and i > 1
            else "account.overview",
            "before": f"action-{i:03d}.png" if i else "initial.png",
            "after": f"action-{i + 1:03d}.png",
            "timestamp": timestamp,
            "scroll_depth": 0,
        }
        for i in range(actions)
    ]
    media = ["initial.png", *(event["after"] for event in events)]
    proof = (
        {
            "verified": script == "success",
            "artifact": "proof.json",
            "reloaded": script == "success",
            "title": "Product Designer",
            "starting_title": "Analyst",
            "employer": "Juniper Studio",
            "starting_employer": "Juniper Studio",
        }
        if visits_editor
        else None
    )
    terminal = (
        {
            "action": "complete" if script == "fail" else "abandon",
            "session": binding.session,
            "timestamp": timestamp,
            "screenshot": events[-1]["after"],
        }
        if script != "success"
        else None
    )
    capture = {
        "session": binding.session,
        "context": f"context-{binding.session}",
        "outcome": outcome,
        "impression_at": "2025-09-16T12:00:00Z",
        "start_path": assignment.scenario.start_path,
        "start_screen": "dashboard",
        "width": device.width,
        "height": device.height,
        "elapsed_ms": 1000,
    }
    artifacts = {"initial": "initial.png", "trace": "trace.zip", "video": "video.webm"}
    if script == "success":
        artifacts["reload"] = "reload.png"
        media.append("reload.png")
    documents = {
        "binding": binding.model_dump(),
        "capture": capture,
        "events": events,
        "first_impression": packet["first_impression"],
        "interview": packet["interview"],
    }
    if proof is not None:
        documents["proof"] = proof
    if terminal is not None:
        documents["terminal"] = terminal
    for key, value in documents.items():
        artifacts[key] = f"{key}.json"
        _save(directory / artifacts[key], value)
    for name in media:
        _png(directory / name, device.width, device.height)
    _trace(directory / "trace.zip")
    (directory / "video.webm").write_bytes(b"\x1a\x45\xdf\xa3video")
    result = {
        **documents,
        "outcome": outcome,
        "actions": actions,
        "destinations": [research.PILOT_DESTINATION] if visits_editor else [],
        "destination_seen": visits_editor,
        "artifact_paths": artifacts,
    }
    _save(directory / "result.json", result)
    return {
        "receipt": result,
        "evidence": research.evidence_digests(
            directory, ["result.json", *artifacts.values(), *media]
        ),
    }


def _qa(
    base, edition, gates, accessibility, cfg, *, run_id="test", iteration_id="iteration"
):
    directory = base / "qa"
    directory.mkdir(parents=True)
    binding = {
        "run": run_id,
        "iteration": iteration_id,
        "build_ref": f"build-{edition}",
        "build_digest": "a" * 64,
        "design_snapshot": f"design-{edition}",
        "qa_session": f"qa-{edition}",
    }
    approval = {
        "approved": True,
        "reviewer": "Reviewer",
        "kind": "synthetic",
        "manifest_sha256": "c" * 64,
    }
    measured = []
    for device in cfg.devices:
        rows = []
        for screen in research.QA_SCREENS:
            row = {"screen": screen, "result": "pass"}
            for key in ("screenshot", "reference", "difference", "mask"):
                row[key] = f"{device}-{screen}-{key}.png"
                _png(directory / row[key], 1, 1)
            rows.append(row)
        measured.append(rows)
        _trace(directory / f"behavior-{device}" / "trace.zip")
    _trace(directory / "isolation-a" / "trace.zip")
    (directory / "isolation-a" / "video.webm").write_bytes(b"\x1a\x45\xdf\xa3video")
    (directory / "isolation-b").mkdir()
    _png(directory / "isolation-b" / "isolated.png", 1, 1)
    for name in research.QA_MEASUREMENTS.values():
        _save(
            directory / name,
            {"devices": measured, "approval": approval}
            if name == "visual.json"
            else [{"recorded": True}],
        )
    _save(directory / "qa-binding.json", binding)
    _save(
        directory / "result.json",
        {
            "checks": [check.model_dump() for check in gates.checks],
            "open_blockers": gates.open_blockers,
            "binding": binding,
            "reference_approval": approval,
            "accessibility_checks": [check.model_dump() for check in accessibility],
        },
    )
    return {
        "gates": gates.model_dump(),
        "accessibility": [check.model_dump() for check in accessibility],
        "binding": binding,
        "reference_approval": approval,
        "evidence": research.qa_evidence(
            directory, gates, accessibility, list(cfg.devices)
        ),
    }


def _run(
    tmp_path, inputs, edition, holdout=False, parent=None, change=None, tamper=None
):
    brief, study, cfg = inputs
    cfg = cfg.model_copy(update={"agent_adapter": "scripted"})
    panel = research.make_panel(
        brief, study, cfg, iteration=edition, holdout=holdout, run_key="test"
    )
    base = tmp_path / "validation" if holdout else tmp_path
    kind = "validation" if holdout else "iteration"
    evidence = {
        assignment.id: _evidence(assignment, edition, base, cfg, kind=kind)
        for assignment in panel
    }
    gates = models.FidelityReport(
        build_ref=f"build-{edition}",
        snapshot=f"design-{edition}",
        checks=_checks(evaluation.REQUIRED_GATE_KEYS),
        open_blockers=[],
    )
    accessibility = _checks(evaluation.ACCESSIBILITY_KEYS)
    if change:
        gates, accessibility = change(panel, evidence, gates, accessibility)
    qa = _qa(tmp_path, edition, gates, accessibility, cfg)
    if tamper:
        tamper(panel, evidence, qa)
    return research.run_round(
        assignments=panel,
        evidence=evidence,
        study=study,
        config=cfg,
        gates=gates,
        accessibility=accessibility,
        output_dir=base / "reports",
        edition=edition,
        parent=parent,
        kind=kind,
        qa_receipt=qa,
        build_ref=f"build-{edition}",
        build_digest="a" * 64,
        run_id="test",
        iteration_id="iteration",
    )


def test_pilot_scores_and_separate_holdout(tmp_path, inputs):
    first = _run(tmp_path / "one", inputs, 1)
    second = _run(tmp_path / "two", inputs, 2, parent=first)
    holdout = _run(tmp_path / "validation", inputs, 2, holdout=True)
    assert first.scores.overall.aggregate == 81.25
    assert first.scores.overall.metrics["comprehension"].score == 87.5
    assert first.scores.overall.metrics["discovery"].possible == 8
    assert not first.qualifies
    assert second.scores.overall.aggregate == 98.75
    assert second.comparisons["parent"].comparable
    assert second.qualifies and holdout.qualifies
    assert holdout.kind == "validation"
    assert holdout.scores.recurring is None
    assert {a.profile_id for a in holdout.assignments}.isdisjoint(
        a.profile_id for a in second.assignments
    )
    assert evaluation.rank_candidates([first, second, holdout]) == [second]
    report_file = tmp_path / "one" / "reports" / "report.json"
    reopened = evaluation.RoundReport.model_validate_json(report_file.read_text())
    assert reopened == first
    assert len(first.findings) == 2
    assert first.findings[0].evidence and first.findings[0].opinions
    page = report_file.with_suffix(".html").read_text()
    assert "Simulated interview responses" in page
    assert "81.25" in page
    assert "../sessions/" in page


def test_missing_coverage_withholds_aggregate(tmp_path, inputs):
    def remove_evidence(panel, evidence, gates, accessibility):
        evidence.pop(panel[0].id)
        return gates, accessibility

    report = _run(tmp_path, inputs, 2, change=remove_evidence)
    score = report.scores.overall
    assert score.metrics["completion"].score == 100
    assert score.counted_assignments == 7
    assert score.aggregate is None and score.meets_targets is None
    assert not report.qualifies


def test_verified_requires_persisted_reloaded_proof(tmp_path, inputs):
    def remove_proof(panel, evidence, gates, accessibility):
        (tmp_path / "sessions" / panel[0].id / "attempt-1" / "proof.json").unlink()
        return gates, accessibility

    with pytest.raises(
        ValueError, match="required evidence is missing or empty: proof.json"
    ):
        _run(tmp_path, inputs, 2, change=remove_proof)


def test_mandatory_gate_is_not_overridden_by_score(tmp_path, inputs):
    eligible = _run(tmp_path / "eligible", inputs, 2)

    def fail_gate(panel, evidence, gates, accessibility):
        checks = [
            check.model_copy(update={"result": "fail", "reason": "Keyboard trap"})
            if check.key == "accessibility"
            else check
            for check in gates.checks
        ]
        return gates.model_copy(update={"checks": checks}), accessibility

    candidate = _run(
        tmp_path / "regression", inputs, 3, parent=eligible, change=fail_gate
    )
    assert candidate.scores.overall.aggregate == 98.75
    assert candidate.critical_count == 1
    assert not candidate.qualifies
    assert candidate.comparisons["parent"].new_critical == ["gate.accessibility"]
    assert evaluation.rank_candidates([candidate, eligible]) == [eligible]


def test_infrastructure_attempt_is_not_counted(tmp_path, inputs):
    def retry(panel, evidence, gates, accessibility):
        first = panel[0]
        cfg = inputs[2].model_copy(update={"agent_adapter": "scripted"})
        shutil.rmtree(tmp_path / "sessions" / first.id / "attempt-1")
        evidence[first.id] = [
            _evidence(first, 2, tmp_path, cfg, outcome="infrastructure"),
            _evidence(first, 2, tmp_path, cfg, attempt=2),
        ]
        return gates, accessibility

    report = _run(tmp_path, inputs, 2, change=retry)
    assert len(report.attempts) == 9
    assert sum(attempt.counted for attempt in report.attempts) == 8
    assert report.scores.overall.aggregate == 98.75


def test_paneled_identity_and_progressive_disclosure(inputs):
    brief, study, cfg = inputs
    one = research.make_panel(brief, study, cfg, iteration=1)
    two = research.make_panel(brief, study, cfg, iteration=2)
    assert [a.profile_id for a in one if a.cohort == "recurring"] == [
        a.profile_id for a in two if a.cohort == "recurring"
    ]
    assert {a.profile_id for a in one if a.cohort == "fresh"}.isdisjoint(
        a.profile_id for a in two if a.cohort == "fresh"
    )
    assert all(a.persona.device == a.device for a in one)
    impression_packet = research.public_profile(one[0])
    assert not {
        "evidence",
        "cohort",
        "fixture_ref",
        "outcome_check",
        "goal",
    }.intersection(impression_packet)
    assert set(research.public_goal(one[0])) == {"goal", "inputs"}


def test_contracts_reject_unknown_keys_and_invalid_coordinates():
    with pytest.raises(ValidationError):
        config.load_config(overrides={"limits": {"typo": True}})
    with pytest.raises(ValidationError):
        config.load_config(overrides={"weights": {"completion": 31}})
    with pytest.raises(ValidationError):
        models.ParticipantAction(
            action="click", x=-1, y=0, observation="Header", expectation="Account"
        )
    action = models.ParticipantAction(
        action="hover", x=300, y=300, observation="Menu", expectation="Tooltip"
    )
    with pytest.raises(ValueError, match="outside"):
        action.check_viewport(300, 560)


def test_empty_denominators_and_unavailable_accessibility(inputs):
    _, study, cfg = inputs
    checks = _checks(evaluation.ACCESSIBILITY_KEYS)
    checks[0] = checks[0].model_copy(update={"result": "unavailable"})
    score = evaluation.score_round([], [], study, cfg, checks).overall
    assert score.aggregate is None and not score.coverage_complete
    assert score.metrics["completion"].score is None
    assert (
        score.metrics["accessibility"].earned == 5
        and score.metrics["accessibility"].possible == 6
    )


@pytest.mark.parametrize(
    "name", ["initial.png", "action-003.png", "video.webm", "trace.zip", "events.json"]
)
def test_missing_mandatory_participant_artifacts_fail_closed(tmp_path, inputs, name):
    def tamper(panel, evidence, qa):
        (tmp_path / "sessions" / panel[0].id / "attempt-1" / name).unlink()

    with pytest.raises(ValueError, match="required evidence is missing"):
        _run(tmp_path, inputs, 2, tamper=tamper)


def test_same_receipt_cannot_be_scored_under_a_new_assignment(tmp_path, inputs):
    def replay(panel, evidence, qa):
        for assignment in panel[1:]:
            evidence[assignment.id] = evidence[panel[0].id]

    with pytest.raises(ValueError, match="different run, build, assignment or attempt"):
        _run(tmp_path, inputs, 2, tamper=replay)


def test_duplicate_browser_context_rejected_despite_new_assignment_binding(
    tmp_path, inputs
):
    def replay(panel, evidence, qa):
        first = evidence[panel[0].id]["receipt"]
        second_record = evidence[panel[1].id]
        second = second_record["receipt"]
        directory = tmp_path / "sessions" / panel[1].id / "attempt-1"
        second["capture"]["context"] = first["capture"]["context"]
        _save(directory / "capture.json", second["capture"])
        _save(directory / "result.json", second)
        second_record["evidence"] = research.evidence_digests(
            directory, list(second_record["evidence"])
        )

    with pytest.raises(ValueError, match="browser context was reused"):
        _run(tmp_path, inputs, 2, tamper=replay)


def test_qa_cannot_qualify_from_the_verdict_without_measurements(tmp_path, inputs):
    def tamper(panel, evidence, qa):
        (tmp_path / "qa" / "geometry.json").unlink()

    with pytest.raises(
        ValueError, match="required evidence is missing or empty: geometry.json"
    ):
        _run(tmp_path, inputs, 2, tamper=tamper)


def test_geometric_measurements_cannot_change_after_qa(tmp_path, inputs):
    def corrupt(panel, evidence, qa):
        _save(tmp_path / "qa" / "geometry.json", [{"different": True}])

    with pytest.raises(ValueError, match="QA evidence is missing or changed"):
        _run(tmp_path, inputs, 2, tamper=corrupt)


def test_holdout_fixtures_cannot_duplicate_generated_development_behavior(inputs):
    brief, study, cfg = inputs
    first = research.make_panel(brief, study, cfg)[0]
    fixture = config.ProfileFixture(
        cohort="holdout",
        edition=1,
        slot=first.slot,
        persona=first.persona.model_copy(update={"name": "A different identity"}),
    )
    study = study.model_copy(
        update={"profile_fixtures": {"different-profile-id": fixture}}
    )
    with pytest.raises(ValueError, match="holdout behavioral profile overlaps"):
        research.make_panel(brief, study, cfg, holdout=True)


def test_project_reserves_fresh_holdout_across_runs(tmp_path, inputs):
    import sqlite3
    from types import SimpleNamespace

    brief, study, cfg = inputs
    db = sqlite3.connect(tmp_path / "project.db")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE branches(id TEXT, project TEXT);
        CREATE TABLE runs(id TEXT, branch TEXT);
        CREATE TABLE documents(id INTEGER PRIMARY KEY, run TEXT, kind TEXT, logical_key TEXT, body TEXT);
        CREATE TABLE assignments(persona INTEGER, cohort TEXT);
        INSERT INTO branches VALUES ('main', 'project'), ('fork', 'project'), ('other', 'other');
        INSERT INTO runs VALUES ('first', 'main'), ('second', 'fork'), ('different-project', 'other');
    """)
    controller = SimpleNamespace(
        pid="project", rid="first", db=db, brief=brief, study=study, config=cfg
    )
    development = {
        number: research.make_panel(brief, study, cfg, iteration=number)
        for number in range(1, cfg.max_iterations + 1)
    }
    first = research.reserve_holdout(controller, 1, development)
    db.execute(
        "INSERT INTO documents(run,kind,logical_key,body) VALUES ('first','roster','holdout',?)",
        (json.dumps([item.model_dump(mode="json") for item in first]),),
    )
    controller.rid = "second"
    second = research.reserve_holdout(controller, 1, development)
    assert {item.profile_id for item in first}.isdisjoint(
        item.profile_id for item in second
    )
    assert {research._behavior(item.persona) for item in first}.isdisjoint(
        research._behavior(item.persona) for item in second
    )
    assert [(item.device, item.scenario_id) for item in first] == [
        (item.device, item.scenario_id) for item in second
    ]
    controller.pid = "other"
    assert [item.profile_id for item in first] == [
        item.profile_id for item in research.reserve_holdout(controller, 1, development)
    ]
    db.close()


def test_empty_holdout_reports_expected_coverage(tmp_path, inputs):
    _, study, cfg = inputs
    report = research.run_round(
        assignments=[],
        evidence={},
        study=study,
        config=cfg,
        gates=None,
        output_dir=tmp_path / "reports",
        edition=2,
        kind="validation",
    )
    assert report.kind == "validation" and not report.qualifies
    assert report.scores.overall.expected_assignments == cfg.panel.holdout
    assert report.scores.overall.counted_assignments == 0
    assert report.scores.overall.aggregate is None


def test_interrupted_and_invalid_workers_are_journaled_before_retry(
    tmp_path, inputs, monkeypatch
):
    from design_loop import controller, pilot
    from design_loop.adapters import build, paper
    from design_loop.storage import Ledger, new_id

    class WorkerInterrupted(BaseException):
        pass

    brief, study, cfg = inputs
    cfg = cfg.model_copy(
        update={"agent_adapter": "scripted", "paper_adapter": "offline"}
    )
    attempt_numbers = []
    with Ledger(tmp_path) as ledger:
        project = ledger.create_project("Penny")
        with ledger.lease(project) as token:
            run = controller.create(
                ledger, token, project, new_id(), {}, brief, cfg, study
            )
            ctl = controller.Controller(ledger, run, project, token)
            iteration = ctl.iteration
            iid = iteration["id"]
            folder = ctl.base / iid
            fixture = build.TEMPLATE / "reference" / "account.json"
            build_info = {
                "commit": "build-2",
                "build_digest": "a" * 64,
                "fixture_digest": paper.digest(fixture.read_bytes()),
            }
            (assignment,) = research.make_panel(brief, study, cfg, run_key=run)[:1]
            gates = models.FidelityReport(
                build_ref="build-2",
                snapshot="design-2",
                checks=_checks(evaluation.REQUIRED_GATE_KEYS),
                open_blockers=[],
            )
            qa = _qa(
                folder,
                2,
                gates,
                _checks(evaluation.ACCESSIBILITY_KEYS),
                cfg,
                run_id=run,
                iteration_id=iid,
            )

            def setup(db, state):
                ctl.put("build", iid, build_info)
                ctl.put("qa", iid, qa)
                pilot.assign(ctl, [assignment], build_info["commit"])
                return {}

            ctl.checkpoint("prepare test dispatch", setup)
            monkeypatch.setattr(
                build, "verify_candidate", lambda *args, **kwargs: build_info
            )

            def worker(command, output, dist, edition, **kwargs):
                binding = research.SessionBinding.model_validate(kwargs["binding"])
                attempt_numbers.append(binding.attempt)
                if binding.attempt == 1:
                    output.mkdir(parents=True)
                    (output / "partial.txt").write_text("interrupted capture")
                    raise WorkerInterrupted()
                if binding.attempt == 2:
                    # An outcome claim without a persisted event log must never enter the denominator.
                    return {
                        "binding": binding.model_dump(),
                        "outcome": "verified",
                        "actions": 0,
                        "events": [],
                    }
                return _evidence(
                    assignment, edition, folder, cfg, binding=binding, directory=output
                )["receipt"]

            monkeypatch.setattr(build, "worker", worker)
            with pytest.raises(WorkerInterrupted):
                pilot.collect(ctl, iteration, folder, [assignment], 2)
            assert [
                tuple(row)
                for row in ctl.db.execute("SELECT outcome,counted FROM sessions")
            ] == [(None, 0)]
            # Simulate a process exit before its staging directory was published.
            sid = ctl.db.execute("SELECT id FROM sessions").fetchone()[0]
            partial = folder / "sessions" / assignment.id / "attempt-1"
            staging = partial.with_name(f".attempt-1-capture-{sid}")
            partial.rename(staging)
            evidence = pilot.collect(ctl, iteration, folder, [assignment], 2)
            assert [item["receipt"]["outcome"] for item in evidence[assignment.id]] == [
                "interrupted",
                "infrastructure",
                "verified",
            ]
            assert not staging.exists()
            assert ctl.db.execute(
                "SELECT 1 FROM artifacts WHERE path LIKE '%/attempt-1/partial.txt'"
            ).fetchone()
            assert attempt_numbers == [1, 2, 3]
            assert [
                tuple(row)
                for row in ctl.db.execute(
                    "SELECT attempt,counted FROM sessions ORDER BY attempt"
                )
            ] == [(1, 0), (2, 0), (3, 1)]
            assert ctl.db.execute("SELECT count(*) FROM events").fetchone()[0] == 7
            assert (
                folder / "sessions" / assignment.id / "attempt-1" / "partial.txt"
            ).is_file()
            assert (
                folder
                / "sessions"
                / assignment.id
                / "attempt-2"
                / "worker-receipt.json"
            ).is_file()
            assert pilot.collect(ctl, iteration, folder, [assignment], 2) == evidence
            assert attempt_numbers == [1, 2, 3]


def test_trace_policy_binds_summaries_and_requires_failed_group_recordings(
    tmp_path, inputs, monkeypatch
):
    from design_loop import workspace_qa

    cfg = inputs[2]
    checks = _checks(evaluation.REQUIRED_GATE_KEYS)
    gates = models.FidelityReport(
        build_ref="build-1", snapshot="design-1", checks=checks, open_blockers=[]
    )
    accessibility = _checks(evaluation.ACCESSIBILITY_KEYS)
    _qa(tmp_path, 1, gates, accessibility, cfg)
    folder = tmp_path / "qa"
    result = json.loads((folder / "result.json").read_text())
    binding = result["binding"]
    binding.update(design_ref="design-1", settings={})
    result["environment"] = {"chromium": "fixture"}
    behavior = [{"trace": f"behavior-{device}/trace.zip"} for device in cfg.devices]
    _save(folder / "functionality.json", behavior)
    for context in (
        "desktop",
        "mobile",
        "behavior-desktop",
        "behavior-mobile",
        "isolation-a",
        "isolation-b",
    ):
        path = folder / context / "trace.zip"
        path.parent.mkdir(exist_ok=True)
        with ZipFile(path, "w") as trace:
            trace.writestr("trace.trace", '{"type":"before","params":"private"}\n')

    monkeypatch.setattr(workspace_qa.build, "worker", lambda *a, **kw: result)
    workspace_qa.measure(tmp_path, folder, binding, [], {})
    assert not list(folder.rglob("trace.zip"))
    for row in json.loads((folder / "functionality.json").read_text()):
        summary = (folder / row["trace"]).read_text()
        assert json.loads(summary)["actions"] == 1 and "private" not in summary

    def audit():
        return research.qa_evidence(folder, gates, accessibility, cfg.devices)

    assert len([name for name in audit() if name.endswith("trace-summary.json")]) == 6
    path = folder / "isolation-b/trace-summary.json"
    saved = path.read_text()
    path.write_text(saved.replace("qa-1", "qa-2"))
    with pytest.raises(ValueError, match="another recording"):
        audit()
    path.write_text(saved)
    index = next(i for i, item in enumerate(gates.checks) if item.key == "geometry")
    gates.checks[index] = gates.checks[index].model_copy(update={"result": "fail"})
    with pytest.raises(ValueError, match="trace.zip"):
        audit()
    for device in cfg.devices:
        _trace(folder / device / "trace.zip")
    assert len([name for name in audit() if name.endswith("/trace.zip")]) == 2
