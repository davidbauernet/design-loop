"""Exercise the environment gate against a local GitHub CLI test double."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from design_loop.adapters import fireworks_auth as auth

ROOT = Path(__file__).resolve().parents[1]
TARGET = "phase7-inference"
PREVIOUS = {"id": 42, "name": "phase4.5-fireworks", "type": "branch"}
CURRENT = PREVIOUS | {"name": TARGET}
API = f"repos/{auth.REPOSITORY}/environments/{auth.ENVIRONMENT}"
POLICIES = API + "/deployment-branch-policies"


@pytest.fixture
def invoke(tmp_path):
    if not shutil.which("jq"):
        pytest.skip("environment helper requires jq")
    gh = tmp_path / "gh"
    gh.write_text(
        f"#!{sys.executable}\n"
        """
import json
import sys
from pathlib import Path
state = Path("state.json")
config = json.loads(state.read_text())
args = sys.argv[1:]
with open('calls', 'a') as log:
    print(json.dumps(args), file=log)
if '--method' in args:
    if not config["unchanged"]:
        config["policies"][0]["name"] = args[-1].split('=',1)[1]
        state.write_text(json.dumps(config))
elif args[-1].endswith('/deployment-branch-policies'):
    print(json.dumps({"total_count": len(config["policies"]), "branch_policies": config["policies"]}))
else:
    print(json.dumps({"deployment_branch_policy": config["rule"],"protection_rules":[{"type":"required_reviewers"}]}))
"""
    )
    gh.chmod(0o700)

    def run(policies, *flags, unchanged=False, custom=True):
        payload = {
            "policies": policies,
            "unchanged": unchanged,
            "rule": {"protected_branches": False, "custom_branch_policies": custom},
        }
        (tmp_path / "state.json").write_text(json.dumps(payload))
        result = subprocess.run(
            ["bash", ROOT / "scripts/fireworks-environment.sh", *flags],
            cwd=tmp_path,
            check=False,
            env={"PATH": f"{tmp_path}:/usr/bin:/bin"},
            capture_output=True,
            text=True,
            timeout=8,
        )
        calls = [json.loads(s) for s in (tmp_path / "calls").read_text().splitlines()]
        return result, calls

    return run


def test_default_is_read_only(invoke):
    result, calls = invoke([CURRENT])
    assert result.returncode == 0 and TARGET in result.stdout
    assert calls == [["api", API], ["api", POLICIES]]


@pytest.mark.parametrize(
    "policies",
    [
        [],
        [PREVIOUS],
        [CURRENT, PREVIOUS],
        [CURRENT | {"type": "tag"}],
        [CURRENT | {"name": "phase7-*"}],
    ],
)
def test_environment_rejects_other_refs_without_changing_anything(invoke, policies):
    result, calls = invoke(policies)
    assert result.returncode != 0 and all("--method" not in args for args in calls)


def test_migration_replaces_the_exact_policy_in_place_and_rechecks(invoke):
    result, calls = invoke([PREVIOUS], "--migrate-from-phase45")
    assert result.returncode == 0 and TARGET in result.stdout
    reads = [["api", API], ["api", POLICIES]]
    update = [
        "api",
        "--silent",
        "--method",
        "PUT",
        POLICIES + "/42",
        "-f",
        f"name={TARGET}",
    ]
    assert calls == [*reads, update, *reads]


def test_migration_detects_unsuccessful_update(invoke):
    result, calls = invoke([PREVIOUS], "--migrate-from-phase45", unchanged=True)
    assert result.returncode != 0 and len(calls) == 5


@pytest.mark.parametrize(
    "policies,custom",
    [
        ([PREVIOUS], False),
        ([], True),
        ([PREVIOUS, CURRENT], True),
        ([PREVIOUS | {"id": "bad"}], True),
        ([PREVIOUS | {"type": "tag"}], True),
        ([CURRENT], True),
    ],
)
def test_migration_writes_only_with_a_matching_single_policy(invoke, policies, custom):
    result, calls = invoke(policies, "--migrate-from-phase45", custom=custom)
    assert result.returncode != 0 and all("--method" not in args for args in calls)


def test_phase7_push_runs_offline_checks_only():
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/sandbox-verification.yml").read_text()
    )
    assert TARGET in workflow[True]["push"]["branches"]
    assert auth.REF == f"refs/heads/{TARGET}"
    jobs = workflow["jobs"]
    assert "environment" not in jobs["verify"]
    assert set(jobs) == {"authenticate", "verify", "participant", "replay"}
    for name in ("authenticate", "participant"):
        job = jobs[name]
        assert job["environment"] == auth.ENVIRONMENT
        assert "github.event_name == 'workflow_dispatch' &&" in job["if"]
        assert f"github.ref == '{auth.REF}' &&" in job["if"]
    script = (ROOT / "scripts/verify-sandbox.sh").read_text()
    assert "--billable-session" not in script
    assert script.index("phase45.py --prepare") < script.index("phase4.py --phase3")
    for name in ("phase5.py", "phase6a.py", "phase6.py", "test_workspace_inference.py"):
        assert name in script


def test_sandbox_launcher_does_not_depend_on_runner_sysctl():
    steps = yaml.safe_load(
        (ROOT / ".github/workflows/sandbox-verification.yml").read_text()
    )["jobs"]["verify"]["steps"]
    setup = next(
        step["run"] for step in steps if "apparmor_parser" in step.get("run", "")
    )
    # The hosted runner can enforce AppArmor even without a readable sysctl.
    stubs = """
