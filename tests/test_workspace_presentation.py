"""Persist an operator-authored presentation independently of measured data."""

import json
import subprocess

import pytest
from test_workspace import PROFILE, command, mutation, start

from design_loop import evaluation, workspace, workspace_presentation, workspace_study
from design_loop.adapters import build
from design_loop.storage import ConflictError, Ledger, new_id


@pytest.fixture
def review(tmp_path, monkeypatch):
    monkeypatch.setenv("DESIGN_LOOP_PROJECTS", str(tmp_path))
    command("init", "--project", "penny", "--brief", PROFILE / "brief.yaml")
    state, _ = start()
    rid = state["run_id"]
    with Ledger(tmp_path / "penny") as ledger:
        pid = ledger.project_for_run(rid)
        with ledger.lease(pid) as token:
            c = workspace.Workspace(ledger, rid, pid, token)
            for phase in (
                "IMPLEMENTING",
                "VERIFYING",
                "TESTING",
                "SYNTHESIZING",
                "AWAITING_REVIEW",
            ):
                c.advance(phase, "stage a measured review")
            score = evaluation.Scorecard(
                metrics={"completion": evaluation._metric(3, 4)},
                aggregate=None,
                aggregate_numerator=None,
                aggregate_denominator=None,
                coverage_complete=False,
                expected_assignments=4,
                counted_assignments=3,
                impressions=0,
                missing=["one"],
                meets_targets=None,
            )
            report = evaluation.RoundReport(
                edition=1,
                build_ref="a" * 40,
                protocol="protocol-1",
                kind="iteration",
                scores=evaluation.RoundScores(
                    overall=score, recurring=None, fresh=None, holdout=None
                ),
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
            c.put("release", c.iid, {"commit": report.build_ref, "qa_path": "qa"})
            c.put("study_report", c.iid, report)
            c.put("findings", c.iid, [])
            c.put("feedback", c.iid, {"threads": [], "dispositions": []})
            c.put(
                "resolution",
                c.iid,
                {
                    "decision": "Personal",
                    "rationale": "Choose the first section.",
                    "decided_by": "designer",
                },
            )
            ledger.artifacts.write(
                c.db,
                rid,
                "review",
                "qa/mobile/overview.png",
                b"still",
                iteration_id=c.iid,
            )
            workspace_study.publish(c)
            status = c.status()
    return tmp_path / "penny", status


def save_tour(project, state, request):
    path = project.parent / "tour.json"
    path.write_text(
        json.dumps(
            {
                "title": "Read <only>",
                "order": [
                    "overview-mobile",
                    "note",
                    "metric",
                    "image",
                    "brief",
                    "decision",
                ],
                "cards": [
                    {
                        "id": "note",
                        "kind": "note",
                        "x": -480,
                        "y": 20,
                        "text": "Keep **labels** visible. `Editor` <script>alert()</script>",
                    },
                    *[
                        {"id": kind, "kind": kind, "x": -480, "y": i * 480, "ref": ref}
                        for i, (kind, ref) in enumerate(
                            [
                                ("metric", "completion"),
                                ("image", "overview-mobile"),
                                ("brief", "audience"),
                                ("decision", "CLR-001"),
                            ],
                            1,
                        )
                    ],
                ],
            }
        )
    )
    return mutation(
        state,
        "walkthrough",
        "--file",
        path,
        "--target",
        state["research"]["review_id"],
        "--target-revision",
        state["research"]["review_revision"],
        request=request,
    )[0]


def test_tour_is_replayable_fenced_and_isolated(review, tmp_path):
    project, status = review
    req = new_id()
    saved = save_tour(project, status, req)
    assert saved == save_tour(project, status, req)
    assert saved["research"] == status["research"]
    tour = saved["walkthrough"]
    assert tour["revision"] == 1 and tour["current"]
    page = (project / tour["index"]).read_text()
    assert 'data-steps="6"' in page
    assert 'id="card-note" data-x="-480" data-y="20"' in page
    assert "&lt;script&gt;" in page and "<script>alert()" not in page
    assert "<strong>labels</strong>" in page and "<code>Editor</code>" in page
    assert ">75%</div>" in page and "Choose the first section." in page
    assert "qa/mobile/overview.png" in page
    assert (
        "Keep <strong>labels" not in (project / status["research"]["index"]).read_text()
    )
    with Ledger(project) as ledger:
        rid = status["run_id"]
        pid = ledger.project_for_run(rid)
        with ledger.lease(pid) as token:
            c = workspace.Workspace(ledger, rid, pid, token)
            assert "Keep **labels" not in str(c.read("canvas", c.iid))
            assert c.read("walkthrough", c.iid)["cards"][0]["x"] == -480
            with pytest.raises(ConflictError, match="current review"):
                workspace_presentation.apply(
                    c, {"target": "stale", "target_revision": 1}
                )
        ledger.backup(tmp_path / "backup")
    with Ledger.restore(tmp_path / "backup", tmp_path / "restored") as ledger:
        assert workspace.Workspace(ledger, rid, pid).status()["walkthrough"] == tour
        assert (ledger.root / tour["index"]).read_text() == page


def test_tour_rejects_ambiguous_or_external_evidence(tmp_path):
    path = tmp_path / "tour.json"
    for invalid in [
        {"kind": "image", "ref": "https://example.org/track.png"},
        {"kind": "metric", "ref": "completion", "text": "100%"},
        {"kind": "note", "text": "A", "x": True},
        {"kind": "note", "text": "A", "html": "<b>markup</b>"},
    ]:
        path.write_text(
            json.dumps(
                {
                    "order": ["card"],
                    "cards": [{"id": "card", "x": 0, "y": 0, **invalid}],
                }
            )
        )
        with pytest.raises(ValueError):
            workspace_presentation.load(path, "review", 1)


def test_present_and_restore_viewport_in_chromium(review):
    """Run entirely in memory, without enabling file access or a server."""
    if not (build.BROWSER / "node_modules/playwright").is_dir():
        pytest.skip("requires Playwright")
    project, state = review
    page = project / save_tour(project, state, new_id())["walkthrough"]["index"]
    result = subprocess.run(
        [
            "node",
            "--input-type=module",
            "-e",
            """
        import {browserPath} from './engine.mjs'
        import {chromium} from 'playwright'
        import assert from 'node:assert/strict'
        import fs from 'node:fs'
        if (!browserPath && !fs.existsSync(chromium.executablePath())) process.exit(77)
        const browser=await chromium.launch({executablePath:browserPath})
        try {
          const p=await browser.newPage({viewport:{width:390,height:850}})
          await p.setContent(fs.readFileSync(process.argv[1],"utf8"))
          const state=()=>p.evaluate(()=>[document.querySelector('#world').style.transform,
            document.querySelector('#frame-select').value,document.querySelector('#pin-toggle').ariaPressed])
          await p.selectOption('#frame-select','frame-overview-desktop')
          const before=await state()
          assert.ok(before[0])
          await p.click('#present')
          assert.equal((await state())[1],'frame-overview-mobile')
          await p.click('#frame-next')
          await p.click('#pin-toggle')
          assert.deepEqual((await state()).slice(1),['card-note','false'])
          await p.keyboard.press('ArrowRight')
          assert.equal((await state())[1],'card-metric')
          await p.click('#frame-prev')
          assert.equal((await state())[1],'card-note')
          await p.keyboard.press('Escape')
          assert.deepEqual(await state(),before)
        } finally {await browser.close()}
    """,
            str(page),
        ],
        check=False,
        cwd=build.BROWSER,
        timeout=90,
    )
    if result.returncode == 77:
        pytest.skip("install Chromium with Playwright")
    result.check_returncode()
