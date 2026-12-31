"""Exercise the Penny participant protocol against a pinned production build."""

import json
from datetime import datetime
from hashlib import sha256
from uuid import uuid4

import pytest

from design_loop import config, research
from design_loop.adapters import (
    agents,
    build,
    participant,
    penny_workspace,
    workspace_build,
    workspace_session,
)
from design_loop.evaluation import FirstImpression, Interview
from design_loop.models import ParticipantAction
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


def drive(assignment, binding, folder, reports, cfg, *, interrupt=False, calls=None):
    directory = research.attempt_directory(reports, binding)
    receipt = workspace_session.run(
        assignment,
        binding,
        folder,
        directory,
        interrupt=interrupt,
        limits=cfg.limits,
        calls=calls,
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


def test_blind_participant_uses_only_rendered_packets_and_untrusted_self_report(
    candidate, tmp_path, monkeypatch
):
    folder, info, cfg, panel = candidate
    assignment = panel[0].model_copy(
        update={
            "persona": panel[0].persona.model_copy(
                update={"evidence": ["private-canary"]}
            )
        }
    )
    binding = bind(assignment, info, 1).model_copy(update={"adapter": "sdk"})
    reports = tmp_path / "reports"
    path = research.attempt_directory(reports, binding)
    locked = path / "first-impression.json"
    views = []
    choices = iter(
        [
            {"action": "click", "x": 99999, "y": 0},  # Invalid model coordinates.
            {"action": "type", "value": "Example"},  # No focused field.
            {"action": "key", "value": "Tab"},
            {"action": "complete"},  # The fixture, not this claim, decides success.
        ]
    )

    def forbidden(*args, **kwargs):
        pytest.fail("inference consulted the scripted fixture or reference geometry")

    monkeypatch.setattr(workspace_session, "_clicks", forbidden)
    monkeypatch.setattr(workspace_session, "ScriptedPenny", forbidden)
    monkeypatch.setattr(research, "scripted_inputs", forbidden)

    class OfflineCalls:
        checks = 0

        def check(self):
            self.checks += 1

        def call(self, view, output_type):
            assert isinstance(view, agents.View)
            views.append(view)
            if view.stage == "impression":
                assert output_type is FirstImpression and not locked.exists()
                return FirstImpression(
                    offering="Budgeting",
                    audience="Individuals",
                    first_action="Read",
                    noticed=[],
                )
            assert json.loads(locked.read_text())["offering"] == "Budgeting"
            if view.stage == "action":
                assert output_type is ParticipantAction
                return ParticipantAction(
                    **next(choices),
                    observation="I can see a summary.",
                    expectation="More details.",
                )
            assert output_type is Interview
            return Interview(
                helped="Summary",
                confusion="Next step",
                needed="Help",
                would_continue=False,
                trust_rating=2,
            )

    calls = OfflineCalls()
    _, raw, attempt, evidence = drive(
        assignment, binding, folder, reports, cfg, calls=calls
    )
    assert calls.checks and attempt.counted and raw["outcome"] == "failed"
    assert not raw["proof"]["verified"]
    assert raw["actions"] == 1 and raw["events"][0]["value"] == "Tab"
    assert "repair-1.png" in evidence and "participant-inputs.json" in evidence
    assert [v.stage for v in views] == ["impression", *["action"] * 4, "interview"]
    assert views[2].action_feedback == participant.VIEWPORT_FEEDBACK
    assert views[3].action_feedback == participant.BROWSER_FEEDBACK
    assert [item["action"] for item in views[-1].history] == ["key", "complete"]
    audit_path = path / "participant-inputs.json"
    audit = json.loads(audit_path.read_text())
    for view, row in zip(views, audit, strict=True):
        assert row["text"] == view.model_dump(
            mode="json", exclude={"image"}, exclude_none=True
        )
        assert view.image.startswith("data:image/png;base64,")
    assert set(audit[0]["text"]) == {"profile", "device", "viewport", "stage"}
    assert "Product Designer" not in json.dumps(audit[0])
    assert all(v.goal == assignment.scenario.goal for v in views[1:])
    for secret in (
        "private-canary",
        assignment.scenario.outcome_check,
        assignment.scenario.fixture_ref,
        assignment.scenario.destinations[0],
        binding.session,
        binding.assignment,
        binding.build_digest,
        "viewport_token",
        "edit-profile",
        "tab-professional",
        "recurring",
    ):
        assert secret not in json.dumps(audit)

    audit[3]["text"]["action_feedback"] = "Visit the hidden editor"
    audit_path.write_text(json_data(audit))
    with pytest.raises(IntegrityError, match="repair feedback"):
        workspace_session.verify_inputs(assignment, raw, path)


def test_provider_never_falls_back_to_fixture_or_runs_in_scripted_mode(
    candidate, tmp_path
):
    folder, info, _, panel = candidate
    scripted = bind(panel[0], info, 1)
    sdk = scripted.model_copy(update={"adapter": "sdk"})
    output = tmp_path / "attempt"
    with pytest.raises(ConflictError, match="inference channel"):
        workspace_session.run(panel[0], sdk, folder, output)
    with pytest.raises(ConflictError, match="inference channel"):
        workspace_session.run(panel[0], scripted, folder, output, calls=object())
    with pytest.raises(ConflictError, match="development"):
        workspace_session.run(
            panel[0].model_copy(update={"cohort": "holdout"}),
            sdk,
            folder,
            output,
            calls=object(),
        )
    assert not output.exists()


def test_validation_remains_scripted_and_separate_from_development(candidate):
    _, info, _, panel = candidate
    development = panel[0]
    holdout = development.model_copy(update={"cohort": "holdout"})
    binding = bind(development, info, 1)
    validation = binding.model_copy(update={"kind": "validation"})
    workspace_session._check_assignment(holdout, validation)
    for assignment, denied in (
        (development, validation),
        (holdout, binding),
        (holdout, validation.model_copy(update={"adapter": "sdk"})),
    ):
        with pytest.raises(ConflictError, match="development"):
            workspace_session._check_assignment(assignment, denied)
