"""Command routing and preflight for the local design-loop workspace."""

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import UUID

from . import budgets, config, controller, pilot
from .adapters import build, paper
from .heartbeat import heartbeat
from .storage import ConflictError, LeaseError, Ledger, StorageError, new_id

READS = {"index", "status", "inbox", "report", "verify"}


def parser():
    base = argparse.ArgumentParser(prog="design-loop")
    commands = base.add_subparsers(dest="cmd", required=True)
    archive = commands.add_parser("archive", help="inspect frozen workspace iterations")
    views = archive.add_subparsers(dest="view", required=True)
    for view in ("list", "show", "compare", "play"):
        sub = views.add_parser(view)
        sub.add_argument("project" if view == "list" else "iteration")
        sub.add_argument("--json", action="store_true")
        if view == "compare":
            sub.add_argument("other")
        if view == "play":
            sub.add_argument("--frame", required=True)
        if view in ("show", "play"):
            sub.add_argument("--interactive", action="store_true")
    schema = commands.add_parser("schema", help="export workspace JSON schemas")
    schema.add_argument("name", nargs="?")
    schema.add_argument("--json", action="store_true")
    canvas = commands.add_parser("canvas", help="exercise the disposable Penny canvas")
    canvas.add_argument("action", choices=["proof"])
    canvas.add_argument(
        "--editor", action="store_true", help="drag and reopen in Chromium"
    )
    canvas.add_argument("--json", action="store_true")
    sandbox = commands.add_parser("sandbox", help="test authoring isolation")
    sandbox.add_argument("action", choices=["probe"])
    sandbox.add_argument("--json", action="store_true")
    for name in (
        "init",
        "doctor",
        "start",
        "status",
        "inbox",
        "index",
        "walkthrough",
        "report",
        "verify",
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
        "review",
        "retry",
        "extend",
        "claim",
        "submit",
        "attach-copy",
        "purge-expired",
        "reconcile-cost",
    ):
        p = commands.add_parser(name)
        p.add_argument("--json", action="store_true")
        if name not in READS and name != "doctor":
            p.add_argument("--request-id")
        if name == "doctor":
            mode = p.add_mutually_exclusive_group()
            mode.add_argument("--offline", action="store_true")
            mode.add_argument("--live", action="store_true")
            mode.add_argument(
                "--phase1",
                action="store_true",
                help="run trusted editor and sandbox proofs",
            )
            mode.add_argument(
                "--legacy-host",
                action="store_true",
                help="check the earlier file-based host and SDK workflow",
            )
            p.add_argument(
                "--probe-model",
                action="store_true",
                help="authorize a small billable SDK vision call with --legacy-host",
            )
            p.add_argument(
                "--proof-run", help="verify participant evidence from a restored run"
            )
        elif name == "init":
            p.add_argument("--project", required=True)
            p.add_argument("--brief", required=True)
            p.add_argument("--config")
        elif name == "start":
            p.add_argument("project")
            p.add_argument("--study", required=True)
            p.add_argument(
                "--mode",
                choices=[
                    "supervised",
                    "autonomous",
                    "research_only",
                    "creative_director",
                ],
            )
            p.add_argument("--offline", action="store_true")
            p.add_argument("--source-file")
            p.add_argument(
                "--source-ref",
                help="use the registered workspace snapshot fixture:penny",
            )
            p.add_argument(
                "--sandbox-jobs",
                action="store_true",
                help="require OS isolation for scripted workspace jobs",
            )
            p.add_argument("--agent-adapter", choices=["scripted", "sdk"])
            p.add_argument("--from-iteration")
            p.add_argument("--branch")
        else:
            p.add_argument("run_id")
            if name not in READS:
                p.add_argument("--expected-revision", type=int)
        if name == "build":
            p.add_argument(
                "--repair-drill",
                action="store_true",
                help="compile and measure the known 8 px defect before its repair",
            )
        if name == "study":
            p.add_argument(
                "--retry-drill",
                action="store_true",
                help="interrupt one browser attempt and require a fresh context",
            )
        if name == "panel":
            from .workspace_panel import APPROVAL

            for flag in (
                "model",
                "input-rate",
                "output-rate",
                "run-cap-usd",
                "panel-cap-usd",
            ):
                p.add_argument("--" + flag, required=True)
            p.add_argument(
                "--approve",
                required=True,
                help=f'after inspecting panel_target, enter "{APPROVAL}"',
            )
        if name == "semantic":
            p.add_argument("--file", help="submit a review of the blinded answers")
        if name == "walkthrough":
            p.add_argument("--target", required=True)
            p.add_argument("--target-revision", type=int, required=True)
            p.add_argument("--file", required=True)
        if name == "feedback":
            p.add_argument("--target", required=True, help="current research.review_id")
            p.add_argument(
                "--file", required=True, help="feedback command or Penny.comments.json"
            )
            p.add_argument("--finding")
        if name == "report":
            p.add_argument("--finding")
            p.add_argument(
                "--threads",
                help="preview the selected open threads as a revision brief",
            )
            p.add_argument("--open-index-path", action="store_true")
        if name in ("review", "cancel", "extend"):
            p.add_argument("--reason", required=True)
        if name == "answer":
            p.add_argument("question")
        if name in ("answer", "submit"):
            p.add_argument("--file", required=True)
        if name == "review":
            p.add_argument("--action", required=True)
            p.add_argument("--direction")
            p.add_argument("--target-revision", type=int)
            p.add_argument("--change", choices=["labels", "overview"])
            p.add_argument("--thread")
            p.add_argument("--finding")
            p.add_argument("--metric")
            p.add_argument("--candidate")
            p.add_argument(
                "--protect",
                action="append",
                default=[],
                choices=["section-labels", "overview-copy", "dashboard", "employer"],
            )
            p.add_argument("--target")
        if name == "reconcile-cost":
            p.add_argument("--charge", required=True)
            p.add_argument("--provider-ref", required=True)
            p.add_argument("--reason", required=True)
            p.add_argument("--actual-microdollars", type=int, required=True)
        if name == "extend":
            p.add_argument("--limit", type=float, required=True)
        if name in ("claim", "retry", "submit"):
            p.add_argument("--job", required=True)
            p.add_argument(
                "--actor",
                choices=[
                    "controller",
                    "designer",
                    "engineer",
                    "qa",
                    "researcher",
                    "generator",
                ],
            )
        if name == "submit":
            p.add_argument("--attempt", type=int, required=True)
        if name == "attach-copy":
            p.add_argument("--file-id", required=True)
            p.add_argument("--destination")
    return base


