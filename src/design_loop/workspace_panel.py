"""Explicitly funded, restartable Penny panels. No credentials in durable state."""

import json
import os
import re
import time
from dataclasses import asdict, dataclass
from hashlib import sha256

from . import budgets, evaluation, models, pilot, research, workspace_study
from .adapters import (
    agents,
    fireworks_auth,
    inference,
    participant,
    workspace_build,
    workspace_session,
)
from .storage import ConflictError, IntegrityError, Ledger, json_data

APPROVAL = "I reviewed the Penny references and QA and authorize one paid panel"
REASON = "authorize Penny model panel"
_KEY = "DESIGN_LOOP_PANEL_FIREWORKS_KEY"


@dataclass(frozen=True, repr=False)
class _Runtime:
    provider: inference.InferenceProvider
    settings: participant.ModelSettings
    request_digest: str
    token: str


def _digest(value):
    return sha256(json_data(value).encode()).hexdigest()


def _key(c, validation, iid=None):
    return f"{iid or c.iid}:{'validation' if validation else 'iteration'}"


def active(c):
    return workspace_study.modeled(c)


def can_fund(c):
    """A later release needs room for at least one full-context reservation."""
    first = c.db.execute(
        "SELECT body FROM documents WHERE run=? AND kind='panel_dispatch' ORDER BY rowid LIMIT 1",
        (c.rid,),
    ).fetchone()
    if not first:
        return False
    plan = json.loads(first["body"])
    return (
        not c.run["reserved"]
        and c.run["spent"] + _estimate(plan) <= plan["run_cap_microdollars"]
    )


def _cap(raw):
    if not isinstance(raw, str) or not re.fullmatch(
        r"[0-9]{1,13}(?:\.[0-9]{1,6})?", raw
    ):
        raise ValueError("expected USD cap with at most six decimal places")
    value = budgets.usd_to_microdollars(raw)
    if not 0 < value < 2**63:
        raise ValueError("expected a positive bounded USD cap")
    return value


def _check_request(c, data):
    if set(data) != {
        "approve",
        "expected_revision",
        "request_id",
        "model",
        "input_rate",
        "output_rate",
        "panel_cap_usd",
        "run_cap_usd",
    }:
        raise ValueError("expected an explicit panel authorization")
    if (
        data["approve"] != APPROVAL
        or type(data["expected_revision"]) is not int
        or data["expected_revision"] != c.run["revision"]
        or not data["request_id"].strip()
        or c.run["status"] != "RUNNING"
        or c.run["phase"] not in {"TESTING", "VALIDATING"}
        or c.run["mode"] != "supervised"
        or c.config.mode != "supervised"
        or c.config.agent_adapter != "scripted"
        or not c.sandboxed
        or c.stop_requested()
        or c.run["reserved"]
    ):
        raise ConflictError(
            "expected explicit approval at a sandboxed supervised Penny checkpoint with no outstanding charges"
        )
    model = inference.validate_model(data["model"])
    for name in ("input_rate", "output_rate"):
        rate = data[name]
        if (
            not isinstance(rate, str)
            or not re.fullmatch(r"[0-9]{1,13}(?:\.[0-9]{1,18})?", rate)
            or not budgets.usd_to_microdollars(rate)
        ):
            raise ValueError("expected positive input and output prices")
    run_cap, panel_cap = _cap(data["run_cap_usd"]), _cap(data["panel_cap_usd"])
    project_cap = c.config.limits.cost_limit_usd
    if (
        panel_cap > run_cap
        or project_cap is not None
        and run_cap > budgets.usd_to_microdollars(project_cap)
    ):
        raise ConflictError("authorization exceeds the enclosing budget")
    validation = c.run["phase"] == "VALIDATING"
    if not active(c) and (
        validation
        or c.db.execute(
            """SELECT 1 FROM assignments a JOIN iterations i ON i.id=a.iteration WHERE i.run=?""",
            (c.rid,),
        ).fetchone()
        or c.run["spent"]
        or c.read("inference_dispatch", c.iid)
    ):
        raise ConflictError(
            "model panels cannot replace scripted or single-participant work"
        )
    if validation and c.read("validation", c.iid):
        raise ConflictError("the holdout was already consumed")
    current = summary(c, validation=validation)
    if current and not current["can_dispatch"]:
        raise ConflictError(
            "no eligible model work remains, resume offline to reconcile"
        )
    return model


