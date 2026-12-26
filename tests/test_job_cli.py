import json
import os
from pathlib import Path

import pytest

from design_loop import job_cli
from design_loop.adapters import authoring, sandbox
from design_loop.adapters.build import TEMPLATE

CANVAS = TEMPLATE.parents[1] / "examples" / "profile" / "design" / "canvas.json"


@pytest.fixture
def packet():
    return {"role": "designer", "canvas": json.loads(CANVAS.read_text())}


def test_client_local_reads_and_role_specific_schema(packet, tmp_path):
    def execute(*argv):
        return job_cli.run_fixture_cli(packet, argv, workspace=tmp_path)

    frames = json.loads(execute("canvas", "list", "--json"))
    assert frames == packet["canvas"]["frames"]
    assert json.loads(execute("canvas", "inspect", "overview-mobile")) == frames[1]
    assert b"design submit" in execute("--help")
    assert b"prototype submit" not in execute("--help")
    assert (
        execute("design", "submit", "--help")
        == b"design-loop design submit --file PROPOSAL.json\n"
    )
    schema = json.loads(execute("schema"))
    assert {entry["properties"]["op"]["const"] for entry in schema["oneOf"]} == {
        "canvas.arrange",
        "design.submit",
        "clarification.answer",
    }


def test_client_arrangement_uses_stable_frame_and_does_not_mutate_input(
    packet, tmp_path
):
    result = job_cli.run_fixture(
        packet,
        ["canvas", "arrange", "overview-mobile", "--y", "-50", "--x", "1600"],
        workspace=tmp_path,
    )
    assert result == job_cli.JobRequest(
        version=1,
        op="canvas.arrange",
        args={"frame_id": "overview-mobile", "x": 1600, "y": -50},
    )
    assert packet["canvas"]["frames"][1]["x"] == 1520


@pytest.mark.parametrize(
    ("role", "argv", "name"),
    [
        ("designer", ["design", "submit"], "design.submit"),
        ("engineer", ["prototype", "submit"], "prototype.submit"),
        ("engineer", ["clarification", "ask"], "clarification.ask"),
        ("designer", ["clarification", "answer", "CLR-001"], "clarification.answer"),
    ],
)
def test_client_submits_json_document(packet, tmp_path, role, argv, name):
    document = {"summary": "Penny role fixture"}
    (tmp_path / "work.json").write_text(json.dumps(document))
    result = job_cli.run_fixture(
        packet | {"role": role}, [*argv, "--file", "work.json"], workspace=tmp_path
    )
    args = {"document": document}
    if name == "clarification.answer":
        args["key"] = "CLR-001"
    assert result == job_cli.JobRequest(version=1, op=name, args=args)


@pytest.mark.parametrize(
    "argv",
    [
        ["review", "approve"],
        ["prototype", "submit", "--file", "draft.json"],
        ["clarification", "ask", "--file", "draft.json"],
        ["canvas", "arrange", "unknown", "--x", "0", "--y", "0"],
        ["canvas", "arrange", "overview-mobile", "--x", "0.5", "--y", "0"],
        ["canvas", "arrange", "overview-mobile", "--x", "0", "--x", "1"],
        ["design", "submit", "--file", "/etc/passwd"],
        ["design", "submit", "--file", "../proposal.json"],
    ],
)
def test_client_denies_privileged_operations_and_invalid_arguments(
    packet, tmp_path, argv
):
    with pytest.raises(ValueError):
        job_cli.run_fixture(packet, argv, workspace=tmp_path)


def test_client_rejects_nonregular_links_and_oversized_files(packet, tmp_path):
    (tmp_path / "document.json").write_text("{}")
    (tmp_path / "symlink.json").symlink_to("document.json")
    (tmp_path / "hardlink.json").hardlink_to(tmp_path / "document.json")
    os.mkfifo(tmp_path / "pipe.json")
    (tmp_path / "large.json").write_bytes(b" " * (job_cli.MAX_REQUEST_BYTES + 1))
    for name in ("symlink.json", "hardlink.json", "pipe.json", "large.json"):
        with pytest.raises(ValueError):
            job_cli.run_fixture(
                packet, ["design", "submit", "--file", name], workspace=tmp_path
            )


