"""Controller-side dispatch and reconciliation for supervised Paper jobs."""

import json
import os

from . import budgets, models, research
from .adapters import host, paper
from .evaluation import FirstImpression
from .storage import ConflictError


def _job(c, kind, slot=None):
    return c.db.execute(
        """SELECT j.*,d.body AS work, m.payload AS envelope
           FROM jobs j JOIN documents d ON d.id=j.input_doc
           JOIN messages m ON m.job=j.id
           WHERE j.run=? AND j.iteration=? AND d.kind='host_work' AND d.logical_key=?
           ORDER BY j.rowid DESC LIMIT 1""",
        (c.rid, c.iid, slot or kind),
    ).fetchone()


def _queue(c, kind, *, slot=None, **kwargs):
    work = host.make_work(kind, **kwargs)
    encoded = work.model_dump(mode="json")

    def queue():
        doc = c.put("host_work", slot or kind, encoded)
        c.ledger.queue_job(
            c.db,
            c.rid,
            kind,
            host.CONTRACTS[kind][0],
            doc,
            iteration_id=c.iid,
            target=paper.digest([slot, encoded]),
        )

    c.advance(None, f"waiting for authenticated Paper host {kind}", queue)


def _result(c, kind, slot=None):
    row = _job(c, kind, slot)
    if row and row["status"] == "completed":
        raw = c.db.execute(
            "SELECT body FROM documents WHERE id=?", (row["output_doc"],)
        ).fetchone()
        return host.CONTRACTS[kind][1].model_validate_json(raw["body"])
    return None


def _need(c, kind, *, slot=None, **kwargs):
    if not _job(c, kind, slot):
        _queue(c, kind, slot=slot, **kwargs)
        return None
    return _result(c, kind, slot)


def _block(c, reason):
    if c.run["status"] == "RUNNING":
        c.advance(None, reason, status="BLOCKED")
    return False


def _destination():
    return os.environ.get("DESIGN_LOOP_PAPER_DESTINATION") or None


def _known_parent(c, iteration):
    if not iteration["parent"]:
        return None
    row = c.db.execute(
        "SELECT run FROM iterations WHERE id=?", (iteration["parent"],)
    ).fetchone()
    if row is None:
        raise ValueError("Paper parent iteration is absent")
    c.ledger.artifacts.verify(run_id=row["run"])
    doc = c.ledger.latest_document(row["run"], "paper_inspection", iteration["parent"])
    if doc is None:
        raise ValueError("parent has no verified live Paper inspection")
    return host.Inspection.model_validate_json(doc["body"])


