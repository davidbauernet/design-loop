"""Offline synthesis with recorded SDK-shaped answers and operator receipts."""

import json
import sqlite3
from copy import deepcopy

import pytest
from test_research import _evidence, _save
from test_workspace_research import tested  # noqa: F401

from design_loop import (
    research,
    workspace_panel,
    workspace_report,
    workspace_research,
)
from design_loop import workspace_semantic as semantic
from design_loop.storage import ConflictError, IntegrityError


@pytest.fixture
def model_study(tested, monkeypatch):  # noqa: F811
    c, panel, _, output = tested
    config = c.config.model_copy(update={"agent_adapter": "sdk"})
    evidence = {a.id: [_evidence(a, 1, output.parent, config)] for a in panel}
    # A successful participant visited an unrelated screen twice.
    item = evidence[panel[0].id][0]
    raw = item["receipt"]
    for event in raw["events"][:2]:
        event["screen"] = "account.preferences"
    folder = research.attempt_directory(
        output, research.SessionBinding.model_validate(raw["binding"])
    )
    _save(folder / raw["artifact_paths"]["events"], raw["events"])
    _save(folder / "result.json", raw)
    item["evidence"] = research.evidence_digests(folder, list(item["evidence"]))
    c.pid = "project"
    c.panel = lambda it, holdout=False: panel
    c.run = {"phase": "SYNTHESIZING", "status": "RUNNING"}
    c.db = sqlite3.connect(":memory:")
    c.db.row_factory = sqlite3.Row
    c.db.executescript("""
        CREATE TABLE assignments(id, iteration, cohort);
        CREATE TABLE sessions(assignment, result, counted);
        CREATE TABLE documents(id, iteration, run, kind, body);
        INSERT INTO documents VALUES ('plan','iteration','test','panel_dispatch','{}');
    """)
    for a in panel:
        c.db.execute(
            "INSERT INTO assignments VALUES (?,'iteration',?)", (a.id, a.cohort)
        )
        c.db.execute("INSERT INTO sessions VALUES (?,?,1)", (a.id, a.id))
        c.db.execute(
            "INSERT INTO documents VALUES (?,'iteration','test','attempt',?)",
            (a.id, json.dumps(evidence[a.id][0])),
        )
    c.submissions = {}
    c.accepted = {}
    c.move = lambda **kwargs: {}

    def put(kind, key, body, author, iid):
        assert key not in c.submissions
        c.submissions[key] = {
            "iteration": iid,
            "author": author,
            "rev": 1,
            "body": json.dumps(body),
        }
        c.accepted[body["request_id"]] = deepcopy(body)

    def request_receipt(request, **kwargs):
        data = c.accepted[request]
        if kwargs["inputs"] != {"cmd": "semantic", **data["submission"]}:
            raise ConflictError("different request")
        return {"run_id": c.rid, "revision": data["expected_revision"] + 1}

    c.put = put
    c.ledger.latest_document = lambda rid, kind, key: c.submissions.get(key)
    c.ledger.request_receipt = request_receipt
    c.costs = {
        "provider": "Offline",
        "model": "fixture",
        "calls": 20,
        "spent_microdollars": 5142,
        "reserved_microdollars": 0,
        "run_cap_microdollars": 2000000,
        "panel_cap_microdollars": 1000000,
        "input_rate": "1",
        "output_rate": "2",
        "unknown": 0,
        "prompt_digest": "prompt",
        "protocol_digest": "model-protocol",
    }
    monkeypatch.setattr(
        workspace_panel, "audit", lambda c, validation: c.costs, raising=False
    )
    yield c, panel, evidence, output
    c.db.close()


def _submission(packet, reviewer):
    return {
        "target": packet["target"],
        "reviewer": reviewer,
        "decisions": [
            {
                "id": answer["id"],
                "offering": True,
                "audience": answer["impression"]["audience"] != "Small business owners",
                "cues": list(packet["rubric"]["essential_cues"])
                if answer["impression"]["noticed"]
                else [],
                "rationale": "<judgment> on audience and cues",
                "ambiguous": False,
            }
            for answer in packet["answers"]
        ],
    }


def test_blind_packets_are_exhaustive_independent_and_fenced(model_study):
    c, panel, evidence, output = model_study
    packet = semantic.packet(c)
    assert packet == semantic.packet(c)
    assert semantic.status(c) == {"pending": 8, "completed": 0, "stage": "initial"}
    assert set(packet) == {"target", "stage", "answers", "rubric"}
    public = json.dumps(packet)
    for private in (
        panel[0].id,
        panel[0].profile_id,
        "iteration",
        "verified",
        "thresholds",
        "build-1",
        "interview",
        "holdout",
    ):
        assert private not in public
    first = _submission(packet, "Morgan")
    first["decisions"][next(i for i, d in enumerate(first["decisions"]) if d["cues"])][
        "ambiguous"
    ] = True
    for bad in (
        {"target": "0" * 64},
        {"decisions": first["decisions"][:-1]},
        {"decisions": [first["decisions"][0]] * 8},
        {
            "decisions": [
                first["decisions"][0] | {"cues": ["invented"]},
                *first["decisions"][1:],
            ]
        },
    ):
        with pytest.raises(ConflictError):
            semantic.submit(c, first | bad, "bad", 1)
    semantic.submit(c, first, "request-1", 1)
    assert semantic.pending(c)
    assert semantic.status(c) == {"pending": 2, "completed": 8, "stage": "second"}
    with pytest.raises(ConflictError, match="complete blinded"):
        workspace_research.synthesize(c, panel, evidence, output)
    second = semantic.packet(c)
    assert second["target"] != packet["target"]
    assert "Morgan" not in json.dumps(second) and "judgment" not in json.dumps(second)
    with pytest.raises(ConflictError, match="stale"):
        semantic.submit(c, first, "bad", 2)
    with pytest.raises(ConflictError, match="independent"):
        semantic.submit(c, _submission(second, "MORGAN"), "bad", 2)
    unresolved = _submission(second, "Alex")
    unresolved["decisions"][0]["ambiguous"] = True
    with pytest.raises(ConflictError, match="resolve"):
        semantic.submit(c, unresolved, "bad", 2)
    semantic.submit(c, _submission(second, "Alex"), "request-2", 2)
    assert not semantic.pending(c)
    with pytest.raises(ConflictError):
        semantic.packet(c)
    assert semantic.status(c) == {"pending": 0, "completed": 10, "stage": "complete"}
    saved = c.submissions["iteration:iteration:initial"]
    saved["body"] = saved["body"].replace("Morgan", "Taylor")
    with pytest.raises(IntegrityError, match="operator request"):
        workspace_research.synthesize(c, panel, evidence, output)


