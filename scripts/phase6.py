"""Exercise Phase 6 modes on disposable, synthetic projects only."""

import argparse
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from phase3 import PROFILE, change, command
from phase5 import review

from design_loop.storage import ConflictError, Ledger, new_id


def direction(state, action, reason, *args, packet=None):
    packet = packet or state["directions"]
    return change(
        state,
        "review",
        "--action",
        action,
        "--reason",
        reason,
        "--target",
        packet["target"],
        "--target-revision",
        packet["revision"],
        *args,
        expected=0,
    )


def direct(state):
    original = state["directions"]
    assert set(original["options"]) == {"labels", "overview"}
    state = change(
        state,
        "walkthrough",
        "--file",
        PROFILE / "walkthrough.json",
        "--target",
        state["research"]["review_id"],
        "--target-revision",
        state["research"]["review_revision"],
        expected=0,
    )
    assert state["walkthrough"]["current"]
    state = direction(state, "reject_directions", "Synthetic review needs more states.")
    assert state["directions"]["status"] == "rejected"
    state = direction(
        state, "request_changes", "Show the editor and successful update."
    )
    assert state["directions"]["revision"] > original["revision"]
    assert (
        state["source_commit"] == original["base_commit"]
        or state["release"]["commit"] == original["base_commit"]
    )
    try:
        direction(
            state,
            "choose_direction",
            "Stale request",
            "--direction",
            "overview",
            packet=original,
        )
    except ConflictError:
        pass
    else:
        raise AssertionError("a stale direction was applied")
    child = direction(
        state,
        "choose_direction",
        "Synthetic review favors explicit labels.",
        "--direction",
        "labels",
    )
    assert child["parent"] == state["active_iteration"]
    assert child["revision_source"]["directions"]["choice"] == "labels"
    return child


def redirect(state):
    try:
        review(
            state,
            "redirect",
            "Incompatible protections",
            "--direction",
            "labels",
            "--protect",
            "section-labels",
        )
    except ConflictError:
        pass
    else:
        raise AssertionError("a protected change was applied")
    child = review(
        state,
        "redirect",
        "Explain job information in the overview.",
        "--direction",
        "overview",
        "--protect",
        "section-labels",
    )
    assert "section-labels" in child["protections"]
    return child


def test_child(child):
    built = change(child, "build", expected=0)
    tested = change(built, "study", expected=0)
    if child["mode"] == "supervised":
        return review(tested, "finish", "End the synthetic redirect exercise.")
    assert tested["research"]["retest"]["comparable"]
    selected = review(
        tested,
        "select",
        "Validate the winning direction.",
        "--candidate",
        tested["active_iteration"],
    )
    return change(selected, "validate", expected=0)


def verify_restore(state):
    rid = state["run_id"]
    assert state["status"] == "FINISHED"
    audit = command("verify", rid)
    assert audit["verified"]
    view = command("index", rid)
    assert Path(view["path"]).is_file()
    assert (
        view["costs"]["settled"]
        == view["costs"]["reserved"]
        == view["costs"]["unknown"]
        == 0
    )
    root = Path(state["artifact_paths"]["repository"]).parent
    with TemporaryDirectory() as tmp:
        base = Path(tmp) / "offline"
        base.mkdir()
        with Ledger(root) as source:
            backup = source.backup(Path(tmp) / "backup")
        with Ledger.restore(backup, base / root.name):
            pass
        with patch.dict(os.environ, DESIGN_LOOP_PROJECTS=str(base)):
            assert command("verify", rid) == audit
            restored = command("index", rid)
            assert Path(restored["path"]).is_relative_to(base)
            assert restored["index"] == view["index"]
            assert (
                Path(restored["path"]).read_bytes() == Path(view["path"]).read_bytes()
            )
    return {
        "synthetic": True,
        "run_id": rid,
        "mode": state["mode"],
        "execution": state["execution"],
        "verified": True,
        "offline_restore": True,
        "index": view["index"],
        "outcome": view["outcome"],
        "costs": view["costs"],
        "limitations": view["limitations"],
        "aggregate": state["research"]["aggregate"],
    }


def exercise(mode, sandbox_jobs):
    if mode == "autonomous" and not sandbox_jobs:
        raise ValueError("autonomous requires --sandbox-jobs")
    project = "phase6-" + new_id()
    command("init", "--project", project, "--brief", PROFILE / "brief.yaml")
    flags = ["--sandbox-jobs"] if sandbox_jobs and mode != "research_only" else []
    state = command(
        "start",
        project,
        "--offline",
        "--study",
        PROFILE / "study.yaml",
        "--source-ref",
        "fixture:penny",
        "--mode",
        mode,
        *flags,
        expected=0 if mode == "research_only" else 3,
    )
    if mode == "research_only":
        assert (
            state["coverage"]["source_unchanged"]
            and state["research"]["coverage_complete"]
        )
        assert not any(
            state[k] for k in ("selection", "release", "handoff", "validation")
        )
    else:
        assert state["phase"] == "AWAITING_CLARIFICATION"
        state = change(
            state,
            "answer",
            "CLR-001",
            "--file",
            PROFILE / "workspace-answer.json",
            expected=0,
        )
        if mode != "autonomous":
            ready = change(change(state, "build", expected=0), "study", expected=0)
            state = test_child(
                direct(ready) if mode == "creative_director" else redirect(ready)
            )
        if mode in {"autonomous", "creative_director"}:
            assert state["iteration_number"] == 2
            assert state["validation"]["outcome"] == "validated"
    return verify_restore(state)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mode",
        choices=["autonomous", "supervised", "research_only", "creative_director"],
        required=True,
    )
    parser.add_argument("--sandbox-jobs", action="store_true")
    args = parser.parse_args()
    print(json.dumps(exercise(args.mode, args.sandbox_jobs), indent=2))
