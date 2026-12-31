"""One-shot authoring requests. The controller supplies role and lease authority."""

from __future__ import annotations

import json
import math
import shutil
import subprocess
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .canvas import CanvasManifest, Key, Position
from .contracts import ClarificationRequest, InteractionSpec
from .models import Record, Text

MAX_REQUEST_BYTES = 64 * 1024
MAX_PACKET_BYTES = 1024 * 1024
CLIENT = Path(__file__).with_suffix(".mjs")

ROLE_OPERATIONS = {
    "designer": ("canvas.arrange", "design.submit", "clarification.answer"),
    "engineer": ("prototype.submit", "clarification.ask"),
}


class Decision(Record):
    destination: Text
    rationale: Text


class Handoff(Record):
    design_ref: Text
    spec_ref: Text
    resolution_ref: Text
    check: Text


DOCUMENTS = {
    "design.submit": InteractionSpec,
    "prototype.submit": Handoff,
    "clarification.ask": ClarificationRequest,
    "clarification.answer": Decision,
}


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _Arrange(_Args):
    frame_id: Key
    x: Position
    y: Position


class _Document(_Args):
    document: dict[str, Any]


class _Answer(_Document):
    key: Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9._-]{0,79}$")]


ARGS = {
    "canvas.arrange": _Arrange,
    "design.submit": _Document,
    "prototype.submit": _Document,
    "clarification.ask": _Document,
    "clarification.answer": _Answer,
}


@dataclass(frozen=True)
class JobRequest:
    """Validated syntax. A controller must still check the lease and domain payload."""

    version: Literal[1]
    op: str
    args: dict


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate job request field")
        result[key] = value
    return result


def _finite_number(source: str) -> float:
    value = float(source)
    if not math.isfinite(value):
        raise ValueError("nonfinite number in job request")
    return value


def parse_request(raw: bytes, *, role: str) -> JobRequest:
    """Accept one complete UTF-8 JSON line from the controller's job channel."""
    if role not in ROLE_OPERATIONS:
        raise ValueError("unsupported authoring role")
    if len(raw) > MAX_REQUEST_BYTES:
        raise ValueError("job request exceeds the byte limit")
    if not raw.endswith(b"\n") or raw.count(b"\n") != 1:
        raise ValueError("job channel must return one newline-terminated request")
    try:
        request = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique_keys,
            parse_float=_finite_number,
            parse_constant=_finite_number,
        )
        json.dumps(request, ensure_ascii=False).encode("utf-8")
    except (ValueError, RecursionError) as exc:
        raise ValueError("invalid JSON job request") from exc
    if (
        not isinstance(request, dict)
        or set(request) != {"version", "op", "args"}
        or type(request["version"]) is not int
        or request["version"] != 1
    ):
        raise ValueError("invalid job request envelope")
    op = request["op"]
    if not isinstance(op, str) or op not in ROLE_OPERATIONS[role]:
        raise ValueError("operation outside the assigned job role")
    args = ARGS[op].model_validate(request["args"]).model_dump()
    return JobRequest(version=1, op=op, args=args)


def _argument_schema(op: str) -> dict:
    schema = ARGS[op].model_json_schema()
    if op in DOCUMENTS:
        schema["properties"]["document"] = DOCUMENTS[op].model_json_schema()
    return schema


def request_schema(role: str) -> dict:
    """Return the allowed request schemas for this worker role."""
    if role not in ROLE_OPERATIONS:
        raise ValueError("unsupported authoring role")
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "oneOf": [
            {
                "type": "object",
                "properties": {
                    "version": {"type": "integer", "const": 1},
                    "op": {"const": op},
                    "args": _argument_schema(op),
                },
                "required": ["version", "op", "args"],
                "additionalProperties": False,
            }
            for op in ROLE_OPERATIONS[role]
        ],
    }


def write_packet(path: Path, packet: dict) -> str:
    """Write only the approved canvas projection and local authoring capabilities."""
    if set(packet) != {"role", "canvas"} or not isinstance(packet["role"], str):
        raise ValueError("job packet requires only role and canvas")
    role = packet["role"]
    schemas = request_schema(role)
    canvas = CanvasManifest.model_validate(packet["canvas"])
    data = json.dumps(
        {
            "role": role,
            "canvas": canvas.model_dump(mode="json"),
            "request_limit": MAX_REQUEST_BYTES,
            "schema": schemas,
        },
        separators=(",", ":"),
    ).encode("utf-8")
    if len(data) > MAX_PACKET_BYTES:
        raise ValueError("approved job inputs exceed the byte limit")
    with path.open("xb") as stream:
        stream.write(data)
    return role


def run_fixture_cli(packet: dict, argv: Sequence[str], *, workspace: Path) -> bytes:
    """Run the fixed client against trusted local fixture files, without a shell."""
    node = shutil.which("node")
    if not node:
        raise RuntimeError("Node is required for the offline authoring fixture")
    with tempfile.TemporaryDirectory(prefix="design-loop-job-input-") as scratch:
        input_file = Path(scratch) / "job.json"
        write_packet(input_file, packet)
        result = subprocess.run(
            [str(Path(node).resolve()), str(CLIENT), str(input_file), *argv],
            cwd=workspace,
            env={},
            capture_output=True,
            timeout=5,
            check=False,
        )
    if result.returncode:
        raise ValueError(result.stderr.decode("utf-8", "replace").strip())
    return result.stdout


def run_fixture(packet: dict, argv: Sequence[str], *, workspace: Path) -> JobRequest:
    """Parse a trusted local fixture invocation through the real request decoder."""
    stdout = run_fixture_cli(packet, argv, workspace=workspace)
    return parse_request(stdout, role=packet["role"])
