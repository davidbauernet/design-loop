"""Pin production builds and reconcile interrupted Git publications."""

import fcntl
import json
import os
import platform
import re
import shutil
import signal
import stat
import subprocess
import tempfile
from pathlib import Path

from . import sandbox
from .agents import ROOT, revisions
from .paper import digest, save

TEMPLATE = ROOT / "templates/react"
BROWSER = ROOT / "browser"
SandboxUnavailable = sandbox.SandboxUnavailable
BuildTimeout = sandbox.BuildTimeout
HEX = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")


def clean_env():
    allowed = (
        "PATH",
        "LANG",
        "PLAYWRIGHT_BROWSERS_PATH",
        "DESIGN_LOOP_CHROMIUM_PATH",
        "PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH",
    )
    env = {k: os.environ[k] for k in allowed if k in os.environ}
    env.update(
        TZ="UTC",
        LC_ALL="C.UTF-8",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_AUTHOR_NAME="Design loop",
        GIT_AUTHOR_EMAIL="offline@localhost",
        GIT_COMMITTER_NAME="Design loop",
        GIT_COMMITTER_EMAIL="offline@localhost",
    )
    return env


def execute(args, cwd, *, stdin=None, env=None, timeout=120):
    with subprocess.Popen(
        args,
        cwd=cwd,
        stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env if env is not None else clean_env(),
        start_new_session=True,
    ) as process:
        try:
            stdout, stderr = process.communicate(stdin, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.communicate()
            raise BuildTimeout(f"{args[0]} exceeded its {timeout}s deadline") from exc
    if process.returncode:
        raise RuntimeError(
            f"{args[0]} failed ({process.returncode}): " + (stderr or stdout)[-1200:]
        )
    return stdout.strip()


def checksums(root):
    if not root.exists():
        return {}
    if root.is_symlink() or not root.is_dir():
        raise ValueError(f"expected a regular directory: {root}")
    result = {}
    for path in sorted(root.rglob("*")):
        info = path.lstat()
        if stat.S_ISREG(info.st_mode):
            result[path.relative_to(root).as_posix()] = digest(path.read_bytes())
        elif not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"non-regular artifact: {path.relative_to(root)}")
    return result


def _git(repo, *args, **kwargs):
    return execute(
        ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", *args],
        repo,
        **kwargs,
    )


def _git_ref(repo, ref):
    refs = _git(repo, "for-each-ref", "--format=%(refname) %(objectname)", ref)
    return dict(line.split(" ", 1) for line in refs.splitlines()).get(ref)


def _tree(repo, commit):
    tree = _git(repo, "ls-tree", "-rz", commit) if commit else ""
    entries = {}
    for entry in tree.split("\0"):
        if not entry:
            continue
        metadata, name = entry.split("\t", 1)
        mode, kind, oid = metadata.split()
        if kind != "blob" or mode not in {"100644", "100755"} or "\n" in name:
            raise ValueError("prototype commit contains an unsupported entry")
        entries[name] = (mode, oid)
    return entries


def _checkout_index(repo):
    entries = {}
    for entry in _git(repo, "ls-files", "--stage", "-z").split("\0"):
        if not entry:
            continue
        metadata, name = entry.split("\t", 1)
        mode, oid, stage = metadata.split()
        if stage != "0":
            raise ValueError("prototype checkout contains unresolved conflicts")
        entries[name] = (mode, oid)
    return entries


def _checkout_files(repo, before, after=None):
    """Accept only bytes and modes from either side of a recorded transition."""
    observed = {}
    for parent, directories, files in os.walk(repo):
        if Path(parent) == repo:
            directories.remove(".git")
        for name in [*directories, *files]:
            path = Path(parent) / name
            mode = path.lstat().st_mode
            relative = path.relative_to(repo).as_posix()
            if stat.S_ISDIR(mode):
                continue
            if not stat.S_ISREG(mode) or (
                relative not in before and relative not in (after or {})
            ):
                raise ValueError(
                    f"prototype checkout contains local changes: {relative}"
                )
            form = "100755" if mode & stat.S_IXUSR else "100644"
            observed[relative] = (
                form,
                _git(repo, "hash-object", "--no-filters", "--", relative),
            )
    for name in before.keys() | (after or {}).keys():
        valid = [before.get(name)]
        if after is not None:
            valid.append(after.get(name))
        if observed.get(name) not in valid:
            raise ValueError(f"prototype checkout contains local changes: {name}")


