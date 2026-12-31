"""Check portable run summaries without dispatching additional studies."""

import json
import re
import sqlite3
from pathlib import Path
from types import SimpleNamespace

from test_storage import start as start_ledger
from test_workspace import PROFILE, command, start

from design_loop import workspace, workspace_index
from design_loop.adapters.penny_workspace import EDIT_PROFILE_CANVAS
from design_loop.storage import Ledger


def test_index_preserves_unanswered_question_and_rebuilds_offline(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("DESIGN_LOOP_PROJECTS", str(tmp_path))
    command("init", "--project", "penny", "--brief", PROFILE / "brief.yaml")
    state, _ = start()
    rid = state["run_id"]
    view, code = command("index", rid)
    assert code == 0 and view["revision"] == state["revision"]
    html = Path(view["path"]).read_text()
    assert state["pending"][0]["question"] in html
    assert "answer" in html and "No winner recorded" in html
    assert "Uncapped" in html and str(tmp_path) not in html
    with Ledger(tmp_path / "penny") as ledger:
        c = workspace.Workspace(ledger, rid, ledger.project_for_run(rid))
        assert c.status()["revision"] == state["revision"]
        changes = c.db.total_changes
        assert workspace_index.publish(c) == view
        assert c.db.total_changes == changes
        ledger.backup(tmp_path / "backup")
    with Ledger.restore(tmp_path / "backup", tmp_path / "restored") as ledger:
        restored = workspace_index.publish(
            workspace.Workspace(ledger, rid, ledger.project_for_run(rid))
        )
        assert restored["index"] == view["index"]
        assert Path(restored["path"]).read_text() == html


def test_costs_count_reserved_and_unknown_exactly_once():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE jobs(id,run);
        CREATE TABLE charges(job,status,reserved,actual);
        INSERT INTO jobs VALUES (1,'test'),(2,'other');
        INSERT INTO charges VALUES (1,'settled',100,50),(1,'released',80,NULL),
            (1,'reserved',121,NULL),(1,'unknown',201,NULL),(2,'settled',80,80);""")
    limits = SimpleNamespace(cost_limit_usd=1)
    c = SimpleNamespace(db=db, rid="test", config=SimpleNamespace(limits=limits))
    assert workspace_index.costs(c) == {
        "unit": "microdollars",
        "settled": 50,
        "reserved": 121,
        "unknown": 201,
        "limit": 1_000_000,
        "remaining": 999_628,
    }
    limits.cost_limit_usd = None
    assert workspace_index.costs(c)["remaining"] is None
    db.close()


def test_three_round_index_browses_84_stills_without_loading_a_single_image(tmp_path):
    canvas = json.loads(Path(EDIT_PROFILE_CANVAS).read_text())
    with Ledger(tmp_path / "penny") as ledger:
        # Only review HTML is indexed. Source files and previews stay out of the page.
        _, rid, _ = start_ledger(ledger)
        values = {"canvas": canvas}
        c = SimpleNamespace(
            rid=rid,
            db=ledger.conn,
            ledger=ledger,
            config=SimpleNamespace(branch="main", mode="supervised"),
            read=lambda k, i, default=None: values.get(k, default),
        )
        views = workspace_index.Views(c)
        pages = []
        for number in range(1, 4):
            name = f"round-{number}/board.html"
            values["board"] = {"index": name}
            ledger.artifacts.write(ledger.conn, rid, "review", name, "sealed")
            pages.append(
                views.round(
                    {
                        "id": str(number),
                        "number": number,
                        "state": "working",
                        "base_commit": "123",
                    }
                )
            )
        page = "".join(pages)
        assert len(set(re.findall(r'href="([^"]+#frame-[^"]+)"', page))) == 84
        assert all(
            s not in page for s in ("<iframe", "<img", "<script", "<video", "<object")
        )
        assert "unavailable" in views.evidence("https://other/packet.html", "Missing")


def test_direction_rejections_and_adaptations_survive_newer_decisions(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("DESIGN_LOOP_PROJECTS", str(tmp_path))
    command("init", "--project", "penny", "--brief", PROFILE / "brief.yaml")
    state, _ = start()
    rid = state["run_id"]
    with Ledger(tmp_path / "penny") as ledger:
        c = workspace.Workspace(ledger, rid, ledger.project_for_run(rid))
        for path in ("directions.html", "board.html"):
            ledger.artifacts.write(
                c.db, rid, "review", path, "sealed", iteration_id=c.iid
            )
        target = c.put("directions", c.iid, {"index": "directions.html"})
        for action, reason in [
            ("reject_directions", "Reject <both>"),
            ("request_changes", "Show a new direction"),
        ]:
            c.put(
                "creative_review",
                c.iid,
                {
                    "target": target,
                    "target_revision": 1,
                    "rationale": reason,
                    "action": action,
                    "actor": "human",
                    "at": "today",
                    "rejected": ["labels"],
                },
            )
        c.put(
            "review_plan",
            c.iid,
            {
                "disposition": {
                    "finding_ref": "missed",
                    "response": "adapt",
                    "rationale": "Use new labels",
                }
            },
        )
        trace = workspace_index.Views(c).trace(c.iid, "board.html")
        assert "Reject &lt;both&gt;" in trace and "Show a new direction" in trace
        assert "#finding-missed" in trace and "Use new labels" in trace
        (c.root / "directions.html").write_text("<script>alert()</script>")
        stale = workspace_index.Views(c).trace(c.iid, "board.html")
        assert "directions.html" not in stale and "unavailable" in stale
