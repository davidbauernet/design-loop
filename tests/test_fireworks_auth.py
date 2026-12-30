"""Read-only preflight checks with a fake HTTPS peer and synthetic tokens."""

import base64
import json
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from design_loop.adapters import fireworks_auth as auth

MODEL = "accounts/fireworks/models/vision-test"
TOKEN = "ephemeral-fireworks-canary"
HOST = "pipelines.actions.githubusercontent.com"
URL = f"https://{HOST}/oidc?api-version=2"


def subject(**changes):
    claims = {
        "iss": "https://token.actions.githubusercontent.com",
        "aud": "https://api.fireworks.ai",
        "environment": "fireworks-inference",
        "repository": "davidbauernet/design-loop",
        "event_name": "workflow_dispatch",
        "ref": "refs/heads/phase7-inference",
        "workflow_ref": auth.WORKFLOW,
        "sha": "b" * 40,
        "run_id": "123",
        "run_attempt": "1",
        "exp": 1001,
    } | changes
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"header.{payload}.signature-canary"


@pytest.fixture
def peer(monkeypatch):
    for name, value in {
        "GITHUB_ACTIONS": "true",
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REF": "refs/heads/phase7-inference",
        "GITHUB_REPOSITORY": "davidbauernet/design-loop",
        "GITHUB_WORKFLOW_REF": auth.WORKFLOW,
        "GITHUB_SHA": "b" * 40,
        "GITHUB_RUN_ID": "123",
        "GITHUB_RUN_ATTEMPT": "1",
        "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "github-canary",
        "ACTIONS_ID_TOKEN_REQUEST_URL": URL,
        "FIREWORKS_API_KEY": "long-lived-canary",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(auth.time, "time", lambda: 1000)
    model = {
        "id": MODEL,
        "input_modalities": ["text", "image"],
        "context_length": 131072,
        "output_modalities": ["text"],
        "pricing": [
            {
                "sku": "LLM input tokens (uncached)",
                "unit": "1M tokens",
                "amount": "0.3",
            },
            {"sku": "LLM output tokens", "unit": "1M tokens", "amount": "1.50"},
        ],
        "description": TOKEN,
    }
    calls = []
    replies = [
        {"value": subject()},
        {"access_token": TOKEN, "expires_in": 3600},
        {"data": [{"id": MODEL}]},
        {"data": [model]},
    ]

    class HTTPS:
        def __init__(self, host, timeout):
            assert 0 < timeout <= 30
            self.host = host

        def request(self, method, path, body, headers):
            calls.append((self.host, method, path, headers.get("Authorization"), body))

        def getresponse(self):
            data = replies.pop(0)
            if isinstance(data, Exception):
                raise data
            if isinstance(data, int):
                return nullcontext(SimpleNamespace(status=data))
            raw = data if isinstance(data, bytes) else json.dumps(data).encode()
            return nullcontext(
                SimpleNamespace(status=200, read=lambda limit: raw[:limit])
            )

        def close(self):
            pass

    monkeypatch.setattr(auth, "HTTPSConnection", HTTPS)
    return calls, replies


def test_only_exchange_and_read_only_api_calls(peer, capsys):
    calls, replies = peer
    rows = replies[-1]["data"]
    rows.extend(
        [
            rows[0] | {"service_tier": "priority"},
            rows[0] | {"usage_identifier": "other"},
            rows[0] | {"input_modalities": ["text"]},
            rows[0] | {"id": MODEL + "-unavailable"},
        ]
    )
    assert auth.main() == 0
    output = capsys.readouterr()
    assert not output.err
    assert "canary" not in output.out
    assert json.loads(output.out.splitlines()[-1]) == {
        "vision_usd_per_million_tokens": {
            MODEL: {"input": "0.3", "output": "1.50", "context_length": 131072}
        }
    }
    assert len(calls) == 4
    assert calls[0] == (
        HOST,
        "GET",
        "/oidc?api-version=2&audience=https%3A%2F%2Fapi.fireworks.ai",
        "Bearer github-canary",
        None,
    )
    assert calls[1][:4] == (
        "api.fireworks.ai",
        "POST",
        "/inference/v1/oauth/token",
        None,
    )
    assert json.loads(calls[1][4]) == {
        "identity_provider_id": "accounts/davidbauernet/workloadIdentityBindings/design-loop-github",
        "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange",
        "subject_token_type": "urn:ietf:params:oauth:token-type:jwt",
        "subject_token": subject(),
    }
    assert calls[2:] == [
        ("api.fireworks.ai", "GET", path, "Bearer " + TOKEN, None)
        for path in ("/inference/v1/models", "/v1/serverless/models")
    ]


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("GITHUB_ACTIONS", "false"),
        ("GITHUB_EVENT_NAME", "pull_request"),
        ("GITHUB_REPOSITORY", "someone/fork"),
        ("GITHUB_REF", "refs/heads/phase5-archives"),
        ("GITHUB_REF", "refs/heads/phase4.5-fireworks"),
        ("GITHUB_WORKFLOW_REF", "another-dispatch"),
        ("GITHUB_SHA", ""),
        ("GITHUB_RUN_ID", "0"),
        ("GITHUB_RUN_ATTEMPT", ""),
        ("ACTIONS_ID_TOKEN_REQUEST_TOKEN", ""),
        ("ACTIONS_ID_TOKEN_REQUEST_URL", URL + "&audience=other"),
        ("ACTIONS_ID_TOKEN_REQUEST_URL", f"https://{HOST}.invalid/oidc"),
        ("ACTIONS_ID_TOKEN_REQUEST_URL", f"https://{HOST}@invalid/oidc"),
        ("ACTIONS_ID_TOKEN_REQUEST_URL", f"http://{HOST}/oidc"),
    ],
)
def test_denied_context_makes_no_requests(peer, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(auth.AuthError):
        auth.authenticate()
    assert not peer[0]


@pytest.mark.parametrize(
    "jwt",
    [
        "malformed",
        subject(environment="development"),
        subject(iss="untrusted"),
        subject(aud="https://example.org"),
        subject(repository="other/repo"),
        subject(event_name="push"),
        subject(ref="refs/tags/phase7-inference"),
        subject(exp=1000),
        subject(workflow_ref="another-dispatch"),
        subject(sha="c" * 40),
        subject(run_id="234"),
        subject(run_attempt="2"),
    ],
)
def test_invalid_claims_prevent_exchange(peer, jwt):
    calls, replies = peer
    replies[0] = {"value": jwt}
    with pytest.raises(auth.AuthError):
        auth.authenticate()
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("step", "failure"),
    [
        (0, 302),
        (0, OSError("github-canary")),
        (1, 401),
        (1, b"secret-canary"),
        (1, b" " * 65537),
        (1, {"access_token": TOKEN, "expires_in": False}),
        (1, {"access_token": TOKEN, "expires_in": 0}),
        (1, {"access_token": TOKEN + "\n", "expires_in": 30}),
        (2, 403),
        (2, {"data": []}),
        (3, 503),
    ],
)
def test_fail_closed_with_sanitized_diagnostics(peer, capsys, step, failure):
    calls, replies = peer
    replies[step] = failure
    assert auth.main() == 1
    assert len(calls) == step + 1
    captured = capsys.readouterr()
    assert captured.err and "canary" not in captured.err + captured.out


