"""Test automatic sandbox reuse with synthetic GitHub metadata, offline."""

import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from scripts import verification_reuse as reuse

NOW = datetime(2026, 12, 31, 12, tzinfo=UTC)
TREE, SHA, TIP = "a" * 40, "b" * 40, "c" * 40
REPO = "davidbauernet/design-loop"
ENV = {
    "ImageOS": "ubuntu24",
    "ImageVersion": "20261129.29.1",
    "RUNNER_ARCH": "X64",
    "RUNNER_OS": "Linux",
    "RUNNER_ENVIRONMENT": "github-hosted",
}
HOSTED = {
    "labels": ["ubuntu-24.04"],
    "runner_group_name": "GitHub Actions",
    "runner_group_id": 0,
}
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
            **HOSTED,
            "steps": [{"name": "Verify the sandbox suite", "conclusion": "success"}],
        }
        for suite in reuse.SUITES
    ]
    jobs.append(
        {
            "name": "verify",
            **HOSTED,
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


def find(history, tree=TREE, key=KEY, provider="github-hosted"):
    return reuse.lookup(
        tree, key, REPO, 10, NOW, provider, lambda path: history[path.split("?")[0]]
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
                **HOSTED,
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


RUNSON = {
    **ENV,
    "RUNNER_ENVIRONMENT": "self-hosted",
    "RUNNER_NAME": "runs-on--i-0123456789abcdef0--44e9991b-d",
}
INSTANCE = {
    "instance_id": "i-0123456789abcdef0",
    "cloud_name": "aws",
    "region": "us-east-2",
    "distro": "ubuntu",
    "distro_version": "24.04",
}


def test_reuse_and_suites_use_the_verified_runner_selector():
    workflow = Path(__file__).resolve().parents[1] / reuse.WORKFLOW
    jobs = yaml.safe_load(workflow.read_text())["jobs"]
    selector = jobs["checks"]["runs-on"]
    assert selector == jobs["reuse"]["runs-on"] == jobs["verify"]["runs-on"]
    labels = json.dumps(
        ["runs-on={0}-{1}", *reuse.RUNSON_LABELS], separators=(",", ":")
    )
    assert labels in selector
    assert "github.run_id, matrix.suite || 'control'" in selector


@pytest.fixture
def boot_record(tmp_path, monkeypatch):
    cache = tmp_path / "instance-data.json"
    cache.write_text(json.dumps({"v1": INSTANCE}))
    monkeypatch.setattr(reuse, "INSTANCE_DATA", cache)

    def query(command, **kwargs):
        assert command == [
            "sudo",
            "-n",
            "/usr/bin/cloud-init",
            "query",
            "ds.meta_data.ami_id",
        ]
        return "ami-1234567890abcdef0\n"

    monkeypatch.setattr(reuse.subprocess, "check_output", query)
    return cache


def test_runson_binds_ami_kernel_image_and_platform_not_instance(
    boot_record, monkeypatch
):
    key = reuse.fingerprint(TREE, RUNSON, "6.8.0")
    assert key and key != KEY
    assert key != reuse.fingerprint(TREE, RUNSON, "6.8.1")
    assert key != reuse.fingerprint(TREE, dict(RUNSON, ImageVersion="new"), "6.8.0")
    another = "i-11111111111111111"
    boot_record.write_text(json.dumps({"v1": dict(INSTANCE, instance_id=another)}))
    assert not reuse.fingerprint(TREE, RUNSON, "6.8.0")
    new = dict(RUNSON, RUNNER_NAME=f"runs-on--{another}--abcd1234-f")
    assert reuse.fingerprint(TREE, new, "6.8.0") == key
    monkeypatch.setattr(
        reuse.subprocess, "check_output", lambda *a, **kw: "ami-11111111111111111"
    )
    assert reuse.fingerprint(TREE, new, "6.8.0") not in ("", key)


@pytest.mark.parametrize(
    "change",
    [
        {"cloud_name": "other"},
        {"region": "us-east-1"},
        {"distro": "other"},
        {"distro_version": "22.04"},
        {"instance_id": "i-11111111111111111"},
    ],
)
def test_reject_other_boot_environments(boot_record, change):
    boot_record.write_text(json.dumps({"v1": {**INSTANCE, **change}}))
    assert not reuse.fingerprint(TREE, RUNSON, "6.8.0")


def test_missing_image_identity_always_runs_fresh(boot_record, monkeypatch):
    assert not reuse.fingerprint(TREE, dict(RUNSON, ImageOS="ubuntu22"), "6.8.0")
    assert not reuse.fingerprint(TREE, dict(RUNSON, ImageVersion=""), "6.8.0")
    assert not reuse.fingerprint(TREE, dict(RUNSON, RUNNER_NAME="self-hosted"), "6.8.0")
    monkeypatch.setattr(reuse.subprocess, "check_output", lambda *a, **kw: "redacted")
    assert not reuse.fingerprint(TREE, RUNSON, "6.8.0")

    def denied(*args, **kwargs):
        raise PermissionError

    monkeypatch.setattr(reuse.subprocess, "check_output", denied)
    assert not reuse.fingerprint(TREE, RUNSON, "6.8.0")
    boot_record.write_text("invalid")
    assert not reuse.fingerprint(TREE, RUNSON, "6.8.0")
    boot_record.unlink()
    assert not reuse.fingerprint(TREE, RUNSON, "6.8.0")


@pytest.fixture
def runson_history(history, boot_record):
    runs(history)[0].update(
        actor={"login": "davidbauernet"},
        triggering_actor={"login": "davidbauernet"},
        head_branch="main",
    )
    key = reuse.fingerprint(TREE, RUNSON, "6.8.0")
    for artifact in history["actions/runs/8/artifacts"]["artifacts"]:
        artifact["name"] = artifact["name"].replace(KEY, key)
    jobs = history["actions/runs/8/jobs"]["jobs"]
    for idx, (job, suite) in enumerate(
        zip(jobs, (*reuse.SUITES, "control"), strict=True)
    ):
        job.update(
            runner_name=f"runs-on--i-{idx:017x}--abcd1234-f",
            runner_group_name="Default",
            runner_group_id=1,
            labels=[*reuse.RUNSON_LABELS, f"runs-on=8-{suite}"],
        )
    assert find(history, key=key, provider="self-hosted") == 8
    return history, key


@pytest.mark.parametrize(
    "change",
    [
        {"actor": {"login": "other"}},
        {"triggering_actor": {"login": "other"}},
        {"head_branch": "arbitrary"},
    ],
)
def test_runson_requires_trusted_caller(runson_history, change):
    history, key = runson_history
    runs(history)[0].update(change)
    assert find(history, key=key, provider="self-hosted") is None


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "success"])
@pytest.mark.parametrize(
    "change",
    [
        {"actor": {"login": "other"}},
        {"triggering_actor": {"login": "other"}},
        {"head_branch": "arbitrary"},
    ],
)
def test_newer_ineligible_run_without_evidence_blocks_same_tree_flex_reuse(
    runson_history, change, conclusion
):
    history, key = runson_history
    newer = dict(runs(history)[0], id=9, conclusion=conclusion, **change)
    runs(history).insert(0, newer)
    # A successful hosted dispatch can still be missing its diagnostics.
    if conclusion == "success":
        jobs = deepcopy(history["actions/runs/8/jobs"]["jobs"])
        for job in jobs:
            job.update(HOSTED, runner_name="GitHub Actions")
        history["actions/runs/9/jobs"] = {"jobs": jobs}
        history["actions/runs/9/artifacts"] = {"artifacts": []}
    assert find(history, key=key, provider="self-hosted") is None
    # An unrelated tree must not block the eligible success.
    newer.update(head_sha=TIP, display_title=f"Sandbox verification · sandbox · {TIP}")
    history[f"git/commits/{TIP}"] = {"sha": TIP, "tree": {"sha": TIP}}
    assert find(history, key=key, provider="self-hosted") == 8


@pytest.mark.parametrize(
    "change",
    [
        HOSTED,
        {"runner_group_name": "GitHub Actions"},
        {"runner_group_id": 2},
        {"runner_name": "other"},
        {"runner_name": "runs-on--i-00000000000000001--different"},
        {"labels": ["runs-on=8-core"]},
        {"labels": ["runs-on=9-core", *reuse.RUNSON_LABELS]},
        {"labels": ["runs-on=8-autonomous", *reuse.RUNSON_LABELS]},
        {"labels": ["runs-on=8-core", *reuse.RUNSON_LABELS, "ssh=true"]},
    ],
)
def test_runson_rejects_wrong_assignment_even_with_matching_artifacts(
    runson_history, change
):
    history, key = runson_history
    assert find(history, key=key) is None
    history["actions/runs/8/jobs"]["jobs"][0].update(change)
    assert find(history, key=key, provider="self-hosted") is None


def test_reject_ambiguous_jobs_and_self_hosted_ubuntu_label(history):
    jobs = history["actions/runs/8/jobs"]["jobs"]
    jobs.append(deepcopy(jobs[0]))
    assert find(history) is None
    jobs.pop()
    jobs[0].update(runner_group_name="Default", runner_group_id=1)
    assert find(history) is None
