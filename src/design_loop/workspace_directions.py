"""Isolated, revision-fenced creative proposals for the scripted Penny study."""

import json
import posixpath
from datetime import UTC, datetime
from hashlib import sha256
from html import escape
from pathlib import PurePosixPath

from . import contracts, models, workspace_history
from .adapters import penny_workspace as penny
from .storage import ConflictError, IntegrityError, new_id
from .workspace_report import anchor
from .workspace_report_assets import STYLE

_STATUS = {
    "choose_direction": "chosen",
    "reject_directions": "rejected",
    "request_changes": "changes_requested",
}
_COPY = {
    "labels": (
        "Name the destination directly. Use “Personal Details” and “Job & Employer” in the section navigation.",
        "People looking for a job title can recognize the destination before opening a section.",
        "Returning users need to learn new section names.",
    ),
    "overview": (
        "Keep the section names and add “Update your personal details, job information, and account preferences.” to the overview.",
        "An early mention of job information can help people find the right section.",
        "People who skip introductory copy may still miss the editor.",
    ),
}


def summary(c):
    doc = c.ledger.latest_document(c.rid, "directions", c.iid)
    if not doc:
        return None
    review = c.read("creative_review", c.iid)
    status = "open"
    if review and review["target"] == doc["id"]:
        status = _STATUS[review["action"]]
    return {
        **json.loads(doc["body"]),
        "target": doc["id"],
        "revision": doc["rev"],
        "status": status,
    }


def _basis(c):
    if (
        c.config.mode != "creative_director"
        or c.run["phase"] != "AWAITING_REVIEW"
        or c.run["status"] != "RUNNING"
        or c.iteration["state"] != "working"
    ):
        return None
    protected = workspace_history.protected(c)
    choices = workspace_history.choices(c, protected)
    if len(choices) < 2:
        return None
    board = c.read("board", c.iid)
    if not board or board["feedback"] != c.doc("feedback")["id"]:
        return None
    commit = c.read("release", c.iid)["commit"]
    if board["build_ref"] != commit or board["findings_ref"] != c.doc("findings")["id"]:
        raise ConflictError("stale creative direction evidence")
    finding = next(
        (
            f
            for f in c.read("findings", c.iid)
            if f["id"].endswith(".destination-missed") and f["build_ref"] == commit
        ),
        None,
    )
    if not finding:
        return None
    return (
        {
            "base_commit": commit,
            "board_ref": c.doc("board")["id"],
            "board_index": board["index"],
            "feedback_ref": board["feedback"],
            "findings_ref": board["findings_ref"],
            "protected": protected,
            "brief_protections": c.brief.creative.protected,
        },
        finding,
        choices,
    )


def _render(packet, finding):
    def card(key, option):
        return f"""<article><p class="eyebrow">{escape(key)}</p>
        <h3>{escape(option["title"])}</h3><p>{escape(option["rationale"])}</p>
        <p><strong>Expected benefit</strong><br>{escape(option["expected_benefit"])}</p>
        <p><strong>Tradeoff</strong><br>{escape(" ".join(option["tradeoffs"]))}</p>
        <p><strong>Acceptance check</strong><br>{escape(option["acceptance_check"])}</p></article>"""

    options = packet["options"]
    cards = "".join(card(key, o) for key, o in options.items())
    rows = []
    for name in packet["frames"]:
        title = name.removesuffix(".png").replace("-", " ").capitalize()
        pair = "".join(
            f'<figure><figcaption>{key.title()}</figcaption><a href="{key}/{name}">'
            f'<img loading="lazy" src="{key}/{name}" alt="{title}, {key}"></a></figure>'
            for key in options
        )
        rows.append(f'<h3>{title}</h3><div class="pair">{pair}</div>')
    request = ""
    if packet["request"]:
        request = f"""<aside><strong>Director’s revision request</strong>
        <blockquote>{escape(packet["request"])}</blockquote>
        This edition includes the section and save confirmation for comparison.
        The scripted fixture supports only the two reviewed copy changes.</aside>"""
    protections = [*packet["brief_protections"], *packet["protected"]]
    board = posixpath.relpath(packet["board_index"], posixpath.dirname(packet["index"]))
    evidence = f"{escape(board)}#{anchor('finding', finding['id'])}"
    return f"""<!doctype html><html lang="en"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src 'self' file:; style-src 'unsafe-inline'">
    <title>Penny · Creative directions</title><style>{STYLE}
    .pair{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px}}
    article,aside,figure{{background:var(--paper);border:1px solid var(--line);padding:20px;
    border-radius:14px;margin:0;overflow-wrap:anywhere}}aside{{margin-bottom:18px}}
    figure img{{width:100%;max-height:72vh;object-fit:contain}}figcaption{{font-weight:700}}
    main{{padding-bottom:4rem}}@media(max-width:680px){{.pair{{grid-template-columns:1fr}}}}
    </style><header class="top"><span class="brand">Penny<span>.</span></span>
    <span class="private">Scripted proposals</span></header><main>
    <div class="hero"><h1>Creative directions</h1></div>
    <p class="eyebrow">Tested build {escape(packet["base_commit"][:12])} · <a href="{evidence}">{escape(finding["id"])}</a></p>
    <p>{escape(finding["observation"])} This affected {finding["affected"]} of {finding["eligible"]} scripted profiles.</p>
    <p><strong>Preserved in both proposals</strong><br>{escape(" · ".join(protections) or "No protected choices specified")}</p>
    {request}<div class="pair">{cards}</div>
    <p>Open a preview at full resolution. Choose a direction by its key in the operator CLI.
    These previews have not been tested in this study.</p>{"".join(rows)}</main></html>"""