def authorize(c, data, *, provider=None, settings=None):
    """Obtain one ephemeral capability. The optional pair is for network-free tests."""
    model = _check_request(c, data)
    if provider is None and settings is None:
        token = os.getenv(_KEY)
        if not token or os.getenv("GITHUB_ACTIONS") == "true":
            raise ConflictError(
                f"local panel dispatch requires {_KEY} on the trusted controller"
            )
        provider = inference.Fireworks(token, retry_throttles=True)
        context = fireworks_auth.verify_model(
            token, model, data["input_rate"], data["output_rate"]
        )
        settings = participant.ModelSettings(
            model, context, data["input_rate"], data["output_rate"]
        )
    elif (
        not provider
        or not settings
        or isinstance(provider, (inference.Fireworks, inference.SDK))
    ):
        raise ConflictError("live dispatch requires catalog verification")
    if (
        type(settings.max_input) is not int
        or not 0 < settings.max_input < 2**63
        or any(
            getattr(settings, k) != data[k]
            for k in ("model", "input_rate", "output_rate")
        )
    ):
        raise ConflictError("model settings do not match the approved request")
    return _Runtime(provider, settings, _digest(data), c.token)


def _protocol(c, runtime):
    limits = c.config.limits
    prompt = c.read("prompts", "initial")["participant"]
    if prompt != agents.revisions(version=3)["participant"] or (
        isinstance(runtime.provider, inference.Fireworks)
        and runtime.provider.prompt_digest != prompt
    ):
        raise IntegrityError("participant prompt changed since study lock")
    # Run one worker at a time so an ambiguous charge fences all later work.
    return {
        **asdict(runtime.settings),
        "provider": type(runtime.provider).__name__,
        "temperature": 0,
        "prompt_digest": prompt,
        "limits": limits.model_dump()
        | {
            "parallel_sessions": 1,
            "session_retries": min(2, limits.session_retries),
            "transient_retries": min(2, limits.transient_retries),
        },
    }


def _source(c, head, validation):
    def doc(kind, key):
        row = c.ledger.latest_document(c.rid, kind, key)
        if not row:
            raise IntegrityError(f"missing panel input {kind}")
        return row

    dispatch = doc("validation_dispatch" if validation else "study_dispatch", head)
    bound = json.loads(dispatch["body"])
    iid = bound["iteration"] if validation else head
    number = c.db.execute(
        "SELECT number FROM iterations WHERE run=? AND id=?", (c.rid, iid)
    ).fetchone()[0]
    study = doc("study", "initial")
    config = doc("config", "initial")
    prompts = doc("prompts", "initial")
    locked = doc("study_plan", str(number))
    rules = json.loads(locked["body"])
    if (
        any(d["rev"] != 1 for d in (study, config, prompts, locked))
        or rules["rubric_ref"] != study["id"]
        or rules["config_ref"] != config["id"]
        or json.loads(config["body"]) != c.config.model_dump(mode="json")
        or json.loads(study["body"]) != c.study.model_dump(mode="json")
    ):
        raise IntegrityError(
            "participant study or configuration changed after roster lock"
        )
    roster = doc("roster", "holdout" if validation else str(number))
    panel = [
        evaluation.Assignment.model_validate(item)
        for item in json.loads(roster["body"])
    ]
    tested = doc("release", iid)
    release = json.loads(tested["body"])
    if (
        dispatch["rev"] != 1
        or roster["rev"] != 1
        or (validation and bound["roster_ref"] != roster["id"])
        or bound["release_ref"] != tested["id"]
        or any(bound[k] != release[k] for k in ("commit", "build_digest"))
        or bound["assignments"] != [a.id for a in panel]
        or any((a.cohort == "holdout") != validation for a in panel)
    ):
        raise IntegrityError("panel differs from the locked release and roster")
    if not validation:
        if panel != research.make_panel(
            c.brief, c.study, c.config, iteration=number, run_key=c.rid
        ):
            raise IntegrityError(
                "development profiles differ from the locked Penny study"
            )
        research.check_development_panel(c, panel)
    for a in panel:
        pilot.check_assignment(c, iid, a, release["commit"])
    return (
        panel,
        release,
        {
            "iteration": iid,
            "head": head,
            "kind": "validation" if validation else "iteration",
            "dispatch_ref": dispatch["id"],
            "study_digest": _digest(c.study.model_dump(mode="json")),
            "config_digest": _digest(c.config.model_dump(mode="json")),
            "study_plan_digest": _digest(rules),
            "roster_digest": _digest(panel),
            "roster_ref": roster["id"],
            "release_ref": tested["id"],
            "candidate_ref": doc("candidate", iid)["id"],
            "approval_ref": doc("approval", iid)["id"],
            "selection_ref": bound.get("selection_ref"),
            "commit": release["commit"],
            "build_digest": release["build_digest"],
            "assignments": bound["assignments"],
        },
    )


