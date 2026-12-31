"""Read-only lookup for a recent, complete sandbox run on the same Git tree."""

import hashlib
import json
import os
import platform
import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode

WORKFLOW = ".github/workflows/sandbox-verification.yml"
SUITES = ("core", "autonomous", "creative_director", "research_only", "supervised")
MAX_AGE = timedelta(hours=24)
RUNSON_LABELS = (
    "cpu=2",
    "ram=8",
    "family=m7i-flex.large",
    "image=ubuntu24-full-x64",
    "spot=false",
    "volume=40gb:gp3:125:3000",
    "ssh=false",
)
RUNSON_NAME = re.compile(r"runs-on--(i-[0-9a-f]{17})--[0-9a-f]{8}-[0-9a-f]")
INSTANCE_DATA = Path("/run/cloud-init/instance-data.json")


def runson_image(name):
    """Bind the runner to its local EC2 boot record without contacting IMDS."""
    match = RUNSON_NAME.fullmatch(name)
    if not match:
        return ""
    try:
        instance = json.loads(INSTANCE_DATA.read_text())["v1"]
        if (
            instance["instance_id"] != match[1]
            or instance["cloud_name"] != "aws"
            or instance["region"] != "us-east-2"
            or instance["distro"] != "ubuntu"
            or instance["distro_version"] != "24.04"
        ):
            return ""
        # New cloud-init versions redact ds in the public cache. Request
        # only the AMI ID, never the instance document or user data.
        ami = subprocess.check_output(
            ["sudo", "-n", "/usr/bin/cloud-init", "query", "ds.meta_data.ami_id"],
            text=True,
            timeout=5,
            stderr=subprocess.DEVNULL,
        ).strip()
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return ""
    return ami if re.fullmatch(r"ami-[0-9a-f]{17}", ami) else ""


def fingerprint(tree, env, kernel):
    """The tree covers the workflow, scripts, lockfiles and the proposed merge."""
    provider = env.get("RUNNER_ENVIRONMENT")
    if (
        not re.fullmatch("[0-9a-f]{40}", tree)
        or not kernel
        or provider not in ("github-hosted", "self-hosted")
        or env.get("RUNNER_OS") != "Linux"
        or env.get("RUNNER_ARCH") != "X64"
        or env.get("ImageOS") != "ubuntu24"
        or not env.get("ImageVersion")
    ):
        return ""
    fields = [
        tree,
        provider,
        env["RUNNER_OS"],
        env["RUNNER_ARCH"],
        kernel,
        env["ImageOS"],
        env["ImageVersion"],
    ]
    if provider == "self-hosted":
        ami = runson_image(env.get("RUNNER_NAME", ""))
        if not ami:
            return ""
        fields.extend([ami, RUNSON_LABELS])
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def matches_runner(job, provider, run_id, suite):
    """Check GitHub's assigned runner and requested labels for this exact job."""
    if provider == "github-hosted":
        return (
            job.get("labels") == ["ubuntu-24.04"]
            and job.get("runner_group_name") == "GitHub Actions"
            and job.get("runner_group_id") == 0
        )
    labels = [f"runs-on={run_id}-{suite}", *RUNSON_LABELS]
    return (
        provider == "self-hosted"
        and job.get("runner_group_name") == "Default"
        and job.get("runner_group_id") == 1
        and RUNSON_NAME.fullmatch(job.get("runner_name") or "") is not None
        and sorted(job.get("labels") or []) == sorted(labels)
    )


def api(path):
    data = subprocess.check_output(
        ["gh", "api", f"repos/{os.environ['GITHUB_REPOSITORY']}/{path}"],
        timeout=8,
        stderr=subprocess.DEVNULL,
    )
    return json.loads(data)


def complete(run_id, key, jobs, get, provider):
    """Verify the actual suite jobs and each runner's diagnostic fingerprint."""
    instances = set()
    if provider == "self-hosted":
        # The gate has already passed matches_runner. Every suite must
        # have used its own ephemeral EC2 instance as well.
        instances.add(RUNSON_NAME.fullmatch(jobs["verify"]["runner_name"])[1])
    artifacts = {
        item["name"]
        for item in get(f"actions/runs/{run_id}/artifacts")["artifacts"]
        if item["expired"] is False
    }
    for suite in SUITES:
        job = jobs.get(f"checks ({suite})", {})
        if job.get("conclusion") != "success" or not matches_runner(
            job, provider, run_id, suite
        ):
            return False
        if provider == "self-hosted":
            instance = RUNSON_NAME.fullmatch(job["runner_name"])[1]
            if instance in instances:
                return False
            instances.add(instance)
        if not any(
            step["name"] == "Verify the sandbox suite"
            and step["conclusion"] == "success"
            for step in job["steps"]
        ):
            return False
        if f"workspace-isolation-{suite}-1-{key}" not in artifacts:
            return False
    return True


