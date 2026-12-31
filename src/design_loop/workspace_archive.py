"""Freeze tested workspace bytes without checking out or rebuilding historical code."""

from __future__ import annotations

import json
from hashlib import file_digest, sha256

from .adapters import build, penny_workspace, workspace_build
from .contracts import IterationManifest
from .storage import ConflictError, IntegrityError, LeaseError, json_data, stable_op_key

_STEP = "archive.publish"
_BROWSER = ("qa.mjs", "runtime.mjs", "engine.mjs", "package-lock.json", "archive.mjs")


def _digest(data):
    return sha256(json_data(data).encode()).hexdigest()


def _row(ledger, iid):
    row = ledger.conn.execute(
        """SELECT i.*,b.name,b.head,b.origin,p.git_commit AS parent_commit,
                  p.branch AS parent_branch
           FROM iterations i JOIN branches b ON b.id=i.branch
           JOIN runs r ON r.id=i.run LEFT JOIN iterations p ON p.id=i.parent
           WHERE i.id=? AND r.workflow_version=3""",
        (iid,),
    ).fetchone()
    if not row:
        raise ConflictError("unknown workspace iteration")
    return row


def _job(ledger, iid):
    return ledger.conn.execute(
        """SELECT j.*,e.status AS outcome,e.intent,e.receipt,e.target FROM jobs j JOIN effects e ON e.job=j.id
           WHERE j.iteration=? AND e.kind=?""",
        (iid, _STEP),
    ).fetchone()


def _document(ledger, row, ref, kind):
    doc = ledger.conn.execute(
        "SELECT * FROM documents WHERE id=? AND run=? AND kind=?",
        (ref, row["run"], kind),
    ).fetchone()
    if not doc:
        raise IntegrityError(f"missing archived {kind}")
    return json.loads(doc["body"])


def _intent(row, manifest, index, revision):
    branch = f"refs/heads/{row['name']}"
    archive = f"refs/design-loop/iterations/{row['id']}"
    return {
        "revision": revision,
        "op_key": stable_op_key(row["run"], row["id"], _STEP, archive, revision),
        "branch_ref": branch,
        "expected": row["parent_commit"]
        if row["branch"] == row["parent_branch"]
        else None,
        "archive_ref": archive,
        "commit": manifest["commit"],
        "manifest_digest": _digest(manifest),
        "index_digest": _digest(index),
    }


def _refs(repo, *names):
    """Only direct refs can serve as fixed identities for archive publication."""
    rows = build._git(
        repo, "for-each-ref", "--format=%(refname) %(objectname) %(symref)", *names
    )
    result = {}
    for line in rows.splitlines():
        name, commit, *symbolic = line.split()
        if name in names:
            if symbolic:
                raise IntegrityError("archive publication requires direct Git refs")
            result[name] = commit
    return result


def _published(repo, intent):
    """Only a complete matching pair or an entirely absent effect is recoverable."""
    for ref in (intent["branch_ref"], intent["archive_ref"]):
        build._git(repo, "check-ref-format", ref)
    refs = _refs(repo, intent["branch_ref"], intent["archive_ref"])
    branch = refs.get(intent["branch_ref"])
    archive = refs.get(intent["archive_ref"])
    if branch == archive == intent["commit"]:
        return True
    if archive is None and branch == intent["expected"]:
        return False
    raise ConflictError("archive publication conflicts with existing Git refs")


def _publish(repo, intent):
    commit = intent["commit"]
    expected = intent["expected"] or "0" * len(commit)
    build._git(
        repo,
        "update-ref",
        "--no-deref",
        "--stdin",
        stdin=(
            "start\n"
            f"update {intent['branch_ref']} {commit} {expected}\n"
            f"create {intent['archive_ref']} {commit}\n"
            "prepare\ncommit\n"
        ),
    )


