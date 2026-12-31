"""Short, revision-fenced checkpoints around external work."""

import json
import os
from datetime import UTC, datetime, timedelta

from . import budgets, config, evaluation, models, pilot, research
from .adapters import build, paper
from .history import write_index
from .integrity import Evidence
from .storage import ConflictError, new_id, utc_now
from .transitions import TERMINAL_STATUSES


def create(ledger, token, pid, request_id, inputs, brief, cfg, study):
    def initialize(db, _):
        rid = new_id()
        branch = db.execute(
            "SELECT * FROM branches WHERE project=? AND name=?", (pid, cfg.branch)
        ).fetchone()
        origin = inputs.get("from_iteration")
        if branch and (origin or branch["head"]):
            raise ValueError("start a fresh branch with --branch and --from-iteration")
        if not branch:
            bid = new_id()
            db.execute(
                "INSERT INTO branches VALUES (?,?,?,?,NULL)",
                (bid, pid, cfg.branch, origin),
            )
        else:
            bid = branch["id"]
        db.execute(
            """INSERT INTO runs(id,branch,mode,phase,status,config,updated)
             VALUES(?,?,?,'INITIALIZED','RUNNING',?,?)""",
            (rid, bid, cfg.mode, cfg.model_dump_json(), utc_now()),
        )
        source = inputs.get("source_file") or brief.product.source_file
        if origin:
            if source:
                raise ValueError(
                    "choose a frozen origin or an external source, not both"
                )
            original = db.execute(
                "SELECT paper_file,run FROM iterations WHERE id=? AND state='frozen'",
                (origin,),
            ).fetchone()
            if not original:
                raise ValueError("fork origin must be a frozen iteration")
            source = original["paper_file"]
        if cfg.mode == "research_only" and not source:
            raise ValueError("research_only requires --source-file")
        iid = ledger.reserve_iteration(db, rid, parent=origin, source_file=source)
        if origin:
            inherited = ledger.latest_document(original["run"], "protections", origin)
            if inherited:
                ledger.append_document(
                    db,
                    rid,
                    "protections",
                    iid,
                    "controller",
                    {
                        "keys": json.loads(inherited["body"])["keys"],
                        "inherited_from": origin,
                    },
                    iteration_id=iid,
                )
        for kind, obj in (("brief", brief), ("study", study), ("config", cfg)):
            ledger.append_document(
                db,
                rid,
                kind,
                "initial",
                "human",
                obj.model_dump(mode="json"),
                iteration_id=iid,
            )
        return {"run_id": rid}

    return ledger.mutate(
        request_id=request_id,
        project_id=pid,
        token=token,
        inputs=inputs,
        actor="human",
        reason="start",
        apply=initialize,
    )["run_id"]


def available_directions(current, protected):
    choices = {
        "labels": "Clarify section names while preserving layout",
        "overview": "Explain the profile sections with additional overview copy",
    }
    return {
        name: choices[name]
        for name, target in (("labels", 2), ("overview", 3))
        if current != target
        and not ("section-labels" in protected and 2 in (current, target))
        and not ("overview-copy" in protected and 3 in (current, target))
    }


