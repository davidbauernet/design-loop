"""Atomic project artifacts and verified, portable project backups."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from hashlib import file_digest, sha256
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile, mkdtemp
from typing import TYPE_CHECKING
from uuid import uuid4

from .errors import ConflictError, IntegrityError, LeaseError

if TYPE_CHECKING:
    from .ledger import Ledger


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _project_path(root: Path, path: str | Path) -> tuple[str, Path]:
    name = PurePosixPath(path)
    if (
        name.is_absolute()
        or not name.parts
        or ".." in name.parts
        or "\\" in str(path)
        or name.parts[0]
        in {
            "ledger.sqlite",
            "ledger.sqlite-wal",
            "ledger.sqlite-shm",
            "artifact-index.json",
        }
    ):
        raise ValueError("artifact path must be project-relative")
    candidate = root.joinpath(*name.parts)
    current = root
    for part in name.parts:
        current /= part
        if current.is_symlink():
            raise IntegrityError(f"project path contains a symbolic link: {name}")
    return name.as_posix(), candidate


def _check_database(conn: sqlite3.Connection) -> None:
    if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise IntegrityError("SQLite integrity check failed")
    if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise IntegrityError("SQLite foreign key check failed")


def _index(conn: sqlite3.Connection) -> list[dict]:
    return [
        dict(row)
        for row in conn.execute(
            "SELECT a.*,x.at AS expired_at FROM artifacts a "
            "LEFT JOIN artifact_expirations x ON x.artifact=a.id ORDER BY a.path",
        )
    ]


def _verified_copy(source: Path, destination: Path, expected: str | None = None) -> str:
    if not source.is_file() or source.is_symlink():
        raise IntegrityError(
            f"backup source is missing or not a regular file: {source.name}"
        )
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    shutil.copyfile(source, destination)
    digest = _digest(destination)
    if expected is None:
        expected = _digest(source)
    if digest != expected:
        raise IntegrityError(f"file changed or failed its digest check: {source.name}")
    return digest


def _fresh_directory(path: str | Path) -> Path:
    candidate = Path(path)
    if candidate.exists() or candidate.is_symlink():
        raise ConflictError(f"destination already exists: {candidate}")
    candidate.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    return candidate.resolve()


class ArtifactStore:
    def __init__(self, ledger: Ledger):
        self.ledger = ledger

    def resolve(self, path: str | Path) -> Path:
        return _project_path(self.ledger.root, path)[1]

    def write(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        kind: str,
        path: str | Path,
        data: bytes | str,
        *,
        iteration_id: str | None = None,
        expires: str | datetime | None = None,
    ) -> str:
        relative, target = _project_path(self.ledger.root, path)
        if isinstance(data, str):
            data = data.encode("utf-8")
        digest = sha256(data).hexdigest()
        registered = conn.execute(
            "SELECT a.digest, x.artifact AS expired FROM artifacts a "
            "LEFT JOIN artifact_expirations x ON x.artifact=a.id WHERE a.path=?",
            (relative,),
        ).fetchone()
        if registered is not None:
            if registered["expired"] is not None or registered["digest"] != digest:
                raise ConflictError(
                    f"artifact path already belongs to a different record: {relative}"
                )
            if not target.is_file():
                raise IntegrityError(f"registered artifact is missing: {relative}")
        if target.exists():
            if not target.is_file() or _digest(target) != digest:
                raise ConflictError(
                    f"artifact already exists with different content: {relative}"
                )
        else:
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            temporary = None
            try:
                with NamedTemporaryFile(
                    dir=target.parent, prefix=f".{target.name}.", delete=False
                ) as stream:
                    temporary = Path(stream.name)
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                if _digest(temporary) != digest:
                    raise IntegrityError(
                        f"temporary artifact failed its digest check: {relative}"
                    )
                temporary.replace(target)
                directory = os.open(target.parent, os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
        return self.register(
            conn,
            run_id,
            kind,
            relative,
            iteration_id=iteration_id,
            expires=expires,
            digest=digest,
        )

    def register(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        kind: str,
        path: str | Path,
        *,
        iteration_id: str | None = None,
        expires: str | datetime | None = None,
        digest: str | None = None,
    ) -> str:
        relative, target = _project_path(self.ledger.root, path)
        if not target.is_file():
            raise IntegrityError(f"artifact file is missing: {relative}")
        computed = _digest(target)
        if digest is not None and computed != digest:
            raise IntegrityError(f"artifact digest mismatch: {relative}")
        if isinstance(expires, str):
            expires = datetime.fromisoformat(expires)
        if expires is not None:
            if expires.utcoffset() is None:
                raise ValueError("artifact expiry must be timezone-aware")
            expires = expires.astimezone(UTC).isoformat(timespec="microseconds")
        stored = conn.execute(
            "SELECT a.*,x.at AS expired_at FROM artifacts a LEFT JOIN artifact_expirations x ON x.artifact=a.id "
            "WHERE a.path=?",
            (relative,),
        ).fetchone()
        if stored is not None:
            if (
                stored["run"],
                stored["iteration"],
                stored["kind"],
                stored["digest"],
                stored["expires"],
            ) != (run_id, iteration_id, kind, computed, expires) or stored[
                "expired_at"
            ] is not None:
                raise ConflictError(
                    f"artifact path already belongs to a different record: {relative}"
                )
            return stored["id"]
        artifact_id = str(uuid4())
        conn.execute(
            "INSERT INTO artifacts VALUES (?,?,?,?,?,?,?)",
            (artifact_id, run_id, iteration_id, kind, relative, computed, expires),
        )
        return artifact_id

    def verify(self, *, run_id: str | None = None) -> list[str]:
        verified = []
        for entry in _index(self.ledger.conn):
            if entry["expired_at"] is not None or (
                run_id is not None and entry["run"] != run_id
            ):
                continue
            target = self.resolve(entry["path"])
            if not target.is_file() or _digest(target) != entry["digest"]:
                raise IntegrityError(f"artifact missing or corrupted: {entry['path']}")
            verified.append(entry["path"])
        return verified

    def purge_expired(self, project_id: str, token: str) -> list[str]:
        """Record retirement before unlinking; resume interrupted unlinks safely."""
        with self.ledger.transaction() as conn:
            self.ledger._check_lease(project_id, token)
            at = self.ledger.now()
            conn.execute(
                "INSERT OR IGNORE INTO artifact_expirations SELECT a.id,? FROM artifacts a "
                "JOIN runs r ON r.id=a.run JOIN branches b ON b.id=r.branch WHERE b.project=? AND a.expires<=?",
                (at, project_id, at),
            )
            retired = conn.execute(
                "SELECT a.path FROM artifacts a JOIN artifact_expirations x ON x.artifact=a.id "
                "JOIN runs r ON r.id=a.run JOIN branches b ON b.id=r.branch WHERE b.project=?",
                (project_id,),
            ).fetchall()
            self.ledger._check_lease(project_id, token)
        removed = []
        for row in retired:
            target = self.resolve(row["path"])
            if target.exists():
                target.unlink()
                removed.append(row["path"])
        return removed

    def backup(self, destination: str | Path) -> Path:
        destination = _fresh_directory(destination)
        if destination.is_relative_to(self.ledger.root):
            raise ValueError("backup destination must be outside the project")
        if self.ledger.conn.in_transaction:
            raise ConflictError("backup requires a committed checkpoint")
        temp = Path(mkdtemp(prefix=f".{destination.name}.", dir=destination.parent))
        try:
            with self.ledger.transaction() as lock:
                active = lock.execute(
                    "SELECT 1 FROM controller_leases WHERE expires>?",
                    (self.ledger.now(),),
                ).fetchone()
                if active is not None:
                    raise LeaseError("backup requires a stopped controller checkpoint")
                self._copy_checkpoint(temp)
            temp.rename(destination)
            return destination
        finally:
            if temp.exists():
                shutil.rmtree(temp)

    def _copy_checkpoint(self, temp: Path) -> None:
        backup_db = temp / "ledger.sqlite"
        with (
            closing(
                sqlite3.connect(f"{self.ledger.path.as_uri()}?mode=ro", uri=True)
            ) as source_db,
            closing(sqlite3.connect(backup_db)) as conn,
        ):
            conn.row_factory = sqlite3.Row
            source_db.backup(conn)
            _check_database(conn)
            conn.execute("DELETE FROM controller_leases")
            conn.execute(
                "INSERT INTO controller_leases SELECT id,?,'1970-01-01T00:00:00.000000+00:00' FROM projects",
                (str(uuid4()),),
            )
            conn.commit()
            artifacts = _index(conn)
        files = {}
        retired = set()
        for entry in artifacts:
            name = entry["path"]
            if entry["expired_at"] is not None:
                retired.add(name)
                continue
            files[name] = _verified_copy(
                self.resolve(name), _project_path(temp, name)[1], entry["digest"]
            )

        for directory in ("runs", "prototype", "paper", "receipts"):
            source_root = self.resolve(directory)
            for source in sorted(source_root.rglob("*")):
                if source.is_symlink():
                    raise IntegrityError(
                        f"backup refuses symbolic links: {source.name}"
                    )
                if not source.is_file():
                    continue
                name = source.relative_to(self.ledger.root).as_posix()
                if name not in files and name not in retired:
                    files[name] = _verified_copy(source, _project_path(temp, name)[1])
        for name in ("index.html", "project.json"):
            if (
                self.resolve(name).exists()
                and name not in files
                and name not in retired
            ):
                files[name] = _verified_copy(self.resolve(name), temp / name)
        index = {
            "schema_version": 1,
            "database_digest": _digest(backup_db),
            "artifacts": artifacts,
            "files": files,
        }
        (temp / "artifact-index.json").write_text(
            json.dumps(index, sort_keys=True), encoding="utf-8"
        )

    @staticmethod
    def restore(backup_directory: str | Path, destination: str | Path) -> Path:
        source = Path(backup_directory).resolve()
        target = _fresh_directory(destination)
        if target.is_relative_to(source):
            raise ValueError("restored project must be outside the backup")
        temp = Path(mkdtemp(prefix=f".{target.name}.", dir=target.parent))
        try:
            index_file = source / "artifact-index.json"
            if not index_file.is_file() or index_file.is_symlink():
                raise IntegrityError("backup artifact index is missing")
            try:
                index = json.loads(index_file.read_text(encoding="utf-8"))
                if index["schema_version"] != 1 or not isinstance(index["files"], dict):
                    raise IntegrityError("unsupported backup artifact index")
                _verified_copy(
                    source / "ledger.sqlite",
                    temp / "ledger.sqlite",
                    index["database_digest"],
                )
                for name, digest in index["files"].items():
                    if not isinstance(digest, str) or len(digest) != 64:
                        raise IntegrityError("backup index has an invalid file digest")
                    _verified_copy(
                        _project_path(source, name)[1],
                        _project_path(temp, name)[1],
                        digest,
                    )
                conn = sqlite3.connect(temp / "ledger.sqlite")
                conn.row_factory = sqlite3.Row
                try:
                    _check_database(conn)
                    artifacts = _index(conn)
                finally:
                    conn.close()
                if artifacts != index["artifacts"]:
                    raise IntegrityError(
                        "backup artifact index differs from the ledger"
                    )
                for artifact in artifacts:
                    stored_digest = index["files"].get(artifact["path"])
                    required_digest = (
                        artifact["digest"] if artifact["expired_at"] is None else None
                    )
                    if stored_digest != required_digest:
                        raise IntegrityError(
                            f"backup artifact failed its manifest check: {artifact['path']}"
                        )
            except (KeyError, TypeError, ValueError, sqlite3.DatabaseError) as exc:
                raise IntegrityError("invalid backup index or database") from exc
            temp.rename(target)
            return target
        finally:
            if temp.exists():
                shutil.rmtree(temp)
