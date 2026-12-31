"""Blinded, operator-attested judgments on locked first impressions.

The human operator sends only the packet to each reviewer. Identity is attested
by the operator, not authenticated by a participant or a model. An adjudicator
receives neither the initial verdict nor the author's identity.
"""

import json
from typing import Annotated

from pydantic import Field

from . import evaluation, models, research, workspace_study
from .storage import ConflictError, IntegrityError


class Decision(models.Record):
    id: research.Digest
    offering: bool
    audience: bool
    cues: list[models.Text]
    rationale: Annotated[str, Field(min_length=1, max_length=4000)]
    ambiguous: bool


class Submission(models.Record):
    target: research.Digest
    reviewer: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")]
    decisions: Annotated[list[Decision], Field(min_length=1)]


def _answers(panel, evidence):
    """Use the same first counted required attempt per profile as score_round."""
    by_profile = {}
    for assignment in panel:
        if not assignment.scenario.required or assignment.profile_id in by_profile:
            continue
        for item in evidence.get(assignment.id, []):
            receipt = item["receipt"]
            if receipt["outcome"] not in models.VALID_OUTCOMES:
                continue
            bound = research.SessionBinding.model_validate(receipt["binding"])
            if bound.assignment != assignment.id or bound.adapter != "sdk":
                raise IntegrityError("first impression has a different binding")
            impression = evaluation.FirstImpression.model_validate(
                receipt["first_impression"]
            )
            token = research._digest([bound.model_dump(), impression.model_dump()])
            by_profile[assignment.profile_id] = (token, assignment.id, impression)
            break
    return {
        key: (aid, impression) for key, aid, impression in sorted(by_profile.values())
    }


def _packet(study, answers, stage):
    public = {
        "stage": stage,
        "rubric": study.rubric.model_dump(exclude={"thresholds"}),
        "answers": [
            {"id": key, "impression": impression.model_dump()}
            for key, (_, impression) in answers.items()
        ],
    }
    return {**public, "target": research._digest([study.rubric.model_dump(), public])}


def _check(study, answers, first, data):
    submission = Submission.model_validate(data, strict=True)
    stage = "second" if first else "initial"
    if not answers or submission.target != _packet(study, answers, stage)["target"]:
        raise ConflictError("stale or mismatched blinded review target")
    if first and submission.reviewer.casefold() == first.reviewer.casefold():
        raise ConflictError("the second reviewer must be independent")
    ids = [d.id for d in submission.decisions]
    if len(ids) != len(answers) or set(ids) != answers.keys():
        raise ConflictError("review each blinded answer exactly once")
    for d in submission.decisions:
        if (
            len(d.cues) != len(set(d.cues))
            or set(d.cues) - study.rubric.essential_cues.keys()
        ):
            raise ConflictError("use distinct cues from the locked rubric")
        if first and d.ambiguous:
            raise ConflictError("the second review must resolve each ambiguity")
    return submission


def _saved(c, key, iid):
    """Check the exact operator mutation as well as its revision-fenced document."""
    doc = c.ledger.latest_document(c.rid, "semantic_review", key)
    if not doc:
        return None
    if doc["rev"] != 1 or doc["iteration"] != iid or doc["author"] != "human":
        raise IntegrityError("replaced or misbound semantic review")
    saved = json.loads(doc["body"])
    try:
        data = saved["submission"]
        expected = saved["expected_revision"]
        receipt = c.ledger.request_receipt(
            saved["request_id"],
            run_id=c.rid,
            project_id=c.pid,
            expected_revision=expected,
            inputs={"cmd": "semantic", **data},
            actor="human",
            reason="semantic",
        )
    except (ConflictError, KeyError, TypeError) as exc:
        raise IntegrityError(
            "semantic review differs from its operator request"
        ) from exc
    if receipt != {"run_id": c.rid, "revision": expected + 1}:
        raise IntegrityError("semantic review has no operator receipt")
    return data


def _state(c, panel, evidence, validation_iid):
    answers = _answers(panel, evidence)
    iid = validation_iid or c.iid
    key = f"{c.iid}:{'validation' if validation_iid else 'iteration'}"
    first = None
    judgments = {}
    completed = 0
    for stage in ("initial", "second"):
        logical = f"{key}:{stage}"
        data = _saved(c, logical, iid)
        if data is None:
            if answers:
                return (logical, iid, answers, first), judgments, completed
            continue
        if stage == "second" and first is None:
            raise IntegrityError("second review without an initial judgment")
        submission = _check(c.study, answers, first, data)
        for decision in submission.decisions:
            aid, _ = answers[decision.id]
            judgment = evaluation.ImpressionReview(
                reviewer=submission.reviewer,
                **decision.model_dump(exclude={"id"}),
            )
            judgments.setdefault(aid, []).append(judgment)
        completed += len(answers)
        if stage == "initial":
            first = submission
            ambiguous = {d.id for d in first.decisions if d.ambiguous}
            answers = {
                k: item
                for k, item in answers.items()
                if k in ambiguous
                or evaluation.impression_needs_review(item[1], c.study)
            }
    return None, judgments, completed


def reviews(c, panel, evidence, *, validation=None):
    queue, judgments, _ = _state(
        c, panel, evidence, validation["iteration"] if validation else None
    )
    if queue:
        raise ConflictError("complete blinded semantic review before synthesis")
    return judgments


def _current(c):
    if (
        c.run["phase"] not in {"SYNTHESIZING", "VALIDATING"}
        or not workspace_study.modeled(c)
        or not workspace_study.collected(c)
    ):
        return None, {}, 0
    holdout = c.run["phase"] == "VALIDATING"
    iid = c.read("validation_dispatch", c.iid)["iteration"] if holdout else None
    panel = c.panel(c.iteration, holdout=holdout)
    # Cheap status reads need only the counted result documents. Full audit
    # precedes disclosure and acceptance, then runs again at synthesis.
    evidence = {}
    for row in c.db.execute(
        """SELECT a.id,d.body FROM assignments a JOIN sessions s ON s.assignment=a.id
        JOIN documents d ON d.id=s.result AND d.iteration=a.iteration AND d.run=?
        WHERE a.iteration=? AND (a.cohort='holdout')=? AND s.counted=1""",
        (c.rid, iid or c.iid, holdout),
    ):
        evidence[row["id"]] = [json.loads(row["body"])]
    return _state(c, panel, evidence, iid)


def status(c):
    queue, _, completed = _current(c)
    if not queue and not completed:
        return None
    return {
        "pending": len(queue[2]) if queue else 0,
        "completed": completed,
        "stage": ("second" if queue[3] else "initial") if queue else "complete",
    }


def pending(c):
    return bool(_current(c)[0])


def _open(c):
    from . import workspace_panel

    queue, _, _ = _current(c)
    if not queue or c.run["status"] != "RUNNING":
        raise ConflictError("no blinded semantic review is pending")
    workspace_panel.audit(c, validation=c.run["phase"] == "VALIDATING")
    return queue


def packet(c):
    _, _, answers, first = _open(c)
    return _packet(c.study, answers, "second" if first else "initial")


def submit(c, data, request, expected):
    logical, iid, answers, first = _open(c)
    _check(c.study, answers, first, data)
    c.put(
        "semantic_review",
        logical,
        {"request_id": request, "expected_revision": expected, "submission": data},
        "human",
        iid=iid,
    )
    return c.move(reason="blinded first-impression review recorded")