class RunContext:
    """Shared run state, revision checkpoints and private study rosters."""

    brief_type = config.BriefInput

    def __init__(self, ledger, rid, pid, token=None):
        self.ledger, self.db, self.root = ledger, ledger.conn, ledger.root
        self.rid, self.pid, self.token = rid, pid, token
        self.config = config.RunConfig.model_validate_json(self.run["config"])
        self.study = config.StudyInput.model_validate(self.read("study", "initial"))
        self.brief = self.brief_type.model_validate(self.read("brief", "initial"))
        self.base = self.root / "runs" / rid

    @property
    def run(self):
        return self.db.execute("SELECT * FROM runs WHERE id=?", (self.rid,)).fetchone()

    @property
    def iteration(self):
        return self.db.execute(
            "SELECT * FROM iterations WHERE run=? ORDER BY number DESC LIMIT 1",
            (self.rid,),
        ).fetchone()

    @property
    def iid(self):
        return self.iteration["id"]

    @property
    def offline(self):
        return self.config.paper_adapter in ("offline", "fixture")

    def candidate_folder(self, it):
        root = self.base / it["id"]
        repair = self.read("repair", it["id"])
        return root / "repairs" / str(repair["cycle"]) if repair else root

    def stop_requested(self):
        return self.db.execute(
            "SELECT * FROM control_requests WHERE run=? AND applied IS NULL",
            (self.rid,),
        ).fetchone()

    def apply_control(self):
        request = self.stop_requested()
        if request is None:
            return False

        def apply(db, run):
            db.execute(
                "UPDATE control_requests SET applied=? WHERE id=?",
                (utc_now(), request["id"]),
            )
            return self.move(
                status="CANCELLED" if request["command"] == "cancel" else "PAUSED",
                reason=request["reason"],
            )

        self.checkpoint(
            "apply operator request", apply, inputs={"signal": request["id"]}
        )
        return True

    def read(self, kind, key, default=None):
        doc = self.ledger.latest_document(self.rid, kind, key)
        return json.loads(doc["body"]) if doc else default

    def put(self, kind, key, value, author="controller", iid=None):
        return self.ledger.append_document(
            self.db, self.rid, kind, key, author, value, iteration_id=iid or self.iid
        )

    def checkpoint(self, reason, apply, *, request_id=None, expected=None, inputs=None):
        self.ledger.renew_lease(self.pid, self.token, self.config.limits.lease_seconds)
        if request_id and expected is None:
            # Interactive retries without an explicit revision must reuse the
            # compare-and-swap value of the original committed command.
            old = self.db.execute(
                "SELECT receipt FROM requests WHERE id=?", (request_id,)
            ).fetchone()
            if old and old[0]:
                expected = json.loads(old[0])["revision"] - 1
        return self.ledger.mutate(
            request_id=request_id or new_id(),
            run_id=self.rid,
            project_id=self.pid,
            token=self.token,
            expected_revision=self.run["revision"] if expected is None else expected,
            inputs=inputs or {"step": reason},
            actor="human" if inputs else "controller",
            reason=reason,
            apply=apply,
        )

    def move(self, phase=None, status=None, reason=None):
        self.ledger.set_state(
            self.db, self.rid, phase=phase, status=status, reason=reason, guard=True
        )
        if status in TERMINAL_STATUSES:
            self.close_recordings()
            self.index()
        return {}

    def advance(self, phase, reason, extra=None, status=None):
        def apply(db, run):
            if extra:
                extra()
            return self.move(phase, status, reason)

        self.checkpoint(reason, apply)

    def panel(self, it, holdout=False):
        key = "holdout" if holdout else str(it["number"])
        saved = self.read("roster", key)
        if saved is not None:
            return [evaluation.Assignment.model_validate(item) for item in saved]
        # Support runs started before the private roster checkpoint was introduced.
        return research.make_panel(
            self.brief,
            self.study,
            self.config,
            iteration=it["number"],
            holdout=holdout,
            run_key=self.rid,
        )

    def lock_study(self):
        """Reserve every roster before seeing the design. Release validation only after selection."""
        first = self.iteration["number"]
        development = {
            number: self.panel({"number": number})
            for number in range(first, max(first, self.config.max_iterations) + 1)
        }
        for panel in development.values():
            research.check_development_panel(self, panel)
        cohort = research.reserve_holdout(self, first, development)
        self.put(
            "roster",
            "holdout",
            [a.model_dump(mode="json") for a in cohort],
            "generator",
        )
        holdout_ids = list(dict.fromkeys(a.profile_id for a in cohort))
        for number, panel in development.items():
            self.put(
                "roster",
                str(number),
                [a.model_dump(mode="json") for a in panel],
                "generator",
            )
            plan = models.StudyPlan(
                scenario_ids=list(self.study.scenarios),
                required_devices=self.study.required_devices
                or list(self.config.devices),
                profile_ids=list(dict.fromkeys(a.profile_id for a in panel)),
                holdout_ids=holdout_ids,
                rubric_ref=self.ledger.latest_document(self.rid, "study", "initial")[
                    "id"
                ],
                config_ref=self.ledger.latest_document(self.rid, "config", "initial")[
                    "id"
                ],
                model_refs=[self.config.agent_adapter + "-v1"],
                exclusions=self.study.exclusions,
            )
            self.put("study_plan", str(number), plan.model_dump())


