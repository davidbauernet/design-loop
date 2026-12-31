"""Nonbillable exercise of the supervised model panel on a restored Penny checkpoint."""

import json
import os
from pathlib import Path

import pytest

from design_loop import budgets, workspace_panel, workspace_study
from design_loop.adapters import (
    agents,
    build,
    inference,
    participant,
    workspace_session,
)
from design_loop.storage import ConflictError, IntegrityError, Ledger, new_id
from design_loop.workspace import Workspace

MODEL = "accounts/fireworks/models/fixture"
SETTINGS = participant.ModelSettings(MODEL, 1000, "1", "2")
WORST = 1000 + 4096 * 2


class Offline:
    def __init__(self):
        self.views = []

    async def invoke(self, view, output_type, max_tokens, *, model):
        self.views.append(view)
        if view.stage == "impression":
            assert view.goal is None and view.history is None
            result = output_type(
                offering="Banking",
                audience="Households",
                first_action="Explore",
                noticed=[],
            )
        elif view.stage == "action":
            assert view.goal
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
        return agents.ModelCall(result, model, 100, 20, new_id())


def request(c, **kwargs):
    return {
        "model": MODEL,
        "input_rate": "1",
        "output_rate": "2",
        "run_cap_usd": "1",
        "panel_cap_usd": "0.30",
        "request_id": new_id(),
        "expected_revision": c.run["revision"],
        "approve": workspace_panel.APPROVAL,
    } | kwargs


def begin(c, provider, **kwargs):
    data = request(c, **kwargs)
    runtime = workspace_panel.authorize(c, data, provider=provider, settings=SETTINGS)
    c.checkpoint(
        workspace_panel.REASON,
        lambda db, run: workspace_panel.begin(c, data, runtime),
        inputs=data,
        request_id=data["request_id"],
        expected=data["expected_revision"],
    )
    return runtime


@pytest.fixture
def context(monkeypatch, tmp_path):
    if not os.getenv("DESIGN_LOOP_PHASE45_BACKUP"):
        pytest.skip("requires a trusted Phase 3 checkpoint")
    with Ledger.restore(
        Path(os.environ["DESIGN_LOOP_PHASE45_BACKUP"]), tmp_path / "penny"
    ) as ledger:
        (rid,) = ledger.conn.execute("SELECT id FROM runs").fetchone()
        pid = ledger.project_for_run(rid)
        with ledger.lease(pid) as token:
            c = Workspace(ledger, rid, pid, token)
            if not c.sandboxed:
                with pytest.raises(ConflictError, match="sandboxed"):
                    begin(c, Offline())
                monkeypatch.setattr(Workspace, "sandboxed", property(lambda _: True))
            monkeypatch.setattr(
                workspace_session,
                "_clicks",
                lambda *_: pytest.fail("scripted participant invoked"),
            )
            yield c


def test_entire_panel_and_offline_replay(context):
    c = context
    provider = Offline()
    runtime = begin(c, provider)
    assert workspace_study.collect(c, runtime)
    result = workspace_panel.audit(c)
    assert len(provider.views) == 24
    assert result["spent_microdollars"] == 24 * 140
    assert result["pending"] == result["reserved_microdollars"] == 0
    assert result["calls"] == result["settled"] == 24
    assert c.run["phase"] == "SYNTHESIZING"
    with pytest.raises(ConflictError):
        begin(c, provider)
    with c.ledger.transaction() as db:
        db.execute("UPDATE charges SET actual=actual+1")
    with pytest.raises(IntegrityError, match="charge"):
        workspace_panel.audit(c)


def test_cost_cap_exclusion(context):
    provider = Offline()
    runtime = begin(context, provider, panel_cap_usd="0.009192")
    assert workspace_study.collect(context, runtime)
    result = workspace_panel.audit(context)
    assert result["spent_microdollars"] == 140
    assert result["pending"] == 7 and not result["can_dispatch"]
    assert len(provider.views) == 1


