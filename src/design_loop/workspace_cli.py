"""Operator routing and replayable responses for workspace runs."""

import json
import re
import subprocess
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from . import (
    config,
    workspace,
    workspace_history,
    workspace_study,
    workspace_validation,
)
from .adapters import penny_workspace as penny
from .heartbeat import heartbeat
from .storage import ConflictError, IntegrityError, LeaseError, json_data, new_id


def start_inputs(args, ledger):
    saved = json.loads((ledger.root / "project.json").read_text())
    if not args.offline or args.agent_adapter not in (None, "scripted"):
        raise ValueError(
            "workspace jobs currently require --offline and scripted workers"
        )
    if args.from_iteration and (not args.branch or args.source_ref):
        raise ValueError("fork requires an explicit new --branch and no --source-ref")
    if args.source_file:
        raise ValueError("workspace source must be a registered fixture")
    product = saved["brief"]["product"]
    if product.pop("source_file", None):
        raise ValueError("legacy file cannot be a workspace source")
    source = product.get("source_ref")
    if (
        args.source_ref or (penny.SOURCE if args.from_iteration else source)
    ) != penny.SOURCE or source not in (
        None,
        penny.SOURCE,
    ):
        raise ValueError("unknown or conflicting workspace source")
    product["source_ref"] = penny.SOURCE
    brief = workspace.Brief.model_validate(saved["brief"])
    cfg = config.RunConfig.model_validate(
        saved["config"]
        | {
            "branch": args.branch or saved["config"]["branch"],
            "mode": args.mode or saved["config"]["mode"],
            "paper_adapter": "offline",
            "agent_adapter": "scripted",
        }
    )
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}", cfg.branch):
        raise ValueError("invalid workspace branch")
    if cfg.mode == "research_only" and not (args.source_ref or args.from_iteration):
        raise ValueError(
            "research_only requires a pinned --source-ref or --from-iteration"
        )
    if cfg.mode == "autonomous" and not args.sandbox_jobs:
        raise ValueError(
            "autonomous authoring requires --sandbox-jobs and verified isolation"
        )
    if cfg.devices != config.default_devices():
        raise ValueError("workspace handoff requires Penny desktop and mobile")
    study = config.load_study(args.study, cfg)
    return {
        "brief": brief,
        "cfg": cfg,
        "study": study,
        "sandbox_jobs": args.sandbox_jobs,
        **({"from_iteration": args.from_iteration} if args.from_iteration else {}),
    }


def _verify_model(run):
    """Verify live scores and approval history before serving restored evidence."""
    from . import release, workspace_panel, workspace_semantic

    files = run.ledger.artifacts.verify(run_id=run.rid)
    workspace_history.audit_archives(run)
    result = {"verified": True, "run_id": run.rid, "artifacts": len(files)}
    if workspace_study.collected(run):
        result["semantic_review"] = workspace_semantic.status(run)
    if run.iteration["state"] != "frozen":
        if run.read("release", run.iid):
            result.update(release.verify(run, audit_cancelled=True))
            workspace_history.verify_revision(run)
        if run.read("study_dispatch", run.iid):
            result["panel"] = workspace_panel.audit(run)
            if run.run["status"] != "RUNNING" or run.stop_requested():
                result["panel"]["can_dispatch"] = False
        if run.read("study_report", run.iid):
            result["research"] = workspace_study.audit(run)
        if run.read("decision", run.iid):
            workspace_history.verify_decision(run)
        return result
    choice = run.read("selection", run.iid)
    validation = None
    if run.run["phase"] != "FINALIZING":
        decision = run.read("decision", run.iid)
        if decision["action"] == "select":
            winner = workspace_validation.selected(run)
            result["selected_commit"] = winner["commit"]
            if run.read("validation_dispatch", run.iid):
                validation = workspace_validation.audit(run, winner)
            elif run.run["phase"] != "VALIDATING":
                raise IntegrityError("missing validation dispatch")
        elif (
            decision["action"] != "finish"
            or run.run["phase"] != "COMPLETE"
            or choice != workspace_history.selection(run)
        ):
            raise IntegrityError(
                "development closure differs from the reviewed ranking"
            )
    return {
        **result,
        "commit": run.iteration["git_commit"],
        "research": workspace_study.summary(run),
        "selection": workspace_validation.selection(run, validation),
        "validation": validation,
    }


