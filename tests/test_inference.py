"""Exercise the real HTTP serialization and validation with a network-free transport."""

import asyncio
import json
from functools import partial

import httpx2
import pytest

from design_loop.adapters import agents, inference
from design_loop.evaluation import FirstImpression, Interview
from design_loop.models import ParticipantAction

MODEL = "accounts/fireworks/models/test-vision"
TOKEN = "test-bearer-canary"
IMPRESSION = FirstImpression(
    offering="Accounts", audience="Clients", first_action="Look around", noticed=[]
)


def view(stage="impression", **kwargs):
    return agents.View(
        stage=stage,
        image=agents._probe_image("green"),
        profile="Prospective customer",
        device="desktop",
        viewport=(64, 64),
        **kwargs,
    )


def completion(output=IMPRESSION):
    return {
        "id": "chatcmpl-123",
        "model": MODEL,
        "choices": [
            {
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": output.model_dump_json()},
            }
        ],
        "usage": {"prompt_tokens": 91, "completion_tokens": 23, "total_tokens": 114},
    }


@pytest.fixture
def wire(monkeypatch):
    requests, responses = [], []

    def handle(request):
        requests.append(request)
        response = responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(
        httpx2,
        "AsyncClient",
        partial(httpx2.AsyncClient, transport=httpx2.MockTransport(handle)),
    )
    return requests, responses


def invoke(packet=None, output_type=FirstImpression, *, model=MODEL, max_tokens=128):
    return asyncio.run(
        inference.Fireworks(TOKEN).invoke(
            packet or view(), output_type, max_tokens, model=model
        )
    )


def test_fireworks_projects_only_current_view_and_stage_contract(wire, monkeypatch):
    requests, responses = wire
    monkeypatch.setenv("OPENAI_BASE_URL", "https://redirect.invalid")
    monkeypatch.setenv("OPENAI_API_KEY", "ambient-key")
    goal = {"goal": "Goal canary", "inputs": {"name": "Input canary"}, "history": []}
    stages = [
        (view(), IMPRESSION),
        (
            view("action", **goal),
            ParticipantAction(
                action="click", x=4, y=7, observation="Link", expectation="Read"
            ),
        ),
        (
            view("interview", **goal),
            Interview(
                helped="Text",
                confusion="Labels",
                needed="Clarity",
                would_continue=False,
                trust_rating=2,
            ),
        ),
    ]
    for packet, output in stages:
        responses.append(httpx2.Response(200, json=completion(output)))
        result = invoke(packet, type(output))
        assert result == agents.ModelCall(output, MODEL, 91, 23, "chatcmpl-123")
        [request] = requests
        requests.clear()
        assert request.method == "POST"
        assert (
            str(request.url) == "https://api.fireworks.ai/inference/v1/chat/completions"
        )
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        body = json.loads(request.content)
        assert body["model"] == MODEL
        assert body["max_tokens"] == 128
        assert body["stream"] is False
        assert not {"tools", "functions", "previous_response_id", "user"} & body.keys()
        system, user = body["messages"]
        assert system["role"] == "system"
        assert system["content"].startswith(
            agents.instructions("participant", version=3)
        )
        assert user["role"] == "user"
        text, image = user["content"]
        assert text == {
            "type": "text",
            "text": packet.model_dump_json(exclude={"image"}, exclude_none=True),
        }
        assert image == {
            "type": "image_url",
            "image_url": {"url": packet.image, "detail": "high"},
        }
        assert TOKEN.encode() not in request.content
        assert b"ambient-key" not in request.content
        if packet.stage == "impression":
            assert b"canary" not in request.content
        assert body["response_format"]["type"] == "json_schema"
        spec = body["response_format"]["json_schema"]
        assert spec["name"] == type(output).__name__ and spec["strict"]
        assert spec["schema"]["additionalProperties"] is False
        assert set(spec["schema"]["required"]) == set(output.model_dump())


