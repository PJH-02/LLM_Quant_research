"""Zone B Trusted Simulation Runner: frozen strategy code in, host-side accounting out (T2_01).

05 §5 [E1 P0-05] splits protected evaluation into four functions. This module owns the
first two:

1. **Strategy Code** (untrusted, even in Tier B). Only code whose SHA-256 equals the frozen
   hash runs, inside the injected sandbox (Docker Tier A: ``--network none``, read-only
   root, no host environment). It receives an *approved view* of the evaluation bars
   (``ts``/``symbol``/OHLCV only) and must return one ``target_position`` intent per bar.
2. **Trusted Simulation Runner** (this host process). It owns the market clock, fills, the
   Stage 3 primary pessimistic cost (``perp:stress/robust_1``) and NAV accounting: a
   position decided at bar ``t`` executes at the close of bar ``t+1`` and pays the robust
   cost on the traded notional.

Strategy exceptions, stdout/stderr and invalid outputs never reach the caller: the result
carries only ``STRATEGY_RUNTIME_ERROR_REDACTED`` and the detail is written to a Zone B
internal audit file. Every run is appended to the Zone B ledger with the hash of its
result, so the Trusted Judge can refuse results that were altered or never recorded.

This does not claim to close every side channel (05 §5): timing, failure *occurrence* and
the aggregate metrics themselves remain information.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, Literal

import numpy as np
import polars as pl
import yaml
from numpy.typing import NDArray

from core.contracts import SiloId, ZoneId, canonical_json_hash
from core.exceptions import PolicyViolationError, ZoneAccessDeniedError
from core.schemas import CohortContract, LedgerEvent
from core.zones import ZonePaths
from evaluation.sandbox.docker_runner import (
    STDERR_SNIPPET_CHARS,
    DockerTierARunner,
    SandboxExecutionResult,
    SandboxStatus,
)
from evaluation.statistics.cost_models import compute_pessimistic_cost_and_c_star
from evaluation.statistics.nav_accounting import compute_nav_metrics
from registry.ledger import AppendOnlyLedger

__all__ = [
    "APPROVED_VIEW_COLUMNS",
    "ISOLATION_DOCKER",
    "ISOLATION_SUBPROCESS",
    "MAX_ABS_TARGET_POSITION",
    "PRIMARY_COST_MODEL",
    "REDACTED_STRATEGY_ERROR",
    "RUN_EVENT_TYPE",
    "CodeHashMismatchError",
    "RestrictedSubprocessRunner",
    "ZoneBTrustedRunner",
    "require_zone_b_ledger",
    "utc_now",
]

REDACTED_STRATEGY_ERROR: Final = "STRATEGY_RUNTIME_ERROR_REDACTED"
PRIMARY_COST_MODEL: Final = "perp:stress/robust_1"
ISOLATION_DOCKER: Final = "DOCKER_TIER_A"
ISOLATION_SUBPROCESS: Final = "RESTRICTED_SUBPROCESS"
RUN_EVENT_TYPE: Final = "ZONE_B_STRATEGY_RUN"
EVENT_VISIBILITY: Final = "ZONE_B_INTERNAL"
RUNNER_POLICY_VERSION: Final = "zone_b_trusted_runner/1.0"
ENTRY_FUNCTION: Final = "compute_forecast"
SIGNAL_COLUMN: Final = "target_position"
# Unlevered NAV capital base: a target position is a fraction of NAV in [-1, 1].
MAX_ABS_TARGET_POSITION: Final = 1.0
APPROVED_VIEW_COLUMNS: Final = ("ts", "symbol", "open", "high", "low", "close", "volume")
_REQUIRED_VIEW_COLUMNS: Final = ("ts", "close")
_YEAR_MS: Final = 365 * 86_400_000  # crypto trades every calendar day
_MAX_SOURCE_BYTES: Final = 1024 * 1024
_STDERR_TAIL_BYTES: Final = 16 * 1024
_MAX_TIMEOUT_SEC: Final = 3_600
_STAGE_PREFIX: Final = "quant-os-zone-b-stage-"
_SIGNALS_FILE: Final = "signals.parquet"
_META_FILE: Final = "run_meta.json"
_SHA256: Final = re.compile(r"[0-9a-f]{64}")
_REPO_ROOT: Final = Path(__file__).resolve().parents[2]
_DEFAULT_FACTSHEET: Final = _REPO_ROOT / "silos" / "crypto" / "factsheet.yaml"
_SIGNAL_ERRORS: Final[tuple[type[BaseException], ...]] = (
    OSError,
    ValueError,
    TypeError,
    pl.exceptions.PolarsError,
    pl.exceptions.PanicException,
    PolicyViolationError,  # raised by _epoch_ms for a malformed 'ts' column
)

Isolation = Literal["DOCKER_TIER_A", "RESTRICTED_SUBPROCESS"]


class CodeHashMismatchError(PolicyViolationError):
    """The strategy code differs from the human-approved frozen snapshot."""


# --------------------------------------------------------------------------------------
# shared Zone B guards (also used by the judge and the release filter)
# --------------------------------------------------------------------------------------


def utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _norm(path: Path) -> str:
    return os.path.normcase(str(Path(path).resolve(strict=False)))


def _is_within(child: str, parent: str) -> bool:
    try:
        return os.path.commonpath([child, parent]) == parent
    except ValueError:  # different drives
        return False


def require_zone_b_ledger(
    ledger: object, zone_b_paths: ZonePaths | None = None
) -> AppendOnlyLedger:
    """Return ``ledger`` only if it is the Zone B ledger (and, if given, this zone's file)."""
    if not isinstance(ledger, AppendOnlyLedger):
        raise TypeError(f"zone_b_ledger must be an AppendOnlyLedger, got {type(ledger).__name__}")
    if ledger.zone is not ZoneId.ZONE_B:
        raise ZoneAccessDeniedError(
            f"zone_mismatch: Zone B evaluation records only to a ZONE_B ledger, "
            f"not {ledger.zone.value}"
        )
    if zone_b_paths is not None and _norm(ledger.db_path) != _norm(zone_b_paths.ledger_db):
        raise ZoneAccessDeniedError(
            "zone_mismatch: zone_b_ledger is not the configured Zone B ledger file"
        )
    return ledger


def _utc_date(epoch_ms: int) -> str:
    return datetime.fromtimestamp(epoch_ms / 1000, UTC).date().isoformat()


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _finite_or_none(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    return result if math.isfinite(result) else None


def _read_regular(path: Path, label: str) -> bytes:
    """Bytes of a regular, singly linked file that is not a link or reparse point."""
    try:
        st = os.lstat(path)
    except OSError as exc:
        raise PolicyViolationError(f"{label} is missing or unreadable: {path}") from exc
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    if (
        stat.S_ISLNK(st.st_mode)
        or getattr(st, "st_file_attributes", 0) & reparse
        or not stat.S_ISREG(st.st_mode)
    ):
        raise PolicyViolationError(f"{label} must be a regular file: {path}")
    if st.st_size > _MAX_SOURCE_BYTES:
        raise PolicyViolationError(f"{label} exceeds {_MAX_SOURCE_BYTES} bytes: {path}")
    return Path(path).read_bytes()


# --------------------------------------------------------------------------------------
# offline sandbox: restricted subprocess (06 fallback; not an isolation boundary)
# --------------------------------------------------------------------------------------

# Runs in a child started with an EMPTY environment. It sets only fixed, non-secret runtime
# values (the CPU architecture polars needs to import, thread caps) before strategy import.
_HARNESS: Final = r"""
import hashlib, importlib.util, json, os, sys
os.environ.update({
    "PROCESSOR_ARCHITECTURE": sys.argv[1],
    "POLARS_MAX_THREADS": "4",
    "OMP_NUM_THREADS": "2",
    "PYTHONDONTWRITEBYTECODE": "1",
})
sys.dont_write_bytecode = True
bars_path, strategy_path, spec_path, out_dir = sys.argv[2:6]

def _sha(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()

strategy_sha = _sha(strategy_path)
bars_sha = _sha(bars_path)
with open(spec_path, encoding="utf-8") as fh:
    spec = json.load(fh)
import polars as pl
bars = pl.read_parquet(bars_path)
module_spec = importlib.util.spec_from_file_location("zone_b_strategy", strategy_path)
module = importlib.util.module_from_spec(module_spec)
module_spec.loader.exec_module(module)
signals = getattr(module, spec["entry_fn"])(bars)
if not isinstance(signals, pl.DataFrame) or "ts" not in signals.columns:
    raise TypeError("strategy must return a polars DataFrame with a 'ts' column")
partial = os.path.join(out_dir, ".signals.parquet.partial")
signals.write_parquet(partial)
os.replace(partial, os.path.join(out_dir, "signals.parquet"))
meta = {"status": "OK", "strategy_sha256": strategy_sha, "bars_sha256": bars_sha}
with open(os.path.join(out_dir, "run_meta.json"), "w", encoding="utf-8") as fh:
    json.dump(meta, fh)
"""


class RestrictedSubprocessRunner:
    """Run a strategy in a child Python process with ``env={}`` (offline test path only).

    Same interface and output contract as :class:`DockerTierARunner` (``signals.parquet`` +
    ``run_meta.json``; stdout discarded; stderr kept as a bounded tail for the caller's
    internal audit log). It provides no network, filesystem or resource isolation, so the
    Trusted Judge never accepts its results as evidence (``NON_ISOLATED_EXECUTION``).
    """

    def __init__(self, *, timeout_sec: int = 120) -> None:
        if (
            isinstance(timeout_sec, bool)
            or not isinstance(timeout_sec, int)
            or not 0 < timeout_sec <= _MAX_TIMEOUT_SEC
        ):
            raise PolicyViolationError(f"timeout_sec must be an int in 1..{_MAX_TIMEOUT_SEC}")
        self.timeout_sec = timeout_sec

    def run_strategy(
        self, *, data_dir: Path, strategy_file: Path, spec_file: Path, output_dir: Path
    ) -> SandboxExecutionResult:
        started = time.monotonic()
        bars = Path(data_dir) / "bars.parquet"
        for path in (bars, Path(strategy_file), Path(spec_file)):
            if not path.is_file():
                raise PolicyViolationError(f"sandbox input is missing: {path.name}")
        if any(Path(output_dir).iterdir()):
            raise PolicyViolationError("output_dir must be empty before a run")
        cmd = [
            sys.executable,
            "-I",
            "-B",
            "-X",
            "utf8",
            "-c",
            _HARNESS,
            platform.machine(),
            str(bars),
            str(strategy_file),
            str(spec_file),
            str(output_dir),
        ]
        with tempfile.TemporaryDirectory(prefix=_STAGE_PREFIX + "proc-") as scratch:
            stderr_path = Path(scratch) / "stderr.log"
            with open(stderr_path, "wb") as stderr:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=stderr,
                    env={},
                    cwd=scratch,
                )
                try:
                    returncode: int | None = proc.wait(timeout=self.timeout_sec)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                    returncode = None
            tail = _tail(stderr_path)
        wall = time.monotonic() - started
        status: SandboxStatus
        if returncode is None:
            status, reason = "TIMEOUT", f"timed out after {self.timeout_sec}s"
        elif returncode != 0:
            status, reason = "RUNTIME_ERROR", f"strategy process exited with code {returncode}"
        else:
            names = sorted(p.name for p in Path(output_dir).iterdir())
            if names == sorted((_META_FILE, _SIGNALS_FILE)):
                return SandboxExecutionResult("OK", Path(output_dir) / _SIGNALS_FILE, wall, 0, tail)
            status, reason = "RUNTIME_ERROR", f"unexpected outputs {names[:10]}"
        _clear(Path(output_dir))
        snippet = f"{reason}\n{tail}"[-STDERR_SNIPPET_CHARS:]
        return SandboxExecutionResult(
            status, None, wall, -1 if returncode is None else returncode, snippet
        )


def _tail(path: Path) -> str:
    with open(path, "rb") as fh:
        fh.seek(0, os.SEEK_END)
        fh.seek(max(0, fh.tell() - _STDERR_TAIL_BYTES))
        data = fh.read()
    return data.decode("utf-8", errors="replace")[-STDERR_SNIPPET_CHARS:]


def _clear(directory: Path) -> None:
    for child in directory.iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()


# --------------------------------------------------------------------------------------
# cohort contract inputs
# --------------------------------------------------------------------------------------


def _parse_utc_ms(value: object, label: str) -> int:
    if not isinstance(value, str):
        raise PolicyViolationError(f"cohort evaluation_window.{label} must be an ISO UTC string")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise PolicyViolationError(f"cohort evaluation_window.{label} is not ISO 8601") from exc
    if parsed.tzinfo is None or parsed.utcoffset() != UTC.utcoffset(None):
        raise PolicyViolationError(f"cohort evaluation_window.{label} must be in UTC")
    return int(parsed.timestamp() * 1000)


def evaluation_window_ms(cohort: CohortContract) -> tuple[int, int]:
    window = cohort.evaluation_window
    start = _parse_utc_ms(window.get("start_utc"), "start_utc")
    end = _parse_utc_ms(window.get("end_utc"), "end_utc")
    if end <= start:
        raise PolicyViolationError("cohort evaluation_window must end after it starts")
    return start, end


def scope_identity(cohort: CohortContract) -> tuple[str, SiloId]:
    """``(campaign_id, silo)`` the cohort's evidence scope is registered under."""
    scope = cohort.evidence_scope
    campaign = scope.get("campaign_id")
    if not isinstance(campaign, str) or not campaign.strip():
        raise PolicyViolationError("cohort evidence_scope.campaign_id is required")
    try:
        silo = SiloId(scope.get("silo"))
    except ValueError as exc:
        raise PolicyViolationError("cohort evidence_scope.silo must be a SiloId") from exc
    return campaign, silo


def primary_tick_bp(cohort: CohortContract) -> float:
    """Tick size in bp from the cohort cost basis, which must name the primary cost."""
    basis = cohort.cost_basis
    model = basis.get("cost_model")
    if model != PRIMARY_COST_MODEL:
        raise PolicyViolationError(
            f"Zone B evaluation uses the Stage 3 primary pessimistic cost "
            f"{PRIMARY_COST_MODEL!r}; cohort cost_basis names {model!r}"
        )
    tick = basis.get("tick_bp")
    if isinstance(tick, bool) or not isinstance(tick, (int, float)):
        raise PolicyViolationError("cohort cost_basis.tick_bp must be a real number")
    if not math.isfinite(float(tick)) or float(tick) < 0:
        raise PolicyViolationError("cohort cost_basis.tick_bp must be finite and non-negative")
    return float(tick)


def _resolve_candidate(cohort: CohortContract, candidate_id: str | None) -> str:
    if candidate_id is None:
        if len(cohort.candidate_ids) != 1:
            raise PolicyViolationError(
                "candidate_id is required when the cohort registers several candidates"
            )
        return cohort.candidate_ids[0]
    if candidate_id not in cohort.candidate_ids:
        raise PolicyViolationError(
            f"candidate_id {candidate_id!r} is not registered in cohort {cohort.cohort_id!r}"
        )
    return candidate_id


def _load_primary_profile(factsheet_path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    factsheet = yaml.safe_load(Path(factsheet_path).read_text(encoding="utf-8"))
    if not isinstance(factsheet, dict) or not isinstance(factsheet.get("cost_models"), dict):
        raise PolicyViolationError(f"invalid cost factsheet: {factsheet_path}")
    profile = factsheet["cost_models"].get(factsheet.get("stage_3_primary"))
    if not isinstance(profile, dict) or profile.get("scenario") != PRIMARY_COST_MODEL:
        raise PolicyViolationError(
            f"factsheet stage_3_primary must be the {PRIMARY_COST_MODEL!r} profile"
        )
    for key in ("one_way_fee_bp", "one_way_slippage_ticks"):
        value = profile.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            raise PolicyViolationError(f"factsheet primary profile needs non-negative {key}")
    return factsheet, profile


# --------------------------------------------------------------------------------------
# market data view
# --------------------------------------------------------------------------------------


def _epoch_ms(series: pl.Series, label: str) -> NDArray[np.int64]:
    dtype = series.dtype
    if isinstance(dtype, pl.Datetime):
        values = series.dt.epoch("ms")
    elif dtype.is_integer():
        values = series.cast(pl.Int64)
    else:
        raise PolicyViolationError(f"{label} 'ts' must be Datetime or integer epoch ms")
    if values.null_count():
        raise PolicyViolationError(f"{label} 'ts' contains null timestamps")
    return values.to_numpy().astype(np.int64, copy=False)


def _approved_view(
    bars: object, window: tuple[int, int]
) -> tuple[pl.DataFrame, NDArray[np.int64], NDArray[np.float64]]:
    if not isinstance(bars, pl.DataFrame):
        raise PolicyViolationError("oos_bars_loader must return a polars DataFrame")
    missing = [c for c in _REQUIRED_VIEW_COLUMNS if c not in bars.columns]
    if missing:
        raise PolicyViolationError(f"OOS bars are missing required columns {missing}")
    if bars.height < 2:
        raise PolicyViolationError("OOS evaluation needs at least two bars")
    if "symbol" in bars.columns and bars["symbol"].n_unique() != 1:
        raise PolicyViolationError("the Zone B runner evaluates one instrument per run")
    ts = _epoch_ms(bars["ts"], "OOS bars")
    if np.any(np.diff(ts) <= 0):
        raise PolicyViolationError("OOS bar timestamps must be strictly increasing")
    start, end = window
    if int(ts[0]) < start or int(ts[-1]) > end:
        raise PolicyViolationError("OOS bars fall outside the cohort evaluation_window")
    try:
        close = bars["close"].cast(pl.Float64, strict=True)
    except pl.exceptions.PolarsError as exc:
        raise PolicyViolationError("OOS bar 'close' must be numeric") from exc
    prices = close.to_numpy()
    if close.null_count() or not np.all(np.isfinite(prices)) or np.any(prices <= 0):
        raise PolicyViolationError("OOS bar 'close' must be finite and positive")
    view = bars.select([c for c in APPROVED_VIEW_COLUMNS if c in bars.columns])
    return view, ts, prices.astype(np.float64, copy=False)


# --------------------------------------------------------------------------------------
# ledger record of a run
# --------------------------------------------------------------------------------------


def _simulation_event(result: Mapping[str, Any], *, audit_sha256: str | None = None) -> LedgerEvent:
    """The append-only record binding a run id to the hash of its full result."""
    payload: dict[str, Any] = {
        "result_sha256": canonical_json_hash(dict(result)),
        "run_id": result["run_id"],
        "cohort_id": result["cohort_id"],
        "candidate_id": result["candidate_id"],
        "cohort_contract_sha256": result["cohort_contract_sha256"],
        "strategy_sha256": result["strategy_sha256"],
        "isolation": result["isolation"],
        "execution_status": result["execution_status"],
        "audit_ref": result["audit_ref"],
        "audit_sha256": audit_sha256,
    }
    return LedgerEvent(
        event_id="zbev_" + canonical_json_hash(payload),
        event_type=RUN_EVENT_TYPE,
        timestamp=utc_now(),
        actor="zone_b.trusted_runner",
        node_id=str(result["run_id"]),
        campaign_id=str(result["campaign_id"]),
        silo=SiloId(result["silo"]),
        spec_hash=str(result["strategy_sha256"]),
        policy_version=RUNNER_POLICY_VERSION,
        visibility=EVENT_VISIBILITY,
        correlation_id=str(result["cohort_id"]),
        idempotency_key=f"{RUN_EVENT_TYPE}:{result['run_id']}",
        payload=payload,
    )


# --------------------------------------------------------------------------------------
# runner
# --------------------------------------------------------------------------------------


class ZoneBTrustedRunner:
    """Execute frozen strategy code in a sandbox and account for it on the Zone B host."""

    def __init__(
        self,
        zone_b_paths: ZonePaths,
        vault_root: Path,
        docker_runner: DockerTierARunner | RestrictedSubprocessRunner,
        zone_b_ledger: AppendOnlyLedger,
        *,
        factsheet_path: Path = _DEFAULT_FACTSHEET,
    ) -> None:
        if not isinstance(zone_b_paths, ZonePaths) or zone_b_paths.zone is not ZoneId.ZONE_B:
            raise ZoneAccessDeniedError("the trusted runner operates only on ZONE_B paths")
        vault = zone_b_paths.sealed_vault
        if vault is None or _norm(Path(vault_root)) != _norm(vault):
            raise ZoneAccessDeniedError("vault_root must be the Zone B sealed vault")
        isolation: Isolation
        if isinstance(docker_runner, DockerTierARunner):
            isolation = "DOCKER_TIER_A"
        elif isinstance(docker_runner, RestrictedSubprocessRunner):
            isolation = "RESTRICTED_SUBPROCESS"
        else:
            raise TypeError(
                "docker_runner must be a DockerTierARunner (or the offline "
                f"RestrictedSubprocessRunner), got {type(docker_runner).__name__}"
            )
        self._ledger = require_zone_b_ledger(zone_b_ledger, zone_b_paths)
        self._paths = zone_b_paths

        self._sandbox = docker_runner
        self._isolation: Isolation = isolation
        self._factsheet, self._primary = _load_primary_profile(factsheet_path)
        self._audit_dir = zone_b_paths.root / "audit" / "strategy_runs"
        if not _is_within(_norm(self._audit_dir), _norm(zone_b_paths.root)):
            raise ZoneAccessDeniedError("audit directory escapes the Zone B root")

    # ------------------------------------------------------------------ code hash
    def verify_frozen_code_hash(self, strategy_file: Path, expected_sha256: str) -> None:
        self._frozen_source(strategy_file, expected_sha256)

    @staticmethod
    def _frozen_source(strategy_file: Path, expected_sha256: str) -> bytes:
        if not isinstance(expected_sha256, str) or _SHA256.fullmatch(expected_sha256) is None:
            raise PolicyViolationError("expected_sha256 must be a lowercase hex SHA-256 digest")
        source = _read_regular(Path(strategy_file), "strategy_file")
        actual = _sha256_hex(source)
        if actual != expected_sha256:
            raise CodeHashMismatchError(
                f"strategy code hash {actual[:12]} differs from the frozen hash "
                f"{expected_sha256[:12]}; changed code needs a new freeze and cohort"
            )
        return source

    # ------------------------------------------------------------------ run
    def run_isolated_strategy(
        self,
        *,
        strategy_file: Path,
        expected_sha256: str,
        cohort_contract: CohortContract,
        oos_bars_loader: Callable[[], pl.DataFrame],
        candidate_id: str | None = None,
    ) -> dict[str, Any]:
        """4계층 실행:
        1. Strategy Code는 Docker(--network none --read-only) 안에서 승인된 view 데이터만 받아
           신호/포지션 의도만 생성.
        2. Trusted Simulation Runner가 Zone B 호스트에서 시계/체결/비관비용(perp:stress/robust_1)
           /NAV 회계 직접 계산.
        3. 전략 코드의 예외/로그/stdout은 Zone B 내부 감사 로그에만 남기고 호출자에게 원문 미반환.
        """
        if not isinstance(cohort_contract, CohortContract):
            raise TypeError("cohort_contract must be a CohortContract")
        cohort = CohortContract.model_validate(cohort_contract.model_dump(mode="python"))
        candidate = _resolve_candidate(cohort, candidate_id)
        source = self._frozen_source(strategy_file, expected_sha256)  # before any OOS read
        campaign_id, silo = scope_identity(cohort)
        tick_bp = primary_tick_bp(cohort)
        window = evaluation_window_ms(cohort)

        view, ts_ms, close = _approved_view(oos_bars_loader(), window)
        run_id = f"zbrun_{uuid.uuid4().hex}"
        stage = Path(tempfile.mkdtemp(prefix=_STAGE_PREFIX))
        try:
            sandbox, view_sha = self._execute(stage, view, source)
            positions, host_detail = self._read_signals(
                sandbox, stage / "out", expected_sha256, view_sha, ts_ms
            )
        finally:
            shutil.rmtree(stage)

        result: dict[str, Any] = {
            "run_id": run_id,
            "cohort_id": cohort.cohort_id,
            "candidate_id": candidate,
            "campaign_id": campaign_id,
            "silo": silo.value,
            "cohort_contract_sha256": canonical_json_hash(cohort),
            "strategy_sha256": expected_sha256,
            "bars_view_sha256": view_sha,
            "isolation": self._isolation,
            "execution_status": "INVALID",
            "error": REDACTED_STRATEGY_ERROR,
            "cost_model": PRIMARY_COST_MODEL,
            "period_start": None,
            "period_end": None,
            "metrics": {},
            "short_sample_warning": None,
            "account_ruined": None,
            "audit_ref": f"{run_id}.json",
        }
        if positions is not None:
            result.update(self._simulate(ts_ms, close, positions, tick_bp))
            result["execution_status"] = "VALID"
            result["error"] = None
        audit_sha = self._write_audit(result, sandbox, host_detail)
        self._ledger.append_event(_simulation_event(result, audit_sha256=audit_sha))
        return result

    def _execute(
        self, stage: Path, view: pl.DataFrame, source: bytes
    ) -> tuple[SandboxExecutionResult, str]:
        data_dir = stage / "data"
        output = stage / "out"
        data_dir.mkdir()
        output.mkdir()
        bars_file = data_dir / "bars.parquet"
        view.write_parquet(bars_file)
        view_sha = _sha256_hex(bars_file.read_bytes())
        strategy = stage / "strategy.py"
        strategy.write_bytes(source)
        spec = stage / "spec.json"
        spec.write_text(json.dumps({"entry_fn": ENTRY_FUNCTION}), encoding="utf-8")
        sandbox = self._sandbox.run_strategy(
            data_dir=data_dir, strategy_file=strategy, spec_file=spec, output_dir=output
        )
        return sandbox, view_sha

    @staticmethod
    def _read_signals(
        sandbox: SandboxExecutionResult,
        output: Path,
        expected_sha256: str,
        view_sha: str,
        ts_ms: NDArray[np.int64],
    ) -> tuple[NDArray[np.float64] | None, str]:
        """Target positions, or ``None`` plus an internal-only reason the output is unusable."""
        if sandbox.status != "OK" or sandbox.signals_path is None:
            return None, f"sandbox status {sandbox.status} (exit {sandbox.exit_code})"
        meta = json.loads((output / _META_FILE).read_text(encoding="utf-8"))
        if not isinstance(meta, dict) or meta.get("strategy_sha256") != expected_sha256:
            raise CodeHashMismatchError("the sandbox executed code other than the frozen hash")
        if meta.get("bars_sha256") != view_sha:
            raise PolicyViolationError("the sandbox read bars other than the approved view")
        try:
            signals = pl.read_parquet(sandbox.signals_path, columns=["ts", SIGNAL_COLUMN])
            signals = signals.sort("ts")
            signal_ts = _epoch_ms(signals["ts"], "signals")
            positions = signals[SIGNAL_COLUMN].cast(pl.Float64, strict=True)
        except _SIGNAL_ERRORS as exc:
            return None, f"unusable strategy output: {type(exc).__name__}: {exc}"
        if signals.height != ts_ms.size or not np.array_equal(signal_ts, ts_ms):
            return None, "signal timestamps do not match the approved bars one-to-one"
        values = positions.to_numpy()
        if positions.null_count() or not np.all(np.isfinite(values)):
            return None, "target_position contains null or non-finite values"
        if np.any(np.abs(values) > MAX_ABS_TARGET_POSITION):
            return None, f"|target_position| exceeds {MAX_ABS_TARGET_POSITION}"
        return values.astype(np.float64, copy=False), "ok"

    def _simulate(
        self,
        ts_ms: NDArray[np.int64],
        close: NDArray[np.float64],
        positions: NDArray[np.float64],
        tick_bp: float,
    ) -> dict[str, Any]:
        """Host-side clock, fills, robust_1 cost and NAV (decide at t, execute at t+1 close)."""
        rate_bp = float(self._primary["one_way_fee_bp"]) + tick_bp * float(
            self._primary["one_way_slippage_ticks"]
        )
        executed = np.concatenate([[0.0], positions[:-1]])
        returns = close[1:] / close[:-1] - 1.0
        gross = executed[:-1] * returns
        traded = np.abs(np.diff(executed))
        net = gross - traded * (rate_bp / 10_000.0)
        nav = np.concatenate([[1.0], np.cumprod(1.0 + net)])
        ruined = np.flatnonzero(nav <= 0.0)
        last = int(ruined[0]) if ruined.size else nav.size - 1  # a wiped-out account stops
        nav = nav[: last + 1]
        gross, traded = gross[:last], traded[:last]

        period_start = _utc_date(int(ts_ms[0]))
        period_end = _utc_date(int(ts_ms[last]))
        bar_ms = float(np.median(np.diff(ts_ms)))
        nav_metrics = compute_nav_metrics(
            nav,
            np.zeros_like(nav),
            periods_per_year=_YEAR_MS / bar_ms,
            period_start=period_start,
            period_end=period_end,
        )
        cost = compute_pessimistic_cost_and_c_star(
            gross, traded, order_type="TAKER", factsheet=self._factsheet, tick_bp=tick_bp
        )
        if cost.method != PRIMARY_COST_MODEL or cost.blocked_reason is not None:
            raise PolicyViolationError(f"primary cost model unavailable ({cost.method!r})")
        metrics = {
            "net_calmar": _finite_or_none(nav_metrics.calmar),
            "net_sharpe": _finite_or_none(nav_metrics.sharpe_annualized),
            "max_drawdown": _finite_or_none(nav_metrics.max_drawdown),
            "trade_count": float(np.count_nonzero(traded)),
            "net_cagr": _finite_or_none(nav_metrics.cagr),
            "total_return": _finite_or_none(nav_metrics.total_return),
            "pessimistic_cost_ratio": _finite_or_none(cost.pessimistic_cost_ratio),
            "zero_fee_info_ratio": _finite_or_none(cost.zero_fee_info_ratio),
            "c_star_one_way_bp": _finite_or_none(cost.c_star_one_way_bp),
        }
        return {
            "period_start": period_start,
            "period_end": period_end,
            "metrics": metrics,
            "short_sample_warning": bool(nav_metrics.short_sample_warning),
            "account_ruined": bool(ruined.size),
        }

    def _write_audit(
        self, result: Mapping[str, Any], sandbox: SandboxExecutionResult, host_detail: str
    ) -> str:
        """Full diagnostics (including strategy stderr) stay in a Zone B internal file."""
        record = {
            "run_id": result["run_id"],
            "cohort_id": result["cohort_id"],
            "candidate_id": result["candidate_id"],
            "isolation": result["isolation"],
            "sandbox_status": sandbox.status,
            "exit_code": sandbox.exit_code,
            "wall_time_sec": sandbox.wall_time_sec,
            "stderr_snippet": sandbox.stderr_snippet,
            "host_detail": host_detail,
            "recorded_at_utc": utc_now(),
        }
        data = json.dumps(record, sort_keys=True, ensure_ascii=False, indent=2).encode("utf-8")
        self._audit_dir.mkdir(parents=True, exist_ok=True)
        path = self._audit_dir / str(result["audit_ref"])
        with open(path, "xb") as fh:
            fh.write(data)
        return _sha256_hex(data)
