"""Revision-bound Truecanvas feedback. Only the operator can submit a brief."""

import json
from hashlib import sha256
from pathlib import PurePosixPath
from time import time_ns
from typing import Annotated, Literal

from pydantic import Field, TypeAdapter

from . import contracts, models, workspace_study
from .storage import ConflictError, json_data, new_id

Key = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,120}$")]
Text = Annotated[str, Field(min_length=1, max_length=4000)]
Millis = models.Nonnegative


class Author(models.Record):
    name: Text
    kind: Literal["agent", "user", "client"]


class Message(models.Record):
    id: Key
    author: Author
    text: Text
    at: Millis


class SourceThread(models.Record):
    id: Key
    frame: Text
    x: contracts.Point
    y: contracts.Point
    node: dict[str, str] | None = None
    resolved: bool
    resolvedBy: Author | None = None
    resolvedAt: Millis | None = None
    messages: list[Message] = Field(min_length=1)
    createdAt: Millis
    share: dict[str, str] | None = None


class Comments(models.Record):
    version: Literal[1]
    threads: list[SourceThread]
    dismissed: list[str] = Field(default_factory=list)


class ThreadAction(models.Record):
    thread_id: Key


class Reply(ThreadAction):
    action: Literal["reply"]
    text: Text


class Resolve(ThreadAction):
    action: Literal["resolve", "reopen"]


class Reattach(ThreadAction):
    action: Literal["reattach"]
    frame_id: Key
    x: contracts.Point
    y: contracts.Point
    finding_ref: Text | None = None


class Submit(models.Record):
    action: Literal["submit"]
    threads: list[Key] = Field(min_length=1)
    preview: Key


class Disposition(ThreadAction):
    action: Literal["disposition"]
    brief_id: Key
    response: Literal["accept", "adapt", "defer", "reject"]
    rationale: Text
    proposal: Text | None = None


Command = TypeAdapter(
    Annotated[
        Reply | Resolve | Reattach | Submit | Disposition, Field(discriminator="action")
    ]
)


def load(path, target, finding):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 1_000_000:
        raise ValueError("expected a regular feedback file of at most 1 MB")
    value = json.loads(path.read_bytes())
    if path.name == "Penny.comments.json":
        comments = Comments.model_validate(value, strict=True)
        if finding and len(comments.threads) != 1:
            raise ValueError("link a finding to one source thread at a time")
        return {"target": target, "comments": comments.model_dump(), "finding": finding}
    if finding:
        raise ValueError("use --finding with Penny.comments.json")
    command = Command.validate_python(value, strict=True)
    return {"target": target, "command": command.model_dump()}


def _find(items, key, value):
    result = next((i for i in items if i[key] == value), None)
    if result is None:
        raise ConflictError(f"unknown {key} in this review")
    return result


def _anchor(c, frame_id, x, y, finding, *, allow_orphan=False):
    frames = [f for f in c.read("canvas", c.iid)["frames"] if f["id"] == frame_id]
    if len(frames) != 1:
        if allow_orphan and not finding:
            return {
                "frame_id": None,
                "point": None,
                "element": None,
                "finding_ref": None,
            }
        raise ConflictError("unknown frame in tested revision")
    if x >= frames[0]["width"] or y >= frames[0]["height"]:
        raise ValueError("pin lies outside its frame")
    if finding:
        linked = _find(c.read("findings", c.iid), "id", finding)
        if frame_id not in linked["frame_ids"]:
            raise ConflictError("finding has no evidence for this frame")
    elements = c.read("element_map", c.iid)[frame_id]
    matches = [
        (box["width"] * box["height"], key)
        for key, box in elements.items()
        if box["x"] <= x < box["x"] + box["width"]
        and box["y"] <= y < box["y"] + box["height"]
    ]
    return {
        "frame_id": frame_id,
        "point": [x, y],
        "element": min(matches)[1] if matches else None,
        "finding_ref": finding,
    }


def _change(thread, status, author, at):
    thread["status"] = status
    thread["history"].append({"status": status, "at": at, "author": author})


