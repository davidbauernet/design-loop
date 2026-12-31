"""Revision decisions, verified lineage and development round selection."""

from datetime import UTC, datetime
from fractions import Fraction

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


def _approval(c, data, *, model=False):
    if c.iteration["number"] >= c.config.max_iterations:
        raise ConflictError("development round limit reached")
    if not model and (
        data["change"] != "labels" or penny.edition(c.root, c.source_commit) != 1
    ):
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
        or (not model and not finding["id"].endswith(".destination-missed"))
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
        "change": data["change"],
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


def _model_revision(c, data, constraints):
    """Pin a bounded proposal and a measurable check to this round's actual evidence."""
    change = data["change"] or data.get("direction")
    options = choices(c, constraints)
    if change not in options:
        raise ConflictError(
            "change conflicts with protections, current edition or round limit"
        )
    if data["thread"] and data.get("finding"):
        raise ConflictError("choose a submitted thread or a finding")
    if data["thread"]:
        disposition = _approval(c, data, model=True)["disposition"]
    else:
        disposition = {
            "actor": "operator on behalf of designer",
            "response": "adapt",
            "finding_ref": data.get("finding"),
            "rationale": data["reason"].strip(),
            "proposal": options[change],
        }
    report = c.read("study_report", c.iid)
    metric = data.get("metric")
    check = ""
    if ref := disposition["finding_ref"]:
        finding = next((f for f in c.read("findings", c.iid) if f["id"] == ref), None)
        if (
            not finding
            or finding["build_ref"] != report["build_ref"]
            or not finding["evidence"]
        ):
            raise ConflictError("choose a finding from this measured build")
        check = finding["acceptance_check"] + " "
        check += "Reduce the affected share and "
        # Scenario IDs and detour screen keys can both contain periods.
        signal = ref.rsplit(".", 1)[-1]
        required_metric = {
            "destination-missed": "discovery",
            "outcome-unverified": "completion",
            "prototype-defect": "completion",
            "comprehension": "comprehension",
            "clarity": "clarity",
            "continuation": "trust",
            "efficiency": "efficiency",
            "backtracking": "efficiency",
        }.get(signal, "discovery" if ".detour-" in ref else "completion")
        if metric and metric != required_metric:
            raise ConflictError(
                "metric must match the selected finding's acceptance check"
            )
        metric = required_metric
    observed = report["scores"]["overall"]["metrics"].get(metric)
    if not observed or observed["score"] is None or metric == "accessibility":
        raise ConflictError("identify a measured participant finding, thread or metric")
    goal = "maintain full credit for" if observed["score"] == 100 else "improve"
    if not check:
        goal = goal.capitalize()
    target = ""
    if metric in ("comprehension", "completion"):
        targets = c.study.rubric.thresholds or c.config.targets
        target = (
            f" Meet the locked {metric} threshold of {getattr(targets, metric):g}%."
        )
    return {
        "change": change,
        "directive": options[change],
        "disposition": disposition,
        "metric": metric,
        "acceptance_check": check
        + f"{goal} {metric} on a complete, comparable development panel.{target}",
    }


def review_receipt(data, request, expected):
    if not request or expected is None:
        raise ConflictError("model review requires a revision-fenced human command")
    return {"request_id": request, "expected_revision": expected, "inputs": data}


def verify_review(c, receipt, decision):
    if not receipt:
        raise IntegrityError("missing human review receipt")
    data = receipt["inputs"]
    try:
        saved = c.ledger.request_receipt(
            receipt["request_id"],
            run_id=c.rid,
            project_id=c.pid,
            expected_revision=receipt["expected_revision"],
            actor="human",
            reason="review",
            inputs={"cmd": "review", **data},
        )
    except ConflictError as exc:
        raise IntegrityError("review differs from the human command") from exc
    if (
        saved != {"run_id": c.rid, "revision": receipt["expected_revision"] + 1}
        or decision.actor != "human"
        or decision.action != data["action"]
        or decision.target != data["target"]
        or decision.target_revision != data["target_revision"]
        or decision.rationale != data["reason"].strip()
        or decision.direction_ref
        != (data["change"] or data["candidate"] or data.get("direction"))
    ):
        raise IntegrityError("decision differs from the human review command")
    return data


def _review_inputs(c, data, constraints, receipt):
    revision = (
        _model_revision(c, data, constraints)
        if data["action"] in REVISION_ACTIONS
        else {}
    )
    return {
        **revision,
        "human_review": receipt,
        "report_ref": c.doc("study_report")["id"],
        "findings_ref": c.doc("findings")["id"],
        "board_ref": c.doc("board")["id"],
    }


def verify_decision(c):
    decision = contracts.ReviewDecision.model_validate(c.read("decision", c.iid))
    plan = c.read("review_plan", c.iid)
    receipt = plan.get("human_review")
    data = verify_review(c, receipt, decision)
    constraints = sorted(set(protected(c)) | set(data.get("protect", [])))
    ranking = ranking_for_review(c)
    if (
        decision.constraints != constraints
        or decision.target != c.doc("feedback")["id"]
        or decision.target_revision != c.doc("feedback")["rev"]
        or plan
        != {
            **_review_inputs(c, data, constraints, receipt),
            "ranking": ranking,
            "constraints": constraints,
        }
        or (
            decision.action == "select"
            and (
                not ranking["eligible"]
                or ranking["candidate"] != decision.direction_ref
            )
        )
    ):
        raise IntegrityError(
            "decision no longer matches the reviewed development evidence"
        )


