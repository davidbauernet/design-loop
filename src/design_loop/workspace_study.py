"""Run a locked development panel against one verified Penny production bundle."""

import json

from . import evaluation, models, pilot, release, research, workspace_history
from .adapters import workspace_build
from .storage import ConflictError, IntegrityError, new_id


def folder(c, iid=None):
    return c.ledger.artifacts.resolve(f"runs/{c.rid}/{iid or c.iid}/research")


def validation_folder(c, iid):
    return c.ledger.artifacts.resolve(f"runs/{c.rid}/{iid}/validation")


def roster(c):
    saved = c.read("roster", str(c.iteration["number"]))
    if not saved:
        raise ConflictError("missing locked development roster")
    panel = [evaluation.Assignment.model_validate(row) for row in saved]
    if any(a.cohort == "holdout" for a in panel):
        raise IntegrityError("reserved validation profile in development study")
    return panel


def _tested(c):
    return "readonly_qa" if c.config.mode == "research_only" else "release"


def modeled(c):
    """A model panel binds every later development round and validation."""
    return (
        hasattr(c, "run")
        and hasattr(c, "db")
        and c.db.execute(
            "SELECT 1 FROM documents WHERE run=? AND kind='panel_dispatch' LIMIT 1",
            (c.rid,),
        ).fetchone()
        is not None
    )


def collected(c):
    """The validation phase includes both collection and blinded grading."""
    phase = c.run["phase"]
    return phase == "SYNTHESIZING" or (
        phase == "VALIDATING" and bool(c.read("validation_complete", c.iid))
    )


def begin(c, drill, *, model=False):
    if drill and not c.config.limits.session_retries:
        raise ConflictError("retry exercise requires an authorized retry")
    if (
        c.config.agent_adapter != "scripted"
        or c.read("study_dispatch", c.iid)
        or c.read("inference_dispatch", c.iid)
        or (not model and modeled(c))
        or (model and drill)
    ):
        raise ConflictError("expected a fresh scripted study")
    release.verify(c)
    panel = roster(c)
    tested = c.read(_tested(c), c.iid)
    c.put(
        "study_dispatch",
        c.iid,
        {
            "release_ref": c.doc(_tested(c))["id"],
            "commit": tested["commit"],
            "build_digest": tested["build_digest"],
            "retry_assignment": panel[0].id if drill else None,
            "assignments": [a.id for a in panel],
        },
    )
    pilot.assign(c, panel, tested["commit"])
    return c.move(reason="development panel bound to the verified build")


def inputs(c):
    panel = roster(c)
    plan = c.read("study_dispatch", c.iid)
    tested = c.read(_tested(c), c.iid)
    if (
        not plan
        or plan["release_ref"] != c.doc(_tested(c))["id"]
        or any(plan[k] != tested[k] for k in ("commit", "build_digest"))
        or plan["assignments"] != [a.id for a in panel]
    ):
        raise IntegrityError("study no longer matches the verified release and roster")
    return panel, plan, tested


def collect(c, runtime=None):
    release.verify(c)
    panel, plan, tested = inputs(c)
    if not collect_panel(
        c,
        c.iid,
        panel,
        tested,
        c.read("candidate", c.iid)["info"],
        folder(c) / "reports",
        "iteration",
        plan["retry_assignment"],
        runtime=runtime,
    ):
        return False
    if not c.apply_control():
        c.advance("SYNTHESIZING", "development session attempts recorded")
    return True


def collect_panel(
    c, iid, panel, tested, info, output, kind, retry_assignment=None, *, runtime=None
):
    from .adapters import workspace_session

    if modeled(c):
        from . import workspace_panel

        return workspace_panel.collect(
            c, runtime, iid, panel, tested, info, output, kind
        )
    production = c.ledger.artifacts.resolve(tested["bundle_path"]).parent
    limits = c.config.limits

    def verify():
        workspace_build.verify_candidate(release.build_root(c), production, info)

    def worker(a, binding, staging, job_id):
        return workspace_session.run(
            a,
            binding,
            production,
            staging,
            limits=limits,
            interrupt=a.id == retry_assignment and binding.attempt == 1,
        )

    pilot.collect_attempts(
        c,
        iid,
        panel,
        tested,
        output,
        kind,
        verify,
        worker,
        capture_interrupted=True,
    )
    return True


