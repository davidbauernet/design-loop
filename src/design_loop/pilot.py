"""Trusted offline pilot. All observations come from the built browser fixture."""

from __future__ import annotations

import json
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import budgets, models, research
from .adapters import build, paper
from .storage import new_id, utc_now


def interactions(design):
    rows = []

    def add(screen, key, dest, check, feedback, trigger="click"):
        rows.append(
            models.InteractionSpec(
                screen=screen,
                element=key,
                node=design["nodes"][f"{screen}.{key}"],
                trigger=trigger,
                preconditions=["signed-in"],
                action="navigate" if dest else "update",
                destination=dest,
                feedback=feedback,
                return_behavior="Back restores the previous view and focus",
                check=check,
            ).model_dump()
        )

    add("dashboard", "account", "account.overview", "account.entry", "Account overview")
    add(
        "account.overview",
        "profile.edit",
        "profile.personal",
        "profile.overview.entry",
        "Personal Information selected",
    )
    for name in ("personal", "professional", "preferences"):
        screen = "profile." + name
        add(screen, "profile.edit", screen, screen + ".entry", "Open current section")
        add(
            screen,
            "tab." + name,
            screen,
            screen + ".tab",
            "Select the named section, mark the tab current and focus the main content",
        )
        add(screen, "back", "account.overview", screen + ".back", "Restore focus")
    add(
        "profile.professional.editor",
        "title",
        None,
        "title.input",
        "Required field with validation",
        "input",
    )
    add(
        "title.required",
        "state",
        None,
        "title.required",
        "Keep focus and show the required field message",
        "invalid",
    )
    add(
        "profile.professional.editor",
        "save",
        None,
        "save.success",
        "Persist title and keep employer unchanged",
    )
    add(
        "save.success",
        "state",
        None,
        "save.success",
        "Announce Changes saved in the editor",
        "success",
    )
    add(
        "save.error",
        "state",
        None,
        "save.error",
        "Preserve edits and offer retry",
        "error",
    )
    add(
        "profile.loading",
        "state",
        None,
        "profile.loading",
        "Show loading feedback while requesting account details",
        "load",
    )
    add(
        "profile.loading",
        "retry",
        None,
        "profile.load.recovery",
        "Retry loading the account without losing context",
    )
    add(
        "profile.professional.editor",
        "keyboard",
        None,
        "profile.keyboard",
        "Operate and submit profile controls by keyboard",
        "key",
    )
    add(
        "profile.professional.editor",
        "history",
        "profile.personal.editor",
        "profile.navigation.history",
        "Restore the previous editor on browser Back",
        "back",
    )
    return rows


def fixture_path(folder, info):
    fixture = folder / "builds" / "account.json"
    if not fixture.exists():
        # Older pilot bundles kept this fixture in their prototype commit.
        fixture = build.TEMPLATE / "reference" / "account.json"
    if paper.digest(fixture.read_bytes()) != info["fixture_digest"]:
        raise ValueError("account fixture differs from the tested build")
    return str(fixture.resolve())


def gate(
    folder,
    build_info,
    design,
    edition,
    config,
    *,
    run_id,
    iteration_id,
    interaction_spec,
):
    dist = folder / "builds" / "dist"
    build.verify_candidate(
        folder / "builds", build_info, design=design, interaction_spec=interaction_spec
    )
    qa = folder / "qa"
    reference = folder / "builds" / "reference"
    if not reference.exists():
        reference = build.TEMPLATE / "reference" / f"v{edition}"
    if (
        not (reference / "manifest.json").is_file()
        or paper.digest(build.checksums(reference)) != build_info["reference_digest"]
    ):
        raise ValueError("design reference is missing or changed since build")
    if qa.exists():
        qa.rename(folder / ("qa-interrupted-" + new_id()))
    binding = {
        "run": run_id,
        "iteration": iteration_id,
        "build_ref": build_info["commit"],
        "build_digest": build_info["build_digest"],
        "design_snapshot": design["snapshot"],
        "reference_digest": build_info["reference_digest"],
        "qa_session": new_id(),
    }
    raw = build.worker(
        "qa",
        qa,
        dist,
        edition,
        fixture_file=fixture_path(folder, build_info),
        design_dir=str(reference),
        binding=binding,
        interaction_spec=interaction_spec,
        design_nodes=design["nodes"],
        **config.gates.model_dump(),
    )
    checks = raw["checks"]
    accessibility = [
        models.GateCheck.model_validate(check) for check in raw["accessibility_checks"]
    ]
    if (
        any(check.result != "pass" for check in accessibility)
        and "accessibility" not in raw["open_blockers"]
    ):
        raw["open_blockers"].append("accessibility")
    report = models.FidelityReport(
        build_ref=build_info["commit"],
        snapshot=design["snapshot"],
        checks=checks,
        open_blockers=raw["open_blockers"],
    )
    paper.save(qa / "result.json", raw)
    receipt = {
        "gates": report.model_dump(),
        "accessibility": raw["accessibility_checks"],
        "binding": binding,
        "reference_approval": raw.get("reference_approval"),
        "repair_routes": raw.get("repair_routes", []),
        "evidence": research.qa_evidence(
            qa, report, accessibility, list(config.devices)
        ),
    }
    research.validate_qa(
        qa,
        receipt,
        build_ref=build_info["commit"],
        build_digest=build_info["build_digest"],
        run_id=run_id,
        iteration_id=iteration_id,
        devices=list(config.devices),
    )
    return receipt