def _checkout(repo, previous, candidate, index):
    env = clean_env() | {"GIT_INDEX_FILE": str(index)}
    staged = index.with_suffix(".tree")
    index.unlink(missing_ok=True)
    index.with_name(index.name + ".lock").unlink(missing_ok=True)
    if staged.exists():
        shutil.rmtree(staged)
    staged.mkdir()
    _git(repo, "read-tree", candidate, env=env)
    _git(repo, "checkout-index", "--all", "--prefix=" + str(staged) + "/", env=env)

    before, after = _tree(repo, previous), _tree(repo, candidate)
    _checkout_files(repo, before, after)
    # Interrupted publications may have any subset of old and new entries.
    # Checkout-index writes in staging, so the visible files are always complete.
    for name in sorted(before.keys() - after.keys(), key=lambda name: -name.count("/")):
        path = repo / name
        if path.is_file():
            path.unlink()
            parent = path.parent
            while parent != repo and not any(parent.iterdir()):
                parent.rmdir()
                parent = parent.parent
    for name in after:
        target = repo / name
        if target.is_dir():
            target.rmdir()
        target.parent.mkdir(parents=True, exist_ok=True)
        (staged / name).replace(target)
    shutil.rmtree(staged)
    index.replace(repo / ".git" / "index")


def _publish(repo, branch, parent, candidate, repair):
    git_dir = repo / ".git"
    ref = "refs/heads/" + branch
    tag = "refs/tags/build-" + candidate
    expected = repair["previous_commit"] if repair else parent
    if _git(repo, "check-ref-format", "--branch", branch) != branch:
        raise ValueError("invalid prototype branch")

    with (git_dir / "design-loop.lock").open("a") as mutex:
        fcntl.flock(mutex, fcntl.LOCK_EX)
        journal = git_dir / "design-loop-publication.json"
        current = _git_ref(repo, ref)
        update_checkout = (git_dir / "HEAD").read_text().strip() == "ref: " + ref
        if current is None and expected and (branch == "main" or repair):
            raise ValueError("prototype branch head is missing")
        if current not in {None, expected, candidate}:
            raise ValueError(
                "prototype branch moved since the candidate input was approved"
            )
        pending = json.loads(journal.read_text()) if journal.exists() else None
        if pending is not None:
            recorded = (pending["ref"], pending["candidate"], pending["checkout"])
            if recorded != (ref, candidate, update_checkout):
                raise ValueError(
                    "reconcile the pending prototype publication before starting another"
                )
            previous = pending["previous"]
            if current not in {previous, candidate}:
                raise ValueError(
                    "prototype branch no longer matches its publication intent"
                )
        else:
            previous = current
        if update_checkout:
            if (git_dir / "index.lock").exists():
                raise ValueError("prototype checkout index is locked")
            before, after = _tree(repo, previous), _tree(repo, candidate)
            observed = _checkout_index(repo)
            if pending is None:
                if observed != before:
                    raise ValueError("prototype checkout contains staged local changes")
                _checkout_files(repo, before)
            elif observed == after:
                _checkout_files(repo, after)
            elif observed == before:
                _checkout_files(repo, before, after)
            else:
                raise ValueError("prototype checkout index changed during publication")
        if current == candidate and pending is None:
            if _git_ref(repo, tag) != candidate:
                raise ValueError("candidate is missing its immutable Git tag")
            return

        if pending is None:
            save(
                journal,
                {
                    "ref": ref,
                    "previous": previous,
                    "candidate": candidate,
                    "checkout": update_checkout,
                },
            )
            _sync_directory(git_dir)
        if update_checkout and (pending is None or observed != after):
            _checkout(
                repo,
                previous,
                candidate,
                git_dir / ("design-loop-" + candidate + ".index"),
            )
        if current != candidate:
            existing_tag = _git_ref(repo, tag)
            if existing_tag not in {None, candidate}:
                raise ValueError("candidate tag points to a different commit")
            zero = "0" * len(candidate)
            tag_command = (
                f"create {tag} {candidate}\n"
                if existing_tag is None
                else f"verify {tag} {candidate}\n"
            )
            _git(
                repo,
                "update-ref",
                "--stdin",
                stdin=f"start\nupdate {ref} {candidate} {current or zero}\n{tag_command}prepare\ncommit\n",
            )
        elif _git_ref(repo, tag) != candidate:
            raise ValueError("recovered prototype ref has no matching build tag")
        journal.unlink()
        _sync_directory(git_dir)


def _sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _validate_design(edition, snapshot, design, interaction_spec, *, imported):
    if (
        type(edition) is not int
        or edition < 1
        or (not imported and edition not in (1, 2, 3))
    ):
        raise ValueError("unknown rendered design edition")
    if design is not None:
        inventory = design["inventory"]
        if design["snapshot"] != snapshot or digest(inventory) != snapshot:
            raise ValueError("design snapshot does not match the approved inventory")
        if inventory["renders"]["edition"] != edition:
            raise ValueError("render edition does not match the approved design")
    if interaction_spec is not None and not design:
        raise ValueError("interaction specification requires its approved design")