class Controller(RunContext, Evidence):
    def status(self):
        run, it = self.run, self.iteration
        phase, state = run["phase"], run["status"]
        pending = [
            dict(row)
            for row in self.db.execute(
                "SELECT id,owner,status,attempt,lease_until,error FROM jobs WHERE run=? AND status NOT IN ('completed','cancelled')",
                (self.rid,),
            )
        ]
        actions = ["cancel"]
        if state in TERMINAL_STATUSES:
            actions = ["report"]
        elif phase == "AWAITING_REVIEW":
            packet = self.read("review_packet", it["id"])
            if "report" in packet:
                target = self.db.execute(
                    "SELECT * FROM iterations WHERE id=?",
                    (packet.get("candidate", it["id"]),),
                ).fetchone()
                location = self.candidate_folder(target)
                packet["report"] = str(
                    (location / "validation" if packet.get("validation") else location)
                    / "reports/report.html"
                )
            pending.append(packet)
            actions += ["review"]
        elif phase == "AWAITING_CLARIFICATION":
            pending.insert(0, self.read("question", "CLR-001"))
            actions += ["answer" if state == "RUNNING" else "resume"]
        elif state == "BUDGET_EXHAUSTED":
            actions += ["extend"]
        elif (
            state == "RUNNING"
            and pending
            and (not self.offline or self.config.agent_adapter == "sdk")
        ):
            actions += ["pause"]
            if any(j["status"] in ("queued", "retry_pending") for j in pending):
                actions.append("claim")
            if any(j["status"] == "leased" for j in pending):
                actions.append("submit")
            if self.read("host_copy_intent", it["id"]) and not self.read(
                "host_working", it["id"]
            ):
                actions.append("attach-copy")
            actions += ["retry", "resume"]
        elif state == "BLOCKED" and not self.offline:
            if self.read("host_copy_intent", it["id"]) and not self.read(
                "host_working", it["id"]
            ):
                actions.append("attach-copy")
            actions.append("resume")
        else:
            actions += ["resume"]
            if state == "RUNNING":
                actions += ["pause"]
        cap = self.config.limits.cost_limit_usd
        started = self.db.execute(
            "SELECT min(created) FROM documents WHERE run=?", (self.rid,)
        ).fetchone()[0]
        elapsed = (
            datetime.fromisoformat(run["updated"])
            if state in TERMINAL_STATUSES
            else datetime.now(UTC)
        ) - datetime.fromisoformat(started)
        return {
            "queued_control": signal["command"]
            if (signal := self.stop_requested())
            else None,
            "elapsed_seconds": max(0, int(elapsed.total_seconds())),
            "remaining_microdollars": None
            if cap is None
            else max(
                0, budgets.usd_to_microdollars(cap) - run["spent"] - run["reserved"]
            ),
            "last_checkpoint": run["reason"],
            "attempts": [
                dict(row)
                for row in self.db.execute(
                    """SELECT a.id,a.cohort,a.device,s.attempt,s.counted,s.outcome FROM assignments a
                LEFT JOIN sessions s ON s.assignment=a.id WHERE a.iteration IN (?,?) ORDER BY a.id,s.attempt""",
                    (it["id"], run["selected"]),
                )
            ],
            "retry": self.read("retry", it["id"]) if state == "RETRY_PENDING" else None,
            "run_id": self.rid,
            "revision": run["revision"],
            "phase": phase,
            "status": state,
            "branch": self.config.branch,
            "mode": run["mode"],
            "active_iteration": it["id"],
            "number": it["number"],
            "file_id": it["paper_file"],
            "url": it["url"],
            "build": it["git_commit"],
            "selected": run["selected"],
            "pending": pending,
            "next_actions": actions,
            "reason": run["reason"],
            "updated": run["updated"],
            "uncertain_charges": [
                dict(r)
                for r in self.db.execute(
                    """SELECT c.id,c.provider_ref,c.reserved FROM charges c
              JOIN jobs j ON j.id=c.job WHERE j.run=? AND c.status='unknown'""",
                    (self.rid,),
                )
            ],
            "spent_microdollars": run["spent"],
            "reserved_microdollars": run["reserved"],
            "artifact_paths": {
                "index": str(self.base / "index.html"),
                "iteration": str(self.base / it["id"]),
            },
        }

    def index(self):
        write_index(self)

    def command(self, cmd, args, request_id, expected):
        def apply(db, run):
            phase, status = run["phase"], run["status"]
            if cmd == "reconcile-cost":
                charge = db.execute(
                    """SELECT c.status FROM charges c JOIN jobs j ON j.id=c.job
                    WHERE c.id=? AND j.run=?""",
                    (args["charge"], self.rid),
                ).fetchone()
                if not charge or charge["status"] != "unknown":
                    raise ConflictError(
                        "only an uncertain charge from this run can be reconciled"
                    )
                if not args["provider_ref"].strip() or not args["reason"].strip():
                    raise ValueError(
                        "provide the billing reference and reconciliation basis"
                    )
                budgets.settle_cost(
                    db,
                    args["charge"],
                    args["actual_microdollars"],
                    provider_ref=args["provider_ref"],
                )
                self.put("reconciliation", args["charge"], args, "human")
                return {}
            if status in TERMINAL_STATUSES:
                raise ConflictError("terminal run")
            if cmd == "cancel":
                db.execute(
                    "UPDATE iterations SET state='quarantined' WHERE run=? AND state IN ('working','reserved')",
                    (self.rid,),
                )
                return self.move(status="CANCELLED", reason=args["reason"])
            if cmd == "pause" and status == "RUNNING":
                return self.move(status="PAUSED", reason="operator pause")
            if cmd == "resume":
                if phase == "AWAITING_REVIEW" or status == "BUDGET_EXHAUSTED":
                    raise ConflictError("pending decision requires an explicit action")
                if status == "RETRY_PENDING":
                    retry = self.read("retry", self.iid)
                    if retry and retry["deadline"] > utc_now():
                        raise ConflictError("retry deadline has not arrived")
                if status == "BLOCKED" and self.read("repair_hold", self.iid):
                    raise ConflictError(
                        "QA hold, inspect the repair record and cancel or fork"
                    )
                return self.move(
                    status="RUNNING" if status == "PAUSED" else "RECOVERING",
                    reason="resume requested",
                )
            if (
                cmd == "answer"
                and phase == "AWAITING_CLARIFICATION"
                and status == "RUNNING"
            ):
                answer = models.ClarificationResolution.model_validate(args["file"])
                if args["question"] != "CLR-001" or answer.request_ref != "CLR-001":
                    raise ValueError("wrong clarification")
                expected_answer = models.ClarificationResolution.model_validate_json(
                    (build.ROOT / "examples/profile/resolution.json").read_text()
                )
                if (
                    answer.decision != expected_answer.decision
                    or answer.spec_ref != expected_answer.spec_ref
                    or set(answer.checks) != set(expected_answer.checks)
                    or set(answer.changed_screens)
                    != set(expected_answer.changed_screens)
                ):
                    raise ValueError(
                        "this decision needs a new implementation and checks before release"
                    )
                doc = self.put(
                    "answer", "CLR-001", answer.model_dump(), answer.decided_by
                )
                job = self.db.execute(
                    "SELECT id FROM jobs WHERE iteration=? AND owner='designer' AND status='queued'",
                    (self.iid,),
                ).fetchone()
                leased = self.ledger.claim_job(db, self.rid, job["id"], "designer")
                self.ledger.finish_job(
                    db,
                    self.rid,
                    job["id"],
                    "designer",
                    leased["attempt"],
                    output_doc=doc,
                )
                self.put(
                    "spec",
                    self.iid,
                    {
                        "answer": doc,
                        "interactions": pilot.interactions(
                            self.read("design", self.iid)
                        ),
                    },
                    "designer",
                )
                return self.move("IMPLEMENTING", reason="CLR-001 answered")
            if cmd == "review" and phase == "AWAITING_REVIEW" and status == "PAUSED":
                action = args["action"]
                packet = self.read("review_packet", self.iid)
                if action not in packet["actions"]:
                    raise ValueError("action unavailable for this review")
                if (
                    "directions" in packet
                    and action in ("continue", "redirect")
                    and args.get("direction") not in packet["directions"]
                ):
                    raise ValueError("choose a proposed --direction")
                if args.get("direction") not in (None, "labels", "overview"):
                    raise ValueError("unknown approved design direction")
                target = args.get("target") or self.iid
                if action == "select" and target not in self.eligible():
                    raise ValueError("selection requires an eligible candidate")
                if target != self.iid and action != "select":
                    raise ValueError(
                        "use an explicit branch to revisit earlier versions"
                    )
                constraints = []
                if action in ("continue", "redirect"):
                    current = paper.edition_of(self.read("design", self.iid))
                    chosen = args.get("direction") or (
                        "overview" if action == "redirect" or current == 2 else "labels"
                    )
                    protected = set(
                        self.read("protections", self.iid, {}).get("keys", [])
                    ) | set(args.get("protect", []))
                    target_edition = {"labels": 2, "overview": 3}[chosen]
                    if current == target_edition:
                        raise ValueError("choose a direction that changes this edition")
                    if "section-labels" in protected and 2 in (current, target_edition):
                        raise ValueError(
                            "direction conflicts with protected section labels"
                        )
                    if "overview-copy" in protected and 3 in (current, target_edition):
                        raise ValueError(
                            "direction conflicts with protected overview copy"
                        )
                    constraints = [chosen, *sorted(protected)]
                elif args.get("protect") or args.get("direction"):
                    raise ValueError("only a continuation can change the next design")
                decision = models.ReviewDecision(
                    action=action,
                    actor="human",
                    target=target,
                    rationale=args["reason"],
                    constraints=constraints,
                    at=utc_now(),
                )
                self.put(
                    "decision", self.iid, decision.model_dump(mode="json"), "human"
                )
                if packet.get("validation"):
                    return self.move(
                        status="RUNNING", reason="validation outcome acknowledged"
                    )
                return self.move("FINALIZING", "RUNNING", "decision recorded")
            if cmd == "extend" and status == "BUDGET_EXHAUSTED":
                old = self.config.limits.cost_limit_usd
                if not old or args["limit"] <= old:
                    raise ValueError("increase the existing cost cap")
                cfg = self.config.model_dump(mode="json")
                cfg["limits"]["cost_limit_usd"] = args["limit"]
                db.execute(
                    "UPDATE runs SET config=? WHERE id=?",
                    (config.RunConfig.model_validate(cfg).model_dump_json(), self.rid),
                )
                self.put("config", "extension", args, "human")
                return self.move(status="RECOVERING", reason=args["reason"])
            if cmd in ("claim", "submit", "retry", "attach-copy"):
                return self.host_command(cmd, args)
            raise ConflictError("command unavailable at this checkpoint")

        return self.checkpoint(
            cmd,
            apply,
            request_id=request_id,
            expected=expected,
            inputs={"command": cmd, **args},
        )

    def host_command(self, cmd, args):
        from . import host_flow

        if self.offline and self.config.agent_adapter != "sdk":
            raise ValueError("no host operation pending")
        return host_flow.command(self, cmd, args)

    def reserve_copy(self, iid, op, parent):
        """Persist the intent before touching the offline file store."""
        if self.read("file_intent", iid):
            return

        def reserve():
            intent = {
                "operation": op,
                "source": parent["file_id"] if parent else None,
                "snapshot": parent["snapshot"] if parent else None,
            }
            doc = self.put("file_intent", iid, intent)
            kind = "duplicate" if parent else "create"
            job = self.ledger.queue_job(
                self.db, self.rid, kind, "controller", doc, iteration_id=iid, target=op
            )
            lease = self.ledger.claim_job(
                self.db,
                self.rid,
                job,
                "controller",
                seconds=self.config.limits.lease_seconds,
            )
            self.ledger.begin_effect(
                self.db,
                self.rid,
                job,
                lease["attempt"],
                kind=kind,
                target=op,
                intent=intent,
            )

        self.advance(None, "file operation reserved", reserve)

    def confirm_copy(self, iid, working, output):
        job = self.db.execute(
            "SELECT * FROM jobs WHERE iteration=? AND owner='controller'", (iid,)
        ).fetchone()
        receipt = {k: working[k] for k in ("operation", "file_id", "snapshot")}
        if job["status"] == "reconcile":
            self.ledger.resolve_effect(
                self.db, self.rid, job["id"], outcome="applied", receipt=receipt
            )
            self.ledger.finish_reconciled_job(
                self.db, self.rid, job["id"], output_doc=output
            )
        elif not self.ledger.finish_job(
            self.db,
            self.rid,
            job["id"],
            "controller",
            job["attempt"],
            output_doc=output,
            receipt=receipt,
        ):
            raise ConflictError("copy lease expired before verification")

    def prepare(self, it, folder):
        iid = it["id"]
        readonly = self.config.mode == "research_only"
        if not self.offline:
            from . import host_flow

            return host_flow.prepare(self, it, folder)
        parent = None
        if it["parent"]:
            row = self.db.execute(
                "SELECT * FROM iterations WHERE id=?", (it["parent"],)
            ).fetchone()
            doc = self.ledger.latest_document(row["run"], "design", row["id"])
            parent = json.loads(doc["body"])
            Controller(self.ledger, row["run"], self.pid).verify_release(row)
            paper.readback(self.root, parent)
            if (
                json.loads(
                    (
                        self.root
                        / "runs"
                        / row["run"]
                        / row["id"]
                        / "design"
                        / "snapshot.json"
                    ).read_text()
                )
                != parent
            ):
                raise ValueError("source drift")
        elif it["source_file"]:
            if it["source_file"] != "fixture:penny":
                raise ValueError(
                    "offline sources must use fixture:penny or a frozen --from-iteration"
                )
            content = paper.inventory()
            parent = {
                "file_id": "fixture:penny",
                "url": "offline://fixture:penny",
                "inventory": content,
                "nodes": paper.nodes("fixture:penny", content),
                "snapshot": paper.digest(content),
            }
        op = self.rid + ":" + iid
        if not readonly:
            self.reserve_copy(iid, op, parent)
        working = paper.prepare(self.root, op, parent, readonly)
        paper.save(folder / "design" / "copy.json", working)
        if readonly:
            paper.save(folder / "design" / "snapshot.json", working)

        def register():
            self.db.execute(
                "UPDATE iterations SET paper_file=?,url=?,copy_status=?,state='working' WHERE id=?",
                (
                    working["file_id"],
                    working["url"],
                    "readonly" if readonly else "verified" if parent else "created",
                    iid,
                ),
            )
            self.seal(folder / "design", iid)
            output = self.put("copy", iid, working)
            if not readonly:
                self.confirm_copy(iid, working, output)
            if readonly:
                self.put("design", iid, working)

        self.advance(
            "IMPLEMENTING" if readonly else "DESIGNING", "snapshot registered", register
        )
        return True

    def design(self, it, folder):
        iid = it["id"]
        if not self.offline:
            from . import host_flow

            return host_flow.design(self, it, folder)
        working = self.read("copy", iid)
        decision = self.read("decision", it["parent"], {}) if it["parent"] else {}
        direction = next(iter(decision.get("constraints", [])), None)
        if decision and direction is None:
            direction = (
                "overview"
                if decision["action"] == "redirect" or paper.edition_of(working) == 2
                else "labels"
            )
        edition = {"overview": 3, "labels": 2, None: paper.edition_of(working)}[
            direction
        ]
        design = paper.design(working, edition)
        op = self.rid + ":" + iid
        if not self.read("design_intent", iid):
            self.advance(
                None,
                "design revision authorized",
                lambda: self.put(
                    "design_intent",
                    iid,
                    {
                        "file_id": working["file_id"],
                        "before": working["snapshot"],
                        "after": design["snapshot"],
                        "direction": direction,
                        "parent_decision": decision,
                        "protected": self.brief.creative.protected,
                    },
                ),
            )
        if self.read("design_intent", iid)["after"] != design["snapshot"]:
            raise ValueError("pending design differs from approved revision")
        paper.publish(self.root, working, design, op)
        paper.save(folder / "design" / "snapshot.json", design)

        def deliver():
            self.seal(folder / "design", iid)
            self.put("design", iid, design, "designer")

        self.advance("IMPLEMENTING", "design handed off", deliver)
        return True

    def participant_model(self):
        if self.config.agent_adapter == "scripted":
            return "scripted"
        if self.config.agent_adapter != "sdk":
            raise ValueError("configure the SDK participant driver")
        model = os.getenv("DESIGN_LOOP_MODEL")
        if not model:
            raise ValueError(
                "configure DESIGN_LOOP_MODEL before building the candidate"
            )
        pinned = self.read("participant_model", "study")
        if pinned and pinned["model"] != model:
            raise ValueError("participant model differs from the locked study")
        if not pinned:
            self.advance(
                None,
                "participant model pinned",
                lambda: self.put("participant_model", "study", {"model": model}),
            )
        return model

    def implement(self, it, folder, edition):
        iid = it["id"]
        design = self.read("design", iid)
        if self.offline:
            paper.readback(self.root, design)
        if not self.read("answer", "CLR-001") and self.config.mode != "research_only":
            question = models.ClarificationRequest(
                key="CLR-001",
                file_id=it["paper_file"],
                screen="account.overview",
                node=design["nodes"]["profile.edit"],
                question="Which section opens from the overview and from an individual section?",
                ambiguity="The overview has no active section.",
                alternatives=[
                    "Personal first, then current tab",
                    "Always open the professional tab",
                ],
                blocking=True,
                blocked_jobs=["profile.entry"],
            )

            def ask_designer():
                payload = self.put(
                    "question", "CLR-001", question.model_dump(), "engineer"
                )
                self.ledger.queue_job(
                    self.db,
                    self.rid,
                    "clarification",
                    "designer",
                    payload,
                    iteration_id=iid,
                    target="CLR-001",
                )

            self.advance("AWAITING_CLARIFICATION", "waiting for designer", ask_designer)
            return
        export = self.read("live_export", iid, {})
        specs = export.get("spec") or pilot.interactions(design)
        repair = self.read("repair", iid)
        approved = self.read("answer", "CLR-001")
        if approved and not set(approved["checks"]).issubset(
            {s["check"] for s in specs}
        ):
            raise ValueError("unmapped designer acceptance check")
        protections = self.read("protections", iid, {"keys": []})
        paper.save(folder / "specs" / "protections.json", protections)
        paper.save(folder / "specs" / "interactions.json", specs)
        parent = self.db.execute(
            "SELECT git_commit FROM iterations WHERE id=?", (it["parent"],)
        ).fetchone()
        meta = build.build(
            self.root,
            folder / "builds",
            edition,
            parent[0] if parent else None,
            design["snapshot"],
            branch=self.config.branch,
            design=design,
            interaction_spec=specs,
            repair=repair,
            participant_model=self.participant_model(),
            **(
                {"reference_source": self.root / export["reference_dir"]}
                if export
                else {}
            ),
        )
        paper.save(folder / "builds" / "candidate.json", meta)

        def pin():
            self.seal(folder / "builds", iid)
            self.seal(folder / "specs", iid)
            self.put(
                "spec",
                iid,
                {
                    "interactions": specs,
                    "protections": protections,
                    "decision": "CLR-001"
                    if self.config.mode != "research_only"
                    else "documented fixture behavior",
                },
                "engineer",
            )
            self.put("build", iid, meta, "engineer")
            self.db.execute(
                "UPDATE iterations SET git_commit=? WHERE id=?", (meta["commit"], iid)
            )

        self.advance("VERIFYING", "production bundle pinned", pin)

    def reports(self):
        return {
            row["logical_key"]: evaluation.RoundReport.model_validate_json(row["body"])
            for row in self.db.execute(
                "SELECT logical_key,body FROM documents WHERE run=? AND kind='report' ORDER BY rowid",
                (self.rid,),
            )
        }

    def eligible(self):
        return [key for key, report in self.reports().items() if report.qualifies]

    def synthesize(self, it, folder, edition, holdout=False):
        iid = it["id"]
        panel = self.panel(it, holdout)
        coverage_only = bool(self.read("coverage_only", iid))
        if not coverage_only and self.config.agent_adapter == "sdk":
            if (
                self.participant_model()
                != self.read("build", iid)["environment"]["model"]
            ):
                raise ValueError("model does not match the released candidate")
            if not os.getenv("OPENAI_API_KEY"):
                raise ValueError("participant SDK authentication is missing")
            if self.config.limits.cost_limit_usd is not None:
                ceiling = int(os.getenv("DESIGN_LOOP_MODEL_MAX_INPUT_TOKENS", "0"))
                amount = budgets.estimate_model_cost(
                    ceiling,
                    self.config.limits.max_output_tokens_per_call,
                    os.getenv("DESIGN_LOOP_INPUT_USD_PER_MILLION"),
                    os.getenv("DESIGN_LOOP_OUTPUT_USD_PER_MILLION"),
                )
                if not ceiling or amount is None:
                    raise budgets.RatesUnavailable(
                        "capped calls need a verified input ceiling and rates before dispatch"
                    )
        evidence = (
            {}
            if coverage_only
            else pilot.collect(self, it, folder, panel, edition, holdout)
        )
        if self.stop_requested():
            return
        incomplete = coverage_only or any(
            not attempts
            or attempts[-1]["receipt"]["outcome"] not in models.VALID_OUTCOMES
            for attempts in evidence.values()
        )
        reviews = {}
        if self.config.agent_adapter == "sdk" and evidence:
            from . import host_flow

            reviews = host_flow.semantic_reviews(
                self, panel, evidence, iteration_id=iid
            )
            if reviews is None:
                return False
        if self.run["phase"] == "TESTING":
            self.advance("SYNTHESIZING", "assignments complete")
        qa = self.read("qa", iid)
        history = self.reports()
        ranked = evaluation.rank_candidates(list(history.values()))
        parent_report = history.get(it["parent"])
        if not parent_report and it["parent"] and not holdout:
            previous = self.db.execute(
                "SELECT run FROM iterations WHERE id=?", (it["parent"],)
            ).fetchone()
            source = self.ledger.latest_document(
                previous["run"], "report", it["parent"]
            )
            if source:
                parent_report = evaluation.RoundReport.model_validate_json(
                    source["body"]
                )
        report = research.run_round(
            assignments=panel,
            evidence=evidence,
            study=self.study,
            config=self.config,
            run_id=self.rid,
            iteration_id=iid,
            qa_receipt=qa,
            impression_reviews=reviews,
            build_digest=self.read("build", iid)["build_digest"],
            kind="validation" if holdout else "iteration",
            build_ref=it["git_commit"],
            gates=qa["gates"] if qa else None,
            accessibility=qa["accessibility"] if qa else [],
            output_dir=(folder / "validation" if holdout else folder) / "reports",
            edition=it["number"],
            parent=parent_report if not holdout else None,
            best=ranked[0] if ranked and not holdout else None,
        )

        report_dir = (folder / "validation" if holdout else folder) / "reports"

        def record():
            self.seal(report_dir, iid)
            if parent_report and not holdout:
                self.put(
                    "retest",
                    iid,
                    {
                        "parent": it["parent"],
                        "parent_findings": [f.id for f in parent_report.findings],
                        "applied": self.read("design_intent", iid, {}).get("direction"),
                        "checks": self.ledger.latest_document(self.rid, "qa", iid)["id"]
                        if qa
                        else None,
                        "protections": self.read("protections", iid, {}),
                        "acceptance": [
                            {
                                "finding": f.id,
                                "check": f.acceptance_check,
                                "evidence": f.evidence,
                            }
                            for f in parent_report.findings
                        ],
                        "persistent_findings": [f.id for f in report.findings],
                        "before": parent_report.scores.overall.aggregate,
                        "after": report.scores.overall.aggregate,
                    },
                )
            self.put(
                "validation" if holdout else "report",
                iid,
                report.model_dump(mode="json"),
                "researcher",
                iid=iid,
            )

        if holdout:
            self.verify_release(it)
            if self.stop_requested():
                return
            if report.qualifies:
                self.advance(
                    "COMPLETE",
                    "selected candidate passed separate synthetic validation",
                    record,
                    "FINISHED",
                )
            else:

                def flag():
                    record()
                    self.put(
                        "review_packet",
                        self.iid,
                        {
                            "validation": True,
                            "incomplete": incomplete,
                            "candidate": iid,
                            "report": str(report_dir / "report.html"),
                            "missing": report.scores.overall.missing,
                            "actions": ["finish"],
                        },
                    )

                self.advance(
                    "AWAITING_REVIEW",
                    "validation incomplete, review required"
                    if incomplete
                    else "validation below target, review required",
                    flag,
                    "PAUSED",
                )
            return
        mode = self.config.mode
        if mode == "research_only":
            self.advance("FINALIZING", "read-only coverage complete", record)
            return
        protected = self.read("protections", iid, {}).get("keys", [])
        choices = available_directions(edition, protected)
        remaining = it["number"] < self.config.max_iterations and bool(choices)
        if incomplete or not report.scores.overall.coverage_complete:
            review = True
        elif mode == "autonomous" and not history:
            review = bool(report.critical_count)
        else:
            review = mode != "autonomous" or bool(
                evaluation.compare_rounds(
                    report,
                    list(history.values())[-1],
                    self.config,
                    history=list(history.values())[:-1],
                ).review_reasons
            )
        if review:
            actions = ["finish"]
            if remaining and not incomplete:
                actions += ["continue", "redirect"]
            if report.qualifies or self.eligible():
                actions += ["select"]
            packet = {
                "actions": actions,
                "report": str(folder / "reports/report.html"),
                "incomplete": incomplete,
                "missing": report.scores.overall.missing,
                "score": report.scores.overall.aggregate,
                "risks": [f.observation for f in report.findings],
                "dispositions": [
                    d.model_dump(mode="json") for d in report.dispositions
                ],
                "comparisons": {
                    k: v.model_dump(mode="json") for k, v in report.comparisons.items()
                },
                "protections": self.read("protections", iid, {}).get("keys", []),
                "alternatives": {
                    k: v.scores.overall.aggregate for k, v in history.items()
                },
                "eligible": self.eligible() + ([iid] if report.qualifies else []),
            }
            if remaining and (
                mode == "creative_director" or not self.offline or protected
            ):
                packet["directions"] = choices

            def ask():
                record()
                self.put("review_packet", iid, packet)

            self.advance("AWAITING_REVIEW", "director decision required", ask, "PAUSED")
        else:

            def decide():
                record()
                self.put(
                    "decision",
                    iid,
                    {
                        "action": "continue"
                        if remaining and not self.eligible()
                        else "rank",
                        "actor": "controller",
                        "constraints": [next(iter(choices)), *protected]
                        if remaining and not self.eligible()
                        else [],
                    },
                )

            self.advance("FINALIZING", "automatic stopping rule", decide)

    def finalize(self, it, folder):
        iid = it["id"]
        decision = self.read("decision", iid, {"action": "finish"})
        action = decision["action"]
        readonly = self.config.mode == "research_only"
        reports = self.reports()
        selected = None
        if action == "select":
            selected = decision["target"]
        elif action == "rank" and self.eligible():
            ranked = evaluation.rank_candidates(list(reports.values()))
            if not ranked:
                raise ValueError("incomparable protocols require a director decision")
            best = ranked[0]
            selected = next(k for k, v in reports.items() if v == best)
        child = action in ("continue", "redirect")
        phase = "PREPARING_FILE" if child else "VALIDATING" if selected else "COMPLETE"
        reason = (
            "read-only study complete"
            if readonly
            else "child authorized"
            if child
            else "candidate selected"
            if selected
            else "stopped without validation"
            if self.eligible()
            else "incomplete study"
            if not reports[iid].scores.overall.coverage_complete
            else "below target"
        )
        sums = self.verify_release(it)
        folder = self.base / iid
        # A restart between the manifest rename and the DB commit must reproduce the index.
        for reserved in ("artifacts.json", "manifest.json"):
            sums.pop(reserved, None)

        def ref(kind, key):
            return self.ledger.latest_document(self.rid, kind, key)["id"]

        manifest = models.IterationManifest(
            branch=self.config.branch,
            number=it["number"],
            parent=it["parent"],
            design_ref=ref("design", iid),
            spec_ref=ref("spec", iid),
            build_ref=ref("build", iid),
            study_ref=ref("study", "initial"),
            gate_ref=ref("qa", iid) if self.read("qa", iid) else None,
            report_ref=ref("report", iid),
            session_refs=[
                r[0]
                for r in self.db.execute(
                    "SELECT result FROM sessions JOIN assignments a ON a.id=sessions.assignment WHERE iteration=? AND counted=1",
                    (iid,),
                )
            ],
            decision_refs=[
                r[0]
                for r in self.db.execute(
                    "SELECT id FROM documents WHERE run=? AND kind IN ('answer','decision')",
                    (self.rid,),
                )
            ],
            artifact_index="artifacts.json",
        )
        paper.save(folder / "artifacts.json", sums)
        paper.save(folder / "manifest.json", manifest.model_dump())

        manifests = {
            name: paper.digest((folder / name).read_bytes())
            for name in ("manifest.json", "artifacts.json")
        }

        def freeze():
            mid = self.put("manifest", iid, manifest.model_dump())
            self.register_files(iid, folder, manifests)
            self.ledger.freeze_iteration(
                self.db, self.rid, iid, mid, git_commit=it["git_commit"]
            )
            if child:
                child_id = self.ledger.reserve_iteration(
                    self.db, self.rid, parent=iid, source_file=it["paper_file"]
                )
                self.put(
                    "protections",
                    child_id,
                    {"keys": decision.get("constraints", [])[1:], "decision": decision},
                    iid=child_id,
                )
            elif not selected and not readonly:
                ranked = evaluation.rank_candidates(list(reports.values()))
                self.put(
                    "selection",
                    iid,
                    {
                        "selected": None,
                        "strongest_measured": next(
                            (
                                k
                                for k, v in reports.items()
                                if ranked and v == ranked[0]
                            ),
                            None,
                        ),
                        "rule": reason,
                        "alternatives": {
                            k: v.scores.overall.aggregate for k, v in reports.items()
                        },
                    },
                )
            elif selected:
                self.db.execute(
                    "UPDATE runs SET selected=? WHERE id=?", (selected, self.rid)
                )
                self.put(
                    "selection",
                    iid,
                    {
                        "selected": selected,
                        "rule": action,
                        "alternatives": {
                            k: v.scores.overall.aggregate for k, v in reports.items()
                        },
                    },
                )

        self.advance(phase, reason, freeze, "FINISHED" if phase == "COMPLETE" else None)

    def verify(self, it, folder, edition):
        iid = it["id"]
        design = self.read("design", iid)
        if self.offline:
            paper.readback(self.root, design)
        info = self.read("build", iid)
        specs = self.read("spec", iid)["interactions"]
        build.verify_candidate(
            folder / "builds",
            info,
            design=design,
            interaction_spec=specs,
            repo=self.root / "prototype",
        )
        result = pilot.gate(
            folder,
            info,
            design,
            edition,
            self.config,
            run_id=self.rid,
            iteration_id=iid,
            interaction_spec=specs,
        )
        verdict = models.FidelityReport.model_validate(result["gates"])
        failed = [
            item.key
            for item in verdict.checks
            if item.result != "pass" and item.required
        ]

        def record():
            self.register_files(iid, folder / "qa", result["evidence"])
            self.seal(folder / "qa", iid)
            self.put("qa", iid, result, "qa")

        if not verdict.covers(evaluation.REQUIRED_GATE_KEYS):
            raise ValueError("incomplete QA gates")
        if verdict.passed and not (result.get("reference_approval") or {}).get(
            "approved"
        ):
            raise ValueError("reference approval missing")
        if verdict.passed:

            def release():
                record()
                pilot.assign(self, self.panel(it), it["git_commit"])

            self.advance("TESTING", "QA passed", release)
            return
        if self.config.mode == "research_only":

            def exclude():
                record()
                self.put(
                    "coverage_only",
                    iid,
                    {"unavailable": list(self.study.scenarios), "failed": failed},
                )

            self.advance("SYNTHESIZING", "no executable tasks after QA", exclude)
            return
        cycle = self.read("repair", iid, {}).get("cycle", 0) + 1
        routes = result.get("repair_routes") or [
            {"owner": "designer" if key == "coverage" else "engineer", "gate": key}
            for key in failed
        ]
        repair = {
            "cycle": cycle,
            "previous_commit": it["git_commit"],
            "routes": routes,
            "failed": failed,
        }
        needs_approval = any(
            r.get("owner", r.get("role")) != "engineer" for r in routes
        )
        blocked = cycle > self.config.limits.fidelity_repairs or needs_approval

        def route():
            record()
            self.put("repair_hold" if blocked else "repair", iid, repair, "qa")

        self.advance(
            None if blocked else "IMPLEMENTING",
            "QA requires an approved design or reference before release"
            if needs_approval
            else "QA repair limit reached, review required"
            if blocked
            else "repair requested for " + ", ".join(failed),
            route,
            "BLOCKED" if blocked else None,
        )

    def retry_later(self, exc):
        key = self.iid
        phase = self.run["phase"]
        last = self.read("retry", key, {})
        number = 1 + (last.get("number", 0) if last.get("phase") == phase else 0)
        if number > self.config.limits.transient_retries:
            self.advance(
                None, "transient retry limit reached for " + phase, status="BLOCKED"
            )
            return
        delay = budgets.transient_retry_delay(
            number, retry_limit=self.config.limits.transient_retries
        )
        deadline = (datetime.now(UTC) + timedelta(seconds=delay)).isoformat(
            timespec="microseconds"
        )
        self.advance(
            None,
            "transient failure, resume after " + deadline,
            lambda: self.put(
                "retry",
                key,
                {
                    "phase": phase,
                    "number": number,
                    "error": type(exc).__name__,
                    "deadline": deadline,
                },
            ),
            "RETRY_PENDING",
        )

    def drive(self):
        if self.pid in self.ledger.taken_over and self.run["status"] == "RUNNING":
            self.advance(
                None, "recovering after controller lease loss", status="RECOVERING"
            )
        while self.run["status"] in ("RUNNING", "RECOVERING"):
            run, it = self.run, self.iteration
            phase, iid = run["phase"], it["id"]
            if run["status"] == "RUNNING" and self.apply_control():
                break
            folder = self.candidate_folder(it)
            design = self.read("design", iid)
            edition = paper.edition_of(design) if design else None
            if run["status"] == "RECOVERING":
                self.advance(
                    None,
                    "reconciled",
                    lambda: self.ledger.recover_jobs(
                        self.db, self.rid, force=self.pid in self.ledger.taken_over
                    ),
                    "RUNNING",
                )
            elif phase == "INITIALIZED":
                self.advance(
                    "PREPARING_FILE",
                    "study and validation panel locked",
                    self.lock_study,
                )
            elif phase == "PREPARING_FILE":
                if not self.prepare(it, folder):
                    break
            elif phase == "DESIGNING":
                if not self.design(it, self.base / iid):
                    break
            elif phase == "AWAITING_CLARIFICATION":
                break
            elif phase == "IMPLEMENTING":
                self.implement(it, folder, edition)
            elif phase == "VERIFYING":
                self.verify(it, folder, edition)
            elif phase in ("TESTING", "SYNTHESIZING"):
                if self.synthesize(it, folder, edition) is False:
                    break
            elif phase == "FINALIZING":
                self.finalize(it, folder)
            elif phase == "VALIDATING":
                target = self.db.execute(
                    "SELECT * FROM iterations WHERE id=?", (run["selected"],)
                ).fetchone()
                if not self.db.execute(
                    "SELECT 1 FROM assignments WHERE iteration=? AND cohort='holdout'",
                    (target["id"],),
                ).fetchone():
                    self.advance(
                        None,
                        "reserved validation panel",
                        lambda target=target: pilot.assign(
                            self,
                            self.panel(target, True),
                            target["git_commit"],
                            target["id"],
                        ),
                    )
                if (
                    self.synthesize(
                        target,
                        self.candidate_folder(target),
                        paper.edition_of(self.read("design", target["id"])),
                        True,
                    )
                    is False
                ):
                    break
            elif phase == "AWAITING_REVIEW" and self.read("review_packet", iid).get(
                "validation"
            ):
                self.advance(
                    "COMPLETE", "validation failed, reviewed", None, "FINISHED"
                )
            else:
                break
        self.index()
