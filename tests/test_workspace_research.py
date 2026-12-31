"""Exercise read-only workspace synthesis with sealed, controlled browser fixtures."""

from types import SimpleNamespace

import pytest
from test_research import _checks, _evidence, _png, _qa, _save, _trace

from design_loop import config, evaluation, models, research, workspace_research
from design_loop.adapters import penny_workspace as penny
from design_loop.canvas import read_manifest
from design_loop.storage import ConflictError


@pytest.fixture
def tested(tmp_path):
    cfg = config.RunConfig(agent_adapter="scripted")
    brief = config.load_brief(penny.ROOT / "examples/profile/brief.yaml")
    study = config.load_study(penny.ROOT / "examples/profile/study.yaml", cfg)
    panel = research.make_panel(brief, study, cfg, run_key="test")
    qa_parent = tmp_path / "candidates" / "1"
    round_root = tmp_path / "research"
    gates = models.FidelityReport(
        build_ref="build-1",
        snapshot="design-1",
        checks=_checks(evaluation.REQUIRED_GATE_KEYS),
        open_blockers=[],
    )
    qa = _qa(qa_parent, 1, gates, _checks(evaluation.ACCESSIBILITY_KEYS), cfg)
    qa_dir = qa_parent / "qa"
    qa["binding"]["design_ref"] = "pinned-design"
    _save(qa_dir / "qa-binding.json", qa["binding"])
    import json

    verdict = json.loads((qa_dir / "result.json").read_text())
    verdict["binding"] = qa["binding"]
    _save(qa_dir / "result.json", verdict)
    qa["evidence"] = research.qa_evidence(
        qa_dir, gates, _checks(evaluation.ACCESSIBILITY_KEYS), list(cfg.devices)
    )
    release = {
        "number": 1,
        "commit": "build-1",
        "prototype": "tested-prototype",
        "report": "fidelity-ref",
        "build_digest": "a" * 64,
        "qa_session": "qa-1",
        "qa_path": str(qa_dir.relative_to(tmp_path)),
        "gates": {check.key: "pass" for check in gates.checks},
    }
    docs = {
        ("roster", "1"): [item.model_dump() for item in panel],
        ("release", "iteration"): release,
        ("fidelity", "iteration"): {
            "build_ref": "build-1",
            "design_ref": "pinned-design",
            "checks": qa["gates"]["checks"],
            "open_blockers": [],
        },
        ("qa_receipt", "iteration"): {
            "summary": dict(release),
            "details": {
                "binding": qa["binding"],
                "approval": qa["reference_approval"],
                "evidence": qa["evidence"],
            },
        },
        ("canvas", "iteration"): read_manifest(penny.EDIT_PROFILE_CANVAS).model_dump(),
    }
    context = SimpleNamespace(
        rid="test",
        iid="iteration",
        root=tmp_path,
        study=study,
        config=cfg,
        iteration={"number": 1, "parent": None},
        read=lambda kind, key: docs[(kind, key)],
        doc=lambda kind: {"id": "fidelity-ref"},
        panel=lambda iteration: panel,
        ledger=SimpleNamespace(
            artifacts=SimpleNamespace(resolve=lambda path: tmp_path / path)
        ),
    )
    evidence = {a.id: [_evidence(a, 1, round_root, cfg)] for a in panel}
    return context, panel, evidence, round_root / "reports"


