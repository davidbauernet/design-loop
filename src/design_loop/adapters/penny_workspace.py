"""Register the trusted offline snapshot outside the controller source repository."""

import json
import re
import shutil
import subprocess
from hashlib import sha256
from pathlib import Path
from struct import unpack
from tempfile import TemporaryDirectory

from ..canvas import CanvasManifest, read_manifest
from ..config import default_devices
from ..penny_frames import PREVIEWS
from ..storage import ConflictError
from .build import HEX, ROOT, TEMPLATE, _git, _git_ref, checksums, clean_env

SOURCE = "fixture:penny"
REF = "refs/heads/fixtures/penny-edit-profile"
LEGACY_REF = "refs/heads/fixtures/penny"
CANVAS = ROOT / "examples/profile/design/canvas.json"
EDIT_PROFILE_CANVAS = CANVAS.with_name("edit-profile.canvas.json")
REVISION_PREFIX = "refs/design-loop/revisions/"
CANDIDATE_PREFIX = "refs/design-loop/candidates/"
CANDIDATE_MARKER = "design-loop/candidate.json"
# Reviewed approval hashes bind the manifests and every synthetic preview.
DIRECTIONS = {"labels": 2, "overview": 3}
APPROVAL_DIGESTS = {
    2: "6881bdc3029d399da74cd4c0401ed67a4a293a8004434ecbb3b978874dc38c23",
    3: "cf61d063caf4950255e7cb10da4726837765f4d8ce049f25a437e945dc8c4df5",
}


def pin(root: Path, *, expanded: bool = True) -> str:
    """Compare-and-set a single immutable fixture ref. Never move an existing tip."""
    repo = root / "repository"
    if repo.is_symlink() or (repo / ".git").is_symlink():
        raise ValueError("invalid workspace repository")
    if not repo.exists():
        repo.mkdir(mode=0o700)
    if not (repo / ".git").exists():
        if any(repo.iterdir()):
            raise ValueError("expected an empty project repository")
        _git(repo, "init", "--initial-branch=main")
    with TemporaryDirectory(dir=root) as temp:
        work = Path(temp) / "fixture"
        (work / "design").mkdir(parents=True)
        canvas = EDIT_PROFILE_CANVAS if expanded else CANVAS
        read_manifest(canvas)
        shutil.copyfile(canvas, work / "design/canvas.json")
        for name in ("src", "reference/v1"):
            src = TEMPLATE / name
            checksums(src)  # Reject links and special files before copying.
            shutil.copytree(src, work / name)
        for name in (
            "package.json",
            "package-lock.json",
            "reference/account.json",
            "tsconfig.json",
            "index.html",
            "vite.config.ts",
        ):
            shutil.copyfile(TEMPLATE / name, work / name)
        env = clean_env() | {
            "GIT_INDEX_FILE": str(Path(temp) / "index"),
            "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
            "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
        }

        def git(*args):
            return _git(
                work,
                "--git-dir",
                str(repo / ".git"),
                "--work-tree",
                str(work),
                *args,
                env=env,
            )

        git("add", "-f", ".")
        commit = git("commit-tree", git("write-tree"), "-m", "Penny offline workspace")
        ref = REF if expanded else LEGACY_REF
        previous = _git_ref(repo, ref)
        if previous is None:
            git("update-ref", ref, commit, "0" * len(commit))
        elif previous != commit:
            raise ConflictError("registered fixture differs from the expected source")
        return commit


def _repository(root: Path) -> Path:
    repo = root / "repository"
    if (
        not (repo / ".git").is_dir()
        or repo.is_symlink()
        or (repo / ".git").is_symlink()
    ):
        raise ConflictError("workspace base changed")
    return repo


def verify_base(root: Path, commit: str) -> Path:
    repo = _repository(root)
    refs = _git(
        repo, "for-each-ref", "--format=%(objectname)", REF, LEGACY_REF, REVISION_PREFIX
    )
    if not HEX.fullmatch(commit) or commit not in refs.splitlines():
        raise ConflictError("workspace base changed")
    return repo


def _edition(repo: Path, commit: str) -> int:
    # An unchanged fork inherits the exact edition of its parent.
    revisions = {f"reference/v{v}": v for v in APPROVAL_DIGESTS}
    found = _git(
        repo, "--no-replace-objects", "ls-tree", "--name-only", commit, *revisions
    ).splitlines()
    if len(found) > 1:
        raise ConflictError("multiple Penny directions in a single workspace")
    return revisions[found[0]] if found else 1