def command(c, cmd, args):
    if c.run["phase"] not in {
        "PREPARING_FILE",
        "DESIGNING",
        "TESTING",
        "SYNTHESIZING",
        "VALIDATING",
    }:
        raise ValueError("no host operation pending")
    iid = c.iid
    if c.offline and c.run["phase"] not in {"TESTING", "SYNTHESIZING", "VALIDATING"}:
        raise ValueError("no live host operation pending")
    if cmd == "attach-copy":
        intent = c.read("host_copy_intent", iid)
        if (
            c.config.mode == "research_only"
            or c.run["phase"] != "PREPARING_FILE"
            or not intent
            or c.read("host_working", iid)
        ):
            raise ValueError("no manual Paper copy has been requested")
        if args["file_id"] == intent["parent"]["manifest"]["file_id"]:
            raise ValueError("cannot attach the Paper parent as a working copy")
        if args.get("destination") not in (None, intent["destination"]):
            raise ValueError(
                "manual copy must be in the designated disposable destination"
            )
        existing = c.read("host_copy_candidate", iid)
        if existing and existing["file_id"] != args["file_id"]:
            raise ConflictError(
                "a different copy candidate is already awaiting verification"
            )
        native = _job(c, "duplicate")
        if native is not None:
            effect = c.db.execute(
                "SELECT status FROM effects WHERE job=?", (native["id"],)
            ).fetchone()
            if effect is None or effect["status"] != "absent":
                raise ConflictError(
                    "reconcile the native Paper operation before attaching a manual copy"
                )
        c.put("host_copy_candidate", iid, {"file_id": args["file_id"]}, "human")
        if c.run["status"] == "BLOCKED":
            return c.move(status="RECOVERING", reason="manual Paper candidate attached")
        return c.move(reason="manual Paper candidate attached for full verification")

    row = c.db.execute(
        """SELECT j.*,d.body AS work,m.payload AS envelope
           FROM jobs j JOIN documents d ON d.id=j.input_doc AND d.kind='host_work'
           JOIN messages m ON m.job=j.id WHERE j.id=? AND j.run=? AND j.iteration=?""",
        (args["job"], c.rid, iid),
    ).fetchone()
    if not row:
        raise ValueError("job is outside the active host work orders")
    work = host.validate_work(json.loads(row["work"]))
    actor = args.get("actor") or row["owner"]
    authenticated = actor == row["owner"] and host.authenticate(actor)
    message = models.Envelope.model_validate_json(
        c.db.execute(
            "SELECT body FROM documents WHERE id=?", (row["envelope"],)
        ).fetchone()[0]
    )
    permissions = ["write"] if work.kind in host.WRITES else ["read"]
    operation = {"operation": work.kind, "permissions": permissions}
    if isinstance(work, host.InspectWork):
        operation["file_id"] = work.file_id
    if not authenticated:
        if (
            cmd == "claim"
            and isinstance(work, host.InspectWork)
            and not args.get("actor")
        ):
            return {"operation": operation, "preview": True}
        raise ValueError(
            "authenticated credentials for the assigned host role are required"
        )
    if c.offline and not isinstance(work, host.ImpressionWork):
        raise ValueError("offline fixture runs only use the host for semantic review")
    if cmd == "claim":
        lease = c.ledger.claim_job(
            c.db,
            c.rid,
            row["id"],
            actor,
            seconds=c.config.limits.lease_seconds,
            max_attempts=c.config.limits.transient_retries + 1,
        )
        if work.kind in host.WRITES:
            if c.config.mode in {"research_only", "autonomous"}:
                raise ValueError("Paper writes require a supervised run")
            c.ledger.begin_effect(
                c.db,
                c.rid,
                row["id"],
                lease["attempt"],
                kind=work.kind,
                target=row["op_key"],
                intent=work.model_dump(mode="json"),
            )
        if isinstance(work, host.CopyWork) and work.kind in host.WRITES:
            operation.update(
                {
                    "allowed_tools": [work.tool],
                    "source_file_id": work.parent.manifest.file_id,
                    "source_snapshot": work.parent.manifest.snapshot,
                    "target_file_id": work.candidate_id,
                    "destination": work.destination,
                }
            )
        if isinstance(work, host.EditWork) and work.kind in host.WRITES:
            operation.update(
                {
                    "allowed_tools": ["set_text_content"],
                    "target_file_id": work.working.manifest.file_id,
                    "target_snapshot": work.working.manifest.snapshot,
                }
            )
        return {
            "operation": operation,
            "work_order": work.model_dump(mode="json"),
            "evidence_schema": host.CONTRACTS[work.kind][1].model_json_schema(),
            **(
                {}
                if isinstance(work, host.ImpressionWork)
                else {"envelope": message.model_dump(mode="json")}
            ),
            "job": row["id"],
            "actor": actor,
            "attempt": lease["attempt"],
            "input_revision": message.input_revision,
        }
    if cmd == "retry":
        if row["attempt"] > c.config.limits.transient_retries and (
            work.kind not in host.WRITES or row["status"] != "leased"
        ):
            raise ConflictError("host retry allowance is exhausted")
        delay = (
            budgets.transient_retry_delay(
                max(1, row["attempt"]),
                retry_limit=c.config.limits.transient_retries,
            )
            if c.config.limits.transient_retries
            and row["attempt"] <= c.config.limits.transient_retries
            else 0
        )
        c.ledger.retry_job(
            c.db,
            c.rid,
            row["id"],
            error="operator requested host retry",
            delay_seconds=delay,
        )
        return {}
    if cmd != "submit":
        raise ValueError("unknown host operation")
    if c.run["status"] != "RUNNING":
        raise ConflictError("run must be running to accept host work")
    evidence = host.validate_receipt(
        work,
        args["file"],
        actor=actor,
        job=row["id"],
        attempt=args["attempt"],
        input_revision=message.input_revision,
    )
    normalized = evidence.model_dump(mode="json")
    if not c.ledger._owns_job(row, actor, args["attempt"]):
        return {
            "accepted": c.ledger.finish_job(
                c.db, c.rid, row["id"], actor, args["attempt"], receipt=args["file"]
            )
        }
    output = c.put("host_result", row["id"], normalized, actor)
    if work.kind in host.WRITES:
        c.ledger.retry_job(
            c.db,
            c.rid,
            row["id"],
            error="Paper effect awaits independent readback",
            attempt=args["attempt"],
        )
        return {"accepted": True, "verification_pending": True}
    return {
        "accepted": c.ledger.finish_job(
            c.db,
            c.rid,
            row["id"],
            actor,
            args["attempt"],
            output_doc=output,
            receipt=args["file"],
        )
    }