def _estimate(plan):
    return budgets.estimate_model_cost(
        plan["max_input"],
        plan["limits"]["max_output_tokens_per_call"],
        plan["input_rate"],
        plan["output_rate"],
    )


def _ceiling(plan):
    return min(
        plan["run_cap_microdollars"],
        plan["opening_spent"] + plan["panel_cap_microdollars"],
    )


def begin(c, data, runtime):
    """Called inside the human command checkpoint. Bind the request and all pins atomically."""
    from . import workspace_validation

    _check_request(c, data)
    if runtime.request_digest != _digest(data) or runtime.token != c.token:
        raise ConflictError("stale authorization")
    validation = c.run["phase"] == "VALIDATING"
    key = _key(c, validation)
    old = c.read("panel_dispatch", key)
    if old:
        audit(c, validation)
    elif validation:
        workspace_validation.begin(c, model=True)
    else:
        workspace_study.begin(c, False, model=True)
    _, _, source = _source(c, c.iid, validation)
    protocol = _protocol(c, runtime)
    plan = {
        **protocol,
        **source,
        "protocol_digest": _digest(protocol),
        "opening_spent": old["opening_spent"] if old else c.run["spent"],
        "run_cap_microdollars": _cap(data["run_cap_usd"]),
        "panel_cap_microdollars": _cap(data["panel_cap_usd"]),
        "request": data,
    }
    if old and plan != old | {"request": data}:
        raise ConflictError("cannot change a consumed panel authorization")
    first = c.db.execute(
        "SELECT body FROM documents WHERE run=? AND kind='panel_dispatch' ORDER BY rowid LIMIT 1",
        (c.rid,),
    ).fetchone()
    if first and any(
        json.loads(first["body"])[k] != plan[k]
        for k in ("protocol_digest", "run_cap_microdollars")
    ):
        raise ConflictError(
            "the participant protocol and run cap are locked across panels"
        )
    if c.run["spent"] + _estimate(plan) > _ceiling(plan):
        raise budgets.BudgetExhausted(
            "panel budget cannot reserve one full-context call"
        )
    c.put("panel_dispatch", key, plan, "human", iid=source["iteration"])
    return {"authorization": _digest(plan)}


def _sessions(c, plan):
    return c.db.execute(
        """SELECT s.*,a.id AS aid,j.id AS job,j.status,j.attempt AS lease_attempt,
        j.iteration,j.output_doc,d.body AS intent,d.rev AS intent_rev,
        r.rev AS result_rev,r.logical_key AS result_key,
        p.receipt AS accepted,p.output_doc AS reply_doc
        FROM assignments a LEFT JOIN sessions s ON s.assignment=a.id
        LEFT JOIN documents d ON d.logical_key=s.id AND d.kind='attempt_intent' AND d.run=? AND d.iteration=a.iteration
        LEFT JOIN jobs j ON j.input_doc=d.id AND j.run=d.run AND j.owner='participant'
        LEFT JOIN documents r ON r.id=s.result AND r.kind='attempt' AND r.run=d.run AND r.iteration=a.iteration
        LEFT JOIN job_replies p ON p.job=j.id AND p.owner='participant' AND p.attempt=1 AND p.accepted=1
        WHERE a.iteration=? AND (a.cohort='holdout')=?
        ORDER BY a.rowid,s.attempt""",
        (c.rid, plan["iteration"], plan["kind"] == "validation"),
    ).fetchall()