def test_authentication_does_not_depend_on_pricing(peer):
    assert auth.authenticate() == TOKEN
    assert len(peer[0]) == 3


def test_check_current_model_and_rates(peer):
    _, replies = peer
    del replies[:2]
    assert auth.verify_model(TOKEN, MODEL, "0.30", "1.5") == 131072


@pytest.mark.parametrize("context", [True, 0, None, "unknown"])
def test_reject_unknown_or_invalid_context(peer, context):
    _, replies = peer
    del replies[:2]
    replies[1]["data"][0]["context_length"] = context
    with pytest.raises(auth.AuthError, match="context length"):
        auth.verify_model(TOKEN, MODEL, "0.30", "1.5")


@pytest.mark.parametrize(
    "change", ["model", "unit", "text", "duplicate", "input", "output"]
)
def test_no_inference_with_unverified_model_or_price(peer, change):
    _, replies = peer
    del replies[:2]
    rows = replies[1]["data"]
    if change == "model":
        replies[0]["data"][0]["id"] += "-different"
    elif change == "unit":
        rows[0]["pricing"][0]["unit"] = "1K tokens"
    elif change == "text":
        rows[0]["input_modalities"] = ["text"]
    elif change == "duplicate":
        rows.append(rows[0])
    with pytest.raises(auth.AuthError):
        auth.verify_model(
            TOKEN,
            MODEL,
            "0.31" if change == "input" else "0.3",
            "0.9" if change == "output" else "1.5",
        )
