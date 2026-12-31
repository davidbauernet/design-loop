"""Test automatic sandbox reuse with synthetic GitHub metadata, offline."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest

from scripts import verification_reuse as reuse

NOW = datetime(2026, 12, 31, 12, tzinfo=UTC)
TREE, SHA, TIP = "a" * 40, "b" * 40, "c" * 40
REPO = "owner/repo"
ENV = {"ImageOS": "ubuntu24", "ImageVersion": "20261129.29.1", "RUNNER_ARCH": "X64"}
KEY = reuse.fingerprint(TREE, ENV, "6.8.0")


@pytest.fixture
def history():
    run = {
        "id": 8,
        "path": reuse.WORKFLOW,
        "status": "completed",
        "conclusion": "success",
        "created_at": (NOW - timedelta(hours=1)).isoformat(),
        "run_attempt": 1,
        "repository": {"full_name": REPO},
        "head_repository": {"full_name": REPO},
        "event": "workflow_dispatch",
        "display_title": f"Sandbox verification · sandbox · {SHA}",
        "head_sha": SHA,
    }
    jobs = [
        {
            "name": f"checks ({suite})",
            "conclusion": "success",
            "labels": ["ubuntu-24.04"],
            "steps": [{"name": "Verify the sandbox suite", "conclusion": "success"}],
        }
        for suite in reuse.SUITES
    ]
    jobs.append(
        {
            "name": "verify",
            "conclusion": "success",
            "steps": [
                {"name": "Require all sandbox suites to pass", "conclusion": "success"}
            ],
        }
    )
    return {
        "actions/workflows/sandbox-verification.yml/runs": {"workflow_runs": [run]},
        f"git/commits/{SHA}": {
            "sha": SHA,
            "tree": {"sha": TREE},
            "parents": [{"sha": "d" * 40}, {"sha": TIP}],
        },
        "actions/runs/8/jobs": {"jobs": jobs},
        "actions/runs/8/artifacts": {
            "artifacts": [
                {"name": f"workspace-isolation-{suite}-1-{KEY}", "expired": False}
                for suite in reuse.SUITES
            ]
        },
    }


def find(history, tree=TREE, key=KEY):
    return reuse.lookup(
        tree, key, REPO, 10, NOW, lambda path: history[path.split("?")[0]]
    )


def runs(history):
    return history["actions/workflows/sandbox-verification.yml/runs"]["workflow_runs"]


def test_matching_checkout_across_commits_and_pr_merge(history):
    assert find(history) == 8
    source = runs(history)[0]
    source.update(event="push")
    assert find(history) == 8
    source.update(event="pull_request", head_sha=TIP)
    assert find(history) == 8
    assert find(history, tree=TIP) is None
    history[f"git/commits/{SHA}"]["parents"][1]["sha"] = TREE
    assert find(history) is None


@pytest.mark.parametrize(
    "changes",
    [
        {"id": 10},
        {"run_attempt": 2},
        {"event": "pull_request_target"},
        {"path": ".github/workflows/other.yml"},
        {"head_sha": TIP},
        {"head_repository": {"full_name": "fork/repo"}},
        {"repository": {"full_name": "fork/repo"}},
        {"status": "in_progress"},
        {"conclusion": "cancelled"},
        {"conclusion": "failure"},
        {"created_at": (NOW - timedelta(hours=25)).isoformat()},
        {"display_title": f"Sandbox verification · development · {SHA}"},
        {"display_title": f"Sandbox verification · integration · {SHA}"},
        {"display_title": f"Sandbox verification · fireworks-session · {SHA}"},
    ],
)
def test_ineligible_run_is_never_accepted(history, changes):
    runs(history)[0].update(changes)
    assert find(history) is None


def test_latest_matching_failure_blocks_older_success(history):
    runs(history).insert(0, dict(runs(history)[0], id=9, conclusion="failure"))
    assert find(history) is None


def test_reuse_must_resolve_to_original_run(history):
    runs(history).insert(0, dict(runs(history)[0], id=9))
    history["actions/runs/9/jobs"] = {
        "jobs": [
            {
                "name": "verify",
                "conclusion": "success",
                "steps": [
                    {"name": "Report reused verification", "conclusion": "success"}
                ],
            }
        ]
    }
    assert find(history) == 8
    runs(history).pop()
    assert find(history) is None


@pytest.mark.parametrize("missing", [*range(5), -1])
def test_each_job_is_required(history, missing):
    history["actions/runs/8/jobs"]["jobs"].pop(missing)
    assert find(history) is None


def test_marker_binds_every_runner_and_successful_sandbox_step(history):
    assert KEY
    assert find(history, key=reuse.fingerprint(TREE, {}, "6.8.0")) is None
    assert find(history, key=reuse.fingerprint(TREE, ENV, "6.9.0")) is None
    for key in ENV:
        assert (
            find(history, key=reuse.fingerprint(TREE, {**ENV, key: "changed"}, "6.8.0"))
            is None
        )
    broken = deepcopy(history)
    broken["actions/runs/8/artifacts"]["artifacts"][1]["expired"] = True
    assert find(broken) is None
    history["actions/runs/8/jobs"]["jobs"][2]["steps"][0]["conclusion"] = "skipped"
    assert find(history) is None


def test_api_failure_produces_no_reuse_output(tmp_path, monkeypatch):
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("GITHUB_RUN_ID", "10")
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    for key, value in ENV.items():
        monkeypatch.setenv(key, value)

    def unavailable(command, **kwargs):
        if command[0] == "git":
            return TREE
        raise OSError("unavailable")

    monkeypatch.setattr(reuse.subprocess, "check_output", unavailable)
    reuse.main()
    assert not output.exists()
