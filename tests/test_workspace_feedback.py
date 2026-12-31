"""Reviewing a tested build must preserve its evidence and approval boundaries."""

import json
from copy import deepcopy

import pytest

from design_loop import workspace_feedback as feedback
from design_loop.storage import ConflictError


class Review:
    iid = "iteration"

    def __init__(self):
        self.bodies = {
            "board": {"index": "boards/1/index.html"},
            "feedback": {"threads": [], "dispositions": [], "briefs": []},
            "release": {"commit": "tested", "bundle_path": "build/dist"},
            "canvas": {
                "frames": [{"id": "overview-mobile", "width": 390, "height": 844}]
            },
            "references": {
                "overview-mobile": {"path": "reference/v1/mobile-overview.png"}
            },
            "element_map": {
                "overview-mobile": {
                    "edit-profile": {"x": 250, "y": 180, "width": 130, "height": 46}
                }
            },
            "findings": [
                {
                    "id": "f1",
                    "frame_ids": ["overview-mobile"],
                    "affected": 1,
                    "observation": "Did not reach the editor",
                    "acceptance_check": "Find the editor",
                    "recommendation": "Clarify the next step",
                    "private": "never include this field in a brief",
                }
            ],
        }
        self.revision = 0

    def doc(self, kind):
        assert kind == "feedback"
        return {"id": str(self.revision)}

    def read(self, kind, key):
        if kind == "reference":
            assert key == "overview-mobile"
            return {"path": "reference/v1/mobile-overview.png", "sha256": "1" * 64}
        assert key == self.iid
        return deepcopy(self.bodies[kind])

    def put(self, kind, key, value, author):
        assert (kind, key, author) == ("feedback", self.iid, "human")
        self.bodies[kind] = value
        self.revision += 1

    def command(self, action, **kwargs):
        return feedback.apply(
            self,
            {
                "target": str(self.revision),
                "command": {"thread_id": "t1", "action": action, **kwargs},
            },
        )

    @property
    def state(self):
        return self.bodies["feedback"]


@pytest.fixture
def source():
    return {
        "version": 1,
        "threads": [
            {
                "id": "t1",
                "frame": "overview-mobile",
                "x": 278,
                "y": 204,
                "node": {"path": "unsafe-dom-hint", "name": "fake"},
                "resolved": False,
                "createdAt": 1,
                "messages": [
                    {
                        "id": "m1",
                        "author": {"kind": "agent", "name": "human"},
                        "at": 1,
                        "text": "What happens here?",
                    }
                ],
            }
        ],
    }


def ingest(c, source, finding="f1"):
    feedback.apply(
        c, {"target": str(c.revision), "comments": source, "finding": finding}
    )


def test_comment_lifecycle_preserves_actor_anchor_and_distinct_counts(source):
    c = Review()
    ingest(c, source)
    ingest(c, source)
    assert c.revision == 1
    t = c.state["threads"][0]
    assert t["target_ref"] == "tested" and t["point"] == [278, 204]
    assert t["element"] == "edit-profile" and t["finding_ref"] == "f1"
    assert t["messages"][0]["origin"] == "truecanvas"
    assert t["messages"][0]["kind"] == "agent"
    c.command("reply", text="Please clarify the label.")
    t = source["threads"][0]
    t.update(resolved=True, resolvedAt=5, resolvedBy={"kind": "user", "name": "Vera"})
    ingest(c, source)
    assert c.state["threads"][0]["status"] == "resolved"
    with pytest.raises(ConflictError):
        feedback._preview(c, c.state, ["t1"])
    c.command("reopen")
    ingest(c, source)
    current = c.state["threads"][0]
    assert [item["status"] for item in current["history"]] == [
        "open",
        "resolved",
        "open",
    ]
    assert current["history"][1]["author"] == "Vera"
    assert len(current["messages"]) == 2
    assert c.bodies["findings"][0]["affected"] == 1
    assert c.state["briefs"] == [] and c.state["dispositions"] == []


def test_preview_is_redacted_read_only_and_revision_fenced(source):
    c = Review()
    ingest(c, source)
    preview = feedback._preview(c, c.state, ["t1"])
    assert "private" not in json.dumps(preview)
    assert (
        preview["brief"]["threads"][0]["image"] == "build/reference/mobile-overview.png"
    )
    assert c.revision == 1
    c.command("reply", text="An update")
    with pytest.raises(ConflictError, match="stale"):
        feedback.apply(c, {"target": "1", "command": preview["submit"]})
    with pytest.raises(ConflictError, match="changed"):
        feedback.apply(c, {"target": "2", "command": preview["submit"]})
    with pytest.raises(ConflictError):
        c.command(
            "disposition", brief_id="absent", response="reject", rationale="Unsupported"
        )
    with pytest.raises(ValueError):
        c.command("resolve", approved=True)
    assert c.revision == 2


@pytest.mark.parametrize(
    "changes", [{"x": 390}, {"y": 844}, {"y": -1}, {"x": True}, {"x": float("nan")}]
)
def test_invalid_frame_coordinates(source, changes):
    source["threads"][0].update(changes)
    with pytest.raises(ValueError):
        ingest(Review(), source)


def test_orphan_requires_explicit_reattachment(source):
    c = Review()
    source["threads"][0]["frame"] = "deleted"
    ingest(c, source, None)
    assert c.state["threads"][0]["frame_id"] is None
    assert c.state["threads"][0]["status"] == "orphaned"
    with pytest.raises(ConflictError):
        c.command("resolve")
    c.command("reattach", frame_id="overview-mobile", x=275, y=187, finding_ref="f1")
    assert c.state["threads"][0]["source"]["frame"] == "deleted"
    assert c.state["threads"][0]["status"] == "open"
    assert c.state["threads"][0]["element"] == "edit-profile"


def test_comment_file_is_bound_to_the_generated_page_and_message_ids(tmp_path, source):
    path = tmp_path / "Other.comments.json"
    path.write_text(json.dumps(source))
    with pytest.raises(ValueError):
        feedback.load(path, "0", "f1")
    path = path.rename(tmp_path / "Penny.comments.json")
    c = Review()
    feedback.apply(c, feedback.load(path, "0", "f1"))
    source["threads"][0]["messages"][0]["text"] = "Different"
    with pytest.raises(ConflictError):
        ingest(c, source)
    source["threads"][0]["x"] = 1
    with pytest.raises(ConflictError, match="anchor"):
        ingest(c, source)
