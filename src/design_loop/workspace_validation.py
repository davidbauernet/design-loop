"""One independent holdout against the selected, immutable Penny release."""

import json
from datetime import UTC, datetime

from . import (
    contracts,
    evaluation,
    pilot,
    research,
    workspace_archive,
    workspace_automation,
    workspace_history,
    workspace_research,
    workspace_study,
)
from .adapters import build
from .integrity import Evidence
from .storage import ConflictError, IntegrityError, json_data, new_id


def selected(c, head=None):
    """The decision belongs to the last iteration. The winning build may be older."""
    head = head or workspace_archive.load(c.ledger, c.iid)
    archives = {a["iteration"]: a for a in [*workspace_history.prior(c), head]}
    ranking = workspace_history.rank({iid: a["report"] for iid, a in archives.items()})
    choice = c.read("selection", c.iid)
    decision = head["decision"]
    if (
        not ranking["eligible"]
        or decision["action"] != "select"
        or not (
            decision["actor"] == "human"
            or (
                decision["actor"] == "controller"
                and head["review_plan"].get("automation") == workspace_automation.POLICY
                and c.config.mode == "autonomous"
                and c.sandboxed
                and head["review_plan"]["report_ref"] == head["refs"]["study_report"]
                and workspace_automation.rule(
                    head["report"], ranking, last=True, can_revise=False
                )[0]
                == "select"
            )
        )
        or decision["target"] != head["refs"]["feedback"]
        or decision["direction_ref"] != ranking["candidate"]
        or head["review_plan"]["ranking"] != ranking
        or choice
        != {
            **ranking,
            "decision_ref": head["refs"]["decision"],
            "outcome": "awaiting validation",
        }
    ):
        raise IntegrityError("validation requires the recorded eligible winner")
    scene = archives[ranking["candidate"]]
    if (
        scene["run_id"] != c.rid
        or scene["config"] != c.config.model_dump(mode="json")
        or scene["study"] != c.study.model_dump(mode="json")
        or c.config.agent_adapter != "scripted"
    ):
        raise IntegrityError("selected archive has a different study protocol")
    return scene


def _panel(c, scene):
    row = c.ledger.latest_document(c.rid, "roster", "holdout")
    if not row or row["rev"] != 1:
        raise IntegrityError("missing or replaced holdout reservation")
    panel = c.panel(c.iteration, holdout=True)
    devices = list(c.study.required_devices or c.config.devices)
    profiles = scene["study_plan"]["holdout_ids"]
    if len(profiles) != c.config.panel.holdout or len(profiles) != len(set(profiles)):
        raise IntegrityError("invalid reserved profile count")
    expected = [
        (p, slot, devices[slot % len(devices)], key, scenario)
        for slot, p in enumerate(profiles)
        for key, scenario in c.study.scenarios.items()
    ]
    actual = [
        (a.profile_id, a.slot, a.device, a.scenario_id, a.scenario) for a in panel
    ]
    if (
        actual != expected
        or len({a.id for a in panel}) != len(panel)
        or any(a.cohort != "holdout" or a.persona.device != a.device for a in panel)
    ):
        raise IntegrityError("holdout differs from the reserved device and task mix")
    # Roster IDs alone cannot detect a reused persona under a new name.
    behaviors = {research._behavior(a.persona) for a in panel}
    if len(behaviors) != len(profiles):
        raise IntegrityError("holdout personas are not independent")
    for record in c.db.execute(
        "SELECT body FROM documents WHERE run=? AND kind='roster' AND logical_key!='holdout'",
        (c.rid,),
    ):
        for item in json.loads(record["body"]):
            dev = evaluation.Assignment.model_validate(item)
            if (
                dev.profile_id in profiles
                or research._behavior(dev.persona) in behaviors
            ):
                raise IntegrityError("development profile exposed to validation")
    return panel, row["id"]


def _inputs(c, scene):
    panel, roster_ref = _panel(c, scene)
    _, directory, _, _, qa = workspace_research._qa_inputs(c, scene)
    research.validate_qa(
        directory,
        qa,
        build_ref=scene["commit"],
        build_digest=scene["build_digest"],
        run_id=c.rid,
        iteration_id=scene["iteration"],
        devices=list(c.config.devices),
    )
    plan = {
        "iteration": scene["iteration"],
        "commit": scene["commit"],
        "build_digest": scene["build_digest"],
        "release_ref": scene["refs"]["release"],
        "roster_ref": roster_ref,
        "selection_ref": c.ledger.latest_document(c.rid, "selection", c.iid)["id"],
        "assignments": [a.id for a in panel],
    }
    return plan, panel