def needs_publication(c, current):
    if current and current["status"] == "chosen":
        return False
    basis = _basis(c)
    return bool(
        basis
        and (
            not current
            or current["status"] == "changes_requested"
            or any(current[k] != v for k, v in basis[0].items())
        )
    )


def ensure(c):
    """Publish previews from approved assets without checking out or editing a candidate."""
    basis = _basis(c)
    if not basis:
        return
    refs, finding, choices = basis
    current = summary(c)
    if current:
        verify(c, c.iid)
        if current["status"] == "chosen":
            return
        if current["status"] in ("open", "rejected") and all(
            current[k] == v for k, v in refs.items()
        ):
            return
    review = c.read("creative_review", c.iid)
    requested = review and review["action"] == "request_changes"
    request = review["rationale"] if requested else None
    states = ["overview", "professional-editor"]
    if requested:
        states.extend(["professional", "save-success"])
        for topic, extra in (
            ("error", ["load-error", "save-error", "title-required"]),
            ("personal", ["personal", "personal-editor"]),
            ("preferences", ["preferences", "preferences-editor"]),
            ("progress", ["loading", "save-progress"]),
        ):
            if topic in request.casefold():
                states.extend(extra)
    frames = [
        f"{device}-{state}.png" for state in states for device in ("desktop", "mobile")
    ]
    root = f"runs/{c.rid}/{c.iid}/directions/{new_id()}"
    packet = {
        **refs,
        "index": f"{root}/index.html",
        "frames": frames,
        "request": request,
        "request_ref": c.doc("creative_review")["id"] if requested else None,
        "options": {},
    }
    files = {}
    for name, title in choices.items():
        previews = penny.direction_previews(name, frames)
        paths = {f"{root}/{name}/{key}": data for key, data in previews.items()}
        files.update(paths)
        rationale, benefit, cost = _COPY[name]
        direction = contracts.Direction(
            preview_refs=list(paths),
            finding_refs=[finding["id"]],
            rationale=rationale,
            expected_benefit=benefit,
            tradeoffs=[cost],
            protected_impact=[],
            acceptance_check=finding["acceptance_check"],
        )
        packet["options"][name] = {
            **direction.model_dump(mode="json"),
            "title": title,
            "approval_digest": penny.APPROVAL_DIGESTS[penny.DIRECTIONS[name]],
        }
    files[packet["index"]] = _render(packet, finding).encode()
    packet["digests"] = {path: sha256(data).hexdigest() for path, data in files.items()}

    def save():
        for path, data in files.items():
            c.ledger.artifacts.write(
                c.db, c.rid, "direction", path, data, iteration_id=c.iid
            )
        c.put("directions", c.iid, packet, "designer")

    c.advance(None, "creative directions presented", save)