def doctor(live, probe_model=False, proof_run=None):
    checks = {"python": sys.version.split()[0], "sqlite": sqlite3.sqlite_version}
    blockers = []
    try:
        checks["node"] = build.execute(["node", "--version"], build.ROOT)
        if tuple(map(int, checks["node"].lstrip("v").split("."))) < (22, 12):
            blockers.append("Node 22.12+ required")
        with tempfile.TemporaryDirectory(dir=build.ROOT) as tmp:
            root = Path(tmp)
            with Ledger(root) as db:
                checks["schema"] = db.conn.execute("PRAGMA user_version").fetchone()[0]
                checks["json"] = bool(
                    db.conn.execute("SELECT json_valid('{}')").fetchone()[0]
                )
            source = paper.prepare(root, "probe-source")
            paper.verify(source, paper.prepare(root, "probe-copy", source))
            checks["fixture_copy"] = True
            checks["browser"] = build.worker("probe", root / "probe")
            specs = pilot.interactions(source)
            cfg = config.RunConfig(paper_adapter="offline", agent_adapter="scripted")
            meta = build.build(
                root,
                root / "builds",
                1,
                None,
                source["snapshot"],
                design=source,
                interaction_spec=specs,
            )
            checks["production_bundle"] = meta["build_digest"]
            qa = pilot.gate(
                root,
                meta,
                source,
                1,
                cfg,
                run_id=new_id(),
                iteration_id=new_id(),
                interaction_spec=specs,
            )
            checks["qa"] = {c["key"]: c["result"] for c in qa["gates"]["checks"]}
            if qa["gates"]["open_blockers"] or not all(
                c["result"] == "pass" for c in qa["gates"]["checks"] if c["required"]
            ):
                blockers.append("Penny QA failed")
    except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
        blockers.append(str(exc))
    checks["isolation"] = build.sandbox_probe()
    if live:
        from .adapters import agents

        if not checks["isolation"]["available"]:
            blockers.append("untrusted imports unavailable until sandbox checks pass")
        try:
            max_input = int(os.environ.get("DESIGN_LOOP_MODEL_MAX_INPUT_TOKENS", "0"))
            price = budgets.estimate_model_cost(
                max_input,
                4096,
                os.getenv("DESIGN_LOOP_INPUT_USD_PER_MILLION"),
                os.getenv("DESIGN_LOOP_OUTPUT_USD_PER_MILLION"),
            )
            checks["worst_case_microdollars_per_call"] = (
                price if max_input > 0 else None
            )
            if price is None or max_input <= 0:
                blockers.append(
                    "configure the model input ceiling and both token rates"
                )
        except ValueError:
            blockers.append("invalid model input ceiling or token rates")
        checks["model"] = (
            agents.probe_sdk()
            if probe_model
            else {
                "available": False,
                "reason": "--probe-model required for a billable vision probe",
            }
        )
        if not checks["model"]["available"]:
            blockers.append(checks["model"].get("reason", "vision probe failed"))
        if proof_run:
            base = Path(os.environ.get("DESIGN_LOOP_PROJECTS", "projects")).resolve()
            with Ledger(locate(base, proof_run)) as db:
                c = controller.Controller(db, proof_run, db.project_for_run(proof_run))
                if (
                    c.offline
                    or c.run["status"] != "FINISHED"
                    or not c.read("live_export", c.iid)
                ):
                    blockers.append("no completed host export in proof run")
                else:
                    c.verify_release(c.iteration)
                    checks["host_export"] = proof_run
                    if (
                        c.config.mode == "research_only"
                        or not c.iteration["source_file"]
                    ):
                        blockers.append("whole-file copy not tested")
        else:
            blockers.append(
                "supply --proof-run with a completed supervised disposable host copy"
            )
    elif probe_model or proof_run:
        raise ValueError(
            "use --live for Truecanvas evidence or --legacy-host for the SDK probe"
        )
    return {
        "ready": not blockers,
        "mode": "live" if live else "offline",
        "checks": checks,
        "blockers": blockers,
    }, 5 if blockers else 0


