"""Validate the Phase 5 winner with a simulated interruption and offline restore."""

import argparse
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from phase3 import change, command
from phase3 import exercise as phase3
from phase4 import exercise as phase4
from phase5 import exercise as phase5

from design_loop import workspace_archive
from design_loop.storage import ConflictError, Ledger, new_id
from design_loop.workspace import Workspace


def exercise(proof):
    rid = proof["run_id"]
    ready = command("status", rid)
    if "validate" not in ready["next_actions"] or not proof["synthetic"]:
        raise RuntimeError("expected an unused synthetic Phase 5 validation checkpoint")
    root = Path(ready["artifact_paths"]["repository"]).parent
    winner = ready["selection"]["candidate"]
    with Ledger(root) as ledger:
        original = workspace_archive.load(ledger, winner)

    checkpoint = Workspace.checkpoint

    def interrupt(c, reason, *args, **kwargs):
        receipt = checkpoint(c, reason, *args, **kwargs)
        if reason == "record browser attempt":
            raise RuntimeError(
                "exercise interruption after the first validation receipt"
            )
        return receipt

    request = new_id()
    with patch.object(Workspace, "checkpoint", interrupt):
        blocked = change(ready, "validate", expected=5, request=request)
    if "exercise interruption" not in blocked["reason"] or blocked != change(
        ready, "validate", expected=5, request=request
    ):
        raise RuntimeError("interruption did not preserve the original request")
    done = change(blocked, "resume", expected=0)
    validation = done["validation"]
    if (
        done["phase"] != "COMPLETE"
        or done["status"] != "FINISHED"
        or validation["outcome"] != "validated"
        or validation["iteration"] != winner
        or validation["commit"] != original["commit"]
        or validation["build_digest"] != original["build_digest"]
        or validation["counted"] != 8
        or validation["metrics"]["completion"] != 100
        or done["research"] != ready["research"]
    ):
        raise RuntimeError(f"unexpected holdout result {validation}")
    try:
        change(done, "validate", expected=0)
    except ConflictError:
        pass
    else:
        raise RuntimeError("a spent holdout was dispatched twice")
    audit = command("verify", rid)
    if audit["validation"] != validation:
        raise RuntimeError("validation cannot be reproduced")
    with TemporaryDirectory() as tmp:
        with Ledger(root) as ledger:
            if workspace_archive.load(ledger, winner) != original:
                raise RuntimeError("the frozen winner changed")
            rows = ledger.conn.execute(
                """SELECT a.id,s.attempt,s.counted,s.outcome,
                 json_extract(d.body,'$.receipt.capture.context') AS context
                 FROM assignments a JOIN sessions s ON s.assignment=a.id
                 JOIN documents d ON d.id=s.result WHERE a.iteration=? AND a.cohort='holdout'""",
                (winner,),
            ).fetchall()
            counted = [r for r in rows if r["counted"]]
            if (
                len(counted) != 8
                or len({r["id"] for r in counted}) != 8
                or len({r["context"] for r in counted}) != 8
                or any(r["outcome"] != "interrupted" for r in rows if not r["counted"])
            ):
                raise RuntimeError("validation attempts were mixed, duplicated or lost")
            backup = ledger.backup(Path(tmp) / "backup")
        with (
            Ledger.restore(backup, Path(tmp) / "projects" / root.name),
            patch.dict(os.environ, DESIGN_LOOP_PROJECTS=str(Path(tmp) / "projects")),
        ):
            if command("verify", rid) != audit:
                raise RuntimeError("restored validation differs from the original")
    return {
        "project": root.name,
        "run_id": rid,
        "synthetic": True,
        "execution": done["execution"],
        "phase": done["phase"],
        "selection": done["selection"],
        "validation": validation,
        "interruption_recovered": True,
        "holdout_reuse_blocked": True,
        "restored_and_verified": True,
    }


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--phase5", type=Path)
    source.add_argument("--sandbox-jobs", action="store_true")
    args = parser.parse_args()
    proof = (
        json.loads(args.phase5.read_bytes())
        if args.phase5
        else phase5(phase4(phase3(args.sandbox_jobs)))
    )
    print(json.dumps(exercise(proof), indent=2))
