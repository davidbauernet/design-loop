"""Compile the authorized Penny fixture and stage its immutable candidate."""

from __future__ import annotations

import json
import os
import platform
import stat
import subprocess
from hashlib import file_digest, sha256
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import Literal

from ..storage import ConflictError
from . import build
from . import penny_workspace as penny

MARKER = penny.CANDIDATE_MARKER
REF_PREFIX = penny.CANDIDATE_PREFIX
# SHA-256 of the reviewed Phase 4 fixture's path -> SHA-256 inventory. A
# descendant must never compile new host code, even if the template changes.
REVIEWED_SOURCE = "faa75a207132a963676d8941fdea49196afb8c1ca562ac5b36b2ac57d17832f4"
MAX_MANIFEST_BYTES = 1024 * 1024
FILES = {
    "dist",
    "reference",
    "account.json",
    "package-lock.json",
    "environment.json",
    "inputs.json",
    "candidate.json",
}
BINDINGS = (
    "base_commit",
    "design_ref",
    "spec_ref",
    "design_digest",
    "specification_digest",
    "fault",
    "repair_of",
)


def _json(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def _digest(value: bytes) -> str:
    return sha256(value).hexdigest()


def _read(path: Path) -> bytes:
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ConflictError(f"candidate {path.name} is not a regular file")
        data = stream.read(MAX_MANIFEST_BYTES + 1)
    if len(data) > MAX_MANIFEST_BYTES:
        raise ConflictError(f"candidate {path.name} exceeds the size limit")
    return data


def _blob(repo: Path, object_ref: str) -> bytes:
    return subprocess.run(
        ["git", "--no-replace-objects", "cat-file", "blob", object_ref],
        cwd=repo,
        env=build.clean_env(),
        capture_output=True,
        timeout=10,
        check=True,
    ).stdout


def _paths(root: Path, folder: Path) -> tuple[Path, Path]:
    root = root.resolve(strict=True)
    target = Path(os.path.abspath(folder))
    if not target.is_relative_to(root) or target == root or target.resolve() != target:
        raise ValueError("candidate must be in a regular private project directory")
    if target.relative_to(root).parts[0] in {"repository", "prototype"}:
        raise ValueError("candidate artifacts cannot be written into Git worktrees")
    return root, target


def _base(root: Path, commit: str) -> Path:
    repo = penny.verify_base(root, commit)
    if build._git_ref(repo, penny.LEGACY_REF) == commit:
        raise ConflictError("workspace is not the expanded Edit Profile fixture")
    return repo


def _inputs(
    base_commit, design_ref, spec_ref, design_digest, interaction_spec, fault, repair_of
):
    if not build.HEX.fullmatch(base_commit) or (
        repair_of is not None and not build.HEX.fullmatch(repair_of)
    ):
        raise ValueError("invalid workspace commit")
    if fault not in {"", "displacement"} or (repair_of and fault):
        raise ValueError("unsupported Penny candidate fault")
    if not design_ref or not spec_ref or not isinstance(interaction_spec, dict):
        raise ValueError("candidate requires pinned design and interaction references")
    if len(design_digest) != 64 or not build.HEX.fullmatch(design_digest):
        raise ValueError("invalid approved design digest")
    result = {
        "version": 1,
        "source": penny.SOURCE,
        "base_commit": base_commit,
        "design_ref": design_ref,
        "spec_ref": spec_ref,
        "design_digest": design_digest,
        "specification_digest": _digest(_json(interaction_spec)),
        "interaction_spec": interaction_spec,
        "fault": fault,
        "repair_of": repair_of,
    }
    if len(_json(result)) > MAX_MANIFEST_BYTES:
        raise ValueError("candidate input manifest exceeds the size limit")
    return result


def _materialize(repo: Path, commit: str, work: Path) -> dict[str, str]:
    """Materialize Git blobs without a checkout or its filters."""
    work.mkdir()
    tree = build._git(repo, "--no-replace-objects", "ls-tree", "-rz", commit)
    fingerprints = {}
    for entry in tree.split("\0"):
        if not entry:
            continue
        metadata, name = entry.split("\t", 1)
        mode, kind, oid = metadata.split()
        path = PurePosixPath(name)
        if (
            mode != "100644"
            or kind != "blob"
            or not build.HEX.fullmatch(oid)
            or path.is_absolute()
            or any(part.startswith(".") for part in path.parts)
            or path.as_posix() != name
            or any(ord(char) < 32 for char in name)
            or "\\" in name
        ):
            raise ConflictError("workspace snapshot contains an unsafe entry")
        data = _blob(repo, oid)
        dest = work.joinpath(*path.parts)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("xb") as stream:
            stream.write(data)
        fingerprints[name] = _digest(data)
    return fingerprints


def _dependency_digest(dependencies: Path) -> str:
    """Hash installed bytes and the relative executable links created by npm."""
    if dependencies.is_symlink() or not dependencies.is_dir():
        raise ConflictError("expected a regular dependency directory")
    inventory = {}
    for path in dependencies.rglob("*"):
        mode = path.lstat().st_mode
        name = path.relative_to(dependencies).as_posix()
        if stat.S_ISREG(mode):
            with path.open("rb") as stream:
                inventory[name] = file_digest(stream, "sha256").hexdigest()
        elif stat.S_ISLNK(mode):
            target = path.readlink()
            if (
                path.parent.name != ".bin"
                or target.is_absolute()
                or not path.resolve(strict=True).is_relative_to(dependencies)
                or not path.is_file()
            ):
                raise ConflictError("unsafe installed dependency link")
            inventory[name] = {"link": target.as_posix()}
        elif not stat.S_ISDIR(mode):
            raise ConflictError("unsupported installed dependency entry")
    return _digest(_json(inventory))


def _environment(work: Path, fault: str, edition: int) -> dict:
    dependencies = build.TEMPLATE / "node_modules"
    if (
        not (dependencies / "typescript/bin/tsc").is_file()
        or not (dependencies / "vite/bin/vite.js").is_file()
    ):
        raise ValueError("install the reviewed Penny dependency lock before building")
    locked = json.loads(_read(work / "package-lock.json"))["packages"]
    installed = json.loads(_read(dependencies / ".package-lock.json"))["packages"]
    for name, package in installed.items():
        if name not in locked or any(
            package.get(key) != locked[name].get(key)
            for key in ("version", "resolved", "integrity")
        ):
            raise ConflictError("installed dependencies differ from the workspace lock")
    for name in ("react", "react-dom", "react-router-dom", "typescript", "vite"):
        key = f"node_modules/{name}"
        if installed.get(key, {}).get("version") != locked[key]["version"]:
            raise ConflictError("missing or changed reviewed build dependency")
    return {
        "os": platform.system(),
        "machine": platform.machine(),
        "node": build.execute(["node", "--version"], work),
        "npm": build.execute(["npm", "--version"], work),
        "installed_lock_digest": _digest(_json(installed)),
        "dependency_digest": _dependency_digest(dependencies),
        "settings": {"PENNY_VERSION": str(edition), "PENNY_FAULT": fault},
    }


def _compile(work: Path, scratch: Path, environment: dict) -> None:
    (work / "node_modules").symlink_to(
        build.TEMPLATE / "node_modules", target_is_directory=True
    )
    build.execute(
        [
            "prlimit",
            "--cpu=90",
            "--fsize=134217728",
            "--",
            "npm",
            "run",
            "build",
            "--",
            "--configLoader",
            "runner",
        ],
        work,
        env=build.clean_env()
        | {
            "HOME": str(scratch),
            "TMPDIR": str(scratch),
            "npm_config_offline": "true",
            "NODE_OPTIONS": "--max-old-space-size=1536",
        }
        | environment["settings"],
    )


def _product(source: dict, inputs: dict, fixture: str, edition: int = 1) -> str:
    relevant = {
        name: digest
        for name, digest in source.items()
        if name != "design/canvas.json" and not name.startswith("reference/")
    }
    spec = inputs["interaction_spec"]
    return _digest(
        _json(
            {
                "runtime_source": relevant,
                "fixture": fixture,
                "design": inputs["design_digest"],
                "interactions": spec.get("interactions", spec),
                "settings": {
                    "PENNY_VERSION": str(edition),
                    "PENNY_FAULT": inputs["fault"],
                },
            }
        )
    )


def _receipt(metadata: dict, commit: str) -> dict:
    out = metadata | {"commit": commit}
    return out | {"candidate_digest": _digest(_json(out))}


def candidate_edition(folder: Path, info: dict) -> int:
    """Read the actual compiler setting from the sealed build environment."""
    data = _read(folder / "environment.json")
    if _digest(data) != info["environment_digest"]:
        raise ConflictError("candidate environment.json has changed")
    environment = json.loads(data)
    if environment.get("dependency_digest") != info.get("dependency_digest"):
        raise ConflictError("candidate dependency digest differs from the environment")
    version = environment["settings"]["PENNY_VERSION"]
    if version not in ("1", "2", "3"):
        raise ConflictError("unsupported Penny candidate edition")
    return int(version)


def _commit(repo: Path, scratch: Path, metadata: dict) -> str:
    env = build.clean_env() | {
        "GIT_INDEX_FILE": str(scratch / "index"),
        "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
        "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
    }
    base = metadata["base_commit"]
    build._git(repo, "--no-replace-objects", "read-tree", base, env=env)
    marker = build._git(
        repo, "hash-object", "-w", "--stdin", stdin=_json(metadata).decode(), env=env
    )
    build._git(
        repo,
        "update-index",
        "--add",
        "--cacheinfo",
        f"100644,{marker},{MARKER}",
        env=env,
    )
    return build._git(
        repo,
        "commit-tree",
        build._git(repo, "write-tree", env=env),
        "-p",
        metadata["repair_of"] or base,
        "-m",
        "Penny workspace candidate",
        env=env,
    )


def _verify_repair(repo: Path, inputs: dict) -> None:
    previous = inputs["repair_of"]
    if previous is None:
        return
    try:
        prior = json.loads(_blob(repo, f"{previous}:{MARKER}"))
        ref = REF_PREFIX + prior["inputs_digest"]
        same = all(prior[key] == inputs[key] for key in BINDINGS[:-2])
        if (
            prior["fault"] == "displacement"
            and same
            and build._git_ref(repo, ref) == previous
        ):
            return
    except (subprocess.SubprocessError, ValueError, TypeError, KeyError):
        pass
    raise ConflictError(
        "repair must name the pinned displaced candidate with the same inputs"
    )


def _verify(
    repo: Path,
    folder: Path,
    info: dict,
    *,
    expected: dict | None = None,
    require_ref: bool = True,
) -> None:
    try:
        if {path.name for path in folder.iterdir()} != FILES:
            raise ConflictError("candidate artifact inventory differs")
        immutable = {
            k: v for k, v in info.items() if k not in {"candidate_digest", "commit"}
        }
        commit = info["commit"]
        parent = info["repair_of"] or info["base_commit"]
        if not build.HEX.fullmatch(commit) or info != _receipt(immutable, commit):
            raise ConflictError("candidate receipt digest differs")
        if _read(folder / "candidate.json") != _json(info):
            raise ConflictError("candidate receipt changed")
        input_bytes = _read(folder / "inputs.json")
        inputs = json.loads(input_bytes)
        if expected is not None and inputs != expected:
            raise ConflictError("candidate was built from different inputs")
        if any(info[key] != inputs[key] for key in BINDINGS):
            raise ConflictError("candidate input bindings differ")
        ref = REF_PREFIX + _digest(input_bytes)
        if info["candidate_ref"] != ref or info["inputs_digest"] != _digest(
            input_bytes
        ):
            raise ConflictError("candidate input digest differs")
        tip = build._git_ref(repo, ref)
        if tip != commit and (require_ref or tip is not None):
            raise ConflictError("immutable candidate ref differs")
        if _blob(repo, f"{commit}:{MARKER}") != _json(immutable):
            raise ConflictError("candidate Git record changed")
        parents = build._git(
            repo, "--no-replace-objects", "rev-list", "--parents", "-n1", commit
        )
        differences = build._git(
            repo,
            "--no-replace-objects",
            "diff-tree",
            "--no-commit-id",
            "--name-only",
            "-r",
            info["base_commit"],
            commit,
        )
        if parents.split() != [commit, parent] or differences != MARKER:
            raise ConflictError(
                "candidate commit does not preserve the approved source tree"
            )
        for name, key in (
            ("package-lock.json", "lock_digest"),
            ("account.json", "fixture_digest"),
        ):
            if _digest(_read(folder / name)) != info[key]:
                raise ConflictError(f"candidate {name} has changed")
        if candidate_edition(folder, info) != penny.edition(
            repo.parent, info["base_commit"]
        ):
            raise ConflictError("candidate edition differs from its approved source")
        for name, key in (("dist", "build_digest"), ("reference", "reference_digest")):
            inventory = build.checksums(folder / name)
            if not inventory or _digest(_json(inventory)) != info[key]:
                raise ConflictError(f"candidate {name} has changed")
        _verify_repair(repo, inputs)
    except (
        OSError,
        RuntimeError,
        subprocess.SubprocessError,
        KeyError,
        TypeError,
        ValueError,
    ) as exc:
        if isinstance(exc, ConflictError):
            raise
        raise ConflictError("candidate evidence is missing or invalid") from exc


def verify_candidate(
    root: Path,
    folder: Path,
    info: dict,
    *,
    design_ref: str | None = None,
    spec_ref: str | None = None,
    design_digest: str | None = None,
    interaction_spec: dict | None = None,
) -> None:
    """Verify the candidate from the private repository and saved artifacts."""
    root, folder = _paths(root, folder)
    expected_spec = (
        None if interaction_spec is None else _digest(_json(interaction_spec))
    )
    for key, expected in (
        ("design_ref", design_ref),
        ("spec_ref", spec_ref),
        ("design_digest", design_digest),
        ("specification_digest", expected_spec),
    ):
        if expected is not None and info.get(key) != expected:
            raise ConflictError(
                "candidate does not match the active design or interaction spec"
            )
    repo = _base(root, info["base_commit"])
    _verify(repo, folder, info)


def _publish(repo: Path, folder: Path, info: dict, inputs: dict) -> None:
    _verify(repo, folder, info, expected=inputs, require_ref=False)
    ref, commit = info["candidate_ref"], info["commit"]
    if build._git_ref(repo, ref) is None:
        try:
            build._git(repo, "update-ref", ref, commit, "0" * len(commit))
        except RuntimeError:
            if build._git_ref(repo, ref) != commit:
                raise
    _verify(repo, folder, info, expected=inputs)


def _sync_tree(folder: Path) -> None:
    children = sorted(folder.rglob("*"), key=lambda path: len(path.parts), reverse=True)
    for path in children:
        if path.is_dir():
            build._sync_directory(path)
        else:
            with path.open("rb") as stream:
                os.fsync(stream.fileno())
    build._sync_directory(folder)


def build_candidate(
    root: Path,
    folder: Path,
    *,
    base_commit: str,
    design_ref: str,
    spec_ref: str,
    design_digest: str,
    interaction_spec: dict,
    fault: Literal["", "displacement"] = "",
    repair_of: str | None = None,
) -> dict:
    """Compile an approved fixture or reconcile publication of the same saved candidate."""
    root, folder = _paths(root, folder)
    inputs = _inputs(
        base_commit,
        design_ref,
        spec_ref,
        design_digest,
        interaction_spec,
        fault,
        repair_of,
    )
    repo = _base(root, base_commit)
    if folder.exists():
        info = json.loads(_read(folder / "candidate.json"))
        _publish(repo, folder, info, inputs)
        return info
    revision = build._git_ref(repo, penny.REF) != base_commit
    if not revision and penny.pin(root, expanded=True) != base_commit:
        raise ConflictError("workspace is not the authorized Edit Profile fixture")
    _verify_repair(repo, inputs)
    folder.parent.mkdir(parents=True, exist_ok=True)
    # Incomplete scratch trees stay outside the directories used for backup.
    with TemporaryDirectory(dir=root, prefix=".penny-build-") as directory:
        scratch = Path(directory)
        work, staged = scratch / "source", scratch / "candidate"
        staged.mkdir()
        source = _materialize(repo, base_commit, work)
        if revision:
            inherited = {
                k: v
                for k, v in source.items()
                if not k.startswith(("reference/v2/", "reference/v3/"))
            }
            if _digest(_json(inherited)) != REVIEWED_SOURCE:
                raise ConflictError(
                    "child source differs from the reviewed Penny fixture"
                )
        edition = penny.edition(root, base_commit)
        environment = _environment(work, fault, edition)
        if revision:
            parent = json.loads(_blob(repo, f"{base_commit}^:{MARKER}"))
            # Phase 4 markers predate this field. Their npm lock and installed
            # inventory checks still run above, and the child pins the cache.
            if "dependency_digest" in parent and (
                parent["dependency_digest"] != environment.get("dependency_digest")
            ):
                raise ConflictError(
                    "installed dependencies differ from the archived parent"
                )
        penny.export_references(root, base_commit, staged / "reference")
        build._pin_file(work / "package-lock.json", staged / "package-lock.json")
        build._pin_file(work / "reference/account.json", staged / "account.json")
        (staged / "inputs.json").write_bytes(_json(inputs))
        (staged / "environment.json").write_bytes(_json(environment))
        _compile(work, scratch, environment)
        if "dependency_digest" in environment and (
            _dependency_digest(build.TEMPLATE / "node_modules")
            != environment["dependency_digest"]
        ):
            raise ConflictError("installed dependencies changed during compilation")
        if not (work / "dist/index.html").is_file():
            raise ConflictError("production bundle has no entry point")
        build._pin_directory(work / "dist", staged / "dist")
        fixture_digest = source["reference/account.json"]
        inputs_digest = _digest(_json(inputs))
        metadata = {
            key: value for key, value in inputs.items() if key != "interaction_spec"
        } | {
            "candidate_ref": REF_PREFIX + inputs_digest,
            "inputs_digest": inputs_digest,
            "fixture_digest": fixture_digest,
            "lock_digest": source["package-lock.json"],
            "reference_digest": _digest(_json(build.checksums(staged / "reference"))),
            "build_digest": _digest(_json(build.checksums(staged / "dist"))),
            "environment_digest": _digest(_json(environment)),
            "product_digest": _product(source, inputs, fixture_digest, edition),
        }
        if "dependency_digest" in environment:
            metadata["dependency_digest"] = environment["dependency_digest"]
        info = _receipt(metadata, _commit(repo, scratch, metadata))
        (staged / "candidate.json").write_bytes(_json(info))
        _verify(repo, staged, info, expected=inputs, require_ref=False)
        _sync_tree(staged)
        if folder.exists():
            raise ConflictError("candidate artifact directory already exists")
        staged.rename(folder)
        build._sync_directory(folder.parent)
    _base(root, base_commit)
    _publish(repo, folder, info, inputs)
    return info
