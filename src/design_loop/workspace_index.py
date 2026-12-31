"""Regenerate a portable review index from one workspace run without advancing it."""

import json
import os
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import quote

from . import archive_views, workspace_archive
from .budgets import usd_to_microdollars
from .storage import IntegrityError
from .workspace_report import (
    _esc,
    _inference,
    _items,
    _kpi,
    _label,
    _score,
    _table,
    anchor,
)
from .workspace_report_assets import STYLE


def costs(c, *, session_cap=None, run_cap_microdollars=None):
    """Uncertain reservations still consume the cap. Reads must never settle them."""
    amounts = dict.fromkeys(("settled", "reserved", "unknown"), 0)
    for row in c.db.execute(
        """SELECT c.status, SUM(CASE WHEN c.status='settled' THEN c.actual ELSE c.reserved END) AS amount
           FROM charges c JOIN jobs j ON j.id=c.job
           WHERE j.run=? AND c.status!='released' GROUP BY c.status""",
        (c.rid,),
    ):
        amounts[row["status"]] = row["amount"]
    cap = c.config.limits.cost_limit_usd if session_cap is None else session_cap
    limit = None if cap is None else usd_to_microdollars(cap)
    if run_cap_microdollars is not None:
        limit = run_cap_microdollars
    remaining = None if limit is None else max(0, limit - sum(amounts.values()))
    return {"unit": "microdollars", **amounts, "limit": limit, "remaining": remaining}


def _money(value):
    return "Uncapped" if value is None else f"${value / 1_000_000:.6f}"


def _details(title, body):
    return f"<details><summary>{_esc(title)}</summary>{body}</details>"


def _decision(d):
    constraints = _items(d.get("constraints", []))
    return f"""<b>{_esc(_label(d["action"]))}</b> · {_esc(d["actor"])}
        <small>{_esc(d["at"])} · Review revision {_esc(d["target_revision"])}</small>
        <p>{_esc(d["rationale"])}</p>{constraints}"""


def _history(c, iid, kind):
    for row in c.db.execute(
        "SELECT rev, body FROM documents WHERE run=? AND kind=? AND logical_key=? ORDER BY rev",
        (c.rid, kind, iid),
    ):
        yield row["rev"], json.loads(row["body"])


