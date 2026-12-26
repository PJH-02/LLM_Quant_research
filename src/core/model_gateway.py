"""Subscription-CLI model gateway: routing, schema repair, quota breaker, transcripts."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from pydantic import ValidationError

from core.budget import BudgetManager
from core.cli_adapters import (
    CliInvocationResult,
    CliRunner,
    detect_quota_exhaustion,
    extract_json_text,
    sha256_hex,
)
from core.clock import utc_iso
from core.contracts import (
    CliProvider,
    JobStatus,
    LedgerProtocol,
    SiloId,
    canonical_json_hash,
)
from core.exceptions import CliQuotaExhaustedError
from core.schemas import BudgetDelta, BudgetRequest, JobResult, LedgerEvent, PromptJob

__all__ = ["DEADLINE_EXPIRED", "SCHEMA_REJECTED", "ModelGateway"]

# Prefix of the limitation reported when the last allowed answer still broke the contract.
SCHEMA_REJECTED = "schema repair exhausted"
# The same for a job whose time was used up by its earlier answers.
DEADLINE_EXPIRED = "job deadline expired"

_FAMILY = {
    CliProvider.AGY: "google",
    CliProvider.CLAUDE: "anthropic",
    CliProvider.CODEX: "openai",
}
_SPOOFABLE = ("job_id", "card_id", "model_manifest_id", "prompt_sha256")
_STDERR_TAIL = 500
_MAX_ERRORS = 20
_MAX_ERROR_CHARS = 600
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]")


def _error_text(error: Any) -> str:
    """One schema error as ``path: reason``; a long quoted value is cut, never the reason."""
    where = "/".join(str(part) for part in error.absolute_path) or "<root>"
    message = str(error.message)
    if len(message) > _MAX_ERROR_CHARS:
        half = _MAX_ERROR_CHARS // 2
        message = f"{message[:half]} [...] {message[-half:]}"
    return f"{where}: {message}"


@dataclass
class _Lease:
    """One budget reservation backing exactly one CLI invocation."""

    reservation_id: str | None
    provider: CliProvider | None
    reserved_wall: float | None = None
    used: bool = False
    wall: float = 0.0
    campaign: str | None = None  # whose limits the job counts against


@dataclass(frozen=True)
class _Route:
    provider: CliProvider
    model: str
    effort: str


def _parse_routes(entries: list[dict[str, Any]]) -> list[_Route]:
    return [
        _Route(CliProvider(entry["cli"]), str(entry["model"]), str(entry.get("effort", "medium")))
        for entry in entries
    ]


class ModelGateway:
    def __init__(
        self,
        routing_config: Path,
        runner: CliRunner,
        budget_mgr: Any,
        ledger: LedgerProtocol | None = None,
        *,
        transcript_dir: Path,
        silo: SiloId = SiloId.CR,
    ) -> None:
        config = yaml.safe_load(routing_config.read_text(encoding="utf-8"))
        if not isinstance(config, dict):
            raise TypeError("model routing config must be a mapping")
        allowed = {CliProvider(name) for name in config["allowed_clis"]}
        self._routes: dict[str, list[_Route]] = {}
        for role, spec in config["static_routing"].items():
            if "candidates" in spec:
                entries = list(spec["candidates"])
            else:
                entries = [spec["primary"], spec["fallback"]]
            routes = _parse_routes(entries)
            if any(route.provider not in allowed for route in routes):
                raise ValueError(f"role {role} routes to a CLI outside allowed_clis")
            self._routes[role] = routes
        self._max_repairs = int(config["retry_policy"]["max_schema_repairs"])
        breaker = config["circuit_breaker"]
        self._cooldown = timedelta(minutes=float(breaker["quota_cooldown_minutes"]))
        self._default_timeout = float(breaker["default_timeout_sec"])
        self._patterns = tuple(str(p) for p in config["quota_error_patterns"])
        self._runner = runner
        self._budget: BudgetManager = budget_mgr
        self._ledger = ledger
        self._transcript_dir = transcript_dir
        self._silo = silo

    @property
    def budget(self) -> BudgetManager:
        return self._budget

    # ------------------------------------------------------------------ routing
    def _eligible(self, task_role: str, exclude_family: str | None) -> list[_Route]:
        if task_role not in self._routes:
            raise ValueError(f"unknown task role {task_role!r}")
        return [
            route
            for route in self._routes[task_role]
            if _FAMILY[route.provider] != (exclude_family or "").lower()
            and self._budget.is_cli_available(route.provider)
        ]

    def select_route(
        self, task_role: str, *, exclude_family: str | None = None, attempt: int = 1
    ) -> tuple[CliProvider, str, str]:
        eligible = self._eligible(task_role, exclude_family)
        if not eligible:
            raise CliQuotaExhaustedError(
                "all", detail=f"no eligible CLI for role {task_role} (exclude={exclude_family})"
            )
        route = eligible[(max(attempt, 1) - 1) % len(eligible)]
        return route.provider, route.model, route.effort

    def reviewer_provider(self) -> CliProvider:
        """Who reviews the next implementation; an exhausted quota if no other family can."""
        engineer, _, _ = self.select_route("ENGINEER")
        return self.select_route("REVIEWER", exclude_family=_FAMILY[engineer])[0]

    # --------------------------------------------------------------- settlement
    def _lease_for(
        self, job: PromptJob, leases: list[_Lease], route: _Route, timeout: float
    ) -> _Lease:
        """Back one invocation with the job reservation, else a fresh incremental one.

        The job's reservation serves only the CLI it was made for.
        Over-budget or limit errors from reserve() propagate (fail closed).
        """
        first = leases[0]
        open_for_use = not first.used and first.reservation_id is not None
        if open_for_use and first.provider is route.provider:
            first.used = True
            # A killed CLI is measured past its limit. That overrun is not an exhausted budget.
            first.reserved_wall = timeout
            return first
        # The calls before this one are over: a job never holds the time of two at once.
        self._close(leases, aborted=False)
        reserve = getattr(self._budget, "reserve", None)
        reservation_id: str | None = None
        if reserve is not None:
            request = BudgetRequest(
                request_id=f"{job.job_id}:{route.provider.value}:{len(leases)}",
                cli_provider=route.provider,
                calls=1,
                session_wall_sec=timeout,
            )
            # Repairs and other CLIs count against the campaign of the job, like its first call.
            campaign = {} if first.campaign is None else {"campaign_id": first.campaign}
            reservation_id = reserve(request, **campaign).reservation_id
        lease = _Lease(reservation_id, route.provider, timeout, used=True)
        leases.append(lease)
        return lease

    def _close(self, leases: list[_Lease], *, aborted: bool) -> None:
        """Settle every open reservation with its true usage (never a silent zero)."""
        settle = getattr(self._budget, "settle", None)
        if settle is None:
            return
        last_used = max((i for i, lease in enumerate(leases) if lease.used), default=-1)
        for index, lease in enumerate(leases):
            if lease.reservation_id is None:
                continue
            if not lease.used or lease.provider is None:
                settle(lease.reservation_id, actual=BudgetDelta(), status="CANCELLED")
                lease.reservation_id = None
                continue
            wall = lease.wall
            if lease.reserved_wall is not None:
                wall = min(wall, lease.reserved_wall)
            status = "ABORTED_LIMIT" if aborted and index == last_used else "SETTLED"
            actual = BudgetDelta(cli_provider=lease.provider, calls=1, session_wall_sec=wall)
            settle(lease.reservation_id, actual=actual, status=status)
            lease.reservation_id = None

    # -------------------------------------------------------------- transcripts
    def _record(
        self,
        job: PromptJob,
        seq: int,
        prompt_text: str,
        result: CliInvocationResult,
        effort: str,
    ) -> None:
        self._transcript_dir.mkdir(parents=True, exist_ok=True)
        stem = _SAFE_NAME.sub("_", job.job_id)
        while True:
            path = self._transcript_dir / f"{stem}__{seq:02d}_{result.cli_provider.value}.json"
            if not path.exists():
                break
            seq += 1
        record: dict[str, Any] = {
            "job_id": job.job_id,
            "card_id": job.card_id,
            "model_manifest_id": job.model_manifest_id,
            "budget_reservation_id": job.budget_reservation_id,
            "adapter_version": job.adapter_version,
            "seq": seq,
            "cli_provider": result.cli_provider.value,
            "model_name": result.model_name,
            "effort": effort,
            "prompt_text": prompt_text,
            "prompt_sha256": result.prompt_sha256,
            "raw_stdout": result.raw_stdout,
            "raw_stderr": result.raw_stderr,
            "output_sha256": result.output_sha256,
            "exit_code": result.exit_code,
            "wall_time_sec": result.wall_time_sec,
            "quota_exhausted": result.quota_exhausted,
        }
        with path.open("x", encoding="utf-8") as handle:
            json.dump(record, handle, ensure_ascii=False, indent=2)
        if self._ledger is None:
            return
        payload: dict[str, Any] = {
            key: record[key]
            for key in (
                "job_id",
                "card_id",
                "model_manifest_id",
                "cli_provider",
                "model_name",
                "prompt_sha256",
                "output_sha256",
                "exit_code",
                "wall_time_sec",
                "quota_exhausted",
            )
        }
        payload["transcript_path"] = str(path)
        key = f"model_gateway:{job.job_id}:{seq}"
        self._ledger.append_event(
            LedgerEvent(
                event_id=key,
                idempotency_key=key,
                event_type="MODEL_CLI_INVOCATION",
                timestamp=utc_iso(datetime.now(UTC)),
                actor="model_gateway",
                node_id="local",
                campaign_id=job.mandate_id,
                silo=self._silo,
                spec_hash=canonical_json_hash(payload),
                policy_version=job.policy_hash,
                visibility="LOCAL",
                correlation_id=job.job_id,
                attempt=seq,
                payload=payload,
            )
        )

    # ------------------------------------------------------------------ parsing
    @staticmethod
    def _parse(
        job: PromptJob, stdout: str, output_schema: dict[str, Any], prompt_sha: str
    ) -> tuple[JobResult | None, str]:
        text = extract_json_text(stdout)
        if text is None:
            return None, "response contains no parseable JSON object"
        data = json.loads(text)
        if not isinstance(data, dict):
            return None, "response JSON must be an object"
        declared = output_schema.get("properties", {})
        for key in _SPOOFABLE:
            if key not in declared:
                data.pop(key, None)
        errors = sorted(
            Draft202012Validator(output_schema).iter_errors(data),
            key=lambda err: list(err.absolute_path),
        )
        if errors:
            shown = "; ".join(_error_text(error) for error in errors[:_MAX_ERRORS])
            return None, f"schema validation failed at {shown}"
        authoritative = {
            "job_id": job.job_id,
            "card_id": job.card_id,
            "model_manifest_id": job.model_manifest_id,
            "prompt_sha256": prompt_sha,
        }
        for key in _SPOOFABLE:
            data.pop(key, None)
        artifact = data.get("artifact")
        if isinstance(artifact, dict):
            for key in _SPOOFABLE:
                if key in artifact:
                    artifact[key] = authoritative[key]
        try:
            return JobResult.model_validate(data), ""
        except ValidationError as exc:
            return None, f"JobResult validation failed: {exc.errors(include_url=False)}"

    @staticmethod
    def _repair_prompt(
        compiled_prompt: str, rejected: str, error: str, output_schema: dict[str, Any]
    ) -> str:
        """The whole task again (each CLI call is a new session), the answer and its errors."""
        return (
            f"{compiled_prompt}\n\n"
            "=== SCHEMA REPAIR ===\n"
            "Your previous response to the task above was rejected.\n"
            f"Previous response (JSON-encoded text): {json.dumps(rejected, ensure_ascii=False)}\n"
            f"Validation error: {error}\n"
            "Correct every listed error, keep the rest, and reply with ONLY one JSON object that "
            "satisfies this output schema (not every caller states it in the task above):\n"
            + json.dumps(output_schema, ensure_ascii=False, sort_keys=True)
        )

    # ---------------------------------------------------------------- execution
    def execute_job(
        self,
        job: PromptJob,
        compiled_prompt: str,
        output_schema: dict[str, Any],
        *,
        work_dir: Path,
        exclude_family: str | None = None,
    ) -> JobResult:
        leases: list[_Lease] = []
        try:
            result = self._run(
                job, compiled_prompt, output_schema, work_dir, exclude_family, leases
            )
        except BaseException:
            self._close(leases, aborted=True)
            raise
        self._close(leases, aborted=result.status is not JobStatus.OK)
        return result

    def _run(
        self,
        job: PromptJob,
        compiled_prompt: str,
        output_schema: dict[str, Any],
        work_dir: Path,
        exclude_family: str | None,
        leases: list[_Lease],
    ) -> JobResult:
        original_sha = sha256_hex(compiled_prompt)
        initial = self._eligible(job.role, exclude_family)
        # The first route may have changed since the caller reserved, so the budget is asked.
        look_up = getattr(self._budget, "open_reservation", None)
        campaign: str | None = None
        if look_up is not None:
            provider, campaign = look_up(job.budget_reservation_id)
        else:
            provider = initial[0].provider if initial else None
        leases.append(_Lease(job.budget_reservation_id, provider, campaign=campaign))
        prompt = compiled_prompt
        repairs = 0
        seq = 0
        exhausted: set[CliProvider] = set()
        last_cooldown: str | None = None
        deadline = datetime.fromisoformat(job.deadline)
        while True:
            remaining = (deadline - datetime.now(UTC)).total_seconds()
            if remaining <= 0:
                return self._failure(f"{DEADLINE_EXPIRED} before CLI invocation")
            routes = [
                route
                for route in self._eligible(job.role, exclude_family)
                if route.provider not in exhausted
            ]
            if not routes:
                raise CliQuotaExhaustedError(
                    "all", last_cooldown, f"no eligible CLI left for role {job.role}"
                )
            route = routes[0]
            timeout = min(self._default_timeout, remaining)
            try:
                lease = self._lease_for(job, leases, route, timeout)
            except CliQuotaExhaustedError as exc:
                exhausted.add(route.provider)
                last_cooldown = exc.cooldown_until_utc
                continue
            seq += 1
            result = self._runner.invoke(
                route.provider,
                route.model,
                prompt,
                timeout_sec=timeout,
                work_dir=work_dir,
                effort=route.effort,
            )
            quota = result.quota_exhausted or detect_quota_exhaustion(
                result.raw_stdout, result.raw_stderr, result.exit_code, self._patterns
            )
            self._record(job, seq, prompt, result, route.effort)
            if quota:
                lease.used = False
                cooldown = utc_iso(datetime.now(UTC) + self._cooldown)
                self._budget.mark_cli_quota_exhausted(route.provider, cooldown)
                exhausted.add(route.provider)
                last_cooldown = cooldown
                continue
            lease.wall = result.wall_time_sec
            if result.exit_code != 0:
                tail = result.raw_stderr[-_STDERR_TAIL:]
                return self._failure(f"CLI exit code {result.exit_code}: {tail}")
            parsed, error = self._parse(job, result.raw_stdout, output_schema, original_sha)
            if parsed is not None:
                return parsed
            if repairs >= self._max_repairs:
                return self._failure(f"{SCHEMA_REJECTED}: {error}")
            repairs += 1
            prompt = self._repair_prompt(compiled_prompt, result.raw_stdout, error, output_schema)

    @staticmethod
    def _failure(message: str) -> JobResult:
        return JobResult(status=JobStatus.TECHNICAL_FAILURE, limitations=[message])
