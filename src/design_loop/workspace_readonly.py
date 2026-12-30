"""Read-only Penny studies. Source objects are read by ID, never checked out for editing."""

from html import escape
from os.path import relpath
from pathlib import Path
from tempfile import TemporaryDirectory

from . import (
    contracts,
    penny_design,
    release,
    research,
    workspace_archive,
    workspace_study,
)
from .adapters import build
from .adapters import penny_workspace as penny
from .canvas import CanvasManifest
from .integrity import Evidence
from .storage import ConflictError, IntegrityError, new_id
from .storage.artifacts import _validate_workspace_repository


def _scope(c):
    """Exclude unknown journeys before creating assignments or scoring the subset."""
    executable, unavailable = {}, {}
    for name, task in c.study.scenarios.items():
        if task.fixture_ref != "profile.penny.v1" or task.start_path != "/":
            unavailable[name] = "Undocumented fixture or start path"
        elif task.outcome_check != research.PILOT_CHECK:
            unavailable[name] = f"Unknown outcome check {task.outcome_check}"
        elif task.destinations != [research.PILOT_DESTINATION]:
            unavailable[name] = "No documented journey for the requested destination"
        else:
            executable[name] = task
    return executable, unavailable


def scoped_study(c):
    executable, unavailable = _scope(c)
    return c.study.model_copy(
        update={
            "scenarios": executable,
            "exclusions": [
                *c.study.exclusions,
                *(f"{k} — {v}" for k, v in unavailable.items()),
            ],
        }
    )


def _panel(c):
    study = scoped_study(c)
    return (
        research.make_panel(c.brief, study, c.config, run_key=c.rid)
        if study.scenarios
        else []
    )


def _lock(c):
    panel = _panel(c)
    research.check_development_panel(c, panel)
    c.put("roster", str(c.iteration["number"]), panel, "generator")


def _snapshot(c):
    it = c.iteration
    if (
        c.config.mode != "research_only"
        or it["access"] != "readonly"
        or it["source_ref"] != penny.SOURCE
    ):
        raise ConflictError("verified read-only source required")
    commit = it["base_commit"]
    if it["parent"]:
        scene = workspace_archive.load(c.ledger, it["parent"])
        if scene["commit"] != commit:
            raise IntegrityError("archive differs from pinned source")
        commit = scene["source_commit"]
    elif build._git_ref(penny.verify_base(c.root, commit), penny.REF) != commit:
        raise IntegrityError("pinned fixture changed")
    canvas, approval, references = penny.snapshot(c.root, commit)
    interactions = [
        item.model_dump(mode="json")
        for item in penny_design.interactions(
            overview_destination="profile.personal.editor"
        )
    ]
    if it["parent"] and scene["spec"]["interactions"] != interactions:
        raise IntegrityError("archived interaction specification differs from Penny")
    source = {
        "source_ref": it["source_ref"],
        "base_commit": it["base_commit"],
        "parent": it["parent"],
        "source_commit": commit,
        "design_digest": release.design_digest(c.root, commit, canvas),
    }
    # This is an interpretation of existing product code, never a designer decision.
    interpretation = {
        "decision": "profile.personal.editor",
        "rationale": "Edit Profile on the overview opens Personal Information per the pinned src/App.tsx editDestination.",
    }
    return {
        "readonly_source": source,
        "canvas": canvas.model_dump(mode="json"),
        "approval": approval,
        "references": references,
        "spec": {"interactions": interactions},
        "interpretation": interpretation,
    }


def _copy(c, commit):
    """Import only the pinned commit and its ancestors, with no shared object storage."""
    private = release.build_root(c)
    private.mkdir(parents=True, exist_ok=True)
    repo = private / "repository"
    if not repo.exists():
        with TemporaryDirectory(dir=c.root) as temp:
            scratch = Path(temp) / "repo"
            scratch.mkdir()
            build._git(scratch, "init", "--initial-branch=private")
            origin = penny.verify_base(c.root, commit)
            target = (
                penny.REF
                if build._git_ref(origin, penny.REF) == commit
                else penny.REVISION_PREFIX + c.iid
            )
            build._git(
                scratch,
                "fetch",
                "--no-tags",
                "--no-recurse-submodules",
                "--no-write-fetch-head",
                "--no-auto-maintenance",
                str(origin),
                f"{commit}:{target}",
            )
            scratch.rename(repo)
    _validate_workspace_repository(private, required=True)
    penny.verify_base(private, commit)


def _prepare(c):
    docs = _snapshot(c)
    if c.read("roster", str(c.iteration["number"])):
        release.check_settings(c.config)
        _copy(c, docs["readonly_source"]["source_commit"])

    def save():
        c.ledger.activate_workspace(c.db, c.rid, c.iid, new_id())
        for kind, value in docs.items():
            c.put(kind, c.iid, value)

    c.advance(
        "IMPLEMENTING", "source, references and read-only interpretations pinned", save
    )


