"""Pin evidence at production, then verify the expected set independently at release."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import evaluation
from .adapters import build, paper
from .storage import IntegrityError


class Evidence:
    def register_files(self, iid, folder, sums):
        folder = Path(folder)
        for relative, sha in sums.items():
            path = (folder / relative).relative_to(self.root).as_posix()
            if not path.startswith(f"runs/{self.rid}/{iid}/"):
                raise IntegrityError("artifact belongs to another iteration")
            kind = (
                "recording"
                if ("sessions/" in path or "/qa/" in path)
                and path.endswith((".webm", ".zip", ".png"))
                else "evidence"
            )
            self.ledger.artifacts.register(
                self.db, self.rid, kind, path, iteration_id=iid, digest=sha
            )

    def seal(self, folder, iid):
        self.register_files(iid, folder, build.checksums(folder))

    def expected(self, iid):
        prefix = f"runs/{self.rid}/{iid}/"
        return {
            r["path"][len(prefix) :]: r["digest"]
            for r in self.db.execute(
                "SELECT path,digest FROM artifacts WHERE run=? AND iteration=?",
                (self.rid, iid),
            )
            if r["path"].startswith(prefix)
        }

    def verify_release(self, it):
        """Do not adopt missing or modified proof when taking the final inventory."""
        iid = it["id"]
        self.ledger.artifacts.verify(run_id=self.rid)
        root = self.base / iid
        active = self.candidate_folder(it)
        prefix = active.relative_to(root)
        expected = self.expected(iid)
        required = [
            "design/snapshot.json",
            str(prefix / "specs/interactions.json"),
            str(prefix / "builds/candidate.json"),
            str(prefix / "reports/report.json"),
            str(prefix / "reports/report.html"),
        ]
        if self.read("qa", iid):
            required.append(str(prefix / "qa/result.json"))
        if not all(k in expected for k in required):
            raise IntegrityError(
                "missing mandatory release evidence or unsealed legacy checkpoint"
            )
        design = self.read("design", iid)
        if self.offline:
            paper.readback(self.root, design)
        if json.loads((root / "design/snapshot.json").read_text()) != design:
            raise IntegrityError("design snapshot differs from its approved revision")
        info = self.read("build", iid)
        if it["git_commit"] != info["commit"]:
            raise IntegrityError("prototype commit mismatch")
        build.verify_candidate(
            active / "builds",
            info,
            design=design,
            interaction_spec=self.read("spec", iid)["interactions"],
            repo=self.root / "prototype",
        )
        report = self.read("report", iid)
        if report != json.loads((active / "reports/report.json").read_text()):
            raise IntegrityError("report differs from the stored study")
        if report["build_ref"] != info["commit"]:
            raise IntegrityError("report belongs to a different build")
        qa = self.read("qa", iid)
        if not qa or not qa.get("evidence"):
            raise IntegrityError("no sealed QA receipt")
        for name, sha in qa["evidence"].items():
            if expected.get(str(prefix / "qa" / name)) != sha:
                raise IntegrityError("QA evidence was never sealed")
        self.verify_study(it, report, prefix, expected)
        validation = self.read("validation", iid)
        if validation:
            if validation != json.loads(
                (active / "validation/reports/report.json").read_text()
            ):
                raise IntegrityError("validation report differs from the stored study")
            self.verify_study(
                it, validation, prefix / "validation", expected, holdout=True
            )
        return expected

    def verify_study(self, it, raw, prefix, expected, *, holdout=False):
        report = evaluation.RoundReport.model_validate(raw)
        panel = self.panel(it, holdout)
        if (
            report.assignments != panel
            or report.build_ref != it["git_commit"]
            or (report.kind == "validation") != holdout
        ):
            raise IntegrityError("report is not bound to the locked panel and build")
        scores = evaluation.score_round(
            panel,
            report.attempts,
            self.study,
            self.config,
            report.accessibility,
            holdout=holdout,
        )
        if scores != report.scores:
            raise IntegrityError("study scores do not reproduce")
        attempts = self.db.execute(
            """SELECT s.id,s.assignment,s.attempt,d.body FROM sessions s
            JOIN assignments a ON a.id=s.assignment JOIN documents d ON s.result=d.id
            WHERE a.iteration=? AND a.build=? AND (a.cohort='holdout')=? AND s.counted=1""",
            (it["id"], it["git_commit"], holdout),
        ).fetchall()
        observed = {
            (a.session_id, a.result.assignment, a.attempt)
            for a in report.attempts
            if a.counted
        }
        if observed != {(s["id"], s["assignment"], s["attempt"]) for s in attempts}:
            raise IntegrityError("counted attempts differ from the stored study")
        for row in attempts:
            folder = (
                prefix / "sessions" / row["assignment"] / f"attempt-{row['attempt']}"
            )
            sealed = json.loads(row["body"])["evidence"]
            if "result.json" not in sealed or any(
                expected.get(str(folder / name)) != sha for name, sha in sealed.items()
            ):
                raise IntegrityError("counted session lacks sealed evidence")

    def audit_run(self):
        verified = self.ledger.artifacts.verify(run_id=self.rid)
        iterations = []
        for it in self.db.execute(
            "SELECT * FROM iterations WHERE run=? ORDER BY number", (self.rid,)
        ):
            if self.read("report", it["id"]):
                self.verify_release(it)
                iterations.append(it["id"])
        expired = self.db.execute(
            "SELECT count(*) FROM artifacts a JOIN artifact_expirations e ON e.artifact=a.id WHERE a.run=?",
            (self.rid,),
        ).fetchone()[0]
        return {
            "run_id": self.rid,
            "verified_files": len(verified),
            "expired_files": expired,
            "recomputed_iterations": iterations,
        }

    def close_recordings(self):
        expiry = (
            datetime.now(UTC)
            + timedelta(days=self.config.limits.recording_retention_days)
        ).isoformat(timespec="microseconds")
        self.db.execute(
            "UPDATE artifacts SET expires=? WHERE run=? AND kind='recording' AND expires IS NULL",
            (expiry, self.rid),
        )
