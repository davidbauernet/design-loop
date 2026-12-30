"""A single supervised model session on a dedicated Penny release checkpoint."""

import json
import time
from dataclasses import asdict

from . import budgets, models, pilot, release, research, workspace_study
from .adapters import agents, inference, participant, workspace_build, workspace_session
from .storage import ConflictError, IntegrityError, Ledger


def audit(c):
    """Replay the journal, disclosure log and receipt without provider access."""
    plan = c.read("inference_dispatch", c.iid)
    tested = c.read("release", c.iid)
    assignment = workspace_study.roster(c)[0]
    if (
        not plan
        or plan["release_ref"] != c.doc("release")["id"]
        or plan["assignment"] != assignment.id
        or plan["prompt_digest"] != c.read("prompts", "initial")["participant"]
    ):
        raise IntegrityError("participant plan differs from the release or roster")
    records = workspace_study.evidence(c, [assignment], tested)[assignment.id]
    if len(records) != 1:
        raise IntegrityError("expected one journaled participant attempt")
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
    intent = c.read("attempt_intent", binding.session)
    if not intent or intent["binding"] != binding.model_dump(mode="json"):
        raise IntegrityError("participant work order differs from the receipt")
    charges = c.db.execute(
        """SELECT ch.status,ch.actual,ch.provider_ref,d.body FROM charges ch
           LEFT JOIN documents d ON d.run=? AND d.kind='model_usage' AND d.logical_key=ch.id
           WHERE ch.job=? ORDER BY ch.rowid""",
        (c.rid, intent["job"]),
    ).fetchall()
    if attempt.counted:
        directory = research.attempt_directory(out, binding)
        packets = research._artifact_json(
            research._evidence_file(
                directory, raw["artifact_paths"]["participant_inputs"]
            )
        )
        if len(packets) != len(charges):
            raise IntegrityError("usage count differs from participant input evidence")
        if (
            c.run["spent"] != sum(row["actual"] or 0 for row in charges)
            or c.run["reserved"]
            or c.run["spent"]
            > budgets.usd_to_microdollars(plan["limits"]["cost_limit_usd"])
        ):
            raise IntegrityError("participant charges disagree with the session budget")
        stages = []
        for charge in charges:
            usage = json.loads(charge["body"] or "{}")
            if (
                charge["status"] != "settled"
                or usage.get("job") != intent["job"]
                or usage["model"] != plan["model"]
                or usage["response_id"] != charge["provider_ref"]
                or usage["actual_microdollars"] != charge["actual"]
                or charge["actual"]
                != budgets.estimate_model_cost(
                    usage["input_tokens"],
                    usage["output_tokens"],
                    plan["input_rate"],
                    plan["output_rate"],
                )
            ):
                raise IntegrityError("participant charge differs from model usage")
            stages.append(usage["stage"])
        if stages != [p["text"]["stage"] for p in packets]:
            raise IntegrityError("usage stages differ from participant packets")
    return {
        "run_id": c.rid,
        "session": binding.session,
        "build": tested["commit"],
        "provider": plan["provider"],
        "model": plan["model"],
        "outcome": raw["outcome"],
        "counted": attempt.counted,
        "actions": raw["actions"],
        "calls": len(charges),
        "spent_microdollars": c.run["spent"],
        "reserved_microdollars": c.run["reserved"],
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
        c.run["phase"] != "TESTING"
        or c.run["status"] != "RUNNING"
        or c.read("study_dispatch", c.iid)
        or c.read("inference_dispatch", c.iid)
        or c.stop_requested()
        or not c.sandboxed
    ):
        raise ConflictError("expected a fresh sandboxed Penny release")
    release.verify(c)
    assignment = workspace_study.roster(c)[0]
    tested = c.read("release", c.iid)
    prompt = agents.revisions(version=3)["participant"]
    if c.read("prompts", "initial")["participant"] != prompt:
        raise IntegrityError("participant prompt changed after release")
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
        "assignment": assignment.id,
        "release_ref": c.doc("release")["id"],
        "provider": type(provider).__name__,
        "prompt_digest": prompt,
        "limits": limits.model_dump(),
        "temperature": 0,
    }

    def start(db, run):
        c.put("inference_dispatch", c.iid, plan)
        pilot.assign(c, [assignment], tested["commit"])
        return {}

    c.checkpoint("authorize one supervised participant", start, inputs=plan)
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