def test_score_and_evidence_anchors_are_read_only_and_reproducible(tested):
    c, panel, evidence, output = tested
    report, records = workspace_research.synthesize(c, panel, evidence, output)
    assert workspace_research.synthesize(c, panel, evidence, output) == (
        report,
        records,
    )
    assert not output.exists()
    assert report.scores.overall.aggregate == 81.25
    assert report.scores.overall.counted_assignments == 8
    assert report.scores.overall.meets_targets is False
    assert report.scores.holdout is None
    assert report.gate_passed
    assert not report.qualifies
    assert not report.dispositions
    assert [item["id"] for item in records] == [
        "promotion.destination-missed",
        "promotion.outcome-unverified",
    ]
    assert records[0]["frame_ids"] == ["overview-desktop"]
    assert records[1]["frame_ids"] == ["professional-editor-mobile"]
    assert [len(item["contrary"]) for item in records] == [7, 6]
    for record in records:
        assert (record["affected"], record["eligible"]) == (1, 8)
        for anchor in [*record["anchors"], *record["contrary"]]:
            assert anchor["event_index"] > 0
            assert (c.root / anchor["event_ref"]).is_file()
            assert (c.root / anchor["screenshot_ref"]).is_file()
            assert (c.root / anchor["video_ref"]).is_file()
    assert all(
        (output / path).resolve().is_file()
        for row in report.findings
        for path in row.evidence
    )


def test_incomplete_coverage_withholds_aggregate_and_holdout_cannot_mix(tested):
    c, panel, evidence, output = tested
    evidence.pop(panel[0].id)
    report, _ = workspace_research.synthesize(c, panel, evidence, output)
    assert not report.scores.overall.coverage_complete
    assert report.scores.overall.aggregate is None
    assert report.scores.overall.meets_targets is None
    illicit = [panel[0].model_copy(update={"cohort": "holdout"}), *panel[1:]]
    with pytest.raises(ConflictError, match="locked development roster"):
        workspace_research.synthesize(c, illicit, evidence, output)


def test_interrupted_artifacts_are_visible_but_do_not_count(tested):
    c, panel, evidence, output = tested
    assignment = panel[0]
    source = research.BrowserReceipt.model_validate(
        evidence[assignment.id][0]["receipt"]
    )
    bound = source.binding.model_copy(update={"session": "interrupted-attempt"})
    receipt = {
        "binding": bound.model_dump(),
        "outcome": "interrupted",
        "actions": 0,
        "events": [],
        "capture": source.capture
        | {
            "session": bound.session,
            "context": "interrupted-context",
            "outcome": "interrupted",
            "impression_at": None,
        },
        "interview": None,
    }
    directory = research.attempt_directory(output, bound)
    artifacts = {
        "binding": "binding.json",
        "events": "events.json",
        "capture": "capture.json",
        "interview": "interview.json",
        "initial": "initial.png",
        "trace": "trace.zip",
        "video": "video.webm",
        "participant_inputs": "participant-inputs.json",
    }
    for key in ("binding", "events", "capture", "interview"):
        _save(directory / artifacts[key], receipt[key])
    _save(directory / artifacts["participant_inputs"], [])
    device = c.config.devices[assignment.device]
    _png(directory / "initial.png", device.width, device.height)
    _trace(directory / "trace.zip")
    (directory / "video.webm").write_bytes(b"\x1a\x45\xdf\xa3video")
    receipt["artifact_paths"] = artifacts
    _save(directory / "result.json", receipt)
    attempt, sealed = research.validate_attempt(
        assignment,
        receipt,
        bound,
        output,
        c.config,
        sealed=False,
        capture_interrupted=True,
    )
    assert not attempt.counted
    assert attempt.first_impression is None
    assert set(sealed) == {"result.json", *artifacts.values()}
    evidence[assignment.id] = [
        {"receipt": receipt, "evidence": sealed},
        _evidence(assignment, 1, output.parent, c.config, attempt=2),
    ]
    report, _ = workspace_research.synthesize(c, panel, evidence, output)
    assert report.scores.overall.aggregate == 81.25
    assert report.scores.overall.counted_assignments == 8
    assert len(report.attempts) == 9
    assert report.attempts[0].artifacts["initial"].endswith("initial.png")
    (directory / "video.webm").write_bytes(b"\x1a\x45\xdf\xa3modified")
    with pytest.raises(ValueError, match="missing or changed browser evidence"):
        workspace_research.synthesize(c, panel, evidence, output)