def begin(c, *, model=False):
    if (
        c.run["phase"] != "VALIDATING"
        or c.read("validation_dispatch", c.iid)
        or model != workspace_study.modeled(c)
        or c.db.execute(
            """SELECT 1 FROM assignments a JOIN iterations i ON i.id=a.iteration
        WHERE i.run=? AND a.cohort='holdout'""",
            (c.rid,),
        ).fetchone()
    ):
        raise ConflictError("validation requires an unused reserved panel")
    scene = selected(c)
    plan, panel = _inputs(c, scene)
    # Fence consumption and assign every task in the same controller transaction.
    c.put("validation_dispatch", c.iid, plan, iid=scene["iteration"])
    pilot.assign(c, panel, scene["commit"], scene["iteration"])
    return c.move(reason="reserved panel bound to selected archive")


def _check(c, scene):
    plan, panel = _inputs(c, scene)
    if c.read("validation_dispatch", c.iid) != plan:
        raise IntegrityError("validation binding changed after dispatch")
    actual = {
        tuple(row)
        for row in c.db.execute(
            """SELECT a.id,a.iteration,a.build,a.device,p.body,s.body FROM assignments a
               JOIN iterations i ON i.id=a.iteration
               JOIN documents p ON p.id=a.persona AND p.run=i.run AND p.iteration=i.id
               JOIN documents s ON s.id=a.scenario AND s.run=i.run AND s.iteration=i.id
               WHERE i.run=? AND a.cohort='holdout'""",
            (c.rid,),
        )
    }
    if actual != {
        (
            a.id,
            scene["iteration"],
            scene["commit"],
            a.device,
            json_data(a.persona),
            json_data(a.scenario),
        )
        for a in panel
    }:
        raise IntegrityError("holdout assignments differ from dispatch")
    return panel


def _measure(c, scene, panel, root):
    evidence = workspace_study.evidence(
        c, panel, scene["release"], validation=scene["iteration"]
    )
    if not workspace_study.modeled(c) and any(
        not attempts for attempts in evidence.values()
    ):
        raise IntegrityError("missing validation attempt journal")
    report, findings = workspace_research.synthesize(
        c, panel, evidence, root / "reports", validation=scene
    )
    if report.protocol != scene["report"]["protocol"]:
        raise IntegrityError("validation protocol differs from selection")
    return report, findings


def outcome(report):
    if not report.scores.overall.coverage_complete:
        return "incomplete"
    if not report.gate_passed or report.critical_count or not report.qualifies:
        return "review required"
    return "validated"


def _complete(c, reason):
    Evidence.close_recordings(c)
    c.ledger.set_state(
        c.db, c.rid, phase="COMPLETE", status="FINISHED", reason=reason, guard=True
    )
    return {}


def collect(c, runtime=None):
    from . import workspace_report

    scene = selected(c)
    panel = _check(c, scene)
    iid = scene["iteration"]
    root = workspace_study.validation_folder(c, iid)
    modeled = workspace_study.modeled(c)
    if not workspace_study.collected(c):
        if (
            not workspace_study.collect_panel(
                c,
                iid,
                panel,
                scene["release"],
                scene["candidate"]["info"],
                root / "reports",
                "validation",
                runtime=runtime,
            )
            or c.apply_control()
        ):
            return False
        if modeled:
            c.advance(
                None,
                "validation attempts recorded for blinded review",
                lambda: c.put(
                    "validation_complete", c.iid, {"iteration": iid}, iid=iid
                ),
            )
    if modeled:
        from . import workspace_semantic

        if workspace_semantic.pending(c):
            return False
    scene = selected(c)
    report, findings = _measure(c, scene, panel, root)
    out = root / "boards" / new_id()
    workspace_report.render(
        out,
        report=report,
        findings=findings,
        threads=[],
        dispositions=[],
        canvas=scene["canvas"],
        qa=c.root / scene["qa_path"],
        sessions=root / "sessions",
        selected_archive={
            "board": c.ledger.artifacts.resolve(scene["board_path"]),
            "branch": scene["branch"],
            "number": scene["number"],
        },
    )
    index = (out / "index.html").relative_to(c.root).as_posix()
    hashes = build.checksums(out)
    if "index.html" not in hashes:
        raise IntegrityError("missing validation report")

    def publish(db, run):
        c.register_files(iid, out, hashes)
        c.put(
            "validation",
            c.iid,
            {
                "iteration": iid,
                "index": index,
                "report": report,
                "build_digest": scene["build_digest"],
                "findings": findings,
                "outcome": outcome(report),
            },
            iid=iid,
        )
        if outcome(report) == "validated":
            return _complete(c, "selected archive passed independent validation")
        return c.move(
            "AWAITING_REVIEW", reason=f"independent validation {outcome(report)}"
        )

    c.checkpoint("publish separate holdout result", publish)
    return True