def _input_ref(c, kind):
    if kind in {"study_plan", "roster"}:
        key = str(c.iteration["number"])
    elif kind in {"brief", "study", "config", "prompts"}:
        key = "initial"
    else:
        return c.doc(kind)["id"]
    doc = c.ledger.latest_document(c.rid, kind, key)
    if not doc:
        raise IntegrityError(f"missing archive input {kind}")
    return doc["id"]


def _snapshot(c, row):
    """Pin exact document revisions and already-sealed artifacts. No second copy."""
    refs = {
        kind: _input_ref(c, kind)
        for kind in (
            "brief",
            "study",
            "config",
            "prompts",
            "study_plan",
            "roster",
            "canvas",
            "spec",
            "design",
            "approval",
            "resolution",
            "prototype",
            "release",
            "candidate",
            "fidelity",
            "qa_receipt",
            "study_report",
            "findings",
            "feedback",
            "board",
            "decision",
            "review_plan",
        )
    }
    for kind in (
        "revision",
        "retest",
        "walkthrough",
        "directions",
        "creative_review",
        "automation_hold",
    ):
        if c.read(kind, c.iid) is not None:
            refs[kind] = c.doc(kind)["id"]

    artifacts = c.db.execute(
        "SELECT path,digest,kind FROM artifacts WHERE run=? AND iteration=?",
        (c.rid, c.iid),
    ).fetchall()
    production = c.ledger.artifacts.resolve(
        c.read("release", c.iid)["bundle_path"]
    ).parent
    index = {
        "refs": refs,
        "edition": workspace_build.candidate_edition(
            production, c.read("candidate", c.iid)["info"]
        ),
        "browser_digests": {
            name: sha256((build.BROWSER / name).read_bytes()).hexdigest()
            for name in _BROWSER
            if (build.BROWSER / name).is_file()
        },
        "inventory": {
            a["path"]: a["digest"] for a in artifacts if a["kind"] != "recording"
        },
        "recordings": {
            a["path"]: a["digest"] for a in artifacts if a["kind"] == "recording"
        },
    }
    sessions = [
        r[0]
        for r in c.db.execute(
            """SELECT s.result FROM sessions s JOIN assignments a ON a.id=s.assignment
           WHERE a.iteration=? ORDER BY a.id,s.attempt""",
            (c.iid,),
        )
    ]
    manifest = IterationManifest(
        iteration=c.iid,
        branch=row["name"],
        number=row["number"],
        parent=row["parent"],
        commit=c.read("release", c.iid)["commit"],
        canvas_ref=refs["canvas"],
        spec_ref=refs["spec"],
        review_ref=refs["feedback"],
        design_ref=refs["design"],
        build_ref=refs["prototype"],
        study_ref=refs["study_plan"],
        gate_ref=refs["fidelity"],
        report_ref=refs["study_report"],
        session_refs=sessions,
        decision_refs=[refs["resolution"], refs["decision"]],
        artifact_index=c.put("archive_index", c.iid, index),
    ).model_dump()
    return manifest, index


def _begin(c, job_id, intent):
    job = c.ledger.claim_job(
        c.db, c.rid, job_id, "controller", seconds=c.config.limits.lease_seconds
    )
    c.ledger.begin_effect(
        c.db,
        c.rid,
        job_id,
        job["attempt"],
        kind=_STEP,
        target=intent["archive_ref"],
        intent=intent,
    )


def _prepare(c, row):
    manifest, index = _snapshot(c, row)
    intent = _intent(row, manifest, index, c.run["revision"])
    repo = penny_workspace.verify_base(
        c.root, c.read("candidate", c.iid)["info"]["base_commit"]
    )
    if _published(repo, intent):
        raise ConflictError("archive refs exist without a publication intent")
    job_id = c.ledger.queue_job(
        c.db,
        c.rid,
        _STEP,
        "controller",
        c.put("iteration_manifest", c.iid, manifest),
        iteration_id=c.iid,
        target=intent["archive_ref"],
        input_revision=intent["revision"],
    )
    _begin(c, job_id, intent)


