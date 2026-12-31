"""Trusted configuration and nonbillable readiness checks for a single participant."""

import os
import re
from dataclasses import dataclass
from decimal import Decimal

from . import budgets, phase1, release, workspace_inference
from .adapters import agents, fireworks_auth, inference, participant


@dataclass(frozen=True)
class Authorization:
    model: str
    input_rate: str
    output_rate: str
    cap_usd: float

    @classmethod
    def configured(cls):
        model = inference.validate_model(agents.model_for_role("participant"))
        rates = [
            os.getenv(f"DESIGN_LOOP_{kind}_USD_PER_MILLION", "")
            for kind in ("INPUT", "OUTPUT")
        ]
        for rate in rates:
            if (
                not re.fullmatch(r"[0-9]{1,13}(?:\.[0-9]{1,18})?", rate)
                or Decimal(rate) <= 0
            ):
                raise ValueError(
                    "configure positive USD input and output prices per million tokens"
                )
            budgets.usd_to_microdollars(rate)
        raw = os.getenv("DESIGN_LOOP_CAP_USD", "")
        if not re.fullmatch(r"[0-9]{1,13}(?:\.[0-9]{1,6})?", raw) or Decimal(raw) <= 0:
            raise ValueError(
                "set a positive session cap in USD with at most six decimal places"
            )
        cap = float(raw)
        if (
            Decimal(str(cap)) != Decimal(raw)
            or budgets.usd_to_microdollars(cap) != Decimal(raw) * 1_000_000
        ):
            raise ValueError("session cap cannot be represented exactly")
        return cls(model, *rates, cap)

    def confirm(self, token, max_output):
        context = fireworks_auth.verify_model(
            token, self.model, self.input_rate, self.output_rate
        )
        worst = budgets.estimate_model_cost(
            context, max_output, self.input_rate, self.output_rate
        )
        if worst > budgets.usd_to_microdollars(self.cap_usd):
            raise budgets.BudgetExhausted(
                "cap cannot cover one full-context reservation"
            )
        return participant.ModelSettings(
            self.model, context, self.input_rate, self.output_rate
        ), worst


def doctor(proof=None):
    """Probe the editor, isolation and authorized catalog. Never invoke a model."""
    from .config import Limits

    checks, code = phase1.doctor()
    blockers = []
    if code:
        if not checks["sandbox"]["available"]:
            blockers.append(checks["sandbox"]["reason"])
        if "error" in checks["canvas"]:
            blockers.append(checks["canvas"]["error"])
        if not blockers:
            blockers.append("workspace capability check failed")
    checks["provider"] = "Fireworks"
    checks["trusted_ref"] = fireworks_auth.REF
    checks["model_called"] = False
    checks["catalog_verified"] = False
    checks["participant_prompt"] = agents.revisions(version=3)["participant"]
    if proof is not None:
        if proof.run["workflow_version"] != 3 or not proof.read(
            "inference_dispatch", proof.iid
        ):
            blockers.append("proof run requires a Truecanvas participant dispatch")
        else:
            release.verify(proof)
            result = workspace_inference.audit(proof)
            checks["participant_proof"] = result
            if (
                not result["counted"]
                or result["provider"] != "Fireworks"
                or result["reserved_microdollars"]
            ):
                blockers.append(
                    "participant proof lacks a counted Fireworks attempt with settled charges"
                )
    try:
        auth = Authorization.configured()
        checks["model"] = auth.model
        checks["cap_microdollars"] = budgets.usd_to_microdollars(auth.cap_usd)
        if (
            proof is not None
            and checks.get("participant_proof", {}).get("model") != auth.model
        ):
            blockers.append("configured participant model differs from proof run")
        # Never read API keys or fall back to a hosted connector.
        token = fireworks_auth.authenticate()
        _, worst = auth.confirm(token, Limits().max_output_tokens_per_call)
        checks["worst_case_microdollars_per_call"] = worst
        checks["catalog_verified"] = True
    except (ValueError, fireworks_auth.AuthError, budgets.BudgetExhausted) as exc:
        blockers.append(str(exc))
    return {
        "mode": "live",
        "scope": "single supervised participant preflight",
        "ready": not blockers,
        "checks": checks,
        "blockers": blockers,
    }, 5 if blockers else 0
