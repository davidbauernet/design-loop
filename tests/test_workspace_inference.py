"""No-network test of the complete session journal with a trusted Penny fixture."""

import json
import os
from pathlib import Path

import pytest

from design_loop import budgets, workspace_inference
from design_loop.adapters import agents, inference, participant, workspace_session
from design_loop.heartbeat import heartbeat
from design_loop.storage import ConflictError, IntegrityError, Ledger
from design_loop.workspace import Workspace


class Offline:
    def __init__(self):
        self.stages = []

    async def invoke(self, view, output_type, max_tokens, *, model):
        self.stages.append(view.stage)
        assert view.image.startswith("data:image/png;base64,")
        if view.stage == "impression":
            assert view.goal is None and view.history is None
            result = output_type(
                offering="Banking",
                audience="Households",
                first_action="Look around",
                noticed=[],
            )
        elif view.stage == "action":
            assert view.goal
            if len(self.stages) == 2:
                raise inference.InvalidOutput(
                    inference.Usage(model, 100, 20, "invalid-output")
                )
            assert view.action_feedback == participant.FORMAT_FEEDBACK
            result = output_type(
                action="abandon", observation="I am lost.", expectation="I will stop."
            )
        else:
            result = output_type(
                helped="Labels",
                confusion="Navigation",
                needed="Help",
                would_continue=False,
                trust_rating=2,
            )
        return agents.ModelCall(result, model, 100, 20, f"reply-{len(self.stages)}")


def test_credential_boundary(monkeypatch):
    from design_loop.adapters import build

    for name in (
        "ACTIONS_ID_TOKEN_REQUEST_TOKEN",
        "ACTIONS_ID_TOKEN_REQUEST_URL",
        "FIREWORKS_API_KEY",
        "GITHUB_TOKEN",
        "GH_TOKEN",
    ):
        monkeypatch.setenv(name, "CANARY")
    assert "CANARY" not in json.dumps(build.clean_env())


@pytest.mark.skipif(
    not os.getenv("DESIGN_LOOP_PHASE45_BACKUP"),
    reason="needs a verified Phase 3 checkpoint",
)
@pytest.mark.parametrize("mode", ["repair", "outage", "cap"])
def test_offline_checkpoint(monkeypatch, tmp_path, mode):
    backup = Path(os.environ["DESIGN_LOOP_PHASE45_BACKUP"])
    monkeypatch.setattr(
        workspace_session,
        "_clicks",
        lambda *_: pytest.fail("scripted participant invoked"),
    )
    settings = participant.ModelSettings("offline", 1000, "1", "2")
    provider = Offline()
    with Ledger.restore(backup, tmp_path / "penny") as ledger:
        (rid,) = ledger.conn.execute("SELECT id FROM runs").fetchone()
        pid = ledger.project_for_run(rid)
        with ledger.lease(pid) as token:
            c = Workspace(ledger, rid, pid, token)
            if not c.sandboxed:
                with pytest.raises(ConflictError, match="sandboxed"):
                    workspace_inference.collect(c, provider, settings, cap_usd=0.1)
                # Exercise only the accounting and browser boundaries with a trusted local fixture.
                monkeypatch.setattr(Workspace, "sandboxed", property(lambda _: True))
            if mode == "cap":
                with pytest.raises(budgets.BudgetExhausted):
                    workspace_inference.collect(c, provider, settings, cap_usd=0.0001)
                assert not provider.stages
                assert workspace_inference.audit(c)["outcome"] == "interrupted"
                return
            if mode == "outage":

                async def outage(*args, **kwargs):
                    provider.stages.append("request")
                    raise inference.InferenceError("SECRET-CANARY", transient=True)

                monkeypatch.setattr(provider, "invoke", outage)
                result = workspace_inference.collect(c, provider, settings, cap_usd=0.1)
                assert not result["counted"] and result["outcome"] == "infrastructure"
                assert provider.stages == ["request"] and result["calls"] == 1
                assert (
                    result["reserved_microdollars"]
                    == 1000 + c.config.limits.max_output_tokens_per_call * 2
                )
                assert (
                    ledger.conn.execute("SELECT status FROM charges").fetchone()[0]
                    == "unknown"
                )
                assert not ledger.conn.execute(
                    "SELECT 1 FROM documents WHERE body LIKE '%SECRET-CANARY%'"
                ).fetchone()
                return
            with heartbeat(c):
                result = workspace_inference.collect(c, provider, settings, cap_usd=0.1)
            assert provider.stages == ["impression", "action", "action", "interview"]
            assert result["outcome"] == "abandoned" and result["counted"]
            assert result["spent_microdollars"] == 560
            assert result["reserved_microdollars"] == 0
            assert result["calls"] == 4 and result["actions"] == 0
            assert "study" not in c.status()["next_actions"]
            with pytest.raises(ConflictError):
                workspace_inference.collect(c, provider, settings, cap_usd=0.1)
            assert workspace_inference.audit(c) == result
            with ledger.transaction() as db:
                db.execute("UPDATE charges SET actual=actual+1")
            with pytest.raises(IntegrityError, match="charge"):
                workspace_inference.audit(c)