class Views:
    """Only link to known review packets. Never accept external URLs or unsealed files."""

    def __init__(self, c, *, trial=False, modeled=False):
        self.c = c
        self.links = {}
        self.scenes = {}
        self.limitations = [
            "One simulated participant using a mock account. No panel score, selection or holdout result."
            if trial
            else "Simulated model participants use mock accounts. Findings are hypotheses for human research."
            if modeled
            else "Synthetic fixture with mock accounts. No live model or human usability study was run.",
            "Recorded charges cover ledger entries only. An uncapped run or zero settled cost does not imply free operation.",
        ]

    def evidence(self, name, label, fragment=""):
        if name not in self.links:
            row = self.c.db.execute(
                "SELECT digest FROM artifacts WHERE run=? AND path=?",
                (self.c.rid, name),
            ).fetchone()
            url = None
            if row and name.endswith(".html"):
                try:
                    path = self.c.ledger.artifacts.resolve(name)
                    if (
                        path.is_file()
                        and sha256(path.read_bytes()).hexdigest() == row["digest"]
                    ):
                        url = "../" + quote(name)
                except (OSError, ValueError, IntegrityError):
                    pass
            if not url:
                self.limitations.append("Missing or unverified packet: " + label)
            self.links[name] = url
        url = self.links[name]
        if not url:
            return f"<span>{_esc(label)} unavailable</span>"
        suffix = "#" + quote(fragment) if fragment else ""
        return f'<a href="{url}{suffix}">{_esc(label)}</a>'

    def archive(self, row):
        iid = row["id"]
        if row["state"] != "frozen":
            return ""
        ledger = self.c.ledger

        def link(view, label):
            href = quote(Path(view["index"]).relative_to(self.c.root).as_posix())
            return f'<a href="../{href}">{label}</a>'

        try:
            scene = workspace_archive.load(ledger, iid, verify=False)
            view = archive_views.show(ledger, scene)
            label = (
                "Frozen build" if view["playable"] else "Archive · playback unavailable"
            )
            result = link(view, label)
            if view["unavailable"]:
                self.limitations.append(
                    f"Some archive evidence is unavailable for round {row['number']}."
                )
            self.scenes[iid] = scene
            if parent := self.scenes.get(row["parent"]):
                diff = archive_views.compare(ledger, parent, scene)
                result += link(diff, "Compare with parent")
            return result
        except (OSError, ValueError, RuntimeError):
            self.limitations.append(
                f"Archive verification failed for round {row['number']}."
            )
            return "<span>Archive unavailable</span>"

    def proposals(self, iid):
        decisions = {}
        for _, d in _history(self.c, iid, "creative_review"):
            decisions.setdefault(d["target"], []).append(d)
        entries = []
        for row in self.c.db.execute(
            "SELECT id,rev,body FROM documents WHERE run=? AND kind='directions' AND logical_key=? ORDER BY rev",
            (self.c.rid, iid),
        ):
            plan = json.loads(row["body"])
            link = self.evidence(
                plan["index"], f"Compare proposals · revision {row['rev']}"
            )
            detail = ""
            for decision in decisions.get(row["id"], []):
                detail += _decision(decision)
                selected = decision.get("direction_ref")
                if selected:
                    detail += f"<p>Chosen direction · {_esc(selected)}</p>"
                if rejected := decision.get("rejected"):
                    detail += "<b>Rejected alternatives</b>" + _items(rejected)
            entries.append(
                f'<div class="choice">{link}<div>{detail or "No choice recorded"}</div></div>'
            )
        return "".join(entries)

    def trace(self, iid, board):
        c = self.c
        parts = []
        if resolution := c.read("resolution", iid):
            parts.append(
                _details(
                    "CLR-001 · Designer clarification",
                    f"<b>{_esc(resolution['decision'])}</b> · {_esc(resolution['decided_by'])}<p>{_esc(resolution['rationale'])}</p>",
                )
            )
        if retest := c.read("retest", iid):
            score = (
                f"{_score(retest['baseline']['score'])} → {_score(retest['observed']['score'])}"
                if retest["comparable"]
                else "Incomparable protocols"
            )
            metric = _esc(_label(retest.get("metric", "discovery")))
            if "accepted" in retest:
                score += (
                    " · "
                    + {True: "Met", False: "Missed", None: "Incomplete"}[
                        retest["accepted"]
                    ]
                )
            parts.append(f"""<div class="choice"><b>{metric} retest · {score}</b>
                <p>{_esc(retest["acceptance_check"])}</p>
                <small>{_esc(retest["change"])} · {_esc(retest["child_commit"])}</small></div>""")
        for f in c.read("findings", iid, []):
            detail = self.evidence(board, f["observation"], anchor("finding", f["id"]))
            parts.append(
                f"""<p><span class="tag">{_esc(f["severity"])} · {_esc(f["affected"])}/{_esc(f["eligible"])} affected</span> {detail}</p>"""
            )
        plan = c.read("review_plan", iid, {})
        dispositions = c.read("feedback", iid, {}).get("dispositions", [])
        if (change := plan.get("disposition")) and change not in dispositions:
            dispositions.append(change)
        for d in dispositions:
            fragment = (
                anchor("thread", d["thread_id"])
                if d.get("thread_id")
                else anchor("finding", d["finding_ref"])
                if d.get("finding_ref")
                else "study"
            )
            label = _label(d["response"])
            if d.get("finding_ref"):
                label += " · " + d["finding_ref"]
            thread = self.evidence(board, label, fragment)
            parts.append(
                f"<p><b>{thread}</b> · {_esc(d['rationale'])} {_esc(d.get('proposal') or '')}</p>"
            )
        parts.append(self.proposals(iid))
        if d := c.read("decision", iid):
            change = ""
            if plan.get("change"):
                change = f"""<p><b>Approved change · {_esc(plan["change"])}</b></p>
                    <p>{_esc(plan.get("acceptance_check") or "")}</p>"""
            parts.append(
                f'<div id="{anchor("decision", iid)}" class="choice">{_decision(d)}{change}</div>'
            )
        elif hold := c.read("automation_hold", iid):
            parts.append(f"<p>Automation paused · {_esc(hold['reason'])}</p>")
        return "".join(parts)

    def round(self, row):
        c, iid = self.c, row["id"]
        report = c.read("study_report", iid)
        coverage = c.read("coverage", iid, {})
        packet = c.read("board", iid, {})
        board = packet.get("index") or coverage.get("research_index")
        feedback = c.ledger.latest_document(c.rid, "feedback", iid)
        if feedback and packet.get("feedback") != feedback["id"]:
            self.limitations.append(
                f"Round {row['number']} board awaits the latest feedback."
            )
            board = None
        readonly = c.config.mode == "research_only"
        build = c.read("readonly_qa" if readonly else "release", iid, {})
        commit = (
            (coverage.get("source_commit") or row["base_commit"])
            if readonly
            else build.get("commit") or row["base_commit"]
        )
        build_label = "Private study build" if readonly else "Build"
        links, frames, metrics = [], "", ""
        if report:
            self.limitations.extend(report["limitations"])
            score = report["scores"]["overall"]
            qualified = (
                "Development target met"
                if report["qualifies"]
                else "Development target unmet"
            )
            if not score["coverage_complete"]:
                qualified = "Study incomplete"
            if readonly:
                qualified = "Research only · no selection"
            metrics = f"""<div class="score"><b>{_score(score["aggregate"])}</b> weighted · {qualified}
                <small>{score["counted_assignments"]} / {score["expected_assignments"]} counted · {len(report["attempts"])} attempts</small></div>"""
            if report.get("inference"):
                metrics += _details(
                    "Model and panel costs", _inference(report["inference"])
                )
        if coverage:
            links.append(self.evidence(coverage["index"], "Source coverage"))
            self.limitations.extend(coverage.get("unknown", []))
            self.limitations.extend(coverage.get("exclusions", []))
            self.limitations.extend(
                f"{k} · {v}" for k, v in coverage.get("unavailable", {}).items()
            )
            metrics += f"<small>Read-only source · {'verified unchanged' if coverage.get('source_unchanged') else 'unverified'} · {len(coverage.get('executable', []))} executable scenarios</small>"
        if board:
            links.extend(
                self.evidence(board, label, key)
                for label, key in (
                    ("Review board", "board"),
                    ("Session evidence", "study"),
                    ("Findings", "findings"),
                    ("Quality gates", "quality"),
                )
            )
            canvas = c.read("canvas", iid)
            gallery = "".join(
                self.evidence(
                    board, f"{f['title']} · {f['device']}", anchor("frame", f["id"])
                )
                for f in canvas["frames"]
            )
            frames = _details(
                f"Browse {len(canvas['frames'])} artboards",
                f'<div class="frames">{gallery}</div>',
            )
        for rev, tour in _history(c, iid, "walkthrough"):
            title = f"Walkthrough {rev} · {tour['title']}"
            if feedback and tour["feedback_ref"] != feedback["id"]:
                title += " (earlier feedback)"
            links.append(self.evidence(tour["index"], title, "board"))
        if c.read("decision", iid):
            links.append(f'<a href="#{anchor("decision", iid)}">Decision</a>')
        links.append(self.archive(row))
        info = c.read("candidate", iid, {}).get("info", {})
        identities = [
            ("Iteration", iid),
            ("Source revision", info.get("base_commit") or row["base_commit"]),
            ("Candidate commit", info.get("commit")),
            ("Dependency lock digest", info.get("lock_digest")),
            ("Build environment digest", info.get("environment_digest")),
            ("Design digest", info.get("design_digest")),
            ("Archive ref", self.scenes.get(iid, {}).get("archive_ref")),
        ]
        setup = _details(
            "Reproduce this round",
            _table(
                ("Input", "Recorded identity"),
                [
                    (_esc(key), f"<code>{_esc(value)}</code>")
                    for key, value in identities
                    if value
                ],
            )
            + f"<p>Restore the private project with the locked controller dependencies, then run <code>design-loop verify {_esc(c.rid)} --json</code>.</p>"
            + (
                f"<p>Inspect the frozen release with <code>design-loop archive show {_esc(iid)} --json</code>.</p>"
                if iid in self.scenes
                else ""
            ),
        )
        return f"""<article id="{anchor("round", iid)}" class="edition">
          <header><div><p class="eyebrow">{_esc(row["state"])} · {_esc(c.config.branch)}</p>
          <h3>Round {row["number"]:02}</h3></div><div>{metrics}</div></header>
          <small>Source <code>{_esc(commit or "pending")}</code> · {build_label} <code>{_esc(build.get("build_digest", "unreleased"))}</code></small>
          <div class="links">{"".join(links)}</div>{frames}{self.trace(iid, board)}{setup}</article>"""

    def outcome(self, status):
        validation = status.get("validation")
        selection = status.get("selection")
        if not selection:
            if self.c.run["mode"] == "research_only":
                return "<p>Research only · selection and holdout validation are outside the scope of this run.</p>"
            return "<p>No winner recorded. Development scores alone cannot validate a release.</p>"
        rows = []
        selected = (self.c.read("decision", self.c.iid) or {}).get("action") == "select"
        for a in selection.get("alternatives", []):
            link = anchor("round", a["iteration"])
            rows.append(
                (
                    f'<a href="#{link}">{_esc(a["commit"][:12])}</a>',
                    _score(a["aggregate"]),
                    _score(a["completion"]),
                    "Met" if a["qualifies"] else "Unmet",
                    ("Selected" if selected else "Highest ranked")
                    if a["iteration"] == selection["candidate"]
                    else "Alternative",
                )
            )
        ranking = _table(
            ("Tested commit", "Weighted", "Completion", "Target", "Decision"), rows
        )
        body = f"<p>{_esc(selection['rule'])}</p>{ranking}"
        if validation:
            self.limitations.extend(validation["limitations"])
            link = self.evidence(
                validation["index"], "Holdout sessions & scores", "study"
            )
            body += f"""<div class="choice"><b>Reserved validation · {_esc(_label(validation["outcome"]))}</b>
                <p>{_score(validation["aggregate"])} weighted · {validation["counted"]} / {validation["expected"]} counted · {validation["attempts"]} attempts</p>
                {link} · <code>{_esc(validation["commit"])}</code></div>"""
            body += _inference(
                self.c.read("validation", self.c.iid)["report"].get("inference")
            )
        else:
            body += "<p>No reserved validation result recorded.</p>"
        if d := status.get("validation_decision"):
            body += _decision(d)
        return body


