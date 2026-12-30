"""Supervised decisions, verified lineage and development round selection."""

from datetime import UTC, datetime

from . import contracts, evaluation
from .adapters import penny_workspace as penny
from .storage import ConflictError, IntegrityError


def prior(c):
    from .workspace_archive import load

    return [
        load(c.ledger, row["id"])
        for row in c.db.execute(
            "SELECT id FROM iterations WHERE run=? AND state='frozen' AND id<>? ORDER BY number",
            (c.rid, c.iid),
        )
    ]


def comparisons(c):
    if not c.iteration["parent"]:
        return {}
    archives = prior(c)
    if not archives:
        # A fork has its own roster. Show the origin even if it is incomparable.
        from .workspace_archive import load

        archives = [load(c.ledger, c.iteration["parent"])]
    history = [evaluation.RoundReport.model_validate(a["report"]) for a in archives]
    ranked = evaluation.rank_candidates(history)
    return {
        "parent": history[-1],
        "best": ranked[0] if ranked else None,
        # compare_rounds appends the parent and current report itself.
        "history": history[:-1],
    }


def rank(candidates):
    reports = {
        iid: evaluation.RoundReport.model_validate(body)
        for iid, body in candidates.items()
    }
    adapters = {r.participant_adapter for r in reports.values()}
    ranked = (
        evaluation.rank_candidates(list(reports.values())) if len(adapters) == 1 else []
    )
    winner = ranked[0] if ranked else None
    return {
        "candidate": next(
            (iid for iid, report in reports.items() if report is winner), None
        ),
        "eligible": bool(
            winner
            and winner.qualifies
            and winner.gate_passed
            and not winner.critical_count
        ),
        "rule": "eligible first, weighted score, completion, fewer high issues, earlier edition"
        if winner
        else "no comparable measured candidate",
        "alternatives": [
            {
                "iteration": iid,
                "commit": report.build_ref,
                "aggregate": report.scores.overall.aggregate,
                "completion": report.scores.overall.metrics["completion"].score,
                "high": report.high_count,
                "critical": report.critical_count,
                "qualifies": report.qualifies,
                "gate_passed": report.gate_passed,
            }
            for iid, report in reports.items()
        ],
    }


def _approval(c, data):
    if c.iteration["number"] >= c.config.max_iterations:
        raise ConflictError("development round limit reached")
    if data["change"] != "labels" or penny.edition(c.root, c.source_commit) != 1:
        raise ConflictError("only the initial Penny labels revision is supported")
    state = c.read("feedback", c.iid)
    replies = [
        item for item in state["dispositions"] if item["thread_id"] == data["thread"]
    ]
    if not replies:
        raise ConflictError("identify the submitted thread with a designer response")
    reply = replies[-1]
    finding = next(
        (f for f in c.read("findings", c.iid) if f["id"] == reply["finding_ref"]), None
    )
    if (
        not finding
        or not finding["id"].endswith(".destination-missed")
        or reply["response"] not in {"accept", "adapt"}
        or not reply["proposal"]
        or reply["protected_impact"]
        or reply not in c.read("brief_responses", reply["brief_id"], [])
        or not any(
            t["thread_id"] == reply["thread_id"]
            and t["target_ref"] == finding["build_ref"]
            and t["finding_ref"] == finding["id"]
            and t["status"] != "orphaned"
            for t in state["threads"]
        )
    ):
        raise ConflictError(
            "revision requires an answered discovery brief on this build"
        )
    return {
        "change": "labels",
        "disposition": reply,
        "acceptance_check": finding["acceptance_check"],
    }


