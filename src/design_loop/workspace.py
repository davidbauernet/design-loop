"""Revision-fenced workspace controller for the scripted Penny handoff.

Only typed proposals travel out of the worker. There is no job endpoint for
accessing arbitrary files, running host commands, publishing Git or passing QA.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from . import (
    contracts,
    job_cli,
    penny_design,
    release,
    workspace_history,
    workspace_qa,
    workspace_study,
    workspace_validation,
)
from .adapters import agents, authoring, build
from .adapters import penny_workspace as penny
from .canvas import CanvasManifest, layout_digest
from .controller import RunContext
from .integrity import Evidence
from .job_cli import Decision, Handoff
from .models import Record
from .storage import ConflictError, LeaseError, json_data, new_id, stable_op_key

QUESTION = "CLR-001"
DESTINATIONS = ("profile.personal.editor", "profile.professional.editor")
ROLES = {
    "design.submit": "designer",
    "clarification.ask": "engineer",
    "clarification.answer": "designer",
    "prototype.submit": "engineer",
}
BASES = {
    "design.submit": "canvas",
    "clarification.ask": "design",
    "clarification.answer": "question",
    "prototype.submit": "resolution",
}


class Brief(Record):
    product: contracts.ProjectBrief
    creative: contracts.CreativeBrief


@dataclass(frozen=True)
class Channel:
    run: str
    iteration: str
    job: str
    attempt: int
    role: str
    op: str
    revision: int
    base: str
    digest: str


def create(ledger, pid, token, request, inputs):
    """Start only from the registered offline source. Retrying never moves a ref."""

    brief, cfg, study = inputs["brief"], inputs["cfg"], inputs["study"]

    parent = inputs.get("from_iteration")

    def initialize(db, _):
        rid, branch = new_id(), new_id()
        db.execute(
            "INSERT INTO branches(id,project,name,origin) VALUES(?,?,?,?)",
            (branch, pid, cfg.branch, parent),
        )
        db.execute(
            """INSERT INTO runs(id,branch,mode,phase,status,config,updated,workflow_version)
                      VALUES(?,?,?,'INITIALIZED','RUNNING',?,?,3)""",
            (rid, branch, cfg.mode, cfg.model_dump_json(), ledger.now()),
        )
        iid = ledger.reserve_iteration(
            db, rid, parent=parent, source_ref=penny.SOURCE, base_commit=commit
        )
        for kind, obj in (
            ("brief", brief),
            ("prompts", agents.revisions(version=3)),
            ("config", cfg),
            ("study", study),
            ("execution", {"sandbox_jobs": inputs["sandbox_jobs"]}),
        ):
            ledger.append_document(
                db, rid, kind, "initial", "controller", obj, iteration_id=iid
            )
        return {"run_id": rid}

    identity = {
        "request_id": request,
        "project_id": pid,
        "inputs": inputs,
        "actor": "human",
        "reason": "start workspace",
    }
    saved = ledger.request_receipt(**identity)
    if saved:
        return saved["run_id"]
    existing = ledger.conn.execute(
        "SELECT r.id FROM runs r JOIN branches b ON b.id=r.branch WHERE b.project=? AND b.name=?",
        (pid, cfg.branch),
    ).fetchone()
    if existing:
        raise ConflictError(
            f"branch already has run {existing['id']}. Inspect its status or use --branch"
        )
    if parent:
        from .workspace_archive import load

        archive = load(ledger, parent)
        commit = archive["commit"]
        source = Workspace(ledger, archive["run_id"], pid)
        if source.sandboxed and not inputs["sandbox_jobs"]:
            raise ConflictError("fork requires --sandbox-jobs like its parent")
    else:
        commit = penny.pin(ledger.root, expanded=True)
    return ledger.mutate(**identity, token=token, apply=initialize)["run_id"]


def _overview(specs):
    return next(spec for spec in specs if spec.check == "profile.overview.entry")


def scripted_spec():
    return _overview(penny_design.interactions())


class Workspace(RunContext):
    brief_type = Brief
    register_files = Evidence.register_files

    @property
    def sandboxed(self):
        return self.read("execution", "initial")["sandbox_jobs"]

    @property
    def source_commit(self):
        return self.read("revision", self.iid, {}).get(
            "source_commit", self.iteration["base_commit"]
        )

    def doc(self, kind):
        row = self.ledger.latest_document(self.rid, kind, self.iid)
        if not row or row["iteration"] != self.iid:
            raise ConflictError(f"missing current {kind}")
        return row

    def pin_design(self, spec):
        canvas = self.doc("canvas")
        manifest = CanvasManifest.model_validate_json(canvas["body"])
        design = contracts.DesignManifest(
            commit=self.source_commit,
            canvas_ref=canvas["id"],
            layout_digest=layout_digest(manifest),
            design_digest=release.design_digest(
                self.root, self.source_commit, manifest
            ),
            inventory_ref=self.doc("inventory")["id"],
            element_map_ref=self.doc("element_map")["id"],
            references_by_frame=self.read("references", self.iid),
            approval_ref=self.doc("approval")["id"],
        )
        specs = penny_design.interactions()
        if spec != _overview(specs):
            raise ConflictError("only the registered fixture behavior is authorized")
        self.put("spec", self.iid, {"interactions": specs}, "designer")
        return self.put("design", self.iid, design)

    def prepare(self):
        revision = (
            workspace_history.materialize(self) if self.iteration["parent"] else None
        )
        source = revision["source_commit"] if revision else self.source_commit
        manifest, approval, references = penny.snapshot(self.root, source)
        if self.sandboxed:
            authoring.require(build.TEMPLATE / "node_modules")

        def activate():
            self.ledger.activate_workspace(self.db, self.rid, self.iid, new_id())
            if revision:
                self.put("revision", self.iid, revision)
            self.put("canvas", self.iid, manifest)
            self.put("approval", self.iid, approval)
            self.put("inventory", self.iid, manifest.frames)
            self.put(
                "element_map",
                self.iid,
                {k: v["elements"] for k, v in references.items()},
            )
            refs = {k: self.put("reference", k, v) for k, v in references.items()}
            self.put("references", self.iid, refs)

        self.advance("DESIGNING", "registered fixture verified", activate)

    def operation(self):
        return {
            "DESIGNING": "design.submit",
            "AWAITING_CLARIFICATION": "clarification.answer",
            "IMPLEMENTING": "prototype.submit"
            if self.read("resolution", self.iid)
            else "clarification.ask",
        }.get(self.run["phase"])

    def queue(self, op, revision):
        return self.ledger.queue_job(
            self.db,
            self.rid,
            op,
            ROLES[op],
            self.doc(BASES[op])["id"],
            iteration_id=self.iid,
            input_revision=revision,
        )

    def claim(self):
        """The caller cannot supply a job, role, plan revision or base."""
        op = self.operation()
        if not op or self.read("handoff", self.iid):
            raise ConflictError("no authoring work available")

        def issue(db, run):
            if (
                run["status"] != "RUNNING"
                or self.iteration["access"] != "authoring"
                or self.iteration["state"] != "working"
            ):
                raise ConflictError("workspace is inactive")
            base = self.doc(BASES[op])
            # Reissue only this delivery. A lost reply cannot cancel unrelated jobs.
            job = self.queue(op, run["revision"] + 1)
            db.execute(
                """UPDATE jobs SET status='cancelled',lease_until=NULL
                   WHERE run=? AND iteration=? AND input_doc=? AND owner=? AND id<>?
                   AND status IN ('leased','queued','retry_pending')""",
                (self.rid, self.iid, base["id"], ROLES[op], job),
            )
            lease = self.ledger.claim_job(
                db, self.rid, job, ROLES[op], seconds=self.config.limits.lease_seconds
            )
            return {
                "job": job,
                "attempt": lease["attempt"],
                "base": base["id"],
                "digest": sha256(base["body"].encode()).hexdigest(),
            }

        result = self.checkpoint("lease " + op, issue)
        return Channel(
            self.rid,
            self.iid,
            result["job"],
            result["attempt"],
            ROLES[op],
            op,
            result["revision"],
            result["base"],
            result["digest"],
        )

    def _check(self, channel, run):
        op = channel.op
        if (
            op != self.operation()
            or op not in ROLES
            or ROLES[op] != channel.role
            or channel.run != self.rid
            or channel.iteration != self.iid
            or run["status"] != "RUNNING"
            or self.iteration["state"] != "working"
            or self.iteration["access"] != "authoring"
            or self.stop_requested()
        ):
            raise ConflictError("invalid or revoked job channel")
        base = self.doc(BASES[op])
        job = self.ledger._job(self.db, self.rid, channel.job)
        if (
            job["op_key"] != stable_op_key(self.rid, self.iid, op, "", channel.revision)
            or job["iteration"] != self.iid
            or job["input_doc"] != base["id"]
            or base["id"] != channel.base
            or sha256(base["body"].encode()).hexdigest() != channel.digest
            or not self.ledger._owns_job(job, channel.role, channel.attempt)
        ):
            raise LeaseError("expired job or changed base")
        penny.verify_base(self.root, self.source_commit)

    def overview(self):
        body = self.read("spec", self.iid)
        if "interactions" not in body:
            return contracts.InteractionSpec.model_validate(body)
        return _overview(
            [
                contracts.InteractionSpec.model_validate(row)
                for row in body["interactions"]
            ]
        )

    def question(self, channel, document):
        question = contracts.ClarificationRequest.model_validate(document, strict=True)
        if (
            question.design_ref != channel.base
            or question.blocked_jobs != [channel.job]
            or question.key != QUESTION
            or not question.blocking
            or tuple(question.alternatives) != DESTINATIONS
            or question.frame_id not in self.read("references", self.iid)
            or question.element != self.overview().element
        ):
            raise ConflictError(
                "clarification does not match the assigned design or job"
            )
        ref = self.put("question", self.iid, question, "engineer")
        # Persist the delivery with the question. Its lease takes the next revision.
        self.queue("clarification.answer", channel.revision + 2)
        self.move("AWAITING_CLARIFICATION", reason="destination decision required")
        return ref

    def resolve(self, key, document, actor):
        if (
            self.operation() != "clarification.answer"
            or self.run["status"] != "RUNNING"
        ):
            raise ConflictError("no active clarification")
        penny.verify_base(self.root, self.source_commit)
        question = self.read("question", self.iid)
        answer = Decision.model_validate(document, strict=True)
        if key != question["key"] or answer.destination not in question["alternatives"]:
            raise ConflictError("wrong clarification or unsupported destination")
        if "interactions" in self.read("spec", self.iid):
            specs = penny_design.interactions(overview_destination=answer.destination)
            revised = {"interactions": specs}
            affected = list(workspace_qa.ENTRY_CHECKS)
        else:
            # Earlier handoffs remain readable without inventing approval for missing frames.
            revised = self.overview().model_copy(
                update={"destination": answer.destination}
            )
            affected = [revised.check]
        spec_id = self.put("spec", self.iid, revised, actor)
        resolution = contracts.ClarificationResolution(
            request_ref=self.doc("question")["id"],
            decision=answer.destination,
            rationale=answer.rationale,
            decided_by=actor,
            spec_ref=spec_id,
            changed_screens=[],
            checks=affected,
        )
        ref = self.put("resolution", self.iid, resolution, actor)
        self.db.execute(
            """UPDATE messages SET ack=? WHERE job IN
               (SELECT id FROM jobs WHERE run=? AND input_doc=?) AND ack IS NULL""",
            (self.ledger.now(), self.rid, resolution.request_ref),
        )
        self.move("IMPLEMENTING", reason="decision and updated spec saved")
        return ref

    def submit(self, channel, request, request_id):
        if (
            type(request.version) is not int
            or request.version != 1
            or request.op != channel.op
        ):
            raise ConflictError("operation differs from work order")

        def apply(db, run):
            self._check(channel, run)
            document = request.args["document"]
            if channel.op == "design.submit":
                spec = contracts.InteractionSpec.model_validate(document, strict=True)
                output = self.pin_design(spec)
                self.move("IMPLEMENTING", reason="design and interaction inputs pinned")
            elif channel.op == "clarification.ask":
                output = self.question(channel, document)
            elif channel.op == "clarification.answer":
                output = self.resolve(request.args["key"], document, "designer")
            else:
                handoff = Handoff.model_validate(document, strict=True)
                if handoff != self.handoff():
                    raise ConflictError("stale or unrelated implementation references")
                output = self.put("handoff", self.iid, handoff, "engineer")
                self.move(reason="implementation handoff ready for Phase 3")
            receipt = {"output": output}
            if not self.ledger.finish_job(
                db,
                self.rid,
                channel.job,
                channel.role,
                channel.attempt,
                output_doc=output,
                receipt=receipt,
            ):
                raise LeaseError("job expired before acceptance")
            return receipt

        return self.ledger.mutate(
            request_id=request_id,
            run_id=self.rid,
            token=self.token,
            expected_revision=channel.revision,
            inputs={"channel": asdict(channel), "args": request.args},
            actor=channel.role,
            reason=channel.op,
            apply=apply,
        )

    def handoff(self):
        return Handoff(
            design_ref=self.doc("design")["id"],
            spec_ref=self.doc("spec")["id"],
            resolution_ref=self.doc("resolution")["id"],
            check=self.overview().check,
        )

    def execute(self, channel, *, designer_answer: Decision | None = None):
        """Execute a fixed worker script. No human-supplied string is shell code."""

        if agents.revisions(version=3) != self.read("prompts", "initial"):
            raise ConflictError("worker prompts changed since startup")
        if channel.op == "design.submit":
            document = scripted_spec()
        elif channel.op == "clarification.ask":
            document = contracts.ClarificationRequest(
                key=QUESTION,
                design_ref=channel.base,
                frame_id="overview-desktop",
                element="edit-profile",
                question="Which tab should Edit Profile open from the overview, and should a section keep its own tab?",
                ambiguity="The overview has no selected section. Both options preserve the current tab when editing from a section.",
                alternatives=list(DESTINATIONS),
                blocking=True,
                blocked_jobs=[channel.job],
            )
        elif channel.op == "prototype.submit":
            document = self.handoff()
        elif channel.op == "clarification.answer" and designer_answer is not None:
            document = designer_answer
        else:
            raise ConflictError("a decision requires an explicit answer")
        packet = {"role": channel.role, "canvas": self.read("canvas", self.iid)}
        argv = [*channel.op.split("."), "--file", "request.json"]
        if channel.op == "clarification.answer":
            argv.insert(2, QUESTION)
        with TemporaryDirectory() as folder:
            inputs = Path(folder)
            (inputs / "request.json").write_text(json_data(document))
            (inputs / "instructions.md").write_text(
                agents.instructions(channel.role, version=3)
            )
            if self.sandboxed:
                return authoring.run_job(
                    build.TEMPLATE / "node_modules",
                    packet=packet,
                    inputs=inputs,
                    script="design-loop "
                    + " ".join(argv[:-1])
                    + " approved/request.json",
                )
            return job_cli.run_fixture(packet, argv, workspace=inputs)

    def authorize_panel(self, data):
        """A consumed request can only replay its saved CLI response, never bill again."""
        from . import workspace_panel

        if (
            data["expected_revision"] != self.run["revision"]
            or "panel" not in self.status()["next_actions"]
            or self.db.execute(
                "SELECT 1 FROM requests WHERE id=?", (data["request_id"],)
            ).fetchone()
            or self.db.execute(
                "SELECT 1 FROM jobs WHERE run=? AND status='leased'", (self.rid,)
            ).fetchone()
        ):
            raise ConflictError(
                "panel requires a fresh approval at the current revision"
            )
        if workspace_study.modeled(self):
            workspace_history.audit_archives(self)
            workspace_history.verify_revision(self)
        runtime = workspace_panel.authorize(self, data)
        self.checkpoint(
            workspace_panel.REASON,
            lambda db, run: workspace_panel.begin(self, data, runtime),
            request_id=data["request_id"],
            expected=data["expected_revision"],
            inputs=data,
        )
        return runtime

    def drive(self, *, runtime=None):
        """Run until a durable decision point. Never manufacture an answer."""
        if self.run["status"] == "RUNNING" and (
            (runtime is None and self.pid in self.ledger.taken_over)
            or self.db.execute(
                "SELECT 1 FROM jobs WHERE run=? AND status='leased'", (self.rid,)
            ).fetchone()
        ):
            self.advance(None, "recover interrupted authoring", status="RECOVERING")
        if self.run["status"] == "RECOVERING":
            self.advance(
                None,
                "revoke interrupted attempts",
                lambda: self.ledger.recover_jobs(self.db, self.rid, force=True),
                status="RUNNING",
            )
        automatic = self.config.mode == "autonomous"
        if automatic and self.run["status"] == "RUNNING":
            from . import workspace_automation

            workspace_automation.require(self)
        while self.run["status"] == "RUNNING":
            phase = self.run["phase"]
            if self.stop_requested() and workspace_study.modeled(self):
                if not (self.status()["panel"] or {}).get("interrupted"):
                    self.apply_control()
                    break
                # With an unfinished attempt only the offline collection path
                # may run. It seals the journal before acknowledging the stop.
                runtime = None
            if self.config.mode == "research_only":
                from . import workspace_readonly

                workspace_readonly.step(self)
                continue
            if phase == "INITIALIZED":
                self.advance(
                    "PREPARING_WORKSPACE",
                    "approved inputs and roster pinned",
                    self.lock_study,
                )
            elif phase == "PREPARING_WORKSPACE":
                self.prepare()
            elif phase == "FINALIZING":
                workspace_history.finalize(self)
            elif phase == "VALIDATING":
                if not self.read("validation_dispatch", self.iid):
                    if (
                        not automatic
                        or self.read("decision", self.iid)["actor"] != "controller"
                    ):
                        break
                    self.checkpoint(
                        "dispatch reserved validation",
                        lambda db, run: workspace_validation.begin(self),
                    )
                else:
                    if not workspace_validation.collect(self, runtime):
                        break
            elif phase == "AWAITING_CLARIFICATION" and self.read("revision", self.iid):
                # This fixture revision preserves the entry paths. Rebind the
                # existing decision to the new spec through a fresh job.
                prior = self.read("revision", self.iid)["resolution"]
                channel = self.claim()
                request = self.execute(
                    channel,
                    designer_answer=Decision(
                        destination=prior["decision"], rationale=prior["rationale"]
                    ),
                )
                self.submit(channel, request, new_id())
            elif phase == "VERIFYING":
                release.check_candidate(self)
            elif phase == "IMPLEMENTING" and self.read("release_plan", self.iid):
                release.compile_candidate(self)
            elif phase == "TESTING" and self.read("inference_dispatch", self.iid):
                from . import workspace_inference

                if workspace_inference.pending(self):
                    workspace_inference.recover(self)
                break
            elif phase == "TESTING" and self.read("study_dispatch", self.iid):
                if not workspace_study.collect(self, runtime):
                    break
            elif (
                automatic and phase == "IMPLEMENTING" and self.read("handoff", self.iid)
            ):
                self.checkpoint(
                    "build approved fixture", lambda db, run: release.begin(self, False)
                )
            elif automatic and phase == "TESTING":
                self.checkpoint(
                    "dispatch development panel",
                    lambda db, run: workspace_study.begin(self, False),
                )
            elif phase == "SYNTHESIZING":
                if workspace_study.modeled(self):
                    from . import workspace_semantic

                    if workspace_semantic.pending(self):
                        break
                workspace_study.synthesize(self)
            elif phase == "AWAITING_REVIEW":
                if not self.read("validation", self.iid):
                    workspace_study.publish(self)
                    if self.config.mode == "creative_director":
                        from . import workspace_directions

                        workspace_directions.ensure(self)
                    if automatic and workspace_automation.review(self):
                        continue
                break
            elif phase in ("AWAITING_CLARIFICATION", "TESTING") or self.read(
                "handoff", self.iid
            ):
                break
            elif phase in ("DESIGNING", "IMPLEMENTING"):
                channel = self.claim()
                request = self.execute(channel)
                self.submit(channel, request, new_id())
            else:
                raise ConflictError("outside workspace handoff phases")

    def block(self, error):
        def interrupt(db, run):
            self.ledger.recover_jobs(db, self.rid, force=True)
            return self.move(status="BLOCKED", reason=str(error)[:500])

        self.checkpoint("authoring interrupted", interrupt)

    def apply_control(self):
        """Honor a queued operator stop after sealing the in-flight attempt."""
        signal = self.stop_requested()
        if signal is None:
            return False

        def stop(db, run):
            db.execute(
                "UPDATE control_requests SET applied=? WHERE id=?",
                (self.ledger.now(), signal["id"]),
            )
            if signal["command"] == "pause":
                return self.move(status="PAUSED", reason=signal["reason"])
            return self.cancel(signal["reason"])

        self.checkpoint("apply operator request", stop, inputs={"signal": signal["id"]})
        return True

    def request_stop(self, command, data, request, expected):
        reason = data.get("reason", "operator pause").strip()
        if not reason:
            raise ValueError("cancellation requires a reason")
        self.db.execute(
            "INSERT INTO control_requests VALUES(?,?,?,?,?,NULL)",
            (request, self.rid, command, reason, expected),
        )

    def cancel(self, reason):
        if not reason.strip():
            raise ValueError("cancellation requires a reason")
        Evidence.close_recordings(self)
        self.ledger.set_state(
            self.db, self.rid, status="CANCELLED", reason=reason.strip()
        )
        return {}

    def status(self):
        if self.config.mode == "research_only":
            from . import workspace_readonly

            return workspace_readonly.status(self)
        run = self.run
        active = run["status"] == "RUNNING"
        pending = []
        actions = (
            ["pause", "cancel"]
            if active
            else (
                ["resume", "cancel"]
                if run["status"] in {"PAUSED", "BLOCKED", "RECOVERING"}
                else []
            )
        )
        if run["phase"] == "AWAITING_CLARIFICATION" and run["status"] != "CANCELLED":
            pending.append(
                self.read("question", self.iid)
                | {"request_ref": self.doc("question")["id"]}
            )
            if active:
                actions.append("answer")
        elif active and not self.read("handoff", self.iid):
            actions.append("resume")
        plan = self.read("release_plan", self.iid)
        if (
            active
            and self.read("handoff", self.iid)
            and "interactions" in self.read("spec", self.iid)
            and run["phase"] in ("IMPLEMENTING", "VERIFYING")
        ):
            actions.append("resume" if plan else "build")
        trial = self.read("inference_dispatch", self.iid)
        if active and run["phase"] == "TESTING" and trial:
            from . import workspace_inference

            if workspace_inference.pending(self):
                actions.append("resume")
        elif active and run["phase"] == "TESTING":
            actions.append(
                "resume" if self.read("study_dispatch", self.iid) else "study"
            )
        if active and run["phase"] == "SYNTHESIZING":
            actions.append("resume")
        if run["phase"] == "FINALIZING" and actions:
            actions = ["resume"]
        review = workspace_study.summary(self)
        validation = workspace_validation.summary(self)
        directions = walkthrough = None
        hold = self.read("automation_hold", self.iid)
        if self.config.mode == "creative_director":
            from . import workspace_directions

            directions = workspace_directions.summary(self)
        if self.read("walkthrough", self.iid):
            from . import workspace_presentation

            walkthrough = workspace_presentation.summary(self)
        if active and run["phase"] == "VALIDATING":
            actions.append(
                "resume" if self.read("validation_dispatch", self.iid) else "validate"
            )
        if run["phase"] == "AWAITING_REVIEW" and validation:
            if active:
                actions.append("review")
            pending.append({"key": "validation", **validation})
        elif run["phase"] == "AWAITING_REVIEW" and review:
            if active:
                actions.extend(
                    ["feedback", "review", "walkthrough"]
                    if review["index"]
                    else ["resume"]
                )
            pending.append({"key": "review", **review})
        if (
            active
            and "resume" not in actions
            and (
                self.config.mode == "autonomous"
                and not hold
                and not validation
                and run["phase"]
                in ("IMPLEMENTING", "TESTING", "VALIDATING", "AWAITING_REVIEW")
                or self.config.mode == "creative_director"
                and run["phase"] == "AWAITING_REVIEW"
                and not validation
                and workspace_directions.needs_publication(self, directions)
            )
        ):
            actions.append("resume")
        receipt = self.read("qa_receipt", self.iid)
        released = self.read("release", self.iid)
        status = {
            "release": released,
            "research": review,
            "mode": self.config.mode,
            "protections": workspace_history.protected(self),
            "directions": directions,
            "walkthrough": walkthrough,
            "automation_hold": hold,
            "repair": self.read("repair", self.iid),
            "latest_qa": receipt["summary"] if receipt and not released else None,
            "run_id": self.rid,
            "revision": run["revision"],
            "phase": run["phase"],
            "status": run["status"],
            "active_iteration": self.iid,
            "pending": pending,
            "next_actions": actions,
            "reason": run["reason"],
            "artifact_paths": {"repository": str(self.root / "repository")},
            "source_ref": self.iteration["source_ref"],
            "base_commit": self.iteration["base_commit"],
            "source_commit": self.source_commit,
            "parent": self.iteration["parent"],
            "iteration_number": self.iteration["number"],
            "branch": self.config.branch,
            "selection": workspace_validation.selection(self, validation),
            "validation": validation,
            "validation_decision": self.read("validation_decision", self.iid),
            "revision_source": self.read("revision", self.iid),
            "execution": "sandboxed-fixture" if self.sandboxed else "scripted-fixture",
            "handoff": self.read("handoff", self.iid),
            "untrusted_dispatch_enabled": False,
        }

        if workspace_study.modeled(self):
            from . import workspace_panel, workspace_semantic

            validation_stage = run["phase"] == "VALIDATING" or bool(validation)
            panel = workspace_panel.summary(self, validation=validation_stage)
            # Keep the locked model, rates and total cap visible between panels.
            first = self.db.execute(
                "SELECT id FROM iterations WHERE run=? ORDER BY number LIMIT 1",
                (self.rid,),
            ).fetchone()
            policy = self.read("panel_dispatch", f"{first['id']}:iteration")
            semantic = (
                workspace_semantic.status(self)
                if workspace_study.collected(self)
                else None
            )
            status.update(
                execution="model-panel",
                panel=panel,
                model_policy={
                    key: policy[key]
                    for key in (
                        "provider",
                        "model",
                        "input_rate",
                        "output_rate",
                        "max_input",
                        "prompt_digest",
                        "run_cap_microdollars",
                    )
                }
                | {
                    "spent_microdollars": run["spent"],
                    "reserved_microdollars": run["reserved"],
                    "remaining_microdollars": max(
                        0,
                        policy["run_cap_microdollars"] - run["spent"] - run["reserved"],
                    ),
                },
                semantic_review=semantic,
                can_fund_panel=workspace_panel.can_fund(self),
            )
            if active and run["phase"] in ("TESTING", "VALIDATING", "SYNTHESIZING"):
                actions[:] = ["pause", "cancel"]
                if workspace_study.collected(self):
                    if semantic and semantic["pending"]:
                        actions.append("semantic")
                        pending.append({"key": "semantic", **semantic})
                    else:
                        actions.append("resume")
                elif not panel or panel["can_dispatch"]:
                    actions.append("panel")
                else:
                    actions.append("resume")
            if stop := self.stop_requested():
                status["queued"] = stop["command"]
                actions[:] = ["resume"]
            if panel and "panel" not in actions:
                panel["can_dispatch"] = False
        elif trial:
            status["execution"] = "single-participant"
            status["inference"] = {
                key: trial[key]
                for key in (
                    "provider",
                    "model",
                    "prompt_digest",
                    "assignment",
                    "input_rate",
                    "output_rate",
                    "max_input",
                )
            } | {
                "cap_usd": trial["limits"]["cost_limit_usd"],
                "spent_microdollars": run["spent"],
                "reserved_microdollars": run["reserved"],
                "scored_study": False,
            }
        elif (
            "study" in actions
            and self.sandboxed
            and self.config.mode == "supervised"
            and self.iteration["number"] == 1
            and not self.iteration["parent"]
        ):
            actions.append("panel")
        if "panel" in actions:
            # The winning release can be older than the current head. Show the
            # operator exactly which reference files and QA results to inspect.
            selected = run["phase"] == "VALIDATING"
            iid = status["selection"]["candidate"] if selected else self.iid
            tested = self.read("release", iid)
            status["panel_target"] = {
                "kind": "validation" if selected else "iteration",
                "iteration": iid,
                "commit": tested["commit"],
                "build_digest": tested["build_digest"],
                "reference_path": (
                    Path(tested["bundle_path"]).parent / "reference"
                ).as_posix(),
                "qa_path": tested["qa_path"],
            }
        return status

    def command(self, cmd, data, request, expected):
        def apply(db, run):
            if cmd == "resume" and run["status"] == "RECOVERING":
                return {}
            current = self.status()
            if cmd not in current["next_actions"]:
                raise ConflictError("operation unavailable at this checkpoint")
            if cmd in ("pause", "cancel") and (current.get("panel") or {}).get(
                "interrupted"
            ):
                self.request_stop(cmd, data, request, expected)
                status = "RECOVERING" if run["status"] == "BLOCKED" else "RUNNING"
                return self.move(
                    status=status,
                    reason="recover interrupted panel before operator stop",
                )
            if cmd == "panel":
                raise ConflictError("panel requires explicit authorization")
            if cmd == "semantic":
                from . import workspace_semantic

                return workspace_semantic.submit(self, data, request, expected)
            if cmd == "walkthrough":
                from . import workspace_presentation

                return workspace_presentation.apply(self, data)
            if cmd == "validate":
                return workspace_validation.begin(self)
            if cmd == "review":
                if "metric" in data and (
                    not workspace_study.modeled(self)
                    or self.read("validation", self.iid)
                ):
                    raise ConflictError(
                        "finding or metric requires a model development review"
                    )
                if self.read("validation", self.iid):
                    if data.get("direction") or data.get("protect"):
                        raise ConflictError(
                            "a validation review cannot revise the design"
                        )
                    return workspace_validation.finish(
                        self, data, request=request, expected=expected
                    )
                return workspace_history.decide(
                    self, data, request=request, expected=expected
                )
            if cmd == "study":
                return workspace_study.begin(self, data["retry_drill"])
            if cmd == "feedback":
                from . import workspace_feedback

                return workspace_feedback.apply(self, data)
            if cmd == "build":
                return release.begin(self, data["repair_drill"])
            if cmd == "answer":
                ref = self.resolve(data["question"], data["file"], "human")
                # The operator supplied the answer, superseding any designer lease.
                db.execute(
                    "UPDATE jobs SET status='cancelled',lease_until=NULL WHERE run=? AND input_doc=? AND status IN ('queued','leased','retry_pending')",
                    (self.rid, self.doc("question")["id"]),
                )
                return {"resolution": ref}
            if cmd == "pause":
                self.ledger.recover_jobs(db, self.rid, force=True)
                return self.move(status="PAUSED", reason="operator pause")
            if cmd == "resume":
                status = "RECOVERING" if run["status"] == "BLOCKED" else "RUNNING"
                return self.move(status=status, reason="operator resumed workspace")
            if cmd == "cancel":
                return self.cancel(data["reason"])
            raise ConflictError("unsupported operator command")

        return self.checkpoint(
            cmd,
            apply,
            request_id=request,
            expected=expected,
            inputs={"cmd": cmd, **data},
        )


class ArchivedStudy(Workspace):
    """Replay a single historical roster and its comparisons at the original round."""

    def __init__(self, controller, row):
        super().__init__(controller.ledger, controller.rid, controller.pid)
        self._round = row

    @property
    def iteration(self):
        return self._round
