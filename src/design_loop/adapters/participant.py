"""Drive one fresh model participant through the browser's public viewport protocol."""

import asyncio
import base64
import json
import os
import re
import selectors
import signal
import subprocess
import tempfile
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from hashlib import sha256
from pathlib import Path

from pydantic import ValidationError

from .. import budgets
from ..evaluation import FirstImpression, Interview
from ..models import ParticipantAction
from ..research import public_goal, public_profile
from ..storage import ConflictError, LeaseError, Ledger, json_data
from . import agents, build, inference

FORMAT_FEEDBACK = inference.FORMAT_FEEDBACK
VIEWPORT_FEEDBACK = inference.VIEWPORT_FEEDBACK
BROWSER_FEEDBACK = inference.BROWSER_FEEDBACK
MAX_PROTOCOL_BYTES = 4_000_000
PNG = b"\x89PNG\r\n\x1a\n"


class DispatchStopped(RuntimeError):
    pass


class _NotSent(DispatchStopped):
    """The request was stopped before transport dispatch."""


class CaptureError(RuntimeError):
    pass


def _retry_after(value):
    if re.fullmatch(r"\d+(\.\d+)?", value):
        return float(value)
    if value:
        try:
            return max(
                0, (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds()
            )
        except (TypeError, ValueError, OverflowError):
            pass
    return 0


class BrowserSession:
    """A dedicated JSONL process, with deadlines at the I/O boundary."""

    def __init__(self, check):
        self.check = check
        self.pending = b""

    def __enter__(self):
        self.scratch = tempfile.TemporaryDirectory(prefix="dl-browser-")
        env = build.clean_env()
        env.setdefault(
            "PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache/ms-playwright")
        )
        env.update({"HOME": self.scratch.name, "TMPDIR": self.scratch.name})
        try:
            self.process = subprocess.Popen(
                ["node", "worker.mjs"],
                cwd=build.BROWSER,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except BaseException:
            self.scratch.cleanup()
            raise
        return self

    def __exit__(self, *exc):
        self.process.stdin.close()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            self.process.wait(timeout=5)
        finally:
            self.process.stdout.close()
            self.scratch.cleanup()

    def request(self, command, **kwargs):
        self.check()
        self.process.stdin.write(
            json.dumps({"command": command, **kwargs}).encode() + b"\n"
        )
        self.process.stdin.flush()
        with selectors.DefaultSelector() as selector:
            selector.register(self.process.stdout, selectors.EVENT_READ)
            while b"\n" not in self.pending:
                self.check()
                if not selector.select(0.25):
                    continue
                chunk = os.read(self.process.stdout.fileno(), 65536)
                if not chunk or len(self.pending) + len(chunk) > MAX_PROTOCOL_BYTES:
                    raise CaptureError("browser transport ended or exceeded its limit")
                self.pending += chunk
        line, self.pending = self.pending.split(b"\n", 1)
        response = json.loads(line)
        if not isinstance(response, dict):
            raise CaptureError("browser returned an invalid response")
        if (
            "error" in response
            and "outcome" not in response
            and "screenshot" not in response
        ):
            raise CaptureError("browser operation failed")
        return response


@dataclass(frozen=True)
class ModelSettings:
    model: str
    max_input: int
    input_rate: str
    output_rate: str


class Calls:
    """Fence and account for each model call independently of the browser receipt."""

    def __init__(
        self,
        ledger,
        run,
        job,
        limits,
        phase,
        token,
        project,
        deadline,
        *,
        provider: inference.InferenceProvider | None = None,
        settings: ModelSettings | None = None,
        panel_ref: str | None = None,
        cap_microdollars: int | None = None,
    ):
        self.provider = provider if provider is not None else inference.SDK()
        self.ledger = ledger
        self.run = run
        self.job = job
        self.limits = limits
        self.phase = phase
        self.token = token
        self.project = project
        self.deadline = deadline
        self.require_receipt_id = settings is not None
        self.panel_ref = panel_ref
        if settings is not None:
            self.model = settings.model
            self.input_rate = settings.input_rate
            self.output_rate = settings.output_rate
            self.max_input = settings.max_input
        else:
            self.model = os.environ.get("DESIGN_LOOP_MODEL")
            self.input_rate = os.environ.get("DESIGN_LOOP_INPUT_USD_PER_MILLION")
            self.output_rate = os.environ.get("DESIGN_LOOP_OUTPUT_USD_PER_MILLION")
            context = os.environ.get("DESIGN_LOOP_MODEL_MAX_INPUT_TOKENS")
            self.max_input = int(context) if context else None
        self.cap = (
            budgets.usd_to_microdollars(limits.cost_limit_usd)
            if limits.cost_limit_usd is not None
            else None
        )
        if panel_ref:
            if settings is None or not cap_microdollars:
                raise ValueError("expected a bounded panel authorization")
            self.cap = min(self.cap, cap_microdollars) if self.cap else cap_microdollars
        if not self.model:
            raise ValueError("configure the participant model before dispatch")
        if self.max_input is not None and self.max_input <= 0:
            raise ValueError("model input ceiling must be positive")
        if self.cap is not None and (
            self.max_input is None
            or self.input_rate is None
            or self.output_rate is None
        ):
            raise budgets.RatesUnavailable(
                "capped calls require model input ceiling and rates"
            )

    def _check_owner(self):
        """A valid worker can settle an existing receipt even when new work is paused."""
        self.ledger._check_lease(self.project, self.token)
        job = self.ledger._job(self.ledger.conn, self.run, self.job)
        if not self.ledger._owns_job(job, "participant", 1):
            raise LeaseError("participant charge requires the active job fence")
        return job

    def _check_inflight(self):
        job = self._check_owner()
        if time.monotonic() >= self.deadline:
            raise TimeoutError("participant session deadline elapsed")
        return job

    def check(self):
        job = self._check_inflight()
        run = self.ledger.get_run(self.run)
        if run["status"] != "RUNNING" or run["phase"] != self.phase:
            raise DispatchStopped("participant dispatch stopped by run state")
        if self.ledger.conn.execute(
            "SELECT 1 FROM control_requests WHERE run=? AND applied IS NULL",
            (self.run,),
        ).fetchone():
            raise DispatchStopped("participant dispatch stopped by an operator request")
        return job

    async def _invoke(self, view, output_type):
        def before_send():
            try:
                self.check()
            except (DispatchStopped, LeaseError, TimeoutError) as exc:
                raise _NotSent("participant dispatch stopped before sending") from exc

        awaiting_transport = isinstance(self.provider, inference.Fireworks)

        def dispatch_http():
            nonlocal awaiting_transport
            before_send()
            awaiting_transport = False

        async def send():
            # Check after reservation and again at the real HTTP boundary.
            before_send()
            kwargs = {"before_send": dispatch_http} if awaiting_transport else {}
            return await self.provider.invoke(
                view,
                output_type,
                self.limits.max_output_tokens_per_call,
                model=self.model,
                **kwargs,
            )

        task = asyncio.create_task(send())
        try:
            while not task.done():
                await asyncio.wait((task,), timeout=0.25)
                if not task.done():
                    # Drain an issued panel request through response cleanup.
                    # Stops prohibit further work but cannot discard usage.
                    if awaiting_transport:
                        before_send()
                    elif self.panel_ref:
                        self._check_inflight()
                    else:
                        self.check()
            return task.result()
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    def call(self, view, output_type):
        # Validate the projection before creating any provider charge.
        view = inference.validate_request(
            view, output_type, self.limits.max_output_tokens_per_call
        )
        text, image = agents.public_input(view)[0]["content"]
        if self.panel_ref:
            png = base64.b64decode(image["image_url"].split(",", 1)[1], validate=True)
            packet = {
                "text": json.loads(text["text"]),
                "viewport_sha256": sha256(png).hexdigest(),
            }
        estimate = (
            budgets.estimate_model_cost(
                self.max_input,
                self.limits.max_output_tokens_per_call,
                self.input_rate,
                self.output_rate,
            )
            if self.max_input is not None
            else None
        )
        for retry in range(self.limits.transient_retries + 1):
            with self.ledger.transaction() as db:
                job = self.check()
                charge = budgets.reserve_cost(
                    db, self.run, self.job, estimate, self.cap
                )
                if self.panel_ref:
                    self.ledger.append_document(
                        db,
                        self.run,
                        "model_dispatch",
                        charge,
                        "controller",
                        {
                            "panel_ref": self.panel_ref,
                            "job": self.job,
                            "stage": view.stage,
                            "retry": retry,
                            "packet_digest": sha256(
                                json_data(packet).encode()
                            ).hexdigest(),
                        },
                        iteration_id=job["iteration"],
                    )
            invalid = None
            try:
                result = asyncio.run(self._invoke(view, output_type))
            except _NotSent:
                with self.ledger.transaction() as db:
                    budgets.release_cost(db, charge, verified_absent=True)
                    if self.panel_ref:
                        self.ledger.append_document(
                            db,
                            self.run,
                            "model_unsent",
                            charge,
                            "controller",
                            {"job": self.job},
                            iteration_id=job["iteration"],
                        )
                raise
            except inference.InvalidOutput as error:
                # A model can violate the action schema and still consume tokens.
                result = error.usage
                invalid = error
            except BaseException as error:
                failure = error if isinstance(error, inference.InferenceError) else None
                delay = None
                if (
                    failure
                    and failure.transient
                    and (
                        not self.panel_ref
                        or (failure.rejected and failure.status_code == 429)
                    )
                    and retry < self.limits.transient_retries
                ):
                    delay = budgets.transient_retry_delay(
                        retry + 1,
                        retry_limit=self.limits.transient_retries,
                        retry_after=_retry_after(failure.retry_after or ""),
                    )
                    if self.panel_ref and delay >= self.deadline - time.monotonic():
                        delay = None
                with self.ledger.transaction() as db:
                    if (
                        failure
                        and failure.rejected
                        and (not self.panel_ref or failure.status_code == 429)
                    ):
                        budgets.release_cost(db, charge)
                        if self.panel_ref:
                            self.ledger.append_document(
                                db,
                                self.run,
                                "model_rejection",
                                charge,
                                "controller",
                                {"job": self.job, "status": failure.status_code},
                                iteration_id=job["iteration"],
                            )
                    else:
                        budgets.mark_cost_unknown(db, charge)
                    if delay is not None:
                        self.ledger.append_document(
                            db,
                            self.run,
                            "model_retry",
                            charge,
                            "controller",
                            {
                                "job": self.job,
                                "step": view.stage,
                                "attempt": retry + 1,
                                "deadline": self.ledger.now(offset_seconds=delay),
                                "provider_status": failure.status_code,
                            },
                            iteration_id=job["iteration"],
                        )
                if delay is None:
                    if self.panel_ref and isinstance(error, Exception):
                        # A protocol exception with no verifiable usage must
                        # never turn into an automatic paid repair request.
                        raise inference.InferenceError(
                            "unverified panel response"
                        ) from None
                    raise
                until = time.monotonic() + delay
                while time.monotonic() < until:
                    self.check()
                    time.sleep(min(0.25, max(0, until - time.monotonic())))
                continue
            try:
                self._record_usage(job, charge, view, result)
            except (
                ValueError,
                ConflictError,
                DispatchStopped,
                TimeoutError,
                OverflowError,
            ):
                # Never release an outstanding charge on a duplicated receipt.
                with self.ledger.transaction() as db:
                    budgets.mark_cost_unknown(db, charge)
                raise inference.InferenceError(
                    "unverified participant usage receipt"
                ) from None
            if (
                self.max_input is not None and result.input_tokens > self.max_input
            ) or (result.output_tokens > self.limits.max_output_tokens_per_call):
                raise budgets.BudgetExhausted(
                    "provider exceeded the recorded usage bound"
                )
            self.check()
            if invalid is not None:
                raise invalid
            return result.output
        raise RuntimeError("participant dispatch exhausted")

    def _record_usage(self, job, charge, view, result):
        if (
            not isinstance(result, (agents.ModelCall, inference.Usage))
            or result.model != self.model
            or self.require_receipt_id
            and (
                not isinstance(result.response_id, str)
                or not result.response_id.strip()
            )
            or any(
                type(n) is not int or n <= 0
                for n in (result.input_tokens, result.output_tokens)
            )
        ):
            raise ValueError("unbound provider usage")
        actual = budgets.estimate_model_cost(
            result.input_tokens,
            result.output_tokens,
            self.input_rate,
            self.output_rate,
        )
        with self.ledger.transaction() as db:
            if self.panel_ref:
                self._check_owner()
            self.ledger.append_document(
                db,
                self.run,
                "model_usage",
                charge,
                "controller",
                {
                    "job": self.job,
                    "role": "participant",
                    "stage": view.stage,
                    "model": result.model,
                    "input_tokens": result.input_tokens,
                    "output_tokens": result.output_tokens,
                    "response_id": result.response_id,
                    "actual_microdollars": actual,
                },
                iteration_id=job["iteration"],
            )
            if actual is not None:
                budgets.settle_cost(db, charge, actual, provider_ref=result.response_id)
            else:
                budgets.mark_cost_unknown(db, charge)


def _viewport(directory, frame, width, height):
    screenshot = frame.get("screenshot")
    if (
        not isinstance(screenshot, str)
        or not re.fullmatch(r"[A-Za-z0-9_-]+\.png", screenshot)
        or frame.get("width") != width
        or frame.get("height") != height
        or not frame.get("viewport_token")
    ):
        raise CaptureError("invalid browser viewport")
    path = directory / screenshot
    if path.is_symlink():
        raise CaptureError("browser viewport must be a local file")
    with path.open("rb") as stream:
        raw = stream.read(agents.MAX_IMAGE_BYTES * 3 // 4 - 32 + 1)
    if (
        not raw.startswith(PNG)
        or raw[12:16] != b"IHDR"
        or int.from_bytes(raw[16:20], "big") != width
        or int.from_bytes(raw[20:24], "big") != height
        or len(raw) >= agents.MAX_IMAGE_BYTES * 3 // 4 - 32 + 1
    ):
        raise CaptureError("browser viewport must be a bounded PNG")
    return "data:image/png;base64," + base64.b64encode(raw).decode()


def run_session(
    browser, call, directory, assignment, options, dimensions, *, opened=None
):
    """Keep fixture checks, tokens and binding on this side of the model boundary."""
    profile = json.dumps(public_profile(assignment), ensure_ascii=False)
    width, height = dimensions
    public = {"profile": profile, "device": assignment.device, "viewport": dimensions}
    frame = opened if opened is not None else browser.request("open", **options)
    session = frame["session"]
    impression = call(
        agents.View(
            **public,
            stage="impression",
            image=_viewport(directory, frame, width, height),
        ),
        FirstImpression,
    )
    disclosed = browser.request(
        "impression", session=session, first_impression=impression.model_dump()
    )
    goal = public_goal(assignment)
    if disclosed != {"goal": goal["goal"]}:
        raise CaptureError("browser goal differs from the locked public goal")

    history = []
    feedback = None
    repairs = 0
    while not frame.get("outcome"):
        view = agents.View(
            **public,
            **goal,
            stage="action",
            history=history[-10:],
            action_feedback=feedback,
            image=_viewport(directory, frame, width, height),
        )
        try:
            action = call(view, ParticipantAction)
        except (ValidationError, inference.ProtocolError) as error:
            repairs += 1
            if repairs >= 2:
                raise CaptureError(
                    "participant returned invalid structured actions"
                ) from error
            feedback = FORMAT_FEEDBACK
            continue
        try:
            action.check_viewport(width, height)
        except ValueError as error:
            repairs += 1
            if repairs >= 2:
                raise CaptureError(
                    "participant exceeded the action protocol repair limit"
                ) from error
            feedback = VIEWPORT_FEEDBACK
            continue
        request = action.model_dump()
        delivered = browser.request(
            "act",
            session=session,
            action=request | {"viewport_token": frame["viewport_token"]},
        )
        if "screenshot" in delivered:
            frame = delivered
        else:
            frame = frame | delivered
        if "error" in delivered:
            feedback = BROWSER_FEEDBACK
            continue
        feedback = None
        if delivered.get("executed") is False:
            continue
        history.append(
            {
                "action": action.action,
                "observation": action.observation[:300],
                "expectation": action.expectation[:300],
            }
        )
    interview = None
    if frame["outcome"] in {"verified", "failed", "abandoned", "limit"}:
        interview = call(
            agents.View(
                **public,
                **goal,
                stage="interview",
                history=history[-10:],
                image=_viewport(directory, frame, width, height),
            ),
            Interview,
        ).model_dump()
    return browser.request("finish", session=session, interview=interview)


def observe(c, directory, dist, edition, assignment, fixture, binding, *, job_id):
    limits = c.config.limits
    device = c.config.devices[assignment.device]
    directory.mkdir(parents=True, exist_ok=True)
    with Ledger(c.ledger.root) as ledger:
        calls = Calls(
            ledger,
            c.rid,
            job_id,
            limits,
            ledger.get_run(c.rid)["phase"],
            c.token,
            c.pid,
            time.monotonic() + limits.session_minutes * 60,
        )
        options = {
            "output_dir": str(directory.resolve()),
            "build_dir": str(dist.resolve()),
            "version": edition,
            "device": assignment.device,
            "profile_id": assignment.id,
            "fixture_file": str(Path(fixture).resolve()),
            "start_path": assignment.scenario.start_path,
            "goal": assignment.scenario.goal,
            "action_limit": limits.actions_per_task,
            "time_limit_ms": limits.session_minutes * 60000,
            "video": c.config.browser.record_video,
            "trace": c.config.browser.trace,
            "binding": binding,
        }
        from agents.exceptions import AgentsException
        from openai import OpenAIError

        try:
            with BrowserSession(calls.check) as browser:
                return run_session(
                    browser,
                    calls.call,
                    directory,
                    assignment,
                    options,
                    (device.width, device.height),
                )
        except (AgentsException, OpenAIError, ValidationError) as error:
            raise CaptureError(
                "participant did not return usable structured output"
            ) from error