def collect(controller, iteration, folder, panel, edition, holdout=False):
    """Journal dispatch, fence aborted work, and count only verified evidence from that attempt."""
    c = controller
    limits = c.config.limits
    iid = iteration["id"]
    meta = c.read("build", iid)
    dist = folder / "builds" / "dist"
    build.verify_candidate(folder / "builds", meta)
    fixture = fixture_path(folder, meta)
    out = (folder / "validation" if holdout else folder) / "reports"
    kind = "validation" if holdout else "iteration"
    adapter = c.config.agent_adapter
    if adapter not in {"scripted", "sdk"}:
        raise ValueError(
            "no browser participant worker is configured for this agent adapter"
        )

    def verify_release():
        qa = c.read("qa", iid)
        if not qa or not models.FidelityReport.model_validate(qa["gates"]).passed:
            raise ValueError("participant dispatch requires a passing QA release")
        research.validate_qa(
            folder / "qa",
            qa,
            build_ref=meta["commit"],
            build_digest=meta["build_digest"],
            run_id=c.rid,
            iteration_id=iid,
            devices=list(c.config.devices),
        )

    def worker(a, binding, staging, job_id):
        packet = binding.model_dump(mode="json")
        if adapter == "sdk":
            from .adapters import participant

            return participant.observe(
                c, staging, dist, edition, a, fixture, packet, job_id=job_id
            )
        return build.worker(
            "session",
            staging,
            dist,
            edition,
            timeout=limits.session_minutes * 60 + 30,
            device=a.device,
            profile_id=binding.session,
            fixture_file=fixture,
            action_limit=limits.actions_per_task,
            time_limit_ms=limits.session_minutes * 60000,
            start_path=a.scenario.start_path,
            goal=a.scenario.goal,
            video=c.config.browser.record_video,
            trace=c.config.browser.trace,
            binding=packet,
            **research.scripted_inputs(a, edition),
        )

    return collect_attempts(c, iid, panel, meta, out, kind, verify_release, worker)


def check_assignment(c, iid, a, commit):
    """Match a journaled session to its exact locked persona, task, device and build."""
    assignment = c.db.execute(
        """SELECT a.*,p.body AS persona_body,s.body AS scenario_body FROM assignments a
           JOIN documents p ON a.persona=p.id AND p.logical_key=a.id AND p.kind='persona'
           JOIN documents s ON a.scenario=s.id AND s.logical_key=a.id AND s.kind='scenario'
           WHERE a.id=? AND p.run=? AND s.run=p.run
             AND p.iteration=a.iteration AND s.iteration=a.iteration""",
        (a.id, c.rid),
    ).fetchone()
    if assignment is None or (
        assignment["iteration"],
        assignment["build"],
        assignment["cohort"],
        assignment["device"],
    ) != (iid, commit, a.cohort, a.device):
        raise ValueError("browser dispatch does not match the locked assignment")
    if (
        models.Persona.model_validate_json(assignment["persona_body"]) != a.persona
        or models.Scenario.model_validate_json(assignment["scenario_body"])
        != a.scenario
    ):
        raise ValueError(
            "browser dispatch persona or scenario differs from the locked assignment"
        )