def edition(root: Path, commit: str) -> int:
    return _edition(verify_base(root, commit), commit)


def direction_previews(change: str, names: list[str]) -> dict[str, bytes]:
    """Read only reviewed images, with the same pin as the eventual child."""
    version = DIRECTIONS[change]
    directory = TEMPLATE / f"reference/v{version}"
    inventory = checksums(directory)
    if inventory.get("approval.json") != APPROVAL_DIGESTS[version]:
        raise ConflictError("unreviewed proposal references")
    approval = (directory / "approval.json").read_bytes()
    if sha256(approval).hexdigest() != APPROVAL_DIGESTS[version]:
        raise ConflictError("changed proposal approval")
    expected = json.loads(approval)["images"]
    previews = {}
    for name in names:
        if name not in expected or name not in inventory:
            raise ConflictError("missing approved proposal preview")
        image = (directory / name).read_bytes()
        if sha256(image).hexdigest() != expected[name]:
            raise ConflictError("changed proposal preview")
        previews[name] = image
    return previews


def _stage_direction(git, previous: str | None, version: int):
    """A retried revision uses its own assets, even after the host changes."""
    ref = f"reference/v{version}"
    directory = TEMPLATE / ref
    if previous:
        git("read-tree", f"--prefix={ref}/", f"{previous}:{ref}")
        return
    for name in checksums(directory):
        oid = git("hash-object", "--no-filters", "-w", str(directory / name))
        git("update-index", "--add", "--cacheinfo", f"100644,{oid},{ref}/{name}")


def revise(root: Path, parent_commit: str, iteration_id: str, change: str) -> str:
    """Stage a deterministic child of the verified archive without checking it out."""
    if not HEX.fullmatch(parent_commit) or not re.fullmatch(
        r"[A-Za-z0-9_-]{1,128}", iteration_id
    ):
        raise ValueError("invalid Penny revision identity")
    if change not in DIRECTIONS and change != "unchanged":
        raise ValueError("unsupported Penny revision")
    repo = _repository(root)
    marker = json.loads(_blob(repo, parent_commit, CANDIDATE_MARKER))
    base = marker["base_commit"]
    verify_base(root, base)
    if (
        _git_ref(repo, LEGACY_REF) == base
        or marker["fault"]
        or marker["candidate_ref"] != CANDIDATE_PREFIX + marker["inputs_digest"]
        or _git_ref(repo, marker["candidate_ref"]) != parent_commit
        or _git(
            repo,
            "--no-replace-objects",
            "diff-tree",
            "--no-commit-id",
            "--name-only",
            "-r",
            base,
            parent_commit,
        )
        != CANDIDATE_MARKER
    ):
        raise ConflictError("revision requires the verified Penny candidate")
    version = _edition(repo, base)
    if DIRECTIONS.get(change) == version:
        raise ConflictError("the proposed changes are already applied")
    ref = REVISION_PREFIX + iteration_id
    previous = _git_ref(repo, ref)
    message = f"Penny {change} revision for {iteration_id}"
    if previous:
        identity = _git(
            repo, "--no-replace-objects", "show", "-s", "--format=%P%n%s", previous
        )
        if identity != f"{parent_commit}\n{message}":
            raise ConflictError("iteration already has a different revision")
    with TemporaryDirectory(dir=root) as temp:
        env = clean_env() | {
            "GIT_INDEX_FILE": str(Path(temp).resolve() / "index"),
            "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
            "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
        }

        def git(*args):
            return _git(repo, "--no-replace-objects", *args, env=env)

        git("read-tree", parent_commit)
        git("update-index", "--force-remove", CANDIDATE_MARKER)
        if change in DIRECTIONS:
            if version != 1:
                old = git("ls-files", "-z", "--", f"reference/v{version}/")
                git(
                    "update-index",
                    "--force-remove",
                    "--",
                    *old.rstrip("\0").split("\0"),
                )
            version = DIRECTIONS[change]
            _stage_direction(git, previous, version)
        commit = git(
            "commit-tree", git("write-tree"), "-p", parent_commit, "-m", message
        )
        _approved_references(repo, commit, version)
        if previous:
            if previous != commit:
                raise ConflictError("iteration revision has changed")
            return previous
        try:
            git("update-ref", ref, commit, "0" * len(commit))
        except RuntimeError:
            if _git_ref(repo, ref) != commit:
                raise
        return commit


