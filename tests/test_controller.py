"""Public command boundaries and real process restarts."""

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest

from design_loop.adapters import paper
from design_loop.adapters.agents import View, instructions, public_input
from design_loop.adapters.build import ROOT

PROFILE = ROOT / "examples/profile"


@pytest.fixture
def invoke(tmp_path):
    def call(*args, code=0):
        process = subprocess.run(
            [sys.executable, "-m", "design_loop.cli", *map(str, args), "--json"],
            cwd=ROOT,
            env=os.environ | {"DESIGN_LOOP_PROJECTS": str(tmp_path)},
            capture_output=True,
            text=True,
            timeout=480,
            check=False,
        )
        assert process.returncode == code, (args, process.stdout, process.stderr)
        return json.loads(process.stdout)

    call("init", "--project", "penny", "--brief", PROFILE / "brief.yaml")
    return call


def start(call, *flags):
    return call(
        "start", "penny", "--study", PROFILE / "study.yaml", "--offline", *flags, code=3
    )


def mutate(call, state, cmd, *args, code=3, request=None):
    return call(
        cmd,
        state["run_id"],
        *args,
        "--expected-revision",
        state["revision"],
        "--request-id",
        request or uuid4().hex,
        code=code,
    )


def test_reconcile_copy(tmp_path):
    parent = paper.prepare(tmp_path, "parent")
    copy = paper.prepare(tmp_path, "child", parent)
    assert copy == paper.prepare(tmp_path, "child", parent)
    assert copy["nodes"] != parent["nodes"]
    assert len(list((tmp_path / "paper").iterdir())) == 2
    with pytest.raises(ValueError):
        paper.verify(parent, parent)
    copy["inventory"]["fonts"] = []
    with pytest.raises(ValueError):
        paper.verify(parent, copy)
    paper.save(tmp_path / "paper" / (paper.digest("child") + ".json"), copy)
    with pytest.raises(ValueError):
        paper.prepare(tmp_path, "child", parent)
    assert parent == paper.prepare(tmp_path, "parent")


def test_participant_public_projection():
    data = {
        "profile": "A new customer",
        "device": "mobile",
        "stage": "impression",
        "image": "data:image/png;base64,AA==",
    }
    message = public_input(View(**data))
    assert "goal" not in json.dumps(message)
    assert "revision" not in instructions("participant")
    for key in ("goal", "cohort", "project", "expected_path", "prior_session"):
        with pytest.raises(ValueError):
            public_input(View(**data, **{key: "canary"}))


def test_pending_question_and_request_replay(invoke):
    state = start(invoke)
    assert state["phase"] == "AWAITING_CLARIFICATION"
    assert invoke("inbox", state["run_id"])["pending"][0]["key"] == "CLR-001"
    invoke("resume", state["run_id"], code=2)
    paused = mutate(invoke, state, "pause", request="idempotent")
    mutate(invoke, state, "cancel", "--reason", "stale", code=4)
    resumed = mutate(invoke, paused, "resume")
    assert paused == mutate(invoke, state, "pause", request="idempotent")
    assert resumed["pending"] == state["pending"]
    mutate(
        invoke,
        resumed,
        "answer",
        "CLR-002",
        "--file",
        PROFILE / "resolution.json",
        code=2,
    )
    cancelled = mutate(invoke, resumed, "cancel", "--reason", "pilot stopped", code=0)
    assert cancelled["status"] == "CANCELLED"
    mutate(invoke, cancelled, "resume", code=4)


def test_requires_live_capabilities(invoke):
    state = invoke("start", "penny", "--study", PROFILE / "study.yaml", code=3)
    assert state["status"] == "BLOCKED"
    assert not state["file_id"]


def test_host_inspection_is_read_only(invoke):
    state = invoke(
        "start",
        "penny",
        "--study",
        PROFILE / "study.yaml",
        "--source-file",
        "example",
        "--mode",
        "research_only",
        code=3,
    )
    job = state["pending"][0]["id"]
    claimed = mutate(invoke, state, "claim", "--job", job, code=0)
    assert claimed["operation"] == {
        "operation": "inspect",
        "file_id": "example",
        "permissions": ["read"],
    }
    mutate(invoke, claimed, "attach-copy", "--file-id", "other", code=2)