def collect_attempts(
    c,
    iid,
    panel,
    meta,
    out,
    kind,
    verify_release,
    worker,
    *,
    capture_interrupted=False,
    session_config=None,
    permit_dispatch=None,
):
    """Share the dispatch journal and evidence checks across trusted browser adapters."""
    cfg = session_config or c.config
    limits = cfg.limits
    adapter = cfg.agent_adapter
    verify_release()

    def expected(a, attempt, sid):
        return research.session_binding(
            a,
            run=c.rid,
            iteration=iid,
            build_ref=meta["commit"],
            build_digest=meta["build_digest"],
            attempt=attempt,
            session=sid,
            kind=kind,
            adapter=adapter,
        )

    def diagnostic(binding, outcome, error):
        return {
            "binding": binding.model_dump(mode="json"),
            "outcome": outcome,
            "actions": 0,
            "events": [],
            "error": error[:500] or "worker interrupted",
        }

    def paths(binding):
        directory = research.attempt_directory(out, binding)
        staging = directory.with_name(f".{directory.name}-capture-{binding.session}")
        if any(
            path.is_symlink() or path.resolve() != path.absolute()
            for path in (directory, staging)
        ):
            raise ValueError("unexpected link in participant capture path")
        return directory, staging

    def store(a, binding, raw, job_id, *, interrupted=False):
        directory, staging = paths(binding)
        # A hard stop can skip the worker's finally block. Recover only this
        # journaled session's files, then seal them as uncounted evidence.
        if interrupted and staging.exists():
            if directory.exists() or not staging.is_dir():
                raise ValueError("ambiguous interrupted browser capture")
            build.checksums(staging)
            staging.rename(directory)
        directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        result_file = directory / "result.json"
        rejected_file = directory / "worker-receipt.json"
        if result_file.exists() and interrupted and not rejected_file.exists():
            result_file.rename(rejected_file)
        paper.save(result_file, raw)
        try:
            attempt, hashes = research.validate_attempt(
                a,
                raw,
                binding,
                out,
                cfg,
                sealed=False,
                capture_interrupted=capture_interrupted,
            )
            if (context := (raw.get("capture") or {}).get("context")) and c.db.execute(
                """SELECT 1 FROM sessions s JOIN documents d ON s.result=d.id
                   WHERE json_extract(d.body, '$.receipt.capture.context')=?""",
                (context,),
            ).fetchone():
                raise ValueError(
                    "browser context was already counted in another assignment or attempt"
                )
        except (OSError, TypeError, ValueError) as exc:
            if not rejected_file.exists():
                result_file.rename(rejected_file)
            raw = diagnostic(
                binding, "infrastructure", f"Rejected browser receipt: {exc}"
            )
            paper.save(result_file, raw)
            attempt, hashes = research.validate_attempt(
                a,
                raw,
                binding,
                out,
                cfg,
                sealed=False,
                capture_interrupted=capture_interrupted,
            )

        receipt = {"receipt": raw, "evidence": hashes}

        def checkpoint(db, _):
            row = db.execute(
                "SELECT result FROM sessions WHERE id=? AND assignment=? AND attempt=?",
                (binding.session, a.id, binding.attempt),
            ).fetchone()
            if row is None or row["result"] is not None:
                raise ValueError("browser receipt arrived for a superseded attempt")
            artifact_hashes = build.checksums(directory)
            if any(artifact_hashes.get(name) != sha for name, sha in hashes.items()):
                raise ValueError(
                    "browser evidence changed before the attempt checkpoint"
                )
            c.register_files(iid, directory, artifact_hashes)
            doc = c.put("attempt", a.id, receipt, iid=iid)
            if interrupted:
                job = db.execute(
                    "SELECT status FROM jobs WHERE id=?", (job_id,)
                ).fetchone()
                if job and job["status"] == "leased":
                    c.ledger.retry_job(
                        db,
                        c.rid,
                        job_id,
                        attempt=1,
                        error="participant worker interrupted",
                    )
                db.execute(
                    "UPDATE jobs SET status='cancelled',lease_until=NULL,retry_at=NULL WHERE id=?",
                    (job_id,),
                )
            elif not c.ledger.finish_job(
                db,
                c.rid,
                job_id,
                "participant",
                1,
                output_doc=doc,
                receipt={"session": binding.session, "outcome": attempt.result.outcome},
            ):
                raise ValueError("participant job attempt was superseded")
            db.execute(
                "UPDATE sessions SET outcome=?,counted=?,result=? WHERE id=? AND result IS NULL",
                (attempt.result.outcome, int(attempt.counted), doc, binding.session),
            )
            for seq, event in enumerate(raw["events"] if attempt.counted else [], 1):
                db.execute(
                    "INSERT INTO events VALUES(?,?,?,?)",
                    (binding.session, seq, utc_now(), json.dumps(event)),
                )
            return {}

        c.checkpoint("record browser attempt", checkpoint)
        return receipt

    evidence = {}
    for a in panel:
        check_assignment(c, iid, a, meta["commit"])
        rows = c.db.execute(
            """SELECT s.id,s.attempt,s.counted,d.body FROM sessions s
               LEFT JOIN documents d ON d.id=s.result WHERE s.assignment=? ORDER BY s.attempt""",
            (a.id,),
        ).fetchall()
        evidence[a.id] = []
        for row in rows:
            binding = expected(a, row["attempt"], row["id"])
            if row["body"] is None:
                intent = c.read("attempt_intent", row["id"])
                if not intent or intent.get("binding") != binding.model_dump(
                    mode="json"
                ):
                    raise ValueError(
                        "interrupted participant attempt has no matching work order"
                    )
                raw = diagnostic(
                    binding,
                    "interrupted",
                    "Worker interrupted before committing its receipt. Any private capture was retained.",
                )
                receipt = store(a, binding, raw, intent["job"], interrupted=True)
            else:
                receipt = json.loads(row["body"])
                attempt, _ = research.validate_attempt(
                    a,
                    receipt,
                    binding,
                    out,
                    cfg,
                    capture_interrupted=capture_interrupted,
                )
                if attempt.counted != bool(row["counted"]):
                    raise ValueError(
                        "attempt count disagrees with its validated evidence"
                    )
            evidence[a.id].append(receipt)

    # A recovered one-shot approval can seal prior work but must never issue a call.
    if worker is None:
        return evidence

    def dispatch(assignments):
        issued = []

        def journal(db, _):
            for a in assignments:
                sid = new_id()
                binding = expected(a, len(evidence[a.id]) + 1, sid)
                job_id = new_id()
                doc = c.put(
                    "attempt_intent",
                    sid,
                    {"binding": binding.model_dump(mode="json"), "job": job_id},
                    iid=iid,
                )
                c.ledger.queue_job(
                    db,
                    c.rid,
                    "participant.attempt",
                    "participant",
                    doc,
                    iteration_id=iid,
                    target=sid,
                    job_id=job_id,
                )
                c.ledger.claim_job(
                    db,
                    c.rid,
                    job_id,
                    "participant",
                    seconds=limits.session_minutes * 60 + 120,
                    max_attempts=1,
                )
                db.execute(
                    "INSERT INTO sessions(id,assignment,attempt) VALUES(?,?,?)",
                    (sid, a.id, binding.attempt),
                )
                issued.append((a, binding, job_id))
            return {}

        c.checkpoint("journal browser dispatch", journal)
        return issued

    def observe(a, binding, job_id):
        directory, staging = paths(binding)
        try:
            if directory.exists() or staging.exists():
                raise ValueError("browser attempt already has a capture directory")
            return worker(a, binding, staging, job_id)
        except (budgets.BudgetExhausted, budgets.RatesUnavailable):
            raise
        except (RuntimeError, subprocess.TimeoutExpired, ValueError, OSError) as exc:
            return diagnostic(binding, "infrastructure", str(exc))
        finally:
            if staging.is_dir() and not directory.exists():
                staging.rename(directory)

    def pending(a):
        previous = evidence[a.id]
        eligible = len(previous) <= limits.session_retries and all(
            item["receipt"]["outcome"] in {"interrupted", "infrastructure"}
            for item in previous
        )
        return eligible and (permit_dispatch is None or permit_dispatch(a, previous))

    with ThreadPoolExecutor(max_workers=limits.parallel_sessions) as pool:
        while not getattr(c, "stop_requested", lambda: False)():
            batch = [a for a in panel if pending(a)][: limits.parallel_sessions]
            if not batch:
                break
            futures = {
                pool.submit(observe, a, binding, job_id): (a, binding, job_id)
                for a, binding, job_id in dispatch(batch)
            }
            budget_error = None
            for future in as_completed(futures):
                a, binding, job_id = futures[future]
                verify_release()
                try:
                    raw = future.result()
                except (budgets.BudgetExhausted, budgets.RatesUnavailable) as exc:
                    raw = diagnostic(binding, "interrupted", str(exc))
                    budget_error = exc
                if not isinstance(raw, dict):
                    raw = diagnostic(
                        binding,
                        "infrastructure",
                        "Worker returned an invalid receipt type",
                    )
                evidence[a.id].append(store(a, binding, raw, job_id))
            if budget_error:
                raise budget_error
    return evidence


def assign(c, panel, commit, iid=None):
    for a in panel:
        persona = c.put(
            "persona",
            a.id,
            a.persona.model_dump(mode="json"),
            author="generator",
            iid=iid,
        )
        scenario = c.put(
            "scenario",
            a.id,
            a.scenario.model_dump(mode="json"),
            author="generator",
            iid=iid,
        )
        c.db.execute(
            "INSERT INTO assignments VALUES(?,?,?,?,?,?,?)",
            (a.id, iid or c.iid, commit, persona, scenario, a.cohort, a.device),
        )