def _finish_effect(c, kind, evidence):
    row = _job(c, kind)
    payload = evidence.model_dump(mode="json")
    out = c.put("verified_effect", row["id"], payload, "qa")
    c.ledger.resolve_effect(c.db, c.rid, row["id"], outcome="applied", receipt=payload)
    c.ledger.finish_reconciled_job(c.db, c.rid, row["id"], output_doc=out)


def _register_working(c, inspection, *, readonly):
    def record():
        c.put(
            "host_working",
            c.iid,
            inspection.model_dump(mode="json"),
            "qa" if not readonly else "designer",
        )
        c.db.execute(
            "UPDATE iterations SET paper_file=?,url=?,copy_status=?,state='working' WHERE id=?",
            (
                inspection.manifest.file_id,
                inspection.manifest.url,
                "readonly" if readonly else "verified",
                c.iid,
            ),
        )

    c.advance(None if readonly else "DESIGNING", "Paper working file verified", record)


def _prepare_copy(c, parent, capabilities):
    iid = c.iid
    intent = c.read("host_copy_intent", iid)
    if intent is None:
        if not capabilities.destination:
            return _block(
                c,
                "Designate a disposable destination with DESIGN_LOOP_PAPER_DESTINATION before copying Paper",
            )
        key = (
            "dl-"
            + paper.digest(
                [c.rid, iid, parent.manifest.file_id, parent.manifest.snapshot]
            )[:24]
        )
        intent = {
            "key": key,
            "temporary_name": "Design Loop temporary " + key,
            "final_name": "Design Loop " + key,
            "destination": capabilities.destination,
            "parent": parent.model_dump(mode="json"),
            "tool": capabilities.native_copy_tool,
        }
        c.advance(
            None,
            f"reserved Paper copy {intent['final_name']}",
            lambda: c.put("host_copy_intent", iid, intent),
        )
    manual = c.read("host_copy_candidate", iid)
    if manual:
        verified = _need(c, "verify-copy", **intent, candidate_id=manual["file_id"])
        if verified is None:
            return False
        _register_working(c, verified.child, readonly=False)
        return True
    if not capabilities.native_copy_tool:
        return _block(
            c,
            f"Make a native whole-file copy in {intent['destination']} named {intent['final_name']}, then attach its ID",
        )
    duplicate = _job(c, "duplicate")
    if duplicate is None:
        _queue(c, "duplicate", **intent, candidate_id=None)
        return False
    if duplicate["status"] not in {"reconcile", "completed"}:
        return False
    acknowledgment = c.read("host_result", duplicate["id"])
    readback = _need(
        c,
        "reconcile-copy",
        **intent,
        candidate_id=acknowledgment["child_id"] if acknowledgment else None,
    )
    if readback is None:
        return False
    if readback.child is None:
        if duplicate["status"] == "reconcile":

            def absent():
                c.ledger.resolve_effect(
                    c.db,
                    c.rid,
                    duplicate["id"],
                    outcome="absent",
                    receipt=readback.model_dump(mode="json"),
                )
                c.db.execute(
                    "UPDATE jobs SET status='cancelled' WHERE id=?", (duplicate["id"],)
                )

            c.advance(
                None, "No Paper effect found after complete destination listing", absent
            )
        return _block(
            c,
            f"Attach a native manual copy named {intent['final_name']} in {intent['destination']}",
        )
    if duplicate["status"] == "reconcile":
        c.advance(
            None,
            "Paper whole-file duplicate reconciled",
            lambda: _finish_effect(c, "duplicate", readback),
        )
    if readback.child.name == intent["temporary_name"]:
        rename = _job(c, "rename-copy")
        if rename is None:
            if "rename_resource" not in capabilities.tools:
                return _block(
                    c, "Paper connector cannot rename the verified working copy"
                )
            _queue(
                c,
                "rename-copy",
                **(intent | {"tool": "rename_resource"}),
                candidate_id=readback.child.manifest.file_id,
            )
            return False
        if rename["status"] not in {"reconcile", "completed"}:
            return False
    verified = _need(
        c, "verify-copy", **intent, candidate_id=readback.child.manifest.file_id
    )
    if verified is None:
        return False
    rename = _job(c, "rename-copy")
    if rename is not None and rename["status"] == "reconcile":
        c.advance(
            None,
            "renamed Paper copy verified",
            lambda: _finish_effect(c, "rename-copy", verified),
        )
    _register_working(c, verified.child, readonly=False)
    return True