@pytest.mark.skipif(
    os.environ.get("DESIGN_LOOP_E2E") != "1",
    reason="enable the production browser pilot with DESIGN_LOOP_E2E=1",
)
def test_two_builds_and_holdout(invoke, tmp_path):
    state = start(invoke)
    first = mutate(
        invoke, state, "answer", "CLR-001", "--file", PROFILE / "resolution.json"
    )
    assert first["phase"] == "AWAITING_REVIEW", first
    folder = Path(first["artifact_paths"]["iteration"])
    assert first["pending"][-1]["score"] == 81.25
    for path in (
        folder / "reports/report.html",
        folder / "qa/geometry.json",
        next((folder / "sessions").rglob("trace.zip")),
        next((folder / "sessions").rglob("result.json")),
    ):
        raw = path.read_bytes()
        path.unlink()
        response = mutate(
            invoke,
            first,
            "review",
            "--action",
            "finish",
            "--reason",
            "Missing evidence must prevent release",
            code=5,
        )
        assert "missing or corrupted" in response["error"]
        assert invoke("status", state["run_id"])["revision"] == first["revision"]
        path.write_bytes(raw)
    conflict = mutate(
        invoke,
        first,
        "review",
        "--action",
        "redirect",
        "--direction",
        "labels",
        "--protect",
        "section-labels",
        "--reason",
        "Conflicting instructions",
        code=2,
    )
    assert "protected section labels" in conflict["error"]
    second = mutate(
        invoke,
        first,
        "review",
        "--action",
        "continue",
        "--protect",
        "overview-copy",
        "--reason",
        "Retest labels",
    )
    assert second["pending"][-1]["protections"] == ["overview-copy"]
    assert second["phase"] == "AWAITING_REVIEW", second
    assert first["file_id"] != second["file_id"] and first["build"] != second["build"]
    assert second["pending"][-1]["score"] == 98.75
    snapshot = json.loads(
        (
            Path(second["artifact_paths"]["iteration"]) / "design/snapshot.json"
        ).read_text()
    )
    assert paper.edition_of(paper.readback(tmp_path / "penny", snapshot)) == 2
    final = mutate(
        invoke,
        second,
        "review",
        "--action",
        "select",
        "--reason",
        "Validate improved candidate",
        code=0,
    )
    assert final["status"] == "FINISHED"
    verified = invoke("verify", final["run_id"])
    assert verified["recomputed_iterations"] == [
        first["active_iteration"],
        second["active_iteration"],
    ]
    assert final["selected"] == second["active_iteration"]
    assert invoke("status", state["run_id"])["selected"] == final["selected"]
    assert Path(final["artifact_paths"]["index"]).is_file()
    with sqlite3.connect(tmp_path / "penny" / "ledger.sqlite") as con:
        assert con.execute(
            "SELECT count(*) FROM sessions WHERE counted=1"
        ).fetchone() == (24,)
        assert con.execute(
            "SELECT count(*) FROM iterations WHERE state='frozen'"
        ).fetchone() == (2,)
        assert con.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert con.execute(
            "SELECT count(*) FROM assignments WHERE cohort='holdout'"
        ).fetchone() == (8,)

    fork = start(invoke, "--branch", "b", "--from-iteration", final["selected"])
    assert fork["phase"] == "AWAITING_CLARIFICATION", fork
    copied = json.loads(
        (Path(fork["artifact_paths"]["iteration"]) / "design/snapshot.json").read_text()
    )
    paper.verify(snapshot, copied)
    with sqlite3.connect(tmp_path / "penny" / "ledger.sqlite") as db:
        panels = [
            {a["profile_id"] for a in json.loads(row[0])}
            for row in db.execute(
                "SELECT body FROM documents WHERE kind='roster' AND logical_key='holdout'"
            )
        ]
        assert len(panels) == 2 and not panels[0].intersection(panels[1])
    fork_review = mutate(
        invoke, fork, "answer", "CLR-001", "--file", PROFILE / "resolution.json"
    )
    assert fork_review["phase"] == "AWAITING_REVIEW", fork_review
    folder = Path(fork_review["artifact_paths"]["iteration"])
    candidate = json.loads((folder / "builds/candidate.json").read_text())
    previous = json.loads(
        (
            Path(second["artifact_paths"]["iteration"]) / "builds/candidate.json"
        ).read_text()
    )
    for key in ("edition", "snapshot", "reference_digest", "build_digest"):
        assert candidate[key] == previous[key]
    assert fork_review["pending"][-1]["score"] == 98.75