def test_document_is_decoded_by_controller_without_js_number_rounding(packet, tmp_path):
    document = tmp_path / "version 1.json"
    command = ["design", "submit", "--file", document.name]
    document.write_text('{\n  "large": 9007199254740993\n}\n')
    request = job_cli.run_fixture(packet, command, workspace=tmp_path)
    assert request.args["document"]["large"] == 9007199254740993
    document.write_text('{"same": 1, "same": 2}')
    with pytest.raises(ValueError, match="invalid JSON job request"):
        job_cli.run_fixture(packet, command, workspace=tmp_path)


@pytest.mark.parametrize(
    "raw",
    [
        b'{"version":1,"op":"design.submit","args":{"document":{}},"role":"designer"}\n',
        b'{"version":1,"op":"review.approve","args":{}}\n',
        b'{"version":1,"op":"prototype.submit","args":{"document":{}}}\n',
        b'{"version":1,"op":"design.submit","args":{"document":{}},"lease":"123"}\n',
        b'{"version":1,"op":"design.submit","args":{"document":{"foo":1,"foo":2}}}\n',
        b'{"version":true,"op":"design.submit","args":{"document":{}}}\n',
        b'{"version":1,"op":"design.submit","args":{"document":{"x":1e999}}}\n',
        b'{"version":1,"op":"design.submit","args":{"document":"bad"}}\n',
        b'{"version":1,"op":"canvas.arrange","args":{"frame_id":"x","x":true,"y":1}}\n',
        b'{"version":1,"op":"design.submit","args":{"document":{}}}',
        b'{"version":1,"op":"design.submit","args":{"document":{}}}\n{}\n',
        b"\xff\n",
        b" " * job_cli.MAX_REQUEST_BYTES + b"\n",
    ],
)
def test_decoder_rechecks_raw_shell_output(raw):
    with pytest.raises(ValueError):
        job_cli.parse_request(raw, role="designer")


def test_run_job_requires_containment_before_running_script(
    monkeypatch, packet, tmp_path
):
    def unavailable(dependencies):
        return {"available": False, "reason": "delegation unavailable"}

    monkeypatch.setattr(authoring, "probe", unavailable)
    with pytest.raises(sandbox.SandboxUnavailable, match="delegation unavailable"):
        authoring.run_job(
            Path("unused"),
            packet=packet,
            inputs=tmp_path,
            script="printf should-not-run",
        )


@pytest.mark.skipif(
    os.environ.get("DESIGN_LOOP_AUTHORING_E2E") != "1",
    reason="strict live authoring proof requires a delegated Linux runner",
)
def test_live_command_and_forged_stdout(packet, tmp_path):
    dependencies = TEMPLATE / "node_modules"
    (tmp_path / "proposal.json").write_text('{"summary":"Approved fixture"}')
    request = authoring.run_job(
        dependencies,
        packet=packet,
        inputs=tmp_path,
        script="""
if (printf changed > approved/proposal.json) 2>/dev/null; then exit 91; fi
design-loop canvas inspect overview-mobile > /tmp/frame.json
design-loop design submit --file approved/proposal.json
""",
    )
    assert request == job_cli.JobRequest(
        version=1,
        op="design.submit",
        args={"document": {"summary": "Approved fixture"}},
    )
    with pytest.raises(ValueError, match="outside the assigned job role"):
        authoring.run_job(
            dependencies,
            packet=packet | {"role": "engineer"},
            inputs=tmp_path,
            script="""printf '%s\n' '{"version":1,"op":"design.submit","args":{"document":{}}}'""",
        )
    with pytest.raises(ValueError, match="invalid job request envelope"):
        authoring.run_job(
            dependencies,
            packet=packet,
            inputs=tmp_path,
            script="""printf '%s\n' '{"version":1,"op":"review.approve","args":{},"role":"operator"}'""",
        )


def test_job_schema_includes_the_actual_proposal_payloads():
    schema = job_cli.request_schema("engineer")
    docs = {
        v["properties"]["op"]["const"]: v["properties"]["args"]["properties"][
            "document"
        ]
        for v in schema["oneOf"]
    }
    assert set(docs["prototype.submit"]["required"]) == {
        "design_ref",
        "spec_ref",
        "resolution_ref",
        "check",
    }
    assert "blocked_jobs" in docs["clarification.ask"]["required"]
    assert all(not model["additionalProperties"] for model in docs.values())
