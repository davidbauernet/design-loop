"""Measure a pinned production candidate and verify the returned evidence."""

from __future__ import annotations

import json
from pathlib import Path

from . import contracts, qa_traces, research
from .adapters import build
from .evaluation import REQUIRED_GATE_KEYS
from .storage import IntegrityError, json_data

DEVICES = ("desktop", "mobile")
ENTRY_CHECKS = (
    "profile.overview.entry",
    "profile.personal.entry",
    "profile.professional.entry",
    "profile.preferences.entry",
)


def measure(
    folder: Path,
    output: Path,
    binding: dict,
    rows: list,
    nodes: dict,
    *,
    edition: int = 1,
):
    # The negative control is compiled into a distinct bundle. The worker gets
    # exactly the same checks, settings and approved inputs for both builds.
    raw = build.worker(
        "qa",
        output,
        folder / "dist",
        edition,
        timeout=300,
        fixture_file=str(folder / "account.json"),
        design_dir=str(folder / "reference"),
        binding=binding,
        interaction_spec=rows,
        design_nodes=nodes,
        **binding["settings"],
    )
    # Complete the full browser run (including the recording smoke test) before
    # selecting what gets sealed. Never prune an already committed archive.
    report = verdict(raw, binding)
    replacements = {}
    for context, filename in qa_traces.recordings(report.checks, DEVICES):
        name = f"{context}/trace.zip"
        path = research._evidence_file(output, name)
        if filename != "trace.zip":
            summary = qa_traces.summarize(path, binding["qa_session"])
            path.with_name(filename).write_text(summary.model_dump_json())
            replacements[name] = f"{context}/{filename}"
    for check in raw["checks"]:
        check["evidence"] = [replacements.get(name, name) for name in check["evidence"]]
    functionality = output / "functionality.json"
    behavior = json.loads(functionality.read_text())
    for row in behavior:
        row["trace"] = replacements.get(row["trace"], row["trace"])
    functionality.write_text(json_data(behavior))
    raw["qa_trace_policy"] = qa_traces.POLICY
    (output / "result.json").write_text(json_data(raw))
    for name in replacements:
        (output / name).unlink()
    return raw


def verdict(raw: dict, binding: dict) -> contracts.FidelityReport:
    if raw.get("binding") != binding or not raw.get("environment", {}).get("chromium"):
        raise IntegrityError("QA result has no matching browser and candidate binding")
    report = contracts.FidelityReport(
        design_ref=binding["design_ref"],
        build_ref=binding["build_ref"],
        checks=raw["checks"],
        open_blockers=raw["open_blockers"],
    )
    failed = {check.key for check in report.checks if check.result != "pass"}
    if (
        not report.covers(REQUIRED_GATE_KEYS)
        or len(report.checks) != len(REQUIRED_GATE_KEYS)
        or set(report.open_blockers) != failed
    ):
        raise IntegrityError("incomplete or contradictory required gate roster")
    if (
        any(item["result"] != "pass" for item in raw["accessibility_checks"])
        and "accessibility" not in failed
    ):
        raise IntegrityError("accessibility evidence contradicts the gate result")
    return report


def offsets(geometry: dict, tolerance: float):
    """Derive the Edit Profile displacement from measured boxes, not a fault flag."""
    order = geometry.get("device_order", list(DEVICES))
    if tuple(order) != DEVICES or geometry["tolerance_css_px"] != tolerance:
        raise IntegrityError("QA geometry devices or tolerance changed")
    shifts = {}
    for device, rows in zip(order, geometry["devices"], strict=True):
        if (
            len(rows) != len(research.QA_SCREENS)
            or {r["screen"] for r in rows} != research.QA_SCREENS
        ):
            raise IntegrityError("incomplete screen geometry")
        overview = next(row for row in rows if row["screen"] == "overview")
        edit = [
            item for item in overview["comparisons"] if item["key"] == "edit-profile"
        ]
        if len(edit) != 1 or not edit[0].get("delta"):
            raise IntegrityError("missing Edit Profile measurements")
        item = edit[0]
        delta = {
            key: abs(item["actual"][key] - item["expected"][key])
            for key in ("x", "y", "width", "height")
        }
        expected_result = "pass" if max(delta.values()) <= tolerance else "fail"
        if delta != item["delta"] or item["result"] != expected_result:
            raise IntegrityError("inconsistent Edit Profile measurements")
        shifts[device] = delta["x"]
    return shifts