def test_workflow_limits_identity_and_requires_approval():
    import yaml

    from design_loop.adapters import build

    workflow = yaml.safe_load(
        (build.ROOT / ".github/workflows/sandbox-verification.yml").read_text()
    )
    # PyYAML applies YAML 1.1 boolean resolution to the Actions 'on' key.
    operation = workflow[True]["workflow_dispatch"]["inputs"]["operation"]
    assert operation["default"] == "sandbox"
    assert workflow["permissions"] == {"contents": "read"}
    jobs = workflow["jobs"]
    assert "id-token" not in jobs["verify"].get("permissions", {})
    for name in ("authenticate", "participant"):
        job = jobs[name]
        assert job["permissions"]["id-token"] == "write"
        assert job["environment"] == "fireworks-inference"
        assert "github.event_name == 'workflow_dispatch'" in job["if"]
        assert "github.ref == 'refs/heads/phase4.5-fireworks'" in job["if"]
    assert [s["run"] for s in jobs["authenticate"]["steps"] if "run" in s] == [
        "python3 -I src/design_loop/adapters/fireworks_auth.py"
    ]
    live = jobs["participant"]
    assert set(live["needs"]) == {"authenticate", "verify"}
    for guard in (
        "inputs.approval == 'BILL ONE SESSION'",
        "github.run_attempt == '1'",
        "inputs.operation == 'fireworks-session'",
    ):
        assert guard in live["if"]
    commands = [s["run"] for s in live["steps"] if "run" in s]
    assert commands[0] == "bash scripts/fireworks-environment.sh"
    assert commands[-1].endswith("scripts/phase45.py --billable-session")


@pytest.mark.skipif(
    not os.getenv("DESIGN_LOOP_PHASE45_BACKUP"),
    reason="needs a verified Phase 3 checkpoint",
)
def test_fireworks_transport_to_restored_evidence(monkeypatch, tmp_path, capsys):
    import runpy
    from functools import partial

    import httpx2

    from design_loop import cli
    from design_loop.adapters import build, fireworks_auth

    backup = Path(os.environ["DESIGN_LOOP_PHASE45_BACKUP"]).resolve()
    script = runpy.run_path(str(build.ROOT / "scripts/phase45.py"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DESIGN_LOOP_PROJECTS", str(tmp_path / "projects"))
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.delenv("APPROVE_INFERENCE", raising=False)
    with pytest.raises(ValueError, match="approved dispatch"):
        script["run"]()
    monkeypatch.setenv("APPROVE_INFERENCE", "BILL ONE SESSION")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    with pytest.raises(ValueError, match="approved dispatch"):
        script["run"]()
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    model = "accounts/fireworks/models/offline-test"
    monkeypatch.setenv("DESIGN_LOOP_MODEL", model)
    monkeypatch.setenv("DESIGN_LOOP_INPUT_USD_PER_MILLION", "1")
    monkeypatch.setenv("DESIGN_LOOP_OUTPUT_USD_PER_MILLION", "2")
    monkeypatch.setenv("DESIGN_LOOP_CAP_USD", "0.10")
    script["run"].__globals__["CHECKPOINT"] = backup
    monkeypatch.setattr(Workspace, "sandboxed", property(lambda _: True))
    order = []
    bearer = "synthetic-secret-canary"

    def authenticate():
        order.append("auth")
        return bearer

    def verify_model(*args):
        assert args == (bearer, model, "1", "2")
        order.append("rates")
        return 1000

    def handle(request):
        assert request.headers["Authorization"] == "Bearer " + bearer
        assert bearer.encode() not in request.content
        body = json.loads(request.content)
        packet = json.loads(body["messages"][1]["content"][0]["text"])
        order.append(packet["stage"])
        if packet["stage"] == "impression":
            assert "goal" not in packet
            reply = {
                "offering": "Budgeting",
                "audience": "Households",
                "first_action": "Read",
                "noticed": [],
            }
        elif packet["stage"] == "action":
            assert packet["goal"]
            reply = {
                "action": "complete",
                "x": None,
                "y": None,
                "value": None,
                "observation": "I looked.",
                "expectation": "Done.",
            }
        else:
            reply = {
                "helped": "Summary",
                "confusion": "Sections",
                "needed": "Feedback",
                "would_continue": False,
                "trust_rating": 2,
            }
        return httpx2.Response(
            200,
            json={
                "id": f"response-{len(order)}",
                "model": model,
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": json.dumps(reply)},
                    }
                ],
                "usage": {
                    "prompt_tokens": 100,
                    "completion_tokens": 20,
                    "total_tokens": 120,
                },
            },
        )

    monkeypatch.setattr(fireworks_auth, "authenticate", authenticate)
    monkeypatch.setattr(fireworks_auth, "verify_model", verify_model)
    monkeypatch.setattr(
        httpx2,
        "AsyncClient",
        partial(httpx2.AsyncClient, transport=httpx2.MockTransport(handle)),
    )
    script["run"]()
    summary = json.loads(capsys.readouterr().out)
    assert order == ["auth", "rates", "impression", "action", "interview"]
    assert summary["outcome"] == "failed" and summary["spent_microdollars"] == 420
    archived = script["EVIDENCE"]
    assert bearer.encode() not in (archived / "ledger.sqlite").read_bytes()
    restored = tmp_path / "restored"
    with Ledger.restore(archived, restored / "participant"):
        pass
    monkeypatch.setenv("DESIGN_LOOP_PROJECTS", str(restored))
    result, code = cli.dispatch(
        cli.parser().parse_args(["verify", summary["run_id"], "--json"])
    )
    assert code == 0 and result["participant"] == summary
