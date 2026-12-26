"""Linux namespace and cgroup v2 boundary for isolated project processes."""

from __future__ import annotations

import base64
import binascii
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

SOURCE_ENTRIES = {
    "index.html",
    "package.json",
    "package-lock.json",
    "public",
    "reference",
    "src",
    "tsconfig.json",
    "vite.config.ts",
}
MAX_INPUT_BYTES = 96 * 1024 * 1024
MAX_OUTPUT_BYTES = 32 * 1024 * 1024
MAX_FILES = 4096
GiB = 1024**3
MiB = 1024**2

PROBE_SCRIPT = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const net = require("node:net");
const paths = JSON.parse(process.argv[1]);
const denied = (error) => ["EACCES", "ENOENT", "EROFS", "EPERM"].includes(error.code);
assert.throws(() => fs.readFileSync(paths.canary), denied);
assert.throws(() => fs.readFileSync("/run/docker.sock"), denied);
assert.throws(() => fs.writeFileSync("/input/canary", "write"), denied);
assert.throws(() => fs.writeFileSync("/work/node_modules/.sandbox-probe", "write"), denied);
fs.writeFileSync("/work/canary", "private");
async function unreachable(options) {
  await new Promise((resolve, reject) => {
    const connection = net.connect(options);
    connection.once("error", resolve);
    connection.once("connect", () => {
      connection.destroy();
      reject(new Error("host connection available"));
    });
  });
}
(async () => {
  await unreachable({path: paths.socket});
  await unreachable({host: "127.0.0.1", port: paths.port});
  for (const [kind, host] of Object.entries(paths.namespaces)) {
    assert.notEqual(fs.readlinkSync("/proc/self/ns/" + kind), host, kind);
  }
  assert.notEqual(process.getuid(), 0);
  console.log("isolated");
})().catch((error) => { console.error(error.message); process.exitCode = 1; });
"""

BUILD_SCRIPT = r"""
const fs = require("node:fs");
const path = require("node:path");
const { spawnSync } = require("node:child_process");

