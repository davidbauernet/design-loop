"""Prepare a credential-free Penny checkpoint or run one explicitly approved participant."""

import argparse
import json
import os
from pathlib import Path

from design_loop import budgets, release, workspace_inference
from design_loop.adapters import fireworks_auth, inference, participant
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


def run():
    if (
        os.environ.get("APPROVE_INFERENCE") != "BILL ONE SESSION"
        or os.environ.get("GITHUB_RUN_ATTEMPT") != "1"
    ):
        raise ValueError("a fresh, explicitly approved dispatch is required")
    model = inference.validate_model(os.environ["DESIGN_LOOP_MODEL"])
    input_rate = os.environ["DESIGN_LOOP_INPUT_USD_PER_MILLION"]
    output_rate = os.environ["DESIGN_LOOP_OUTPUT_USD_PER_MILLION"]
    cap = budgets.usd_to_microdollars(os.environ["DESIGN_LOOP_CAP_USD"])
    if not 0 < cap < 2**63:
        raise ValueError("a positive, bounded USD cap is required")
    with Ledger.restore(CHECKPOINT, "projects/participant") as ledger:
        (rid,) = ledger.conn.execute("SELECT id FROM runs").fetchone()
        pid = ledger.project_for_run(rid)
        try:
            with ledger.lease(pid) as lease:
                c = Workspace(ledger, rid, pid, lease)
                with heartbeat(c):
                    token = fireworks_auth.authenticate()
                    context = fireworks_auth.verify_model(
                        token, model, input_rate, output_rate
                    )
                    result = workspace_inference.collect(
                        c,
                        inference.Fireworks(token),
                        participant.ModelSettings(
                            model, context, input_rate, output_rate
                        ),
                        cap_usd=cap / 1_000_000,
                    )
        finally:
            # Retain partial captures, usage and unresolved reservations on failure.
            ledger.backup(EVIDENCE)
        print(json.dumps(result, sort_keys=True))
        if not result["counted"]:
            raise RuntimeError("participant session lacked valid evidence")


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--prepare", type=Path)
    mode.add_argument("--billable-session", action="store_true")
    args = parser.parse_args()
    if args.prepare:
        prepare(args.prepare)
    else:
        run()
