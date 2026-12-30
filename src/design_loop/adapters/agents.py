"""Tool-free, schema-constrained role calls through the Agents SDK."""

import asyncio
import base64
import json
import os
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import Field

from ..models import Record
from .paper import digest

ROOT = Path(__file__).resolve().parents[3]
ROLES = {
    "controller",
    "designer",
    "engineer",
    "generator",
    "qa",
    "participant",
    "researcher",
}
MAX_TEXT_BYTES = 64_000
MAX_IMAGE_BYTES = 4_000_000


def instructions(role, *, version=1):
    if role not in ROLES:
        raise ValueError("unknown role")
    if type(version) is not int or version not in (1, 3):
        raise ValueError("unknown prompt version")
    names = [role] if role == "participant" else ["shared", role]
    return "\n".join(
        (ROOT / "prompts" / f"{name}.v{version}.md").read_text(encoding="utf-8")
        for name in names
    )


def revisions(*, version=1):
    return {role: digest(instructions(role, version=version)) for role in sorted(ROLES)}


class View(Record):
    profile: str
    device: str
    stage: Literal["impression", "action", "interview"]
    image: str = Field(
        pattern=r"^data:image/png;base64,[A-Za-z0-9+/=]+$", max_length=MAX_IMAGE_BYTES
    )
    goal: str | None = None
    inputs: dict[str, str] | None = None
    viewport: tuple[int, int] | None = None
    history: list[dict[str, str]] | None = None
    action_feedback: str | None = None


def public_input(view: View):
    if view.stage == "impression":
        if any(
            value is not None
            for value in (view.goal, view.inputs, view.history, view.action_feedback)
        ):
            raise ValueError("task information is private until first impression")
    elif not view.goal:
        raise ValueError("the participant requires a public goal")
    packet = view.model_dump_json(exclude={"image"}, exclude_none=True)
    if len(packet.encode()) > MAX_TEXT_BYTES:
        raise ValueError("participant packet exceeds its text limit")
    return [
        {
            "role": "user",
            "content": [
                {"type": "input_text", "text": packet},
                {"type": "input_image", "image_url": view.image, "detail": "high"},
            ],
        }
    ]


@dataclass(frozen=True)
class ModelCall:
    output: Record
    model: str
    input_tokens: int
    output_tokens: int
    response_id: str | None


def model_for_role(role: str, *, model: str | None = None) -> str:
    """Prefer an explicitly pinned model, then a role override, then the shared default."""
    if role not in ROLES:
        raise ValueError("unknown role")
    if model is None:
        model = os.getenv(
            f"DESIGN_LOOP_{role.upper()}_MODEL", os.getenv("DESIGN_LOOP_MODEL")
        )
    if not model or not model.strip() or model != model.strip():
        raise ValueError(f"configure a model for {role}")
    return model


async def _sdk_call(role, payload, output_type, max_tokens, model, *, version=1):
    from agents import Agent, ModelSettings, RunConfig, Runner
    from agents.models.openai_provider import OpenAIProvider
    from openai import AsyncOpenAI

    agent = Agent(
        name=role,
        instructions=instructions(role, version=version),
        tools=[],
        output_type=output_type,
        model=model,
        model_settings=ModelSettings(
            max_tokens=max_tokens, store=False, preserve_raw_usage=True
        ),
    )
    async with AsyncOpenAI(max_retries=0) as client:
        result = await Runner.run(
            agent,
            input=payload,
            max_turns=1,
            run_config=RunConfig(
                tracing_disabled=True,
                model_provider=OpenAIProvider(openai_client=client, use_responses=True),
            ),
        )
    responses = result.raw_responses
    if (
        len(responses) != 1
        or responses[0].raw_usage is None
        or responses[0].usage.requests != 1
        or responses[0].usage.input_tokens <= 0
        or responses[0].usage.output_tokens <= 0
    ):
        raise RuntimeError("provider did not substantiate single-request usage")
    response = responses[0]
    return ModelCall(
        output_type.model_validate(result.final_output),
        model,
        response.usage.input_tokens,
        response.usage.output_tokens,
        response.response_id or response.request_id,
    )


async def run_worker(
    role, packet, output_type, max_tokens=4096, *, model=None, version=1
):
    """Run one bounded call and return typed output plus billable usage."""
    if role == "participant":
        payload = public_input(View.model_validate(packet))
    else:
        payload = packet if isinstance(packet, str) else json.dumps(packet)
        if len(payload.encode()) > MAX_TEXT_BYTES:
            raise ValueError("role packet exceeds its text limit")
    return await _sdk_call(
        role,
        payload,
        output_type,
        max_tokens,
        model_for_role(role, model=model),
        version=version,
    )


class VisionProbe(Record):
    color: Literal["red", "blue", "green"]


def _probe_image(color):
    def chunk(name, data):
        return (
            struct.pack(">I", len(data))
            + name
            + data
            + struct.pack(">I", zlib.crc32(name + data))
        )

    rgb = {"red": b"\xff\0\0", "blue": b"\0\0\xff", "green": b"\0\xff\0"}
    image = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 64, 64, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress((b"\0" + rgb[color] * 64) * 64))
        + chunk(b"IEND", b"")
    )
    return "data:image/png;base64," + base64.b64encode(image).decode()


def probe_sdk(*, model=None, timeout=45):
    """Exercise authentication, vision, strict output and usage with a public test image."""
    from secrets import choice

    from agents.exceptions import AgentsException
    from openai import OpenAIError

    model = model or os.environ.get("DESIGN_LOOP_MODEL")
    if not model:
        return {"available": False, "reason": "set DESIGN_LOOP_MODEL"}
    color = choice(("red", "blue", "green"))
    packet = View(
        profile="For this capability check, identify the solid color in the viewport.",
        device="desktop",
        stage="impression",
        image=_probe_image(color),
    )

    async def probe():
        return await asyncio.wait_for(
            run_worker("participant", packet, VisionProbe, 512, model=model), timeout
        )

    try:
        result = asyncio.run(probe())
    except (AgentsException, OpenAIError, OSError, RuntimeError, ValueError) as error:
        return {
            "available": False,
            "model": model,
            "reason": f"vision and structured-output probe failed ({type(error).__name__})",
        }
    return {
        "available": result.output.color == color,
        "model": model,
        "vision": result.output.color == color,
        "structured_output": True,
        "usage": {
            "input_tokens": result.input_tokens,
            "output_tokens": result.output_tokens,
        },
    }
