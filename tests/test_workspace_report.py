import json
from pathlib import Path

from design_loop.adapters.penny_workspace import EDIT_PROFILE_CANVAS
from design_loop.evaluation import RoundReport, RoundScores, Scorecard
from design_loop.workspace_report import Evidence, anchor, render


def test_local_evidence_resolves_canonical_report_paths_only(tmp_path):
    qa = tmp_path / "candidates/1/qa/sealed"
    qa.mkdir(parents=True)
    sessions = tmp_path / "research/sessions/assignment/attempt-1"
    sessions.mkdir(parents=True)
    (sessions / "events.json").write_text("[]")
    (qa / "coverage.json").write_text("{}")
    outside = tmp_path / "private.json"
    outside.write_text("{}")
    (qa / "indirect.json").symlink_to(outside)
    output = tmp_path / "research/boards/1"
    evidence = Evidence(output, qa, sessions.parents[1])
    assert evidence.url("../../candidates/1/qa/sealed/coverage.json", "qa") == (
        "../../../candidates/1/qa/sealed/coverage.json"
    )
    assert evidence.url("../sessions/assignment/attempt-1/events.json", "sessions") == (
        "../../sessions/assignment/attempt-1/events.json"
    )
    for ref in (
        "../../private.json",
        str(outside),
        "//remote/path.json",
        "file:///private.json",
        "indirect.json",
        "unrelated/sessions/assignment/attempt-1/events.json",
        "../sessions/expired.webm",
    ):
        assert not evidence.url(ref)


def test_report_keeps_stable_pins_and_escapes_review_text(tmp_path):
    qa = tmp_path / "qa"
    (qa / "desktop").mkdir(parents=True)
    (qa / "desktop/overview.png").write_bytes(b"fixture bytes")
    sessions = tmp_path / "research/sessions"
    sessions.mkdir(parents=True)
    (sessions / "events.json").write_text(
        json.dumps(
            [{"action": "click", "screen": "account.overview", "path": "/account"}]
        )
    )
    artifact = {
        "frame_id": "overview-desktop",
        "point": [720, 450],
        "session_id": "session-123",
        "event_index": 1,
        "event_ref": "../sessions/events.json",
        "video_ref": "https://external.invalid/replay.webm",
    }
    score = Scorecard(
        metrics={},
        aggregate=None,
        aggregate_numerator=None,
        aggregate_denominator=None,
        coverage_complete=False,
        expected_assignments=0,
        counted_assignments=0,
        impressions=0,
        missing=[],
        meets_targets=None,
    )
    report = RoundReport(
        edition=1,
        build_ref="build-1",
        protocol="protocol-1",
        kind="iteration",
        scores=RoundScores(overall=score, recurring=None, fresh=None, holdout=None),
        gates=None,
        gate_passed=False,
        accessibility=[],
        assignments=[],
        attempts=[],
        findings=[],
        strengths=[],
        dispositions=[],
        exclusions=[],
        limitations=[],
        comparisons={},
        qualifies=False,
    )
    findings = [
        {
            "id": "edit-profile.destination-missed",
            "severity": "high",
            "observation": "Participant stopped on the overview.",
            "frame_ids": ["overview-desktop"],
            "anchors": [artifact],
            "contrary": [artifact],
        }
    ]
    threads = [
        {
            "thread_id": "thread-1",
            "finding_ref": findings[0]["id"],
            "frame_id": "overview-desktop",
            "status": "open",
            "messages": [
                {"author": "<b>Reviewer</b>", "text": "<script>not markup</script>"}
            ],
        }
    ]
    output = tmp_path / "research/boards/1"
    canvas = json.loads(Path(EDIT_PROFILE_CANVAS).read_text())
    render(
        output,
        report=report,
        findings=findings,
        threads=threads,
        dispositions=[],
        canvas=canvas,
        qa=qa,
        sessions=sessions,
    )
    page = (output / "index.html").read_text()
    assert page.count('class="artboard"') == 28
    assert f'id="{anchor("finding", findings[0]["id"])}"' in page
    assert 'id="thread-thread-1"' in page
    assert 'id="frame-overview-desktop"' in page
    assert 'style="left:50.00000%;top:50.00000%"' in page
    assert "Recorded action 1" in page
    assert "<summary>Contrary evidence · 1</summary>" in page
    assert "Action 1 · Account overview · Desktop · Session session-" in page
    assert "&lt;script&gt;not markup&lt;/script&gt;" in page
    assert "https://external.invalid" not in page
