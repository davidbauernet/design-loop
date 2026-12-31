"""Exercise publication recovery, a supervised retest, selection and offline playback."""

import argparse
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from phase3 import PROFILE, change, command
from phase3 import exercise as phase3
from phase4 import exercise as phase4

from design_loop import workspace_archive
from design_loop.adapters import build, workspace_build
from design_loop.storage import IntegrityError, Ledger


def review(state, action, reason, *args, expected=0):
    return change(
        state,
        "review",
        "--action",
        action,
        "--reason",
        reason,
        "--target",
        state["research"]["review_id"],
        "--target-revision",
        state["research"]["review_revision"],
        *args,
        expected=expected,
    )


def exercise(proof):
    rid = proof["run_id"]
    initial = command("status", rid)
    first = initial["active_iteration"]
    publish = workspace_archive._publish

    def lose_receipt(*args):
        publish(*args)
        raise RuntimeError("deliberately lost archive publication receipt")

    with patch.object(
        workspace_archive, "_publish", side_effect=lose_receipt
    ) as effect:
        blocked = review(
            initial,
            "continue",
            "Test clearer section labels and preserve layout.",
            "--change",
            "labels",
            "--thread",
            proof["discussion"]["thread"],
            expected=5,
        )
        if blocked["phase"] != "FINALIZING" or effect.call_count != 1:
            raise RuntimeError(f"publication interruption failed {blocked['reason']}")
    with patch.object(
        workspace_archive,
        "_publish",
        side_effect=AssertionError("duplicate publication"),
    ):
        child = change(blocked, "resume", expected=0)
    if (
        child["parent"] != first
        or child["iteration_number"] != 2
        or not child["handoff"]
    ):
        raise RuntimeError("child was not prepared from the published parent")
    second = child["active_iteration"]
    built = change(child, "build", expected=0)
    tested = change(built, "study", expected=0)
    result = command("verify", rid)["research"]
    retest = result["retest"]
    if (
        result["counted"] != 8
        or result["attempts"] != 8
        or not result["qualifies"]
        or not retest["comparable"]
        or result["comparisons"]["parent"]["review_reasons"]
        or result["comparisons"]["best"]["overall_delta"] != 17.5
        or retest["disposition"]["thread_id"] != proof["discussion"]["thread"]
        or retest["baseline"]["earned"] != 7
        or retest["observed"]["earned"] != 8
        or result["metrics"]["completion"] != 100
        or result["aggregate"] != 98.75
    ):
        raise RuntimeError(f"unexpected synthetic retest {result}")
    chosen = review(
        tested,
        "select",
        "Use the eligible development winner for independent validation.",
        "--candidate",
        second,
    )
    if (
        chosen["phase"] != "VALIDATING"
        or chosen["selection"]["candidate"] != second
        or command("verify", rid)["selection"] != chosen["selection"]
    ):
        raise RuntimeError("winner was not reserved for validation")
    return inspect_history(proof, chosen)


def inspect_history(proof, chosen):
    first, second = chosen["parent"], chosen["active_iteration"]
    root = Path(chosen["artifact_paths"]["repository"]).parent
    archives = command("archive", "list", proof["project"])["archives"]
    if [a["iteration"] for a in archives] != [first, second]:
        raise RuntimeError("expected both frozen main iterations")
    before = command("archive", "play", first, "--frame", "overview-mobile")
    flags = ["--sandbox-jobs"] if proof["execution"] == "sandboxed-fixture" else []
    fork = command(
        "start",
        proof["project"],
        "--offline",
        "--from-iteration",
        first,
        "--branch",
        "editorial",
        "--study",
        PROFILE / "study.yaml",
        *flags,
    )
    if (
        fork["iteration_number"] != 1
        or fork["parent"] != first
        or fork["base_commit"] != archives[0]["commit"]
        or build._git_ref(root / "repository", "refs/heads/main")
        != archives[1]["commit"]
    ):
        raise RuntimeError("fork changed main or used the wrong snapshot")
    with TemporaryDirectory() as scratch:
        # Change the fork's disposable working copy only. Never publish a
        # fixture edit, write to a sealed build or run code from the fork.
        temp = Path(scratch)
        work = temp / "editorial"
        workspace_build._materialize(root / "repository", fork["source_commit"], work)
        for name, old, new in [
            ("styles.css", "--green: #194a36", "--green: #990000"),
            ("PennyFrame.tsx", "export ", "// shared component edit\nexport "),
        ]:
            component = work / "src" / name
            original = component.read_text()
            if old not in original:
                raise RuntimeError(f"fixture dependency absent {name}")
            component.write_text(original.replace(old, new, 1))
        with Ledger(root) as ledger:
            backup = ledger.backup(temp / "backup")
        with Ledger.restore(backup, temp / "restored") as ledger:
            from design_loop import archive_views

            a = workspace_archive.load(ledger, first)
            saved = archive_views.play(ledger, a, "save-success-mobile")
            reset = archive_views.play(ledger, a, "professional-editor-mobile")
            restored = archive_views.play(ledger, a, "overview-mobile")
            if (
                saved["diagnostics"]["saves"] != 1
                or reset["diagnostics"]["saves"]
                or saved["origin"] == reset["origin"]
                or not reset["matches_qa"]
                or restored["screenshot_digest"] != before["screenshot_digest"]
                or restored["build_digest"] != before["build_digest"]
            ):
                raise RuntimeError("restored playback did not preserve the parent")
            # Degrade only the disposable restore.
            index = ledger.root / a["bundle_path"] / "index.html"
            index.rename(index.with_suffix(".missing"))
            try:
                workspace_archive.load(ledger, first)
            except IntegrityError:
                degraded = archive_views.show(ledger, a)
                if degraded["playable"] or not degraded["unavailable"]:
                    raise RuntimeError("missing bundle was playable")
            else:
                raise RuntimeError("missing bundle passed verification")
    compare = command("archive", "compare", first, second)
    after = command("archive", "play", second, "--frame", "overview-mobile")
    if (
        not compare["comparable"]
        or compare["matched"] != 28
        or compare["changes"]["overall"] != 17.5
        or not all(a["matches_qa"] for a in (before, after))
        or after["build_digest"] == before["build_digest"]
    ):
        raise RuntimeError("unexpected archive comparison or playback")
    return {
        "project": proof["project"],
        "run_id": proof["run_id"],
        "synthetic": True,
        "phase": chosen["phase"],
        "execution": chosen["execution"],
        "archives": archives,
        "selection": chosen["selection"],
        "retest": chosen["research"]["retest"],
        "comparison": compare["index"],
        "matched": compare["matched"],
        "fork": fork["active_iteration"],
        "publication_recovered": True,
        "restored_parent_matches": True,
        "save_and_reset": True,
        "missing_bundle_rejected": True,
        "playback_matches_qa": True,
    }


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--sandbox-jobs", action="store_true")
    source.add_argument("--phase4", type=Path)
    args = parser.parse_args()
    proof = (
        json.loads(args.phase4.read_bytes())
        if args.phase4
        else phase4(phase3(args.sandbox_jobs))
    )
    print(json.dumps(exercise(proof), indent=2))