def inputs(c):
    """Recheck the supplied revision as well as the independent private copy."""
    docs = _snapshot(c)
    if c.iteration["state"] != "working" or any(
        c.read(k, c.iid) != v for k, v in docs.items()
    ):
        raise IntegrityError("read-only inputs differ from the pinned source")
    source = docs["readonly_source"]
    interactions = docs["spec"]["interactions"]
    if candidate := c.read("candidate", c.iid):
        info = candidate["info"]
        if (
            info["base_commit"] != source["source_commit"]
            or info["repair_of"]
            or info["fault"]
        ):
            raise IntegrityError("private candidate is not the unchanged study source")
    canvas = CanvasManifest.model_validate(docs["canvas"])
    if c.read("roster", str(c.iteration["number"])):
        release.check_settings(c.config)
        _validate_workspace_repository(release.build_root(c), required=True)
        if penny.snapshot(release.build_root(c), source["source_commit"]) != (
            canvas,
            docs["approval"],
            docs["references"],
        ):
            raise IntegrityError("private references differ from the supplied source")
    rows, nodes = penny_design.qa_binding(canvas, interactions, docs["references"])
    return (
        {
            "design_ref": c.doc("readonly_source")["id"],
            "spec_ref": c.doc("spec")["id"],
            "design_digest": source["design_digest"],
            "interaction_spec": {
                "interactions": interactions,
                "interpretation": docs["interpretation"],
            },
        },
        rows,
        nodes,
    )


def _coverage(c):
    executable, unavailable = _scope(c)
    unknown = list(dict.fromkeys(unavailable.values()))
    if raw := c.read("fidelity", c.iid):
        qa = contracts.FidelityReport.model_validate(raw)
        if not qa.passed:
            reason = "QA could not verify this task due to " + ", ".join(
                qa.open_blockers
                or [g.key for g in qa.checks if g.required and g.result != "pass"]
            )
            unknown.append(reason)
            unavailable.update(dict.fromkeys(executable, reason))
            executable = {}
    if report := c.read("study_report", c.iid):
        scores = report["scores"]["overall"]
        if not scores["coverage_complete"]:
            unknown.extend(scores["missing"])
    unknown.append(
        "Behavior outside the documented Penny profile journey remains untested."
    )
    return {
        **c.read("readonly_source", c.iid),
        "outcome": "research_only",
        "source_unchanged": True,
        "executable": list(executable),
        "unavailable": unavailable,
        "unknown": unknown,
        "exclusions": c.study.exclusions,
        "interpretation": c.read("interpretation", c.iid)["rationale"],
        "research_index": c.read("board", c.iid, {}).get("index"),
    }


def _html(c, data):
    def items(values):
        return (
            "<ul>"
            + "".join(f"<li>{escape(v)}</li>" for v in values or ["None"])
            + "</ul>"
        )

    link = ""
    if data["research_index"]:
        relative = relpath(
            c.root / data["research_index"], (c.root / data["index"]).parent
        )
        link = (
            f'<p><a href="{escape(relative)}">Study observations and evidence</a></p>'
        )
    return f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Read-only study coverage</title>