def prepare(c, it, folder):
    if c.config.paper_adapter not in {"host", "auto"}:
        return _block(c, "Configure the authenticated Paper host adapter")
    if c.config.mode == "autonomous":
        return _block(c, "Paper host operation requires a supervised run")
    if c.config.agent_adapter != "sdk":
        return _block(c, "Live Paper research requires the SDK participant adapter")
    parent = _known_parent(c, it)
    source = parent.manifest.file_id if parent else it["source_file"]
    if not source:
        return _block(c, "Live Paper work requires an existing source file")
    inspection = _need(c, "inspect", file_id=source)
    if inspection is None:
        return False
    if parent is not None and inspection != parent:
        return _block(c, "The live Paper parent changed after its approved snapshot")
    readonly = c.config.mode == "research_only"
    intent = c.read("host_copy_intent", c.iid, {})
    scope = {
        "destination": None
        if readonly
        else intent.get("destination") or _destination(),
        "probe_file": None
        if readonly
        else os.environ.get("DESIGN_LOOP_PAPER_PROBE_SOURCE"),
    }
    initial = _job(c, "capabilities")
    slot = None
    if initial:
        work = host.validate_work(json.loads(initial["work"]))
        if any(getattr(work, key) != value for key, value in scope.items()):
            slot = "capabilities-" + paper.digest(scope)
    capabilities = _need(c, "capabilities", slot=slot, **scope)
    if capabilities is None:
        return False
    if capabilities.team != inspection.team:
        return _block(c, "Paper capability evidence is for a different team")
    if readonly:
        if not c.read("host_working", c.iid):
            _register_working(c, inspection, readonly=True)
        return _export(c, folder, inspection)
    if c.read("host_capability", c.iid) != capabilities.model_dump(mode="json"):
        c.advance(
            None,
            "Paper capability verified for the designated destination",
            lambda: c.put(
                "host_capability", c.iid, capabilities.model_dump(mode="json")
            ),
        )
    return _prepare_copy(c, inspection, capabilities)


def _edition(inspection):
    text = set(inspection.inventory.text.values())
    if {"Personal Details", "Job & Employer"} <= text:
        return 2
    if (
        "Update your personal details, job information, and account preferences."
        in text
    ):
        return 3
    return 1