def _pin_file(source, target):
    if not target.exists():
        temp = target.with_name("." + target.name + ".staging")
        with temp.open("wb") as stream:
            stream.write(source.read_bytes())
            stream.flush()
            os.fsync(stream.fileno())
        temp.replace(target)
        _sync_directory(target.parent)
    if target.is_symlink() or target.read_bytes() != source.read_bytes():
        raise ValueError(f"pinned {target.name} changed during rebuild")


def _pin_directory(source, target):
    expected = checksums(source)
    if not expected:
        raise ValueError(f"build did not produce {target.name}")
    if not target.exists():
        source.rename(target)
        _sync_directory(target.parent)
    if checksums(target) != expected:
        raise ValueError(f"pinned {target.name} changed during rebuild")
    return digest(expected)


def _trusted_build(work, temp, edition):
    (work / "node_modules").symlink_to(
        TEMPLATE / "node_modules", target_is_directory=True
    )
    env = clean_env() | {
        "HOME": str(temp),
        "TMPDIR": str(temp),
        "npm_config_offline": "true",
        "PENNY_VERSION": str(edition),
        "NODE_OPTIONS": "--max-old-space-size=1536",
    }
    execute(
        ["prlimit", "--cpu=90", "--fsize=134217728", "--", "npm", "run", "build"],
        work,
        env=env,
    )


def sandbox_probe():
    """Return the verified capability of the isolated imported-build backend."""
    return sandbox.probe(TEMPLATE / "node_modules")


