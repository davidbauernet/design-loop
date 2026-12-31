"""No-network test of the complete session journal with a trusted Penny fixture."""

import json
import os
from hashlib import sha256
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
        assert "github.ref == 'refs/heads/phase7-inference'" in job["if"]
        assert "github.repository == 'davidbauernet/design-loop'" in job["if"]
        assert job["permissions"]["actions"] == "read"
    assert [s["run"] for s in jobs["authenticate"]["steps"] if "run" in s] == [
        "bash scripts/fireworks-environment.sh",
        "python3 -I src/design_loop/adapters/fireworks_auth.py",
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
    index = json.loads((archived / "artifact-index.json").read_text())
    assert index["schema_version"] == 2
    assert (
        index["base_index_sha256"]
        == sha256((backup / "artifact-index.json").read_bytes()).hexdigest()
    )
    traces = list(archived.rglob("trace.zip"))
    assert len(traces) == 1 and "sessions" in traces[0].parts
    assert not any(
        "candidates" in path.parts for path in archived.rglob("*") if path.is_file()
    )
    with Ledger.restore(archived, restored / "participant", base=backup) as ledger:
        standalone = ledger.backup(tmp_path / "standalone")
    monkeypatch.setenv("DESIGN_LOOP_PROJECTS", str(restored))
    result, code = cli.dispatch(
        cli.parser().parse_args(["verify", summary["run_id"], "--json"])
    )
    assert code == 0 and result["participant"] == summary

    def read(command, *extra):
        result, code = cli.dispatch(
            cli.parser().parse_args([command, summary["run_id"], *extra, "--json"])
        )
        assert code == 0
        return result

    state = read("status")
    assert "study" not in state["next_actions"]
    assert not state["inference"]["scored_study"] and not state["research"]
    report = read("report", "--open-index-path")
    assert report["participant"] == summary and not report["scored_study"]
    view = read("index")
    assert view == report["pilot"]
    assert view["costs"]["limit"] == 100_000 and view["costs"]["remaining"] == 99_580
    html = Path(view["path"]).read_text()
    assert model in html and "One unscored participant" in html
    assert "No live model" not in html and bearer not in html
    assert read("status")["revision"] == state["revision"]
    monkeypatch.setattr(
        fireworks_auth, "authenticate", lambda: pytest.fail("live auth")
    )
    replay = script["replay"](archived, base=backup)
    assert script["replay"](standalone) == replay
    assert replay["verified"] and replay["artifacts"] == result["artifacts"]
    assert replay["participant"] == summary and not replay["scored_study"]
    with (archived / "ledger.sqlite").open("ab") as stream:
        stream.write(b"corrupt")
    with pytest.raises(IntegrityError):
        script["replay"](archived, base=backup)


@pytest.fixture
def isolated_checkpoint(monkeypatch, tmp_path):
    path = os.getenv("DESIGN_LOOP_PHASE45_BACKUP")
    if not path:
        pytest.skip("needs a verified Phase 3 checkpoint")
    # No production credentials or untrusted workers are run with this fixture.
    monkeypatch.setattr(Workspace, "sandboxed", property(lambda _: True))
    with Ledger.restore(path, tmp_path / "checkpoint") as ledger:
        (rid,) = ledger.conn.execute("SELECT id FROM runs").fetchone()
        pid = ledger.project_for_run(rid)
        with ledger.lease(pid) as token:
            yield Workspace(ledger, rid, pid, token)


def test_dispatch_checks_protocol_before_using_approval(
    isolated_checkpoint, monkeypatch
):
    c = isolated_checkpoint
    provider = Offline()
    settings = participant.ModelSettings("offline", 1000, "1", "2")
    revision = c.run["revision"]
    for mode in ("research_only", "autonomous", "creative_director"):
        with monkeypatch.context() as patch:
            patch.setattr(c, "config", c.config.model_copy(update={"mode": mode}))
            with pytest.raises(ConflictError, match="supervised"):
                workspace_inference.collect(c, provider, settings, cap_usd=0.1)
    with pytest.raises(IntegrityError, match="prompt"):
        workspace_inference.collect(c, inference.SDK(), settings, cap_usd=0.1)
    with pytest.raises(budgets.RatesUnavailable):
        workspace_inference.collect(
            c,
            provider,
            participant.ModelSettings("offline", 1000, "1", "0"),
            cap_usd=0.1,
        )
    with pytest.raises(ValueError, match="bounded"):
        workspace_inference.collect(c, provider, settings, cap_usd=0)
    before = c.read("roster", "1")
    c.put("roster", "1", list(reversed(before)), "generator")
    with pytest.raises(IntegrityError, match="roster"):
        workspace_inference.collect(c, provider, settings, cap_usd=0.1)
    assert c.run["revision"] == revision and not provider.stages
    assert not c.read("inference_dispatch", c.iid)


@pytest.mark.parametrize("after_journal", [False, True])
def test_interrupted_approval_never_reissues_paid_work(
    isolated_checkpoint, monkeypatch, after_journal
):
    from design_loop import workspace_study

    c = isolated_checkpoint
    settings = participant.ModelSettings("offline", 1000, "1", "2")
    provider = Offline()
    checkpoint = c.checkpoint

    def crash(reason, *args, **kwargs):
        result = checkpoint(reason, *args, **kwargs)
        if reason == (
            "journal browser dispatch"
            if after_journal
            else workspace_inference._AUTHORIZATION
        ):
            raise RuntimeError("simulated outage")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(c, "checkpoint", crash)
        with pytest.raises(RuntimeError, match="simulated outage"):
            workspace_inference.collect(c, provider, settings, cap_usd=0.1)
    assert workspace_inference.pending(c) == after_journal
    assert ("resume" in c.status()["next_actions"]) == after_journal
    expected = 0
    if after_journal:
        job = c.db.execute("SELECT id FROM jobs WHERE owner='participant'").fetchone()[
            "id"
        ]
        expected = 1000 + 2 * c.config.limits.max_output_tokens_per_call
        with c.ledger.transaction() as db:
            budgets.reserve_cost(db, c.rid, job, expected, 100000)
    # Reopen with a fresh controller. Only seal the interrupted attempt.
    with Ledger(c.root) as ledger:
        recovered = Workspace(ledger, c.rid, c.pid, c.token)
        recovered.drive()
        result = workspace_inference.audit(recovered)
        assert result["outcome"] == (
            "interrupted" if after_journal else "not_dispatched"
        )
        assert not result["counted"] and result["reserved_microdollars"] == expected
        assert not workspace_inference.pending(recovered)
        assert "study" not in recovered.status()["next_actions"]
        with pytest.raises(ConflictError):
            workspace_study.begin(recovered, False)
        with pytest.raises(ConflictError):
            workspace_inference.collect(recovered, provider, settings, cap_usd=0.1)
        assert not provider.stages
        recovered.drive()
        assert workspace_inference.audit(recovered) == result
        if after_journal:
            with ledger.transaction() as db:
                db.execute("UPDATE charges SET reserved=reserved-1")
            with pytest.raises(IntegrityError, match="charge"):
                workspace_inference.audit(recovered)
        else:
            with ledger.transaction() as db:
                db.execute(
                    "UPDATE requests SET input_digest=? WHERE id=?",
                    (
                        "0" * 64,
                        recovered.read("inference_dispatch", recovered.iid)[
                            "request_id"
                        ],
                    ),
                )
            with pytest.raises(IntegrityError, match="authorization"):
                workspace_inference.audit(recovered)