def lookup(tree, key, repository, current, now, provider, get=api):
    """A missing or ambiguous result costs a fresh run, never a false pass."""
    if not re.fullmatch("[0-9a-f]{64}", key):
        return None
    cutoff = now - MAX_AGE
    query = urlencode(
        {"created": cutoff.strftime(">=%Y-%m-%dT%H:%M:%SZ"), "per_page": 20}
    )
    runs = get(f"actions/workflows/sandbox-verification.yml/runs?{query}")[
        "workflow_runs"
    ]
    for run in runs:
        run_id = int(run["id"])
        if (
            run_id >= current
            or run["path"] != WORKFLOW
            or run["repository"]["full_name"] != repository
            or (run["head_repository"] or {}).get("full_name") != repository
            or run["event"] not in ("push", "pull_request", "workflow_dispatch")
            or not cutoff <= datetime.fromisoformat(run["created_at"]) <= now
        ):
            continue
        # A PR run's head_sha is the branch tip. The workflow title records
        # github.sha, the actual merge commit checked out by Actions.
        match = re.fullmatch(
            r"Sandbox verification · sandbox · ([0-9a-f]{40})", run["display_title"]
        )
        if not match:
            continue
        sha = match[1]
        commit = get(f"git/commits/{sha}")
        if commit["sha"] != sha or commit["tree"]["sha"] != tree:
            continue
        if run["event"] == "pull_request":
            parents = commit["parents"]
            if len(parents) != 2 or parents[1]["sha"] != run["head_sha"]:
                return None
        elif sha != run["head_sha"]:
            return None
        # A newer failure or cancellation supersedes an earlier success.
        if (
            run["status"] != "completed"
            or run["conclusion"] != "success"
            or run["run_attempt"] != 1
        ):
            return None
        # An ineligible same-tree success cannot establish complete Flex
        # evidence. Require fresh checks instead of falling back to an older run.
        if provider == "self-hosted" and (
            repository != "davidbauernet/design-loop"
            or run["actor"]["login"] != "davidbauernet"
            or run["triggering_actor"]["login"] != "davidbauernet"
            or (
                run["event"] == "workflow_dispatch"
                and run["head_branch"] not in ("main", "phase-7c-runson-flex")
            )
        ):
            return None
        records = get(f"actions/runs/{run_id}/jobs")["jobs"]
        jobs = {job["name"]: job for job in records}
        if len(jobs) != len(records):
            return None
        gate = jobs.get("verify", {})
        if gate.get("conclusion") != "success" or not matches_runner(
            gate, provider, run_id, "control"
        ):
            return None
        # Never chain a reused result. Keep looking for the original full run.
        passed = {
            step["name"] for step in gate["steps"] if step["conclusion"] == "success"
        }
        if "Report reused verification" in passed:
            continue
        if "Require all sandbox suites to pass" not in passed:
            return None
        return run_id if complete(run_id, key, jobs, get, provider) else None
    return None


def main():
    tree = subprocess.check_output(
        ["git", "rev-parse", "HEAD^{tree}"], text=True
    ).strip()
    key = fingerprint(tree, os.environ, platform.release())
    if sys.argv[1:] == ["fingerprint"]:
        print(f"key={key or 'unavailable'}")
        return
    try:
        source = lookup(
            tree,
            key,
            os.environ["GITHUB_REPOSITORY"],
            int(os.environ["GITHUB_RUN_ID"]),
            datetime.now(UTC),
            os.environ["RUNNER_ENVIRONMENT"],
        )
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        print("Verification history unavailable. Running all suites.")
        return
    if source:
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            print(f"source={source}", file=output)
        print(f"Matched full sandbox run {source} for tree {tree}.")
    else:
        print("No matching full verification. Running all suites.")


if __name__ == "__main__":
    main()
