import re
import shlex
from pathlib import Path

import pytest
import yaml

from design_loop.adapters import agents
from design_loop.adapters.paper import digest
from design_loop.cli import parser

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / ".agents/skills/design-loop/SKILL.md"


@pytest.mark.parametrize("version", [1, 3])
def test_prompt_pack_keeps_participant_standalone_and_pins_role_text(version):
    def read(name):
        return (ROOT / "prompts" / f"{name}.v{version}.md").read_text(encoding="utf-8")

    pins = agents.revisions(version=version)
    assert set(pins) == agents.ROLES
    for role in agents.ROLES:
        expected = read(role)
        if role != "participant":
            expected = read("shared") + "\n" + expected
        assert agents.instructions(role, version=version) == expected
        assert pins[role] == digest(expected)


def test_prompt_version_is_explicit_for_workspace_jobs():
    legacy = agents.revisions()
    workspace = agents.revisions(version=3)
    assert legacy == agents.revisions(version=1)
    assert all(workspace[role] != legacy[role] for role in agents.ROLES)
    for version in (True, 2, "3"):
        with pytest.raises(ValueError, match="unknown prompt version"):
            agents.instructions("designer", version=version)
    with pytest.raises(ValueError, match="unknown role"):
        agents.instructions("operator", version=3)


def test_skill_examples_use_supported_workspace_cli_and_fenced_mutations():
    skill = SKILL.read_text(encoding="utf-8")
    assert yaml.safe_load(skill.split("---", 2)[1])["name"] == "design-loop"
    commands = [
        parser().parse_args(
            [
                "12" if argument == "N" else argument
                for argument in shlex.split(line)[1:]
            ]
        )
        for block in re.findall(r"```bash\n(.*?)```", skill, re.DOTALL)
        for line in block.splitlines()
        if line.strip()
    ]
    assert {command.cmd for command in commands} == {
        "init",
        "start",
        "status",
        "inbox",
        "schema",
        "answer",
        "build",
        "study",
        "validate",
        "feedback",
        "review",
        "archive",
        "report",
        "index",
        "walkthrough",
        "verify",
        "pause",
        "resume",
        "cancel",
    }
    start = next(command for command in commands if command.cmd == "start")
    assert start.offline and start.source_ref == "fixture:penny"
    for command in commands:
        if command.cmd in {
            "answer",
            "build",
            "study",
            "validate",
            "feedback",
            "review",
            "walkthrough",
            "pause",
            "resume",
            "cancel",
        }:
            assert command.expected_revision == 12
            assert command.request_id == "UUID"
            assert command.json