def _charges(c):
    return c.db.execute(
        """SELECT ch.*,d.body AS intent,d.rev AS intent_rev,u.body AS usage,u.rev AS usage_rev,
               n.body AS unsent,n.rev AS unsent_rev
        FROM charges ch JOIN jobs j ON j.id=ch.job
        LEFT JOIN documents d ON d.run=j.run AND d.iteration=j.iteration AND d.logical_key=ch.id AND d.kind='model_dispatch'
        LEFT JOIN documents u ON u.run=j.run AND u.iteration=j.iteration AND u.logical_key=ch.id AND u.kind='model_usage'
        LEFT JOIN documents n ON n.run=j.run AND n.iteration=j.iteration AND n.logical_key=ch.id AND n.kind='model_unsent'
        WHERE j.run=? ORDER BY ch.rowid""",
        (c.rid,),
    ).fetchall()


def summary(c, validation=False, *, iid=None):
    plan = c.read("panel_dispatch", _key(c, validation, iid))
    if not plan:
        return None
    sessions = _sessions(c, plan)
    jobs = {s["job"] for s in sessions}
    charges = [ch for ch in _charges(c) if ch["job"] in jobs]
    spent = sum(ch["actual"] or 0 for ch in charges)
    reserved = sum(
        ch["reserved"] for ch in charges if ch["status"] in {"reserved", "unknown"}
    )
    interrupted = sum(bool(s["id"] and not s["result"]) for s in sessions)
    sent = [ch for ch in charges if ch["unsent"] is None]
    charged = {ch["job"] for ch in sent}
    latest = {s["aid"]: s for s in sessions}
    pending = sum(
        row["id"] is None
        or (
            row["outcome"] in {"interrupted", "infrastructure"}
            and row["attempt"] <= plan["limits"]["session_retries"]
            and row["job"] not in charged
        )
        for row in latest.values()
    )
    blocked = (
        reserved
        or (
            charges
            and not charges[-1]["unsent"]
            and charges[-1]["status"] == "released"
        )
        or plan["opening_spent"] + spent + _estimate(plan) > _ceiling(plan)
    )
    return {
        **{
            k: plan[k]
            for k in (
                "provider",
                "model",
                "input_rate",
                "output_rate",
                "max_input",
                "prompt_digest",
                "protocol_digest",
                "run_cap_microdollars",
                "panel_cap_microdollars",
            )
        },
        "spent_microdollars": spent,
        "reserved_microdollars": reserved,
        "calls": len(sent),
        **({"unsent": len(charges) - len(sent)} if len(charges) != len(sent) else {}),
        **{
            key: sum(ch["status"] == key for ch in charges)
            for key in ("settled", "released", "unknown")
        },
        "interrupted": interrupted,
        "pending": pending,
        "can_dispatch": bool(pending and not interrupted and not blocked),
    }


def _approvals(c):
    """Check every revision, including fresh grants to resume an existing panel."""
    plans = {}
    seen = set()
    protocol = cap = None
    for doc in c.db.execute(
        "SELECT * FROM documents WHERE run=? AND kind='panel_dispatch' ORDER BY rowid",
        (c.rid,),
    ):
        plan = json.loads(doc["body"])
        request = plan["request"]
        key = doc["logical_key"]
        old = plans.get(key)
        protocol = protocol or plan["protocol_digest"]
        cap = cap or plan["run_cap_microdollars"]
        try:
            receipt = c.ledger.request_receipt(
                request["request_id"],
                run_id=c.rid,
                project_id=c.pid,
                expected_revision=request["expected_revision"],
                inputs=request,
                actor="human",
                reason=REASON,
            )
        except ConflictError as exc:
            raise IntegrityError("panel request differs from authorization") from exc
        if (
            receipt
            != {
                "run_id": c.rid,
                "revision": request["expected_revision"] + 1,
                "authorization": _digest(plan),
            }
            or request["request_id"] in seen
            or doc["author"] != "human"
            or doc["iteration"] != plan["iteration"]
            or key != _key(c, plan["kind"] == "validation", plan["head"])
            or request["approve"] != APPROVAL
            or plan["prompt_digest"] != c.read("prompts", "initial")["participant"]
            or plan["run_cap_microdollars"] != cap
            or plan["protocol_digest"] != protocol
            or (old and old[1] | {"request": request} != plan)
        ):
            raise IntegrityError("unauthorized change to panel or budget")
        seen.add(request["request_id"])
        plans[key] = (doc["id"], plan)
    return plans