def test_model_report_recomputes_scores_findings_and_costs(model_study):
    c, panel, evidence, output = model_study
    first = _submission(semantic.packet(c), "Morgan")
    for decision in first["decisions"]:
        decision["audience"] = True
    semantic.submit(c, first, "request-1", 1)
    semantic.submit(c, _submission(semantic.packet(c), "Alex"), "request-2", 2)
    report, findings = workspace_research.synthesize(c, panel, evidence, output)
    assert (report, findings) == workspace_research.synthesize(
        c, panel, evidence, output
    )
    assert report.inference == c.costs
    assert report.participant_adapter == "sdk"
    assert report.scores.overall.aggregate == 81.25
    assert report.scores.overall.metrics["comprehension"].score == 87.5
    assert report.scores.recurring.impressions == 6
    assert report.scores.fresh.impressions == 2
    assert report.scores.holdout is None
    assert not report.qualifies
    indexed = {f["id"]: f for f in findings}
    assert "promotion.continuation" in indexed
    detour = indexed["promotion.detour-account.preferences"]
    assert (detour["affected"], detour["eligible"]) == (1, 8)
    assert len(detour["contrary"]) == 7
    assert detour["anchors"][0]["event_index"] == 1
    assert indexed["promotion.comprehension"]["anchors"][0]["event_index"] == 0
    assert indexed["promotion.clarity"]["affected"] == 2
    view = output.parent / "boards" / "study"
    workspace_report.render(
        view,
        report=report,
        findings=findings,
        threads=[],
        dispositions=[],
        canvas=c.read("canvas", c.iid),
        qa=c.root / c.read("release", c.iid)["qa_path"],
        sessions=output.parent / "sessions",
    )
    page = (view / "index.html").read_text()
    for label in (
        "$0.005142",
        "1 · Morgan",
        "2 · Alex",
        "Model simulation",
        "&lt;judgment&gt;",
        "Recurring",
        "Fresh",
        "Contrary evidence",
    ):
        assert label in page
    assert "scripted" not in page.lower()
    assert "<judgment>" not in page
    c.costs["protocol_digest"] = "other"
    assert (
        workspace_research.synthesize(c, panel, evidence, output)[0].protocol
        != report.protocol
    )


def test_unattempted_assignments_withhold_verdict_without_fake_reviews(model_study):
    c, panel, _, output = model_study
    c.db.execute("DELETE FROM sessions")
    assert not semantic.pending(c)
    report, findings = workspace_research.synthesize(
        c, panel, {a.id: [] for a in panel}, output
    )
    score = report.scores.overall
    assert score.expected_assignments == 8 and not score.counted_assignments
    assert score.aggregate is None and score.meets_targets is None
    assert not report.qualifies and not findings and not report.strengths


def test_default_personal_tab_is_not_a_detour_or_evidence_of_a_later_visit(model_study):
    c, panel, evidence, output = model_study
    semantic.submit(c, _submission(semantic.packet(c), "Morgan"), "request-1", 1)
    semantic.submit(c, _submission(semantic.packet(c), "Alex"), "request-2", 2)

    def route(screens):
        item = evidence[panel[0].id][0]
        raw = item["receipt"]
        for event, screen in zip(raw["events"], screens, strict=True):
            event["screen"] = screen
        folder = research.attempt_directory(
            output, research.SessionBinding.model_validate(raw["binding"])
        )
        _save(folder / raw["artifact_paths"]["events"], raw["events"])
        _save(folder / "result.json", raw)
        item["evidence"] = research.evidence_digests(folder, list(item["evidence"]))
        _, findings = workspace_research.synthesize(c, panel, evidence, output)
        return [f for f in findings if ".detour-" in f["id"]]

    overview, personal = "account.overview", "account.personal.editor"
    professional = research.PILOT_EDITOR_SCREEN
    assert route([overview, personal, *([professional] * 5)]) == []
    assert route([overview, personal, personal, *([professional] * 4)]) == []
    (detour,) = route(
        [
            overview,
            personal,
            professional,
            personal,
            personal,
            professional,
            professional,
        ]
    )
    assert detour["id"] == "promotion.detour-account.personal.editor"
    assert detour["affected"] == 1
    assert detour["anchors"][0]["event_index"] == 4