def build(
    root,
    folder,
    edition,
    parent_commit,
    snapshot,
    *,
    branch="main",
    design=None,
    interaction_spec=None,
    repair=None,
    untrusted_source=None,
    reference_source=None,
    participant_model=None,
):
    root, folder = root.resolve(), folder.resolve()
    _validate_design(
        edition,
        snapshot,
        design,
        interaction_spec,
        imported=untrusted_source is not None,
    )
    if parent_commit and not HEX.fullmatch(parent_commit):
        raise ValueError("invalid prototype parent commit")
    if repair and (
        not isinstance(repair, dict)
        or not HEX.fullmatch(repair.get("previous_commit", ""))
    ):
        raise ValueError("invalid prototype repair provenance")
    if untrusted_source is not None:
        if design is None or not interaction_spec:
            raise ValueError(
                "imported source requires a pinned design and interaction specification"
            )
        sandbox.require(TEMPLATE / "node_modules")

    repo = root / "prototype"
    repo.mkdir(exist_ok=True)
    folder.mkdir(parents=True, exist_ok=True)
    if not (repo / ".git").exists():
        _git(repo, "init", "-b", "main")

    with tempfile.TemporaryDirectory(dir=root) as temp_name:
        temp = Path(temp_name)
        work = temp / "src"
        if untrusted_source is None:
            shutil.copytree(
                TEMPLATE,
                work,
                ignore=shutil.ignore_patterns(
                    "node_modules", "dist", ".git", "*.tsbuildinfo"
                ),
            )
        else:
            sandbox.copy_source(Path(untrusted_source), work)
            for name in ("package.json", "package-lock.json"):
                if (work / name).read_bytes() != (TEMPLATE / name).read_bytes():
                    raise ValueError(
                        "imported build dependencies and scripts must match the reviewed lock"
                    )
        reference = work / "reference" / f"v{edition}"
        if reference_source is not None:
            if design is None or not design["inventory"]["renders"].get("digest"):
                raise ValueError(
                    "imported reference requires its approved design render digest"
                )
            if reference.exists():
                shutil.rmtree(reference)
            sandbox.copy_reference(Path(reference_source), reference)
        fixture = work / "reference" / "account.json"
        if json.loads((reference / "manifest.json").read_text())["version"] != edition:
            raise ValueError(
                "render reference edition does not match the approved design"
            )
        if untrusted_source is not None and not design["inventory"]["renders"].get(
            "digest"
        ):
            raise ValueError(
                "imported source requires its approved design render digest"
            )
        if design:
            render_pin = design["inventory"]["renders"].get("digest")
            if render_pin is not None and render_pin != digest(checksums(reference)):
                raise ValueError("render reference differs from the approved design")

        inputs = {
            "edition": edition,
            "snapshot": snapshot,
            "design_digest": digest(design),
            "specification_digest": digest(interaction_spec),
            "branch": branch,
            "repair": repair,
            "source": "trusted-template"
            if untrusted_source is None
            else "isolated-import",
            "env": {"PENNY_VERSION": str(edition)},
        }
        save(work / "design-loop.json", inputs)
        if design is not None:
            save(work / "approved-design.json", design)
        if interaction_spec is not None:
            save(work / "interaction-spec.json", interaction_spec)

        env = clean_env() | {
            "GIT_INDEX_FILE": str(temp / "index"),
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
        previous = repair["previous_commit"] if repair else parent_commit
        parents = ["-p", previous] if previous else []
        commit = git(
            "commit-tree",
            git("write-tree"),
            *parents,
            "-m",
            f"Penny {edition} {snapshot}",
        )
        lock_digest = digest((work / "package-lock.json").read_bytes())
        fixture_digest = digest(fixture.read_bytes())

        if untrusted_source is None:
            _trusted_build(work, temp, edition)
        else:
            sandbox.compile_source(
                work, TEMPLATE / "node_modules", edition, work / "dist"
            )

        build_digest = _pin_directory(work / "dist", folder / "dist")
        reference_digest = _pin_directory(reference, folder / "reference")
        _pin_file(fixture, folder / "account.json")
        _pin_file(work / "design-loop.json", folder / "inputs.json")
        _pin_file(work / "package-lock.json", folder / "package-lock.json")
        _publish(repo, branch, parent_commit, commit, repair)
        metadata = inputs | {
            "commit": commit,
            "lock_digest": lock_digest,
            "build_digest": build_digest,
            "fixture_digest": fixture_digest,
            "reference_digest": reference_digest,
            "environment": {
                "os": platform.platform(),
                "node": execute(["node", "--version"], root),
                "model": participant_model
                or ("scripted" if untrusted_source is None else "integrated"),
                "prompts": revisions(),
                "fonts": ["DM Sans", "Instrument Serif"],
            },
        }
        metadata["candidate_digest"] = digest(metadata)
        verify_candidate(
            folder,
            metadata,
            design=design,
            interaction_spec=interaction_spec,
            repo=repo,
        )
        return metadata


def verify_candidate(folder, info, *, design=None, interaction_spec=None, repo=None):
    """Verify the complete candidate pin before QA, sessions, or publication."""
    if info.get("candidate_digest") != digest(
        {k: v for k, v in info.items() if k != "candidate_digest"}
    ):
        raise ValueError("candidate manifest is missing or changed")
    paths = {"build_digest": "dist", "reference_digest": "reference"}
    for key, path in paths.items():
        if info[key] != digest(checksums(folder / path)):
            raise ValueError(f"candidate {path} has changed")
    fixture = folder / "account.json"
    lockfile = folder / "package-lock.json"
    if lockfile.is_symlink() or info["lock_digest"] != digest(lockfile.read_bytes()):
        raise ValueError("candidate lockfile has changed")
    inputs = folder / "inputs.json"
    if fixture.is_symlink() or info["fixture_digest"] != digest(fixture.read_bytes()):
        raise ValueError("candidate account fixture has changed")
    if inputs.is_symlink():
        raise ValueError("candidate inputs must be a regular file")
    binding = json.loads(inputs.read_text())
    required = {
        "edition",
        "snapshot",
        "design_digest",
        "specification_digest",
        "branch",
        "repair",
        "source",
        "env",
    }
    if set(binding) != required or any(binding[key] != info[key] for key in required):
        raise ValueError("candidate build inputs have changed")
    if design is not None and digest(design) != info["design_digest"]:
        raise ValueError("candidate does not match the approved design")
    if (
        interaction_spec is not None
        and digest(interaction_spec) != info["specification_digest"]
    ):
        raise ValueError(
            "candidate does not match the approved interaction specification"
        )
    if (
        json.loads((folder / "reference" / "manifest.json").read_text())["version"]
        != info["edition"]
    ):
        raise ValueError("candidate reference has the wrong render edition")
    if repo is not None:
        commit = info["commit"]
        if (
            not HEX.fullmatch(commit)
            or _git_ref(repo, "refs/tags/build-" + commit) != commit
        ):
            raise ValueError("candidate commit or immutable Git tag is missing")
        if json.loads(_git(repo, "show", f"{commit}:design-loop.json")) != binding:
            raise ValueError("candidate does not match its Git commit")
    return info


def worker(command, output, dist=None, edition=1, timeout=180, **kwargs):
    output.mkdir(parents=True, exist_ok=True)
    payload = dict(
        command=command, output_dir=str(output.resolve()), version=edition, **kwargs
    )
    if dist:
        inputs = dist.parent / "inputs.json"
        if (
            inputs.exists()
            and json.loads(inputs.read_text()).get("source") == "isolated-import"
        ):
            raise SandboxUnavailable(
                "imported bundles require an isolated browser runner"
            )
        payload["build_dir"] = str(dist.resolve())
    env = clean_env()
    env.setdefault(
        "PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache/ms-playwright")
    )
    with tempfile.TemporaryDirectory(prefix="dl-") as home:
        env.update(HOME=home, TMPDIR=home)
        raw = execute(
            ["node", "worker.mjs"],
            BROWSER,
            stdin=json.dumps(payload) + "\n",
            env=env,
            timeout=timeout,
        )
    response = json.loads(raw)
    if not isinstance(response, dict) or response.get("error"):
        raise RuntimeError(str(response)[:800])
    return response