for (const name of fs.readdirSync("/input")) {
  fs.cpSync("/input/" + name, "/work/" + name, {recursive: true});
}
for (const args of [
  ["/work/node_modules/typescript/bin/tsc", "--noEmit"],
  ["/work/node_modules/vite/bin/vite.js", "build", "--configLoader", "runner"]
]) {
  const result = spawnSync(process.execPath, args, {stdio: ["ignore", 2, 2]});
  if (result.error) throw result.error;
  if (result.status !== 0) process.exit(1);
}
let total = 0;
let count = 0;
function writeTree(directory, parent = "") {
  for (const item of fs.readdirSync(directory, {withFileTypes: true})) {
    const name = path.posix.join(parent, item.name);
    const file = directory + "/" + item.name;
    if (++count > 4096) throw new Error("Production bundle contains too many files");
    if (item.isDirectory()) {
      writeTree(file, name);
    } else if (item.isFile()) {
      const bytes = fs.readFileSync(file);
      total += bytes.length;
      if (total > 32 * 1024 * 1024) throw new Error("Production bundle exceeds its size limit");
      fs.writeSync(1, JSON.stringify({name, data: bytes.toString("base64")}) + "\n");
    } else {
      throw new Error("Production bundle contains a non-regular file");
    }
  }
}
if (!fs.lstatSync("/work/dist").isDirectory()) throw new Error("Production bundle has no directory");
writeTree("/work/dist");
"""


class SandboxUnavailable(RuntimeError):
    """The isolated backend did not establish the required controls."""


class BuildTimeout(RuntimeError):
    """The process tree reached its wall-clock or aggregate CPU deadline."""


def _copy_tree(source, target, allowed=None):
    """Snapshot only regular inputs without following source-side links."""
    remaining = MAX_INPUT_BYTES
    entries = MAX_FILES
    file_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    folder_flags = file_flags | os.O_DIRECTORY

    def copy(source_fd, output, depth):
        nonlocal remaining, entries
        if depth > 24:
            raise ValueError("imported source nesting limit exceeded")
        output.mkdir()
        for name in sorted(os.listdir(source_fd)):
            entries -= 1
            if entries < 0:
                raise ValueError("imported source entry limit exceeded")
            if (
                depth == 0
                and allowed is not None
                and name not in allowed
                or name.startswith(".")
                or any(ord(c) < 32 for c in name)
                or "\\" in name
            ):
                raise ValueError(f"unreviewed imported source entry: {name!r}")
            info = os.stat(name, dir_fd=source_fd, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                fd = os.open(name, folder_flags, dir_fd=source_fd)
                try:
                    copy(fd, output / name, depth + 1)
                finally:
                    os.close(fd)
            elif stat.S_ISREG(info.st_mode):
                fd = os.open(name, file_flags, dir_fd=source_fd)
                with os.fdopen(fd, "rb") as stream:
                    actual = os.fstat(stream.fileno())
                    if not stat.S_ISREG(actual.st_mode) or actual.st_nlink != 1:
                        raise ValueError(
                            "imported files must be regular files with one link"
                        )
                    data = stream.read(remaining + 1)
                remaining -= len(data)
                if remaining < 0:
                    raise ValueError("imported source byte limit exceeded")
                (output / name).write_bytes(data)
            else:
                raise ValueError(f"non-regular source entry: {name!r}")

    source_fd = os.open(source, folder_flags)
    try:
        copy(source_fd, target, 0)
    finally:
        os.close(source_fd)


def copy_source(source, target):
    _copy_tree(source, target, SOURCE_ENTRIES)


def copy_reference(source, target):
    _copy_tree(source, target)


def _backend(dependencies):
    if sys.platform != "linux" or os.geteuid() == 0:
        raise SandboxUnavailable("isolated builds require an unprivileged Linux runner")
    bwrap = shutil.which("bwrap")
    node = shutil.which("node")
    if not bwrap or not node or not shutil.which("prlimit"):
        raise SandboxUnavailable("bubblewrap, Node and prlimit are required")
    if not all(
        (dependencies / path).is_file()
        for path in ("vite/bin/vite.js", "typescript/bin/tsc")
    ):
        raise SandboxUnavailable("reviewed build dependencies are missing")
    cgroup = Path(os.environ.get("DESIGN_LOOP_BUILD_CGROUP", "/sys/fs/cgroup")).resolve(
        strict=True
    )
    cgroup.relative_to("/sys/fs/cgroup")
    available = set((cgroup / "cgroup.subtree_control").read_text().split())
    if not {"cpu", "memory", "pids"} <= available or not os.access(cgroup, os.W_OK):
        raise SandboxUnavailable(
            "a writable cgroup v2 subtree delegated with cpu, memory and pids is required"
        )
    node = str(Path(node).resolve(strict=True))
    return bwrap, node, cgroup, _library_mounts(node)


def _library_mounts(binary):
    libraries = subprocess.run(
        ["ldd", binary],
        text=True,
        capture_output=True,
        check=True,
        timeout=5,
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
    ).stdout
    if "not found" in libraries:
        raise SandboxUnavailable(f"{Path(binary).name} runtime libraries are missing")
    mounts = []
    for line in libraries.splitlines():
        candidate = line.split("=>", 1)[-1].strip().split(" ", 1)[0]
        if candidate.startswith(("/lib/", "/lib64/", "/usr/lib/")):
            mounts.extend(
                ("--ro-bind", str(Path(candidate).resolve(strict=True)), candidate)
            )
    if not mounts:
        raise SandboxUnavailable(
            f"could not resolve the {Path(binary).name} runtime libraries"
        )
    return mounts


@contextmanager
def _limits(base, memory):
    group = base / ("design-loop-build-" + uuid4().hex)
    group.mkdir(mode=0o700)
    try:
        for property_, setting in {
            "memory.max": memory,
            "memory.swap.max": 0,
            "memory.oom.group": 1,
            "cpu.max": "100000 100000",
            "pids.max": 64,
        }.items():
            control = group / property_
            control.write_text(str(setting))
            if control.read_text().strip() != str(setting):
                raise SandboxUnavailable(
                    "cgroup limit could not be verified: " + property_
                )
        if not (group / "cgroup.kill").exists():
            raise SandboxUnavailable("cgroup.kill is required for process-tree cleanup")
        yield group
    finally:
        if _group_value(group / "cgroup.events", "populated"):
            (group / "cgroup.kill").write_text("1")
        deadline = time.monotonic() + 3
        while _group_value(group / "cgroup.events", "populated"):
            if time.monotonic() >= deadline:
                raise SandboxUnavailable(
                    "isolated process tree did not exit after termination"
                )
            time.sleep(0.01)
        group.rmdir()


def _group_value(path, key):
    return int(dict(line.split() for line in path.read_text().splitlines())[key])


def _run(
    backend,
    source,
    dependencies,
    script,
    arguments,
    *,
    edition=1,
    memory=GiB,
    deadline=120,
    cpu_seconds=90,
):
    return _run_isolated(
        backend,
        source,
        dependencies,
        ["/runtime/node", "-e", script, *arguments],
        options=[
            "--setenv",
            "PENNY_VERSION",
            str(edition),
            "--setenv",
            "NODE_OPTIONS",
            "--max-old-space-size=640",
            "--size",
            str(192 * MiB),
            "--tmpfs",
            "/work",
            "--chmod",
            "0777",
            "/work",
        ],
        memory=memory,
        deadline=deadline,
        cpu_seconds=cpu_seconds,
    )


def _run_isolated(
    backend,
    source,
    dependencies,
    payload,
    *,
    options,
    readonly_root=False,
    memory=GiB,
    deadline=120,
    cpu_seconds=90,
    capture_bytes=-1,
):
    bwrap, node, cgroup, mounts = backend
    command = [
        bwrap,
        "--unshare-user",
        "--uid",
        "65534",
        "--gid",
        "65534",
        "--unshare-pid",
        "--unshare-net",
        "--unshare-ipc",
        "--unshare-uts",
        "--unshare-cgroup",
        "--disable-userns",
        "--die-with-parent",
        "--new-session",
        "--cap-drop",
        "ALL",
        "--clearenv",
        "--setenv",
        "PATH",
        "/runtime",
        "--setenv",
        "HOME",
        "/tmp",
        "--setenv",
        "TZ",
        "UTC",
        "--setenv",
        "TMPDIR",
        "/tmp",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--size",
        str(64 * MiB),
        "--tmpfs",
        "/tmp",
        "--chmod",
        "01777",
        "/tmp",
        *options,
        "--ro-bind",
        str(source),
        "/input",
        "--ro-bind",
        str(dependencies),
        "/work/node_modules",
        "--ro-bind",
        node,
        "/runtime/node",
        *mounts,
        *(["--remount-ro", "/dev", "--remount-ro", "/"] if readonly_root else []),
        "--chdir",
        "/work",
        "--",
        *payload,
    ]
    # Attach the trusted launcher before it can fork or execute any sandbox payload.
    launch = [
        "/bin/sh",
        "-c",
        'read -r gate && [ "$gate" = start ] && exec "$@"',
        "design-loop-build",
        "prlimit",
        "--fsize=50331648",
        "--",
        *command,
    ]
    with (
        _limits(cgroup, memory) as group,
        tempfile.TemporaryFile() as output,
        tempfile.TemporaryFile() as diagnostics,
        subprocess.Popen(
            launch,
            cwd="/",
            env={"PATH": "/usr/bin:/bin"},
            stdin=subprocess.PIPE,
            stdout=output,
            stderr=diagnostics,
            start_new_session=True,
        ) as process,
    ):
        try:
            (group / "cgroup.procs").write_text(str(process.pid))
            process.stdin.write(b"start\n")
            process.stdin.close()
            end = time.monotonic() + deadline
            while process.poll() is None:
                if time.monotonic() >= end:
                    raise BuildTimeout(
                        "isolated build exceeded its wall-clock deadline"
                    )
                if (
                    _group_value(group / "cpu.stat", "usage_usec")
                    >= cpu_seconds * 1_000_000
                ):
                    raise BuildTimeout(
                        "isolated build exceeded its aggregate CPU allowance"
                    )
                time.sleep(0.05)
            output.seek(0)
            diagnostics.seek(0, os.SEEK_END)
            diagnostics.seek(max(0, diagnostics.tell() - 1500))
            return (
                process.returncode,
                output.read(capture_bytes),
                diagnostics.read().decode("utf-8", "replace"),
                _group_value(group / "memory.events", "oom_kill"),
            )
        finally:
            if process.poll() is None:
                (group / "cgroup.kill").write_text("1")
                if process.poll() is None:
                    process.kill()
            process.wait(timeout=5)


def probe(dependencies):
    """Exercise the production boundary before accepting imported source."""
    try:
        backend = _backend(dependencies)
        with (
            tempfile.TemporaryDirectory(prefix="design-loop-probe-") as scratch,
            socket.socket(socket.AF_UNIX) as unix,
            socket.socket() as tcp,
        ):
            scratch = Path(scratch)
            secret = scratch / "private-canary"
            secret.write_text(uuid4().hex)
            source = scratch / "source"
            source.mkdir()
            (source / "canary").write_text("read-only")
            unix.bind(str(scratch / "host.sock"))
            unix.listen(1)
            tcp.bind(("127.0.0.1", 0))
            tcp.listen(1)
            paths = {
                "canary": str(secret),
                "socket": str(scratch / "host.sock"),
                "port": tcp.getsockname()[1],
                "namespaces": {
                    kind: os.readlink("/proc/self/ns/" + kind)
                    for kind in ("user", "mnt", "net", "pid", "ipc", "uts", "cgroup")
                },
            }
            status, output, errors, _ = _run(
                backend,
                source,
                dependencies,
                PROBE_SCRIPT,
                [json.dumps(paths)],
                deadline=5,
            )
            if status or output != b"isolated\n":
                raise SandboxUnavailable(
                    "namespace isolation probe failed: " + errors.strip()
                )
            allocation = (
                'require("node:child_process").spawnSync(process.execPath, '
                '["-e", "Buffer.alloc(256*1024*1024, 255)"]);'
            )
            _, _, _, killed = _run(
                backend,
                source,
                dependencies,
                allocation,
                [],
                memory=96 * MiB,
                deadline=5,
            )
            if killed < 1:
                raise SandboxUnavailable(
                    "memory cgroup did not terminate a child allocation"
                )
            detached = (
                'require("node:child_process").spawn(process.execPath, '
                '["-e", "for (;;) {}"], {detached: true}); setInterval(() => {}, 1000);'
            )
            for limits, expected in [
                ({"deadline": 1}, "wall-clock"),
                ({"deadline": 5, "cpu_seconds": 0.25}, "aggregate CPU"),
            ]:
                try:
                    _run(backend, source, dependencies, detached, [], **limits)
                except BuildTimeout as exc:
                    if expected in str(exc):
                        continue
                    raise
                raise SandboxUnavailable(
                    "process-tree limit probe did not terminate the workload"
                )
    except (
        OSError,
        ValueError,
        KeyError,
        subprocess.SubprocessError,
        SandboxUnavailable,
        BuildTimeout,
    ) as exc:
        return {"available": False, "reason": str(exc)}
    return {
        "available": True,
        "backend": "bubblewrap+cgroup-v2",
        "checks": [
            "private-filesystem",
            "read-only-inputs",
            "isolated-host-sockets",
            "isolated-network",
            "unprivileged-process",
            "aggregate-cpu",
            "process-tree-memory",
            "process-tree-deadline",
        ],
    }


def require(dependencies):
    result = probe(dependencies)
    if not result["available"]:
        raise SandboxUnavailable(result["reason"])
    return result


def compile_source(source, dependencies, edition, output):
    """Accept only bounded regular production files from the isolated compiler."""
    status, transport, errors, killed = _run(
        _backend(dependencies),
        source,
        dependencies,
        BUILD_SCRIPT,
        [],
        edition=edition,
    )
    if killed:
        raise RuntimeError("isolated build exceeded its process-tree memory limit")
    if status:
        raise RuntimeError(f"isolated build failed ({status}): {errors}")
    output.mkdir()
    names = set()
    size = 0
    for record in transport.splitlines():
        try:
            entry = json.loads(record)
            name = entry["name"]
            if not isinstance(name, str):
                raise TypeError("invalid file name")
            path = Path(name)
            if (
                path.is_absolute()
                or not path.parts
                or ".." in path.parts
                or "\\" in name
                or any(part.startswith(".") for part in path.parts)
                or any(ord(character) < 32 for character in name)
                or name in names
                or len(names) >= MAX_FILES
            ):
                raise ValueError("unsafe file name")
            data = base64.b64decode(entry["data"], validate=True)
            names.add(name)
            size += len(data)
            if size > MAX_OUTPUT_BYTES:
                raise ValueError("byte limit exceeded")
            target = output / path
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as file:
                file.write(data)
        except (
            TypeError,
            KeyError,
            ValueError,
            binascii.Error,
            FileExistsError,
        ) as exc:
            raise ValueError("invalid production bundle from isolated build") from exc
    if "index.html" not in names:
        raise ValueError("isolated build did not return its production index.html")
