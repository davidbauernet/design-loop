"""Register the trusted offline snapshot outside the controller source repository."""

import json
import shutil
import subprocess
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from ..canvas import CanvasManifest, read_manifest
from ..storage import ConflictError
from .build import ROOT, TEMPLATE, _git, _git_ref, checksums, clean_env

SOURCE = "fixture:penny"
REF = "refs/heads/fixtures/penny"
CANVAS = ROOT / "examples/profile/design/canvas.json"


def pin(root: Path) -> str:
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
        read_manifest(CANVAS)
        shutil.copyfile(CANVAS, work / "design/canvas.json")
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
        previous = _git_ref(repo, REF)
        if previous is None:
            git("update-ref", REF, commit, "0" * len(commit))
        elif previous != commit:
            raise ConflictError("registered fixture differs from the expected source")
        return commit


def verify_base(root: Path, commit: str):
    repo = root / "repository"
    if (
        repo.is_symlink()
        or (repo / ".git").is_symlink()
        or _git_ref(repo, REF) != commit
    ):
        raise ConflictError("workspace base changed")

    return repo


def snapshot(root: Path, commit: str):
    """Validate the approved images from Git even if installed fixtures change."""
    repo = verify_base(root, commit)

    def blob(name):
        return subprocess.run(
            ["git", "--no-replace-objects", "cat-file", "blob", f"{commit}:{name}"],
            cwd=repo,
            env=clean_env(),
            capture_output=True,
            timeout=10,
            check=True,
        ).stdout

    def read(name):
        return json.loads(blob(name))

    manifest = CanvasManifest.model_validate(read("design/canvas.json"))
    approval = read("reference/v1/approval.json")
    inventory_bytes = blob("reference/v1/manifest.json")
    if (
        approval["kind"] != "synthetic"
        or approval["decision"] != "approved"
        or sha256(inventory_bytes).hexdigest() != approval["manifest_sha256"]
    ):
        raise ConflictError("fixture reference approval mismatch")
    inventory = json.loads(inventory_bytes)
    references = {}
    for frame in manifest.frames:
        item = inventory["screens"][frame.device]["overview"]
        name = f"{frame.device}-overview.png"
        if item["image"] != name or "edit-profile" not in item["rects"]:
            raise ConflictError("missing overview or target element")
        digest = sha256(blob(f"reference/v1/{name}")).hexdigest()
        if approval["images"][name] != digest:
            raise ConflictError("unapproved overview image")
        references[frame.id] = {
            "commit": commit,
            "path": f"reference/v1/{name}",
            "sha256": digest,
            "elements": item["rects"],
        }
    return manifest, approval, references
