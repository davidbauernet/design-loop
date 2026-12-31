from pathlib import Path

import pytest

from design_loop import penny_design, pilot
from design_loop.adapters import penny_workspace
from design_loop.canvas import generate_canvas, read_manifest
from design_loop.penny_frames import PREVIEWS
from design_loop.storage import ConflictError


@pytest.fixture
def pinned(tmp_path):
    commit = penny_workspace.pin(tmp_path)
    manifest, approval, references = penny_workspace.snapshot(tmp_path, commit)
    return commit, manifest, approval, references


def test_expanded_source_covers_approved_states_and_keeps_legacy_pair(pinned, tmp_path):
    commit, manifest, approval, references = pinned
    pair = read_manifest(penny_workspace.CANVAS)
    assert manifest.frames[:2] == pair.frames
    assert len(manifest.frames) == len(references) == len(approval["images"]) == 28
    assert {frame.preview.reference for frame in manifest.frames} == {
        preview.reference for preview in PREVIEWS
    }
    assert {ref["commit"] for ref in references.values()} == {commit}
    assert "x={1520} y={0} width={390} height={844}" in generate_canvas(manifest)
    assert '<PennyFrame preview="save-success" />' in generate_canvas(manifest)

    previous = penny_workspace.pin(tmp_path, expanded=False)
    assert previous != commit
    legacy, _, prior_refs = penny_workspace.snapshot(tmp_path, previous)
    assert legacy == pair
    assert set(prior_refs) == {"overview-desktop", "overview-mobile"}


def test_approved_references_export_the_exact_pinned_bytes(pinned, tmp_path):
    commit, _, approval, references = pinned
    output = penny_workspace.export_references(tmp_path, commit, tmp_path / "approved")
    assert {file.name for file in output.iterdir()} == set(approval["images"]) | {
        "approval.json",
        "manifest.json",
    }
    for ref in references.values():
        assert (
            output / Path(ref["path"]).name
        ).read_bytes() == penny_workspace.read_blob(tmp_path, commit, ref["path"])
    with pytest.raises(FileExistsError):
        penny_workspace.export_references(tmp_path, commit, output)


def test_clarification_resolves_personal_overview_and_current_section():
    open_rows = {row.check: row for row in penny_design.interactions()}
    assert open_rows["profile.overview.entry"].destination is None
    rows = {
        row.check: row
        for row in penny_design.interactions(
            overview_destination="profile.personal.editor"
        )
    }
    assert rows["profile.overview.entry"].element == "edit-profile"
    assert rows["profile.overview.entry"].destination == "profile.personal.editor"
    for section in ("personal", "professional", "preferences"):
        key = "profile." + section
        assert rows[key + ".entry"].destination == key + ".editor"
        assert "restores focus" in rows[key + ".entry"].return_behavior


def test_qa_projects_the_approved_required_bindings(pinned):
    _, manifest, _, references = pinned
    rows = penny_design.interactions(overview_destination="profile.personal.editor")
    projection, nodes = penny_design.qa_binding(manifest, rows, references)
    fields = ["check", "screen", "element", "destination", "node"]
    assert [[row[key] for key in fields] for row in projection] == [
        [row[key] for key in fields] for row in pilot.interactions({"nodes": nodes})
    ]
    assert (
        nodes["account.overview.profile.edit"]
        == "account.overview.signed-in.edit-profile"
    )

    altered = {
        key: value for key, value in references.items() if key != "overview-mobile"
    }
    with pytest.raises(ConflictError, match="missing mobile reference"):
        penny_design.qa_binding(manifest, rows, altered)


@pytest.mark.parametrize("destination", [None, "profile.professional.editor"])
def test_qa_rejects_unapproved_destination(pinned, destination):
    _, manifest, _, references = pinned
    with pytest.raises(ConflictError, match="approved Personal"):
        penny_design.qa_binding(
            manifest,
            penny_design.interactions(overview_destination=destination),
            references,
        )


def test_source_ref_must_still_match_pinned_commit(pinned, tmp_path):
    commit = pinned[0]
    old = penny_workspace.pin(tmp_path, expanded=False)
    from design_loop.adapters.build import _git

    _git(tmp_path / "repository", "update-ref", penny_workspace.REF, old, commit)
    with pytest.raises(ConflictError, match="workspace base changed"):
        penny_workspace.snapshot(tmp_path, commit)