def audit_archives(c):
    """Rebuild each frozen model score with only its own development evidence."""
    from . import workspace_archive, workspace_study
    from .workspace import ArchivedStudy

    for row in c.db.execute(
        "SELECT * FROM iterations WHERE run=? AND state='frozen' ORDER BY number",
        (c.rid,),
    ):
        archived = ArchivedStudy(c, row)
        scene = workspace_archive.load(c.ledger, row["id"])
        for key in (
            "study_report",
            "feedback",
            "findings",
            "decision",
            "review_plan",
            "board",
        ):
            if archived.doc(key)["id"] != scene["refs"][key]:
                raise IntegrityError("review input changed after archive publication")
        workspace_study.audit(archived)
        verify_decision(archived)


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


def decide(c, data, *, request=None, expected=None):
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
    from . import workspace_study

    if workspace_study.modeled(c):
        from . import workspace_panel

        if action != "finish" and not workspace_panel.can_fund(c):
            raise ConflictError(
                "unresolved charges or exhausted run cap prevent another panel"
            )
        if action in DIRECTION_ACTIONS or (
            action not in REVISION_ACTIONS and ("metric" in data or "finding" in data)
        ):
            raise ConflictError(
                "only a supervised revision may specify a finding or metric"
            )
        audit_archives(c)
        plan = _review_inputs(
            c, data, constraints, review_receipt(data, request, expected)
        )
    elif action in DIRECTION_ACTIONS:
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


def selection(c):
    decision = c.read("decision", c.iid)
    ranking = c.read("review_plan", c.iid)["ranking"]
    return {
        **ranking,
        "outcome": "awaiting validation"
        if decision["action"] == "select"
        else (
            "finished without validation"
            if ranking["eligible"]
            else "below target"
            if ranking["candidate"]
            else "unranked"
        ),
        "decision_ref": c.doc("decision")["id"],
    }


def finalize(c):
    from . import workspace_study
    from .workspace_archive import freeze

    if workspace_study.modeled(c):
        verify_decision(c)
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
            selection(c),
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
    return _revision(archive, plan, change, source)


def _revision(archive, plan, change, source):
    feedback = archive["feedback"]
    return {
        "parent": archive["iteration"],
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
        **({"metric": plan["metric"]} if "metric" in plan else {}),
        "baseline": archive["report"]["scores"]["overall"]["metrics"][
            plan.get("metric", "discovery")
        ],
        "disposition": plan.get("disposition"),
        "acceptance_check": plan.get("acceptance_check"),
    }


def verify_revision(c):
    """Rebind the child directive, constraints and baseline to its frozen parent."""
    from .workspace_archive import load

    if not c.iteration["parent"]:
        if c.read("revision", c.iid):
            raise IntegrityError("unbound model revision")
        return
    parent = load(c.ledger, c.iteration["parent"])
    plan = parent["review_plan"]
    change = plan.get("change")
    if (
        parent["run_id"] != c.rid
        or parent["commit"] != c.iteration["base_commit"]
        or parent["decision"]["action"] not in ("continue", "redirect")
        or penny.DIRECTIONS.get(change) != penny.edition(c.root, c.source_commit)
        or _revision(parent, plan, change, c.source_commit) != c.read("revision", c.iid)
    ):
        raise IntegrityError("model retest differs from the reviewed child directive")


def retest(c, report):
    revision = c.read("revision", c.iid)
    if not revision or not revision["disposition"]:
        return None
    observed = report.scores.overall.metrics[revision.get("metric", "discovery")]
    comparable = report.comparisons["parent"].comparable
    outcome = {}
    if "metric" in revision:
        baseline = evaluation.Metric.model_validate(revision["baseline"]).exact_score
        score = observed.exact_score
        parent = c.read("study_report", revision["parent"])["scores"]["overall"]
        accepted = None
        if (
            comparable
            and parent["coverage_complete"]
            and report.scores.overall.coverage_complete
            and baseline is not None
            and score is not None
        ):
            accepted = score > baseline or score == baseline == 100
            if revision["metric"] in ("comprehension", "completion"):
                targets = c.study.rubric.thresholds or c.config.targets
                minimum = Fraction(str(getattr(targets, revision["metric"])))
                accepted = accepted and score >= minimum
            if ref := revision["disposition"]["finding_ref"]:
                prior = next(
                    f for f in c.read("findings", revision["parent"]) if f["id"] == ref
                )
                current = next((f for f in report.findings if f.id == ref), None)
                if current:
                    accepted = (
                        accepted
                        and current.affected * prior["eligible"]
                        < prior["affected"] * current.eligible
                    )
                outcome["finding_recurred"] = current is not None
        outcome["accepted"] = accepted
    return {
        **revision,
        **outcome,
        "child": c.iid,
        "child_commit": report.build_ref,
        "observed": observed.model_dump(mode="json"),
        "comparable": comparable,
    }