def _operation(c, status, budget):
    jobs = [
        (_esc(r["owner"]), _esc(r["status"]), r["workers"], r["attempts"], r["errors"])
        for r in c.db.execute(
            """SELECT owner,status,COUNT(*) AS workers,SUM(attempt) AS attempts, COUNT(error) AS errors
          FROM jobs WHERE run=? GROUP BY owner,status ORDER BY owner,status""",
            (c.rid,),
        )
    ]
    workers = (
        _table(("Role", "State", "Jobs", "Attempts", "Errors"), jobs)
        if jobs
        else "<p>No workers dispatched.</p>"
    )
    ledger = _table(
        ("Settled", "Reserved", "Unknown", "Cap", "Remaining"),
        [
            tuple(
                _money(budget[k])
                for k in ("settled", "reserved", "unknown", "limit", "remaining")
            )
        ],
    )
    questions = _items([p["question"] for p in status["pending"] if p.get("question")])
    actions = " · ".join(status["next_actions"]) or "None available"
    reason = (status["reason"] or "").replace(str(c.root), "[project]")
    semantic = status.get("semantic_review")
    if semantic and semantic["pending"]:
        actions += f" · {semantic['pending']} blinded answers awaiting {semantic['stage']} review"
    return f"""<b>Checkpoint {status["revision"]}</b> · {_esc(c.run["updated"])}
        <p>{_esc(reason)}</p>{questions}<p><b>Available actions</b> · {_esc(actions)}</p>
        <h3>Charges in USD</h3>{ledger}
        {_details(f"Worker activity · {sum(r[3] for r in jobs)} attempts · {sum(r[4] for r in jobs)} recorded errors", workers)}"""


