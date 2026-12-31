"""Read-only lookup for a recent, complete sandbox run on the same Git tree."""

import hashlib
import json
import os
import platform
import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

WORKFLOW = ".github/workflows/sandbox-verification.yml"
SUITES = ("core", "autonomous", "creative_director", "research_only", "supervised")
MAX_AGE = timedelta(hours=24)


def fingerprint(tree, env, kernel):
    """The tree covers the workflow, scripts, lockfiles and the proposed merge."""
    fields = [
        tree,
        env.get("ImageOS"),
        env.get("ImageVersion"),
        env.get("RUNNER_ARCH"),
        kernel,
    ]
    if not all(fields) or not re.fullmatch("[0-9a-f]{40}", tree):
        return ""
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def api(path):
    data = subprocess.check_output(
        ["gh", "api", f"repos/{os.environ['GITHUB_REPOSITORY']}/{path}"],
        timeout=8,
        stderr=subprocess.DEVNULL,
    )
    return json.loads(data)


def complete(run_id, key, jobs, get):
    """Verify the actual suite jobs and each runner's diagnostic fingerprint."""
    artifacts = {
        item["name"]
        for item in get(f"actions/runs/{run_id}/artifacts")["artifacts"]
        if item["expired"] is False
    }
    for suite in SUITES:
        job = jobs.get(f"checks ({suite})", {})
        if job.get("conclusion") != "success" or job.get("labels") != ["ubuntu-24.04"]:
            return False
        if not any(
            step["name"] == "Verify the sandbox suite"
            and step["conclusion"] == "success"
            for step in job["steps"]
        ):
            return False
        if f"workspace-isolation-{suite}-1-{key}" not in artifacts:
            return False
    return True


def lookup(tree, key, repository, current, now, get=api):
    """A missing or ambiguous result costs a fresh run, never a false pass."""
    if not key:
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
        jobs = {job["name"]: job for job in get(f"actions/runs/{run_id}/jobs")["jobs"]}
        gate = jobs.get("verify", {})
        if gate.get("conclusion") != "success":
            return None
        # Never chain a reused result. Keep looking for the original full run.
        passed = {
            step["name"] for step in gate["steps"] if step["conclusion"] == "success"
        }
        if "Report reused verification" in passed:
            continue
        if "Require all sandbox suites to pass" not in passed:
            return None
        return run_id if complete(run_id, key, jobs, get) else None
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
