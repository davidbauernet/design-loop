"""Verify live contracts with local doubles and no provider requests."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from design_loop import config, controller, host_flow, research
from design_loop.adapters import agents, host, paper, participant
from design_loop.evaluation import FirstImpression, Interview
from design_loop.models import ParticipantAction
from design_loop.storage import Ledger, new_id

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "profile"
DEMO_SHA = "1" * 64


def inspection(file_id, *, name, destination=None, title="Original"):
    inventory = host.Inventory(
        pages=[
            host.Page(key="desktop", name="Desktop", artboards=["desktop.dashboard"])
        ],
        components={},
        assets={},
        fonts=["Instrument Serif"],
        tokens={"base": "#fffffe"},
        text={"heading": title},
        element_digests={"desktop.dashboard": DEMO_SHA, "heading": paper.digest(title)},
        renders={"desktop.dashboard": DEMO_SHA},
    )
    node = f"{file_id}-dashboard"
    return host.Inspection(
        manifest={
            "file_id": file_id,
            "url": f"https://paper.example/{file_id}",
            "snapshot": paper.digest(inventory.model_dump(mode="json")),
            "inventory_ref": "inventory.json",
            "node_map_ref": "nodes.json",
            "screens": [
                {
                    "key": "desktop.dashboard",
                    "node": node,
                    "page": "desktop",
                    "state": "default",
                    "width": 1440,
                    "height": 900,
                    "screenshot_ref": "dashboard.png",
                    "jsx_ref": "dashboard.jsx",
                }
            ],
        },
        name=name,
        destination=destination,
        team="test-team",
        inventory=inventory,
        nodes={"desktop.dashboard": node, "heading": f"{file_id}-heading"},
        unavailable_fonts=[],
        unresolved_assets=[],
    )


def receipt(claim, evidence):
    return {
        "version": 1,
        "job": claim["job"],
        "attempt": claim["attempt"],
        "input_revision": claim["input_revision"],
        "actor": claim["actor"],
        "kind": claim["work_order"]["kind"],
        "evidence": evidence.model_dump(mode="json"),
    }


def test_lost_native_copy_receipt_is_reconciled_before_any_further_write(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(host, "authenticate", lambda actor: True)
    monkeypatch.setenv("DESIGN_LOOP_PAPER_DESTINATION", "disposable")
    monkeypatch.setenv("DESIGN_LOOP_PAPER_PROBE_SOURCE", "probe-source")
    cfg = config.RunConfig(paper_adapter="host", agent_adapter="sdk", max_iterations=1)
    brief = config.load_brief(EXAMPLE / "brief.yaml")
    study = config.load_study(EXAMPLE / "study.yaml", cfg)
    parent = inspection("parent", name="Approved source")
    probe_source = inspection("probe-source", name="Probe source")
    with Ledger(tmp_path) as ledger:
        pid = ledger.create_project("paper workflow")
        with ledger.lease(pid) as token:
            rid = controller.create(
                ledger,
                token,
                pid,
                new_id(),
                {"source_file": "parent"},
                brief,
                cfg,
                study,
            )
            c = controller.Controller(ledger, rid, pid, token)
            c.advance("PREPARING_FILE", "test study locked")
            folder = c.base / c.iid

            def prepare():
                return host_flow.prepare(c, c.iteration, folder)

            def claim(kind):
                job = host_flow._job(c, kind)
                return c.command(
                    "claim",
                    {"job": job["id"], "actor": job["owner"]},
                    new_id(),
                    c.run["revision"],
                )

            def submit(order, data):
                return c.command(
                    "submit",
                    {
                        "job": order["job"],
                        "attempt": order["attempt"],
                        "actor": order["actor"],
                        "file": data,
                    },
                    new_id(),
                    c.run["revision"],
                )

            assert not prepare()
            issued = claim("inspect")
            with pytest.raises(ValueError, match="input revision"):
                submit(
                    issued,
                    receipt(issued, parent)
                    | {"input_revision": issued["input_revision"] + 1},
                )
            assert submit(issued, receipt(issued, parent))["accepted"]
            assert not prepare()
            issued = claim("capabilities")
            capability = host.Capabilities(
                team=parent.team,
                destination="disposable",
                guide_digest=DEMO_SHA,
                tools=dict.fromkeys(host.READ_TOOLS | {"duplicate_file"}, DEMO_SHA),
                native_copy_tool="duplicate_file",
                disposable_copy=inspection(
                    "sample-copy", name="Sample", destination="disposable"
                ),
                disposable_parent_before=probe_source,
                disposable_parent_after=probe_source,
            )
            assert submit(issued, receipt(issued, capability))["accepted"]
            assert not prepare()
            issued = claim("duplicate")
            intent = issued["work_order"]
            destination = intent["destination"]
            child = inspection(
                "child", name=intent["final_name"], destination=destination
            )
            with ledger.transaction() as db:
                ledger.recover_jobs(db, rid, force=True)
            assert not prepare()
            recovered = claim("reconcile-copy")
            copy = host.CopyReadback(
                key=intent["key"],
                destination=destination,
                listing_complete=True,
                matches=[
                    host.Resource(
                        file_id="child", name=child.name, destination=destination
                    )
                ],
                parent_after=parent,
                child=child,
            )
            with pytest.raises(ValueError, match="parent"):
                submit(
                    recovered,
                    receipt(
                        recovered,
                        copy.model_copy(
                            update={
                                "parent_after": inspection(
                                    "parent",
                                    name=parent.name,
                                    title="Unexpected change",
                                )
                            }
                        ),
                    ),
                )
            assert submit(recovered, receipt(recovered, copy))["accepted"]
            assert not prepare()
            assert c.iteration["paper_file"] is None
            verified = claim("verify-copy")
            assert submit(verified, receipt(verified, copy))["accepted"]
            assert prepare()
            assert c.run["phase"] == "DESIGNING"
            assert c.iteration["paper_file"] == "child"
            assert (
                ledger.conn.execute(
                    "SELECT count(*) FROM effects WHERE kind='duplicate'"
                ).fetchone()[0]
                == 1
            )


def test_participant_model_projection_and_goal_disclosure_are_fenced(tmp_path):
    from base64 import b64decode

    path = tmp_path / "initial.png"
    path.write_bytes(b64decode(agents._probe_image("green").split(",", 1)[1]))
    frame = {
        "session": "opaque-session-canary",
        "screenshot": path.name,
        "width": 64,
        "height": 64,
        "viewport_token": "private-token-canary",
    }
    chronology = []

    class Browser:
        @staticmethod
        def request(kind, **packet):
            chronology.append(kind)
            if kind == "open":
                assert packet["binding"]["assignment"] == "assignment-canary"
                return frame.copy()
            assert packet["session"] == "opaque-session-canary"
            if kind == "impression":
                assert packet["first_impression"]["offering"] == "Banking"
                return {"goal": "Change your job title"}
            if kind == "act":
                assert packet["action"]["viewport_token"] == "private-token-canary"
                return {"outcome": "abandoned"}
            assert packet["interview"]["trust_rating"] == 3
            return {"outcome": "abandoned"}

    study = config.load_study(EXAMPLE / "study.yaml", config.RunConfig())
    profile = research.make_panel(
        config.load_brief(EXAMPLE / "brief.yaml"),
        study,
        config.RunConfig(),
        iteration=1,
    )[0].persona
    scenario = next(iter(study.scenarios.values())).model_copy(
        update={"goal": "Change your job title"}
    )
    assignment = SimpleNamespace(
        persona=profile.model_copy(update={"evidence": ["evidence-canary"]}),
        scenario=scenario.model_copy(update={"outcome_check": "check-canary"}),
        device=profile.device,
    )

    def worker(view, output_type):
        chronology.append(view.stage + "-call")
        public = json.dumps(agents.public_input(view))
        assert "-canary" not in public
        if output_type is FirstImpression:
            assert "goal" not in public
            return FirstImpression(
                offering="Banking",
                audience="Consumers",
                first_action="Read",
                noticed=[],
            )
        assert "Change your job title" in public
        if output_type is ParticipantAction:
            return ParticipantAction(
                action="abandon", observation="Cannot find it", expectation="Leave"
            )
        assert output_type is Interview
        return Interview(
            helped="Navigation",
            confusion="Labels",
            needed="Clarity",
            would_continue=False,
            trust_rating=3,
        )

    assert participant.run_session(
        Browser(),
        worker,
        tmp_path,
        assignment,
        {"binding": {"assignment": "assignment-canary"}},
        (64, 64),
    ) == {"outcome": "abandoned"}
    assert chronology == [
        "open",
        "impression-call",
        "impression",
        "action-call",
        "act",
        "interview-call",
        "finish",
    ]


def test_live_call_reserves_before_dispatch_and_settles_usage(tmp_path, monkeypatch):
    import time

    from design_loop.budgets import BudgetExhausted

    monkeypatch.setenv("DESIGN_LOOP_MODEL", "test-vision-model")
    monkeypatch.setenv("DESIGN_LOOP_MODEL_MAX_INPUT_TOKENS", "500")
    monkeypatch.setenv("DESIGN_LOOP_INPUT_USD_PER_MILLION", "10")
    monkeypatch.setenv("DESIGN_LOOP_OUTPUT_USD_PER_MILLION", "10")
    brief = config.load_brief(EXAMPLE / "brief.yaml")
    cfg = config.RunConfig(
        limits=config.Limits(cost_limit_usd=0.01, max_output_tokens_per_call=500)
    )
    study = config.load_study(EXAMPLE / "study.yaml", cfg)

    with Ledger(tmp_path) as ledger:
        pid = ledger.create_project("model accounting")
        with ledger.lease(pid) as token:
            rid = controller.create(ledger, token, pid, new_id(), {}, brief, cfg, study)
            with ledger.transaction() as db:
                doc = ledger.latest_document(rid, "study", "initial")["id"]
                job = ledger.queue_job(
                    db, rid, "participant.attempt", "participant", doc
                )
                ledger.claim_job(db, rid, job, "participant")
            calls = participant.Calls(
                ledger,
                rid,
                job,
                cfg.limits,
                "INITIALIZED",
                token,
                pid,
                time.monotonic() + 10,
            )

            async def provider(*_args, **_kwargs):
                assert ledger.get_run(rid)["reserved"] == 10_000
                return agents.ModelCall(
                    FirstImpression(
                        offering="Banking",
                        audience="Consumers",
                        first_action="Read",
                        noticed=[],
                    ),
                    "test-vision-model",
                    100,
                    10,
                    "provider-response",
                )

            monkeypatch.setattr(agents, "run_worker", provider)
            view = agents.View(
                profile="Prospective customer",
                device="desktop",
                stage="impression",
                image=agents._probe_image("red"),
            )
            assert calls.call(view, FirstImpression).first_action == "Read"
            assert ledger.get_run(rid)["spent"] == 1100
            assert ledger.get_run(rid)["reserved"] == 0
            with pytest.raises(BudgetExhausted):
                calls.call(view, FirstImpression)


def test_readonly_host_import_pins_paper_renders_and_review(tmp_path, monkeypatch):
    from base64 import b64encode

    from design_loop.adapters.build import TEMPLATE, checksums

    monkeypatch.setattr(host, "authenticate", lambda actor: True)
    cfg = config.RunConfig(
        paper_adapter="host", agent_adapter="sdk", mode="research_only"
    )
    reference = TEMPLATE / "reference" / "v1"
    calibrated = json.loads((reference / "manifest.json").read_text())
    screen_rows = []
    export_rows = []
    renders = {}
    nodes = {"dashboard.account": "account-node"}
    pages = []

    def encoding(name, body):
        return host.ExportFile(
            name=name, sha256=paper.digest(body), content=b64encode(body).decode()
        )

    for device, entries in calibrated["screens"].items():
        current = []
        viewport = cfg.devices[device]
        for key, entry in entries.items():
            stable = (
                device
                + "."
                + {
                    "overview": "account.overview",
                    "personal-editor": "profile.personal.editor",
                    "loading": "profile.loading",
                    "save-success": "save.success",
                    "load-error": "profile.load.error",
                }.get(key, key)
            )
            current.append(stable)
            nodes[stable] = stable + "-node"
            screen_rows.append(
                {
                    "key": stable,
                    "node": nodes[stable],
                    "page": device,
                    "state": key,
                    "width": viewport.width,
                    "height": viewport.height,
                    "screenshot_ref": entry["image"],
                    "jsx_ref": stable + ".jsx",
                }
            )
            image = encoding(entry["image"], (reference / entry["image"]).read_bytes())
            renders[stable] = image.sha256
            export_rows.append(
                host.ScreenExport(
                    screen=stable,
                    node=nodes[stable],
                    scale=1,
                    screenshot=image,
                    jsx=encoding(stable + ".jsx", b"export default () => <main />;\n"),
                    geometry=entry["rects"],
                )
            )
        pages.append(host.Page(key=device, name=device.title(), artboards=current))
    inventory = host.Inventory(
        pages=pages,
        components={},
        assets={},
        fonts=["Instrument Serif"],
        tokens={},
        text={},
        renders=renders,
        element_digests=dict.fromkeys(nodes, DEMO_SHA),
    )
    source = host.Inspection(
        manifest={
            "file_id": "source",
            "url": "https://paper.example/source",
            "snapshot": paper.digest(inventory.model_dump(mode="json")),
            "screens": screen_rows,
            "inventory_ref": "inventory.json",
            "node_map_ref": "nodes.json",
        },
        name="Source",
        team="team",
        destination=None,
        unavailable_fonts=[],
        unresolved_assets=[],
        nodes=nodes,
        inventory=inventory,
    )
    exported = host.ExportEvidence(
        file_id="source",
        snapshot=source.manifest.snapshot,
        edition=1,
        screens=export_rows,
        spec=[
            {
                "screen": "dashboard",
                "element": "account",
                "node": nodes["dashboard.account"],
                "trigger": "click",
                "preconditions": [],
                "action": "navigate",
                "destination": "account.overview",
                "feedback": "Account overview",
                "return_behavior": "Restore focus",
                "check": "account.entry",
            }
        ],
    )
    with Ledger(tmp_path) as ledger:
        pid = ledger.create_project("readonly Paper import")
        with ledger.lease(pid) as token:
            rid = controller.create(
                ledger,
                token,
                pid,
                new_id(),
                {"source_file": "source"},
                config.load_brief(EXAMPLE / "brief.yaml"),
                cfg,
                config.load_study(EXAMPLE / "study.yaml", cfg),
            )
            c = controller.Controller(ledger, rid, pid, token)
            c.advance("PREPARING_FILE", "test study locked")
            folder = c.base / c.iid

            def advance(kind, payload):
                assert not host_flow.prepare(c, c.iteration, folder)
                job = host_flow._job(c, kind)
                issued = c.command(
                    "claim",
                    {
                        "job": job["id"],
                        "actor": job["owner"],
                    },
                    new_id(),
                    c.run["revision"],
                )
                response = c.command(
                    "submit",
                    {
                        "actor": job["owner"],
                        "job": job["id"],
                        "attempt": issued["attempt"],
                        "file": receipt(issued, payload),
                    },
                    new_id(),
                    c.run["revision"],
                )
                assert response["accepted"]

            advance("inspect", source)
            advance(
                "capabilities",
                host.Capabilities(
                    team=source.team,
                    destination=None,
                    guide_digest=DEMO_SHA,
                    tools=dict.fromkeys(host.READ_TOOLS, DEMO_SHA),
                    native_copy_tool=None,
                    disposable_copy=None,
                    disposable_parent_before=None,
                    disposable_parent_after=None,
                ),
            )
            advance("export", exported)
            advance(
                "approve-export",
                host.ExportApproval(
                    file_id="source",
                    snapshot=source.manifest.snapshot,
                    capture_digest=host.capture_digest(exported),
                    approved=True,
                    rationale="Reviewed exported screen roster and geometry.",
                ),
            )
            assert host_flow.prepare(c, c.iteration, folder)
            assert c.run["phase"] == "IMPLEMENTING"
            assert (
                ledger.conn.execute("SELECT count(*) FROM effects").fetchone()[0] == 0
            )
            live = c.read("live_export", c.iid)
            design = c.read("design", c.iid)
            staged = c.root / live["reference_dir"]
            approval = json.loads((staged / "approval.json").read_text())
            assert approval["manifest_sha256"] == paper.digest(
                (staged / "manifest.json").read_bytes()
            )
            assert design["paper_snapshot"] == source.manifest.snapshot
            assert design["snapshot"] == paper.digest(design["inventory"])
            assert design["inventory"]["renders"]["digest"] == paper.digest(
                checksums(staged)
            )
            ledger.artifacts.verify(run_id=rid)


def test_semantic_orders_are_independent_and_blinded(tmp_path, monkeypatch):
    monkeypatch.setattr(host, "authenticate", lambda actor: True)
    cfg = config.RunConfig(
        paper_adapter="fixture", agent_adapter="sdk", max_iterations=1
    )
    brief = config.load_brief(EXAMPLE / "brief.yaml")
    study = config.load_study(EXAMPLE / "study.yaml", cfg)
    with Ledger(tmp_path) as ledger:
        pid = ledger.create_project("blinded reviewers")
        with ledger.lease(pid) as token:
            rid = controller.create(ledger, token, pid, new_id(), {}, brief, cfg, study)
            c = controller.Controller(ledger, rid, pid, token)
            for phase in (
                "PREPARING_FILE",
                "DESIGNING",
                "IMPLEMENTING",
                "VERIFYING",
                "TESTING",
            ):
                c.advance(phase, "test review scope")
            assignment = c.panel(c.iteration)[0]
            evidence = {
                assignment.id: [
                    {
                        "receipt": {
                            "outcome": "verified",
                            "first_impression": {
                                "offering": "Financial guidance platform",
                                "audience": "Young professionals",
                                "first_action": "Read about the site",
                                "noticed": ["Header"],
                            },
                            "binding": {"session": "private-session-canary"},
                        }
                    }
                ]
            }
            assert (
                host_flow.semantic_reviews(
                    c, [assignment], evidence, iteration_id=c.iid
                )
                is None
            )
            jobs = c.db.execute("SELECT * FROM jobs ORDER BY rowid").fetchall()
            assert [job["owner"] for job in jobs] == ["researcher", "qa"]
            for job in jobs:
                issued = c.command(
                    "claim",
                    {"job": job["id"], "actor": job["owner"]},
                    new_id(),
                    c.run["revision"],
                )
                packet = json.dumps(
                    {
                        key: issued[key]
                        for key in (
                            "operation",
                            "work_order",
                            "evidence_schema",
                            "actor",
                            "job",
                            "attempt",
                            "input_revision",
                        )
                    }
                )
                for private in (
                    rid,
                    c.iid,
                    assignment.id,
                    "private-session-canary",
                    "verified",
                ):
                    assert private not in packet
                verdict = host.SemanticJudgment(
                    offering=False,
                    audience=True,
                    cues=[],
                    rationale="The response identifies the audience but the offering is ambiguous.",
                )
                reply = {
                    "job": job["id"],
                    "attempt": issued["attempt"],
                    "actor": job["owner"],
                    "file": receipt(issued, verdict),
                }
                assert c.command("submit", reply, new_id(), c.run["revision"])[
                    "accepted"
                ]
            result = host_flow.semantic_reviews(
                c, [assignment], evidence, iteration_id=c.iid
            )
            assert [judgment["reviewer"] for judgment in result[assignment.id]] == [
                "researcher",
                "qa",
            ]
            assert ledger.conn.execute("SELECT count(*) FROM jobs").fetchone()[0] == 2