def _costs(c, plans):
    """Replay all reservations in ledger order, separately for each approved panel."""
    jobs = {}
    assigned = set()
    for key, (_, plan) in plans.items():
        for row in _sessions(c, plan):
            assigned.add(row["aid"])
            if row["id"]:
                if not row["job"] or row["job"] in jobs:
                    raise IntegrityError("unbound participant job")
                jobs[row["job"]] = key
    if assigned != {
        row[0]
        for row in c.db.execute(
            "SELECT a.id FROM assignments a JOIN iterations i ON i.id=a.iteration WHERE i.run=?",
            (c.rid,),
        )
    } or set(jobs) != {
        row[0]
        for row in c.db.execute(
            "SELECT id FROM jobs WHERE run=? AND owner='participant'", (c.rid,)
        )
    }:
        raise IntegrityError("participant work outside the approved panels")
    grants = {
        row["id"]: row["logical_key"]
        for row in c.db.execute(
            "SELECT id,logical_key FROM documents WHERE run=? AND kind='panel_dispatch'",
            (c.rid,),
        )
    }
    spent = reserved = 0
    calls = {job: [] for job in jobs}
    totals = dict.fromkeys(plans, 0)
    rows = _charges(c)
    rejections = {
        row["logical_key"]: json.loads(row["body"])
        for row in c.db.execute(
            "SELECT logical_key,body FROM documents WHERE run=? AND kind='model_rejection'",
            (c.rid,),
        )
    }
    for ch in rows:
        key = jobs.get(ch["job"])
        if not key or ch["intent_rev"] != 1:
            raise IntegrityError("unbound panel charge")
        plan = plans[key][1]
        intent = json.loads(ch["intent"])
        estimate = _estimate(plan)
        history = calls[ch["job"]]
        retry = intent["retry"]
        if history and history[-1]["unsent"]:
            raise IntegrityError("model dispatched after a stopped request")
        if history and history[-1]["status"] == "released":
            previous = json.loads(history[-1]["intent"])
            if previous | {"retry": previous["retry"] + 1} != intent:
                raise IntegrityError("panel retry changed the pending request")
        elif retry:
            raise IntegrityError("panel retry without a verified rejection")
        unsent = ch["unsent"] is not None
        if unsent and (
            ch["unsent_rev"] != 1
            or json.loads(ch["unsent"]) != {"job": ch["job"]}
            or ch["id"] in rejections
        ):
            raise IntegrityError("invalid unsent reservation")
        if (
            grants.get(intent["panel_ref"]) != key
            or intent["job"] != ch["job"]
            or ch["reserved"] != estimate
            or (ch["status"] == "released") != (unsent or ch["id"] in rejections)
            or ch["id"] in rejections
            and rejections[ch["id"]] != {"job": ch["job"], "status": 429}
            or reserved
            or spent + estimate > _ceiling(plan)
            or spent != plan["opening_spent"] + totals[key]
            or not 0 <= retry <= plan["limits"]["transient_retries"]
        ):
            raise IntegrityError("panel charge differs from approved reservation")
        history.append(ch)
        if ch["status"] != "settled":
            if (
                ch["usage"]
                or ch["actual"] is not None
                or ch["provider_ref"] is not None
                or ch["status"] not in ("unknown", "released")
            ):
                raise IntegrityError("unreconciled panel charge")
            if ch["status"] == "unknown":
                reserved += estimate
            continue
        usage = json.loads(ch["usage"] or "{}")
        if (
            ch["usage_rev"] != 1
            or usage.get("job") != ch["job"]
            or usage.get("role") != "participant"
            or usage.get("model") != plan["model"]
            or usage.get("stage") != intent["stage"]
            or not ch["provider_ref"]
            or usage.get("response_id") != ch["provider_ref"]
            or usage.get("actual_microdollars") != ch["actual"]
            or not 0 < usage["input_tokens"] <= plan["max_input"]
            or not 0
            < usage["output_tokens"]
            <= plan["limits"]["max_output_tokens_per_call"]
            or budgets.estimate_model_cost(
                usage["input_tokens"],
                usage["output_tokens"],
                plan["input_rate"],
                plan["output_rate"],
            )
            != ch["actual"]
        ):
            raise IntegrityError("panel charge differs from usage")
        spent += ch["actual"]
        totals[key] += ch["actual"]
    previous = 0
    for key, (_, plan) in plans.items():
        if previous != plan["opening_spent"]:
            raise IntegrityError("panel opening balance changed")
        previous += totals[key]
    if (spent, reserved) != (c.run["spent"], c.run["reserved"]) or len(
        rows
    ) != c.db.execute(
        "SELECT count(*) FROM documents WHERE kind='model_dispatch' AND run=?", (c.rid,)
    ).fetchone()[0]:
        raise IntegrityError("run totals differ from participant charges")
    return calls


