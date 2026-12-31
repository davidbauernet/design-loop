import os
from pathlib import Path

import pytest

from design_loop.adapters import authoring, sandbox
from design_loop.adapters.build import TEMPLATE


def test_authoring_probe_stops_when_required_build_controls_are_missing(monkeypatch):
    def no_delegation(dependencies):
        return {"available": False, "reason": "no delegated cgroup"}

    def unexpected_shell(dependencies):
        pytest.fail("authoring shell was invoked without verified controls")

    monkeypatch.setattr(sandbox, "probe", no_delegation)
    monkeypatch.setattr(authoring, "_prove_roles", unexpected_shell)
    assert authoring.probe(Path("unused")) == {
        "available": False,
        "reason": "no delegated cgroup",
    }
    with pytest.raises(sandbox.SandboxUnavailable, match="no delegated cgroup"):
        authoring.require(Path("unused"))


def test_authoring_probe_reports_role_isolation_failure(monkeypatch):
    def verified_build(dependencies):
        return {"available": True, "backend": "test", "checks": []}

    def failed_role(dependencies):
        raise sandbox.SandboxUnavailable("engineer shell isolation probe failed")

    monkeypatch.setattr(sandbox, "probe", verified_build)
    monkeypatch.setattr(authoring, "_prove_roles", failed_role)
    assert authoring.probe(Path("unused")) == {
        "available": False,
        "reason": "engineer shell isolation probe failed",
    }


def test_authoring_probe_requires_real_sandbox_or_reports_capability_blocker():
    report = authoring.probe(TEMPLATE / "node_modules")
    if not report["available"]:
        if os.environ.get("DESIGN_LOOP_AUTHORING_E2E") == "1":
            pytest.fail(report["reason"])
        assert report["reason"]
        return
    assert report["backend"] == "bubblewrap+cgroup-v2"
    assert report["roles"] == ["designer", "engineer"]
    assert {
        "role-scoped-writes",
        "git-and-ledger-omitted",
        "sibling-and-private-inputs-omitted",
        "bounded-output-filesystem",
        "isolated-network",
        "aggregate-cpu",
        "process-tree-memory",
        "process-tree-deadline",
    } <= set(report["checks"])