@pytest.mark.parametrize(
    "raw", ["-1", "0", "1.1234567", "NaN", "1e3", "10000000000000", 0.5]
)
def test_strict_panel_cap(raw):
    with pytest.raises(ValueError):
        workspace_panel._cap(raw)


def test_local_key_is_not_a_worker_credential(monkeypatch):
    monkeypatch.setenv("DESIGN_LOOP_PANEL_FIREWORKS_KEY", "SECRET-CANARY")
    assert "SECRET-CANARY" not in json.dumps(build.clean_env())


def test_approval_is_bound_and_rechecked(context, monkeypatch):
    c = context
    key = "DESIGN_LOOP_PANEL_FIREWORKS_KEY"
    monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv("FIREWORKS_API_KEY", "unused-ambient-key")
    with pytest.raises(ConflictError, match=key):
        workspace_panel.authorize(c, request(c))
    with pytest.raises(ConflictError, match="approval"):
        begin(c, Offline(), approve="yes")
    with pytest.raises(ConflictError, match="approval"):
        begin(c, Offline(), expected_revision=c.run["revision"] - 1)
    with pytest.raises(budgets.BudgetExhausted):
        begin(c, Offline(), panel_cap_usd="0.000001")
    assert not workspace_panel.active(c)
    assert not c.db.execute("SELECT 1 FROM assignments").fetchone()
    monkeypatch.setenv(key, "SECRET-CANARY")

    def catalog(*args):
        assert args == ("SECRET-CANARY", MODEL, "1", "2")
        return 1000

    monkeypatch.setattr(workspace_panel.fireworks_auth, "verify_model", catalog)
    data = request(c)
    runtime = c.authorize_panel(data)
    assert isinstance(runtime.provider, inference.Fireworks)
    assert "SECRET-CANARY" not in repr(runtime)
    assert not c.db.execute(
        "SELECT 1 FROM documents WHERE body LIKE '%SECRET-CANARY%'"
    ).fetchone()
    result = workspace_panel.audit(c)
    assert result["provider"] == "Fireworks" and result["can_dispatch"]
    with pytest.raises(ConflictError):
        c.authorize_panel(data)
    with c.ledger.transaction() as db:
        db.execute(
            "UPDATE requests SET input_digest='tampered' WHERE id=?",
            (data["request_id"],),
        )
    with pytest.raises(IntegrityError, match="authorization"):
        workspace_panel.audit(c)


def test_ambiguous_failure_blocks_all_billing(context, monkeypatch):
    c = context
    provider = Offline()

    async def outage(view, *args, **kwargs):
        provider.views.append(view)
        raise inference.InferenceError("DO-NOT-LOG-ME", status_code=503, transient=True)

    monkeypatch.setattr(provider, "invoke", outage)
    assert workspace_study.collect(c, begin(c, provider))
    result = workspace_panel.audit(c)
    assert result["unknown"] == result["calls"] == len(provider.views) == 1
    assert result["reserved_microdollars"] == WORST
    assert not result["can_dispatch"] and result["pending"] == 7
    assert not c.db.execute(
        "SELECT 1 FROM documents WHERE body LIKE '%DO-NOT-LOG-ME%'"
    ).fetchone()


def test_throttle_retries_are_bounded_and_released(context, monkeypatch):
    c = context
    provider = Offline()

    async def throttle(view, *args, **kwargs):
        provider.views.append(view)
        raise inference.InferenceError(
            "throttled", status_code=429, rejected=True, transient=True
        )

    monkeypatch.setattr(provider, "invoke", throttle)
    monkeypatch.setattr(budgets, "transient_retry_delay", lambda *a, **kw: 0)
    assert workspace_study.collect(c, begin(c, provider))
    result = workspace_panel.audit(c)
    assert result["released"] == result["calls"] == len(provider.views) == 3
    assert result["spent_microdollars"] == result["reserved_microdollars"] == 0
    assert not result["can_dispatch"]


