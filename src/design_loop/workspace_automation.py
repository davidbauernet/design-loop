"""Section 26 policy for the sandboxed, zero-provider-cost Penny fixture."""

from . import budgets, config, models, workspace_history
from .adapters import authoring, build
from .adapters import penny_workspace as penny
from .storage import ConflictError

POLICY = "penny-scripted-v1/section-26"


def require(c):
    if not c.sandboxed or c.config.agent_adapter != "scripted":
        raise ConflictError("autonomous execution requires sandboxed fixture jobs")
    authoring.require(build.TEMPLATE / "node_modules")
    spent, uncertain = c.db.execute(
        """SELECT COALESCE(SUM(CASE WHEN c.status='settled' THEN c.actual END),0),
                  COUNT(CASE WHEN c.status IN ('reserved','unknown') THEN 1 END)
           FROM charges c JOIN jobs j ON j.id=c.job WHERE j.run=?""",
        (c.rid,),
    ).fetchone()
    cap = c.config.limits.cost_limit_usd
    if uncertain or (cap is not None and spent >= budgets.usd_to_microdollars(cap)):
        raise ConflictError("resolve outstanding charges or cost limit before dispatch")


def rule(report, ranking, *, last, can_revise):
    """Return an action and the evidence-based rationale. None opens human review."""
    if (
        not report["gate_passed"]
        or not report["scores"]["overall"]["coverage_complete"]
    ):
        return None, "Incomplete development evidence or release gates"
    if any(f["severity"] == "critical" for f in report["findings"]):
        return None, "Critical finding needs review"
    for comparison in report["comparisons"].values():
        if not comparison["comparable"]:
            return None, "Studies are incomparable"
        if comparison["review_reasons"]:
            return None, " / ".join(comparison["review_reasons"])
    if not ranking["candidate"]:
        return None, "No comparable measured candidate"
    if ranking["eligible"]:
        return "select", "Validate the highest-ranked qualifying development build"
    if last:
        return "finish", "Round limit reached without a qualifying build"
    if not can_revise:
        return None, "No preauthorized revision matches the evidence and protections"
    return "continue", "Retest clearer section labels after observed discovery failures"


def review(c):
    if c.read("automation_hold", c.iid):
        return False

    def decide(db, run):
        report = c.read("study_report", c.iid)
        ranking = workspace_history.ranking_for_review(c)
        constraints = workspace_history.protected(c)
        finding = next(
            (
                f
                for f in c.read("findings", c.iid)
                if f["id"] == "promotion.destination-missed"
                and f["owner"] == "designer"
                and f["build_ref"] == report["build_ref"]
            ),
            None,
        )
        authorized = config.load_brief(build.ROOT / "examples/profile/brief.yaml")
        action, reason = rule(
            report,
            ranking,
            last=c.iteration["number"] >= c.config.max_iterations,
            can_revise=bool(
                finding
                and c.brief.creative == authorized.creative
                and c.brief.product.model_dump(exclude={"source_ref"})
                == authorized.product.model_dump(exclude={"source_file"})
                and penny.edition(c.root, c.source_commit) == 1
                and "labels" in workspace_history.choices(c, constraints)
            ),
        )
        plan = {"automation": POLICY, "report_ref": c.doc("study_report")["id"]}
        if action is None:
            c.put(
                "automation_hold", c.iid, {**plan, "reason": reason, "ranking": ranking}
            )
            return c.move(reason=reason)
        if action == "continue":
            disposition = models.DesignChange(
                finding_ref=finding["id"],
                response="adapt",
                rationale=reason,
                proposal="Use Job & Employer and Personal Details while preserving the approved layout.",
                protected_impact=[],
                verification_ref=None,
            )
            plan.update(
                change="labels",
                disposition=disposition.model_dump(mode="json"),
                acceptance_check=finding["acceptance_check"],
            )
        return workspace_history._record(
            c,
            action,
            c.doc("feedback"),
            reason,
            ranking,
            plan,
            actor="controller",
            constraints=constraints,
            candidate=ranking["candidate"] if action == "select" else None,
        )

    c.checkpoint("evaluate development evidence under section 26", decide)
    return c.run["phase"] == "FINALIZING"
