"""Portable local history. All links stay relative to the restored project."""

import json
from html import escape
from pathlib import Path
from tempfile import NamedTemporaryFile


def _publish(path, html):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with NamedTemporaryFile("w", dir=path.parent, delete=False, encoding="utf-8") as f:
        f.write(html)
    Path(f.name).replace(path)


def _card(c, it):
    iid = it["id"]
    folder = c.candidate_folder(it)
    details = []
    if it["parent"]:
        parent = c.db.execute(
            "SELECT run FROM iterations WHERE id=?", (it["parent"],)
        ).fetchone()
        details.append(
            f'<a href="../{parent[0]}/index.html#{it["parent"]}">Parent design</a>'
        )
    paths = [
        (c.base / iid / "design/snapshot.json", "Approved design"),
        (folder / "specs/interactions.json", "Interaction checks"),
        (folder / "builds/candidate.json", "Build inputs"),
        (folder / "qa/result.json", "QA and approval"),
        (folder / "reports/report.html", "Study"),
        (folder / "validation/reports/report.html", "Validation"),
        (c.base / iid / "manifest.json", "Manifest"),
        (c.base / iid / "artifacts.json", "Evidence digests"),
    ]
    for path, label in paths:
        if path.is_file():
            details.append(f'<a href="{path.relative_to(c.base)}">{label}</a>')
    title = f"{escape(c.config.branch)} / {it['number']:03}"
    if c.run["selected"] == iid:
        title += " · Selected"
    body = f'<section id="{iid}"><h2>{title}</h2><p>{it["state"]} · {escape(str(it["paper_file"]))}</p>'
    body += " · ".join(details)
    for key, title in (("report", "Development"), ("validation", "Holdout")):
        report = c.read(key, iid)
        if report:
            score = report["scores"]["overall"]
            value = score["aggregate"]
            label = (
                "Target met"
                if report["qualifies"]
                else "Incomplete"
                if not score["coverage_complete"]
                else "Below target"
            )
            body += f"<h3>{title} · {value if value is not None else 'Unscored'} · {label}</h3>"
            for row in report["findings"]:
                body += f"<p>{escape(row['severity'])} · {escape(row['observation'])}<br>Retest with {escape(row['acceptance_check'])}</p>"
    if it["git_commit"]:
        body += f"""<details><summary>Rebuild from the project directory</summary>
        <pre>mkdir rebuild-{iid}
git -C prototype archive {escape(it["git_commit"])} | tar -x -C rebuild-{iid}
cd rebuild-{iid}
npm ci
PENNY_VERSION=$(node -p "require('./design-loop.json').edition") npm run build</pre></details>"""
    return body + "</section>"


def write_index(c):
    state = c.status()
    expires, expired = c.db.execute(
        """SELECT min(a.expires),count(x.artifact) FROM artifacts a LEFT JOIN artifact_expirations x ON x.artifact=a.id
        WHERE a.run=? AND a.kind='recording'""",
        (c.rid,),
    ).fetchone()
    policy = f"Recording retention begins at closure and lasts {c.config.limits.recording_retention_days} days."
    if expires:
        policy = f"Recordings expire on {escape(expires)}."
    if expired:
        policy += f" {expired} files have expired. Their replay links are unavailable. Receipts and measurements are retained."
    body = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Penny design history</title>
    <style>body{max-width:68rem;margin:3rem auto;padding:0 1rem;font:17px/1.6 system-ui;color:#152e30}pre{white-space:pre-wrap;background:#eff6f2;padding:1rem;overflow-wrap:anywhere}a{color:#11655c}section{border-top:1px solid #c2d6d2;padding:1rem 0}summary{cursor:pointer}</style>
    <h1>Penny · design history</h1>"""
    body += f"<p>{escape(state['status'])} · {escape(str(state['reason']))} · {state['spent_microdollars']} µUSD spent · {state['reserved_microdollars']} µUSD reserved</p>"
    body += f"<p>{escape(c.config.paper_adapter)} designs · {escape(c.config.agent_adapter)} participants. All findings are synthetic. {policy}</p>"
    if state["uncertain_charges"]:
        body += f"<p>Billing reconciliation is pending for {len(state['uncertain_charges'])} calls. Recorded spend may be incomplete.</p>"
    for it in c.db.execute(
        "SELECT * FROM iterations WHERE run=? ORDER BY number", (c.rid,)
    ):
        body += _card(c, it)
    body += "<h2>Decisions and retests</h2>"
    for row in c.db.execute(
        """SELECT kind,logical_key,body FROM documents WHERE run=? AND kind IN
      ('question','answer','design_intent','repair','repair_hold','decision','selection','review_packet','retest','coverage_only','reconciliation') ORDER BY rowid""",
        (c.rid,),
    ):
        doc = json.loads(row["body"])
        if row["kind"] == "review_packet":
            doc.pop("report", None)
        body += (
            "<details><summary>"
            + escape(row["kind"] + " · " + row["logical_key"])
            + "</summary><pre>"
            + escape(json.dumps(doc, indent=2, ensure_ascii=False))
            + "</pre></details>"
        )
    _publish(c.ledger.artifacts.resolve(f"runs/{c.rid}/index.html"), body)
    project = '<!doctype html><meta charset="utf-8"><title>Penny runs</title><h1>Run history</h1>'
    for run in c.db.execute(
        "SELECT runs.id,branches.name,runs.status FROM runs JOIN branches ON branches.id=runs.branch ORDER BY runs.updated DESC"
    ):
        project += f'<p><a href="runs/{run["id"]}/index.html">{escape(run["name"])} · {run["id"]}</a> · {run["status"]}</p>'
    _publish(c.root / "index.html", project)