def evidence(c, panel, tested, *, validation=None, iid=None):
    """Recover only receipts bound to the assigned session and its journal."""
    from .adapters import workspace_session

    iid = validation or iid or c.iid
    root = validation_folder(c, iid) if validation else folder(c, iid)
    assignments = {a.id: a for a in panel}
    data = {a.id: [] for a in panel}
    contexts = set()
    for row in c.db.execute(
        """SELECT a.id AS aid,a.build,s.id AS sid,s.attempt,s.counted,s.outcome,d.body
        FROM assignments a JOIN sessions s ON s.assignment=a.id
        LEFT JOIN documents d ON d.id=s.result AND d.run=? AND d.iteration=a.iteration
        WHERE a.iteration=? AND (a.cohort='holdout')=? ORDER BY a.id, s.attempt""",
        (c.rid, iid, bool(validation)),
    ):
        if (
            not row["body"]
            or row["aid"] not in data
            or row["build"] != tested["commit"]
        ):
            raise IntegrityError("unbound study session")
        sealed = json.loads(row["body"])
        raw = sealed["receipt"]
        if (
            raw["binding"]["session"] != row["sid"]
            or raw["outcome"] != row["outcome"]
            or bool(row["counted"]) != (raw["outcome"] in models.VALID_OUTCOMES)
            or row["attempt"] != len(data[row["aid"]]) + 1
        ):
            raise IntegrityError("browser receipt disagrees with the session journal")
        if row["counted"]:
            binding = research.SessionBinding.model_validate(raw["binding"])
            if binding.assignment != row["aid"] or binding.attempt != row["attempt"]:
                raise IntegrityError(
                    "participant packet assigned to a different attempt"
                )
            workspace_session.verify_inputs(
                assignments[row["aid"]],
                raw,
                research.attempt_directory(root / "reports", binding),
            )
        context = (raw.get("capture") or {}).get("context")
        if context:
            if context in contexts:
                raise IntegrityError("reused participant browser context")
            contexts.add(context)
        logged = [
            json.loads(event["body"])
            for event in c.db.execute(
                "SELECT body FROM events WHERE session=? ORDER BY seq", (row["sid"],)
            )
        ]
        if logged != (raw["events"] if row["counted"] else []):
            raise IntegrityError("browser events disagree with the session journal")
        data[row["aid"]].append(sealed)
    return data


def synthesize(c):
    from . import workspace_research

    release.verify(c)
    panel, _, tested = inputs(c)
    receipts = evidence(c, panel, tested)
    output = folder(c) / "reports"
    report, findings = workspace_research.synthesize(c, panel, receipts, output)

    def save():
        c.put("study_report", c.iid, report, "researcher")
        if retest := workspace_history.retest(c, report):
            c.put("retest", c.iid, retest)
        c.put("findings", c.iid, findings, "researcher")
        c.put("feedback", c.iid, {"threads": [], "dispositions": [], "briefs": []})

    if c.config.mode == "research_only":
        c.advance("FINALIZING", "read-only observations recorded", save)
        return
    c.advance("AWAITING_REVIEW", "research available for review", save)


def board_current(c):
    board = c.read("board", c.iid)
    return board and board["feedback"] == c.doc("feedback")["id"]