def known_displacement(geometry: dict):
    """Require exactly two failed boxes, both shifted right on the overview."""
    failures = [
        (
            device,
            row["screen"],
            item["key"],
            item["delta"],
            item["actual"]["x"] - item["expected"]["x"] if item["delta"] else None,
        )
        for device, rows in zip(DEVICES, geometry["devices"], strict=True)
        for row in rows
        for item in row["comparisons"]
        if item["result"] != "pass"
    ]
    return failures == [
        (
            device,
            "overview",
            "edit-profile",
            {"x": 8, "y": 0, "width": 0, "height": 0},
            8,
        )
        for device in DEVICES
    ]


def inspect(output: Path, binding: dict, interactions: list, approval: dict):
    try:
        return _inspect(output, binding, interactions, approval)
    except (KeyError, TypeError, IndexError, AttributeError) as exc:
        raise IntegrityError("malformed or incomplete QA evidence") from exc


def _inspect(output, binding, interactions, approval):
    """Bind the gate roster to measurements, media, saved fixture and approval."""

    def read(name):
        return json.loads((output / name).read_text())

    raw = read("result.json")
    report = verdict(raw, binding)
    settings = binding["settings"]
    visual = read("visual.json")
    if (
        visual["fraction_limit"] != settings["pixel_fraction"]
        or visual["threshold"] != settings["pixelmatch_threshold"]
    ):
        raise IntegrityError("QA pixel settings changed")
    recorded = raw["reference_approval"]
    if (
        not recorded.get("approved")
        or recorded.get("manifest_sha256") != approval["manifest_sha256"]
        or recorded.get("reviewer") != approval["reviewer"]
        or recorded.get("kind") != approval["kind"]
    ):
        raise IntegrityError("independent design approval missing or changed")
    checks = [
        contracts.GateCheck.model_validate(item) for item in raw["accessibility_checks"]
    ]
    # Reuse the pilot's artifact checks for traces, video, PNGs and raw measurements.
    evidence = research.qa_evidence(output, report, checks, DEVICES)
    if read("qa-binding.json") != binding or visual["approval"] != recorded:
        raise IntegrityError("QA files belong to another candidate or approval")
    geometry = read("geometry.json")
    shifts = offsets(geometry, settings["geometry_px"])
    if (
        max(shifts.values()) > settings["geometry_px"]
        and "geometry" not in report.open_blockers
    ):
        raise IntegrityError("displacement exceeds the configured limit")
    if "functionality" not in report.open_blockers:
        devices = read("functionality.json")
        required = (
            {row["check"] for row in interactions}
            | set(ENTRY_CHECKS)
            | {
                "profile.return.focus",
                "profile.title.persisted",
                "profile.save.recovery",
            }
        )
        if [d["device"] for d in devices] != list(DEVICES):
            raise IntegrityError("missing behavior measurements")
        for device in devices:
            results = device["checks"]
            if not required.issubset({item["key"] for item in results}) or any(
                item["result"] != "pass" for item in results
            ):
                raise IntegrityError(
                    "required interaction evidence is missing or failed"
                )
    return report, {
        "binding": binding,
        "browser": raw["environment"],
        "approval": recorded,
        "repair_routes": raw["repair_routes"],
        "offsets_px": shifts,
        "known_displacement": known_displacement(geometry),
        "evidence": evidence,
    }


def repairable(report, details):
    """The fixture can repair precisely one known engineering defect."""
    routes = details["repair_routes"]
    return (
        report.open_blockers == ["geometry"]
        and any(
            check.key == "geometry" and check.result == "fail"
            for check in report.checks
        )
        and [(row["gate"], row["owner"]) for row in routes]
        == [("geometry", "engineer")]
        and details["known_displacement"]
        and details["offsets_px"] == {"desktop": 8, "mobile": 8}
    )