def audit(c, validation=False, *, iid=None):
    """Verify a development or validation panel offline, even after later rounds."""
    head = iid or c.iid
    plans = _approvals(c)
    record = plans.get(_key(c, validation, head))
    if not record:
        raise IntegrityError("missing authorization for model panel")
    plan = record[1]
    panel, tested, expected = _source(c, head, validation)
    if any(plan[k] != v for k, v in expected.items()):
        raise IntegrityError("panel authorization no longer binds the selected release")
    calls = _costs(c, plans)
    receipts = workspace_study.evidence(
        c, panel, tested, validation=plan["iteration"] if validation else None, iid=head
    )
    root = (
        workspace_study.validation_folder(c, plan["iteration"])
        if validation
        else workspace_study.folder(c, head)
    )
    assignments = {a.id: a for a in panel}
    sessions = _sessions(c, plan)
    if set(assignments) != {row["aid"] for row in sessions}:
        raise IntegrityError("panel assignment set differs from approval")
    finished = set()
    for row in sessions:
        if not row["id"]:
            continue
        a = assignments[row["aid"]]
        binding = research.session_binding(
            a,
            run=c.rid,
            iteration=plan["iteration"],
            build_ref=plan["commit"],
            build_digest=plan["build_digest"],
            attempt=row["attempt"],
            session=row["id"],
            kind=plan["kind"],
            adapter="sdk",
        )
        completed = (
            row["status"] == "completed"
            and row["result"] == row["output_doc"] == row["reply_doc"]
            and json.loads(row["accepted"] or "{}")
            == {"session": row["id"], "outcome": row["outcome"]}
        )
        interrupted = (
            row["status"] == "cancelled"
            and row["outcome"] == "interrupted"
            and not row["accepted"]
        )
        if (
            a.id in finished
            or row["attempt"] > 1 + plan["limits"]["session_retries"]
            or row["lease_attempt"] != 1
            or row["intent_rev"] != 1
            or row["result_rev"] != row["attempt"]
            or row["result_key"] != a.id
            or row["iteration"] != plan["iteration"]
            or json.loads(row["intent"])
            != {"job": row["job"], "binding": binding.model_dump(mode="json")}
            or not (completed or interrupted)
        ):
            raise IntegrityError("panel work order differs from the session journal")
        history = calls[row["job"]]
        if any(not ch["unsent"] for ch in history) or row["outcome"] not in {
            "infrastructure",
            "interrupted",
        }:
            finished.add(a.id)
        sealed = receipts[a.id][row["attempt"] - 1]
        attempt, _ = research.validate_attempt(
            a, sealed, binding, root / "reports", c.config
        )
        if attempt.counted:
            directory = research.attempt_directory(root / "reports", binding)
            packets = research._artifact_json(
                research._evidence_file(
                    directory, sealed["receipt"]["artifact_paths"]["participant_inputs"]
                )
            )
            actual = [
                json.loads(ch["intent"])["packet_digest"]
                for ch in history
                if ch["status"] == "settled"
            ]
            if (
                not history
                or history[-1]["status"] != "settled"
                or actual
                != [
                    _digest(
                        {"text": p["text"], "viewport_sha256": p["viewport_sha256"]}
                    )
                    for p in packets
                ]
            ):
                raise IntegrityError(
                    "panel charges do not match the participant input log"
                )
    return summary(c, validation, iid=head)