_CSS = """
body{overflow-wrap:anywhere}main{max-width:1120px}.hero{align-items:center}
.edition{background:var(--paper);border-radius:18px;padding:clamp(16px,3vw,32px);margin:18px 0;
 border:1px solid var(--line);scroll-margin:20px}
.edition:target,.choice:target{outline:3px solid var(--forest)}
.edition header{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:14px;margin-bottom:12px}
.edition h3{margin:0;font:2rem/1.1 Georgia,serif;letter-spacing:-.04em}
.score b{font-size:1.45rem;letter-spacing:-.05em}.score small,.choice small{display:block}
.links,.frames{display:flex;gap:10px;flex-wrap:wrap;margin:16px 0}
.links a,.choice a{border-radius:8px;padding:8px 12px;font-weight:650;background:var(--surface);text-decoration:none}
.links a:first-child,.choice a{background:var(--forest);color:var(--paper)}
.links a:hover,.choice a:hover{background:var(--lime);color:var(--ink)}
.frames a{flex:1 1 230px;font-size:.88rem}.choice{margin-top:16px;background:#f1f6e6;border-left:4px solid #b5d686;
 padding:16px 20px;border-radius:4px 10px 10px 4px}.choice p{margin:.4rem 0}.choice a{display:inline-block}
.kpi:first-child{background:var(--lime)}.kpi strong{font-size:clamp(1.25rem,2.4vw,1.75rem)}
@media(max-width:540px){nav{font-size:.8rem}.kpi{padding:12px}th,td{min-width:105px}}
"""


