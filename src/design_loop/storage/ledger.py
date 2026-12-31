"""The local project's transactional coordination ledger."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any, Self
from uuid import uuid4

from design_loop.transitions import TransitionError, validate_change

from .artifacts import ArtifactStore
from .errors import ConflictError, IntegrityError, LeaseError, StorageError
from .migrations import migrate


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def new_id() -> str:
    return str(uuid4())


def _serialize(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    raise TypeError(f"cannot serialize {type(value).__name__} to ledger JSON")


def json_data(value: Any) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
        default=_serialize,
    )


def stable_op_key(
    run: str, iteration: str | None, step: str, target: str, input_revision: int
) -> str:
    return sha256(
        json_data([run, iteration, step, target, input_revision]).encode()
    ).hexdigest()


_UNCHANGED = object()
_COMMIT_ID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_WORKSPACE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_JOB_ROLES = {
    "human",
    "controller",
    "designer",
    "engineer",
    "generator",
    "participant",
    "qa",
    "researcher",
}


class Ledger:
    """Open one project directory, with one connection per controller process."""

    def __init__(
        self, root: str | Path, clock: Callable[[], datetime | str] | None = None
    ):
        if sqlite3.sqlite_version_info < (3, 38):
            raise StorageError("SQLite 3.38 or newer is required")
        self.root = Path(root).resolve()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = self.root / "ledger.sqlite"
        if self.path.is_symlink():
            raise IntegrityError("ledger path must be a regular project file")
        self._clock = clock or utc_now
        self._validated_phase: tuple[str, str, str] | None = None
        self.conn = sqlite3.connect(self.path, isolation_level=None, timeout=5)
        self.conn.row_factory = sqlite3.Row
        self.taken_over: set[str] = set()
        try:
            self.conn.execute("PRAGMA foreign_keys=ON")
            self.conn.execute("PRAGMA busy_timeout=5000")
            self.conn.execute("PRAGMA journal_mode=WAL")
            migrate(self.conn)
        except BaseException:
            self.conn.close()
            raise
        self.artifacts = ArtifactStore(self)

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def now(self, *, offset_seconds: float = 0) -> str:
        at = self._clock()
        if isinstance(at, str):
            at = datetime.fromisoformat(at)
        if at.utcoffset() is None:
            raise ValueError("ledger clock must return an aware UTC timestamp")
        return (at.astimezone(UTC) + timedelta(seconds=offset_seconds)).isoformat(
            timespec="microseconds"
        )

    @contextmanager
    def transaction(self):
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield self.conn
            self.conn.commit()
        except BaseException:
            self.conn.rollback()
            raise

    def create_project(self, name: str, *, project_id: str | None = None) -> str:
        if not name.strip():
            raise ValueError("project name must be nonempty")
        with self.transaction() as conn:
            project = conn.execute("SELECT id,name FROM projects").fetchone()
            if project is not None:
                if project["name"] == name and project_id in (None, project["id"]):
                    return project["id"]
                raise ConflictError(
                    "this ledger already belongs to a different project"
                )
            project_id = project_id or new_id()
            conn.execute(
                "INSERT INTO projects VALUES (?,?,?)", (project_id, name, self.now())
            )
        return project_id

    def get_run(self, run_id: str) -> sqlite3.Row:
        row = self.conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise ValueError(f"unknown run {run_id}")
        return row

    def require_writable_run(self, run_id: str) -> sqlite3.Row:
        row = self.get_run(run_id)
        if row["legacy_readonly"]:
            raise ConflictError(
                "legacy run is read-only; verify its source and evidence before starting a new workspace run"
            )
        return row

    def project_for_run(self, run_id: str) -> str:
        row = self.conn.execute(
            "SELECT b.project FROM runs r JOIN branches b ON b.id=r.branch WHERE r.id=?",
            (run_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"unknown run {run_id}")
        return row["project"]

    def acquire_lease(
        self, project_id: str, seconds: float = 120, *, token: str | None = None
    ) -> str:
        if seconds <= 0:
            raise ValueError("lease duration must be positive")
        token = token or new_id()
        with self.transaction() as conn:
            previous = conn.execute(
                "SELECT expires FROM controller_leases WHERE project=?", (project_id,)
            ).fetchone()
            result = conn.execute(
                "INSERT INTO controller_leases VALUES (?,?,?) "
                "ON CONFLICT(project) DO UPDATE SET token=excluded.token,expires=excluded.expires "
                "WHERE controller_leases.expires<=?",
                (project_id, token, self.now(offset_seconds=seconds), self.now()),
            )
            if result.rowcount != 1:
                raise LeaseError("project is leased by another controller")
        if previous is not None:
            self.taken_over.add(project_id)
        return token

    def renew_lease(self, project_id: str, token: str, seconds: float = 120) -> None:
        if seconds <= 0:
            raise ValueError("lease duration must be positive")
        with self.transaction() as conn:
            result = conn.execute(
                "UPDATE controller_leases SET expires=? WHERE project=? AND token=? AND expires>?",
                (self.now(offset_seconds=seconds), project_id, token, self.now()),
            )
            if result.rowcount != 1:
                raise LeaseError("controller lease expired or was superseded")

    def release_lease(self, project_id: str, token: str) -> None:
        with self.transaction() as conn:
            conn.execute(
                "DELETE FROM controller_leases WHERE project=? AND token=? AND expires>?",
                (project_id, token, self.now()),
            )

    @contextmanager
    def lease(self, project_id: str, seconds: float = 120):
        token = self.acquire_lease(project_id, seconds)
        try:
            yield token
        finally:
            self.release_lease(project_id, token)

    def _check_lease(self, project_id: str, token: str | None) -> None:
        if (
            self.conn.execute(
                "SELECT 1 FROM controller_leases WHERE project=? AND token=? AND expires>?",
                (project_id, token, self.now()),
            ).fetchone()
            is None
        ):
            raise LeaseError("a matching unexpired controller lease is required")

    @staticmethod
    def _request_digest(
        *,
        run_id: str | None,
        expected_revision: int | None,
        project_id: str | None,
        inputs: Any,
        actor: str,
        reason: str,
    ) -> str:
        identity = [run_id, expected_revision, project_id, inputs, actor, reason]
        return sha256(json_data(identity).encode()).hexdigest()

    def _receipt(self, request_id: str, digest: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT input_digest,receipt FROM requests WHERE id=?", (request_id,)
        ).fetchone()
        if row is None:
            return None
        if row["input_digest"] != digest:
            raise ConflictError("request ID already belongs to different inputs")
        if row["receipt"] is None:
            raise IntegrityError("request has no committed receipt")
        return json.loads(row["receipt"])

    def request_receipt(
        self,
        request_id: str,
        *,
        run_id: str | None = None,
        expected_revision: int | None = None,
        project_id: str | None = None,
        inputs: Any,
        actor: str,
        reason: str,
    ) -> dict[str, Any] | None:
        digest = self._request_digest(
            run_id=run_id,
            expected_revision=expected_revision,
            project_id=project_id,
            inputs=inputs,
            actor=actor,
            reason=reason,
        )
        return self._receipt(request_id, digest)

    def mutate(
        self,
        *,
        request_id: str,
        run_id: str | None = None,
        expected_revision: int | None = None,
        project_id: str | None = None,
        token: str | None = None,
        inputs: Any,
        actor: str,
        reason: str,
        apply: Callable[[sqlite3.Connection, sqlite3.Row | None], Mapping[str, Any]],
        evidence: str | None = None,
    ) -> dict[str, Any]:
        """Save one mutation and its receipt before releasing the write lock."""
        if not request_id.strip() or not actor.strip() or not reason.strip():
            raise ValueError("request ID, actor and rationale are required")
        digest = self._request_digest(
            run_id=run_id,
            expected_revision=expected_revision,
            project_id=project_id,
            inputs=inputs,
            actor=actor,
            reason=reason,
        )
        with self.transaction() as conn:
            receipt = self._receipt(request_id, digest)
            if receipt is not None:
                return receipt
            previous = None
            if run_id is not None:
                previous = self.require_writable_run(run_id)
                actual_project = self.project_for_run(run_id)
                if project_id is not None and project_id != actual_project:
                    raise ConflictError("run belongs to a different project")
                project_id = actual_project
                if (
                    expected_revision is None
                    or previous["revision"] != expected_revision
                ):
                    raise ConflictError(
                        f"expected run revision {expected_revision}, found {previous['revision']}"
                    )
            if project_id is None:
                raise LeaseError("a project is required for a mutation")
            self._check_lease(project_id, token)
            self._validated_phase = None
            try:
                receipt = dict(apply(conn, previous))
                phase_checkpoint = self._validated_phase
            finally:
                self._validated_phase = None
            if previous is None:
                run_id = receipt.get("run_id")
                if run_id is not None:
                    if self.project_for_run(run_id) != project_id:
                        raise ConflictError(
                            "created run belongs to a different project"
                        )
                    receipt["revision"] = self.get_run(run_id)["revision"]
            else:
                current = self.get_run(run_id)
                phase_changed = current["phase"] != previous["phase"]
                if phase_changed and phase_checkpoint != (
                    run_id,
                    previous["phase"],
                    current["phase"],
                ):
                    raise TransitionError(
                        "run phase changed without an authorized exit guard"
                    )
                validate_change(
                    previous["phase"],
                    previous["status"],
                    current["phase"],
                    current["status"],
                    previous["mode"],
                    guard=True,
                    workflow_version=previous["workflow_version"],
                )
                revision = previous["revision"] + 1
                changed = conn.execute(
                    "UPDATE runs SET revision=?,updated=? WHERE id=? AND revision=?",
                    (revision, self.now(), run_id, expected_revision),
                )
                if changed.rowcount != 1:
                    raise ConflictError("callback changed the run revision")
                conn.execute(
                    "INSERT INTO transitions(run,rev,before_state,after_state,actor,reason,evidence,at) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (
                        run_id,
                        revision,
                        self._state(previous),
                        self._state(current),
                        actor,
                        reason,
                        evidence,
                        self.now(),
                    ),
                )
                receipt.update(run_id=run_id, revision=revision)
            if run_id is not None:
                self.reconcile_charges(conn, run_id)
            encoded = json_data(receipt)
            conn.execute(
                "INSERT INTO requests VALUES (?,?,?,?,?)",
                (request_id, run_id, digest, encoded, self.now()),
            )
            self._check_lease(project_id, token)
            return json.loads(encoded)

    @staticmethod
    def _state(run: sqlite3.Row) -> str:
        return json_data({"phase": run["phase"], "status": run["status"]})

    def set_state(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        *,
        phase: str | None = None,
        status: str | None = None,
        guard: bool = False,
        reason: str | None = None,
        return_to: str | None | object = _UNCHANGED,
    ) -> None:
        row = self.require_writable_run(run_id)
        phase = row["phase"] if phase is None else phase
        status = row["status"] if status is None else status
        validate_change(
            row["phase"],
            row["status"],
            phase,
            status,
            row["mode"],
            guard=guard,
            workflow_version=row["workflow_version"],
        )
        if phase != row["phase"]:
            self._validated_phase = (run_id, row["phase"], phase)
        conn.execute(
            "UPDATE runs SET phase=?,status=?,reason=?,return_to=? WHERE id=?",
            (
                phase,
                status,
                row["reason"] if reason is None else reason,
                row["return_to"] if return_to is _UNCHANGED else return_to,
                run_id,
            ),
        )
        if status == "CANCELLED":
            conn.execute(
                "UPDATE iterations SET state='quarantined' WHERE run=? AND state IN ('reserved','working')",
                (run_id,),
            )
            pending = conn.execute(
                "SELECT e.job FROM effects e JOIN jobs j ON j.id=e.job WHERE j.run=? AND e.status='pending'",
                (run_id,),
            ).fetchall()
            for effect in pending:
                self.resolve_effect(conn, run_id, effect["job"], outcome="unknown")
            conn.execute(
                "UPDATE charges SET status='unknown' WHERE status='reserved' AND job IN "
                "(SELECT id FROM jobs WHERE run=? AND status='leased')",
                (run_id,),
            )
            conn.execute(
                "UPDATE jobs SET status='cancelled',lease_until=NULL,retry_at=NULL "
                "WHERE run=? AND status IN ('queued','leased','retry_pending','reconcile','blocked')",
                (run_id,),
            )

    def append_document(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        kind: str,
        logical_key: str,
        author: str,
        body: Any,
        *,
        iteration_id: str | None = None,
        document_id: str | None = None,
    ) -> str:
        document_id = document_id or new_id()
        if not all(value.strip() for value in (kind, logical_key, author)):
            raise ValueError("document kind, logical key and author are required")
        conn.execute(
            "INSERT INTO documents SELECT ?,?,?,?,?,COALESCE(MAX(rev),0)+1,?,?,? FROM documents "
            "WHERE run=? AND kind=? AND logical_key=?",
            (
                document_id,
                run_id,
                iteration_id,
                kind,
                logical_key,
                author,
                json_data(body),
                self.now(),
                run_id,
                kind,
                logical_key,
            ),
        )
        return document_id

    def latest_document(
        self, run_id: str, kind: str, logical_key: str
    ) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM documents WHERE run=? AND kind=? AND logical_key=? ORDER BY rev DESC LIMIT 1",
            (run_id, kind, logical_key),
        ).fetchone()

    def reserve_iteration(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        *,
        parent: str | None = None,
        source_file: str | None = None,
        source_ref: str | None = None,
        base_commit: str | None = None,
        iteration_id: str | None = None,
    ) -> str:
        run = self.require_writable_run(run_id)
        branch = conn.execute(
            "SELECT * FROM branches WHERE id=?", (run["branch"],)
        ).fetchone()
        current = branch["head"] or branch["origin"]
        if parent is not None and parent != current:
            raise ConflictError(
                "parent is not the branch head; fork from the selected iteration"
            )
        iteration_id = iteration_id or new_id()
        if run["workflow_version"] == 3:
            if source_file is not None:
                raise ValueError("workspace iterations require a source reference")
            if base_commit is None or _COMMIT_ID.fullmatch(base_commit) is None:
                raise ValueError("base commit must be a full Git object ID")
            readonly = run["mode"] == "research_only"
            if readonly and (source_ref is None or not source_ref.strip()):
                raise ValueError("research-only requires a verified source reference")
            if (
                current is not None
                and not conn.execute(
                    "SELECT 1 FROM iterations i JOIN runs r ON r.id=i.run "
                    "WHERE i.id=? AND i.state='frozen' AND r.workflow_version=3 AND i.git_commit=?",
                    (current, base_commit),
                ).fetchone()
            ):
                raise ConflictError(
                    "workspace base must match a verified frozen parent"
                )
            conn.execute(
                "INSERT INTO iterations(id,run,branch,number,parent,source_ref,base_commit,access,copy_status,state) "
                "SELECT ?,?,?,COALESCE(MAX(number),0)+1,?,?,?,?,?,'reserved' FROM iterations WHERE branch=?",
                (
                    iteration_id,
                    run_id,
                    branch["id"],
                    current,
                    source_ref,
                    base_commit,
                    "readonly" if readonly else "authoring",
                    "readonly" if readonly else "workspace",
                    branch["id"],
                ),
            )
            return iteration_id
        if source_ref is not None or base_commit is not None:
            raise ValueError("workspace inputs require workflow version 3")
        if source_file is None and current is not None:
            source_file = conn.execute(
                "SELECT paper_file FROM iterations WHERE id=?", (current,)
            ).fetchone()[0]
        if run["mode"] == "research_only" and not source_file:
            raise ValueError("research-only requires a source file")
        conn.execute(
            "INSERT INTO iterations(id,run,branch,number,parent,source_file,copy_status,state) "
            "SELECT ?,?,?,COALESCE(MAX(number),0)+1,?,?,?,'reserved' FROM iterations WHERE branch=?",
            (
                iteration_id,
                run_id,
                branch["id"],
                current,
                source_file,
                "readonly" if run["mode"] == "research_only" else "pending",
                branch["id"],
            ),
        )
        return iteration_id

    def activate_workspace(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        iteration_id: str,
        workspace_id: str,
    ) -> None:
        run = self.require_writable_run(run_id)
        if run["workflow_version"] != 3:
            raise ConflictError("workspace activation requires workflow version 3")
        if _WORKSPACE_ID.fullmatch(workspace_id) is None:
            raise ValueError("invalid workspace identifier")
        stored = conn.execute(
            "SELECT state,workspace_id FROM iterations WHERE id=? AND run=?",
            (iteration_id, run_id),
        ).fetchone()
        if stored is None:
            raise ValueError("iteration does not belong to the run")
        if stored["state"] == "working" and stored["workspace_id"] == workspace_id:
            return
        if stored["state"] != "reserved" or stored["workspace_id"] is not None:
            raise ConflictError("only a reserved iteration can activate a workspace")
        conn.execute(
            "UPDATE iterations SET state='working',workspace_id=? WHERE id=?",
            (workspace_id, iteration_id),
        )

    def freeze_iteration(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        iteration_id: str,
        manifest_id: str,
        *,
        git_commit: str | None = None,
    ) -> None:
        run = self.require_writable_run(run_id)
        stored = conn.execute(
            "SELECT i.*,b.head,b.origin,r.mode FROM iterations i JOIN branches b ON b.id=i.branch "
            "JOIN runs r ON r.id=i.run "
            "WHERE i.id=? AND i.run=?",
            (iteration_id, run_id),
        ).fetchone()
        if stored is None:
            raise ValueError("iteration does not belong to the run")
        if stored["state"] == "frozen":
            if stored["manifest"] != manifest_id or git_commit not in (
                None,
                stored["git_commit"],
            ):
                raise ConflictError(
                    "frozen iteration has a different manifest or build"
                )
            return
        if stored["state"] != "working":
            raise ConflictError("only a working iteration can be frozen")
        if (stored["head"] or stored["origin"]) != stored["parent"]:
            raise ConflictError("iteration parent is no longer the current branch head")
        commit = git_commit or stored["git_commit"]
        if run["workflow_version"] == 3:
            if (
                not stored["workspace_id"]
                or not commit
                or _COMMIT_ID.fullmatch(commit) is None
            ):
                raise ConflictError(
                    "freeze requires a workspace and verified Git commit"
                )
        else:
            if stored["mode"] == "research_only":
                allowed_files = {"readonly"}
            elif stored["source_file"] is not None or stored["parent"] is not None:
                allowed_files = {"verified"}
            else:
                allowed_files = {"created", "verified"}
            if not stored["paper_file"] or stored["copy_status"] not in allowed_files:
                raise ConflictError(
                    "iteration has no registered Paper file with the required copy status"
                )
        conn.execute(
            "UPDATE iterations SET state='frozen',manifest=?,git_commit=?,finalized=? WHERE id=?",
            (manifest_id, commit, self.now(), iteration_id),
        )
        conn.execute(
            "UPDATE branches SET head=? WHERE id=?", (iteration_id, stored["branch"])
        )

    @staticmethod
    def reconcile_charges(conn: sqlite3.Connection, run_id: str) -> tuple[int, int]:
        row = conn.execute(
            "SELECT COALESCE(SUM(CASE WHEN c.status='settled' THEN c.actual END),0), "
            "COALESCE(SUM(CASE WHEN c.status IN ('reserved','unknown') THEN c.reserved END),0) "
            "FROM charges c JOIN jobs j ON j.id=c.job WHERE j.run=?",
            (run_id,),
        ).fetchone()
        spent, reserved = row
        conn.execute(
            "UPDATE runs SET spent=?,reserved=? WHERE id=?", (spent, reserved, run_id)
        )
        return spent, reserved

    def backup(
        self, destination: str | Path, *, base: str | Path | None = None
    ) -> Path:
        return self.artifacts.backup(destination, base=base)

    @classmethod
    def restore(
        cls,
        backup_directory: str | Path,
        destination: str | Path,
        *,
        base: str | Path | None = None,
    ) -> Ledger:
        return cls(ArtifactStore.restore(backup_directory, destination, base=base))

    def queue_job(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        step: str,
        owner: str,
        input_doc: str,
        *,
        iteration_id: str | None = None,
        target: str = "",
        input_revision: int | None = None,
        job_id: str | None = None,
        envelope: Mapping[str, Any] | None = None,
    ) -> str:
        from design_loop.models import Envelope

        run = self.require_writable_run(run_id)
        input_revision = (
            run["revision"] + 1 if input_revision is None else input_revision
        )
        key = stable_op_key(run_id, iteration_id, step, target, input_revision)
        stored = conn.execute("SELECT * FROM jobs WHERE op_key=?", (key,)).fetchone()
        if stored is not None:
            if (
                stored["input_doc"] != input_doc
                or stored["owner"] != owner
                or job_id not in (None, stored["id"])
            ):
                raise ConflictError("operation key already belongs to different work")
            if envelope is not None:
                saved = conn.execute(
                    "SELECT d.body FROM messages m JOIN documents d ON d.id=m.payload WHERE m.job=?",
                    (stored["id"],),
                ).fetchone()
                if saved is None or Envelope.model_validate_json(
                    saved["body"]
                ) != Envelope.model_validate(envelope):
                    raise ConflictError(
                        "operation key already belongs to a different message"
                    )
            return stored["id"]
        job_id = job_id or new_id()
        if envelope is None:
            envelope = {
                "version": 1,
                "id": new_id(),
                "correlation": job_id,
                "run": run_id,
                "iteration": iteration_id,
                "sender": "controller",
                "recipient": owner if owner in _JOB_ROLES else "controller",
                "kind": step,
                "input_revision": input_revision,
                "at": self.now(),
                "payload_ref": input_doc,
            }
        message = Envelope.model_validate(envelope)
        if (
            message.run,
            message.iteration,
            message.input_revision,
            message.payload_ref,
            message.kind,
        ) != (
            run_id,
            iteration_id,
            input_revision,
            input_doc,
            step,
        ):
            raise ConflictError("work order envelope does not match the work order")
        if message.sender != "controller" or (
            owner in _JOB_ROLES and message.recipient != owner
        ):
            raise ConflictError(
                "work order envelope does not match the authorized sender and recipient"
            )
        conn.execute(
            "INSERT INTO jobs(id,run,iteration,op_key,owner,status,input_doc) VALUES (?,?,?,?,?,'queued',?)",
            (job_id, run_id, iteration_id, key, owner, input_doc),
        )
        message_doc = self.append_document(
            conn,
            run_id,
            "envelope",
            message.id,
            message.sender,
            message,
            iteration_id=iteration_id,
        )
        conn.execute(
            "INSERT INTO messages(id,job,correlation,sender,recipient,kind,payload,sent) VALUES (?,?,?,?,?,?,?,?)",
            (
                message.id,
                job_id,
                message.correlation,
                message.sender,
                message.recipient,
                message.kind,
                message_doc,
                self.now(),
            ),
        )
        return job_id

    def _job(self, conn: sqlite3.Connection, run_id: str, job_id: str) -> sqlite3.Row:
        self.require_writable_run(run_id)
        job = conn.execute(
            "SELECT * FROM jobs WHERE id=? AND run=?", (job_id, run_id)
        ).fetchone()
        if job is None:
            raise ValueError("job does not belong to the run")
        return job

    def claim_job(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        job_id: str,
        owner: str,
        *,
        seconds: float = 120,
        max_attempts: int | None = None,
    ) -> sqlite3.Row:
        job = self._job(conn, run_id, job_id)
        if job["owner"] != owner:
            raise LeaseError("only the assigned owner can claim this job")
        if self.get_run(run_id)["status"] != "RUNNING":
            raise ConflictError("run must be running to dispatch work")
        if seconds <= 0:
            raise ValueError("lease duration must be positive")
        if job["status"] not in {"queued", "retry_pending"}:
            raise ConflictError(f"job is {job['status']} and is not ready")
        if job["retry_at"] is not None and job["retry_at"] > self.now():
            raise ConflictError("job retry deadline has not arrived")
        if max_attempts is not None and job["attempt"] >= max_attempts:
            raise ConflictError("job retry limit reached")
        effect = conn.execute(
            "SELECT status FROM effects WHERE job=?", (job_id,)
        ).fetchone()
        if effect is not None and effect["status"] != "absent":
            raise ConflictError("job effect must be reconciled before dispatch")
        conn.execute(
            "UPDATE jobs SET status='leased',attempt=attempt+1,lease_until=?,retry_at=NULL WHERE id=?",
            (self.now(offset_seconds=seconds), job_id),
        )
        return self._job(conn, run_id, job_id)

    def renew_job(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        job_id: str,
        owner: str,
        attempt: int,
        *,
        seconds: float = 120,
    ) -> None:
        if seconds <= 0:
            raise ValueError("lease duration must be positive")
        job = self._job(conn, run_id, job_id)
        if not self._owns_job(job, owner, attempt):
            raise LeaseError("job attempt is expired or superseded")
        conn.execute(
            "UPDATE jobs SET lease_until=? WHERE id=?",
            (self.now(offset_seconds=seconds), job_id),
        )

    def _owns_job(self, job: sqlite3.Row, owner: str, attempt: int) -> bool:
        return (
            job["owner"] == owner
            and job["attempt"] == attempt
            and job["status"] == "leased"
            and job["lease_until"] is not None
            and job["lease_until"] > self.now()
        )

    def _finish_accepted(
        self,
        conn: sqlite3.Connection,
        job: sqlite3.Row,
        output_doc: str | None,
        receipt: Any,
    ) -> None:
        conn.execute(
            "INSERT INTO job_replies(job,attempt,owner,output_doc,receipt,accepted,at) VALUES (?,?,?,?,?,1,?)",
            (
                job["id"],
                job["attempt"],
                job["owner"],
                output_doc,
                json_data(receipt) if receipt is not None else None,
                self.now(),
            ),
        )
        conn.execute(
            "UPDATE jobs SET status='completed',output_doc=?,lease_until=NULL,retry_at=NULL,error=NULL WHERE id=?",
            (output_doc, job["id"]),
        )
        conn.execute(
            "UPDATE messages SET ack=? WHERE job=? AND ack IS NULL",
            (self.now(), job["id"]),
        )

    def finish_job(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        job_id: str,
        owner: str,
        attempt: int,
        *,
        output_doc: str | None = None,
        receipt: Any = None,
    ) -> bool:
        job = self._job(conn, run_id, job_id)
        if job["owner"] != owner:
            raise LeaseError("job owner does not match")
        if type(attempt) is not int or not 0 < attempt <= job["attempt"]:
            raise ConflictError("reply attempt was never issued for this job")
        if (
            output_doc is not None
            and conn.execute(
                "SELECT 1 FROM documents WHERE id=? AND run=?",
                (output_doc, run_id),
            ).fetchone()
            is None
        ):
            raise ConflictError("job output does not belong to the run")
        if not self._owns_job(job, owner, attempt):
            conn.execute(
                "INSERT INTO job_replies(job,attempt,owner,output_doc,receipt,accepted,at) VALUES (?,?,?,?,?,0,?)",
                (
                    job_id,
                    attempt,
                    owner,
                    output_doc,
                    json_data(receipt) if receipt is not None else None,
                    self.now(),
                ),
            )
            return False
        effect = conn.execute("SELECT * FROM effects WHERE job=?", (job_id,)).fetchone()
        if effect is not None:
            if (
                effect["status"] != "pending"
                or effect["attempt"] != attempt
                or receipt is None
            ):
                raise ConflictError(
                    "successful effect requires a receipt for the current attempt"
                )
            self.resolve_effect(
                conn, run_id, job_id, outcome="applied", receipt=receipt
            )
        self._finish_accepted(conn, job, output_doc, receipt)
        return True

    def finish_reconciled_job(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        job_id: str,
        *,
        output_doc: str | None = None,
    ) -> None:
        job = self._job(conn, run_id, job_id)
        if job["status"] == "completed":
            if output_doc is None or output_doc == job["output_doc"]:
                return
            raise ConflictError("job already completed with different evidence")
        if job["status"] not in {"reconcile", "blocked"}:
            raise ConflictError("job does not need reconciliation")
        effect = conn.execute("SELECT * FROM effects WHERE job=?", (job_id,)).fetchone()
        if effect is None or effect["status"] != "applied":
            raise ConflictError("job has no verified external receipt")
        self._finish_accepted(conn, job, output_doc, json.loads(effect["receipt"]))

    def retry_job(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        job_id: str,
        *,
        error: str,
        delay_seconds: float = 0,
        attempt: int | None = None,
    ) -> None:
        job = self._job(conn, run_id, job_id)
        if delay_seconds < 0:
            raise ValueError("retry delay cannot be negative")
        if job["status"] in {"completed", "cancelled"} or (
            attempt is not None and job["attempt"] != attempt
        ):
            raise ConflictError("job cannot be retried from this attempt")
        if (
            job["status"] == "leased"
            and attempt is None
            and job["lease_until"] > self.now()
        ):
            raise LeaseError(
                "unexpired job lease must be released by its current attempt"
            )
        if job["status"] == "leased":
            conn.execute(
                "UPDATE charges SET status='unknown' WHERE job=? AND status='reserved'",
                (job_id,),
            )
        effect = conn.execute(
            "SELECT status FROM effects WHERE job=?", (job_id,)
        ).fetchone()
        if effect is not None and effect["status"] != "absent":
            if effect["status"] == "pending":
                self.resolve_effect(conn, run_id, job_id, outcome="unknown")
            conn.execute(
                "UPDATE jobs SET status='reconcile',error=?,lease_until=NULL,retry_at=NULL WHERE id=?",
                (error, job_id),
            )
            return
        conn.execute(
            "UPDATE jobs SET status='retry_pending',error=?,lease_until=NULL,retry_at=? WHERE id=?",
            (error, self.now(offset_seconds=delay_seconds), job_id),
        )

    def recover_jobs(
        self, conn: sqlite3.Connection, run_id: str, *, force: bool = False
    ) -> list[str]:
        """Fence abandoned attempts and hold external writes until their receipts are reconciled."""
        self.require_writable_run(run_id)
        jobs = conn.execute(
            "SELECT id,attempt FROM jobs WHERE run=? AND status='leased' AND (? OR lease_until<=?)",
            (run_id, force, self.now()),
        ).fetchall()
        for job in jobs:
            self.retry_job(
                conn,
                run_id,
                job["id"],
                attempt=job["attempt"],
                error="worker lease interrupted",
            )
        return [job["id"] for job in jobs]

    def begin_effect(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        job_id: str,
        attempt: int,
        *,
        kind: str,
        target: str,
        intent: Any,
    ) -> sqlite3.Row:
        job = self._job(conn, run_id, job_id)
        if not self._owns_job(job, job["owner"], attempt):
            raise LeaseError("external effect requires the current leased attempt")
        stored = conn.execute("SELECT * FROM effects WHERE job=?", (job_id,)).fetchone()
        encoded = json_data(intent)
        if stored is not None:
            if (stored["kind"], stored["target"], stored["intent"]) != (
                kind,
                target,
                encoded,
            ):
                raise ConflictError("external effect intent changed")
            if stored["status"] != "absent":
                raise ConflictError("external effect must be reconciled before retry")
            if attempt <= stored["attempt"]:
                raise ConflictError(
                    "a new job attempt is required to retry an external effect"
                )
        at = self.now()
        conn.execute(
            "INSERT INTO effects VALUES (?,?,?,?,?,'pending',NULL,?,?) "
            "ON CONFLICT(job) DO UPDATE SET attempt=excluded.attempt,status='pending',receipt=NULL,updated=excluded.updated",
            (job_id, kind, target, encoded, attempt, at, at),
        )
        conn.execute(
            "INSERT INTO effect_history(job,attempt,status,at) VALUES (?,?,'pending',?)",
            (job_id, attempt, at),
        )
        return conn.execute("SELECT * FROM effects WHERE job=?", (job_id,)).fetchone()

    def resolve_effect(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        job_id: str,
        *,
        outcome: str,
        receipt: Any = None,
    ) -> None:
        self._job(conn, run_id, job_id)
        stored = conn.execute("SELECT * FROM effects WHERE job=?", (job_id,)).fetchone()
        if stored is None:
            raise ValueError("job has no external effect to reconcile")
        if outcome not in {"applied", "absent", "unknown"}:
            raise ValueError("invalid external effect outcome")
        if outcome != "unknown" and receipt is None:
            raise ValueError("effect reconciliation requires evidence")
        encoded = json_data(receipt) if receipt is not None else None
        if stored["status"] == outcome and stored["receipt"] == encoded:
            return
        if stored["status"] in {"applied", "absent"}:
            raise ConflictError("effect is already reconciled for this attempt")
        at = self.now()
        conn.execute(
            "UPDATE effects SET status=?,receipt=?,updated=? WHERE job=?",
            (outcome, encoded, at, job_id),
        )
        conn.execute(
            "INSERT INTO effect_history(job,attempt,status,receipt,at) VALUES (?,?,?,?,?)",
            (job_id, stored["attempt"], outcome, encoded, at),
        )
