"""A single supervised model session on a dedicated Penny release checkpoint."""

import json
import time
from dataclasses import asdict

from . import budgets, models, pilot, release, research, workspace_study
from .adapters import agents, inference, participant, workspace_build, workspace_session
from .storage import ConflictError, IntegrityError, Ledger, new_id

_AUTHORIZATION = "authorize one supervised participant"


def _source(c):
    """The single-participant experiment never consumes a scored or reserved panel."""
    if (
        c.config.mode != "supervised"
        or c.run["mode"] != "supervised"
        or c.run["phase"] != "TESTING"
        or c.config.agent_adapter != "scripted"
        or c.iteration["state"] != "working"
        or c.read("study_dispatch", c.iid)
        or c.read("study_report", c.iid)
        or c.read("validation_dispatch", c.iid)
        or not c.sandboxed
    ):
        raise ConflictError("expected a fresh sandboxed supervised Penny release")
    roster = c.ledger.latest_document(c.rid, "roster", str(c.iteration["number"]))
    panel = workspace_study.roster(c)
    if roster["rev"] != 1 or panel != research.make_panel(
        c.brief, c.study, c.config, iteration=c.iteration["number"], run_key=c.rid
    ):
        raise IntegrityError("development roster differs from the locked Penny study")
    research.check_development_panel(c, panel)
    tested = c.read("release", c.iid)
    return (
        panel[0],
        tested,
        {
            "assignment": panel[0].id,
            "role": "participant",
            "roster_ref": roster["id"],
            "release_ref": c.doc("release")["id"],
            "commit": tested["commit"],
            "build_digest": tested["build_digest"],
            "prompt_digest": c.read("prompts", "initial")["participant"],
        },
    )


def _approved(c):
    """Recheck the original operator request, including exact price, limits and model."""
    assignment, tested, source = _source(c)
    plan = c.read("inference_dispatch", c.iid)
    if (
        not plan
        or c.doc("inference_dispatch")["rev"] != 1
        or any(plan.get(k) != v for k, v in source.items())
    ):
        raise IntegrityError("participant plan differs from the release or roster")
    try:
        receipt = c.ledger.request_receipt(
            plan["request_id"],
            run_id=c.rid,
            project_id=c.pid,
            expected_revision=plan["expected_revision"],
            inputs=plan,
            actor="human",
            reason=_AUTHORIZATION,
        )
    except (ConflictError, KeyError) as exc:
        raise IntegrityError("participant plan differs from the authorization") from exc
    if receipt != {"run_id": c.rid, "revision": plan["expected_revision"] + 1}:
        raise IntegrityError("missing participant authorization")
    if (
        c.db.execute(
            "SELECT COUNT(*) FROM assignments WHERE iteration=?", (c.iid,)
        ).fetchone()[0]
        != 1
    ):
        raise IntegrityError("expected exactly one development assignment")
    pilot.check_assignment(c, c.iid, assignment, tested["commit"])
    return plan, assignment, tested


def pending(c):
    """Only a journaled attempt without a result needs recovery."""
    return bool(
        c.read("inference_dispatch", c.iid)
        and c.db.execute(
            """SELECT 1 FROM sessions s JOIN assignments a ON a.id=s.assignment
           WHERE a.iteration=? AND s.result IS NULL""",
            (c.iid,),
        ).fetchone()
    )


def recover(c):
    """Retain interrupted evidence and unresolved reservations without model access."""
    if not pending(c):
        return
    plan, assignment, tested = _approved(c)
    limits = type(c.config.limits).model_validate(plan["limits"])
    pilot.collect_attempts(
        c,
        c.iid,
        [assignment],
        tested,
        workspace_study.folder(c) / "reports",
        "iteration",
        lambda: release.verify(c),
        worker=None,
        session_config=c.config.model_copy(
            update={"agent_adapter": "sdk", "limits": limits}
        ),
    )


