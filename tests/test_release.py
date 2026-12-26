"""Phase 3 gates fail closed, including at the Phase 2 handoff boundary."""

import json

import pytest

from design_loop import cli, config, release, research, workspace_qa
from design_loop.adapters import build
from design_loop.evaluation import REQUIRED_GATE_KEYS
from design_loop.storage import ConflictError, IntegrityError, Ledger, new_id

PROFILE = build.ROOT / "examples/profile"


def invoke(*args):
    return cli.dispatch(cli.parser().parse_args([str(a) for a in args] + ["--json"]))


def mutate(state, *args):
    return invoke(
        args[0],
        state["run_id"],
        *args[1:],
        "--request-id",
        new_id(),
        "--expected-revision",
        state["revision"],
    )


@pytest.fixture
def waiting(monkeypatch, tmp_path):
    monkeypatch.setenv("DESIGN_LOOP_PROJECTS", str(tmp_path))
    invoke("init", "--project", "penny", "--brief", PROFILE / "brief.yaml")
    state, code = invoke(
        "start",
        "penny",
        "--source-ref",
        "fixture:penny",
        "--offline",
        "--study",
        PROFILE / "study.yaml",
    )
    assert code == 3, state
    return state


def test_unresolved_or_incompatible_answer_cannot_build(waiting, tmp_path):
    with pytest.raises(ConflictError):
        mutate(waiting, "build")
    with pytest.raises(ConflictError):
        invoke("verify", waiting["run_id"])
    other = tmp_path / "other.json"
    other.write_text(
        json.dumps(
            {"destination": "profile.professional.editor", "rationale": "Different tab"}
        )
    )
    state, code = mutate(waiting, "answer", "CLR-001", "--file", other)
    assert code == 0
    with pytest.raises(ConflictError, match="Personal Information"):
        mutate(state, "build")
    assert invoke("status", state["run_id"])[0]["revision"] == state["revision"]


def test_pinned_expanded_design_and_clean_build_request(waiting, tmp_path, monkeypatch):
    state, code = mutate(
        waiting, "answer", "CLR-001", "--file", PROFILE / "workspace-answer.json"
    )
    assert code == 0 and "build" in state["next_actions"]
    with Ledger(tmp_path / "penny") as ledger:
        iid = state["active_iteration"]

        def body(kind):
            return json.loads(
                ledger.latest_document(state["run_id"], kind, iid)["body"]
            )

        assert len(body("design")["references_by_frame"]) == 28
        assert set(body("resolution")["checks"]) == set(workspace_qa.ENTRY_CHECKS)
        assert len(body("spec")["interactions"]) >= 20
    attempts = []

    def interrupted(*args, **kwargs):
        attempts.append(kwargs)
        raise RuntimeError("interrupted compilation")

    monkeypatch.setattr(release.workspace_build, "build_candidate", interrupted)
    blocked, code = mutate(state, "build")
    assert code == 5 and blocked["status"] == "BLOCKED"
    assert not blocked["release"] and attempts[0]["fault"] == ""
    assert attempts[0]["spec_ref"] == state["handoff"]["spec_ref"]
    with pytest.raises(ConflictError):
        mutate(blocked, "build", "--repair-drill")
    retried, code = mutate(blocked, "resume")
    assert code == 5 and retried["reason"] == "interrupted compilation"
    assert attempts[1] == attempts[0]


def raw_report():
    binding = {"build_ref": "candidate", "design_ref": "approved"}
    checks = [
        {
            "key": key,
            "required": True,
            "result": "pass",
            "reason": "measured",
            "evidence": [key + ".json"],
        }
        for key in sorted(REQUIRED_GATE_KEYS)
    ]
    return {
        "checks": checks,
        "open_blockers": [],
        "environment": {"chromium": "fixture"},
        "binding": binding,
        "accessibility_checks": [],
    }


@pytest.mark.parametrize(
    "incident",
    ["omitted", "optional", "stale", "unavailable", "accessibility", "duplicate"],
)
def test_incomplete_or_forged_verdict(incident):
    raw = raw_report()
    binding = raw["binding"].copy()
    if incident == "omitted":
        raw["checks"].pop()
    elif incident == "optional":
        raw["checks"][0]["required"] = False
    elif incident == "stale":
        raw["binding"]["build_ref"] = "another"
    elif incident == "unavailable":
        raw["checks"][0]["result"] = "unavailable"
    elif incident == "accessibility":
        raw["accessibility_checks"].append({"result": "fail"})
    else:
        raw["checks"].append(raw["checks"][0])
    with pytest.raises((IntegrityError, ValueError)):
        workspace_qa.verdict(raw, binding)


def test_only_known_eight_pixel_defect_authorizes_scripted_repair():
    raw = raw_report()
    raw["open_blockers"] = ["geometry"]
    next(check for check in raw["checks"] if check["key"] == "geometry")["result"] = (
        "fail"
    )
    report = workspace_qa.verdict(raw, raw["binding"])
    details = {
        "known_displacement": True,
        "repair_routes": [{"gate": "geometry", "owner": "engineer"}],
        "offsets_px": {"desktop": 8, "mobile": 8},
    }
    assert workspace_qa.repairable(report, details)
    assert not workspace_qa.repairable(
        report, details | {"offsets_px": {"desktop": 8, "mobile": 7}}
    )
    assert not workspace_qa.repairable(
        report, details | {"repair_routes": [{"gate": "geometry", "owner": "designer"}]}
    )


def test_displacement_recomputed_from_actual_and_approved_boxes():
    expected = {"x": 10, "y": 25, "width": 90, "height": 36}
    item = {
        "key": "edit-profile",
        "expected": expected,
        "actual": expected | {"x": 18},
        "delta": {"x": 8, "y": 0, "width": 0, "height": 0},
        "result": "fail",
    }
    rows = [{"screen": screen, "comparisons": [item]} for screen in research.QA_SCREENS]
    limits = config.Gates()
    data = {"devices": [rows, rows], "tolerance_css_px": limits.geometry_px}
    assert workspace_qa.offsets(data, 4) == {"desktop": 8, "mobile": 8}
    assert not workspace_qa.known_displacement(data)  # Extra failing boxes
    for row in rows:
        if row["screen"] != "overview":
            row["comparisons"] = []
    assert workspace_qa.known_displacement(data)
    item["actual"]["x"] = 2
    assert not workspace_qa.known_displacement(data)  # Wrong direction
    item["actual"]["x"] = 10
    with pytest.raises(IntegrityError):
        workspace_qa.offsets(data, 4)
