"""Register the trusted offline snapshot outside the controller source repository."""

import json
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
from .build import ROOT, TEMPLATE, _git, _git_ref, checksums, clean_env

SOURCE = "fixture:penny"
REF = "refs/heads/fixtures/penny-edit-profile"
LEGACY_REF = "refs/heads/fixtures/penny"
CANVAS = ROOT / "examples/profile/design/canvas.json"
EDIT_PROFILE_CANVAS = CANVAS.with_name("edit-profile.canvas.json")
REFERENCE_DIR = "reference/v1"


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


def verify_base(root: Path, commit: str) -> Path:
    repo = root / "repository"
    if (
        not (repo / ".git").is_dir()
        or repo.is_symlink()
        or (repo / ".git").is_symlink()
        or commit not in (_git_ref(repo, REF), _git_ref(repo, LEGACY_REF))
    ):
        raise ConflictError("workspace base changed")
    return repo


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


def _approved_references(repo: Path, commit: str):
    assets = {
        name: _blob(repo, commit, f"{REFERENCE_DIR}/{name}")
        for name in ("manifest.json", "approval.json")
    }
    approval = json.loads(assets["approval.json"])
    inventory = json.loads(assets["manifest.json"])
    if (
        approval.get("kind") != "synthetic"
        or approval.get("decision") != "approved"
        or not approval.get("reviewer")
        or sha256(assets["manifest.json"]).hexdigest()
        != approval.get("manifest_sha256")
        or inventory.get("fixture") != "penny-offline-rendered-reference"
        or inventory.get("version") != 1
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
            image = _blob(repo, commit, f"{REFERENCE_DIR}/{name}")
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
    return approval, inventory, assets


def snapshot(root: Path, commit: str):
    """Read the canvas and approved references from the same pinned Git object."""
    repo = verify_base(root, commit)
    manifest = CanvasManifest.model_validate_json(
        _blob(repo, commit, "design/canvas.json")
    )
    approval, inventory, _ = _approved_references(repo, commit)
    pairs = [(frame.device, frame.preview.reference) for frame in manifest.frames]
    expected = (
        [preview.reference for preview in PREVIEWS]
        if _git_ref(repo, REF) == commit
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
            "path": f"{REFERENCE_DIR}/{name}",
            "sha256": approval["images"][name],
            "elements": item["rects"],
        }
    return manifest, approval, references


def export_references(root: Path, commit: str, destination: Path) -> Path:
    """Materialize the checked approval, manifest and images in a fresh directory."""
    repo = verify_base(root, commit)
    _, _, assets = _approved_references(repo, commit)
    destination.mkdir(mode=0o700)
    for name, data in assets.items():
        with (destination / name).open("xb") as stream:
            stream.write(data)
    return destination