def test_resume_after_provider_effect_before_receipt(context, monkeypatch):
    c = context
    provider = Offline()
    cap = "0.00965"
    runtime = begin(c, provider, panel_cap_usd=cap)
    checkpoint = c.checkpoint

    def crash(reason, *args, **kwargs):
        if reason == "record browser attempt":
            raise RuntimeError("simulated process loss")
        return checkpoint(reason, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(c, "checkpoint", crash)
        with pytest.raises(RuntimeError, match="process loss"):
            workspace_study.collect(c, runtime)
    assert len(provider.views) == 3
    assert workspace_panel.summary(c)["interrupted"] == 1
    c.drive()
    assert len(provider.views) == 3
    assert workspace_panel.audit(c)["can_dispatch"]
    with pytest.raises(ConflictError, match="fresh"):
        workspace_study.collect(c, runtime)
    with pytest.raises(ConflictError, match="cannot change"):
        begin(c, provider, panel_cap_usd="0.50")
    assert workspace_study.collect(c, begin(c, provider, panel_cap_usd=cap))
    assert (
        len(provider.views) == 4
        and provider.views[-1].profile != provider.views[0].profile
    )
    assert workspace_panel.audit(c)["spent_microdollars"] == 4 * 140
    assert len(c.db.execute("SELECT DISTINCT assignment FROM sessions").fetchall()) == 2


def test_loss_before_usage_settlement_retains_reservation(context, monkeypatch):
    c = context
    provider = Offline()
    runtime = begin(c, provider)

    def lost(*args):
        raise SystemExit("provider returned before usage checkpoint")

    monkeypatch.setattr(participant.Calls, "_record_usage", lost)
    with pytest.raises(SystemExit, match="before usage checkpoint"):
        workspace_study.collect(c, runtime)
    assert c.run["reserved"] == WORST
    assert not workspace_panel.can_fund(c)
    c.advance(None, "simulate restart", status="RECOVERING")
    c.advance(
        None,
        "reconcile model work",
        lambda: c.ledger.recover_jobs(c.db, c.rid, force=True),
        status="RUNNING",
    )
    assert workspace_study.collect(c)
    summary = workspace_panel.audit(c)
    assert summary["unknown"] == summary["calls"] == len(provider.views) == 1
    assert summary["reserved_microdollars"] == WORST
    with c.ledger.transaction() as db:
        db.execute("UPDATE charges SET status='released'")
        c.ledger.reconcile_charges(db, c.rid)
    with pytest.raises(IntegrityError, match="charge"):
        workspace_panel.audit(c)


def test_only_pre_charge_browser_failure_can_restart(context, monkeypatch):
    c = context
    provider = Offline()
    sessions = []
    open_session = workspace_session.run

    def fail_first(a, binding, *args, **kwargs):
        sessions.append(binding)
        if len(sessions) == 1:
            raise participant.CaptureError("simulated startup failure")
        return open_session(a, binding, *args, **kwargs)

    monkeypatch.setattr(workspace_session, "run", fail_first)
    assert workspace_study.collect(c, begin(c, provider, panel_cap_usd="0.009192"))
    first, second = sessions
    assert first.assignment == second.assignment
    assert first.session != second.session
    assert first.attempt == 1 and second.attempt == 2
    assert workspace_panel.audit(c)["calls"] == len(provider.views) == 1


def _stop(ledger, rid, command):
    with ledger.transaction() as db:
        db.execute(
            "INSERT INTO control_requests VALUES(?,?,?,?,?,NULL)",
            (new_id(), rid, command, "operator stop", ledger.get_run(rid)["revision"]),
        )


@pytest.mark.parametrize(
    "when",
    ["after-reservation", "lost-job", "lost-controller", "deadline", "after-response"],
)
def test_stop_at_provider_boundary(context, monkeypatch, when):
    c = context
    provider = Offline()
    runtime = begin(c, provider)
    if when != "after-response":
        invoke = participant.Calls._invoke

        async def interrupt(self, view, output_type):
            assert self.ledger.get_run(self.run)["reserved"] == WORST
            if when == "after-reservation":
                _stop(self.ledger, self.run, "cancel")
            elif when == "lost-job":
                monkeypatch.setattr(self.ledger, "_owns_job", lambda *_: False)
            elif when == "lost-controller":
                self.token = new_id()
            elif when == "deadline":
                self.deadline = 0
            try:
                return await invoke(self, view, output_type)
            finally:
                # Stop the panel after the check so these tests exercise one attempt.
                if when != "after-reservation":
                    _stop(self.ledger, self.run, "cancel")

        monkeypatch.setattr(participant.Calls, "_invoke", interrupt)
    else:
        respond = provider.invoke

        async def deliver(*args, **kwargs):
            result = await respond(*args, **kwargs)
            with Ledger(c.root) as ledger:
                _stop(ledger, c.rid, "cancel")
            return result

        monkeypatch.setattr(provider, "invoke", deliver)

    assert workspace_study.collect(c, runtime)
    assert c.run["status"] == "CANCELLED"
    assert not c.db.execute("SELECT 1 FROM sessions WHERE counted=1").fetchone()
    result = workspace_panel.audit(c)
    assert result["reserved_microdollars"] == result["unknown"] == 0
    assert result["calls"] == len(provider.views)
    if when != "after-response":
        assert result["calls"] == result["spent_microdollars"] == 0
        assert result["unsent"] == result["released"] == 1
        assert not c.db.execute(
            "SELECT 1 FROM documents WHERE kind='model_rejection'"
        ).fetchone()
    else:
        assert result["calls"] == result["settled"] == 1
        assert result["spent_microdollars"] == 140


def test_resume_after_pause_before_provider_send(context, monkeypatch):
    c = context
    provider = Offline()
    cap = "0.009192"
    invoke = participant.Calls._invoke

    async def pause(self, view, output_type):
        _stop(self.ledger, self.run, "pause")
        return await invoke(self, view, output_type)

    with monkeypatch.context() as patch:
        patch.setattr(participant.Calls, "_invoke", pause)
        assert workspace_study.collect(c, begin(c, provider, panel_cap_usd=cap))
    assert c.run["status"] == "PAUSED"
    c.command("resume", {}, new_id(), c.run["revision"])
    c.drive()
    assert not provider.views
    assert workspace_panel.audit(c)["pending"] == 8
    assert workspace_study.collect(c, begin(c, provider, panel_cap_usd=cap))
    assert workspace_panel.audit(c)["calls"] == len(provider.views) == 1
    assert (
        c.db.execute("SELECT COUNT(DISTINCT assignment) FROM sessions").fetchone()[0]
        == 1
    )


def _fireworks_impression():
    impression = {
        "offering": "Banking",
        "audience": "Households",
        "first_action": "Look around",
        "noticed": [],
    }
    return json.dumps(
        {
            "id": "chatcmpl-1",
            "model": MODEL,
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": json.dumps(impression),
                    },
                }
            ],
            "usage": {
                "prompt_tokens": 100,
                "completion_tokens": 20,
                "total_tokens": 120,
            },
        }
    ).encode()


