"""Controller-owned production and QA checkpoints for the Penny workspace."""

from __future__ import annotations

import json
from hashlib import sha256
from typing import TYPE_CHECKING

from . import config, contracts, penny_design, workspace_qa
from .adapters import build, penny_workspace, workspace_build
from .canvas import CanvasManifest, render_input_digest
from .storage import ConflictError, IntegrityError, json_data, new_id

if TYPE_CHECKING:
    from .workspace import Workspace


def design_digest(root, commit, canvas):
    repo = penny_workspace.verify_base(root, commit)
    tree = build._git(
        repo,
        "--no-replace-objects",
        "ls-tree",
        "-r",
        commit,
        "--",
        "src",
        "reference",
        "package.json",
        "package-lock.json",
        "tsconfig.json",
        "index.html",
        "vite.config.ts",
    )
    return sha256(json_data([tree, render_input_digest(canvas)]).encode()).hexdigest()


def _reference_docs(c, design):
    references = {}
    for frame, ref in design.references_by_frame.items():
        row = c.db.execute(
            """SELECT id,body FROM documents WHERE run=? AND iteration=? AND kind='reference'
               AND logical_key=? ORDER BY rev DESC LIMIT 1""",
            (c.rid, c.iid, frame),
        ).fetchone()
        if not row or row["id"] != ref:
            raise IntegrityError("stale or foreign reference")
        references[frame] = json.loads(row["body"])
    return references


def inputs(c: Workspace, *, audit_cancelled=False):
    """Validate the persisted chain on every attempt, including after recovery."""
    if c.config.mode == "research_only":
        from . import workspace_readonly

        return workspace_readonly.inputs(c)
    expected_state = (
        "quarantined"
        if audit_cancelled and c.run["status"] == "CANCELLED"
        else "working"
    )
    if c.iteration["state"] != expected_state or c.iteration["access"] != "authoring":
        raise ConflictError("workspace is not active")
    handoff = c.read("handoff", c.iid)
    if not handoff or handoff != c.handoff().model_dump():
        raise ConflictError("current engineer handoff required")
    decision = contracts.ClarificationResolution.model_validate(
        c.read("resolution", c.iid)
    )
    design = contracts.DesignManifest.model_validate(c.read("design", c.iid))
    canvas = CanvasManifest.model_validate(c.read("canvas", c.iid))
    if (
        decision.request_ref != c.doc("question")["id"]
        or decision.spec_ref != handoff["spec_ref"]
        or decision.decision != "profile.personal.editor"
        or c.read("question", c.iid)["design_ref"] != handoff["design_ref"]
    ):
        raise ConflictError(
            "CLR-001 requires a matching Personal Information decision for the approved Penny design"
        )
    if (
        design.commit != c.source_commit
        or design.canvas_ref != c.doc("canvas")["id"]
        or design.approval_ref != c.doc("approval")["id"]
        or design.inventory_ref != c.doc("inventory")["id"]
        or design.element_map_ref != c.doc("element_map")["id"]
        or design.design_digest != design_digest(c.root, design.commit, canvas)
    ):
        raise ConflictError("design revision or reference inputs changed")
    body = c.read("spec", c.iid)
    if "interactions" not in body:
        raise ConflictError(
            "new workspace with full interaction specification required"
        )
    specs = [
        contracts.InteractionSpec.model_validate(row) for row in body["interactions"]
    ]
    if specs != penny_design.interactions(overview_destination=decision.decision):
        raise ConflictError("interaction specification does not implement CLR-001")
    approved_canvas, approval, refs = penny_workspace.snapshot(c.root, design.commit)
    if (
        approved_canvas != canvas
        or approval != c.read("approval", c.iid)
        or refs != _reference_docs(c, design)
    ):
        raise IntegrityError("reference inputs differ from the approved Git snapshot")
    rows, nodes = penny_design.qa_binding(canvas, specs, refs)
    return (
        {
            "design_ref": handoff["design_ref"],
            "spec_ref": handoff["spec_ref"],
            "design_digest": design.design_digest,
            "interaction_spec": {
                "interactions": body["interactions"],
                "resolution": decision.model_dump(),
            },
        },
        rows,
        nodes,
    )


def check_settings(cfg):
    if (
        cfg.gates != config.Gates()
        or cfg.browser.locale != "en-US"
        or cfg.browser.timezone != "UTC"
        or not all(
            (cfg.browser.record_video, cfg.browser.trace, cfg.browser.screenshots)
        )
    ):
        raise ValueError(
            "Penny QA requires its calibrated settings and full evidence capture"
        )