def project_dir(base, name):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}", name):
        raise ValueError("invalid project name")
    root = base / name
    if root.is_symlink():
        raise ValueError("project symlinks not allowed")
    return root


def locate(base, rid, *, iteration=False):
    UUID(rid)
    for path in base.glob("*/ledger.sqlite"):
        if path.is_symlink() or path.parent.is_symlink():
            continue
        conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
        try:
            if conn.execute(
                "SELECT 1 FROM iterations WHERE id=?"
                if iteration
                else "SELECT 1 FROM runs WHERE id=?",
                (rid,),
            ).fetchone():
                return path.parent
        finally:
            conn.close()
    raise ValueError("unknown iteration" if iteration else "unknown run")


def dispatch(args):
    cmd = args.cmd
    if cmd == "schema":
        from .contracts import schema

        return schema(args.name), 0
    if cmd in {"canvas", "sandbox"} or (cmd == "doctor" and args.phase1):
        from . import phase1

        if cmd == "canvas":
            return phase1.canvas_proof(editor=args.editor), 0
        if cmd == "sandbox":
            return phase1.sandbox_proof()
        if args.probe_model or args.proof_run:
            raise ValueError("--phase1 cannot be combined with live probes")
        return phase1.doctor()
    if cmd == "doctor" and args.live:
        from . import workspace_live

        if args.probe_model:
            raise ValueError(
                "use the approved manual workflow for Fireworks inference or --legacy-host for the SDK probe"
            )
        if not args.proof_run:
            return workspace_live.doctor()
        from .workspace import Workspace

        base = Path(os.environ.get("DESIGN_LOOP_PROJECTS", "projects")).resolve()
        with Ledger(locate(base, args.proof_run)) as ledger:
            rid = args.proof_run
            if ledger.get_run(rid)["workflow_version"] != 3:
                raise ValueError("expected a Truecanvas workspace proof")
            return workspace_live.doctor(
                Workspace(ledger, rid, ledger.project_for_run(rid))
            )
    if cmd == "doctor":
        return doctor(args.legacy_host, args.probe_model, args.proof_run)
    base = Path(os.environ.get("DESIGN_LOOP_PROJECTS", "projects")).resolve()
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    if cmd == "archive":
        from . import workspace_cli

        root = (
            project_dir(base, args.project)
            if args.view == "list"
            else locate(base, args.iteration, iteration=True)
        )
        if not (root / "ledger.sqlite").is_file():
            raise ValueError("unknown project")
        with Ledger(root) as ledger:
            return workspace_cli.archive(args, ledger), 0
    root = (
        project_dir(base, args.project)
        if cmd in ("init", "start")
        else locate(base, args.run_id)
    )
    if cmd == "init":
        data = config._load_mapping(args.brief)
        if isinstance(data.get("product"), dict) and "source_ref" in data["product"]:
            from .workspace import Brief

            brief = Brief.model_validate(data)
        else:
            brief = config.BriefInput.model_validate(data)
        cfg = config.load_config(args.config)
        payload = {
            "brief": brief.model_dump(mode="json"),
            "config": cfg.model_dump(mode="json"),
            "request_id": args.request_id,
        }
        if root.exists():
            if (
                not args.request_id
                or json.loads((root / "project.json").read_text()) != payload
            ):
                raise ConflictError("project already exists")
        else:
            root.mkdir(mode=0o700)
            with Ledger(root) as ledger:
                ledger.create_project(args.project)
            paper.save(root / "project.json", payload)
        return {"project": args.project, "path": str(root)}, 0
    if not (root / "ledger.sqlite").is_file():
        raise ValueError("initialize project first")
    with Ledger(root) as ledger:
        pid = ledger.conn.execute("SELECT id FROM projects").fetchone()[0]
        if cmd == "start":
            saved_project = json.loads((root / "project.json").read_text())
            use_workspace = (
                (
                    args.from_iteration
                    and ledger.conn.execute(
                        "SELECT 1 FROM iterations i JOIN runs r ON i.run=r.id WHERE i.id=? AND r.workflow_version=3",
                        (args.from_iteration,),
                    ).fetchone()
                )
                or args.source_ref is not None
                or args.sandbox_jobs
                or "source_ref" in saved_project["brief"]["product"]
            )
        else:
            row = ledger.get_run(args.run_id)
            if row["legacy_readonly"]:
                if cmd not in READS:
                    raise ConflictError("migrated legacy run is read-only")
                index = ledger.artifacts.resolve(f"runs/{args.run_id}/index.html")
                result = {
                    **{k: row[k] for k in ("revision", "phase", "status", "reason")},
                    "run_id": args.run_id,
                    "legacy_readonly": True,
                    "next_actions": [],
                    "artifact_paths": {"index": str(index)} if index.is_file() else {},
                }
                if cmd == "verify":
                    result["verified_legacy_files"] = ledger.artifacts.verify(
                        run_id=args.run_id
                    )
                    result["workspace_build_verified"] = False
                return result, 0
            use_workspace = row["workflow_version"] == 3
        if use_workspace:
            from . import workspace_cli

            return workspace_cli.dispatch(args, ledger, pid)
        if cmd in (
            "build",
            "study",
            "panel",
            "semantic",
            "validate",
            "feedback",
            "index",
            "walkthrough",
        ):
            raise ValueError(f"{cmd} requires a workspace run")
        if cmd == "verify":
            return controller.Controller(ledger, args.run_id, pid).audit_run(), 0
        if cmd in READS:
            return controller.Controller(ledger, args.run_id, pid).status(), 0
        request = args.request_id or new_id()
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,120}", request):
            raise ValueError("invalid request id")
        data = {
            k: v
            for k, v in vars(args).items()
            if k not in ("cmd", "request_id", "expected_revision", "run_id", "json")
        }
        if cmd == "review":
            for key in (
                "target_revision",
                "thread",
                "change",
                "candidate",
                "finding",
                "metric",
            ):
                if data.pop(key) is not None:
                    raise ValueError("workspace review options require a workspace run")
        if "file" in data:
            data["file"] = json.loads(Path(data["file"]).read_text())
        if cmd == "start":
            data.pop("source_ref")
            data.pop("sandbox_jobs")
            saved = json.loads((root / "project.json").read_text())
            brief = config.BriefInput.model_validate(saved["brief"])
            opts = {k: data[k] for k in ("mode", "branch") if data[k]}
            if args.offline:
                opts.update(paper_adapter="offline", agent_adapter="scripted")
            if args.agent_adapter:
                opts.update(agent_adapter=args.agent_adapter)
            cfg = config.RunConfig.model_validate(saved["config"] | opts)
            study = config.load_study(args.study, cfg)
            data["study"] = study.model_dump(mode="json")
            if cfg.paper_adapter in ("offline", "fixture"):
                if (
                    cfg.devices != config.default_devices()
                    or cfg.browser.locale != "en-US"
                    or cfg.browser.timezone != "UTC"
                ):
                    raise ValueError(
                        "Penny requires the calibrated desktop and mobile devices, en-US and UTC"
                    )
                if not cfg.browser.trace or not cfg.browser.screenshots:
                    raise ValueError("Penny requires trace and screenshot evidence")
                if cfg.max_iterations > 3:
                    raise ValueError("Penny supports up to three editions")
                if args.source_file and args.source_file != "fixture:penny":
                    raise ValueError("offline adapter only reads fixture:penny")
                if (
                    study.scenarios
                    != config.load_study(
                        build.ROOT / "examples/profile/study.yaml", cfg
                    ).scenarios
                ):
                    raise ValueError("scripted pilot requires the Penny scenario")
        elif args.json and (args.expected_revision is None or not args.request_id):
            raise ValueError(
                "automated mutation requires --expected-revision and --request-id"
            )
        receipt_path = root / "receipts" / (request + ".json")
        fingerprint = paper.digest(
            [
                cmd,
                data,
                getattr(args, "run_id", None),
                getattr(args, "expected_revision", None),
            ]
        )
        if cmd in ("claim", "submit", "retry") and data.get("actor"):
            from .adapters.host import authenticate

            if not authenticate(data["actor"]):
                raise ConflictError("invalid host role token")

        def replay():
            row = ledger.conn.execute(
                "SELECT * FROM cli_receipts WHERE id=?", (request,)
            ).fetchone()
            if not row:
                return None
            if row["fingerprint"] != fingerprint:
                raise ConflictError("request id reused for different inputs")
            result = json.loads(row["response"])
            if cmd == "claim" and result.get("work_order"):
                from .adapters.host import authenticate

                if not authenticate(result["actor"]):
                    raise ConflictError("authenticated host required to replay claim")
                if "artifact_paths" not in result:
                    return result, row["code"]
            old = Path(result["artifact_paths"]["index"]).parent
            base_dir = root / "runs" / str(UUID(result["run_id"]))
            result["artifact_paths"] = {
                "index": str(base_dir / "index.html"),
                "iteration": str(base_dir / str(UUID(result["active_iteration"]))),
            }
            for item in result["pending"]:
                if "report" in item:
                    item["report"] = str(
                        base_dir / Path(item["report"]).relative_to(old)
                    )
            return result, row["code"]

        def save_receipt(db, result, code):
            db.execute(
                "INSERT INTO cli_receipts VALUES(?,?,?,?,?)",
                (
                    request,
                    result.get("run_id") or args.run_id,
                    fingerprint,
                    json.dumps(result),
                    code,
                ),
            )

        cached = replay()
        if cached:
            return cached
        if cmd in ("pause", "cancel"):
            # Dispatch checks the signal before leasing more work. Never steal the writer's lease.
            with ledger.transaction() as db:
                active = db.execute(
                    "SELECT 1 FROM controller_leases WHERE project=? AND expires>?",
                    (pid, ledger.now()),
                ).fetchone()
                if active:
                    c = controller.Controller(ledger, args.run_id, pid)
                    rev = c.run["revision"]
                    if c.run["status"] != "RUNNING" or args.expected_revision not in (
                        None,
                        rev,
                    ):
                        raise ConflictError("stale or inactive run")
                    if db.execute(
                        "SELECT 1 FROM requests WHERE id=?", (request,)
                    ).fetchone():
                        raise ConflictError("request id already in use")
                    db.execute(
                        "INSERT INTO control_requests VALUES(?,?,?,?,?,NULL)",
                        (
                            request,
                            c.rid,
                            cmd,
                            data.get("reason", "operator pause"),
                            rev,
                        ),
                    )
                    result = {**c.status(), "request_id": request, "queued": cmd}
                    save_receipt(db, result, 3)
                    return result, 3

        with ledger.lease(pid) as token:
            cached = replay()
            if cached:
                return cached
            extra = {}
            if cmd == "start":
                rid = controller.create(
                    ledger, token, pid, request, data, brief, cfg, study
                )
                c = controller.Controller(ledger, rid, pid, token)
            else:
                c = controller.Controller(ledger, args.run_id, pid, token)
                if cmd != "cancel":
                    ledger.artifacts.verify(run_id=c.rid)
                if cmd == "review" and c.run["phase"] == "AWAITING_REVIEW":
                    c.verify_release(c.iteration)
                    if data.get("target") and data["target"] != c.iid:
                        chosen = ledger.conn.execute(
                            "SELECT * FROM iterations WHERE run=? AND id=? AND state='frozen'",
                            (c.rid, data["target"]),
                        ).fetchone()
                        if not chosen:
                            raise ValueError("unknown frozen candidate")
                        c.verify_release(chosen)
                if cmd == "purge-expired":
                    if args.expected_revision not in (None, c.run["revision"]):
                        raise ConflictError("stale maintenance request")
                    extra = {"removed": ledger.artifacts.purge_expired(pid, token)}
                    for row in ledger.conn.execute(
                        "SELECT id FROM runs WHERE id!=?", (c.rid,)
                    ):
                        controller.Controller(ledger, row["id"], pid, token).index()
                else:
                    extra = c.command(cmd, data, request, args.expected_revision)
                if cmd == "extend":
                    c = controller.Controller(ledger, args.run_id, pid, token)
            if cmd in (
                "start",
                "answer",
                "resume",
                "review",
                "submit",
                "extend",
                "attach-copy",
            ) and extra.get("accepted", True):
                with heartbeat(c):
                    ledger.artifacts.verify(run_id=c.rid)
                    try:
                        c.drive()
                    except (
                        TimeoutError,
                        subprocess.TimeoutExpired,
                        build.BuildTimeout,
                    ) as exc:
                        c.retry_later(exc)
                        c.index()
                    except (OSError, RuntimeError, ValueError) as exc:
                        if c.run["status"] != "RUNNING":
                            raise
                        if isinstance(exc, StorageError) and not isinstance(
                            exc, (budgets.BudgetExhausted, budgets.RatesUnavailable)
                        ):
                            raise
                        c.advance(
                            None,
                            str(exc)[:1200],
                            status="BUDGET_EXHAUSTED"
                            if isinstance(exc, budgets.BudgetExhausted)
                            else "BLOCKED",
                        )
                        c.index()
            else:
                c.index()
            if cmd == "claim" and extra.get("work_order", {}).get("kind") in {
                "impression-review",
                "impression-review-tiebreak",
            }:
                result = {
                    k: extra[k]
                    for k in (
                        "work_order",
                        "operation",
                        "evidence_schema",
                        "actor",
                        "job",
                        "attempt",
                        "input_revision",
                    )
                }
                result.update(revision=c.run["revision"], request_id=request)
            else:
                result = {**extra, **c.status(), "request_id": request}
            code = (
                4
                if extra.get("accepted") is False
                else 3
                if cmd not in ("claim", "purge-expired", "reconcile-cost")
                and (
                    result["status"]
                    in ("PAUSED", "BLOCKED", "BUDGET_EXHAUSTED", "RETRY_PENDING")
                    or result["pending"]
                )
                else 0
            )
            with ledger.transaction() as db:
                ledger._check_lease(pid, token)
                save_receipt(db, result, code)
            # A portable convenience copy. Only the transactional ledger authorizes replay.
            if not receipt_path.parent.is_symlink():
                try:
                    paper.save(
                        receipt_path,
                        {"digest": fingerprint, "response": result, "code": code},
                    )
                except OSError:
                    pass
            return result, code


def main():
    os.umask(0o077)
    args = parser().parse_args()
    try:
        result, code = dispatch(args)
    except (ConflictError, LeaseError, sqlite3.IntegrityError) as exc:
        result, code = {"error": str(exc)}, 4
    except (ValueError, FileNotFoundError) as exc:
        result, code = {"error": str(exc)}, 2
    except (RuntimeError, StorageError, sqlite3.Error, OSError) as exc:
        result, code = {"error": str(exc)}, 5
    print(json.dumps(result, ensure_ascii=False, indent=None if args.json else 2))
    return code


if __name__ == "__main__":
    sys.exit(main())
