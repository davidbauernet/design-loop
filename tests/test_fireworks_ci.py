"""Exercise sandbox verification, evidence replay and the Fireworks environment gate."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from design_loop.adapters import fireworks_auth as auth
from scripts import verify_metadata_filter as metadata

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
    assert set(jobs) == {
        "authenticate",
        "checks",
        "flex_ref",
        "verify",
        "participant",
        "replay",
        "reuse",
        "smoke",
    }
    for job in ("checks", "verify", "replay", "reuse", "smoke", "flex_ref"):
        assert "environment" not in jobs[job]
        assert "id-token" not in jobs[job].get("permissions", {})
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


def test_flex_defaults_to_owner_checks_and_stays_outside_fireworks():
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/sandbox-verification.yml").read_text()
    )
    inputs = workflow[True]["workflow_dispatch"]["inputs"]
    assert inputs["runner"]["options"] == ["runson", "github"]
    assert inputs["runner"]["default"] == "runson"
    jobs = workflow["jobs"]
    smoke = jobs["smoke"]
    assert smoke["permissions"] == {}
    assert (
        "github.event_name == 'workflow_dispatch' && inputs.operation == 'smoke'"
        in smoke["if"]
    )
    assert all("uses" not in step for step in smoke["steps"])
    for name in ("participant", "authenticate", "replay"):
        assert jobs[name]["runs-on"] == "ubuntu-24.04"
    selector = smoke["runs-on"]
    for name in ("checks", "verify", "reuse"):
        assert jobs[name]["runs-on"] == selector
    assert "github.repository == 'davidbauernet/design-loop'" in selector
    assert (
        "github.event_name == 'workflow_dispatch' && inputs.runner == 'runson'"
        in selector
    )
    assert "needs.flex_ref.result == 'success'" in selector
    assert "github.ref" not in selector
    for name in ("smoke", "reuse", "checks", "verify"):
        assert "flex_ref" in jobs[name]["needs"]
        # A skipped ref check must still allow automatic and hosted jobs.
        assert "!cancelled()" in jobs[name]["if"]
    assert "fireworks" not in selector
    assert "(!vars.SANDBOX_RUNNER || vars.SANDBOX_RUNNER == 'runson')" in selector
    assert "github.event_name == 'push'" in selector
    assert "github.event_name == 'pull_request'" in selector
    assert "github.actor == github.repository_owner" in selector
    assert "github.triggering_actor == github.repository_owner" in selector
    assert (
        "github.event.pull_request.head.repo.full_name == github.repository" in selector
    )
    assert "github.event.pull_request.author_association == 'OWNER'" in selector
    assert selector.endswith("'ubuntu-24.04' }}")


@pytest.mark.parametrize(
    "ref,approved",
    [
        ("refs/heads/main", True),
        ("refs/heads/phase-7c-runson-flex", True),
        ("refs/heads/Main", False),
        ("refs/heads/MAIN", False),
        ("refs/heads/phase-7C-runson-flex", False),
        ("refs/heads/main/feature", False),
        ("refs/tags/main", False),
        ("refs/pull/4/merge", False),
    ],
)
def test_manual_flex_requires_exact_branch_before_provisioning(ref, approved):
    jobs = yaml.safe_load(
        (ROOT / ".github/workflows/sandbox-verification.yml").read_text()
    )["jobs"]
    guard = jobs["flex_ref"]
    assert guard["runs-on"] == "ubuntu-24.04"
    assert guard["permissions"] == {}
    assert (
        "github.event_name == 'workflow_dispatch' && inputs.runner == 'runson'"
        in guard["if"]
    )
    assert '["smoke","development","integration","sandbox"]' in guard["if"]
    (step,) = guard["steps"]
    assert step["shell"] == "bash"
    result = subprocess.run(
        ["bash", "-ec", step["run"]], env={"GITHUB_REF": ref}, check=False
    )
    assert (result.returncode == 0) == approved


def test_sandbox_launcher_does_not_depend_on_runner_sysctl():
    steps = yaml.safe_load(
        (ROOT / ".github/workflows/sandbox-verification.yml").read_text()
    )["jobs"]["checks"]["steps"]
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
        "install -D -o root -g root -m 0755 /usr/bin/bwrap /usr/lib/design-loop-ci/bwrap"
        in output
    )
    assert "apparmor_parser --add" in output
    assert "profile design-loop-bwrap /usr/lib/design-loop-ci/bwrap " in output
    assert "userns," in output
    service = next(
        step["run"] for step in steps if "systemd-run" in step.get("run", "")
    )
    script = (ROOT / "scripts/verify-sandbox.sh").read_text()
    path_setup = 'export PATH="/usr/lib/design-loop-ci:$PATH"'
    assert script.index(path_setup) < script.index("command -v bwrap")
    assert "$launcher != /usr/lib/design-loop-ci/bwrap" in script
    assert "stat -c '%u:%g:%a'" in script
    assert '--setenv="PATH=$PATH"' in service
    assert "--property=NoNewPrivileges=yes" in service
    assert (
        '--property=IPAddressDeny="169.254.169.254/32 fd00:ec2::254/128 127.0.0.2/32"'
        in service
    )
    probe = 'python3 -I scripts/verify_metadata_filter.py "${relative##*/}"'
    assert script.index(probe) < script.index("await launchBrowser()")


@pytest.mark.parametrize(
    "deny,allow,control,canary,passes",
    [
        ("169.254.169.254/32 fd00:ec2::254/128 127.0.0.2/32", "", True, False, True),
        ("169.254.169.254/32 fd00:ec2::254/128 127.0.0.2/32", "", True, True, False),
        ("169.254.169.254/32 fd00:ec2::254/128 127.0.0.2/32", "", False, False, False),
        (
            "169.254.169.254/32 fd00:ec2::254/128 127.0.0.2/32",
            "0.0.0.0/0",
            True,
            False,
            False,
        ),
        ("169.254.169.254/32 127.0.0.2/32", "", True, False, False),
        ("fd00:ec2::254/128 127.0.0.2/32", "", True, False, False),
        ("169.254.169.254/32 fd00:ec2::254/128", "", True, False, False),
    ],
)
def test_service_requires_active_metadata_filter(
    monkeypatch, deny, allow, control, canary, passes
):
    def show(command, **kwargs):
        if command[-1] == "run-test.service":
            return f"IPAddressAllow={allow}\nIPAddressDeny={deny}\nSlice=system.slice\n"
        assert command[-1] in ("system.slice", "-.slice")
        return "IPAddressAllow=\nSlice=-.slice\n"

    monkeypatch.setattr(metadata.subprocess, "check_output", show)
    monkeypatch.setattr(
        metadata, "reachable", {"127.0.0.1": control, "127.0.0.2": canary}.__getitem__
    )
    if passes:
        metadata.verify("run-test.service")
    else:
        with pytest.raises(RuntimeError):
            metadata.verify("run-test.service")


@pytest.mark.parametrize(
    "unit,allow,passes",
    [
        ("ci-test.slice", "169.254.169.254/32", False),
        ("ci.slice", "192.0.2.0/24 169.254.0.0/16", False),
        ("-.slice", "fd00:ec2::254/128", False),
        ("-.slice", "fd00::/8", False),
        ("-.slice", "127.0.0.0/8", False),
        ("-.slice", "192.0.2.0/24 2001:db8::/32", True),
    ],
)
def test_service_checks_inherited_allows_before_canary(
    monkeypatch, unit, allow, passes
):
    parents = {
        "run-test.service": "ci-test.slice",
        "ci-test.slice": "ci.slice",
        "ci.slice": "-.slice",
        "-.slice": "",
    }
    visited = []

    def show(command, **kwargs):
        assert command[-2] == "--"
        name = command[-1]
        visited.append(name)
        return (
            f"Slice={parents[name]}\nIPAddressAllow={allow if name == unit else ''}\n"
            "IPAddressDeny=169.254.169.254/32 fd00:ec2::254/128 127.0.0.2/32\n"
        )

    monkeypatch.setattr(metadata.subprocess, "check_output", show)
    if passes:
        monkeypatch.setattr(metadata, "reachable", lambda host: host == "127.0.0.1")
        metadata.verify("run-test.service")
        assert visited == list(parents)
    else:
        monkeypatch.setattr(metadata, "reachable", lambda host: pytest.fail(host))
        with pytest.raises(RuntimeError, match="allows protected traffic"):
            metadata.verify("run-test.service")
        assert visited[-1] == unit


@pytest.mark.parametrize("parent", ["", "system.slice"])
def test_service_requires_complete_slice_chain(monkeypatch, parent):
    def policy(unit):
        return {
            "Slice": "system.slice" if unit == "run-test.service" else parent,
            "IPAddressAllow": "",
            "IPAddressDeny": "169.254.169.254/32 fd00:ec2::254/128 127.0.0.2/32",
        }

    monkeypatch.setattr(metadata, "read_policy", policy)
    with pytest.raises(RuntimeError, match="Incomplete systemd slice hierarchy"):
        metadata.verify("run-test.service")


def test_service_canary_rejects_connection_errors(monkeypatch):
    def refused(*args):
        raise ConnectionRefusedError

    monkeypatch.setattr(metadata.socket.socket, "connect", refused)
    with pytest.raises(ConnectionRefusedError):
        metadata.reachable(metadata.CANARY)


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
        for job in ("checks", "participant")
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


MODES = ["autonomous", "creative_director", "research_only", "supervised"]


def test_only_full_matrix_can_certify_and_publish_one_checkpoint():
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/sandbox-verification.yml").read_text()
    )
    tier = workflow[True]["workflow_dispatch"]["inputs"]["operation"]
    assert tier["default"] == "sandbox"
    assert {"development", "integration", "sandbox"} <= set(tier["options"])
    jobs = workflow["jobs"]
    checks = jobs["checks"]
    assert checks["strategy"]["fail-fast"] is False
    assert not checks.get("continue-on-error")
    matrix = checks["strategy"]["matrix"]["suite"]
    for short in ("development", "integration"):
        assert f"inputs.operation == '{short}' && '[\"{short}\"]'" in matrix
    assert json.loads(matrix.split("'")[-2]) == ["core", *MODES]
    steps = checks["steps"]
    service = next(s for s in steps if "systemd-run" in s.get("run", ""))
    assert service["env"]["SUITE"] == "${{ matrix.suite }}"
    assert 'verify-sandbox.sh "$SUITE"' in service["run"]
    assert service["if"] == "matrix.suite != 'development'"
    uploads = {
        s["with"]["name"]: s for s in steps if "upload-artifact@" in s.get("uses", "")
    }
    assert uploads["penny-release"]["if"] == (
        "matrix.suite == 'core' && inputs.operation == 'fireworks-session'"
    )
    assert (
        "workspace-isolation-${{ matrix.suite }}-${{ github.run_attempt }}-${{ steps.fingerprint.outputs.key }}"
        in uploads
    )
    gate = jobs["verify"]
    assert gate["needs"] == ["flex_ref", "reuse", "checks"]
    assert "inputs.operation == 'sandbox'" in gate["if"]
    assert "inputs.operation == 'fireworks-session'" in gate["if"]
    assert "development" not in gate["if"] and "integration" not in gate["if"]
    assert set(jobs["participant"]["needs"]) == {"authenticate", "verify"}
    reused, step = gate["steps"]
    assert reused["id"] == "reused"
    assert "needs.checks.result == 'skipped'" in reused["if"]
    assert "github.event_name != 'workflow_dispatch'" in reused["if"]
    assert "needs.reuse.result == 'success'" in reused["if"]
    assert step["if"] == "steps.reused.outcome != 'success'"
    assert checks["needs"] == ["flex_ref", "reuse"]
    assert (
        "needs.reuse.result != 'success' || !needs.reuse.outputs.source" in checks["if"]
    )
    assert "github.run_attempt == '1'" in jobs["reuse"]["if"]
    assert (
        "github.event.pull_request.head.repo.full_name == github.repository"
        in jobs["reuse"]["if"]
    )
    assert jobs["reuse"]["permissions"] == {"actions": "read", "contents": "read"}
    for dep in ("verify", "authenticate"):
        assert f"needs.{dep}.result == 'success'" in jobs["participant"]["if"]
    assert step["env"]["CHECKS_RESULT"] == "${{ needs.checks.result }}"
    for result in ("failure", "cancelled", "skipped", "", "success"):
        code = subprocess.call(
            ["bash", "-ec", step["run"]], env={"CHECKS_RESULT": result}
        )
        assert (code == 0) == (result == "success")


@pytest.fixture
def suite_run(tmp_path):
    # Exercise shell dispatch and pipe failures without claiming real isolation.
    # Only the hosted service can run the privileged cgroup setup.
    script = (ROOT / "scripts/verify-sandbox.sh").read_text()
    setup, checks = script.split("if [[ $EUID == 0 ]]", 1)
    checks = checks[checks.index("out=test-results/phase1") :]
    fake = tmp_path / ".venv/bin"
    fake.mkdir(parents=True)
    for name in ("design-loop", "python", "node"):
        tool = fake / name
        tool.write_text(
            '#!/bin/bash\necho "$*" >> calls\n'
            'if [[ "$*" == *test_workspace_panel.py* ]]; then\n'
            "  [[ $DESIGN_LOOP_PHASE45_BACKUP == test-results/penny-release ]] || exit 1\n"
            "  [[ $DESIGN_LOOP_TEST_CHILD_WINNER == 1 ]] || exit 1\n"
            "fi\n"
            'if [[ -n $FAIL && "$*" == *"$FAIL"* ]]; then exit 5; fi\n'
        )
        tool.chmod(0o700)

    def run(suite=None, fail=""):
        args = [] if suite is None else [suite]
        log = tmp_path / "calls"
        log.write_text("")
        status = subprocess.call(
            ["bash", "-c", setup + checks, "verify-sandbox.sh", *args],
            cwd=tmp_path,
            env={"PATH": f"{fake}:/usr/bin:/bin", "FAIL": fail},
        )
        return status, log.read_text().splitlines()

    return run


def test_offline_model_checks_require_a_pre_study_checkpoint(suite_run):
    fast = (ROOT / "scripts/verify-development.sh").read_text()
    assert "tests/test_workspace_semantic.py" in fast
    status, calls = suite_run("core")
    assert status == 0
    assert any("test_workspace_semantic.py" in call for call in calls)
    (panel,) = [call for call in calls if "test_workspace_panel.py" in call]
    for name in ("inference", "loop", "model_report"):
        assert f"tests/test_workspace_{name}.py" in panel.split()
    assert suite_run("core", fail="test_workspace_loop.py")[0] != 0
    status, calls = suite_run("core", fail="phase45.py --prepare")
    assert status != 0 and panel not in calls
    assert panel not in suite_run("integration")[1]


@pytest.mark.parametrize("mode", MODES)
def test_each_mode_probes_then_runs_only_its_own_project(suite_run, mode):
    status, calls = suite_run(mode)
    assert status == 0
    assert calls == [
        "sandbox probe --json",
        f"scripts/phase6.py --mode {mode} --sandbox-jobs",
    ]
    assert suite_run(mode, fail="sandbox probe") == (5, ["sandbox probe --json"])
    assert suite_run(mode, fail="phase6.py")[0] != 0


def test_reduced_checks_cannot_publish_or_certify_a_project(suite_run):
    status, integration = suite_run("integration")
    assert status == 0 and integration[0] == "doctor --phase1 --json"
    assert any("keyboard navigation" in cmd for cmd in integration)
    assert all("scripts/phase" not in cmd for cmd in integration)
    assert suite_run("integration", fail="keyboard navigation")[0] != 0
    assert suite_run("unknown") == (2, [])
    assert suite_run("core", fail="doctor") == (5, ["doctor --phase1 --json"])
    status, core = suite_run("core")
    assert status == 0 and core[: len(integration)] == integration
    assert sum("phase45.py --prepare" in cmd for cmd in core) == 1
    assert any("phase6a.py" in cmd for cmd in core)
    assert not any("phase6.py" in cmd for cmd in core)
    assert suite_run("core", fail="phase45.py")[0] != 0
    status, serial = suite_run()
    assert status == 0 and serial == core + [
        f"scripts/phase6.py --mode {mode} --sandbox-jobs" for mode in MODES
    ]
