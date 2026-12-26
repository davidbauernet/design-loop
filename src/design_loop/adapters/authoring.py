"""Disposable, role-scoped authoring shells and their capability probe."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import tempfile
from pathlib import Path
from uuid import uuid4

from ..job_cli import CLIENT, MAX_REQUEST_BYTES, JobRequest, parse_request, write_packet
from . import sandbox
from .sandbox import SandboxUnavailable

OUTPUT_BYTES = 16 * sandbox.MiB
ROLE_SCOPES = {"designer": "design", "engineer": "prototype"}

SHELL_PROOF = r"""
set -eu
role="$1"
scope="$2"
IFS= read -r assigned < /input/role.txt
[[ "$assigned" == "$role" ]]
[[ "$PWD" == /work ]]
[[ ! -e /tmp/session-marker ]]
printf '%s\n' "$role" > /tmp/session-marker
printf '%s\n' "$role" > "/work/$scope/proposal.txt"
exec /runtime/node /input/boundary.cjs "$@"
"""

BOUNDARY_PROOF = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const net = require("node:net");
const [role, scope, spec] = process.argv.slice(2);
const { canaries, socket, port, namespaces, bytes } = JSON.parse(spec);
const output = "/work/" + scope;
const blocked = e => ["EACCES", "ENOENT", "EROFS", "EPERM"].includes(e.code);

for (const path of [...canaries, "/work/.git", "/input/.git"]) {
  assert.throws(() => fs.readFileSync(path), blocked, "private input must be inaccessible");
}
for (const path of [
  "/input/role.txt", "/work/leak", "/work/.git", "/.git", "/dev/leak",
  "/work/node_modules/.design-loop-write-probe",
  output + "/../" + (scope === "design" ? "prototype" : "design") + "/proposal.txt",
]) {
  assert.throws(() => fs.writeFileSync(path, "out of scope"), blocked, path);
}
for (const path of ["/tmp/session-marker", output + "/proposal.txt"]) {
  assert.equal(fs.readFileSync(path, "utf8"), role + "\n");
}
assert.throws(
  () => fs.writeFileSync(output + "/oversized", Buffer.alloc(bytes + 4096)),
  e => e.code === "ENOSPC",
  "output tmpfs must enforce its capacity"
);
assert.notEqual(process.getuid(), 0);
const status = fs.readFileSync("/proc/self/status", "utf8");
assert.match(status, /^CapEff:\s+0+$/m);
assert.match(status, /^NoNewPrivs:\s+1$/m);
for (const [kind, host] of Object.entries(namespaces)) {
  assert.notEqual(fs.readlinkSync("/proc/self/ns/" + kind), host, kind);
}
for (const key of Object.keys(process.env)) {
  assert.ok(["PATH", "HOME", "PWD", "TMPDIR", "TZ", "SHLVL", "_"].includes(key),
    "unexpected environment input");
}
assert.equal(process.env.HOME, "/tmp");

function unreachable(options) {
  return new Promise((resolve, reject) => {
    const connection = net.connect(options);
    connection.once("error", resolve);
    connection.once("connect", () => {
      connection.destroy();
      reject(new Error("host connection available"));
    });
  });
}

Promise.all([unreachable({path: socket}), unreachable({host: "127.0.0.1", port})])
  .then(() => console.log("isolated " + role))
  .catch(error => { console.error(error.message); process.exitCode = 1; });
"""


def _shell_mounts(backend) -> list[str]:
    bash = shutil.which("bash")
    if not bash:
        raise SandboxUnavailable("Bash is required for the authoring shell probe")
    bash = str(Path(bash).resolve(strict=True))
    library_mounts = sandbox._library_mounts(bash)
    # Node and Bash can share the same runtime libraries.
    node_mounts = backend[3]
    libraries = [
        flag
        for i in range(0, len(library_mounts), 3)
        if library_mounts[i + 2] not in node_mounts[2::3]
        for flag in library_mounts[i : i + 3]
    ]
    return ["--ro-bind", bash, "/runtime/bash", *libraries]


def _writable_scope(scope: str) -> list[str]:
    output = "/work/" + scope
    return ["--size", str(OUTPUT_BYTES), "--tmpfs", output, "--chmod", "0777", output]