def selection(c, validation):
    choice = c.read("selection", c.iid)
    if choice and validation:
        return {**choice, "outcome": validation["outcome"]}
    return choice


def summary(c):
    data = c.read("validation", c.iid)
    if not data:
        return None
    row = c.ledger.latest_document(c.rid, "validation", c.iid)
    report = data["report"]
    score = report["scores"]["overall"]
    return {
        "iteration": data["iteration"],
        **(
            {"inference": report.get("inference")} if workspace_study.modeled(c) else {}
        ),
        "commit": report["build_ref"],
        "build_digest": data["build_digest"],
        "index": data["index"],
        "outcome": data["outcome"],
        "expected": score["expected_assignments"],
        "counted": score["counted_assignments"],
        "attempts": len(report["attempts"]),
        "coverage_complete": score["coverage_complete"],
        "missing": score["missing"],
        "aggregate": score["aggregate"],
        "metrics": {k: v["score"] for k, v in score["metrics"].items()},
        "findings": [f["id"] for f in data["findings"]],
        "limitations": report["limitations"],
        "review_id": row["id"],
        "review_revision": row["rev"],
    }


def audit(c, scene):
    panel = _check(c, scene)
    data = c.read("validation", c.iid)
    if not data:
        if c.run["phase"] != "VALIDATING":
            raise IntegrityError("missing validation report")
        if workspace_study.modeled(c):
            from . import workspace_panel

            workspace_panel.audit(c, validation=True)
        return None
    iid = scene["iteration"]
    root = workspace_study.validation_folder(c, iid)
    c.ledger.artifacts.verify(run_id=c.rid)
    report, findings = _measure(c, scene, panel, root)
    index = c.ledger.artifacts.resolve(data["index"])
    if (
        data["iteration"] != iid
        or data["build_digest"] != scene["build_digest"]
        or report != evaluation.RoundReport.model_validate(data["report"])
        or findings != data["findings"]
        or outcome(report) != data["outcome"]
        or not index.is_relative_to(root / "boards")
        or not index.is_file()
        or not c.db.execute(
            "SELECT 1 FROM artifacts WHERE run=? AND iteration=? AND path=?",
            (c.rid, iid, data["index"]),
        ).fetchone()
    ):
        raise IntegrityError("validation report differs from sealed evidence")
    result = summary(c)
    if result["outcome"] == "validated":
        if c.run["phase"] != "COMPLETE":
            raise IntegrityError("passing validation was not finalized")
    elif c.run["phase"] == "COMPLETE":
        decision = contracts.ReviewDecision.model_validate(
            c.read("validation_decision", c.iid)
        )
        if (
            decision.actor != "human"
            or decision.action != "finish"
            or (decision.target, decision.target_revision)
            != (result["review_id"], result["review_revision"])
        ):
            raise IntegrityError("closure does not acknowledge the validation review")
        if workspace_study.modeled(c):
            workspace_history.verify_review(
                c, c.read("validation_review", c.iid), decision
            )
    elif c.run["phase"] != "AWAITING_REVIEW":
        raise IntegrityError("unsuccessful validation requires review")
    return result


def finish(c, data, *, request=None, expected=None):
    result = summary(c)
    if (
        data["action"] != "finish"
        or result["outcome"] == "validated"
        or not data["reason"].strip()
        or any(data[k] for k in ("change", "thread", "candidate"))
        or (data["target"], data["target_revision"])
        != (result["review_id"], result["review_revision"])
    ):
        raise ConflictError(
            "finish requires the current validation review and rationale"
        )
    audit(c, selected(c))
    decision = contracts.ReviewDecision(
        action="finish",
        actor="human",
        target=data["target"],
        target_revision=data["target_revision"],
        direction_ref=None,
        rationale=data["reason"].strip(),
        constraints=[],
        at=datetime.now(UTC),
    )
    c.put("validation_decision", c.iid, decision, "human", iid=result["iteration"])
    if workspace_study.modeled(c):
        c.put(
            "validation_review",
            c.iid,
            workspace_history.review_receipt(data, request, expected),
            iid=result["iteration"],
        )
    return _complete(c, "closed after validation review: " + decision.rationale)
