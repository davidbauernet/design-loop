"""Prepare a Penny checkpoint, run an approved participant, or replay saved evidence."""

import argparse
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from design_loop import release, workspace_inference, workspace_live
from design_loop.adapters import fireworks_auth, inference
from design_loop.heartbeat import heartbeat
from design_loop.storage import Ledger
from design_loop.workspace import Workspace

CHECKPOINT = Path("test-results/penny-release")
EVIDENCE = Path("test-results/participant")


def prepare(proof):
    saved = json.loads(proof.read_bytes())
    if saved["execution"] != "sandboxed-fixture":
        raise ValueError("sandboxed fixture required")
    with Ledger(Path("projects") / saved["project"]) as ledger:
        rid = saved["run_id"]
        c = Workspace(ledger, rid, ledger.project_for_run(rid))
        if not c.sandboxed or c.run["phase"] != "TESTING":
            raise ValueError("fresh sandboxed Penny release required")
        release.verify(c)
        ledger.backup(CHECKPOINT)


def replay(backup, base=None):
    """Verify a fresh restore without invoking a worker or publishing private inputs."""
    with (
        TemporaryDirectory() as tmp,
        Ledger.restore(backup, Path(tmp) / "participant", base=base) as ledger,
    ):
        ((rid,),) = ledger.conn.execute("SELECT id FROM runs").fetchall()
        c = Workspace(ledger, rid, ledger.project_for_run(rid))
        audit = release.verify(c)
        result = workspace_inference.audit(c)
        if c.status()["inference"]["scored_study"]:
            raise ValueError("unexpected scored study")
        return {
            "verified": audit["verified"],
            "artifacts": audit["artifacts"],
            "participant": result,
            "scored_study": False,
        }


def run():
    if (
        os.environ.get("APPROVE_INFERENCE") != "BILL ONE SESSION"
        or os.environ.get("GITHUB_RUN_ATTEMPT") != "1"
    ):
        raise ValueError("a fresh, explicitly approved dispatch is required")
    authorization = workspace_live.Authorization.configured()
    if authorization.model != os.environ.get("DESIGN_LOOP_MODEL"):
        raise ValueError("the participant model must match the approved dispatch model")
    with Ledger.restore(CHECKPOINT, "projects/participant") as ledger:
        (rid,) = ledger.conn.execute("SELECT id FROM runs").fetchone()
        pid = ledger.project_for_run(rid)
        try:
            with ledger.lease(pid) as lease:
                c = Workspace(ledger, rid, pid, lease)
                with heartbeat(c):
                    token = fireworks_auth.authenticate()
                    settings, _ = authorization.confirm(
                        token, c.config.limits.max_output_tokens_per_call
                    )
                    result = workspace_inference.collect(
                        c,
                        inference.Fireworks(token),
                        settings,
                        cap_usd=authorization.cap_usd,
                    )
        finally:
            # Retain partial captures, usage and unresolved reservations on failure.
            ledger.backup(EVIDENCE, base=CHECKPOINT)
        print(json.dumps(result, sort_keys=True))
        if not result["counted"]:
            raise RuntimeError("participant session lacked valid evidence")


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--prepare", type=Path)
    mode.add_argument("--replay", type=Path)
    mode.add_argument("--billable-session", action="store_true")
    parser.add_argument(
        "--base", type=Path, help="Original penny-release for a split replay"
    )
    args = parser.parse_args()
    if args.base and not args.replay:
        parser.error("--base requires --replay")
    if args.prepare:
        prepare(args.prepare)
    elif args.replay:
        print(json.dumps(replay(args.replay, args.base), sort_keys=True))
    else:
        run()
