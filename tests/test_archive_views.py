"""Playback is isolated from live source, scoring, Git and historical Node code."""

import json
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

import pytest

from design_loop import archive_views as views
from design_loop.adapters import build, penny_workspace, workspace_build
from design_loop.evaluation import RoundReport, RoundScores, Scorecard
from design_loop.storage import IntegrityError, Ledger


@pytest.fixture
def scene(tmp_path):
    canvas = json.loads(Path(penny_workspace.EDIT_PROFILE_CANVAS).read_text())
    score = Scorecard(
        metrics={},
        aggregate=75,
        aggregate_numerator=75,
        aggregate_denominator=1,
        coverage_complete=True,
        expected_assignments=1,
        counted_assignments=1,
        impressions=1,
        missing=[],
        meets_targets=False,
    )
    report = RoundReport(
        edition=1,
        build_ref="first",
        protocol="fixed",
        kind="iteration",
        scores=RoundScores(overall=score, recurring=None, fresh=None, holdout=None),
        gates=None,
        gate_passed=True,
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
    with Ledger(tmp_path) as ledger:
        yield (
            ledger,
            {
                "iteration": "first",
                "branch": "main",
                "number": 1,
                "edition": 1,
                "qa_path": "qa",
                "board_path": "review.html",
                "bundle_path": "build/dist",
                "build_digest": "a" * 64,
                "canvas": canvas,
                "inventory": {},
                "feedback": {},
                "report": report.model_dump(mode="json"),
                "decision": {"action": "continue", "rationale": "Test <script> labels"},
                "browser_digests": {
                    name: sha256((build.BROWSER / name).read_bytes()).hexdigest()
                    for name in views._BROWSER
                },
            },
        )


def test_gallery_excludes_changed_stills_and_preserves_verified_files(
    scene, monkeypatch
):
    ledger, archive = scene
    for ref in ("qa/desktop/overview.png", "qa/mobile/overview.png", "review.html"):
        path = ledger.root / ref
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(b"verified")
        archive["inventory"][ref] = sha256(path.read_bytes()).hexdigest()
    (ledger.root / "qa/mobile/overview.png").write_bytes(b"tampered")

    def missing(*_args):
        raise IntegrityError("Missing bundle")

    monkeypatch.setattr(views, "load", missing)
    result = views.show(ledger, archive)
    assert not result["playable"]
    assert "qa/mobile/overview.png" in result["unavailable"]
    page = Path(result["index"]).read_text()
    assert 'data-tested="../qa/desktop/overview.png"' in page
    assert 'data-tested="../qa/mobile/overview.png"' not in page
    assert 'href="../review.html"' in page
    assert "Playback unavailable" in page
    assert page.count('loading="lazy"') == 28
    assert "Test &lt;script&gt;" in page and "<iframe" not in page
    with pytest.raises(IntegrityError, match="Missing bundle"):
        views.show(ledger, archive, interactive=True)


def test_compare_matches_semantics_and_withholds_invalid_deltas(scene):
    ledger, first = scene
    second = deepcopy(first)
    second.update(number=2, iteration="second")
    second["report"]["scores"]["overall"].update(aggregate=90, aggregate_numerator=90)
    second["canvas"]["frames"][0].update(id="renamed", x=-555, title="Renamed")
    first["canvas"]["frames"].pop()
    second["canvas"]["frames"].pop(1)
    result = views.compare(ledger, first, second)
    assert result["matched"] == 26 and result["added"] == result["removed"] == 1
    assert result["pairs"][0]["right"] == "renamed"
    assert result["comparable"] and result["changes"]["overall"] == 15
    second["report"]["protocol"] = "different"
    result = views.compare(ledger, first, second)
    assert not result["comparable"] and result["changes"]["overall"] is None
    assert "Incomparable" in Path(result["index"]).read_text()


def test_play_rejects_unknown_frames_and_changed_runtime_before_launch(scene):
    ledger, archive = scene
    with pytest.raises(ValueError, match="Unknown archived frame"):
        views.play(ledger, archive, "../../main")
    archive["browser_digests"]["runtime.mjs"] = "b" * 64
    with pytest.raises(IntegrityError, match="runtime.mjs"):
        views.play(ledger, archive, "overview-desktop")


def test_play_uses_tested_bundle_and_resets_fixture_after_save(scene, monkeypatch):
    ledger, archive = scene
    root = ledger.root
    candidate = workspace_build.build_candidate(
        root,
        root / "build",
        base_commit=penny_workspace.pin(root, expanded=True),
        design_ref="design",
        spec_ref="spec",
        design_digest="c" * 64,
        interaction_spec={"interactions": ["penny-closed-clarification"]},
    )
    archive["build_digest"] = candidate["build_digest"]
    archive["inventory"] = {
        "build/" + name: digest
        for name, digest in build.checksums(root / "build").items()
    }
    monkeypatch.setattr(build, "TEMPLATE", root / "missing")
    saved = views.play(ledger, archive, "save-success-mobile")
    assert saved["diagnostics"]["saves"] == 1
    reset = views.play(ledger, archive, "professional-editor-mobile")
    assert reset["diagnostics"]["saves"] == reset["diagnostics"]["denied"] == 0
    assert reset["origin"] != saved["origin"]
    assert reset["fixture_digest"] == candidate["fixture_digest"]
    assert reset["route"] == "/account/professional?edit=1"
    assert not ledger.conn.execute("SELECT * FROM sessions").fetchall()
    (root / "build/dist/index.html").write_text("corrupt")
    with pytest.raises(IntegrityError, match="Corrupt archive"):
        views.play(ledger, archive, "professional-editor-mobile")


def test_metric_only_retest_in_frozen_gallery_comparison_and_index(scene, monkeypatch):
    from types import SimpleNamespace

    from design_loop import workspace_archive, workspace_index

    ledger, first = scene
    second = deepcopy(first)
    second.update(number=2, iteration="second")
    second["retest"] = {
        "metric": "trust",
        "disposition": {"finding_ref": None},
        "change": "overview",
        "baseline": {"earned": 8, "possible": 32},
        "observed": {"earned": 32, "possible": 32},
    }
    monkeypatch.setattr(views, "load", lambda *_: second)
    monkeypatch.setattr(workspace_archive, "load", lambda *_, **kwargs: second)
    for view in (views.show(ledger, second), views.compare(ledger, first, second)):
        html = Path(view["index"]).read_text()
        assert "Trust retest</b><br>8/32 → 32/32" in html
        assert "None" not in html
    index = workspace_index.Views(
        SimpleNamespace(ledger=ledger, root=ledger.root), modeled=True
    )
    index.scenes["first"] = first
    row = {"id": "second", "number": 2, "state": "frozen", "parent": "first"}
    links = index.archive(row)
    assert "Frozen build" in links and "Compare with parent" in links
    del second["retest"]["metric"]
    second["retest"]["disposition"]["finding_ref"] = "promotion.<missed>"
    assert (
        "Discovery retest</b> · promotion.&lt;missed&gt;"
        in views._Evidence(ledger, second).card()
    )