@pytest.mark.parametrize(
    ("boundary", "command"),
    [
        ("prepared", "pause"),
        ("prepared", "cancel"),
        ("lease", "cancel"),
        ("delayed-lease", "cancel"),
        ("cleanup", "pause"),
        ("cleanup", "cancel"),
    ],
)
def test_fireworks_panel_http_stop(context, monkeypatch, boundary, command):
    """Race the actual HTTP adapter with an operator signal, without network access."""
    import asyncio
    from functools import partial

    import httpx2

    c = context
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv("DESIGN_LOOP_PANEL_FIREWORKS_KEY", "test-bearer-canary")
    monkeypatch.setattr(workspace_panel.fireworks_auth, "verify_model", lambda *_: 1000)
    posts = []

    def signal():
        with Ledger(c.root) as ledger:
            _stop(ledger, c.rid, command)

    payload = inference._payload
    check_lease = Ledger._check_lease

    def expired(worker, project, token):
        if worker is not c.ledger:
            # Fail the worker lease check and end the panel after this attempt.
            signal()
            token = new_id()
        return check_lease(worker, project, token)

    def prepare(*args, **kwargs):
        body = payload(*args, **kwargs)
        if boundary == "prepared":
            signal()
        elif boundary in ("lease", "delayed-lease"):
            monkeypatch.setattr(Ledger, "_check_lease", expired)
        return body

    class Client(httpx2.AsyncClient):
        async def __aenter__(self):
            # The ownership poll can run before the HTTP request hook.
            if boundary == "delayed-lease":
                await asyncio.sleep(0.5)
            return await super().__aenter__()

    class Stream(httpx2.AsyncByteStream):
        async def __aiter__(self):
            yield _fireworks_impression()

        async def aclose(self):
            signal()
            # Exercise the controller poll while the complete body awaits cleanup.
            await asyncio.sleep(0.5)

    def handle(req):
        posts.append(req.method)
        assert boundary == "cleanup" and posts == ["POST"]
        return httpx2.Response(200, stream=Stream())

    monkeypatch.setattr(inference, "_payload", prepare)
    monkeypatch.setattr(
        httpx2,
        "AsyncClient",
        partial(Client, transport=httpx2.MockTransport(handle)),
    )
    runtime = c.authorize_panel(request(c))
    assert workspace_study.collect(c, runtime)
    assert c.run["status"] == ("PAUSED" if command == "pause" else "CANCELLED")
    assert not c.db.execute("SELECT 1 FROM sessions WHERE counted=1").fetchone()
    result = workspace_panel.audit(c)
    assert result["unknown"] == result["reserved_microdollars"] == 0
    assert result["calls"] == len(posts)
    if boundary == "cleanup":
        assert posts == ["POST"]
        assert result["spent_microdollars"] == 140 and result["settled"] == 1
    else:
        assert not posts
        assert result["spent_microdollars"] == 0
        assert result["released"] == result["unsent"] == 1
        assert (
            c.db.execute(
                "SELECT count(*) FROM documents WHERE kind='model_unsent'"
            ).fetchone()[0]
            == 1
        )


