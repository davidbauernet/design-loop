"""Versioned review walkthroughs. Uploaded text never changes a tested canvas."""

import json
from typing import Annotated, Literal

from pydantic import Field, model_validator

from . import models, release, workspace_report, workspace_study
from .canvas import CanvasManifest
from .evaluation import RoundReport
from .storage import ConflictError, new_id

Identifier = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_.-]{1,120}$")]
Position = Annotated[int, Field(strict=True, ge=-100000, le=100000)]
Title = Annotated[str, Field(min_length=1, max_length=90)]


class Card(models.Record):
    id: Identifier
    x: Position
    y: Position
    kind: Literal["note", "metric", "image", "brief", "decision"]
    title: Title | None = None
    text: Annotated[str, Field(min_length=1, max_length=600)] | None = None
    ref: Identifier | None = None

    @model_validator(mode="after")
    def source(self):
        if self.kind == "note":
            if not self.text or self.ref:
                raise ValueError("note cards require text only")
        elif not self.ref or self.text:
            raise ValueError("evidence cards require an existing reference")
        return self


class Walkthrough(models.Record):
    title: Title = "Review walkthrough"
    order: list[Identifier] = Field(min_length=1, max_length=128)
    cards: list[Card] = Field(default_factory=list, max_length=50)


def load(path, target, target_revision):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 128_000:
        raise ValueError("expected a regular walkthrough file of at most 128 KB")
    tour = Walkthrough.model_validate_json(path.read_bytes(), strict=True)
    return {
        "target": target,
        "target_revision": target_revision,
        "walkthrough": tour.model_dump(),
    }


def resolve(c, tour, manifest, report, feedback):
    """Resolve only measured facts, approved frame keys and recorded decisions."""
    frames = {f.id: f for f in manifest.frames}
    keys = set(frames)
    cards = []
    for card in tour.cards:
        if card.id in keys:
            raise ValueError("duplicate card or frame ID")
        keys.add(card.id)
        title = card.kind.title()
        text = card.text
        ref = card.ref
        if card.kind == "metric":
            metric = report.scores.overall.metrics.get(ref)
            if metric is None:
                raise ValueError("unknown study metric")
            title = ref.replace("_", " ").title()
            text = "Withheld" if metric.score is None else f"{metric.score:g}%"
        elif card.kind == "image":
            if ref not in frames:
                raise ValueError("image must reference a tested frame")
            title = f"{frames[ref].title} · {frames[ref].device.title()}"
        elif card.kind == "brief":
            if ref not in {
                "product",
                "audience",
                "journeys",
                "user_goals",
                "business_goals",
                "constraints",
            }:
                raise ValueError("unknown public brief excerpt")
            value = getattr(c.brief.product, ref)
            title = ref.replace("_", " ").title()
            text = value if isinstance(value, str) else "\n".join(value)
        elif card.kind == "decision":
            if ref == "CLR-001":
                answer = c.read("resolution", c.iid)
                title = ref
                text = f"{answer['decision']}\n{answer['rationale']}"
            else:
                response = next(
                    (
                        d
                        for d in reversed(feedback["dispositions"])
                        if d["thread_id"] == ref
                    ),
                    None,
                )
                if not response:
                    raise ValueError("unknown designer disposition")
                title = response["response"].title()
                text = response["rationale"]
        cards.append(
            {**card.model_dump(), "heading": card.title or title, "value": text}
        )
    if len(set(tour.order)) != len(tour.order) or not set(tour.order) <= keys:
        raise ValueError("order must name distinct known frames and cards")
    return {"title": tour.title, "order": tour.order, "cards": cards}


def apply(c, data):
    row = c.doc("feedback")
    if (
        c.run["phase"] != "AWAITING_REVIEW"
        or c.run["status"] != "RUNNING"
        or c.iteration["state"] != "working"
        or c.iteration["access"] != "authoring"
        or not workspace_study.board_current(c)
        or (row["id"], row["rev"]) != (data["target"], data["target_revision"])
    ):
        raise ConflictError("walkthrough requires the current review and revision")
    report = RoundReport.model_validate(c.read("study_report", c.iid))
    feedback = c.read("feedback", c.iid)
    canvas = c.read("canvas", c.iid)
    tour = resolve(
        c,
        Walkthrough.model_validate(data["walkthrough"], strict=True),
        CanvasManifest.model_validate(canvas),
        report,
        feedback,
    )
    c.ledger.artifacts.verify(run_id=c.rid)
    folder = workspace_study.folder(c)
    output = folder / "walkthroughs" / new_id()
    workspace_report.render(
        output,
        report=report,
        findings=c.read("findings", c.iid),
        threads=feedback["threads"],
        dispositions=feedback["dispositions"],
        canvas=canvas,
        qa=c.root / c.read("release", c.iid)["qa_path"],
        sessions=folder / "sessions",
        walkthrough=tour,
    )
    release._seal(c, output, "review")
    c.put(
        "walkthrough",
        c.iid,
        {
            **tour,
            "feedback_ref": row["id"],
            "report_ref": c.doc("study_report")["id"],
            "build_ref": report.build_ref,
            "index": str((output / "index.html").relative_to(c.root)),
        },
        "human",
    )
    return c.move(reason="saved review walkthrough")


def summary(c):
    row = c.ledger.latest_document(c.rid, "walkthrough", c.iid)
    if not row:
        return None
    tour = json.loads(row["body"])
    return {
        "id": row["id"],
        "revision": row["rev"],
        "current": tour["feedback_ref"] == c.doc("feedback")["id"],
        **{
            k: tour[k] for k in ("title", "index", "order", "feedback_ref", "build_ref")
        },
    }
