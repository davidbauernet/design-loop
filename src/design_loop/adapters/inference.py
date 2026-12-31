"""Single-request, tool-free participant inference. The controller owns retries and costs."""

import base64
import json
import re
from dataclasses import dataclass
from typing import Protocol

import httpx2

from ..evaluation import FirstImpression, Interview
from ..models import ParticipantAction, Record
from . import agents


class InferenceProvider(Protocol):
    async def invoke(
        self,
        view: agents.View,
        output_type: type[Record],
        max_tokens: int,
        *,
        model: str,
    ) -> agents.ModelCall: ...


@dataclass(frozen=True)
class SDK:
    """Use the original SDK prompt by default. Workspaces pin version 3."""

    version: int = 1

    def __post_init__(self):
        if type(self.version) is not int or self.version not in (1, 3):
            raise ValueError("unsupported participant prompt version")

    async def invoke(self, view, output_type, max_tokens, *, model):
        from agents import ModelBehaviorError
        from openai import APIConnectionError, APIStatusError

        view = validate_request(view, output_type, max_tokens)
        kwargs = {"version": self.version} if self.version != 1 else {}
        try:
            return await agents.run_worker(
                "participant", view, output_type, max_tokens, model=model, **kwargs
            )
        except ModelBehaviorError:
            if self.version == 3:
                # No usage receipt exists to settle a protocol retry.
                raise InferenceError("unverified SDK participant response") from None
            raise ProtocolError("invalid SDK participant response") from None
        except APIConnectionError:
            raise InferenceError("SDK transport failed", transient=True) from None
        except APIStatusError as error:
            status = error.status_code
            raise InferenceError(
                "SDK request failed",
                status_code=status,
                transient=status in (408, 429) or status >= 500,
                rejected=400 <= status < 500 and status not in (408, 409),
                retry_after=error.response.headers.get("retry-after", ""),
            ) from None


class InferenceError(RuntimeError):
    """No reliable usage receipt. Never include provider bodies or request headers."""

    def __init__(
        self,
        message,
        *,
        status_code=None,
        transient=False,
        rejected=False,
        retry_after="",
    ):
        super().__init__(message)
        self.status_code = status_code
        self.transient = transient
        self.rejected = rejected
        self.retry_after = retry_after


@dataclass(frozen=True)
class Usage:
    model: str
    input_tokens: int
    output_tokens: int
    response_id: str


class ProtocolError(ValueError):
    """A malformed action can be repaired once with generic feedback."""


class InvalidOutput(ProtocolError):
    """A billable response failed validation. Settle usage before requesting repair."""

    def __init__(self, usage: Usage):
        super().__init__("invalid structured participant response")
        self.usage = usage


FORMAT_FEEDBACK = (
    "Return one action with its required arguments. Use the current viewport."
)
VIEWPORT_FEEDBACK = "Choose CSS coordinates inside the current viewport."
BROWSER_FEEDBACK = "The browser rejected that action. Use the current viewport and follow the allowed action rules."

_CHAT = "https://api.fireworks.ai/inference/v1/chat/completions"
_OUTPUTS = {
    "impression": FirstImpression,
    "action": ParticipantAction,
    "interview": Interview,
}
_MAX_RESPONSE_BYTES = 1_000_000


def validate_model(model: str) -> str:
    if not isinstance(model, str) or not re.fullmatch(
        r"accounts/fireworks/models/[A-Za-z0-9][A-Za-z0-9._-]{0,127}", model
    ):
        raise ValueError("expected a canonical Fireworks serverless model ID")
    return model


def validate_request(view, output_type, max_tokens):
    """Validate the same disclosure boundary for both provider transports."""
    if type(max_tokens) is not int or max_tokens < 1:
        raise ValueError("expected a positive output token limit")
    # Check the actual bytes being projected, including copied Pydantic views.
    view = agents.View.model_validate(view.model_dump())
    if _OUTPUTS[view.stage] is not output_type:
        raise ValueError("wrong participant output type for this stage")
    if view.action_feedback is not None and (
        view.stage != "action"
        or view.action_feedback
        not in (FORMAT_FEEDBACK, VIEWPORT_FEEDBACK, BROWSER_FEEDBACK)
    ):
        raise ValueError("unexpected participant feedback")
    if view.history is not None and (
        len(view.history) > 10
        or any(
            set(event) != {"action", "observation", "expectation"}
            for event in view.history
        )
    ):
        raise ValueError("unexpected participant history")
    # A validated data URL can still carry arbitrary bytes or the wrong viewport.
    png = base64.b64decode(view.image.split(",", 1)[1], validate=True)
    if (
        not png.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
        or len(png) < 24
        or view.viewport is not None
        and view.viewport
        != (int.from_bytes(png[16:20], "big"), int.from_bytes(png[20:24], "big"))
    ):
        raise ValueError("invalid participant viewport image")
    return view