def test_reject_private_data_wrong_stage_and_unbounded_requests_before_http(wire):
    for kwargs in [
        {"packet": view(goal="private")},
        {
            "packet": view().model_copy(
                update={"image": "https://example.invalid/pixel"}
            )
        },
        {"packet": view(history=[])},
        {"packet": view(inputs={"name": "private"})},
        {"packet": view(action_feedback="private")},
        {"output_type": ParticipantAction},
        {"model": "accounts/example/deployments/custom"},
        {"model": MODEL + "?extra=1"},
        {"max_tokens": 0},
    ]:
        with pytest.raises(ValueError):
            invoke(**kwargs)
    assert not wire[0]


@pytest.mark.parametrize("status", [302, 401, 429, 503, None])
def test_no_redirect_retry_or_raw_error_details(wire, status):
    requests, responses = wire
    responses.append(
        httpx2.Response(
            status, headers={"Location": "https://redirect.invalid"}, text=TOKEN
        )
        if status
        else httpx2.ConnectError(TOKEN)
    )
    with pytest.raises(inference.InferenceError) as failure:
        invoke()
    assert len(requests) == 1
    assert failure.value.status_code == status
    assert TOKEN not in str(failure.value)
    assert TOKEN not in repr(inference.Fireworks(TOKEN))


@pytest.mark.parametrize(
    "changes",
    [
        {"usage": None},
        {"usage": {"prompt_tokens": True, "completion_tokens": 2, "total_tokens": 3}},
        {"usage": {"prompt_tokens": 9, "completion_tokens": 0, "total_tokens": 9}},
        {"usage": {"prompt_tokens": 9, "completion_tokens": 2, "total_tokens": 50}},
        {"model": "wrong"},
        {"id": TOKEN},
    ],
)
def test_uncertain_charge_rejects_unsubstantiated_usage(wire, changes):
    wire[1].append(httpx2.Response(200, json=completion() | changes))
    with pytest.raises(inference.InferenceError):
        invoke()


@pytest.mark.parametrize("payload", [b"{}", b"x" * 1_000_001, b"not-json"])
def test_reject_invalid_response_envelopes(wire, payload):
    wire[1].append(httpx2.Response(200, content=payload))
    with pytest.raises(inference.InferenceError):
        invoke()


@pytest.mark.parametrize(
    "changes",
    [
        {"content": TOKEN},
        {"content": json.dumps(IMPRESSION.model_dump() | {"debug": TOKEN})},
        {"content": json.dumps(IMPRESSION.model_dump() | {"offering": TOKEN})},
        {"content": '{"offering":"duplicate",' + IMPRESSION.model_dump_json()[1:]},
        {"tool_calls": [{"name": "browser"}]},
        {"role": "system"},
    ],
)
def test_reject_malformed_output_but_keep_usage_for_accounting(wire, changes):
    response = completion()
    response["choices"][0]["message"].update(changes)
    wire[1].append(httpx2.Response(200, json=response))
    with pytest.raises(inference.InvalidOutput) as failure:
        invoke()
    assert failure.value.usage == inference.Usage(MODEL, 91, 23, "chatcmpl-123")
    assert TOKEN not in str(failure.value)


def test_reject_coerced_or_incomplete_action(wire):
    action = ParticipantAction(
        action="click", x=4, y=7, observation="Link", expectation="Read"
    )
    for change in ({"x": "4"}, {"x": None}, {"value": "extra"}):
        response = completion(action)
        response["choices"][0]["message"]["content"] = json.dumps(
            action.model_dump() | change
        )
        wire[1].append(httpx2.Response(200, json=response))
        with pytest.raises(inference.InvalidOutput):
            invoke(view("action", goal="Review account"), ParticipantAction)


def test_reject_truncated_or_multiple_replies(wire):
    response = completion()
    choice = response["choices"][0]
    for choices in ([], [choice, choice], [choice | {"finish_reason": "length"}]):
        wire[1].append(httpx2.Response(200, json=response | {"choices": choices}))
        with pytest.raises(inference.InvalidOutput):
            invoke()


