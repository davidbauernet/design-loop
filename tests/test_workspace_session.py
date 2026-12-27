"""Exercise the Penny participant protocol against a pinned production build."""

import json
from datetime import datetime
from hashlib import sha256
from uuid import uuid4

import pytest

from design_loop import config, research
from design_loop.adapters import (
    build,
    penny_workspace,
    workspace_build,
    workspace_session,
)
from design_loop.storage import ConflictError, IntegrityError, json_data

PROFILE = build.ROOT / "examples/profile"


@pytest.fixture(scope="module")
def candidate(tmp_path_factory):
    root = tmp_path_factory.mktemp("workspace-session")
    folder = root / "candidate"
    info = workspace_build.build_candidate(
        root,
        folder,
        base_commit=penny_workspace.pin(root),
        design_ref="penny-design",
        spec_ref="penny-spec",
        design_digest="2" * 64,
        interaction_spec={"interactions": ["penny-closed-clarification"]},
    )
    cfg = config.RunConfig(agent_adapter="scripted")
    panel = research.make_panel(
        config.load_brief(PROFILE / "brief.yaml"),
        config.load_study(PROFILE / "study.yaml", cfg),
        cfg,
    )
    return folder, info, cfg, panel


def bind(assignment, info, attempt):
    return research.session_binding(
        assignment,
        run="penny-run",
        iteration="penny-iteration",
        build_ref=info["commit"],
        build_digest=info["build_digest"],
        attempt=attempt,
        session=str(uuid4()),
        kind="iteration",
        adapter="scripted",
    )


def drive(assignment, binding, folder, reports, cfg, *, interrupt=False):
    directory = research.attempt_directory(reports, binding)
    receipt = workspace_session.run(
        assignment, binding, folder, directory, interrupt=interrupt, limits=cfg.limits
    )
    (directory / "result.json").write_text(json_data(receipt))
    validated, evidence = research.validate_attempt(
        assignment,
        receipt,
        binding,
        reports,
        cfg,
        sealed=False,
        capture_interrupted=True,
    )
    if validated.counted:
        workspace_session.verify_inputs(assignment, receipt, directory)
    return directory, receipt, validated, evidence


def test_real_context_is_fresh_after_interruption_and_role_packets_are_blinded(
    candidate, tmp_path
):
    folder, info, cfg, panel = candidate
    assignment = next(
        a for a in panel if a.device == "mobile" and a.cohort == "recurring"
    )
    assignment = assignment.model_copy(
        update={
            "persona": assignment.persona.model_copy(
                update={"evidence": ["private-canary"]}
            )
        }
    )
    cfg = cfg.model_copy(
        update={"limits": cfg.limits.model_copy(update={"actions_per_task": 7})}
    )
    reports = tmp_path / "reports"
    first = bind(assignment, info, 1)
    path, raw, interrupted, partial_hashes = drive(
        assignment, first, folder, reports, cfg, interrupt=True
    )
    assert not interrupted.counted
    assert raw["outcome"] == "interrupted"
    assert raw["capture"]["impression_at"] is None
    assert raw["first_impression"] is raw["interview"] is None
    assert raw["actions"] == 0 and raw["events"] == []
    assert json.loads((path / "participant-inputs.json").read_text()) == []
    for name in ("initial.png", "trace.zip", "video.webm"):
        assert (path / name).stat().st_size > 0
        assert name in partial_hashes
    assert not (path / "first-impression.json").exists()

    retry = bind(assignment, info, 2)
    path, receipt, observed, evidence = drive(assignment, retry, folder, reports, cfg)
    assert observed.counted
    assert receipt["outcome"] == "verified"
    assert receipt["actions"] == 7
    assert receipt["capture"]["context"] != raw["capture"]["context"]
    assert receipt["proof"]["title"] == "Product Designer"
    assert receipt["proof"]["starting_title"] == "Analyst"
    assert receipt["proof"]["starting_employer"] == receipt["proof"]["employer"]
    assert receipt["proof"]["reloaded"] and receipt["proof"]["verified"]
    assert receipt["environment"]["chromium"]

    audit = json.loads((path / "participant-inputs.json").read_text())
    assert audit[0]["text"]["stage"] == "impression"
    assert set(audit[0]["text"]) == {"profile", "device", "viewport", "stage"}
    assert (
        audit[0]["viewport_sha256"]
        == sha256((path / "initial.png").read_bytes()).hexdigest()
    )
    locked = datetime.fromisoformat(receipt["capture"]["impression_at"])
    sent = datetime.fromisoformat(audit[0]["at"])
    assert sent.replace(microsecond=sent.microsecond // 1000 * 1000) <= locked
    assert [row["text"]["stage"] for row in audit[1:]] == ["action"] * 7 + ["interview"]
    assert all(
        row["text"]["goal"] == assignment.scenario.goal
        and datetime.fromisoformat(row["at"]) >= locked
        for row in audit[1:]
    )
    for secret in (
        "private-canary",
        assignment.scenario.fixture_ref,
        assignment.scenario.outcome_check,
        assignment.scenario.destinations[0],
        info["build_digest"],
    ):
        assert secret not in json.dumps(audit)
    assert "participant-inputs.json" in evidence
    audit_path = path / "participant-inputs.json"
    original_audit = audit_path.read_bytes()
    audit[0]["text"]["goal"] = assignment.scenario.goal
    audit_path.write_text(json_data(audit))
    with pytest.raises(
        IntegrityError, match="impression packet contains unexpected content"
    ):
        workspace_session.verify_inputs(assignment, receipt, path)
    audit_path.write_bytes(original_audit)
    screenshot = path / "initial.png"
    screenshot.write_bytes(screenshot.read_bytes() + b"changed")
    with pytest.raises(IntegrityError, match="viewport differs"):
        workspace_session.verify_inputs(assignment, receipt, path)


@pytest.mark.parametrize(
    ("choice", "expected", "actions"),
    [
        ("abandon", "abandoned", 1),
        ("fail", "failed", 7),
    ],
)
def test_fixture_variants_keep_negative_attempts_counted(
    candidate, tmp_path, choice, expected, actions
):
    folder, info, cfg, panel = candidate
    assignment = next(
        a for a in panel if research.scripted_inputs(a, 1)["script"] == choice
    )
    _, receipt, observed, _ = drive(
        assignment, bind(assignment, info, 1), folder, tmp_path / "reports", cfg
    )
    assert observed.counted and receipt["outcome"] == expected
    assert receipt["actions"] == actions
    assert receipt["terminal"]["action"] == (
        "abandon" if choice == "abandon" else "complete"
    )
    if choice == "fail":
        assert receipt["proof"]["verified"] is False
        assert receipt["proof"]["title"] == "Designer"


def test_foreign_build_fails_before_opening_a_context(candidate, tmp_path):
    folder, info, _, panel = candidate
    binding = bind(panel[0], info, 1).model_copy(update={"build_digest": "0" * 64})
    output = tmp_path / "attempt"
    with pytest.raises(ConflictError, match="pinned Penny release"):
        workspace_session.run(panel[0], binding, folder, output)
    assert not output.exists()