def dispatch(args, ledger, pid):
    cmd = args.cmd
    rid = getattr(args, "run_id", None)
    checked = None
    if cmd in ("verify", "report", "index"):
        run = workspace.Workspace(ledger, rid, pid)
        if workspace_study.modeled(run):
            checked = _verify_model(run)
            if cmd == "verify":
                return checked, 0
    if cmd == "semantic" and not args.file:
        from . import workspace_semantic

        run = workspace.Workspace(ledger, rid, pid)
        if "semantic" not in run.status()["next_actions"]:
            raise ConflictError("no pending semantic review")
        return workspace_semantic.packet(run), 0
    if cmd == "index":
        from . import workspace_index

        return workspace_index.publish(run), 0
    if cmd == "report":
        from . import workspace_feedback

        if run.read("inference_dispatch", run.iid):
            from . import release, workspace_inference

            if args.finding or args.threads:
                raise ConflictError("one participant cannot produce study findings")
            release.verify(run)
            report = {
                "participant": workspace_inference.audit(run),
                "scored_study": False,
            }
        elif run.config.mode == "research_only":
            from . import workspace_readonly

            report = workspace_readonly.report(run, args.finding, args.threads)
        elif checked and not workspace_study.board_current(run):
            if args.finding or args.threads:
                raise ConflictError("no reviewed findings are available for this panel")
            research = checked.get("research")
            report = {
                "status": run.run["status"],
                "phase": run.run["phase"],
                "panel": checked.get("panel"),
                "semantic_review": checked.get("semantic_review"),
                "research": research,
                "scored_study": research is not None
                and research["aggregate"] is not None,
            }
        else:
            report = workspace_feedback.show(run, args.finding, args.threads)
        if args.open_index_path:
            from . import workspace_index

            report["pilot"] = workspace_index.publish(run)
        if result := workspace_validation.summary(run):
            report["validation"] = {
                **result,
                "path": str(ledger.artifacts.resolve(result["index"])),
            }
        return report, 0
    if cmd in ("status", "inbox"):
        run = workspace.Workspace(ledger, rid, pid)
        status = run.status()
        if cmd == "inbox" and status["research"]:
            status["designer_briefs"] = [
                {
                    "id": row["id"],
                    "status": row["status"],
                    "brief": json.loads(row["body"]),
                }
                for row in ledger.conn.execute(
                    """SELECT d.id,d.body,j.status FROM documents d JOIN jobs j ON j.input_doc=d.id
                    WHERE d.run=? AND d.iteration=? AND d.kind='revision_brief'
                    AND j.owner='designer' AND j.status='queued' ORDER BY d.rev""",
                    (rid, run.iid),
                )
            ]
        return status, 0
    if cmd == "verify":
        from . import release

        if run.config.mode == "research_only":
            from . import workspace_readonly

            return workspace_readonly.verify(run), 0
        if run.config.mode == "creative_director":
            from . import workspace_directions

            for row in run.db.execute("SELECT id FROM iterations WHERE run=?", (rid,)):
                workspace_directions.verify(run, row["id"])
        if run.iteration["state"] == "frozen":
            from .workspace_archive import load

            scene = load(ledger, run.iid)
            # Recompute every development score from session journals. Restrict
            # each replay to the evidence available when that round was tested.
            for row in run.db.execute(
                "SELECT * FROM iterations WHERE run=? AND state='frozen' ORDER BY number",
                (rid,),
            ):
                workspace_study.audit(workspace.ArchivedStudy(run, row))
            selection = run.read("selection", run.iid)
            validation = None
            if scene["decision"]["action"] == "select":
                winner = workspace_validation.selected(run, scene)
                if run.read("validation_dispatch", run.iid):
                    validation = workspace_validation.audit(run, winner)
                elif run.run["phase"] != "VALIDATING":
                    raise ConflictError("missing validation dispatch")
            elif selection:
                ranking = workspace_history.rank(
                    {
                        a["iteration"]: a["report"]
                        for a in [*workspace_history.prior(run), scene]
                    }
                )
                if any(selection[k] != v for k, v in ranking.items()):
                    raise ConflictError("selection does not match verified archives")
            return {
                "verified": True,
                "commit": scene["commit"],
                "artifacts": len(scene["inventory"]),
                "research": workspace_study.summary(run),
                "selection": workspace_validation.selection(run, validation),
                "validation": validation,
            }, 0
        audit = release.verify(run)
        if run.read("inference_dispatch", run.iid):
            from . import workspace_inference

            audit["participant"] = workspace_inference.audit(run)
        if run.read("study_report", run.iid):
            audit["research"] = workspace_study.audit(run)
        return audit, 0
    if cmd not in (
        "start",
        "pause",
        "resume",
        "cancel",
        "answer",
        "build",
        "study",
        "panel",
        "semantic",
        "validate",
        "feedback",
        "walkthrough",
        "review",
    ):
        raise ValueError("unsupported workspace operation")
    if rid and (not args.request_id or args.expected_revision is None):
        raise ValueError(
            "workspace mutations require --request-id and --expected-revision"
        )
    request = str(UUID(args.request_id)) if args.request_id else new_id()
    expected = getattr(args, "expected_revision", None)
    data = {}
    if cmd == "start":
        data = start_inputs(args, ledger)
    elif cmd == "answer":
        data = {
            "question": args.question,
            "file": json.loads(Path(args.file).read_text()),
        }
    elif cmd == "build":
        data = {"repair_drill": args.repair_drill}
    elif cmd == "study":
        data = {"retry_drill": args.retry_drill}
    elif cmd == "panel":
        data = {
            key: getattr(args, key)
            for key in (
                "model",
                "input_rate",
                "output_rate",
                "run_cap_usd",
                "panel_cap_usd",
                "approve",
            )
        } | {"request_id": request, "expected_revision": expected}
    elif cmd == "semantic":
        path = Path(args.file)
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 1_000_000:
            raise ValueError("expected a regular semantic review file of at most 1 MB")
        data = json.loads(path.read_bytes())
        if not isinstance(data, dict) or "cmd" in data:
            raise ValueError("expected semantic review object")
    elif cmd == "review":
        data = {
            k: getattr(args, k)
            for k in (
                "target",
                "target_revision",
                "action",
                "reason",
                "candidate",
                "change",
                "thread",
            )
        }
        # Keep the fingerprint of existing Phase 5 and 6A review requests.
        if args.direction is not None or args.protect:
            data.update(direction=args.direction, protect=args.protect)
        if args.finding is not None or args.metric is not None:
            data.update(finding=args.finding, metric=args.metric)
    elif cmd == "walkthrough":
        from . import workspace_presentation

        data = workspace_presentation.load(
            Path(args.file), args.target, args.target_revision
        )
    elif cmd == "feedback":
        from . import workspace_feedback

        data = workspace_feedback.load(Path(args.file), args.target, args.finding)
    elif cmd == "cancel":
        data = {"reason": args.reason}
    digest = sha256(json_data([cmd, rid, expected, data]).encode()).hexdigest()

    def replay():
        cached = ledger.conn.execute(
            "SELECT * FROM cli_receipts WHERE id=?", (request,)
        ).fetchone()
        if cached:
            if cached["fingerprint"] != digest:
                raise ConflictError("request ID already belongs to different inputs")
            response = json.loads(cached["response"])
            # Restore may have moved the private project to a new directory.
            response["artifact_paths"] = {"repository": str(ledger.root / "repository")}
            return response, cached["code"]

    if cmd in ("pause", "cancel"):
        # A participant can keep the project lease for minutes. Only queue a
        # signal while an attempt is in flight, before its final checkpoint.
        with ledger.transaction() as db:
            if cached := replay():
                return cached
            run = workspace.Workspace(ledger, rid, pid)
            if (
                workspace_study.modeled(run)
                and db.execute(
                    """SELECT 1 FROM controller_leases l JOIN jobs j ON j.run=?
                   WHERE l.project=? AND l.expires>? AND j.owner='participant'
                   AND j.status='leased'""",
                    (rid, pid, ledger.now()),
                ).fetchone()
            ):
                if (
                    run.run["revision"] != expected
                    or run.run["status"] != "RUNNING"
                    or run.stop_requested()
                    or db.execute(
                        "SELECT 1 FROM requests WHERE id=?", (request,)
                    ).fetchone()
                ):
                    raise ConflictError(
                        "expected a fresh control request for this running panel"
                    )
                run.request_stop(cmd, data, request, expected)
                result = {**run.status(), "request_id": request, "queued": cmd}
                db.execute(
                    "INSERT INTO cli_receipts VALUES(?,?,?,?,?)",
                    (request, rid, digest, json_data(result), 3),
                )
                return result, 3

    with ledger.lease(pid) as token:
        if cached := replay():
            return cached
        if cmd == "start":
            rid = workspace.create(ledger, pid, token, request, data)
        run = workspace.Workspace(ledger, rid, pid, token)
        if cmd not in ("start", "panel"):
            run.command(cmd, data, request, expected)
        with heartbeat(run):
            runtime = run.authorize_panel(data) if cmd == "panel" else None
            try:
                if runtime is None:
                    run.drive()
                else:
                    run.drive(runtime=runtime)
            except LeaseError:
                raise
            except (
                OSError,
                RuntimeError,
                ValueError,
                subprocess.SubprocessError,
            ) as exc:
                run.block(exc)
        result = run.status() | {"request_id": request}
        code = (
            0
            if result["status"] in ("CANCELLED", "FINISHED")
            or result["handoff"]
            and result["status"] == "RUNNING"
            else 3
        )
        if result["status"] == "BLOCKED":
            code = 5
        with ledger.transaction() as db:
            ledger._check_lease(pid, token)
            db.execute(
                "INSERT INTO cli_receipts VALUES(?,?,?,?,?)",
                (request, rid, digest, json_data(result), code),
            )
        return result, code


def archive(args, ledger):
    from . import workspace_archive

    if args.view == "list":
        keys = (
            "iteration",
            "run_id",
            "branch",
            "number",
            "parent",
            "commit",
            "build_digest",
            "archive_ref",
        )
        return {
            "archives": [
                {k: a[k] for k in keys} for a in workspace_archive.list_archives(ledger)
            ]
        }
    from . import archive_views

    scene = workspace_archive.load(ledger, args.iteration, verify=args.view == "play")
    if args.view == "show":
        return archive_views.show(ledger, scene, interactive=args.interactive)
    if args.view == "compare":
        return archive_views.compare(
            ledger, scene, workspace_archive.load(ledger, args.other, verify=False)
        )
    return archive_views.play(ledger, scene, args.frame, interactive=args.interactive)