def _merge(c, state, comments, finding):
    by_id = {t["thread_id"]: t for t in state["threads"]}
    if len({t.id for t in comments.threads}) != len(comments.threads):
        raise ValueError("duplicate source thread")
    for source in comments.threads:
        original = {
            "frame": source.frame,
            "x": source.x,
            "y": source.y,
            "createdAt": source.createdAt,
        }
        t = by_id.get(source.id)
        if not t:
            anchor = _anchor(
                c, source.frame, source.x, source.y, finding, allow_orphan=True
            )
            t = dict(
                thread_id=source.id,
                target_ref=c.read("release", c.iid)["commit"],
                iteration=c.iid,
                source=original,
                messages=[],
                history=[],
                source_updated=-1,
                **anchor,
            )
            _change(
                t,
                "open" if anchor["frame_id"] else "orphaned",
                source.messages[0].author.name,
                source.createdAt,
            )
            state["threads"].append(t)
        elif t["source"] != original or (finding and finding != t["finding_ref"]):
            raise ConflictError(
                "source thread cannot change its original anchor or finding"
            )
        known = {m["id"]: m for m in t["messages"]}
        for m in source.messages:
            message = {
                "id": m.id,
                "at": m.at,
                "author": m.author.name,
                "kind": m.author.kind,
                "text": m.text,
                "origin": "truecanvas",
            }
            if m.id in known:
                if message != known[m.id]:
                    raise ConflictError(
                        "imported message ID reused with changed content"
                    )
                continue
            known[m.id] = message
            t["messages"].append(message)
        updated = (
            source.resolvedAt if source.resolvedAt is not None else source.createdAt
        )
        if updated > t["source_updated"]:
            t["source_updated"] = updated
            status = "resolved" if source.resolved else "open"
            if (
                t["status"] not in ("orphaned", status)
                and updated >= t["history"][-1]["at"]
            ):
                _change(
                    t,
                    status,
                    source.resolvedBy.name if source.resolvedBy else "Truecanvas",
                    updated,
                )