def _approved_changes(c, it, working):
    if not it["parent"]:
        return None, []
    parent = c.db.execute(
        "SELECT run FROM iterations WHERE id=?", (it["parent"],)
    ).fetchone()
    if parent["run"] != c.rid:
        return None, []
    doc = c.ledger.latest_document(parent["run"], "decision", it["parent"])
    if doc is None:
        return None, []
    decision = models.ReviewDecision.model_validate_json(doc["body"])
    direction = next(iter(decision.constraints), None)
    if decision.action not in {"continue", "redirect"} or direction is None:
        return None, []
    if direction == "labels":
        planned = {
            "Personal Information": "Personal Details",
            "Professional Information": "Job & Employer",
        }
    elif direction == "overview":
        planned = {
            "": "Update your personal details, job information, and account preferences."
        }
    else:
        raise ValueError("the approved Paper direction has no supported edit")
    changes = []
    for before, after in planned.items():
        keys = [
            key
            for key, value in working.inventory.text.items()
            if value == before
            and (direction != "overview" or key.endswith(".overview.guidance"))
        ]
        if not keys:
            raise ValueError(
                "the approved Paper change has no matching stable text node"
            )
        changes.extend(
            host.Change(element=key, before=before, after=after) for key in keys
        )
    return doc["id"], changes


def design(c, it, folder):
    raw = c.read("host_working", c.iid)
    if not raw:
        return _block(c, "No verified working Paper copy is available")
    working = host.Inspection.model_validate(raw)
    approval_ref, changes = _approved_changes(c, it, working)
    if not changes:
        return _export(c, folder, working)
    parent = _result(c, "inspect")
    raw_capability = c.read("host_capability", c.iid)
    capability = (
        host.Capabilities.model_validate(raw_capability) if raw_capability else None
    )
    if not capability or "set_text_content" not in capability.tools:
        return _block(c, "Paper connector text editing has not been probed")
    options = {
        "working": working,
        "parent": parent,
        "changes": changes,
        "approval_ref": approval_ref,
    }
    job = _job(c, "edit")
    if job is None:
        _queue(c, "edit", **options)
        return False
    if job["status"] not in {"reconcile", "completed"}:
        return False
    verified = _need(c, "verify-edit", **options)
    if verified is None:
        return False
    if job["status"] == "reconcile":
        c.advance(
            None,
            "Paper design edit verified",
            lambda: _finish_effect(c, "edit", verified),
        )
    return _export(c, folder, verified.working_after)


def _qa_screen_key(key):
    return {
        "account.overview": "overview",
        "profile.loading": "loading",
        "profile.load.error": "load-error",
        "profile.load-error": "load-error",
    }.get(key, key.removeprefix("profile.").replace(".", "-"))


