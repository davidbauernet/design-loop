"""Exercise a blinded Penny study and a scripted, explicitly submitted review."""

import argparse
import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from phase3 import change, command
from phase3 import exercise as phase3

from design_loop.adapters.build import TEMPLATE, clean_env
from design_loop.storage import Ledger, new_id

# Exercise the installed Truecanvas writer against a disposable page, outside
# the tested tree. Nothing from this synthetic discussion is human approval.
COMMENT = """
import { Comments } from "truecanvas/core";
const [root, frame, x, y] = process.argv.slice(1);
const comments = new Comments({ root, canvasDir: "." });
const thread = comments.add("Penny", {
    frame, x: Number(x), y: Number(y), author:{kind:"user", name:"Fixture reviewer"},
    text:"Can we make the next step easier to recognize here?"
});
comments.reply("Penny", thread.id, "Keep the working save and recovery behavior.",
    {kind:"agent", name:"Scripted designer"});
console.log(thread.id);
"""


def review(state):
    rid = state["run_id"]
    finding_id = state["research"]["findings"][0]
    finding = command("report", rid, "--finding", finding_id)["finding"]
    anchor = finding["anchors"][0]
    # The demonstration pin belongs to the reviewer. An observation without
    # coordinates must not be turned into an invented participant click.
    project = Path(state["artifact_paths"]["repository"]).parent
    qa = project / state["release"]["qa_path"]
    boxes = json.loads((qa / "geometry.json").read_bytes())
    point = anchor["point"]
    if not point:
        screen, device = anchor["frame_id"].rsplit("-", 1)
        rows = boxes["devices"][boxes["device_order"].index(device)]
        elements = next(row["comparisons"] for row in rows if row["screen"] == screen)
        box = next((e for e in elements if e["key"] == "edit-profile"), elements[0])[
            "actual"
        ]
        point = [
            round(box["x"] + box["width"] / 2),
            round(box["y"] + box["height"] / 2),
        ]
    with TemporaryDirectory() as tmp:
        source = Path(tmp) / "Penny.comments.json"
        thread_id = subprocess.run(
            [
                "node",
                "--input-type=module",
                "-e",
                COMMENT,
                tmp,
                anchor["frame_id"],
                *map(str, point),
            ],
            cwd=TEMPLATE,
            env=clean_env(),
            capture_output=True,
            timeout=20,
            check=True,
            text=True,
        ).stdout.strip()

        def send(current, payload=None):
            path = source
            args = ["--finding", finding_id]
            if payload is not None:
                path = Path(tmp) / "command.json"
                path.write_text(json.dumps(payload))
                args = []
            return change(
                current,
                "feedback",
                "--target",
                current["research"]["review_id"],
                "--file",
                path,
                *args,
                expected=0,
            )

        state = send(state)
        duplicate = send(state)
        if state["research"] != duplicate["research"]:
            raise RuntimeError("importing a comment twice changed the review")
        preview = command("report", rid, "--threads", thread_id)
        sent = send(duplicate, preview["submit"])
        brief = command("report", rid)["feedback"]["briefs"][-1]
        inbox = command("inbox", rid)["designer_briefs"]
        if not any(
            b["id"] == brief["brief_id"] and b["brief"] == preview["brief"]
            for b in inbox
        ):
            raise RuntimeError("the designer did not receive the previewed brief")
        response = send(
            sent,
            {
                "action": "disposition",
                "thread_id": thread_id,
                "brief_id": brief["brief_id"],
                "response": "adapt",
                "rationale": "The scripted sessions suggest friction. Keep the working behavior and test the wording separately.",
                "proposal": finding["recommendation"],
            },
        )
        for action in ("resolve", "reopen"):
            response = send(response, {"thread_id": thread_id, "action": action})
    result = command("report", rid, "--finding", finding_id)
    feedback = result["feedback"]
    thread = feedback["threads"][0]
    disposition = feedback["dispositions"][0]
    if (
        thread["finding_ref"] != finding_id
        or thread["frame_id"] != anchor["frame_id"]
        or thread["status"] != "open"
        or len(thread["messages"]) != 2
        or disposition["thread_id"] != thread_id
        or disposition["finding_ref"] != finding_id
        or response["phase"] != "AWAITING_REVIEW"
    ):
        raise RuntimeError("finding, frame and discussion links were lost")
    return {
        "finding": finding_id,
        "frame": thread["frame_id"],
        "thread": thread_id,
        "disposition": disposition["response"],
        "brief": brief["brief_id"],
        "board": result["path"],
    }


def exercise(proof):
    rid = proof["run_id"]
    ready = command("status", rid)
    if ready["phase"] != "TESTING" or not ready["release"]:
        raise RuntimeError("expected a verified Phase 3 checkpoint")
    request = new_id()
    state = change(ready, "study", "--retry-drill", expected=0, request=request)
    if state != change(ready, "study", "--retry-drill", expected=0, request=request):
        raise RuntimeError("duplicate study request changed the result")
    summary = state["research"]
    if (
        state["phase"] != "AWAITING_REVIEW"
        or summary["counted"] != 8
        or not summary["coverage_complete"]
        or summary["attempts"] != 9
        or not summary["findings"]
    ):
        raise RuntimeError(f"unexpected development panel result {summary}")
    project = Path(ready["artifact_paths"]["repository"]).parent
    with Ledger(project) as ledger:
        rows = ledger.conn.execute(
            """SELECT s.attempt,s.assignment,s.outcome,s.counted,d.body
            FROM sessions s JOIN documents d ON d.id=s.result WHERE d.run=? ORDER BY s.assignment,s.attempt""",
            (rid,),
        ).fetchall()
        contexts = [
            json.loads(row["body"])["receipt"]["capture"]["context"] for row in rows
        ]
        stopped = [
            s for s in rows if s["outcome"] == "interrupted" and not s["counted"]
        ]
        if (
            len(set(contexts)) != 9
            or len(stopped) != 1
            or not any(
                row["assignment"] == stopped[0]["assignment"]
                and row["attempt"] == 2
                and row["counted"]
                for row in rows
            )
        ):
            raise RuntimeError("isolated retry was not demonstrated")
    discussion = review(state)
    audit = command("verify", rid)
    if (
        audit["research"]["aggregate"] != summary["aggregate"]
        or audit["research"]["build_ref"] != ready["release"]["commit"]
    ):
        raise RuntimeError("review changed the measured score or build")
    return {
        "project": proof["project"],
        "run_id": rid,
        "synthetic": True,
        "phase": state["phase"],
        "execution": ready["execution"],
        "distinct_contexts": len(set(contexts)),
        "verified": audit["verified"],
        "artifacts": audit["artifacts"],
        "research": audit["research"],
        "discussion": discussion,
    }


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--sandbox-jobs", action="store_true")
    source.add_argument(
        "--phase3",
        type=Path,
        help="continue a verified Phase 3 exercise from its JSON summary",
    )
    args = parser.parse_args()
    proof = (
        json.loads(args.phase3.read_bytes())
        if args.phase3
        else phase3(args.sandbox_jobs)
    )
    print(json.dumps(exercise(proof), indent=2))
