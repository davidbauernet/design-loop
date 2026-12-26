"""Manifest and position reconciliation for the Penny Truecanvas adapter."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from ..config import default_devices
from ..models import Positive, Record, Text
from ..penny_frames import BY_FIXTURE, Preview

Key = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,79}$")]
Title = Annotated[str, Field(min_length=1, max_length=120)]
MAX_COORDINATE = 2**53 - 1
Position = Annotated[int, Field(strict=True, ge=-MAX_COORDINATE, le=MAX_COORDINATE)]
MAX_SOURCE_BYTES = 1024 * 1024

DEVICES = default_devices()


class CanvasConflict(ValueError):
    """The candidate cannot be reconciled with the current manifest."""


class Board(Record):
    id: Key
    title: Title


class Frame(Record):
    id: Key
    board: Key
    title: Title
    screen: Text
    state: Text
    device: Literal["desktop", "mobile"]
    width: Positive
    height: Positive
    x: Position
    y: Position
    component: Literal["AccountOverview", "PennyFrame"]
    fixture_ref: Text

    @property
    def preview(self) -> Preview:
        return BY_FIXTURE[self.fixture_ref]

    @model_validator(mode="after")
    def viewport_matches_device(self) -> Frame:
        device = DEVICES[self.device]
        if (self.width, self.height) != (device.width, device.height):
            raise ValueError(f"frame {self.id} dimensions do not match {self.device}")
        preview = BY_FIXTURE.get(self.fixture_ref)
        if preview is None or (self.screen, self.state, self.component) != (
            preview.screen,
            preview.state,
            preview.component,
        ):
            raise ValueError(
                f"frame {self.id} has an unregistered screen, state or component"
            )
        return self


class CanvasManifest(Record):
    version: Literal[1]
    boards: tuple[Board, ...] = Field(min_length=1)
    frames: tuple[Frame, ...]

    @field_validator("version", mode="before")
    @classmethod
    def integer_version(cls, version: object) -> object:
        if type(version) is not int:
            raise ValueError("canvas version must be an integer")
        return version

    @model_validator(mode="after")
    def references(self) -> CanvasManifest:
        boards = {board.id for board in self.boards}
        if len(boards) != len(self.boards):
            raise ValueError("duplicate board ID")
        if len({frame.id for frame in self.frames}) != len(self.frames):
            raise ValueError("duplicate frame ID")
        if any(frame.board not in boards for frame in self.frames):
            raise ValueError("frame references an unknown board")
        return self


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate manifest field {key!r}")
        result[key] = value
    return result


def read_manifest(path: Path) -> CanvasManifest:
    with path.open("rb") as stream:
        contents = stream.read(MAX_SOURCE_BYTES + 1)
    if len(contents) > MAX_SOURCE_BYTES:
        raise ValueError("canvas manifest exceeds the size limit")
    return CanvasManifest.model_validate(
        json.loads(contents, object_pairs_hook=_unique_keys)
    )


def _digest(data: object) -> str:
    encoded = json.dumps(
        data, ensure_ascii=False, separators=(",", ":"), sort_keys=True
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def manifest_digest(manifest: CanvasManifest) -> str:
    return _digest(manifest.model_dump(mode="json"))


def layout_digest(manifest: CanvasManifest) -> str:
    return _digest(
        {
            "boards": [board.model_dump(mode="json") for board in manifest.boards],
            "frames": [
                frame.model_dump(
                    include={"id", "board", "title", "x", "y"}, mode="json"
                )
                for frame in manifest.frames
            ],
        }
    )


def render_input_digest(manifest: CanvasManifest) -> str:
    """Identify the manifest's visual inputs. Callers pin code and assets separately."""
    return _digest(
        [
            frame.model_dump(exclude={"board", "title", "x", "y"}, mode="json")
            for frame in sorted(manifest.frames, key=lambda frame: frame.id)
        ]
    )


def generate_canvas(manifest: CanvasManifest, board: str = "current") -> str:
    if not any(record.id == board for record in manifest.boards):
        raise ValueError(f"unknown board {board!r}")
    frames = [frame for frame in manifest.frames if frame.board == board]
    lines = ['import { Canvas, Frame } from "truecanvas";']
    if any(frame.component == "AccountOverview" for frame in frames):
        lines.append('import { OverviewFrame } from "../src/OverviewFrame";')
    if any(frame.component == "PennyFrame" for frame in frames):
        lines.append('import { PennyFrame } from "../src/PennyFrame";')
    lines.extend(
        (
            "",
            "export default function DesignLoopCanvas() {",
            "  return (",
            "    <Canvas>",
        )
    )
    for frame in frames:
        content = (
            "<OverviewFrame />"
            if frame.component == "AccountOverview"
            else f'<PennyFrame preview="{frame.preview.reference}" />'
        )
        lines.extend(
            (
                (
                    f'      <Frame name="{frame.id}" x={{{frame.x}}} y={{{frame.y}}} '
                    f"width={{{frame.width}}} height={{{frame.height}}}>"
                ),
                f"        {content}",
                "      </Frame>",
            )
        )
    lines.extend(("    </Canvas>", "  );", "}", ""))
    return "\n".join(lines)


def reconcile_canvas(
    manifest: CanvasManifest,
    *,
    expected_digest: str,
    edited_source: str,
    parser: Path,
    board: str = "current",
) -> CanvasManifest:
    """Return a proposal. The caller publishes only after a fresh base revision check."""
    if expected_digest != manifest_digest(manifest):
        raise CanvasConflict("canvas manifest changed since this board was opened")

    emitted = generate_canvas(manifest, board)
    if len(edited_source.encode("utf-8")) > MAX_SOURCE_BYTES:
        raise CanvasConflict("edited canvas exceeds the size limit")
    if edited_source == emitted:
        return manifest

    frame_ids = [frame.id for frame in manifest.frames if frame.board == board]
    request = json.dumps(
        {"emitted": emitted, "edited": edited_source, "frameIds": frame_ids}
    )
    node = shutil.which("node")
    if not node:
        raise CanvasConflict("Truecanvas parser requires Node on PATH")
    try:
        result = subprocess.run(
            [str(Path(node).resolve()), str(parser.resolve(strict=True))],
            input=request,
            capture_output=True,
            encoding="utf-8",
            timeout=10,
            check=False,
            env={},
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CanvasConflict(f"Truecanvas parser unavailable: {exc}") from exc
    if result.returncode:
        raise CanvasConflict(result.stderr.strip() or "Truecanvas parser rejected edit")
    try:
        positions = json.loads(result.stdout)
        proposed = manifest.model_dump()
        for frame in proposed["frames"]:
            if frame["board"] == board:
                position = positions[frame["id"]]
                frame["x"], frame["y"] = position["x"], position["y"]
        return CanvasManifest.model_validate(proposed)
    except (ValueError, TypeError, KeyError) as exc:
        raise CanvasConflict(
            "invalid position response from Truecanvas parser"
        ) from exc