def _payload(view, output_type, max_tokens, model, *, instructions=None):
    validate_model(model)
    view = validate_request(view, output_type, max_tokens)
    text, image = agents.public_input(view)[0]["content"]
    schema = output_type.model_json_schema()
    # Unused action arguments are explicitly null in the v3 prompt.
    schema["required"] = list(schema["properties"])
    for field in schema["properties"].values():
        field.pop("default", None)
    if instructions is None:
        instructions = agents.instructions("participant", version=3)
    return {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": instructions
                + "\nReturn a single JSON object matching the response schema.",
            },
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": text["text"]},
                    {
                        "type": "image_url",
                        "image_url": {"url": image["image_url"], "detail": "high"},
                    },
                ],
            },
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": output_type.__name__,
                "strict": True,
                "schema": schema,
            },
        },
        "max_tokens": max_tokens,
        "temperature": 0,
        "stream": False,
    }


def _unique(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate JSON field")
    return fields


def _parse(raw, output_type, model, token):
    try:
        body = json.loads(raw, object_pairs_hook=_unique)
        ref = body["id"]
        counts = body["usage"]
        prompt, completion = counts["prompt_tokens"], counts["completion_tokens"]
        if (
            body["model"] != model
            or not re.fullmatch(r"[A-Za-z0-9._:-]{1,256}", ref)
            or token in ref
            or any(
                type(n) is not int or not 0 < n < 2**63 for n in (prompt, completion)
            )
            or type(counts["total_tokens"]) is not int
            or counts["total_tokens"] != prompt + completion
        ):
            raise ValueError
    except (ValueError, KeyError, TypeError, RecursionError):
        raise InferenceError(
            "missing or inconsistent Fireworks usage receipt"
        ) from None

    try:
        [choice] = body["choices"]
        message = choice["message"]
        if (
            choice["finish_reason"] != "stop"
            or message["role"] != "assistant"
            or message.get("tool_calls")
            or message.get("function_call")
            or message.get("refusal")
        ):
            raise ValueError
        fields = json.loads(message["content"], object_pairs_hook=_unique)
        output = output_type.model_validate(fields, strict=True)
        if (
            output.model_fields_set != set(output_type.model_fields)
            or token in output.model_dump_json()
        ):
            raise ValueError
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise InvalidOutput(Usage(model, prompt, completion, ref)) from None
    return agents.ModelCall(output, model, prompt, completion, ref)


class Fireworks:
    """Use an exchanged bearer in memory, with a fresh client for each call."""

    def __init__(self, token: str, *, retry_throttles=False):
        if not isinstance(token, str) or not re.fullmatch(r"[!-~]+", token):
            raise ValueError("expected a Fireworks bearer token")
        self._token = token
        self._retry_throttles = retry_throttles
        # Pin one immutable prompt across every call in the authorized panel.
        self._instructions = agents.instructions("participant", version=3)
        self.prompt_digest = agents.digest(self._instructions)

    async def invoke(self, view, output_type, max_tokens, *, model, before_send=None):
        headers_started = False

        def check_unsent():
            if headers_started:
                raise InferenceError("unexpected repeat Fireworks request")
            if before_send is not None:
                before_send()

        async def check_dispatch(_request):
            check_unsent()

        async def trace(event, _info):
            # The pinned HTTP/1.1 transport can spend time connecting after
            # the request hook. Fence the first write without exposing headers.
            nonlocal headers_started
            if event == "http11.send_request_headers.started":
                check_unsent()
                headers_started = True

        payload = _payload(
            view, output_type, max_tokens, model, instructions=self._instructions
        )
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Accept-Encoding": "identity",
        }
        data = bytearray()
        try:
            async with (
                httpx2.AsyncClient(
                    timeout=60,
                    follow_redirects=False,
                    trust_env=False,
                    http2=False,
                    event_hooks={"request": [check_dispatch]},
                ) as client,
                client.stream(
                    "POST",
                    _CHAT,
                    headers=headers,
                    json=payload,
                    extensions={"trace": trace},
                ) as response,
            ):
                if response.status_code != 200:
                    # Only an explicit rate-limit rejection is safe to retry.
                    # Keep the one-shot Phase 7 transport conservative.
                    throttle = self._retry_throttles and response.status_code == 429
                    raise InferenceError(
                        "Fireworks inference request failed",
                        status_code=response.status_code,
                        rejected=throttle,
                        transient=throttle,
                        retry_after=response.headers.get("retry-after", "")
                        if throttle
                        else "",
                    )
                if response.headers.get("content-encoding", "identity") != "identity":
                    raise InferenceError("unexpected Fireworks response encoding")
                async for chunk in response.aiter_bytes():
                    if len(data) + len(chunk) > _MAX_RESPONSE_BYTES:
                        raise InferenceError("oversized Fireworks response")
                    data.extend(chunk)
        except (httpx2.HTTPError, httpx2.InvalidURL, httpx2.StreamError, OSError):
            raise InferenceError("Fireworks inference transport failed") from None
        return _parse(data, output_type, model, self._token)
