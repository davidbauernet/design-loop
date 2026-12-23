"""Exercise the public CLI, using explicit simulated director decisions for Penny only."""

import argparse
import json
import subprocess
from pathlib import Path
from uuid import uuid4


def invoke(*args, state=None):
    flags = ["--request-id", str(uuid4())]
    if state:
        flags.extend(["--expected-revision", str(state["revision"])])
    proc = subprocess.run(
        ["design-loop", *args, *flags, "--json"],
        text=True,
        stdout=subprocess.PIPE,
        check=False,
    )
    if proc.returncode not in (0, 3):
        raise SystemExit(proc.stdout)
    result = json.loads(proc.stdout)
    if "run_id" in result:
        print(
            result["run_id"],
            result["number"],
            result["phase"],
            result["status"],
            result["reason"],
            flush=True,
        )
    if result.get("status") == "BLOCKED":
        raise SystemExit(result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", default="penny-" + uuid4().hex[:8])
    parser.add_argument(
        "--mode",
        default="supervised",
        choices=["supervised", "autonomous", "research_only", "creative_director"],
    )
    args = parser.parse_args()
    profile = Path(__file__).resolve().parents[1] / "examples/profile"
    invoke("init", "--project", args.project, "--brief", str(profile / "brief.yaml"))
    flags = ["--source-file", "fixture:penny"] if args.mode == "research_only" else []
    state = invoke(
        "start",
        args.project,
        "--mode",
        args.mode,
        "--offline",
        "--study",
        str(profile / "study.yaml"),
        *flags,
    )
    run = state["run_id"]
    if state["phase"] == "AWAITING_CLARIFICATION":
        state = invoke(
            "answer",
            run,
            "CLR-001",
            "--file",
            str(profile / "resolution.json"),
            state=state,
        )
    if (
        args.mode in ("supervised", "creative_director")
        and state["phase"] == "AWAITING_REVIEW"
    ):
        flags = ["--direction", "labels"] if args.mode == "creative_director" else []
        state = invoke(
            "review",
            run,
            "--action",
            "continue",
            "--reason",
            "Fixture decision to retest clearer section labels",
            *flags,
            state=state,
        )
        if (
            state["phase"] == "AWAITING_REVIEW"
            and "select" in state["pending"][0]["actions"]
        ):
            state = invoke(
                "review",
                run,
                "--action",
                "select",
                "--reason",
                "Fixture decision to validate the qualifying revision",
                state=state,
            )
    print(state["artifact_paths"]["index"])
    if state["status"] != "FINISHED":
        raise SystemExit("Pilot requires inspection")


if __name__ == "__main__":
    main()