def test_sdk_preserves_role_and_model_call(monkeypatch):
    packet = view()
    result = agents.ModelCall(IMPRESSION, "test", 1, 2, "ref")

    async def worker(*args, **kwargs):
        assert args == ("participant", packet, FirstImpression, 128)
        assert kwargs == {"model": "test"}
        return result

    monkeypatch.setattr(agents, "run_worker", worker)
    assert (
        asyncio.run(inference.SDK().invoke(packet, FirstImpression, 128, model="test"))
        is result
    )


def test_workspace_sdk_uses_pinned_prompt_without_inheriting_legacy_default(
    monkeypatch,
):
    result = agents.ModelCall(IMPRESSION, "test", 1, 2, "ref")

    async def worker(*args, **kwargs):
        assert args == ("participant", view(), FirstImpression, 128)
        assert kwargs == {"model": "test", "version": 3}
        return result

    monkeypatch.setattr(agents, "run_worker", worker)
    assert (
        asyncio.run(
            inference.SDK(version=3).invoke(view(), FirstImpression, 128, model="test")
        )
        is result
    )
    for version in (True, 2, "3"):
        with pytest.raises(ValueError):
            inference.SDK(version=version)


@pytest.mark.parametrize(
    "packet,output",
    [
        (
            view().model_copy(update={"image": "data:image/png;base64,Q0FOQVJZ"}),
            FirstImpression,
        ),
        (view().model_copy(update={"viewport": (1440, 900)}), FirstImpression),
        (
            view("action", goal="Review", history=[{"selector": "private"}]),
            ParticipantAction,
        ),
        (
            view("action", goal="Review", action_feedback="private path"),
            ParticipantAction,
        ),
        (
            view("interview", goal="Review", action_feedback=inference.FORMAT_FEEDBACK),
            Interview,
        ),
        (view(), ParticipantAction),
    ],
)
def test_both_providers_reject_non_public_views_before_dispatch(
    packet, output, wire, monkeypatch
):
    async def forbidden(*args, **kwargs):
        pytest.fail("SDK dispatch before public-view validation")

    monkeypatch.setattr(agents, "run_worker", forbidden)
    for provider in (inference.SDK(version=3), inference.Fireworks(TOKEN)):
        with pytest.raises(ValueError):
            asyncio.run(provider.invoke(packet, output, 128, model=MODEL))
    assert not wire[0]


def test_duplicate_provider_receipt_holds_second_reservation(tmp_path):
    import time

    from design_loop import config, controller
    from design_loop.adapters import build, participant
    from design_loop.storage import Ledger, new_id

    class Repeated:
        async def invoke(self, *args, model):
            return agents.ModelCall(IMPRESSION, model, 60, 40, "same-id")

    profile = build.ROOT / "examples/profile"
    settings = participant.ModelSettings(MODEL, 1000, "1", "1")
    cfg = config.RunConfig(
        limits=config.Limits(cost_limit_usd=1, max_output_tokens_per_call=500)
    )
    with Ledger(tmp_path) as ledger:
        project = ledger.create_project("duplicate")
        with ledger.lease(project) as token:
            rid = controller.create(
                ledger,
                token,
                project,
                new_id(),
                {},
                config.load_brief(profile / "brief.yaml"),
                cfg,
                config.load_study(profile / "study.yaml", cfg),
            )
            with ledger.transaction() as db:
                doc = ledger.latest_document(rid, "study", "initial")["id"]
                job = ledger.queue_job(
                    db, rid, "participant.attempt", "participant", doc
                )
                ledger.claim_job(db, rid, job, "participant")
            calls = participant.Calls(
                ledger,
                rid,
                job,
                cfg.limits,
                "INITIALIZED",
                token,
                project,
                time.monotonic() + 10,
                provider=Repeated(),
                settings=settings,
            )
            assert calls.call(view(), FirstImpression) == IMPRESSION
            with pytest.raises(inference.InferenceError, match="receipt"):
                calls.call(view(), FirstImpression)
            assert [
                row[0]
                for row in ledger.conn.execute(
                    "SELECT status FROM charges ORDER BY rowid"
                )
            ] == ["settled", "unknown"]
            assert ledger.get_run(rid)["spent"] == 100
            assert ledger.get_run(rid)["reserved"] == 1500
