"""GitHub Actions workload federation and read-only Fireworks preflight.

This file runs directly with isolated Python, before any project dependencies
are needed. Credentials stay in memory in the trusted process.
"""

import base64
import json
import math
import os
import re
import sys
import time
from decimal import Decimal
from http.client import HTTPException, HTTPSConnection
from urllib.parse import parse_qs, urlencode, urlsplit

REPOSITORY = "davidbauernet/design-loop"
REF = "refs/heads/phase7-inference"
WORKFLOW = f"{REPOSITORY}/.github/workflows/sandbox-verification.yml@{REF}"
ENVIRONMENT = "fireworks-inference"
AUDIENCE = "https://api.fireworks.ai"
BINDING = "accounts/davidbauernet/workloadIdentityBindings/design-loop-github"
TOKEN_URL = AUDIENCE + "/inference/v1/oauth/token"
MODELS_URL = AUDIENCE + "/inference/v1/models"
PRICES_URL = AUDIENCE + "/v1/serverless/models"


class AuthError(RuntimeError):
    """Only fixed diagnostics may leave the authentication boundary."""


def _request(stage, url, *, bearer=None, payload=None, limit=65536):
    # No redirects, retries, ambient API keys, or provider response text in errors.
    target = urlsplit(url)
    headers = {"Accept": "application/json"}
    if bearer:
        headers["Authorization"] = "Bearer " + bearer
    body = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload).encode()
    conn = HTTPSConnection(target.hostname, timeout=15)
    try:
        path = target.path + ("?" + target.query if target.query else "")
        conn.request("POST" if body else "GET", path, body, headers)
        with conn.getresponse() as response:
            if response.status != 200:
                raise AuthError(f"{stage} failed (HTTP {response.status})")
            data = response.read(limit + 1)
            if len(data) <= limit:
                result = json.loads(data)
                if isinstance(result, dict):
                    return result
    except (HTTPException, OSError, ValueError, RecursionError):
        pass
    finally:
        conn.close()
    raise AuthError(f"{stage} failed or returned an invalid response")


def _subject_token():
    sha = os.getenv("GITHUB_SHA", "")
    run_id = os.getenv("GITHUB_RUN_ID", "")
    attempt = os.getenv("GITHUB_RUN_ATTEMPT", "")
    if (
        os.getenv("GITHUB_ACTIONS") != "true"
        or os.getenv("GITHUB_REPOSITORY") != REPOSITORY
        or os.getenv("GITHUB_REF") != REF
        or os.getenv("GITHUB_EVENT_NAME") != "workflow_dispatch"
        or os.getenv("GITHUB_WORKFLOW_REF") != WORKFLOW
        or not re.fullmatch(r"[0-9a-f]{40}", sha)
        or not re.fullmatch(r"[1-9][0-9]*", run_id)
        or not re.fullmatch(r"[1-9][0-9]*", attempt)
    ):
        raise AuthError(
            "Fireworks requires a manual dispatch on the authorized repository branch"
        )
    url = os.getenv("ACTIONS_ID_TOKEN_REQUEST_URL", "")
    bearer = os.getenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
    if not bearer or not re.fullmatch(
        r"https://(?:[a-zA-Z0-9-]+\.)*actions\.githubusercontent\.com/[^#\s]*", url
    ):
        raise AuthError("Missing or invalid GitHub Actions OIDC configuration")
    if "audience" in parse_qs(urlsplit(url).query, keep_blank_values=True):
        raise AuthError("Unexpected audience in GitHub Actions OIDC URL")
    url += ("&" if "?" in url else "?") + urlencode({"audience": AUDIENCE})
    jwt = _request("GitHub OIDC", url, bearer=bearer).get("value")

    # Reject context mistakes locally. Only Fireworks verifies the signature
    # and authorizes this identity against the service account binding.
    expected = {
        "iss": "https://token.actions.githubusercontent.com",
        "aud": AUDIENCE,
        "repository": REPOSITORY,
        "ref": REF,
        "event_name": "workflow_dispatch",
        "environment": ENVIRONMENT,
        "workflow_ref": WORKFLOW,
        "sha": sha,
        "run_id": run_id,
        "run_attempt": attempt,
    }
    if isinstance(jwt, str) and re.fullmatch(r"[\w-]+\.[\w-]+\.[\w-]+", jwt, re.ASCII):
        try:
            claims = json.loads(base64.urlsafe_b64decode(jwt.split(".")[1] + "==="))
            if (
                isinstance(claims, dict)
                and all(claims.get(k) == v for k, v in expected.items())
                and type(claims.get("exp")) is int
                and claims["exp"] > time.time()
            ):
                return jwt
        except (ValueError, RecursionError):
            pass
    raise AuthError("GitHub OIDC token expired or did not match the required context")


