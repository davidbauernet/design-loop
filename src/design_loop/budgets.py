"""Exact monetary accounting and independent limits for dispatch."""

import random
import sqlite3
from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal, InvalidOperation

from .storage import ConflictError, Ledger, StorageError, new_id


class BudgetExhausted(StorageError):
    """The next operation would exceed its configured limit."""


class RatesUnavailable(StorageError):
    """A capped operation lacks a known worst-case estimate."""


def usd_to_microdollars(value: str | float | Decimal) -> int:
    """Round a nonnegative USD estimate upward to whole microdollars."""
    try:
        amount = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("invalid USD amount") from exc
    if not amount.is_finite() or amount < 0:
        raise ValueError("USD amount must be nonnegative and finite")
    return int((amount * 1_000_000).to_integral_value(rounding=ROUND_CEILING))


def estimate_model_cost(
    input_tokens: int,
    max_output_tokens: int,
    input_usd_per_million: str | float | Decimal | None,
    output_usd_per_million: str | float | Decimal | None,
) -> int | None:
    """Price bounded usage using explicit provider rates."""
    _check_amount(input_tokens)
    _check_amount(max_output_tokens)
    if input_usd_per_million is None or output_usd_per_million is None:
        return None
    input_rate = usd_to_microdollars(input_usd_per_million)
    output_rate = usd_to_microdollars(output_usd_per_million)
    return (
        input_tokens * input_rate + max_output_tokens * output_rate + 999_999
    ) // 1_000_000


def _check_amount(amount: int) -> None:
    if type(amount) is not int or amount < 0 or amount > 2**63 - 1:
        raise ValueError("budget values must be nonnegative signed 64-bit integers")


def _check_transaction(conn: sqlite3.Connection) -> None:
    if not conn.in_transaction:
        raise RuntimeError("budget operations require a ledger transaction")


def reserve_cost(
    conn: sqlite3.Connection,
    run_id: str,
    job_id: str,
    estimate: int | None,
    cap: int | None,
    *,
    charge_id: str | None = None,
    provider_ref: str | None = None,
) -> str:
    """Reserve worst-case cost for one external call before dispatch."""
    _check_transaction(conn)
    if cap is not None:
        _check_amount(cap)
        if estimate is None:
            raise RatesUnavailable("cost cap requires a known worst-case estimate")
    if estimate is not None:
        _check_amount(estimate)
    if (
        conn.execute(
            "SELECT 1 FROM jobs WHERE id=? AND run=?", (job_id, run_id)
        ).fetchone()
        is None
    ):
        raise ValueError("budget job does not belong to the run")
    reservation = estimate if estimate is not None else 0
    if charge_id is not None or provider_ref is not None:
        stored = conn.execute(
            "SELECT * FROM charges WHERE id=? OR provider_ref=?",
            (charge_id, provider_ref),
        ).fetchall()
        if stored:
            if len(stored) == 1:
                charge = stored[0]
                if (
                    charge_id in (None, charge["id"])
                    and charge["job"] == job_id
                    and charge["reserved"] == reservation
                    and provider_ref in (None, charge["provider_ref"])
                ):
                    return charge["id"]
            raise ConflictError(
                "charge identity already belongs to a different reservation"
            )
    spent, reserved = Ledger.reconcile_charges(conn, run_id)
    if cap is not None and spent + reserved + reservation > cap:
        raise BudgetExhausted("cost cap would be exceeded")
    charge_id = charge_id or new_id()
    conn.execute(
        "INSERT INTO charges(id,job,provider_ref,reserved,status) VALUES (?,?,?,?,'reserved')",
        (charge_id, job_id, provider_ref, reservation),
    )
    Ledger.reconcile_charges(conn, run_id)
    return charge_id


