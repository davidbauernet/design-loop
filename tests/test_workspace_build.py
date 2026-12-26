import json
import shutil

import pytest

from design_loop.adapters import build
from design_loop.adapters import penny_workspace as penny
from design_loop.adapters import workspace_build as workspace
from design_loop.storage import ConflictError


@pytest.fixture(scope="module")
def candidates(tmp_path_factory):
    if not (build.TEMPLATE / "node_modules/vite/bin/vite.js").is_file():
        pytest.skip("requires npm ci in templates/react")
    root = tmp_path_factory.mktemp("penny-build")
    base = penny.pin(root, expanded=True)
    request = {
        "base_commit": base,
        "design_ref": "design-revision",
        "spec_ref": "resolved-interactions",
        "design_digest": "a" * 64,
        "interaction_spec": {
            "interactions": [{"check": "profile.overview.entry"}],
            "resolution": {"decision": "profile.personal.editor"},
        },
    }
    failed = workspace.build_candidate(
        root, root / "displaced", **request, fault="displacement"
    )
    repaired = workspace.build_candidate(
        root, root / "repaired", **request, repair_of=failed["commit"]
    )
    return root, request, failed, repaired


def test_production_bundle_has_immutable_source_and_independent_references(candidates):
    root, request, failed, repaired = candidates
    repo = penny.verify_base(root, request["base_commit"])
    for path, candidate in (("displaced", failed), ("repaired", repaired)):
        workspace.verify_candidate(
            root,
            root / path,
            candidate,
            design_ref=request["design_ref"],
            interaction_spec=request["interaction_spec"],
        )
        assert build._git_ref(repo, candidate["candidate_ref"]) == candidate["commit"]
        assert (
            (root / path / "dist/index.html")
            .read_bytes()
            .startswith(b"<!doctype html>")
        )
        assert len(list((root / path / "reference").glob("*.png"))) == 28
        image = "desktop-overview.png"
        assert (root / path / "reference" / image).read_bytes() == penny.read_blob(
            root, request["base_commit"], f"reference/v1/{image}"
        )
    for key in (
        "commit",
        "build_digest",
        "product_digest",
        "inputs_digest",
        "environment_digest",
    ):
        assert failed[key] != repaired[key]
    for key in ("reference_digest", "fixture_digest", "lock_digest", "design_digest"):
        assert failed[key] == repaired[key]
    assert repaired["repair_of"] == failed["commit"]
    assert build._git_ref(repo, "refs/heads/main") is None
    assert build._git_ref(repo, penny.REF) == request["base_commit"]
    assert {item.name for item in repo.iterdir()} == {".git"}


@pytest.mark.parametrize(
    "name",
    ["dist/index.html", "reference/mobile-overview.png", "account.json", "inputs.json"],
)
def test_tampered_receipt_inputs_and_artifacts_stop_candidate(
    candidates, tmp_path, name
):
    root, _, failed, _ = candidates
    clone = tmp_path / "restored"
    clone.mkdir()
    shutil.copytree(root / "repository", clone / "repository")
    shutil.copytree(root / "displaced", clone / "build")
    path = clone / "build" / name
    path.write_bytes(path.read_bytes() + b"modified")
    with pytest.raises(ConflictError):
        workspace.verify_candidate(clone, clone / "build", failed)


def test_retry_recovers_saved_candidate_without_rebuilding(
    candidates, tmp_path, monkeypatch
):
    root, request, failed, _ = candidates
    clone = tmp_path / "restored"
    clone.mkdir()
    repo = clone / "repository"
    folder = clone / "build"
    shutil.copytree(root / "repository", repo)
    shutil.copytree(root / "displaced", folder)
    # Simulate an interruption after the artifact rename and before the ref commit.
    build._git(repo, "update-ref", "-d", failed["candidate_ref"], failed["commit"])

    def unexpected(*args, **kwargs):
        pytest.fail("the pinned candidate must not be rebuilt")

    monkeypatch.setattr(workspace, "_compile", unexpected)
    monkeypatch.setattr(penny, "pin", unexpected)
    with pytest.raises(ConflictError, match="candidate ref differs"):
        workspace.verify_candidate(clone, folder, failed)
    for _ in range(2):
        assert (
            workspace.build_candidate(clone, folder, **request, fault="displacement")
            == failed
        )
    workspace.verify_candidate(clone, folder, failed)
    assert build._git_ref(repo, failed["candidate_ref"]) == failed["commit"]
    with pytest.raises(ConflictError, match="different inputs"):
        workspace.build_candidate(
            clone, folder, **(request | {"spec_ref": "new-spec"}), fault="displacement"
        )


def test_new_candidate_refuses_a_retargeted_fixture(candidates, tmp_path, monkeypatch):
    root, request, _, _ = candidates
    clone = tmp_path / "drift"
    clone.mkdir()
    repo = clone / "repository"
    shutil.copytree(root / "repository", repo)
    base = request["base_commit"]
    tree = build._git(repo, "rev-parse", base + "^{tree}")
    different = build._git(
        repo, "commit-tree", tree, "-p", base, "-m", "Unapproved base"
    )
    build._git(repo, "update-ref", penny.REF, different, base)

    def unexpected(*args, **kwargs):
        pytest.fail("the changed fixture must not be compiled")

    monkeypatch.setattr(workspace, "_compile", unexpected)
    with pytest.raises(ConflictError):
        workspace.build_candidate(
            clone, clone / "new-build", **(request | {"base_commit": different})
        )
    assert build._git_ref(repo, penny.REF) == different


def test_product_identity_excludes_layout_and_decision_metadata():
    source = {
        "src/main.tsx": "main",
        "package-lock.json": "lock",
        "design/canvas.json": "layout",
    }
    interaction = {
        "check": "profile.overview.entry",
        "destination": "profile.personal.editor",
    }
    inputs = {
        "design_digest": "design",
        "fault": "",
        "interaction_spec": {
            "interactions": [interaction],
            "resolution": {"rationale": "review"},
        },
    }
    product = workspace._product(source, inputs, "fixture")
    changed_layout = source | {"design/canvas.json": "moved"}
    changed_note = inputs | {
        "interaction_spec": {
            "interactions": [interaction],
            "resolution": {"rationale": "edited"},
        }
    }
    assert workspace._product(changed_layout, changed_note, "fixture") == product
    modified = json.loads(json.dumps(inputs))
    modified["interaction_spec"]["interactions"][0]["destination"] = (
        "profile.professional.editor"
    )
    assert workspace._product(source, modified, "fixture") != product
