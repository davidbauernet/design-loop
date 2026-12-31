"""Penny director review uses sealed previews and single-use approvals."""

from hashlib import sha256

import pytest
from test_workspace import PROFILE, command, start
from test_workspace_revision import _compile

from design_loop import workspace, workspace_history
from design_loop import workspace_directions as directions
from design_loop.adapters import build, workspace_build
from design_loop.adapters import penny_workspace as penny
from design_loop.storage import ConflictError, IntegrityError, Ledger


@pytest.fixture
def director(tmp_path, monkeypatch):
    monkeypatch.setenv("DESIGN_LOOP_PROJECTS", str(tmp_path))
    command("init", "--project", "penny", "--brief", PROFILE / "brief.yaml")
    state, _ = start("--mode", "creative_director")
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
                c.advance(phase, "stage a discovery finding")
            commit = "b" * 40
            c.put("release", c.iid, {"commit": commit})
            findings = c.put(
                "findings",
                c.iid,
                [
                    {
                        "id": "promotion.destination-missed",
                        "build_ref": commit,
                        "observation": "The editor was missed.",
                        "affected": 2,
                        "eligible": 8,
                        "acceptance_check": "Compare unassisted editor visits.",
                    }
                ],
            )
            feedback = c.put("feedback", c.iid, {"threads": []})
            c.put(
                "board",
                c.iid,
                {
                    "feedback": feedback,
                    "build_ref": commit,
                    "findings_ref": findings,
                    "index": f"runs/{rid}/{c.iid}/boards/initial/index.html",
                },
            )
            yield c


def _review(c, packet, action, direction=None, reason="Compare <more> states"):
    return directions.decide(
        c,
        {
            "action": action,
            "target": packet["target"],
            "target_revision": packet["revision"],
            "direction": direction,
            "reason": reason,
        },
    )


def test_revisions_preserve_rejected_work_and_bind_the_selected_child(director):
    c = director
    repo = c.root / "repository"
    refs = build._git(repo, "show-ref")
    directions.ensure(c)
    first = directions.summary(c)
    assert set(first["options"]) == {"overview", "labels"}
    assert first["base_commit"] == c.read("release", c.iid)["commit"]
    for key, option in first["options"].items():
        assert option["finding_refs"] == ["promotion.destination-missed"]
        assert option["protected_impact"] == []
        for path in option["preview_refs"]:
            assert f"/{key}/" in path
            assert (c.root / path).read_bytes().startswith(b"\x89PNG")
    directions.ensure(c)
    assert directions.summary(c) == first
    with pytest.raises(ConflictError, match="presented"):
        _review(c, first, "choose_direction", "not-reviewed")
    assert (
        _review(c, first, "reject_directions", reason="Keep the current style") is None
    )
    assert c.read("creative_review", c.iid)["rationale"] == "Keep the current style"
    directions.ensure(c)
    assert directions.summary(c)["status"] == "rejected"
    with pytest.raises(ConflictError, match="no longer open"):
        _review(c, first, "choose_direction", "labels")
    assert _review(c, first, "request_changes") is None
    directions.ensure(c)
    revised = directions.summary(c)
    assert revised["status"] == "open"
    assert revised["revision"] == first["revision"] + 1
    assert set(revised["frames"]) > set(first["frames"])
    assert set(first["digests"]).isdisjoint(revised["digests"])
    assert "Compare &lt;more&gt; states" in (c.root / revised["index"]).read_text()
    with pytest.raises(ConflictError, match="revision"):
        _review(c, first, "choose_direction", "labels")
    with pytest.raises(ConflictError, match="revision"):
        _review(
            c, {**revised, "revision": first["revision"]}, "choose_direction", "labels"
        )
    plan = _review(c, revised, "choose_direction", "overview", "Prefer existing labels")
    assert plan["change"] == "overview"
    assert plan["disposition"]["finding_ref"] == "promotion.destination-missed"
    assert plan["directions"]["digests"] == revised["digests"]
    assert c.read("creative_review", c.iid)["rejected"] == ["labels"]
    with pytest.raises(ConflictError, match="no longer open"):
        _review(c, revised, "choose_direction", "labels")
    c.put("decision", c.iid, c.read("creative_review", c.iid), "human")
    c.put("review_plan", c.iid, plan)
    directions.verify(c, c.iid)
    assert build._git(repo, "show-ref") == refs
    assert c.run["phase"] == "AWAITING_REVIEW"
    c.put("review_plan", c.iid, {**plan, "change": "labels"})
    with pytest.raises(IntegrityError, match="approved direction"):
        directions.verify(c, c.iid)
    (c.root / first["index"]).write_text("old proposal drift")
    with pytest.raises(IntegrityError, match="artifact changed"):
        directions.verify(c, c.iid)


def test_safety_and_freshness_are_rechecked_before_approval(director, monkeypatch):
    c = director
    with monkeypatch.context() as patch:
        patch.setattr(workspace_history, "protected", lambda _: ["section-labels"])
        directions.ensure(c)
        assert directions.summary(c) is None
    directions.ensure(c)
    packet = directions.summary(c)
    with pytest.raises(ConflictError, match="operator decision"):
        directions.decide(
            c,
            {
                "actor": "controller",
                "action": "choose_direction",
                "direction": "labels",
            },
        )
    path = c.root / packet["options"]["labels"]["preview_refs"][0]
    data = path.read_bytes()
    path.write_bytes(b"edited")
    with pytest.raises(IntegrityError, match="artifact changed"):
        _review(c, packet, "choose_direction", "labels")
    path.write_bytes(data)
    c.put("feedback", c.iid, {"threads": ["new"]})
    with pytest.raises(ConflictError, match="stale"):
        _review(c, packet, "choose_direction", "labels")
    assert c.read("creative_review", c.iid) is None


def test_overview_edition_matches_the_preview_and_can_switch_back(tmp_path):
    if not (build.TEMPLATE / "node_modules/vite/bin/vite.js").is_file():
        pytest.skip("requires npm ci in templates/react")
    parent = _compile(tmp_path, "original", penny.pin(tmp_path))
    source = penny.revise(tmp_path, parent["commit"], "guided", "overview")
    child = _compile(tmp_path, "guided", source)
    workspace_build.verify_candidate(tmp_path, tmp_path / "guided", child)
    assert workspace_build.candidate_edition(tmp_path / "guided", child) == 3
    assert penny.edition(tmp_path, source) == 3
    assert penny.edition(tmp_path, parent["base_commit"]) == 1
    preview = penny.direction_previews("overview", ["desktop-overview.png"])
    actual = (tmp_path / "guided/reference/desktop-overview.png").read_bytes()
    assert sha256(actual).digest() == sha256(preview["desktop-overview.png"]).digest()
    fork = penny.revise(tmp_path, child["commit"], "same", "unchanged")
    assert penny.edition(tmp_path, fork) == 3
    labels = penny.revise(tmp_path, child["commit"], "rename", "labels")
    assert penny.edition(tmp_path, labels) == 2
    assert not build._git(
        tmp_path / "repository", "ls-tree", "--name-only", labels, "reference/v3"
    )
