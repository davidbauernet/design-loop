"""Revision decisions, verified lineage and development round selection."""

from datetime import UTC, datetime

from . import contracts, evaluation
from .adapters import penny_workspace as penny
from .storage import ConflictError, IntegrityError


def protected(c):
    """Carry the creative brief and any additional operator protections across forks."""
    keys = set(c.read("revision", c.iid, {}).get("constraints", []))
    for text in c.brief.creative.protected:
        name = text.casefold().replace("-", " ")
        if "label" in name or "section name" in name:
            keys.add("section-labels")
        if "overview" in name:
            keys.add("overview-copy")
        if "dashboard" in name:
            keys.add("dashboard")
        if "employer" in name:
            keys.add("employer")
    return sorted(keys)


def prior(c):
    from .workspace_archive import load

    return [
        load(c.ledger, row["id"])
        for row in c.db.execute(
            "SELECT id FROM iterations WHERE run=? AND state='frozen' AND number<? ORDER BY number",
            (c.rid, c.iteration["number"]),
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


DIRECTION_ACTIONS = {"choose_direction", "reject_directions", "request_changes"}
REVISION_ACTIONS = {"continue", "redirect", "choose_direction"}


def choices(c, constraints):
    from .controller import available_directions

    if c.iteration["number"] >= c.config.max_iterations:
        return {}
    return available_directions(penny.edition(c.root, c.source_commit), constraints)


def _record(
    c, action, review, reason, ranking, plan, *, actor, constraints, candidate=None
):
    from . import release, workspace_study

    release.verify(c)
    workspace_study.audit(c)
    if action == "select" and (
        not ranking["eligible"] or ranking["candidate"] != candidate
    ):
        raise ConflictError("select requires the leading eligible iteration ID")
    if action in REVISION_ACTIONS and plan["change"] not in choices(c, constraints):
        raise ConflictError(
            "change conflicts with protections, current edition or round limit"
        )
    decision = contracts.ReviewDecision(
        action=action,
        actor=actor,
        target=review["id"],
        target_revision=review["rev"],
        direction_ref=candidate or plan.get("change"),
        rationale=reason.strip(),
        constraints=constraints,
        at=datetime.now(UTC),
    )
    c.put("decision", c.iid, decision, actor)
    c.put(
        "review_plan", c.iid, {**plan, "ranking": ranking, "constraints": constraints}
    )
    return c.move("FINALIZING", reason=f"{actor} decision recorded for publication")


def ranking_for_review(c):
    candidates = {a["iteration"]: a["report"] for a in prior(c)}
    candidates[c.iid] = c.read("study_report", c.iid)
    return rank(candidates)


def decide(c, data):
    review = c.doc("feedback")
    action = data.get("action")
    if action not in DIRECTION_ACTIONS and (
        data["target"],
        data["target_revision"],
    ) != (review["id"], review["rev"]):
        raise ConflictError("expected current review ID and target revision")
    if (
        action not in {"continue", "redirect", "select", "finish"} | DIRECTION_ACTIONS
        or not data["reason"].strip()
    ):
        raise ValueError("expected a supported review action and a reason")
    if action != "continue" and (data["change"] or data["thread"]):
        raise ValueError("only continue can approve a thread revision")
    if action != "select" and data["candidate"]:
        raise ValueError("only select can specify a candidate")
    direction = data.get("direction")
    if action not in {"redirect", "choose_direction"} and direction is not None:
        raise ValueError("unexpected direction for this action")
    if data.get("protect") and action != "redirect":
        raise ValueError("use redirect to add protected constraints")
    constraints = sorted(set(protected(c)) | set(data.get("protect", [])))
    plan = {}
    if action in DIRECTION_ACTIONS:
        if c.config.mode != "creative_director":
            raise ConflictError("direction decisions require creative_director mode")
        from . import workspace_directions

        plan = workspace_directions.decide(
            c, {"direction": None, "protect": [], **data}
        )
        if plan is None:
            return c.move(reason=data["reason"].strip())
        review = {"id": data["target"], "rev": data["target_revision"]}
    elif action in REVISION_ACTIONS:
        if c.config.mode == "creative_director":
            raise ConflictError("the director must choose a presented direction")
        if action == "continue":
            plan = _approval(c, data)
        else:
            if direction not in choices(c, constraints):
                raise ConflictError(
                    "redirect requires an available unprotected direction"
                )
            plan = {"change": direction, "directive": data["reason"].strip()}
    elif c.config.mode == "creative_director" and action == "select":
        from . import workspace_directions

        packet = workspace_directions.summary(c)
        if packet and packet["status"] != "chosen":
            raise ConflictError("resolve the creative review or explicitly finish")
    return _record(
        c,
        action,
        review,
        data["reason"],
        ranking_for_review(c),
        plan,
        actor="human",
        constraints=constraints,
        candidate=data["candidate"],
    )


def finalize(c):
    from .workspace_archive import freeze

    archive = freeze(c)
    plan = archive["review_plan"]
    action = archive["decision"]["action"]
    if action in REVISION_ACTIONS:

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
        if not selected:
            from .integrity import Evidence

            Evidence.close_recordings(c)
        c.ledger.set_state(
            db,
            c.rid,
            phase="VALIDATING" if selected else "COMPLETE",
            status="RUNNING" if selected else "FINISHED",
            guard=True,
            reason="reserved validation pending"
            if selected
            else "development closed without validation",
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
    if not fork and archive["decision"]["action"] == "choose_direction":
        from . import workspace_directions

        workspace_directions.verify(c, parent)
    source = penny.revise(c.root, archive["candidate_commit"], c.iid, change)
    feedback = archive["feedback"]
    return {
        "parent": parent,
        "parent_commit": archive["commit"],
        "source_commit": source,
        "change": change,
        "constraints": archive["decision"].get("constraints", []),
        "directive": plan.get("directive"),
        "directions": plan.get("directions"),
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