def begin(c: Workspace, drill: bool):
    cfg = c.config
    if cfg.mode == "research_only":
        raise ConflictError("read-only studies cannot request a release")
    check_settings(cfg)
    if drill and cfg.limits.fidelity_repairs < 1:
        raise ValueError("the repair drill requires one authorized repair")
    inputs(c)
    c.put(
        "release_plan",
        c.iid,
        {
            "repair_drill": drill,
            "handoff": c.doc("handoff")["id"],
            "settings": cfg.gates.model_dump(),
        },
        "controller" if cfg.mode == "autonomous" else "human",
    )
    return c.move(reason="production build requested")


def build_root(c):
    """Keep all candidate refs and Git writes outside read-only source repositories."""
    if c.config.mode == "research_only":
        return c.ledger.artifacts.resolve(f"runs/{c.rid}/{c.iid}")
    return c.root


def _candidate_path(c, number):
    return c.ledger.artifacts.resolve(f"runs/{c.rid}/{c.iid}/candidates/{number}")


def _seal(c, folder, kind):
    refs = {}
    for name, digest in build.checksums(folder).items():
        refs[name] = c.ledger.artifacts.register(
            c.db,
            c.rid,
            kind,
            (folder / name).relative_to(c.root),
            iteration_id=c.iid,
            digest=digest,
        )
    return refs


def _prototype(info, refs):
    return contracts.PrototypeManifest(
        **{
            key: info[key]
            for key in (
                "design_ref",
                "spec_ref",
                "commit",
                "lock_digest",
                "product_digest",
                "build_digest",
            )
        },
        fixture_ref=refs["account.json"],
        environment_ref=refs["environment.json"],
        bundle_ref=refs["candidate.json"],
        setup_ref=refs["inputs.json"],
    )


def compile_candidate(c: Workspace):
    source = (
        c.read("readonly_source", c.iid) if c.config.mode == "research_only" else None
    )
    plan = {"repair_drill": False} if source else c.read("release_plan", c.iid)
    previous = c.read("candidate", c.iid)
    if previous and (
        not plan["repair_drill"]
        or previous["number"] != 1
        or c.read("repair", c.iid)["commit"] != previous["info"]["commit"]
    ):
        raise ConflictError("no authorized repair")
    number = 2 if previous else 1
    folder = _candidate_path(c, number) / "build"
    kwargs, _, _ = inputs(c)
    info = workspace_build.build_candidate(
        build_root(c),
        folder,
        base_commit=source["source_commit"] if source else c.source_commit,
        fault="displacement" if plan["repair_drill"] and not previous else "",
        repair_of=previous["info"]["commit"] if previous else None,
        **kwargs,
    )
    workspace_build.verify_candidate(build_root(c), folder, info, **kwargs)
    if previous and any(
        info[key] == previous["info"][key]
        for key in ("commit", "product_digest", "build_digest")
    ):
        raise IntegrityError("repair did not produce a distinct candidate")

    def pin():
        refs = _seal(c, folder, "production")
        prototype = c.put("prototype", c.iid, _prototype(info, refs))
        c.put(
            "candidate", c.iid, {"number": number, "prototype": prototype, "info": info}
        )

    c.advance("VERIFYING", "clean production bundle pinned", pin)


def _binding(c, candidate, session):
    info = candidate["info"]
    return {
        "run": c.rid,
        "iteration": c.iid,
        "build_ref": info["commit"],
        "build_digest": info["build_digest"],
        "design_ref": info["design_ref"],
        "design_snapshot": info["design_digest"],
        "reference_digest": info["reference_digest"],
        "fixture_digest": info["fixture_digest"],
        "spec_ref": info["spec_ref"],
        "product_digest": info["product_digest"],
        "qa_session": session,
        "settings": c.config.gates.model_dump(),
    }


