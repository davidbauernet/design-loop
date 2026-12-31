"""Atomic project artifacts and verified, portable project backups."""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import stat
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from hashlib import file_digest, sha256
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile, mkdtemp
from typing import TYPE_CHECKING
from uuid import uuid4

from .errors import ConflictError, IntegrityError, LeaseError

if TYPE_CHECKING:
    from .ledger import Ledger


_SHA256 = re.compile(r"[0-9a-f]{64}")
_CHECKPOINT_DIRS = ("runs", "prototype", "repository", "paper", "receipts")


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


@contextmanager
def _backup_input(path: Path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        raise IntegrityError(
            f"could not open regular backup file: {path.name}"
        ) from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise IntegrityError(f"backup requires a single regular file: {path.name}")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            yield stream
    finally:
        os.close(fd)


def _verified_copy(source: Path, destination: Path, expected: str | None = None) -> str:
    with _backup_input(source) as original:
        destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with destination.open("xb") as copy:
            shutil.copyfileobj(original, copy)
        digest = _digest(destination)
        if expected is None:
            original.seek(0)
            expected = file_digest(original, "sha256").hexdigest()
    if digest != expected:
        raise IntegrityError(f"file changed or failed its digest check: {source.name}")
    return digest


def _inventory(directory: Path):
    if not directory.exists() and not directory.is_symlink():
        return
    if not stat.S_ISDIR(directory.lstat().st_mode):
        raise IntegrityError(f"backup requires a regular directory: {directory.name}")
    for path in sorted(directory.rglob("*")):
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise IntegrityError(f"backup requires a single regular file: {path.name}")
        yield path


def _unique_json_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise IntegrityError(f"backup index has a duplicate key: {key}")
        value[key] = item
    return value


def _workspace_repository_required(conn: sqlite3.Connection) -> bool:
    return (
        conn.execute("PRAGMA user_version").fetchone()[0] >= 4
        and conn.execute(
            "SELECT 1 FROM runs WHERE workflow_version=3 LIMIT 1"
        ).fetchone()
        is not None
    )


def _validate_workspace_repository(root: Path, *, required: bool) -> Path | None:
    repo = _project_path(root, "repository")[1]
    if not repo.exists() and not required:
        return None
    metadata = _project_path(root, "repository/.git")[1]
    for directory in (metadata, metadata / "objects", metadata / "refs"):
        if directory.is_symlink() or not directory.is_dir():
            raise IntegrityError(
                "backup requires a complete, standalone workspace repository"
            )
    for name in ("HEAD", "config"):
        with _backup_input(metadata / name):
            pass
    for path in (
        "commondir",
        "gitdir",
        "worktrees",
        "objects/info/alternates",
        "objects/info/http-alternates",
    ):
        marker = _project_path(metadata, path)[1]
        if marker.exists():
            raise IntegrityError(f"backup refuses Git repository indirection: {path}")
    if any(metadata.rglob("*.lock")):
        raise IntegrityError("backup refuses a locked workspace repository")
    return metadata


def _restore_git_directories(root: Path) -> None:
    # A Git repository may have every ref packed, leaving refs/ empty.
    metadata = _project_path(root, "repository/.git")[1]
    if metadata.is_dir():
        for name in ("refs", "objects"):
            directory = metadata / name
            if directory.exists() and not directory.is_dir():
                raise IntegrityError(f"backup requires a Git {name} directory")
            directory.mkdir(mode=0o700, exist_ok=True)


def _fresh_directory(path: str | Path) -> Path:
    candidate = Path(path)
    if candidate.exists() or candidate.is_symlink():
        raise ConflictError(f"destination already exists: {candidate}")
    candidate.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    return candidate.resolve()


def _base_index(directory: Path) -> tuple[str, dict[str, str]]:
    """Pin the exact, standalone checkpoint. Never follow a path from a manifest."""
    with _backup_input(directory / "artifact-index.json") as stream:
        data = stream.read()
    try:
        index = json.loads(data, object_pairs_hook=_unique_json_object)
        if index["schema_version"] != 1 or not isinstance(index["files"], dict):
            raise IntegrityError("expected a standalone base checkpoint")
        return sha256(data).hexdigest(), index["files"]
    except (KeyError, TypeError, ValueError) as exc:
        raise IntegrityError("invalid base checkpoint index") from exc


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

    def backup(
        self, destination: str | Path, *, base: str | Path | None = None
    ) -> Path:
        destination = _fresh_directory(destination)
        if destination.is_relative_to(self.ledger.root):
            raise ValueError("backup destination must be outside the project")
        base_root = Path(base).resolve() if base is not None else None
        if base_root is not None and destination.is_relative_to(base_root):
            raise ValueError("backup destination must be outside the base checkpoint")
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
                self._copy_checkpoint(temp, base_root)
            temp.rename(destination)
            return destination
        finally:
            if temp.exists():
                shutil.rmtree(temp)

    def _copy_checkpoint(self, temp: Path, base: Path | None = None) -> None:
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
            repo_required = _workspace_repository_required(conn)
        _validate_workspace_repository(self.ledger.root, required=repo_required)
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

        for directory in _CHECKPOINT_DIRS:
            source_root = self.resolve(directory)
            for source in _inventory(source_root):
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
        _restore_git_directories(temp)
        _validate_workspace_repository(temp, required=repo_required)
        index = {
            "schema_version": 1,
            "database_digest": _digest(backup_db),
            "artifacts": artifacts,
            "files": files,
        }
        if base is not None:
            # Keep the complete inventory and the new SQLite snapshot. An unchanged
            # file has exactly one source, selected by both relative path and digest.
            base_digest, original = _base_index(base)
            for name, digest in files.items():
                if original.get(name) == digest:
                    with _backup_input(_project_path(base, name)[1]) as stream:
                        if file_digest(stream, "sha256").hexdigest() != digest:
                            raise IntegrityError(f"base checkpoint changed: {name}")
                    (temp / name).unlink()
            index.update(schema_version=2, base_index_sha256=base_digest)
        (temp / "artifact-index.json").write_text(
            json.dumps(index, sort_keys=True), encoding="utf-8"
        )

    @staticmethod
    def restore(
        backup_directory: str | Path,
        destination: str | Path,
        *,
        base: str | Path | None = None,
    ) -> Path:
        source = Path(backup_directory).resolve()
        target = _fresh_directory(destination)
        base_root = Path(base).resolve() if base is not None else None
        if target.is_relative_to(source) or (
            base_root is not None and target.is_relative_to(base_root)
        ):
            raise ValueError("restored project must be outside the backup")
        temp = Path(mkdtemp(prefix=f".{target.name}.", dir=target.parent))
        try:
            index_file = source / "artifact-index.json"
            try:
                with _backup_input(index_file) as manifest:
                    index = json.load(manifest, object_pairs_hook=_unique_json_object)
                if index["schema_version"] not in (1, 2) or not isinstance(
                    index["files"], dict
                ):
                    raise IntegrityError("unsupported backup artifact index")
                original = {}
                if index["schema_version"] == 2:
                    if base_root is None:
                        raise IntegrityError(
                            "participant evidence requires its base checkpoint"
                        )
                    base_digest, original = _base_index(base_root)
                    if index["base_index_sha256"] != base_digest:
                        raise IntegrityError("base checkpoint digest mismatch")
                database_digest = index["database_digest"]
                if not isinstance(database_digest, str) or not _SHA256.fullmatch(
                    database_digest
                ):
                    raise IntegrityError("backup index has an invalid database digest")
                paths = {"ledger.sqlite", "artifact-index.json"}
                for name, digest in index["files"].items():
                    canonical, _ = _project_path(source, name)
                    if (
                        canonical != name
                        or not isinstance(digest, str)
                        or not _SHA256.fullmatch(digest)
                    ):
                        raise IntegrityError(
                            "backup index has an invalid path or file digest"
                        )
                    if original.get(name) != digest:
                        paths.add(name)
                if {
                    path.relative_to(source).as_posix() for path in _inventory(source)
                } != paths:
                    raise IntegrityError("backup files differ from the inventory")
                _verified_copy(
                    source / "ledger.sqlite",
                    temp / "ledger.sqlite",
                    database_digest,
                )
                for name, digest in index["files"].items():
                    _verified_copy(
                        _project_path(source if name in paths else base_root, name)[1],
                        _project_path(temp, name)[1],
                        digest,
                    )
                conn = sqlite3.connect(temp / "ledger.sqlite")
                conn.row_factory = sqlite3.Row
                try:
                    _check_database(conn)
                    artifacts = _index(conn)
                    repo_required = _workspace_repository_required(conn)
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
                _restore_git_directories(temp)
                _validate_workspace_repository(temp, required=repo_required)
            except (KeyError, TypeError, ValueError, sqlite3.DatabaseError) as exc:
                raise IntegrityError("invalid backup index or database") from exc
            temp.rename(target)
            return target
        finally:
            if temp.exists():
                shutil.rmtree(temp)