def _audit_costs(c, plan, job, packets):
    """Account for every call, including rejected or indeterminate provider responses."""
    limits = plan["limits"]
    cap = budgets.usd_to_microdollars(limits["cost_limit_usd"])
    rates = plan["input_rate"], plan["output_rate"]
    estimate = budgets.estimate_model_cost(
        plan["max_input"], limits["max_output_tokens_per_call"], *rates
    )
    charges = c.db.execute(
        """SELECT ch.*,d.body FROM charges ch JOIN jobs j ON j.id=ch.job
           LEFT JOIN documents d ON d.run=j.run AND d.kind='model_usage'
             AND d.logical_key=ch.id AND d.iteration=j.iteration
           WHERE j.run=? ORDER BY ch.rowid""",
        (c.rid,),
    ).fetchall()
    stages = []
    spent = reserved = 0
    for charge in charges:
        if (
            charge["job"] != job
            or charge["reserved"] != estimate
            or spent + reserved + estimate > cap
        ):
            raise IntegrityError("participant charge differs from reservation")
        if charge["status"] != "settled":
            if (
                packets is not None
                or charge["status"] not in ("released", "unknown")
                or charge["body"]
                or charge["actual"] is not None
            ):
                raise IntegrityError("inconsistent unsettled participant charge")
            if charge["status"] == "unknown":
                reserved += charge["reserved"]
            continue
        usage = json.loads(charge["body"] or "{}")
        if (
            usage.get("job") != job
            or usage.get("role") != "participant"
            or usage.get("model") != plan["model"]
            or not charge["provider_ref"]
            or usage.get("response_id") != charge["provider_ref"]
            or usage.get("actual_microdollars") != charge["actual"]
            or usage["input_tokens"] > plan["max_input"]
            or usage["output_tokens"] > limits["max_output_tokens_per_call"]
            or charge["actual"]
            != budgets.estimate_model_cost(
                usage["input_tokens"], usage["output_tokens"], *rates
            )
        ):
            raise IntegrityError("participant charge differs from model usage")
        spent += charge["actual"]
        stages.append(usage["stage"])
    if (spent, reserved) != (
        c.run["spent"],
        c.run["reserved"],
    ) or spent + reserved > cap:
        raise IntegrityError("participant charges disagree with the session budget")
    if packets is not None and stages != [p["text"]["stage"] for p in packets]:
        raise IntegrityError("usage stages differ from participant packets")
    return len(charges)


def audit(c):
    """Replay the journal, disclosure log and receipt without provider access."""
    plan, assignment, tested = _approved(c)
    records = workspace_study.evidence(c, [assignment], tested)[assignment.id]
    jobs = c.db.execute(
        "SELECT * FROM jobs WHERE run=? AND owner='participant'", (c.rid,)
    ).fetchall()
    if len(jobs) != len(records) or len(records) > 1:
        raise IntegrityError("expected one journaled participant attempt")
    summary = {
        "run_id": c.rid,
        "build": tested["commit"],
        "provider": plan["provider"],
        "model": plan["model"],
        "spent_microdollars": c.run["spent"],
        "reserved_microdollars": c.run["reserved"],
    }
    if not records:
        # A stop between authorization and issuing the job still consumes the approval.
        return {
            **summary,
            "session": None,
            "outcome": "not_dispatched",
            "counted": False,
            "actions": 0,
            "calls": _audit_costs(c, plan, None, None),
        }
    sealed = records[0]
    raw = sealed["receipt"]
    binding = research.session_binding(
        assignment,
        run=c.rid,
        iteration=c.iid,
        build_ref=tested["commit"],
        build_digest=tested["build_digest"],
        attempt=1,
        session=raw["binding"]["session"],
        kind="iteration",
        adapter="sdk",
    )
    out = workspace_study.folder(c) / "reports"
    attempt, _ = research.validate_attempt(assignment, sealed, binding, out, c.config)
    job = jobs[0]
    intent = c.ledger.latest_document(c.rid, "attempt_intent", binding.session)
    result = c.ledger.latest_document(c.rid, "attempt", assignment.id)
    completed = (
        job["status"] == "completed"
        and result
        and job["output_doc"] == result["id"]
        and c.db.execute(
            """SELECT 1 FROM job_replies
               WHERE job=? AND attempt=1 AND owner='participant' AND accepted=1
                 AND output_doc=? AND json_extract(receipt, '$.session')=?
                 AND json_extract(receipt, '$.outcome')=?""",
            (job["id"], result["id"], binding.session, raw["outcome"]),
        ).fetchone()
    )
    if (
        not intent
        or not result
        or result["rev"] != 1
        or json.loads(result["body"]) != sealed
        or job["input_doc"] != intent["id"]
        or job["attempt"] != 1
        or job["iteration"] != c.iid
        or json.loads(intent["body"])
        != {"binding": binding.model_dump(mode="json"), "job": job["id"]}
        or not (
            completed
            or (job["status"] == "cancelled" and raw["outcome"] == "interrupted")
        )
    ):
        raise IntegrityError("participant work order differs from the receipt")
    packets = None
    if attempt.counted:
        directory = research.attempt_directory(out, binding)
        packets = research._artifact_json(
            research._evidence_file(
                directory, raw["artifact_paths"]["participant_inputs"]
            )
        )
    return {
        **summary,
        "session": binding.session,
        "outcome": raw["outcome"],
        "counted": attempt.counted,
        "actions": raw["actions"],
        "calls": _audit_costs(c, plan, job["id"], packets),
    }


