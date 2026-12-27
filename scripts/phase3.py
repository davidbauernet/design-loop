"""Run the scripted Penny failure/repair exercise in a fresh private project."""

import argparse
import json
import os
from pathlib import Path

from design_loop import cli
from design_loop.adapters.build import ROOT
from design_loop.job_cli import Decision
from design_loop.storage import Ledger, new_id
from design_loop.workspace import Workspace

PROFILE = ROOT / "examples/profile"


def command(*args, expected=0):
    result, code = cli.dispatch(
        cli.parser().parse_args([str(a) for a in args] + ["--json"])
    )
    if code != expected:
        if args[0] == "build" and (qa := result.get("latest_qa")):
            root = Path(result["artifact_paths"]["repository"]).parent
            checks = json.loads(
                (root / qa["qa_path"] / "functionality.json").read_bytes()
            )
            failed = [
                (row["device"], check["key"], check.get("reason"))
                for row in checks
                for check in row["checks"]
                if check["result"] != "pass"
            ]
            if failed:
                raise RuntimeError(f"production behavior checks failed {failed}")
        raise RuntimeError(f"unexpected exit {code} from {args[0]}: {result}")
    return result


def change(state, verb, *args, expected=3, request=None):
    return command(
        verb,
        state["run_id"],
        *args,
        "--expected-revision",
        state["revision"],
        "--request-id",
        request or new_id(),
        expected=expected,
    )


def exercise(sandbox_jobs):
    name = "phase3-" + new_id()
    created = command("init", "--project", name, "--brief", PROFILE / "brief.yaml")
    flags = ["--sandbox-jobs"] if sandbox_jobs else []
    asked = command(
        "start",
        name,
        "--offline",
        "--source-ref",
        "fixture:penny",
        "--study",
        PROFILE / "study.yaml",
        *flags,
        expected=3,
    )
    paused = change(asked, "pause")
    resumed = change(paused, "resume")
    if (
        asked["pending"] != resumed["pending"]
        or resumed["pending"][0]["key"] != "CLR-001"
    ):
        raise RuntimeError("the original clarification did not survive recovery")
    rid = asked["run_id"]
    # Only the synthetic exercise supplies this scripted designer decision.
    with Ledger(created["path"]) as ledger:
        pid = ledger.project_for_run(rid)
        with ledger.lease(pid) as token:
            controller = Workspace(ledger, rid, pid, token)
            channel = controller.claim()
            answer = Decision.model_validate_json(
                (PROFILE / "workspace-answer.json").read_bytes()
            )
            reply = controller.execute(channel, designer_answer=answer)
            controller.submit(channel, reply, new_id())
            controller.drive()
            decision = controller.read("resolution", controller.iid)
            frames = len(controller.read("inventory", controller.iid))
            specs = len(controller.read("spec", controller.iid)["interactions"])
    handoff = command("status", rid)
    key = new_id()
    result = change(handoff, "build", "--repair-drill", expected=0, request=key)
    if result != change(handoff, "build", "--repair-drill", expected=0, request=key):
        raise RuntimeError("build receipt was not replayable")
    verified = command("verify", rid)
    if (
        result["phase"] != "TESTING"
        or not result["release"]
        or len(verified["attempts"]) != 2
    ):
        raise RuntimeError(
            "expected a failed candidate and a separately verified repair"
        )
    return {
        "project": name,
        "execution": asked["execution"],
        "browser": json.loads(
            (
                Path(created["path"])
                / verified["attempts"][-1]["qa_path"]
                / "result.json"
            ).read_bytes()
        )["environment"],
        "approved_frames": frames,
        "interactions": specs,
        "decision": decision,
        "phase": result["phase"],
        "synthetic": True,
        "base_commit": asked["base_commit"],
        **verified,
    }


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--sandbox-jobs",
        action="store_true",
        help="require delegated Linux isolation for the scripted role CLIs",
    )
    print(json.dumps(exercise(parser.parse_args().sandbox_jobs), indent=2))
