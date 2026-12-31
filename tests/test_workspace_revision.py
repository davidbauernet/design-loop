"""An archived Penny candidate is the only source for a child workspace."""

import json
import shutil

import pytest

from design_loop import config, release, research
from design_loop.adapters import (
    build,
    workspace_build,
    workspace_session,
)
from design_loop.adapters import penny_workspace as penny
from design_loop.storage import ConflictError, new_id

PROFILE = build.ROOT / "examples/profile"


def _compile(root, name, source):
    canvas, _, _ = penny.snapshot(root, source)
    return workspace_build.build_candidate(
        root,
        root / name,
        base_commit=source,
        design_ref=f"{name}-design",
        spec_ref=f"{name}-spec",
        design_digest=release.design_digest(root, source, canvas),
        interaction_spec={"interactions": ["profile.overview.entry"]},
    )


@pytest.fixture(scope="module")
def revisions(tmp_path_factory):
    if not (build.TEMPLATE / "node_modules/vite/bin/vite.js").is_file():
        pytest.skip("requires npm ci in templates/react")
    root = tmp_path_factory.mktemp("revision")
    parent = _compile(root, "first", penny.pin(root))
    child = penny.revise(root, parent["commit"], "second", "labels")
    # Building the child must work without today's template or design files.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(penny, "TEMPLATE", root / "missing")
        assert penny.revise(root, parent["commit"], "second", "labels") == child
        revised = _compile(root, "second", child)
    return root, parent, revised


def test_only_approved_labels_change_and_parent_remains_reproducible(revisions):
    root, parent, child = revisions
    repo = root / "repository"
    before, after = parent["base_commit"], child["base_commit"]
    assert build._git(repo, "rev-parse", after + "^") == parent["commit"]
    assert build._git_ref(repo, penny.REF) == before
    assert build._git_ref(repo, penny.REVISION_PREFIX + "second") == after
    assert {p.name for p in repo.iterdir()} == {".git"}
    assert not (repo / ".git/index").exists()
    diff = build._git(repo, "diff", "--name-only", before, after).splitlines()
    assert sorted(diff) == sorted(
        f"reference/v2/{p}" for p in build.checksums(root / "second/reference")
    )
    old_canvas, _, old_refs = penny.snapshot(root, before)
    canvas, _, refs = penny.snapshot(root, after)
    assert canvas == old_canvas
    assert len(refs) == 28 and refs.keys() == old_refs.keys()
    assert all(r["path"].startswith("reference/v2/") for r in refs.values())
    for key in ("fixture_digest", "lock_digest", "dependency_digest"):
        assert child[key] == parent[key]
    for key in ("build_digest", "product_digest", "design_digest", "reference_digest"):
        assert child[key] != parent[key]
    for name, candidate, version in (("first", parent, 1), ("second", child, 2)):
        workspace_build.verify_candidate(root, root / name, candidate)
        assert workspace_build.candidate_edition(root / name, candidate) == version
        fork = penny.revise(root, candidate["commit"], f"fork-{name}", "unchanged")
        assert penny.edition(root, fork) == version
        assert (
            build._git(repo, "diff", "--name-only", candidate["base_commit"], fork)
            == ""
        )


def test_dependency_drift_blocks_fresh_builds_but_never_archive_reads(
    revisions, tmp_path, monkeypatch
):
    root, _, child = revisions
    modules = tmp_path / "node_modules"
    (modules / ".bin").mkdir(parents=True)
    (modules / ".bin/tool").symlink_to("../tool.js")
    shared = modules / "tool.js"
    shared.write_text("original")
    before = workspace_build._dependency_digest(modules)
    shared.write_text("updated")
    changed = workspace_build._dependency_digest(modules)
    assert before != changed
    monkeypatch.setattr(workspace_build, "_dependency_digest", lambda _: changed)
    fork = penny.revise(root, child["commit"], "modified-deps", "unchanged")
    with pytest.raises(ConflictError, match="archived parent"):
        _compile(root, "modified-deps", fork)
    monkeypatch.setattr(build, "TEMPLATE", tmp_path / "gone")
    workspace_build.verify_candidate(root, root / "second", child)


def test_stale_and_unapproved_revisions_fail_closed(revisions, tmp_path, monkeypatch):
    original, parent, child = revisions
    repo = shutil.copytree(original / "repository", tmp_path / "repository")
    with pytest.raises(ConflictError, match="different revision"):
        penny.revise(tmp_path, parent["commit"], "second", "unchanged")
    with pytest.raises(ConflictError, match="already applied"):
        penny.revise(tmp_path, child["commit"], "third", "labels")
    with pytest.raises(ConflictError):
        penny.revise(tmp_path, parent["base_commit"], "third", "labels")
    with pytest.raises(ValueError):
        penny.revise(tmp_path, parent["commit"], "../main", "labels")
    refs = shutil.copytree(build.TEMPLATE / "reference/v2", tmp_path / "reference/v2")
    monkeypatch.setattr(penny, "TEMPLATE", tmp_path)
    approval = json.loads((refs / "approval.json").read_text())
    approval["reviewer"] = "unreviewed"
    (refs / "approval.json").write_text(json.dumps(approval))
    with pytest.raises(ConflictError, match="unreviewed"):
        penny.revise(tmp_path, parent["commit"], "third", "labels")
    assert build._git_ref(repo, penny.REVISION_PREFIX + "third") is None
    build._git(repo, "update-ref", penny.REVISION_PREFIX + "second", parent["commit"])
    with pytest.raises(ConflictError):
        penny.snapshot(tmp_path, child["base_commit"])


def test_retest_uses_compiled_edition_for_a_previous_abandonment(revisions, tmp_path):
    root, _, child = revisions
    cfg = config.RunConfig(agent_adapter="scripted")
    panel = research.make_panel(
        config.load_brief(PROFILE / "brief.yaml"),
        config.load_study(PROFILE / "study.yaml", cfg),
        cfg,
    )
    assignment = next(
        a for a in panel if research.scripted_inputs(a, 1)["script"] == "abandon"
    )
    binding = research.session_binding(
        assignment,
        run="run",
        iteration="second",
        build_ref=child["commit"],
        build_digest=child["build_digest"],
        attempt=1,
        session=new_id(),
        kind="iteration",
        adapter="scripted",
    )
    receipt = workspace_session.run(
        assignment, binding, root / "second", tmp_path / "session"
    )
    assert receipt["outcome"] == "verified"
    assert receipt["proof"]["verified"]
    workspace_session.verify_inputs(assignment, receipt, tmp_path / "session")
