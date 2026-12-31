"""Real Penny browser and ledger. The participant transport is network-free."""

import json
from pathlib import Path

import pytest
from test_workspace_panel import (
    Offline,
    begin,
    context,  # noqa: F401
)

from design_loop import workspace_index, workspace_semantic, workspace_study
from design_loop.heartbeat import heartbeat
from design_loop.storage import IntegrityError, new_id
from design_loop.workspace import Workspace


def test_restored_checkpoint_review_and_replay(context):  # noqa: F811
    c = context
    provider = Offline()
    with heartbeat(c):
        c.drive(runtime=begin(c, provider))
        for reviewer, stage in (("Morgan", "initial"), ("Alex", "second")):
            c = Workspace(c.ledger, c.rid, c.pid, c.token)
            state = c.status()
            assert state["phase"] == "SYNTHESIZING"
            assert "semantic" in state["next_actions"] and not state["research"]
            packet = workspace_semantic.packet(c)
            assert packet["stage"] == stage and len(packet["answers"]) == 8
            assert c.iid not in json.dumps(packet)
            decisions = [
                {
                    "id": a["id"],
                    "offering": False,
                    "audience": False,
                    "cues": [],
                    "rationale": "Generic banking omits personal budgets.",
                    "ambiguous": False,
                }
                for a in packet["answers"]
            ]
            payload = {
                "target": packet["target"],
                "reviewer": reviewer,
                "decisions": decisions,
            }
            c.command("semantic", payload, new_id(), state["revision"])
            c.drive()
    assert c.run["phase"] == "AWAITING_REVIEW"
    summary = workspace_study.audit(c)
    assert summary["counted"] == 8 and summary["coverage_complete"]
    assert summary["metrics"]["comprehension"] == summary["metrics"]["completion"] == 0
    assert summary["inference"]["calls"] == 24
    assert "promotion.continuation" in summary["findings"]
    index = workspace_index.publish(c)
    assert index["costs"]["limit"] == 1_000_000
    assert index["costs"]["settled"] == 24 * 140
    for path in (Path(index["path"]), c.root / summary["index"]):
        page = path.read_text()
        assert "scripted" not in page.lower() and "No live model" not in page
        assert "$0.003360" in page
    assert len(provider.views) == 24
    key = f"{c.iid}:iteration:initial"
    replacement = c.read("semantic_review", key)
    replacement["submission"]["reviewer"] = "Alex"
    with c.ledger.transaction():
        c.put("semantic_review", key, replacement, "human")
    with pytest.raises(IntegrityError, match="replaced"):
        workspace_study.audit(c)
