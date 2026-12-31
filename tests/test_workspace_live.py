"""Truecanvas preflight and explicit model configuration, with no live calls."""

import asyncio
from types import SimpleNamespace

import pytest

from design_loop import budgets, cli, workspace_live
from design_loop.adapters import agents, fireworks_auth, inference

MODEL = "accounts/fireworks/models/offline-test"


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.delenv("DESIGN_LOOP_PARTICIPANT_MODEL", raising=False)
    for key, value in (
        ("MODEL", MODEL),
        ("INPUT_USD_PER_MILLION", "1"),
        ("OUTPUT_USD_PER_MILLION", "2"),
        ("CAP_USD", "0.25"),
    ):
        monkeypatch.setenv("DESIGN_LOOP_" + key, value)
    monkeypatch.setattr(
        workspace_live.phase1,
        "doctor",
        lambda: (
            {"canvas": {"layout_changed": True}, "sandbox": {"available": True}},
            0,
        ),
    )
    monkeypatch.setattr(fireworks_auth, "authenticate", lambda: "test-token")

    def verify(token, model, inp, out):
        assert (token, model, inp, out) == ("test-token", MODEL, "1", "2")
        return 1000

    monkeypatch.setattr(fireworks_auth, "verify_model", verify)
    monkeypatch.setattr(
        inference.Fireworks,
        "invoke",
        lambda *args, **kwargs: pytest.fail("model called"),
    )


def live(*args):
    return cli.dispatch(cli.parser().parse_args(["doctor", "--live", "--json", *args]))


def test_catalog_check_has_no_billing_or_file_host_dependency(configured, monkeypatch):
    monkeypatch.setattr(
        agents, "probe_sdk", lambda: pytest.fail("legacy SDK probe called")
    )
    result, code = live()
    assert code == 0 and result["ready"]
    assert result["checks"]["worst_case_microdollars_per_call"] == 9192
    assert result["checks"]["catalog_verified"] and not result["checks"]["model_called"]
    assert (
        result["checks"]["participant_prompt"]
        == agents.revisions(version=3)["participant"]
    )
    assert "test-token" not in str(result)
    with pytest.raises(ValueError, match="manual workflow"):
        live("--probe-model")


@pytest.mark.parametrize(
    "key,value",
    [
        ("CAP_USD", "0.0000001"),
        ("CAP_USD", "0"),
        ("CAP_USD", "-1"),
        ("CAP_USD", "NaN"),
        ("CAP_USD", "1e-5"),
        ("CAP_USD", "9000000000000.000001"),
        ("INPUT_USD_PER_MILLION", ""),
        ("OUTPUT_USD_PER_MILLION", "0"),
        ("MODEL", "not-a-serverless-model"),
    ],
)
def test_invalid_authorization_stops_before_identity(
    configured, monkeypatch, key, value
):
    monkeypatch.setenv("DESIGN_LOOP_" + key, value)
    monkeypatch.setattr(
        fireworks_auth,
        "authenticate",
        lambda: pytest.fail("unexpected identity exchange"),
    )
    result, code = live()
    assert code == 5 and not result["ready"] and result["blockers"]


def test_cap_is_inclusive_and_never_rounded_up(configured, monkeypatch):
    monkeypatch.setenv("DESIGN_LOOP_CAP_USD", "0.009192")
    assert live()[1] == 0
    monkeypatch.setenv("DESIGN_LOOP_CAP_USD", "0.009191")
    with pytest.raises(budgets.BudgetExhausted):
        workspace_live.Authorization.configured().confirm("test-token", 4096)
    assert live()[1] == 5


def test_missing_sandbox_or_unverified_catalog_blocks_readiness(
    configured, monkeypatch
):
    monkeypatch.setattr(
        workspace_live.phase1,
        "doctor",
        lambda: (
            {"canvas": {}, "sandbox": {"available": False, "reason": "no cgroup"}},
            5,
        ),
    )

    def unavailable():
        raise fireworks_auth.AuthError("untrusted ref")

    monkeypatch.setattr(fireworks_auth, "authenticate", unavailable)
    result, code = live()
    assert code == 5 and set(result["blockers"]) == {"no cgroup", "untrusted ref"}


def test_role_configuration_and_explicit_pin(configured, monkeypatch):
    monkeypatch.setenv("DESIGN_LOOP_DESIGNER_MODEL", "design-model")
    monkeypatch.setenv(
        "DESIGN_LOOP_PARTICIPANT_MODEL", "accounts/fireworks/models/other"
    )
    assert workspace_live.Authorization.configured().model.endswith("/other")
    assert agents.model_for_role("engineer") == MODEL
    assert agents.model_for_role("participant", model=MODEL) == MODEL
    with pytest.raises(ValueError, match="unknown role"):
        agents.model_for_role("stranger")

    async def capture(role, payload, schema, max_tokens, model, *, version):
        return model, version

    monkeypatch.setattr(agents, "_sdk_call", capture)
    assert asyncio.run(agents.run_worker("designer", {}, dict, version=3)) == (
        "design-model",
        3,
    )


def test_historical_session_does_not_prove_current_credentials(configured, monkeypatch):
    proof = SimpleNamespace(
        iid="round-one", run={"workflow_version": 3}, read=lambda *_: True
    )
    monkeypatch.setattr(workspace_live.release, "verify", lambda _: None)
    monkeypatch.setattr(
        workspace_live.workspace_inference,
        "audit",
        lambda _: {
            "counted": True,
            "provider": "Fireworks",
            "model": MODEL,
            "reserved_microdollars": 0,
        },
    )

    def reject():
        raise fireworks_auth.AuthError("unverified identity")

    monkeypatch.setattr(fireworks_auth, "authenticate", reject)
    result, code = workspace_live.doctor(proof)
    assert result["checks"]["participant_proof"]["counted"]
    assert code == 5 and "unverified identity" in result["blockers"]
