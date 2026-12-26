"""Single-board position proposals for the disposable Phase 1 controller.

The controller owns the lease and the parser. The editor supplies only TSX bytes.
No actor, command, input path or target revision is taken from the edited file.
"""

from dataclasses import dataclass
from hashlib import sha256

from .adapters.build import TEMPLATE
from .canvas import (
    CanvasManifest,
    manifest_digest,
    reconcile_canvas,
    render_input_digest,
)
from .storage import ConflictError, LeaseError, Ledger, new_id, stable_op_key


@dataclass(frozen=True)
class CanvasLease:
    run: str
    iteration: str
    job: str
    attempt: int
    revision: int
    base: str


def _writable(conn, run, iteration):
    active = conn.execute(
        "SELECT 1 FROM iterations WHERE id=? AND run=? AND state IN ('reserved','working')",
        (iteration, run["id"]),
    ).fetchone()
    pending = conn.execute(
        "SELECT 1 FROM control_requests WHERE run=? AND applied IS NULL", (run["id"],)
    ).fetchone()
    if (
        not active
        or run["phase"] != "INITIALIZED"
        or pending
        or run["mode"] == "research_only"
        or run["status"] != "RUNNING"
    ):
        raise ConflictError("inactive or read-only canvas job")


def issue(
    ledger: Ledger, token: str, run: str, iteration: str, manifest: CanvasManifest
):
    """Reserve one layout job on a fresh proof iteration."""

    def apply(conn, row):
        _writable(conn, row, iteration)
        if ledger.latest_document(run, "canvas", iteration):
            raise ConflictError("canvas already initialized")
        base = ledger.append_document(
            conn,
            run,
            "canvas",
            iteration,
            "controller",
            manifest,
            iteration_id=iteration,
        )
        job = ledger.queue_job(
            conn, run, "canvas.arrange", "designer", base, iteration_id=iteration
        )
        claim = ledger.claim_job(conn, run, job, "designer")
        return {"job": job, "attempt": claim["attempt"], "base": base}

    receipt = ledger.mutate(
        request_id=new_id(),
        run_id=run,
        token=token,
        expected_revision=ledger.get_run(run)["revision"],
        inputs={"iteration": iteration, "manifest": manifest_digest(manifest)},
        actor="controller",
        reason="lease layout proposal",
        apply=apply,
    )
    return CanvasLease(
        run,
        iteration,
        **{key: receipt[key] for key in ("job", "attempt", "revision", "base")},
    )


def submit(
    ledger: Ledger, token: str, lease: CanvasLease, source: str, request_id: str
):
    """Validate outside the write transaction, then atomically accept just positions."""
    doc = ledger.conn.execute(
        "SELECT body FROM documents WHERE id=? AND run=? AND iteration=? AND kind='canvas'",
        (lease.base, lease.run, lease.iteration),
    ).fetchone()
    if not doc:
        raise ConflictError("unknown canvas base")
    original = CanvasManifest.model_validate_json(doc["body"])
    digest = manifest_digest(original)
    candidate = reconcile_canvas(
        original,
        expected_digest=digest,
        edited_source=source,
        parser=TEMPLATE / "canvas-adapter.mjs",
    )
    if render_input_digest(original) != render_input_digest(candidate):
        raise ConflictError("layout proposal changed render inputs")

    def apply(conn, row):
        _writable(conn, row, lease.iteration)
        current = ledger.latest_document(lease.run, "canvas", lease.iteration)
        job = conn.execute(
            "SELECT 1 FROM jobs WHERE id=? AND run=? AND iteration=? AND input_doc=? "
            "AND owner='designer' AND op_key=?",
            (
                lease.job,
                lease.run,
                lease.iteration,
                lease.base,
                stable_op_key(
                    lease.run, lease.iteration, "canvas.arrange", "", lease.revision
                ),
            ),
        ).fetchone()
        if not job or not current or current["id"] != lease.base:
            raise ConflictError("canvas base or job changed")
        output = ledger.append_document(
            conn,
            lease.run,
            "canvas",
            lease.iteration,
            "designer",
            candidate,
            iteration_id=lease.iteration,
        )
        result = {"manifest": manifest_digest(candidate), "document": output}
        if not ledger.finish_job(
            conn,
            lease.run,
            lease.job,
            "designer",
            lease.attempt,
            output_doc=output,
            receipt=result,
        ):
            raise LeaseError("canvas lease expired or superseded")
        return result

    return ledger.mutate(
        request_id=request_id,
        run_id=lease.run,
        expected_revision=lease.revision,
        token=token,
        actor="designer",
        reason="accept canvas positions",
        apply=apply,
        inputs={
            "job": lease.job,
            "attempt": lease.attempt,
            "base": lease.base,
            "source": sha256(source.encode()).hexdigest(),
        },
    )