def verify(c, iid):
    """Check every version, including rejected previews, without today's templates."""

    def document(kind, ref):
        row = c.db.execute(
            "SELECT body FROM documents WHERE run=? AND iteration=? AND kind=? AND id=?",
            (c.rid, iid, kind, ref),
        ).fetchone()
        if not row:
            raise IntegrityError(f"missing direction {kind} reference")
        return json.loads(row[0])

    packets = {}
    for doc in c.db.execute(
        "SELECT * FROM documents WHERE run=? AND iteration=? AND kind='directions' ORDER BY rev",
        (c.rid, iid),
    ):
        packet = json.loads(doc["body"])
        packets[doc["id"]] = (doc["rev"], packet)
        base = PurePosixPath(packet["index"]).parent
        expected = {packet["index"]}
        if doc["author"] != "designer" or set(packet["options"]) != set(
            penny.DIRECTIONS
        ):
            raise IntegrityError("incomplete creative directions")
        board = document("board", packet["board_ref"])
        findings = document("findings", packet["findings_ref"])
        discovery = {
            f["id"]: f["acceptance_check"]
            for f in findings
            if f["id"].endswith(".destination-missed")
            and f["build_ref"] == packet["base_commit"]
        }
        if (
            board["feedback"] != packet["feedback_ref"]
            or board["findings_ref"] != packet["findings_ref"]
            or board["build_ref"] != packet["base_commit"]
            or board["index"] != packet["board_index"]
            or not discovery
        ):
            raise IntegrityError("unbound creative direction evidence")
        if packet["request_ref"]:
            request = document("creative_review", packet["request_ref"])
            if (
                request["action"] != "request_changes"
                or request["rationale"] != packet["request"]
            ):
                raise IntegrityError("unbound creative revision request")
        for key, option in packet["options"].items():
            paths = [str(base / key / frame) for frame in packet["frames"]]
            if (
                option["preview_refs"] != paths
                or option["protected_impact"]
                or option["approval_digest"]
                != penny.APPROVAL_DIGESTS[penny.DIRECTIONS[key]]
                or len(option["finding_refs"]) != 1
                or discovery.get(option["finding_refs"][0])
                != option["acceptance_check"]
            ):
                raise IntegrityError("invalid direction preview references")
            expected.update(paths)
        if expected != set(packet["digests"]):
            raise IntegrityError("incomplete direction inventory")
        for path, digest in packet["digests"].items():
            row = c.db.execute(
                "SELECT digest FROM artifacts WHERE run=? AND iteration=? AND kind='direction' AND path=?",
                (c.rid, iid, path),
            ).fetchone()
            image = c.ledger.artifacts.resolve(path)
            if (
                not row
                or row[0] != digest
                or not image.is_file()
                or sha256(image.read_bytes()).hexdigest() != digest
            ):
                raise IntegrityError(f"creative direction artifact changed: {path}")
    for doc in c.db.execute(
        "SELECT * FROM documents WHERE run=? AND iteration=? AND kind='creative_review'",
        (c.rid, iid),
    ):
        review = json.loads(doc["body"])
        rev, packet = packets.get(review["target"], (None, None))
        if (
            not packet
            or doc["author"] != "human"
            or review["actor"] != "human"
            or review["target_revision"] != rev
            or review["action"] not in _STATUS
            or review["constraints"] != packet["protected"]
            or (
                review["action"] == "choose_direction"
                and review["direction_ref"] not in packet["options"]
            )
        ):
            raise IntegrityError("invalid creative review decision")
    decision = c.read("decision", iid, {})
    if decision.get("action") == "choose_direction":
        plan = c.read("review_plan", iid)
        selected = plan["directions"]
        review = document("creative_review", selected["review_ref"])
        if (
            review["action"] != "choose_direction"
            or any(
                decision[k] != review[k]
                for k in (
                    "target",
                    "target_revision",
                    "direction_ref",
                    "rationale",
                    "actor",
                    "constraints",
                )
            )
            or not (review["direction_ref"] == plan["change"] == selected["choice"])
            or selected["target"] != review["target"]
            or selected["revision"] != review["target_revision"]
            or any(selected[k] != v for k, v in packets[review["target"]][1].items())
        ):
            raise IntegrityError("child plan differs from the approved direction")


def decide(c, data):
    """Called only within the authenticated, revision-fenced operator mutation."""
    packet = summary(c)
    action = data.get("action")
    selected = data.get("direction")
    if data.get("actor", "human") != "human" or any(
        data.get(k) for k in ("change", "candidate", "thread", "protect")
    ):
        raise ConflictError(
            "expected an operator decision on a presented direction only"
        )
    if not packet or (data["target"], data["target_revision"]) != (
        packet["target"],
        packet["revision"],
    ):
        raise ConflictError("expected current creative direction ID and revision")
    if action not in _STATUS or not data["reason"].strip():
        raise ValueError("a direction action and rationale are required")
    if packet["status"] != "open" and not (
        packet["status"] == "rejected" and action == "request_changes"
    ):
        raise ConflictError("creative directions no longer open for selection")
    if action == "choose_direction" and selected not in packet["options"]:
        raise ConflictError("choose one of the presented directions")
    if action != "choose_direction" and selected is not None:
        raise ValueError("only choose_direction accepts a direction")
    basis = _basis(c)
    if not basis or set(packet["options"]) != set(basis[2]):
        raise ConflictError("creative directions are stale or no longer authorized")
    changed = {k for k, v in basis[0].items() if packet[k] != v}
    if action == "request_changes" and packet["status"] == "rejected":
        # Feedback may have advanced while a rejected set remained closed.
        # A request rebuilds the packet against that feedback without authorizing it.
        changed -= {"feedback_ref", "board_ref", "board_index"}
    if changed:
        raise ConflictError("creative directions are stale or no longer authorized")
    verify(c, c.iid)
    review = contracts.ReviewDecision(
        action=action,
        actor="human",
        target=packet["target"],
        target_revision=packet["revision"],
        direction_ref=selected,
        rationale=data["reason"].strip(),
        constraints=packet["protected"],
        at=datetime.now(UTC),
    )
    body = review.model_dump(mode="json")
    body["rejected"] = (
        [key for key in packet["options"] if key != selected]
        if action != "request_changes"
        else []
    )
    review_ref = c.put("creative_review", c.iid, body, "human")
    if not selected:
        return None
    choice = packet["options"][selected]
    disposition = models.DesignChange(
        finding_ref=choice["finding_refs"][0],
        response="adapt",
        rationale=review.rationale,
        proposal=choice["rationale"],
        protected_impact=choice["protected_impact"],
        verification_ref=None,
    )
    return {
        "change": selected,
        "disposition": disposition.model_dump(mode="json"),
        "acceptance_check": choice["acceptance_check"],
        "directions": {
            **packet,
            "status": "chosen",
            "choice": selected,
            "review_ref": review_ref,
        },
    }