def _preview(c, state, ids):
    if not ids or len(ids) != len(set(ids)):
        raise ValueError("select distinct open threads")
    selected = []
    for tid in ids:
        thread = _find(state["threads"], "thread_id", tid)
        if thread["status"] != "open":
            raise ConflictError("only open anchored comments can be submitted")
        frame = thread["frame_id"]
        item = {
            k: thread[k]
            for k in (
                "thread_id",
                "frame_id",
                "element",
                "point",
                "finding_ref",
                "messages",
            )
        }
        ref = c.read("reference", frame)
        build = PurePosixPath(c.read("release", c.iid)["bundle_path"]).parent
        item["image"] = str(build / "reference" / PurePosixPath(ref["path"]).name)
        item["image_sha256"] = ref["sha256"]
        item["evidence"] = c.read("board", c.iid)["index"] + "#thread-" + tid
        viewport = _find(c.read("canvas", c.iid)["frames"], "id", frame)
        x, y = thread["point"]
        width, height = min(320, viewport["width"]), min(200, viewport["height"])
        item["crop"] = {
            "x": max(0, min(int(x) - width // 2, viewport["width"] - width)),
            "y": max(0, min(int(y) - height // 2, viewport["height"] - height)),
            "width": width,
            "height": height,
        }
        if thread["finding_ref"]:
            f = _find(c.read("findings", c.iid), "id", thread["finding_ref"])
            item["finding"] = {
                k: f[k] for k in ("observation", "acceptance_check", "recommendation")
            }
        selected.append(item)
    content = {
        "build_ref": c.read("release", c.iid)["commit"],
        "review_id": c.doc("feedback")["id"],
        "threads": selected,
    }
    digest = sha256(json_data(content).encode()).hexdigest()
    return {
        "brief": content,
        "submit": {"action": "submit", "threads": ids, "preview": digest},
    }


def _submit(c, state, cmd):
    preview = _preview(c, state, cmd.threads)
    if cmd.preview != preview["submit"]["preview"]:
        raise ConflictError("feedback changed since preview")
    ref = c.put("revision_brief", c.iid, preview["brief"], "human")
    job = c.ledger.queue_job(
        c.db, c.rid, "review.brief", "designer", ref, iteration_id=c.iid, target=ref
    )
    state["briefs"].append({"brief_id": ref, "threads": cmd.threads, "job": job})


def _respond(c, state, t, cmd):
    brief = _find(state["briefs"], "brief_id", cmd.brief_id)
    if t["thread_id"] not in brief["threads"]:
        raise ConflictError("a disposition must answer its submitted thread")
    if cmd.response in {"accept", "adapt"} and not cmd.proposal:
        raise ValueError("an accepted or adapted finding requires a proposal")
    answered = {
        r["thread_id"] for r in state["dispositions"] if r["brief_id"] == cmd.brief_id
    }
    if t["thread_id"] in answered:
        raise ConflictError("thread already answered for this brief")
    details = {
        "finding_ref": t["finding_ref"],
        "response": cmd.response,
        "proposal": cmd.proposal,
        "rationale": cmd.rationale,
        "protected_impact": [],
        "verification_ref": None,
    }
    # A standalone review request has no measured finding or participant count.
    if t["finding_ref"]:
        details = models.DesignChange.model_validate(details).model_dump()
    response = {
        **details,
        "thread_id": t["thread_id"],
        "brief_id": cmd.brief_id,
        "actor": "operator on behalf of designer",
    }
    state["dispositions"].append(response)
    c.put("disposition", t["thread_id"], response, "human")
    answered.add(t["thread_id"])
    if answered == set(brief["threads"]):
        responses = [r for r in state["dispositions"] if r["brief_id"] == cmd.brief_id]
        ref = c.put("brief_responses", cmd.brief_id, responses, "human")
        job = brief["job"]
        lease = c.ledger.claim_job(c.db, c.rid, job, "designer")
        if not c.ledger.finish_job(
            c.db, c.rid, job, "designer", lease["attempt"], output_doc=ref
        ):
            raise ConflictError("designer brief has changed")


def apply(c, data):
    if data["target"] != c.doc("feedback")["id"]:
        raise ConflictError("stale review target")
    state = c.read("feedback", c.iid)
    before = json_data(state)
    if "comments" in data:
        _merge(
            c,
            state,
            Comments.model_validate(data["comments"], strict=True),
            data["finding"],
        )
    else:
        cmd = Command.validate_python(data["command"], strict=True)
        if isinstance(cmd, Submit):
            _submit(c, state, cmd)
        else:
            t = _find(state["threads"], "thread_id", cmd.thread_id)
            now = time_ns() // 1000000
            if isinstance(cmd, Reply):
                t["messages"].append(
                    {
                        "id": new_id(),
                        "author": "Operator",
                        "origin": "operator",
                        "text": cmd.text,
                        "at": now,
                    }
                )
            elif isinstance(cmd, Resolve):
                if t["status"] != ("open" if cmd.action == "resolve" else "resolved"):
                    raise ConflictError("incompatible thread status")
                _change(
                    t,
                    "resolved" if cmd.action == "resolve" else "open",
                    "Operator",
                    now,
                )
            elif isinstance(cmd, Reattach):
                if t["status"] != "orphaned":
                    raise ConflictError("only orphaned comments may be reattached")
                t.update(_anchor(c, cmd.frame_id, cmd.x, cmd.y, cmd.finding_ref))
                _change(t, "open", "Operator", now)
            else:
                _respond(c, state, t, cmd)
    for t in state["threads"]:
        t["message_refs"] = [m["id"] for m in t["messages"]]
        contracts.ReviewThread.model_validate(
            {key: t[key] for key in contracts.ReviewThread.model_fields}
        )
    if json_data(state) != before:
        c.put("feedback", c.iid, state, "human")
    return {}


def show(c, finding, threads):
    from .workspace_report import anchor

    if not workspace_study.board_current(c):
        raise ConflictError("no current report for this run")
    c.ledger.artifacts.verify(run_id=c.rid)
    state = c.read("feedback", c.iid)
    result = workspace_study.summary(c)
    index = c.ledger.artifacts.resolve(result["index"])
    result.update(path=str(index), url=index.as_uri(), feedback=state)
    if finding:
        result["finding"] = _find(c.read("findings", c.iid), "id", finding)
        result["url"] += "#" + anchor("finding", finding)
    if threads is not None:
        result.update(_preview(c, state, threads.split(",")))
    return result