def check_candidate(c: Workspace):
    candidate = c.read("candidate", c.iid)
    info = candidate["info"]
    folder = _candidate_path(c, candidate["number"])
    production = folder / "build"
    kwargs, rows, nodes = inputs(c)
    workspace_build.verify_candidate(build_root(c), production, info, **kwargs)
    session = new_id()
    qa = folder / "qa" / session
    binding = _binding(c, candidate, session)
    workspace_qa.measure(
        production,
        qa,
        binding,
        rows,
        nodes,
        edition=workspace_build.candidate_edition(production, info),
    )
    workspace_build.verify_candidate(build_root(c), production, info, **kwargs)
    report, details = workspace_qa.inspect(qa, binding, rows, c.read("approval", c.iid))
    defective = info["fault"] == "displacement"
    repair = defective and workspace_qa.repairable(report, details)
    if info["repair_of"] and report.passed and any(details["offsets_px"].values()):
        raise IntegrityError(
            "repair did not restore the approved Edit Profile position"
        )
    if defective and report.passed:
        raise IntegrityError("negative control passed unexpectedly")
    c.ledger.artifacts.verify(run_id=c.rid)

    def record():
        _seal(c, qa, "qa")
        report_ref = c.put("fidelity", c.iid, report, "qa")
        summary = {
            "number": candidate["number"],
            "commit": info["commit"],
            "prototype": candidate["prototype"],
            "report": report_ref,
            "qa_session": session,
            "build_digest": info["build_digest"],
            "product_digest": info["product_digest"],
            "gates": {item.key: item.result for item in report.checks},
            "offsets_px": details["offsets_px"],
            "repair_routes": details["repair_routes"],
            "qa_path": str(qa.relative_to(c.root)),
            "bundle_path": str((production / "dist").relative_to(c.root)),
        }
        c.put("qa_receipt", c.iid, {"summary": summary, "details": details}, "qa")
        if c.config.mode == "research_only":
            c.put("readonly_qa", c.iid, summary)
        elif repair:
            c.put("repair", c.iid, summary)
        elif report.passed:
            c.put(
                "release",
                c.iid,
                summary
                | {
                    "closed_question": c.doc("question")["id"],
                    "resolution": c.doc("resolution")["id"],
                },
            )

    if c.config.mode == "research_only":
        if report.passed:
            c.advance(
                "TESTING", "private study build passed all required gates", record
            )
        else:
            c.advance("SYNTHESIZING", "failed gates exclude affected tasks", record)
    elif report.passed:
        c.advance("TESTING", "all production gates passed and CLR-001 verified", record)
    elif repair:
        c.advance(
            "IMPLEMENTING",
            "8 px displacement confirmed and routed to engineering",
            record,
        )
    else:
        c.advance(
            None,
            "release held by " + ", ".join(report.open_blockers),
            record,
            status="BLOCKED",
        )


def verify(c: Workspace, *, coverage_only=False, audit_cancelled=False):
    """Audit the saved build. Only an unscored read-only report can cite failed QA."""
    readonly = c.config.mode == "research_only"
    release = c.read("readonly_qa" if readonly else "release", c.iid)
    if not release:
        raise ConflictError("no verified release for this run")
    kwargs, rows, _ = inputs(c, audit_cancelled=audit_cancelled)
    files = c.ledger.artifacts.verify(run_id=c.rid)
    attempts = []
    for number in range(1, release["number"] + 1):
        row = c.db.execute(
            """SELECT body FROM documents WHERE run=? AND iteration=?
                         AND kind='candidate' AND rev=?""",
            (c.rid, c.iid, number),
        ).fetchone()
        if not row:
            raise IntegrityError("candidate record missing")
        candidate = json.loads(row["body"])
        info = candidate["info"]
        folder = _candidate_path(c, number)
        workspace_build.verify_candidate(
            build_root(c), folder / "build", info, **kwargs
        )
        summary = release if number == release["number"] else c.read("repair", c.iid)
        if not summary or summary["number"] != number:
            raise IntegrityError("candidate QA summary missing or mismatched")
        binding = _binding(c, candidate, summary["qa_session"])
        report, details = workspace_qa.inspect(
            folder / "qa" / summary["qa_session"],
            binding,
            rows,
            c.read("approval", c.iid),
        )
        saved = c.db.execute(
            "SELECT body FROM documents WHERE id=? AND run=? AND iteration=? AND kind='fidelity'",
            (summary["report"], c.rid, c.iid),
        ).fetchone()
        expected = (
            (
                report.passed
                or (readonly and coverage_only and not c.read("study_dispatch", c.iid))
            )
            and not info["fault"]
            if number == release["number"]
            else info["fault"] == "displacement"
            and workspace_qa.repairable(report, details)
        )
        if (
            not saved
            or report != contracts.FidelityReport.model_validate_json(saved["body"])
            or summary["commit"] != info["commit"]
            or summary["offsets_px"] != details["offsets_px"]
            or summary["gates"] != {item.key: item.result for item in report.checks}
            or summary["repair_routes"] != details["repair_routes"]
            or summary["build_digest"] != info["build_digest"]
            or summary["product_digest"] != info["product_digest"]
            or summary["prototype"] != candidate["prototype"]
            or not expected
        ):
            raise IntegrityError(
                "saved release differs from measured candidate evidence"
            )
        attempts.append(summary)
    return {
        "run_id": c.rid,
        "verified": True,
        "artifacts": len(files),
        "attempts": attempts,
    }