sysctl() { return 1; }
sudo() {
    printf '%s\\n' "$*"
    if [[ $1 == apparmor_parser ]]; then cat; fi
}
"""
    output = subprocess.check_output(["bash", "-ec", stubs + setup], text=True)
    assert (
        "install -D -o root -g root -m 0755 /usr/bin/bwrap /run/design-loop-ci/bwrap"
        in output
    )
    assert "apparmor_parser --add" in output
    assert "profile design-loop-bwrap /run/design-loop-ci/bwrap " in output
    assert "userns," in output
    service = next(
        step["run"] for step in steps if "systemd-run" in step.get("run", "")
    )
    assert "PATH=/run/design-loop-ci:$PATH" in service
    assert "--property=NoNewPrivileges=yes" in service


def test_replay_is_manual_read_only_and_separate_from_inference(tmp_path):
    from zipfile import ZipFile

    jobs = yaml.safe_load(
        (ROOT / ".github/workflows/sandbox-verification.yml").read_text()
    )["jobs"]
    replay = jobs["replay"]
    assert "github.event_name == 'workflow_dispatch'" in replay["if"]
    assert "inputs.operation == 'replay'" in replay["if"]
    assert f"github.ref == '{auth.REF}'" in replay["if"]
    assert replay["permissions"] == {"contents": "read", "actions": "read"}
    assert "environment" not in replay and "needs" not in replay
    fetch, verify = replay["steps"][-2:]
    assert "sha256sum --check" in fetch["run"]
    assert "env" not in verify
    assert "phase45.py --replay" in verify["run"]
    with ZipFile(tmp_path / "evidence.zip", "w") as archive:
        archive.writestr("runs/r/i/candidates/1/qa/mobile/trace.zip", b"qa")
        archive.writestr("runs/r/i/research/sessions/a/attempt-1/trace.zip", b"session")
    extract = verify["run"].split("<<'PY'\n")[1].split("\nPY\n")[0]
    output = subprocess.check_output(
        [sys.executable, "-I", "-c", extract], cwd=tmp_path
    )
    assert b"'QA traces': 2" in output
    assert b"'Participant evidence': 7" in output
    for name, job in jobs.items():
        if name != "replay":
            assert "inputs.operation == 'replay'" not in job["if"]


@pytest.mark.parametrize("version", [1, 2])
def test_replay_fetches_only_the_required_same_run_archives(tmp_path, version):
    from hashlib import sha256
    from zipfile import ZipFile

    if not all(shutil.which(tool) for tool in ("jq", "unzip", "sha256sum")):
        pytest.skip("needs the runner's archive tools")
    jobs = yaml.safe_load(
        (ROOT / ".github/workflows/sandbox-verification.yml").read_text()
    )["jobs"]
    fetch, verify = jobs["replay"]["steps"][-2:]
    retained = {
        s["with"]["name"]: s["with"]["retention-days"]
        for job in ("verify", "participant")
        for s in jobs[job]["steps"]
        if "retention-days" in s.get("with", {})
    }
    assert retained["penny-release"] == retained["participant-evidence"] == 7
    for number, name in enumerate(("participant-evidence", "penny-release"), 1):
        path = tmp_path / f"{number}.zip"
        with ZipFile(path, "w") as archive:
            archive.writestr(
                "artifact-index.json",
                json.dumps({"schema_version": version if number == 1 else 1}),
            )
        data = {
            "name": name,
            "expired": False,
            "id": number,
            "digest": "sha256:" + sha256(path.read_bytes()).hexdigest(),
        }
        (tmp_path / f"{name}.json").write_text(
            json.dumps({"total_count": 1, "artifacts": [data]})
        )
    stub = r"""
    export GITHUB_REPOSITORY=owner/repo GITHUB_REF_NAME=phase7-inference SOURCE_RUN=123
    gh() {
      case "$2" in
        repos/owner/repo/actions/runs/123)
          echo '{"head_repository":{"full_name":"owner/repo"},"head_branch":"phase7-inference","event":"workflow_dispatch","path":".github/workflows/sandbox-verification.yml","status":"completed"}' ;;
        repos/owner/repo/actions/runs/123/artifacts\?name=*) cat "${2##*=}.json" ;;
        repos/owner/repo/actions/artifacts/1/zip) cat 1.zip ;;
        repos/owner/repo/actions/artifacts/2/zip) cat 2.zip ;;
        *) return 1 ;;
      esac
    }
    """
    subprocess.run(["bash", "-c", stub + fetch["run"]], cwd=tmp_path, check=True)
    assert (tmp_path / "release.zip").exists() == (version == 2)
    if version == 2:
        extract = verify["run"].split("<<'PY'\n")[1].split("\nPY\n")[0]
        subprocess.run([sys.executable, "-I", "-c", extract], cwd=tmp_path, check=True)
        assert (tmp_path / "penny-release/artifact-index.json").is_file()
    # Reject altered downloads, including the separate build when it is required.
    (tmp_path / f"{version}.zip").write_bytes(b"corrupt")
    with pytest.raises(subprocess.CalledProcessError):
        subprocess.run(["bash", "-c", stub + fetch["run"]], cwd=tmp_path, check=True)