def _export(c, folder, inspection):
    edition = _edition(inspection)
    export = _need(c, "export", inspection=inspection, edition=edition)
    if export is None:
        return False
    reference = folder / "design" / "reference"
    jsx = folder / "design" / "jsx"
    screens = {screen.key: screen for screen in inspection.manifest.screens}
    captures = {}
    for item in export.screens:
        screen = screens[item.screen]
        device, separator, key = screen.key.partition(".")
        if not separator or device not in c.config.devices:
            raise ValueError(
                "Paper screen keys must start with the registered viewport name"
            )
        viewport = c.config.devices[device]
        if (screen.width, screen.height, viewport.scale) != (
            viewport.width,
            viewport.height,
            item.scale,
        ):
            raise ValueError(
                "Paper reference must use the calibrated viewport and scale"
            )
        key = _qa_screen_key(key)
        if key in captures.get(device, {}):
            raise ValueError("Paper screen keys map ambiguously to the same QA state")
        captures.setdefault(device, {})[key] = {
            "image": item.screenshot.name,
            "rects": {
                name: rect.model_dump(mode="json")
                for name, rect in item.geometry.items()
            },
            "masks": [],
        }
        host.preserve(reference / item.screenshot.name, host.decoded(item.screenshot))
        host.preserve(jsx / item.jsx.name, host.decoded(item.jsx))
    if set(captures) != set(c.config.devices):
        raise ValueError("Paper export does not cover all configured viewports")
    from .adapters.build import TEMPLATE

    calibrated = json.loads(
        (TEMPLATE / "reference" / f"v{edition}" / "manifest.json").read_text()
    )
    for device, states in calibrated["screens"].items():
        for state, expected in states.items():
            captured = captures.get(device, {}).get(state)
            if (
                captured is None
                or not expected["rects"].keys() <= captured["rects"].keys()
            ):
                raise ValueError(
                    f"Paper export lacks required geometry for {device} {state}"
                )
    manifest = {
        "fixture": "paper-host-export",
        "version": edition,
        "paper_file": inspection.manifest.file_id,
        "snapshot": inspection.manifest.snapshot,
        "screens": captures,
    }
    host.preserve(reference / "manifest.json", _json(manifest))
    approval = _need(
        c,
        "approve-export",
        reference_dir=reference.relative_to(c.root).as_posix(),
        file_id=inspection.manifest.file_id,
        snapshot=inspection.manifest.snapshot,
        capture_digest=host.capture_digest(export),
    )
    if approval is None:
        return False
    if not approval.approved:
        return _block(c, "QA reviewer rejected the Paper reference export")
    from .adapters.build import checksums

    host.preserve(
        reference / "approval.json",
        _json(
            {
                "reviewer": "qa",
                "manifest_sha256": paper.digest(
                    (reference / "manifest.json").read_bytes()
                ),
                "decision": "approved",
                "kind": "paper",
                "images": {
                    item.screenshot.name: item.screenshot.sha256
                    for item in export.screens
                },
                "capture_digest": approval.capture_digest,
                "rationale": approval.rationale,
            }
        ),
    )
    result = {
        "file_id": inspection.manifest.file_id,
        "url": inspection.manifest.url,
        "paper_snapshot": inspection.manifest.snapshot,
        "inventory": inspection.inventory.model_dump(mode="json")
        | {
            "renders": {
                "edition": edition,
                "digest": paper.digest(checksums(reference)),
            },
        },
        "nodes": inspection.nodes,
        "manifest": inspection.manifest.model_dump(mode="json"),
    }
    result["snapshot"] = paper.digest(result["inventory"])
    host.preserve(folder / "design" / "snapshot.json", _json(result))

    def register():
        c.put("paper_inspection", c.iid, inspection.model_dump(mode="json"), "qa")
        c.put("copy", c.iid, result)
        c.put("design", c.iid, result, "designer")
        c.put(
            "live_export",
            c.iid,
            {
                "reference_dir": reference.relative_to(c.root).as_posix(),
                "jsx_dir": jsx.relative_to(c.root).as_posix(),
                "spec": [item.model_dump(mode="json") for item in export.spec],
                "capture_digest": approval.capture_digest,
            },
            "qa",
        )
        c.seal(folder / "design", c.iid)

    c.advance("IMPLEMENTING", "authorized Paper reference export imported", register)
    return True


def _json(data):
    return (
        json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    ).encode()


def semantic_reviews(c, panel, evidence, *, iteration_id):
    """Queue independent semantic judgements using only the impression and locked rubric."""
    if c.config.agent_adapter != "sdk":
        return {}
    reviewed = {}
    seen = set()
    pending = False
    rubric = c.study.rubric
    for assignment in panel:
        if not assignment.scenario.required or assignment.profile_id in seen:
            continue
        receipt = next(
            (
                item["receipt"]
                for item in evidence.get(assignment.id, [])
                if item["receipt"]["outcome"] in models.VALID_OUTCOMES
                and item["receipt"].get("first_impression") is not None
            ),
            None,
        )
        if receipt is None:
            continue
        seen.add(assignment.profile_id)
        impression = FirstImpression.model_validate(receipt["first_impression"])
        if not research.impression_needs_review(impression, c.study):
            continue
        options = {
            "impression": impression,
            "accepted_offering": rubric.accepted_offering,
            "accepted_audience": rubric.accepted_audience,
            "essential_cues": rubric.essential_cues,
        }
        judgments = []
        for kind in ("impression-review", "impression-review-tiebreak"):
            key = paper.digest(
                [kind, iteration_id, assignment.id, receipt["binding"]["session"]]
            )
            judgment = _need(c, kind, slot=key, **options)
            if judgment is None:
                pending = True
            else:
                judgments.append(
                    {
                        "reviewer": host.CONTRACTS[kind][0],
                        **judgment.model_dump(mode="json"),
                    }
                )
        if len(judgments) == 2:
            reviewed[assignment.id] = judgments
    return None if pending else reviewed
