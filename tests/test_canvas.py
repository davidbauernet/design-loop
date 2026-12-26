from pathlib import Path

import pytest
from pydantic import ValidationError

from design_loop.canvas import (
    CanvasConflict,
    CanvasManifest,
    generate_canvas,
    layout_digest,
    manifest_digest,
    read_manifest,
    reconcile_canvas,
    render_input_digest,
)

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "examples/profile/design/canvas.json"
PARSER = ROOT / "templates/react/canvas-adapter.mjs"


@pytest.fixture
def manifest():
    return read_manifest(FIXTURE)


@pytest.fixture
def edit(manifest):
    if not (PARSER.parent / "node_modules/truecanvas/package.json").is_file():
        pytest.skip(
            "Install the React fixture's locked dependencies to run parser tests."
        )

    def propose(source):
        return reconcile_canvas(
            manifest,
            edited_source=source,
            expected_digest=manifest_digest(manifest),
            parser=PARSER,
        )

    return propose


def test_canvas_generates_literal_viewports_with_stable_names(manifest):
    source = generate_canvas(manifest)
    assert 'name="overview-desktop" x={0} y={0} width={1440} height={900}' in source
    assert 'name="overview-mobile" x={1520} y={0} width={390} height={844}' in source
    assert source.count("<OverviewFrame />") == 2
    assert (
        generate_canvas(CanvasManifest.model_validate_json(manifest.model_dump_json()))
        == source
    )


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("id", "overview-desktop"),
        ("id", "../other"),
        ("board", "missing"),
        ("component", "OtherComponent"),
        ("state", "signed-out"),
        ("fixture_ref", "account.other"),
        ("width", 400),
        ("width", "390"),
        ("height", True),
        ("x", 1.1),
        ("y", 2**53),
    ],
)
def test_manifest_rejects_invalid_frame_inputs(manifest, key, value):
    data = manifest.model_dump()
    data["frames"][1][key] = value
    with pytest.raises(ValidationError):
        CanvasManifest.model_validate(data)


def test_manifest_rejects_duplicate_json_fields(tmp_path):
    path = tmp_path / "canvas.json"
    path.write_text('{"version": 1, "version": 1, "boards": [], "frames": []}')
    with pytest.raises(ValueError, match="duplicate manifest field"):
        read_manifest(path)


def test_round_trip_preserves_identity_and_render_inputs(manifest, edit):
    edited = generate_canvas(manifest).replace("x={1520} y={0}", "x={-57} y = { 246 }")
    proposal = edit(edited)

    assert proposal.frames[0] == manifest.frames[0]
    assert proposal.frames[1].id == manifest.frames[1].id
    assert (proposal.frames[1].x, proposal.frames[1].y) == (-57, 246)
    regenerated = generate_canvas(proposal)
    assert "x={-57} y={246}" in regenerated
    assert edit(regenerated) == proposal
    assert layout_digest(manifest) != layout_digest(proposal)
    assert manifest_digest(manifest) != manifest_digest(proposal)
    assert render_input_digest(manifest) == render_input_digest(proposal)
    assert manifest.frames[1].x == 1520


def test_layout_labels_and_render_inputs_have_separate_digests(manifest):
    data = manifest.model_dump()
    data["frames"][1]["title"] = "Mobile overview"
    renamed = CanvasManifest.model_validate(data)
    assert render_input_digest(renamed) == render_input_digest(manifest)
    assert layout_digest(renamed) != layout_digest(manifest)
    data = manifest.model_dump()
    data["frames"][1].update(device="desktop", width=1440, height=900)
    viewport_change = CanvasManifest.model_validate(data)
    assert render_input_digest(viewport_change) != render_input_digest(manifest)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ('name="overview-mobile"', 'name="overview-desktop"'),
        ('name="overview-mobile"', 'name="new-frame"'),
        ("width={390}", "width={500}"),
        ("x={1520}", "x={1 + 2}"),
        ("x={1520}", "x={1.5}"),
        ("x={1520}", "x={0x10}"),
        ("x={1520}", "x={1} x={2}"),
        ("x={1520}", "x={1} {...{}}"),
        ("x={1520}", "x={ 1520 /* keep */ }"),
        ("<OverviewFrame />", "<OverviewFrame x={0} />"),
        ('from "../src/OverviewFrame"', 'from "../src/OtherFrame"'),
        ("export default", "console.log('extra code');\nexport default"),
    ],
)
def test_position_reconciliation_rejects_other_edits(manifest, edit, before, after):
    source = generate_canvas(manifest)
    with pytest.raises(CanvasConflict):
        edit(source.replace(before, after, 1))


def test_position_reconciliation_rejects_stale_base_without_invoking_parser(manifest):
    with pytest.raises(CanvasConflict, match="manifest changed"):
        reconcile_canvas(
            manifest,
            expected_digest="stale",
            edited_source=generate_canvas(manifest),
            parser=Path("missing-parser.mjs"),
        )