<style>body{{max-width:48rem;margin:3rem auto;padding:0 1rem;font:1rem/1.55 system-ui;color:#182c38;overflow-wrap:anywhere}} h2{{margin-top:2rem}} a{{color:#005c72}}</style>
<main><h1>Read-only study coverage</h1>
<p>Scripted research only. No release or validation decision was made.</p>
<p>Unchanged source <code>{escape(data["source_ref"])} @ {data["source_commit"]}</code></p>
<h2>Interpretation</h2><p>{escape(data["interpretation"])}</p>
<h2>Executable tasks</h2>{items(data["executable"])}{link}
<h2>Unscored tasks</h2>{items([f"{k} — {v}" for k, v in data["unavailable"].items()])}
<h2>Unknown behaviors</h2>{items(data["unknown"])}
<h2>Declared exclusions</h2>{items(data["exclusions"])}</main></html>"""


def _finish(c):
    if c.read("study_report", c.iid) and not workspace_study.board_current(c):
        workspace_study.publish(c)
        return
    inputs(c)
    path = workspace_study.folder(c) / "coverage" / new_id() / "index.html"
    data = _coverage(c) | {"index": str(path.relative_to(c.root))}
    path.parent.mkdir(parents=True)
    path.write_text(_html(c, data), encoding="utf-8")

    def finish(db, run):
        release._seal(c, path.parent, "review")
        c.put("coverage", c.iid, data)
        Evidence.close_recordings(c)
        c.ledger.set_state(
            db,
            c.rid,
            phase="COMPLETE",
            status="FINISHED",
            reason="read-only coverage reported",
            guard=True,
        )
        return {}

    c.checkpoint("complete read-only study", finish)


def step(c):
    if c.apply_control():
        return
    phase = c.run["phase"]
    if phase == "INITIALIZED":
        c.advance(
            "PREPARING_WORKSPACE", "read-only study scope locked", lambda: _lock(c)
        )
    elif phase == "PREPARING_WORKSPACE":
        _prepare(c)
    elif phase == "IMPLEMENTING":
        if c.read("roster", str(c.iteration["number"])):
            release.compile_candidate(c)
        else:
            c.advance("VERIFYING", "no documented tasks to build")
    elif phase == "VERIFYING":
        if c.read("candidate", c.iid):
            release.check_candidate(c)
        else:
            c.advance("SYNTHESIZING", "no executable tasks")
    elif phase == "TESTING":
        if c.read("study_dispatch", c.iid):
            workspace_study.collect(c)
        else:
            c.checkpoint(
                "dispatch read-only panel",
                lambda db, run: workspace_study.begin(c, False),
            )
    elif phase == "SYNTHESIZING":
        if c.read("study_dispatch", c.iid):
            workspace_study.synthesize(c)
        else:
            c.advance("FINALIZING", "report exclusions without scoring")
    elif phase == "FINALIZING":
        _finish(c)
    else:
        raise ConflictError("invalid read-only study phase")


def status(c):
    run, it = c.run, c.iteration
    actions = []
    if run["status"] == "RUNNING":
        actions = ["pause", "cancel", "resume"]
    elif run["status"] in {"PAUSED", "BLOCKED", "RECOVERING"}:
        actions = ["resume", "cancel"]
    return {
        **{k: run[k] for k in ("status", "phase", "reason", "revision")},
        "run_id": c.rid,
        "mode": c.config.mode,
        "active_iteration": c.iid,
        "iteration_number": it["number"],
        "branch": c.config.branch,
        "parent": it["parent"],
        "source_ref": it["source_ref"],
        "base_commit": it["base_commit"],
        "source_commit": c.read("readonly_source", c.iid, {}).get(
            "source_commit", it["base_commit"]
        ),
        "artifact_paths": {"repository": str(c.root / "repository")},
        "pending": [],
        "next_actions": actions,
        "execution": "scripted-fixture",
        "untrusted_dispatch_enabled": False,
        "research": workspace_study.summary(c),
        "coverage": c.read("coverage", c.iid),
        "latest_qa": c.read("readonly_qa", c.iid),
        "handoff": None,
        "release": None,
        "repair": None,
        "selection": None,
        "validation": None,
        "validation_decision": None,
        "revision_source": None,
    }


def verify(c):
    data = c.read("coverage", c.iid)
    if not data or c.run["status"] != "FINISHED":
        raise ConflictError("no completed read-only study")
    if any(
        c.read(key, c.iid)
        for key in (
            "release",
            "selection",
            "validation",
            "decision",
            "handoff",
            "revision",
        )
    ):
        raise IntegrityError("unexpected authoring or release in read-only study")
    if c.db.execute(
        "SELECT head FROM branches WHERE id=?", (c.iteration["branch"],)
    ).fetchone()["head"]:
        raise IntegrityError("read-only study published a branch head")
    panel = _panel(c)
    if c.panel(c.iteration) != panel:
        raise IntegrityError("read-only roster differs from scoped study")
    if not data["executable"] and any(
        c.read(k, c.iid) for k in ("study_dispatch", "study_report", "board")
    ):
        raise IntegrityError("unexpected study for unscored tasks")
    if panel:
        count = release.verify(c, coverage_only=not data["executable"])["artifacts"]
    else:
        inputs(c)
        count = len(c.ledger.artifacts.verify(run_id=c.rid))
    expected = _coverage(c) | {"index": data["index"]}
    if data != expected or c.ledger.artifacts.resolve(data["index"]).read_text(
        encoding="utf-8"
    ) != _html(c, expected):
        raise IntegrityError("coverage differs from the read-only study")
    study = workspace_study.audit(c) if data["executable"] else None
    if bool(study) != bool(data["research_index"]) or (study and study["qualifies"]):
        raise IntegrityError("invalid read-only report")
    return {
        "run_id": c.rid,
        "verified": True,
        "artifacts": count,
        "coverage": data,
        "research": study,
    }


def report(c, finding=None, threads=None):
    from . import workspace_feedback

    if threads is not None:
        raise ConflictError("read-only studies cannot issue revision briefs")
    result = verify(c)
    if finding:
        return workspace_feedback.show(c, finding, None) | {
            "coverage": result["coverage"]
        }
    path = c.ledger.artifacts.resolve(result["coverage"]["index"])
    return result | {"path": str(path), "url": path.as_uri()}