@pytest.mark.parametrize("stop_at", ["tls", "headers"])
def test_fireworks_stop_before_or_after_first_write(context, monkeypatch, stop_at):
    """Run the pinned HTTP/1.1 transport on an in-memory network stream."""
    import asyncio

    from httpcore2._backends.auto import AutoBackend

    c = context
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv("DESIGN_LOOP_PANEL_FIREWORKS_KEY", "test-bearer-canary")
    monkeypatch.setattr(workspace_panel.fireworks_auth, "verify_model", lambda *_: 1000)
    writes = []

    async def stop():
        with Ledger(c.root) as ledger:
            _stop(ledger, c.rid, "cancel")
        await asyncio.sleep(0.35)

    class Network:
        async def start_tls(self, **kwargs):
            if stop_at == "tls":
                await stop()
            return self

        def get_extra_info(self, _name):
            return None

        async def write(self, data, timeout=None):
            writes.append(data)
            if stop_at == "headers" and len(writes) == 1:
                await stop()

        async def read(self, max_bytes, timeout=None):
            body = _fireworks_impression()
            return (
                f"HTTP/1.1 200 OK\r\nContent-Length: {len(body)}\r\n\r\n".encode()
                + body
            )

        async def aclose(self):
            pass

    async def connect(_backend, **kwargs):
        return Network()

    monkeypatch.setattr(AutoBackend, "connect_tcp", connect)
    runtime = c.authorize_panel(request(c))
    assert workspace_study.collect(c, runtime)
    assert c.run["status"] == "CANCELLED"
    result = workspace_panel.audit(c)
    assert not c.db.execute("SELECT 1 FROM sessions WHERE counted=1").fetchone()
    assert result["reserved_microdollars"] == result["unknown"] == 0
    if stop_at == "tls":
        assert not writes
        assert result["calls"] == result["spent_microdollars"] == 0
        assert result["unsent"] == result["released"] == 1
    else:
        assert writes[0].startswith(b"POST ")
        assert result["calls"] == result["settled"] == 1
        assert result["spent_microdollars"] == 140