def _blob(repo: Path, commit: str, path: str) -> bytes:
    result = subprocess.run(
        ["git", "--no-replace-objects", "cat-file", "blob", f"{commit}:{path}"],
        cwd=repo,
        env=clean_env(),
        capture_output=True,
        timeout=10,
        check=False,
    )
    if result.returncode:
        raise ConflictError(f"missing pinned workspace file: {path}")
    return result.stdout


def read_blob(root: Path, commit: str, path: str) -> bytes:
    return _blob(verify_base(root, commit), commit, path)


def _approved_references(repo: Path, commit: str, version: int):
    directory = f"reference/v{version}"
    assets = {
        name: _blob(repo, commit, f"{directory}/{name}")
        for name in ("manifest.json", "approval.json")
    }
    if (
        version != 1
        and sha256(assets["approval.json"]).hexdigest() != APPROVAL_DIGESTS[version]
    ):
        raise ConflictError("unreviewed Penny revision")
    approval = json.loads(assets["approval.json"])
    inventory = json.loads(assets["manifest.json"])
    if (
        approval.get("kind") != "synthetic"
        or approval.get("decision") != "approved"
        or not approval.get("reviewer")
        or sha256(assets["manifest.json"]).hexdigest()
        != approval.get("manifest_sha256")
        or inventory.get("fixture") != "penny-offline-rendered-reference"
        or inventory.get("version") != version
    ):
        raise ConflictError("fixture reference approval mismatch")
    devices = default_devices()
    expected = {preview.reference for preview in PREVIEWS}
    if set(inventory["screens"]) != set(devices):
        raise ConflictError("approved references do not cover both devices")

    for device, viewport in devices.items():
        screens = inventory["screens"][device]
        if set(screens) != expected:
            raise ConflictError("approved references do not cover the Penny states")
        for screen in screens:
            name = f"{device}-{screen}.png"
            if screens[screen]["image"] != name or not screens[screen]["rects"]:
                raise ConflictError(f"invalid image or element mapping for {name}")
            image = _blob(repo, commit, f"{directory}/{name}")
            if (
                image[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR"
                or len(image) < 24
                or unpack(">II", image[16:24]) != (viewport.width, viewport.height)
                or sha256(image).hexdigest() != approval["images"].get(name)
            ):
                raise ConflictError(f"unapproved reference image: {name}")
            assets[name] = image
    if set(approval["images"]) != set(assets) - {"manifest.json", "approval.json"}:
        raise ConflictError("approved image inventory differs from pinned references")
    if version != 1:
        names = _git(
            repo,
            "--no-replace-objects",
            "ls-tree",
            "--name-only",
            "-r",
            f"{commit}:{directory}",
        )
        if set(names.splitlines()) != set(assets):
            raise ConflictError("unexpected files in approved Penny revision")
    return approval, inventory, assets


def snapshot(root: Path, commit: str):
    """Read the canvas and approved references from the same pinned Git object."""
    repo = verify_base(root, commit)
    manifest = CanvasManifest.model_validate_json(
        _blob(repo, commit, "design/canvas.json")
    )
    version = _edition(repo, commit)
    approval, inventory, _ = _approved_references(repo, commit, version)
    pairs = [(frame.device, frame.preview.reference) for frame in manifest.frames]
    expected = (
        [preview.reference for preview in PREVIEWS]
        if _git_ref(repo, LEGACY_REF) != commit
        else ["overview"]
    )
    if len(pairs) != len(set(pairs)) or set(pairs) != {
        (device, screen) for device in default_devices() for screen in expected
    }:
        raise ConflictError("canvas coverage differs from the approved Penny states")
    references = {}
    for frame in manifest.frames:
        screen = frame.preview.reference
        item = inventory["screens"][frame.device][screen]
        if screen == "overview" and "edit-profile" not in item["rects"]:
            raise ConflictError("missing overview target element")
        name = item["image"]
        references[frame.id] = {
            "commit": commit,
            "path": f"reference/v{version}/{name}",
            "sha256": approval["images"][name],
            "elements": item["rects"],
        }
    return manifest, approval, references


def export_references(root: Path, commit: str, destination: Path) -> Path:
    """Materialize the checked approval, manifest and images in a fresh directory."""
    repo = verify_base(root, commit)
    _, _, assets = _approved_references(repo, commit, _edition(repo, commit))
    destination.mkdir(mode=0o700)
    for name, data in assets.items():
        with (destination / name).open("xb") as stream:
            stream.write(data)
    return destination