def collect(c, runtime, iid, panel, tested, info, output, kind):
    """Recover sealed work offline. Dispatch only under this process's fresh approval."""
    validation = kind == "validation"
    key = _key(c, validation)
    plans = _approvals(c)
    if key not in plans:
        raise ConflictError("panel has not been approved")
    ref, plan = plans[key]
    phase = "VALIDATING" if validation else "TESTING"
    if (
        c.run["phase"] != phase
        or plan["iteration"] != iid
        or plan["kind"] != kind
        or plan["assignments"] != [a.id for a in panel]
        or plan["commit"] != tested["commit"]
        or plan["build_digest"] != tested["build_digest"]
    ):
        raise IntegrityError("panel collection does not match the authorized build")
    if runtime:
        if (
            runtime.token != c.token
            or runtime.request_digest != _digest(plan["request"])
            or c.run["revision"] != plan["request"]["expected_revision"] + 1
            or _digest(_protocol(c, runtime)) != plan["protocol_digest"]
        ):
            raise ConflictError("fresh matching panel authorization required")
        audit(c, validation)
    limits = type(c.config.limits).model_validate(plan["limits"])
    cfg = c.config.model_copy(update={"agent_adapter": "sdk", "limits": limits})
    production = c.ledger.artifacts.resolve(tested["bundle_path"]).parent
    root, rid, token, project = c.root, c.rid, c.token, c.pid

    def verify():
        workspace_build.verify_candidate(root, production, info)

    def worker(a, binding, staging, job_id):
        with Ledger(root) as ledger:
            calls = participant.Calls(
                ledger,
                rid,
                job_id,
                limits,
                phase,
                token,
                project,
                time.monotonic() + limits.session_minutes * 60,
                provider=runtime.provider,
                settings=runtime.settings,
                panel_ref=ref,
                cap_microdollars=_ceiling(plan),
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
            except (RuntimeError, ValueError, OSError, TypeError, KeyError):
                raise participant.CaptureError("panel session interrupted") from None

    def permit(a, previous):
        # A fresh context may retry only if the provider was never invoked.
        if previous:
            job = c.read(
                "attempt_intent", previous[-1]["receipt"]["binding"]["session"]
            )["job"]
            if any(ch["job"] == job and not ch["unsent"] for ch in _charges(c)):
                return False
        if c.run["reserved"] or c.run["spent"] + _estimate(plan) > _ceiling(plan):
            return False
        last = c.db.execute(
            """SELECT ch.status,n.id AS unsent FROM charges ch JOIN documents d ON d.logical_key=ch.id
               LEFT JOIN documents n ON n.run=d.run AND n.kind='model_unsent' AND n.logical_key=ch.id
               WHERE d.run=? AND d.kind='model_dispatch' AND json_extract(d.body,'$.panel_ref')=?
               ORDER BY ch.rowid DESC LIMIT 1""",
            (rid, ref),
        ).fetchone()
        return not last or last["status"] != "released" or last["unsent"] is not None

    try:
        pilot.collect_attempts(
            c,
            iid,
            panel,
            tested,
            output,
            kind,
            verify,
            worker if runtime else None,
            session_config=cfg,
            permit_dispatch=permit,
        )
    except budgets.BudgetExhausted:
        # The current attempt has been checkpointed. Preserve all exclusions,
        # including untouched assignments, for incomplete-coverage review.
        if c.run["spent"] + _estimate(plan) <= _ceiling(plan):
            raise
    report = audit(c, validation)
    return bool(c.stop_requested()) or not report["can_dispatch"]