def collect(
    c,
    provider: inference.InferenceProvider,
    settings: participant.ModelSettings,
    *,
    cap_usd: float,
):
    """Consume a fresh checkpoint exactly once. Never backfill the panel with scripts."""
    if (
        c.run["status"] != "RUNNING"
        or c.stop_requested()
        or c.read("inference_dispatch", c.iid)
        or c.db.execute(
            "SELECT 1 FROM assignments a JOIN iterations i ON i.id=a.iteration WHERE i.run=?",
            (c.rid,),
        ).fetchone()
        or c.db.execute(
            "SELECT 1 FROM charges ch JOIN jobs j ON j.id=ch.job WHERE j.run=?",
            (c.rid,),
        ).fetchone()
    ):
        raise ConflictError("expected a fresh sandboxed supervised Penny release")
    assignment, tested, source = _source(c)
    release.verify(c)
    if source["prompt_digest"] != agents.revisions(version=3)["participant"] or (
        isinstance(provider, inference.SDK) and provider.version != 3
    ):
        raise IntegrityError("participant prompt changed after release")
    if (
        not settings.model
        or not settings.model.strip()
        or type(settings.max_input) is not int
        or settings.max_input <= 0
        or not all(
            rate is not None and budgets.usd_to_microdollars(rate) > 0
            for rate in (settings.input_rate, settings.output_rate)
        )
    ):
        raise budgets.RatesUnavailable(
            "expected a model, input ceiling and positive rates"
        )
    if not 0 < budgets.usd_to_microdollars(cap_usd) < 2**63:
        raise ValueError("expected a positive, bounded session cap")
    limits = c.config.limits
    if limits.cost_limit_usd is not None and cap_usd > limits.cost_limit_usd:
        raise ConflictError("participant cap exceeds the project limit")
    limits = type(limits).model_validate(
        limits.model_dump()
        | {
            "session_retries": 0,
            "transient_retries": 0,
            "parallel_sessions": 1,
            "cost_limit_usd": cap_usd,
        }
    )
    cfg = c.config.model_copy(update={"agent_adapter": "sdk", "limits": limits})
    plan = asdict(settings) | {
        **source,
        "request_id": new_id(),
        "expected_revision": c.run["revision"],
        "provider": type(provider).__name__,
        "limits": limits.model_dump(),
        "temperature": 0,
    }

    def start(db, run):
        c.put("inference_dispatch", c.iid, plan)
        pilot.assign(c, [assignment], tested["commit"])
        return {}

    c.checkpoint(
        _AUTHORIZATION,
        start,
        inputs=plan,
        request_id=plan["request_id"],
        expected=plan["expected_revision"],
    )
    root, rid, project, token = c.root, c.rid, c.pid, c.token
    production = c.ledger.artifacts.resolve(tested["bundle_path"]).parent
    info = c.read("candidate", c.iid)["info"]

    def verify():
        workspace_build.verify_candidate(root, production, info)

    def worker(a, binding, staging, job_id):
        with Ledger(root) as ledger:
            calls = participant.Calls(
                ledger,
                rid,
                job_id,
                limits,
                "TESTING",
                token,
                project,
                time.monotonic() + limits.session_minutes * 60,
                provider=provider,
                settings=settings,
            )
            try:
                raw = workspace_session.run(
                    a, binding, production, staging, limits=limits, calls=calls
                )
                if raw["outcome"] in models.VALID_OUTCOMES:
                    workspace_session.verify_inputs(a, raw, staging)
                return raw
            except (budgets.BudgetExhausted, budgets.RatesUnavailable):
                raise
            except (RuntimeError, ValueError, OSError):
                # The dispatch journal must never contain provider exception bodies.
                raise participant.CaptureError(
                    "participant session interrupted"
                ) from None

    pilot.collect_attempts(
        c,
        c.iid,
        [assignment],
        tested,
        workspace_study.folder(c) / "reports",
        "iteration",
        verify,
        worker,
        session_config=cfg,
    )
    release.verify(c)
    return audit(c)