def _charge(conn: sqlite3.Connection, charge_id: str) -> sqlite3.Row:
    _check_transaction(conn)
    row = conn.execute(
        "SELECT c.*,j.run AS run_id FROM charges c JOIN jobs j ON j.id=c.job WHERE c.id=?",
        (charge_id,),
    ).fetchone()
    if row is None:
        raise ValueError("unknown provider charge")
    return row


def settle_cost(
    conn: sqlite3.Connection,
    charge_id: str,
    actual: int,
    *,
    provider_ref: str | None = None,
) -> None:
    """Persist billed usage and release the corresponding reservation."""
    _check_amount(actual)
    charge = _charge(conn, charge_id)
    existing_ref = charge["provider_ref"]
    if provider_ref is not None and existing_ref not in (None, provider_ref):
        raise ConflictError("provider reference conflicts with the reserved charge")
    if charge["status"] == "settled":
        if charge["actual"] == actual and provider_ref in (None, existing_ref):
            return
        raise ConflictError("settled charge already has different usage evidence")
    if charge["status"] == "released":
        raise ConflictError("released charge cannot be settled")
    try:
        conn.execute(
            "UPDATE charges SET status='settled',actual=?,provider_ref=? WHERE id=?",
            (actual, provider_ref or existing_ref, charge_id),
        )
    except sqlite3.IntegrityError as exc:
        raise ConflictError(
            "provider charge is already recorded under another reservation"
        ) from exc
    Ledger.reconcile_charges(conn, charge["run_id"])


def mark_cost_unknown(conn: sqlite3.Connection, charge_id: str) -> None:
    charge = _charge(conn, charge_id)
    if charge["status"] not in {"reserved", "unknown"}:
        raise ConflictError("only open charges can become unknown")
    conn.execute("UPDATE charges SET status='unknown' WHERE id=?", (charge_id,))
    Ledger.reconcile_charges(conn, charge["run_id"])


def release_cost(
    conn: sqlite3.Connection, charge_id: str, *, verified_absent: bool = False
) -> None:
    """Release a reservation for a call that will not incur a bill."""
    charge = _charge(conn, charge_id)
    if charge["status"] == "unknown" and not verified_absent:
        raise ConflictError("uncertain charges remain reserved until resolved")
    if charge["status"] == "settled":
        raise ConflictError("settled charges cannot be released")
    conn.execute("UPDATE charges SET status='released' WHERE id=?", (charge_id,))
    Ledger.reconcile_charges(conn, charge["run_id"])


def enforce_limit(name: str, used: int, limit: int, *, additional: int = 1) -> None:
    for amount in (used, limit, additional):
        _check_amount(amount)
    if used + additional > limit:
        raise BudgetExhausted(f"{name} limit reached")


@dataclass
class SessionBudget:
    """Track actual browser interactions independently of calls and elapsed time."""

    action_limit: int
    seconds_limit: int
    actions: int = 0

    def check(self, elapsed_seconds: float) -> None:
        if elapsed_seconds < 0:
            raise ValueError("elapsed session time cannot be negative")
        if elapsed_seconds >= self.seconds_limit:
            raise BudgetExhausted("session time limit reached")

    def use_action(self, elapsed_seconds: float) -> None:
        self.check(elapsed_seconds)
        enforce_limit("session action", self.actions, self.action_limit)
        self.actions += 1


def transient_retry_delay(
    retry_number: int,
    *,
    retry_limit: int = 2,
    retry_after: float = 0,
    random_fraction: float | None = None,
) -> float:
    """Calculate retry delay, honoring a longer provider deadline."""
    if retry_number <= 0 or retry_after < 0:
        raise ValueError(
            "retry number must be positive and provider delay must be nonnegative"
        )
    enforce_limit("transient retry", retry_number, retry_limit, additional=0)
    variation = random.random() if random_fraction is None else random_fraction
    if not 0 <= variation <= 1:
        raise ValueError("jitter fraction must be in [0, 1]")
    base_delay = 2 * (4 ** (retry_number - 1))
    return max(base_delay * (1 + 0.2 * variation), retry_after)