def publish(c):
    from . import workspace_report

    if board_current(c):
        return
    c.ledger.artifacts.verify(run_id=c.rid)
    root = folder(c)
    out = root / "boards" / new_id()
    state = c.read("feedback", c.iid)
    report = evaluation.RoundReport.model_validate(c.read("study_report", c.iid))
    workspace_report.render(
        out,
        report=report,
        findings=c.read("findings", c.iid),
        threads=state["threads"],
        dispositions=state["dispositions"],
        canvas=c.read("canvas", c.iid),
        qa=c.root / c.read(_tested(c), c.iid)["qa_path"],
        sessions=root / "sessions",
    )
    if not (out / "index.html").is_file():
        raise IntegrityError("research board was not created")

    def save():
        release._seal(c, out, "review")
        c.put(
            "board",
            c.iid,
            {
                "feedback": c.doc("feedback")["id"],
                "index": str((out / "index.html").relative_to(c.root)),
                "build_ref": report.build_ref,
                "report_ref": c.doc("study_report")["id"],
                "findings_ref": c.doc("findings")["id"],
            },
        )

    c.advance(None, "review board published", save)


def summary(c):
    result = c.read("study_report", c.iid)
    if not result:
        return None
    scores = result["scores"]["overall"]
    # Preview the ranking cheaply. Approval and selection reverify each archive.
    candidates = {
        row["id"]: c.read("study_report", row["id"])
        for row in c.db.execute(
            "SELECT id FROM iterations WHERE run=? AND state='frozen' AND number<? ORDER BY number",
            (c.rid, c.iteration["number"]),
        )
    }
    candidates[c.iid] = result
    board = c.read("board", c.iid) if board_current(c) else None
    return {
        "build_ref": result["build_ref"],
        **(
            {
                "inference": result.get("inference"),
                "changes": workspace_history.choices(c, workspace_history.protected(c)),
            }
            if modeled(c)
            else {}
        ),
        "expected": scores["expected_assignments"],
        "counted": scores["counted_assignments"],
        "attempts": len(result["attempts"]),
        "coverage_complete": scores["coverage_complete"],
        "aggregate": scores["aggregate"],
        "metrics": {k: v["score"] for k, v in scores["metrics"].items()},
        "meets_targets": scores["meets_targets"],
        "missing": scores["missing"],
        "findings": [f["id"] for f in c.read("findings", c.iid)],
        "review_id": c.doc("feedback")["id"],
        "review_revision": c.doc("feedback")["rev"],
        "retest": c.read("retest", c.iid),
        "comparisons": result["comparisons"],
        "qualifies": result["qualifies"],
        "ranking": None
        if c.config.mode == "research_only"
        else workspace_history.rank(candidates),
        "index": board["index"] if board else None,
    }


def audit(c):
    from . import workspace_research

    if modeled(c):
        workspace_history.verify_revision(c)
    panel, _, tested = inputs(c)
    receipts = evidence(c, panel, tested)
    report, findings = workspace_research.synthesize(
        c, panel, receipts, folder(c) / "reports"
    )
    if workspace_history.retest(c, report) != c.read("retest", c.iid):
        raise IntegrityError("retest differs from the approved revision")
    if report != evaluation.RoundReport.model_validate(
        c.read("study_report", c.iid)
    ) or findings != c.read("findings", c.iid):
        raise IntegrityError("stored synthesis differs from the browser evidence")
    board = c.read("board", c.iid)
    # Synthesis and feedback are committed before their HTML board. A crash
    # in that interval followed by cancellation leaves no board to republish.
    # Never promote an older board or relax the evidence checks above.
    if not board_current(c) and not (
        modeled(c)
        and c.run["phase"] == "AWAITING_REVIEW"
        and c.run["status"] == "CANCELLED"
        and c.iteration["state"] == "quarantined"
        and c.read("decision", c.iid) is None
    ):
        raise IntegrityError("stale review board")
    if board is not None and (
        board["report_ref"] != c.doc("study_report")["id"]
        or board["findings_ref"] != c.doc("findings")["id"]
        or board["build_ref"] != tested["commit"]
        or not c.ledger.artifacts.resolve(board["index"]).is_file()
    ):
        raise IntegrityError("stale review board")
    return summary(c)