def _scene(ledger, row, job):
    manifest = _document(ledger, row, job["input_doc"], "iteration_manifest")
    index = _document(ledger, row, manifest["artifact_index"], "archive_index")
    saved = json.loads(job["intent"])
    intent = _intent(row, manifest, index, saved["revision"])
    if (
        saved != intent
        or job["op_key"] != intent["op_key"]
        or job["target"] != intent["archive_ref"]
    ):
        raise IntegrityError("archive intent or manifest changed")
    docs = {
        kind: _document(ledger, row, ref, kind) for kind, ref in index["refs"].items()
    }
    release = docs["release"]
    info = docs["candidate"]["info"]
    board = docs["board"]
    source = docs.get("revision", {}).get("source_commit", row["base_commit"])
    if (
        info["base_commit"] != source
        or source != docs["design"]["commit"]
        or (row["parent"] and row["parent_commit"] != row["base_commit"])
        or info["commit"] != release["commit"]
        or info["commit"] != manifest["commit"]
        or info["commit"] != docs["prototype"]["commit"]
        or info["commit"] != docs["study_report"]["build_ref"]
        or info["build_digest"] != release["build_digest"]
        or board["build_ref"] != info["commit"]
        or board["feedback"] != manifest["review_ref"]
        or board["report_ref"] != manifest["report_ref"]
        or board["index"] not in index["inventory"]
        or release["bundle_path"] + "/index.html" not in index["inventory"]
        or release["prototype"] != manifest["build_ref"]
        or release["report"] != manifest["gate_ref"]
    ):
        raise IntegrityError("archive does not match the reviewed release")
    return {
        **index,
        **docs,
        "iteration": row["id"],
        "run_id": row["run"],
        "branch": row["name"],
        "number": row["number"],
        "parent": row["parent"],
        "parent_commit": row["parent_commit"],
        "source_commit": source,
        "commit": manifest["commit"],
        "archive_ref": intent["archive_ref"],
        "candidate_commit": info["commit"],
        "build_digest": info["build_digest"],
        "bundle_path": release["bundle_path"],
        "qa_path": release["qa_path"],
        "board_path": board["index"],
        "manifest": manifest,
        "report": docs["study_report"],
    }


def _verify(ledger, scene):
    repo = ledger.root / "repository"
    for name, digest in scene["inventory"].items():
        path = ledger.artifacts.resolve(name)
        if not path.is_file():
            raise IntegrityError(f"missing archive file: {name}")
        with path.open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != digest:
                raise IntegrityError(f"corrupt archive file: {name}")
    workspace_build.verify_candidate(
        ledger.root,
        ledger.artifacts.resolve(scene["bundle_path"]).parent,
        scene["candidate"]["info"],
        design_ref=scene["manifest"]["design_ref"],
        spec_ref=scene["manifest"]["spec_ref"],
        design_digest=scene["design"]["design_digest"],
        interaction_spec={
            "interactions": scene["spec"]["interactions"],
            "resolution": scene["resolution"],
        },
    )
    if scene["parent"]:
        source = scene["source_commit"]
        lineage = build._git(
            repo, "--no-replace-objects", "show", "-s", "--format=%P", source
        )
        if (
            lineage != scene["parent_commit"]
            or build._git_ref(
                repo, penny_workspace.REVISION_PREFIX + scene["iteration"]
            )
            != source
        ):
            raise IntegrityError("archive source differs from its recorded lineage")
    build._git(
        repo,
        "--no-replace-objects",
        "fsck",
        "--strict",
        "--no-reflogs",
        "--no-dangling",
        scene["commit"],
    )