def publish(c):
    """Regenerable local view. The index and its archive views are disposable caches."""
    status = c.status()
    rows = list(
        c.db.execute("SELECT * FROM iterations WHERE run=? ORDER BY number", (c.rid,))
    )
    start = c.db.execute(
        "SELECT MIN(created) FROM documents WHERE run=?", (c.rid,)
    ).fetchone()[0]
    elapsed = datetime.fromisoformat(c.run["updated"]) - datetime.fromisoformat(start)
    duration = str(max(elapsed, timedelta())).split(".")[0]
    trial = status.get("inference")
    modeled = status.get("execution") == "model-panel"
    views = Views(c, trial=bool(trial), modeled=modeled)
    rounds = "".join(views.round(row) for row in rows)
    result = views.outcome(status)
    panel = status.get("panel")
    if modeled and panel is None:
        from . import workspace_panel

        panel = workspace_panel.summary(c, iid=rows[0]["id"])
    budget = costs(
        c,
        session_cap=trial["cap_usd"] if trial else None,
        run_cap_microdollars=panel["run_cap_microdollars"] if panel else None,
    )
    session = None
    if trial:
        from . import release, workspace_inference

        release.verify(c)
        if workspace_inference.pending(c):
            result = "<p>No sealed result. Recover the interrupted assignment before verification.</p>"
        else:
            session = workspace_inference.audit(c)
            result = f"""<p>Attempt outcome · <b>{_esc(_label(session["outcome"]))}</b> ·
            {_esc(session["actions"])} browser actions · {_esc(session["calls"])} recorded requests</p>"""
        result += f"""<p>{_esc(trial["provider"])} · <code>{_esc(trial["model"])}</code></p>
        <p>USD per million tokens · {_esc(trial["input_rate"])} input · {_esc(trial["output_rate"])} output</p>
        <p>Participant prompt digest · <code>{_esc(trial["prompt_digest"])}</code></p>
        <p>This checkpoint cannot start a scripted study or dispatch a second participant.</p>"""
    outcome = (status.get("selection") or c.read("coverage", c.iid, {}) or {}).get(
        "outcome"
    )
    if status["status"] == "CANCELLED":
        outcome = "cancelled"
    elif trial:
        outcome = (
            "unscored participant"
            if session and session["counted"]
            else "incomplete participant"
        )
    elif not outcome and status["status"] == "BLOCKED":
        outcome = "blocked"
    elif (
        not outcome
        and status.get("research")
        and not status["research"]["coverage_complete"]
    ):
        outcome = "incomplete"
    outcome = outcome or status["phase"]
    kpis = "".join(
        [
            _kpi("Outcome", _label(outcome), _label(status["status"])),
            _kpi(
                "Current round",
                f"{status['iteration_number']} / {c.config.max_iterations}",
                f"Branch · {c.config.branch}",
            ),
            _kpi("Elapsed", duration, "At last checkpoint"),
            _kpi(
                "Recorded cost",
                _money(budget["settled"]),
                f"Remaining · {_money(budget['remaining'])}",
            ),
        ]
    )
    limitations = list(dict.fromkeys(views.limitations))
    html = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
    <title>Penny · Pilot index · {_esc(c.config.branch)}</title><style>{STYLE}{_CSS}</style></head>
    <body><a class="skip" href="#main">Skip to overview</a>
    <header class="top"><div class="brand">penny<span>.</span></div>
    <nav><a href="#rounds">Rounds</a><a href="#outcome">Outcome</a><a href="#run">Activity</a></nav>
    <span class="private">Local review · Synthetic evidence</span></header>
    <main id="main"><div class="hero"><div><p class="eyebrow">Pilot index · {_esc(_label(c.run["mode"]))}</p>
    <h1>Edit Profile</h1><p>{_esc(status["execution"])} · {_esc(c.rid)}</p></div>
    <div class="build"><span>Phase · checkpoint {status["revision"]}</span><b>{_esc(_label(status["phase"]))}</b></div></div>
    <div class="metrics">{kpis}</div>
    <section id="rounds"><p class="eyebrow">Design history</p><h2>Evidence &amp; decisions</h2>{rounds}</section>
    <section id="outcome"><p class="eyebrow">{"Supervised inference" if trial else "Independent holdout"}</p><h2>{"One unscored participant" if trial else "Selection &amp; validation"}</h2>{result}</section>
    <section id="run"><p class="eyebrow">Controller ledger</p><h2>Run activity</h2>{_operation(c, status, budget)}
    <h3>Limitations</h3>{_items(limitations)}</section></main>
    <footer>Read-only pilot index · <a style="color:inherit" href="#main">Back to overview ↑</a></footer></body></html>"""
    name = f"pilot-views/{sha256(html.encode()).hexdigest()}.html"
    target = c.ledger.artifacts.resolve(name)
    target.parent.mkdir(mode=0o700, exist_ok=True)
    with NamedTemporaryFile(
        dir=target.parent, mode="w", encoding="utf-8", delete=False
    ) as output:
        output.write(html)
    os.replace(output.name, target)
    return {
        "index": name,
        "path": str(target),
        "url": target.as_uri(),
        "run_id": c.rid,
        "revision": status["revision"],
        "outcome": outcome,
        "costs": budget,
        **({"inference": trial, "participant": session} if trial else {}),
        **(
            {
                "panel": status.get("panel"),
                "semantic_review": status.get("semantic_review"),
            }
            if modeled
            else {}
        ),
        "limitations": limitations,
    }
