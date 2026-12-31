"""Retention policy for workspace QA only. Participant recordings are kept intact."""

import json
from hashlib import file_digest
from pathlib import Path
from typing import Literal
from zipfile import ZipFile

from pydantic import BaseModel, ConfigDict, Field

POLICY = "failure-traces-v1"


class Summary(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal[1]
    qa_session: str
    context: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: int = Field(gt=0)
    actions: int = Field(gt=0)
    snapshots: int = Field(ge=0)
    frames: int = Field(ge=0)


def recordings(checks, devices):
    """Keep both device traces for any failed or unavailable gate in a group."""
    results = {check.key: check.result for check in checks}
    groups = [
        (
            devices,
            ("coverage", "geometry", "visual_comparison", "runtime", "accessibility"),
        ),
        (
            [f"behavior-{device}" for device in devices],
            ("functionality", "accessibility"),
        ),
        (("isolation-a", "isolation-b"), ("readiness",)),
    ]
    for contexts, keys in groups:
        passed = all(results[key] == "pass" for key in keys)
        for context in contexts:
            yield context, "trace-summary.json" if passed else "trace.zip"


def summarize(path: Path, session: str) -> Summary:
    # Inspect the actual recording, but never copy arguments, DOM or fixture data.
    with ZipFile(path) as archive, archive.open("trace.trace") as stream:
        counts = {"before": 0, "frame-snapshot": 0, "screencast-frame": 0}
        for line in stream:
            event = json.loads(line)["type"]
            if event in counts:
                counts[event] += 1
    with path.open("rb") as stream:
        digest = file_digest(stream, "sha256").hexdigest()
    return Summary(
        schema_version=1,
        qa_session=session,
        context=path.parent.name,
        sha256=digest,
        size_bytes=path.stat().st_size,
        actions=counts["before"],
        snapshots=counts["frame-snapshot"],
        frames=counts["screencast-frame"],
    )