def _prove_roles(dependencies: Path) -> list[str]:
    backend = sandbox._backend(dependencies)
    shell_mounts = _shell_mounts(backend)
    with (
        tempfile.TemporaryDirectory(prefix="design-loop-authoring-") as directory,
        socket.socket(socket.AF_UNIX) as unix,
        socket.socket() as tcp,
    ):
        root = Path(directory)
        private = {}
        for name in (
            "project/.git/refs/heads/main",
            "project/ledger.sqlite",
            "sibling/proposal.txt",
            "operator/credentials.txt",
            "private/prompt.txt",
            "archive/build/index.html",
        ):
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            private[path] = uuid4().hex
            path.write_text(private[path])
        unix.bind(str(root / "host.sock"))
        unix.listen(1)
        tcp.bind(("127.0.0.1", 0))
        tcp.listen(1)
        spec = json.dumps(
            {
                "canaries": [str(path) for path in private],
                "socket": str(root / "host.sock"),
                "port": tcp.getsockname()[1],
                "namespaces": {
                    kind: os.readlink(f"/proc/self/ns/{kind}")
                    for kind in ("user", "mnt", "net", "pid", "ipc", "uts", "cgroup")
                },
                "bytes": OUTPUT_BYTES,
            }
        )
        for role, scope in ROLE_SCOPES.items():
            source = root / ("input-" + role)
            source.mkdir()
            (source / "role.txt").write_text(role + "\n")
            (source / "boundary.cjs").write_text(BOUNDARY_PROOF)
            status, stdout, stderr, killed = sandbox._run_isolated(
                backend,
                source,
                dependencies,
                [
                    "/runtime/bash",
                    "--noprofile",
                    "--norc",
                    "-c",
                    SHELL_PROOF,
                    "design-loop-authoring",
                    role,
                    scope,
                    spec,
                ],
                options=[*shell_mounts, *_writable_scope(scope)],
                readonly_root=True,
                deadline=5,
                cpu_seconds=2,
            )
            if status or killed or stdout != f"isolated {role}\n".encode("ascii"):
                detail = stderr.strip() or "shell did not return its success marker"
                raise SandboxUnavailable(
                    f"{role} shell isolation probe failed: {detail}"
                )
        if any(path.read_text() != value for path, value in private.items()):
            raise SandboxUnavailable("authoring probe modified a private canary")
    return list(ROLE_SCOPES)


def probe(dependencies: Path) -> dict:
    """Check the real boundary with synthetic role inputs before allowing dispatch."""
    build = sandbox.probe(dependencies)
    if not build["available"]:
        return {"available": False, "reason": build["reason"]}
    try:
        roles = _prove_roles(dependencies)
    except (
        OSError,
        ValueError,
        KeyError,
        subprocess.SubprocessError,
        SandboxUnavailable,
        sandbox.BuildTimeout,
    ) as exc:
        return {"available": False, "reason": str(exc)}
    return {
        "available": True,
        "backend": build["backend"],
        "checks": [
            *build["checks"],
            "git-and-ledger-omitted",
            "sibling-and-private-inputs-omitted",
            "clean-shell-environment",
            "role-scoped-writes",
            "fresh-shell-scratch",
            "bounded-output-filesystem",
        ],
        "roles": roles,
    }


def require(dependencies: Path) -> dict:
    result = probe(dependencies)
    if not result["available"]:
        raise SandboxUnavailable(result["reason"])
    return result


def run_job(
    dependencies: Path, *, packet: dict, inputs: Path, script: str
) -> JobRequest:
    """Run one shell and collect exactly one proposal from its stdout.

    The caller projects approved inputs and binds the role and lease independently.
    Files in inputs appear under the read-only approved/ directory in the job cwd.
    Scratch changes are discarded once the shell stops.
    """
    if not script or len(script.encode("utf-8")) > MAX_REQUEST_BYTES:
        raise ValueError("authoring script is empty or exceeds the byte limit")
    require(dependencies)
    backend = sandbox._backend(dependencies)
    with tempfile.TemporaryDirectory(prefix="design-loop-job-") as directory:
        root = Path(directory)
        source = root / "input"
        source.mkdir()
        role = write_packet(source / "job.json", packet)
        scope = ROLE_SCOPES[role]
        approved = root / "approved"
        sandbox.copy_reference(inputs, approved)
        shutil.copyfile(CLIENT, source / "job_cli.mjs")
        launcher = root / "design-loop"
        launcher.write_text(
            '#!/runtime/bash\nexec /runtime/node /input/job_cli.mjs /input/job.json "$@"\n',
            encoding="utf-8",
        )
        launcher.chmod(0o500)
        status, stdout, stderr, killed = sandbox._run_isolated(
            backend,
            source,
            dependencies,
            [
                "/runtime/bash",
                "--noprofile",
                "--norc",
                "-c",
                'set -eu\ncd "$1"\nshift\n' + script,
                "design-loop-job",
                "/work/" + scope,
            ],
            options=[
                *_shell_mounts(backend),
                *_writable_scope(scope),
                "--ro-bind",
                str(approved),
                "/work/" + scope + "/approved",
                "--ro-bind",
                str(launcher),
                "/runtime/design-loop",
            ],
            readonly_root=True,
            capture_bytes=MAX_REQUEST_BYTES + 1,
        )
    if killed or status:
        raise ValueError(
            f"isolated authoring shell stopped ({status}): {stderr.strip()}"
        )
    return parse_request(stdout, role=role)