def decide(c, data):
    from . import release, workspace_study

    review = c.doc("feedback")
    if (data["target"], data["target_revision"]) != (review["id"], review["rev"]):
        raise ConflictError("expected current review ID and target revision")
    action = data["action"]
    if action not in {"continue", "select", "finish"} or not data["reason"].strip():
        raise ValueError("expected continue, select or finish and a reason")
    if action != "continue" and (data["change"] or data["thread"]):
        raise ValueError("only continue can approve a revision")
    if action != "select" and data["candidate"]:
        raise ValueError("only select can specify a candidate")
    plan = _approval(c, data) if action == "continue" else {}
    release.verify(c)
    workspace_study.audit(c)
    candidates = {a["iteration"]: a["report"] for a in prior(c)}
    candidates[c.iid] = c.read("study_report", c.iid)
    ranking = rank(candidates)
    if action == "select" and (
        not ranking["eligible"] or ranking["candidate"] != data["candidate"]
    ):
        raise ConflictError("select requires the leading eligible iteration ID")
    decision = contracts.ReviewDecision(
        action=action,
        actor="human",
        target=review["id"],
        target_revision=review["rev"],
        direction_ref=data["candidate"] or data["change"],
        rationale=data["reason"].strip(),
        constraints=[],
        at=datetime.now(UTC),
    )
    c.put("decision", c.iid, decision, "human")
    c.put("review_plan", c.iid, {**plan, "ranking": ranking})
    return c.move("FINALIZING", reason="operator decision recorded for publication")


def finalize(c):
    from .workspace_archive import freeze

    archive = freeze(c)
    plan = archive["review_plan"]
    action = archive["decision"]["action"]
    if action == "continue":

        def reserve():
            c.ledger.reserve_iteration(
                c.db,
                c.rid,
                parent=archive["iteration"],
                source_ref=penny.SOURCE,
                base_commit=archive["commit"],
            )

        c.advance("PREPARING_WORKSPACE", "continue from verified archive", reserve)
        return

    candidates = {a["iteration"]: a["report"] for a in [*prior(c), archive]}
    ranking = rank(candidates)
    if ranking != plan["ranking"] or (action == "select" and not ranking["eligible"]):
        raise IntegrityError("selection evidence changed during publication")

    def save(db, _):
        selected = action == "select"
        c.ledger.append_document(
            db,
            c.rid,
            "selection",
            c.iid,
            "controller",
            {
                **ranking,
                "outcome": "awaiting validation"
                if selected
                else (
                    "finished without validation"
                    if ranking["eligible"]
                    else "below target"
                    if ranking["candidate"]
                    else "unranked"
                ),
                "decision_ref": archive["refs"]["decision"],
            },
        )
        c.ledger.set_state(
            db,
            c.rid,
            phase="VALIDATING" if selected else "COMPLETE",
            status="RUNNING" if selected else "FINISHED",
            guard=True,
            reason="reserved validation pending"
            if selected
            else "operator closed development",
        )
        return {}

    c.checkpoint("record verified development ranking", save)


def materialize(c):
    from .workspace_archive import load

    parent = c.iteration["parent"]
    archive = load(c.ledger, parent)
    if archive["commit"] != c.iteration["base_commit"]:
        raise IntegrityError("child no longer matches its parent")

    fork = archive["run_id"] != c.rid
    plan = {} if fork else archive["review_plan"]
    change = "unchanged" if fork else plan["change"]
    source = penny.revise(c.root, archive["candidate_commit"], c.iid, change)
    feedback = archive["feedback"]
    return {
        "parent": parent,
        "parent_commit": archive["commit"],
        "source_commit": source,
        "change": change,
        "decision_ref": archive["refs"]["decision"],
        "resolution_ref": archive["refs"]["resolution"],
        "resolution": archive["resolution"],
        "feedback_ref": archive["refs"]["feedback"],
        "open_threads": [
            t["thread_id"] for t in feedback["threads"] if t["status"] == "open"
        ],
        "deferred": [d for d in feedback["dispositions"] if d["response"] == "defer"],
        "baseline": archive["report"]["scores"]["overall"]["metrics"]["discovery"],
        "disposition": plan.get("disposition"),
        "acceptance_check": plan.get("acceptance_check"),
    }


def retest(c, report):
    revision = c.read("revision", c.iid)
    if not revision or not revision["disposition"]:
        return None
    return {
        **revision,
        "child": c.iid,
        "child_commit": report.build_ref,
        "observed": report.scores.overall.metrics["discovery"].model_dump(mode="json"),
        "comparable": report.comparisons["parent"].comparable,
    }