def _authenticate():
    """Exchange the OIDC token and verify access without invoking any model."""
    # Same JSON grant as fireworks-ai's workload_identity client. The binding
    # selects service account design-loop. No long-lived API key fallback.
    grant = {
        "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange",
        "subject_token_type": "urn:ietf:params:oauth:token-type:jwt",
        "subject_token": _subject_token(),
        "identity_provider_id": BINDING,
    }
    result = _request("Fireworks exchange", TOKEN_URL, payload=grant)
    token, ttl = result.get("access_token"), result.get("expires_in")
    if (
        not isinstance(token, str)
        or not re.fullmatch(r"[!-~]+", token)
        or type(ttl) not in (float, int)
        or not 0 < ttl < math.inf
    ):
        raise AuthError("Invalid Fireworks access token or lifetime")
    return token, _available(token)


def _available(token):
    return {m["id"] for m in _models("Fireworks access check", MODELS_URL, token)}


def authenticate() -> str:
    """Return a verified ephemeral credential only to the trusted caller."""
    token, _ = _authenticate()
    return token


def _models(stage, url, token):
    data = _request(stage, url, bearer=token, limit=4_000_000).get("data")
    if (
        not isinstance(data, list)
        or not data
        or not all(
            isinstance(m, dict) and isinstance(m.get("id"), str) and m["id"]
            for m in data
        )
    ):
        raise AuthError(f"{stage} did not return a model list")
    return data


def _price(row, sku):
    prices = row.get("pricing")
    if isinstance(prices, list):
        matches = [p for p in prices if isinstance(p, dict) and p.get("sku") == sku]
        if len(matches) == 1 and matches[0].get("unit") == "1M tokens":
            amount = matches[0].get("amount")
            if isinstance(amount, str) and re.fullmatch(r"\d+(?:\.\d+)?", amount):
                return amount
    return None


def _vision_prices(token, available):
    """List only default serverless vision models. Unknown rates stay unknown."""
    prices = {}
    for row in _models("Fireworks pricing", PRICES_URL, token):
        model = row["id"]
        inputs, outputs = row.get("input_modalities"), row.get("output_modalities")
        if (
            model not in available
            or token in model
            or not re.fullmatch(
                r"accounts/fireworks/models/[A-Za-z0-9][A-Za-z0-9._-]{0,127}", model
            )
            or row.get("service_tier")
            or row.get("usage_identifier")
            or not isinstance(inputs, list)
            or not isinstance(outputs, list)
            or "image" not in inputs
            or "text" not in outputs
        ):
            continue
        if model in prices:
            raise AuthError("Ambiguous default Fireworks model pricing")
        context = row.get("context_length")
        prices[model] = {
            "context_length": context if type(context) is int and context > 0 else None,
            "input": _price(row, "LLM input tokens (uncached)"),
            "output": _price(row, "LLM output tokens"),
        }
    if not prices:
        raise AuthError("No default serverless vision models listed")
    return prices


def verify_model(token: str, model: str, input_rate: str, output_rate: str) -> int:
    """Verify exact prices and return the advertised context length for reservation."""
    rates = _vision_prices(token, _available(token)).get(model)
    if not rates:
        raise AuthError("Selected model is not listed for serverless vision")
    for kind, rate in (("input", input_rate), ("output", output_rate)):
        if (
            not rates[kind]
            or not isinstance(rate, str)
            or not re.fullmatch(r"\d+(?:\.\d+)?", rate)
            or Decimal(rate) <= 0
            or Decimal(rate) != Decimal(rates[kind])
        ):
            raise AuthError("Selected rates do not match Fireworks pricing")
    if not rates["context_length"]:
        raise AuthError("Selected model has no verified context length")
    return rates["context_length"]


def main() -> int:
    try:
        token, available = _authenticate()
        print(
            "Fireworks exchange and authenticated model listing succeeded.", flush=True
        )
        print(
            json.dumps(
                {"vision_usd_per_million_tokens": _vision_prices(token, available)},
                sort_keys=True,
            )
        )
    except AuthError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
