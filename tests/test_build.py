import json
import sys

import pytest

from design_loop.adapters import build, paper, sandbox


@pytest.fixture
def compile_fixture(monkeypatch):
    def compile_source(work, temp, edition):
        (work / "dist").mkdir()
        (work / "dist" / "index.html").write_text("production edition " + str(edition))

    monkeypatch.setattr(build, "_trusted_build", compile_source)
    return compile_source


def test_git_release_recovers_an_interrupted_checkout(
    tmp_path, monkeypatch, compile_fixture
):
    repo = tmp_path / "prototype"
    output = tmp_path / "candidate"
    git = build._git

    def interrupted_checkout(repo, previous, candidate, index):
        (repo / "index.html").write_text(
            git(repo, "show", f"{candidate}:index.html") + "\n"
        )
        index.with_name(index.name + ".lock").touch()
        raise SystemExit("interrupted after one file")

    with monkeypatch.context() as blocked:
        blocked.setattr(build, "_checkout", interrupted_checkout)
        with pytest.raises(SystemExit, match="after one file"):
            build.build(tmp_path, output, 1, None, "approved")
    assert (repo / ".git" / "design-loop-publication.json").is_file()
    assert build._git_ref(repo, "refs/heads/main") is None
    assert (repo / "index.html").exists()

    info = build.build(tmp_path, output, 1, None, "approved")
    assert build._git_ref(repo, "refs/heads/main") == info["commit"]
    assert build._git_ref(repo, "refs/tags/build-" + info["commit"]) == info["commit"]
    assert not (repo / ".git" / "design-loop-publication.json").exists()
    assert git(repo, "status", "--porcelain") == ""


def test_operator_edit_blocks_publication_recovery(
    tmp_path, monkeypatch, compile_fixture
):
    repo = tmp_path / "prototype"
    output = tmp_path / "candidate"
    git = build._git

    def interrupted_ref_update(folder, *args, **kwargs):
        if args == ("update-ref", "--stdin"):
            raise SystemExit("interrupted before ref update")
        return git(folder, *args, **kwargs)

    with monkeypatch.context() as blocked:
        blocked.setattr(build, "_git", interrupted_ref_update)
        with pytest.raises(SystemExit, match="before ref update"):
            build.build(tmp_path, output, 1, None, "approved")

    file = repo / "index.html"
    original = file.read_bytes()
    file.write_text("operator edit")
    with pytest.raises(ValueError, match="local changes"):
        build.build(tmp_path, output, 1, None, "approved")
    assert file.read_text() == "operator edit"
    assert build._git_ref(repo, "refs/heads/main") is None
    file.write_bytes(original)
    build.build(tmp_path, output, 1, None, "approved")
    assert git(repo, "status", "--porcelain") == ""


def test_fork_preserves_render_edition_and_main_ref(tmp_path, compile_fixture):
    main = build.build(tmp_path, tmp_path / "parent", 2, None, "edition-two")
    design = {
        "inventory": {
            "renders": {"edition": 2, "digest": main["reference_digest"]},
            "text": ["Personal Details", "Job & Employer"],
        },
    }
    design["snapshot"] = paper.digest(design["inventory"])
    spec = [{"check": "profile.overview.entry"}]
    with pytest.raises(ValueError, match="render edition"):
        build.build(
            tmp_path,
            tmp_path / "fork",
            1,
            main["commit"],
            design["snapshot"],
            branch="editorial",
            design=design,
            interaction_spec=spec,
        )
    fork_folder = tmp_path / "fork"
    fork = build.build(
        tmp_path,
        fork_folder,
        2,
        main["commit"],
        design["snapshot"],
        branch="editorial",
        design=design,
        interaction_spec=spec,
    )
    repo = tmp_path / "prototype"
    assert fork["edition"] == 2
    assert fork["build_digest"] == main["build_digest"]
    assert fork["reference_digest"] == main["reference_digest"]
    assert build._git_ref(repo, "refs/heads/main") == main["commit"]
    assert build._git_ref(repo, "refs/heads/editorial") == fork["commit"]
    assert build._git(repo, "rev-parse", fork["commit"] + "^") == main["commit"]
    assert (
        json.loads(build._git(repo, "show", f"{fork['commit']}:approved-design.json"))
        == design
    )
    build.verify_candidate(
        fork_folder, fork, design=design, interaction_spec=spec, repo=repo
    )

    repaired = build.build(
        tmp_path,
        tmp_path / "repair",
        2,
        main["commit"],
        design["snapshot"],
        branch="editorial",
        design=design,
        interaction_spec=spec,
        repair={"cycle": 1, "previous_commit": fork["commit"]},
    )
    assert repaired["candidate_digest"] != fork["candidate_digest"]
    assert build._git(repo, "rev-parse", repaired["commit"] + "^") == fork["commit"]
    assert build._git_ref(repo, "refs/heads/main") == main["commit"]
    assert build._git_ref(repo, "refs/tags/build-" + fork["commit"]) == fork["commit"]
    with pytest.raises(ValueError, match="approved interaction specification"):
        build.verify_candidate(fork_folder, fork, interaction_spec=[])
    (fork_folder / "package-lock.json").write_text("edited lock")
    with pytest.raises(ValueError, match="lockfile has changed"):
        build.verify_candidate(fork_folder, fork)


def test_imported_build_fails_closed_when_backend_is_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(
        sandbox, "probe", lambda _: {"available": False, "reason": "no delegation"}
    )
    design = {"inventory": {"renders": {"edition": 1}}}
    design["snapshot"] = paper.digest(design["inventory"])
    with pytest.raises(build.SandboxUnavailable, match="no delegation"):
        build.build(
            tmp_path,
            tmp_path / "candidate",
            1,
            None,
            design["snapshot"],
            design=design,
            interaction_spec=[{"check": "account.entry"}],
            untrusted_source=tmp_path / "untrusted",
        )
    assert not (tmp_path / "prototype").exists()
    assert not (tmp_path / "candidate").exists()


def test_source_snapshot_rejects_symlinks_and_unreviewed_entry_points(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    canary = tmp_path / "canary"
    canary.write_text("private input")
    (source / "src").symlink_to(canary)
    with pytest.raises(ValueError, match="non-regular source entry"):
        sandbox.copy_source(source, tmp_path / "copied")
    (source / "src").unlink()
    (source / "node_modules").mkdir()
    with pytest.raises(ValueError, match="unreviewed imported source entry"):
        sandbox.copy_source(source, tmp_path / "copied-again")


def test_child_process_timeout_is_typed(tmp_path):
    with pytest.raises(build.BuildTimeout, match="deadline"):
        build.execute(
            [sys.executable, "-c", "import time; time.sleep(20)"],
            tmp_path,
            timeout=0.05,
        )


def test_sandbox_probe_reports_verified_controls_or_concrete_blocker():
    receipt = build.sandbox_probe()
    if receipt["available"]:
        assert {
            "process-tree-memory",
            "process-tree-deadline",
            "isolated-network",
            "private-filesystem",
        } <= set(receipt["checks"])
    else:
        assert receipt["reason"]