def load(ledger, iid, *, verify=True):
    """Read pinned documents even when a file is unavailable. Consumers must verify."""
    row = _row(ledger, iid)
    job = _job(ledger, iid)
    if row["state"] != "frozen" or not job:
        raise ConflictError("a frozen workspace archive is required")
    scene = _scene(ledger, row, job)
    if (
        row["manifest"] != job["input_doc"]
        or row["git_commit"] != scene["commit"]
        or job["status"] != "completed"
        or job["outcome"] != "applied"
        or job["receipt"] != job["intent"]
        or _document(ledger, row, job["output_doc"], "archive_receipt")
        != json.loads(job["receipt"])
    ):
        raise IntegrityError("archive publication receipt differs")
    if verify:
        try:
            _verify(ledger, scene)
            if (
                _refs(ledger.root / "repository", scene["archive_ref"]).get(
                    scene["archive_ref"]
                )
                != scene["commit"]
            ):
                raise IntegrityError("protected archive ref differs")
        except (ConflictError, IntegrityError):
            raise
        except (OSError, RuntimeError, ValueError) as exc:
            raise IntegrityError("archive verification failed") from exc
    return scene


def list_archives(ledger):
    rows = ledger.conn.execute(
        """SELECT i.id FROM iterations i JOIN runs r ON r.id=i.run
           JOIN branches b ON b.id=i.branch WHERE i.state='frozen' AND r.workflow_version=3
           ORDER BY b.name,i.number"""
    )
    return [load(ledger, row["id"], verify=False) for row in rows]


def freeze(c):
    """Journal first. Publish with a fenced lease, then commit receipt and head together."""
    row = _row(c.ledger, c.iid)
    if row["state"] == "frozen":
        return load(c.ledger, c.iid)
    if (
        c.run["phase"] != "FINALIZING"
        or c.run["status"] != "RUNNING"
        or row["state"] != "working"
        or (row["head"] or row["origin"]) != row["parent"]
    ):
        raise ConflictError("freeze requires the current finalizing workspace")
    if row["parent"]:
        load(c.ledger, row["parent"])
    if not _job(c.ledger, c.iid):
        c.advance(None, "journal archive publication", lambda: _prepare(c, row))
    job = _job(c.ledger, c.iid)
    scene = _scene(c.ledger, row, job)
    for kind, ref in scene["refs"].items():
        if _input_ref(c, kind) != ref:
            raise ConflictError(f"archive input changed after intent: {kind}")
    _verify(c.ledger, scene)
    intent = json.loads(job["intent"])
    repo = c.root / "repository"
    jid = job["id"]

    def retry():
        c.ledger.resolve_effect(
            c.db, c.rid, jid, outcome="absent", receipt={"head": intent["expected"]}
        )
        c.ledger.retry_job(c.db, c.rid, jid, error="archive publication absent")
        _begin(c, jid, intent)

    if job["status"] == "leased" and job["lease_until"] <= c.ledger.now():
        c.advance(
            None,
            "fence expired publication",
            lambda: c.ledger.recover_jobs(c.db, c.rid),
        )
        job = _job(c.ledger, c.iid)
    if job["status"] == "reconcile" and not _published(repo, intent):
        c.advance(None, "retry verified absent archive publication", retry)
        job = _job(c.ledger, c.iid)

    def reconcile():
        if not _published(repo, intent):
            _publish(repo, intent)
        if not _published(repo, intent):
            raise IntegrityError("archive publication missing")
        receipt = c.put("archive_receipt", c.iid, intent)
        if job["status"] == "reconcile":
            c.ledger.resolve_effect(c.db, c.rid, jid, outcome="applied", receipt=intent)
            c.ledger.finish_reconciled_job(c.db, c.rid, jid, output_doc=receipt)
        elif not c.ledger.finish_job(
            c.db,
            c.rid,
            jid,
            "controller",
            job["attempt"],
            output_doc=receipt,
            receipt=intent,
        ):
            raise LeaseError("archive publication lease expired")
        c.ledger.freeze_iteration(
            c.db, c.rid, c.iid, job["input_doc"], git_commit=intent["commit"]
        )

    c.advance(None, "reconcile archive publication and freeze", reconcile)
    return scene
