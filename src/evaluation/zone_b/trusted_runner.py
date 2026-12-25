"""Zone B Trusted Simulation Runner: frozen strategy code in, host-side accounting out (T2_01).

05 §5 [E1 P0-05] splits protected evaluation into four functions. This module owns the
first two and the trusted registration both of them rely on:

* **Frozen registration.** ``register_frozen_cohort`` records the human-approved cohort
  contract, each candidate's code digest and the release policy digest in the Zone B ledger
  after ``frozen_at`` and before ``evaluation_at``. Every later step resolves the contract
  from this record, never from the caller.
* **Strategy Code** (untrusted, even in Tier B). Before any OOS byte is read the runner checks
  the contract against the registration, the file against the registered digest and the
  clock against ``evaluation_at``, then atomically claims the single evaluation attempt of
  that candidate (a failed or completed attempt is never retried). The code then runs in
  the sandbox on an approved view (``ts``/``symbol``/OHLCV) staged in a private directory
  under the Zone B root, so no Zone A path ever holds the bars, the signals or the logs.
* **Causality.** A vectorised strategy sees the whole view, so the host replays it in fresh
  sandboxes on prefixes and on future-perturbed copies of the view (05 §5 dynamic checks,
  ``evaluation.sandbox.leakage_checks``) and quarantines any run whose past signals move.
* **Trusted Simulation Runner** (this host process). It validates the bars against the
  frozen instruments (one, or a cross-section on one shared grid) and full window coverage
  and owns the market clock, fills, funding, the Stage 3 primary pessimistic cost
  (``perp:stress/robust_1``) and NAV accounting through ``evaluation.simulator``, the same
  simulator Zone A uses: a position decided at bar ``t`` executes at the close of bar
  ``t+1`` and pays the robust cost.

Strategy exceptions, stdout/stderr and replay diagnostics never reach the caller; the result
carries only a fixed redaction token and the detail goes to a Zone B internal audit file.
Each run is appended to the Zone B ledger with the hash of its result.

This does not claim to close every side channel (05 §5): timing, failure *occurrence* and
the aggregate metrics remain information, and the replay checks detect only the leaks the
finite set of cuts exercises.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import math
import os
import platform
import re
import secrets
import shutil
import sqlite3
import stat
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, Literal

import numpy as np
import polars as pl
import yaml
from numpy.typing import NDArray

from core.contracts import SiloId, ZoneId, canonical_json_hash
from core.exceptions import (
    AppendOnlyViolationError,
    HostStartFailedError,
    LookaheadViolationError,
    PolicyViolationError,
    ZoneAccessDeniedError,
)
from core.schemas import CohortContract, LedgerEvent
from core.zones import ZonePaths, assert_zone_boundary
from evaluation.exposure import known_scope_terms, scope_time
from evaluation.funding_coverage import missing_funding
from evaluation.sandbox.docker_runner import (
    STDERR_SNIPPET_CHARS,
    DockerTierARunner,
    SandboxExecutionResult,
    SandboxStatus,
)
from evaluation.sandbox.leakage_checks import (
    _default_cuts,
    audit_strategy_leakage,
    run_future_perturbation_test,
    run_prefix_truncation_test,
)
from evaluation.simulator import (
    epoch_ms,
    gross_leverage_exceeds,
    simulate_target_positions,
    validate_funding,
)
from registry.ledger import AppendOnlyLedger

__all__ = [
    "APPROVED_VIEW_COLUMNS",
    "ATTEMPT_EVENT_TYPE",
    "DECISION_STATISTICS",
    "HISTORY_TABLES",
    "HOST_START_FAILED",
    "ISOLATION_DOCKER",
    "ISOLATION_SUBPROCESS",
    "LEAKAGE_COVERAGE_LIMITS",
    "LOOKAHEAD_COVERAGE_INSUFFICIENT",
    "LOOKAHEAD_REPLAY_ERROR",
    "MAX_ABS_TARGET_POSITION",
    "METRICS_SUMMARY_KEYS",
    "PRIMARY_COST_MODEL",
    "PRIMARY_ENDPOINTS",
    "REDACTED_STRATEGY_ERROR",
    "REGISTRATION_EVENT_TYPE",
    "RELEASABLE_FIELDS",
    "RUN_EVENT_TYPE",
    "SELECTION_RULES",
    "SUPPORTED_ADJUSTMENTS",
    "SUPPORTED_STATISTICS",
    "CodeHashMismatchError",
    "FrozenTerms",
    "Registration",
    "RestrictedSubprocessRunner",
    "ZoneBAuditSink",
    "ZoneBTrustedRunner",
    "exposure_history_pin",
    "exposure_scope_covers_run",
    "frozen_terms",
    "load_registration",
    "recorded_result",
    "register_frozen_cohort",
    "require_registration",
    "require_zone_b_ledger",
    "stamp",
    "system_clock",
    "utc_now",
]

REDACTED_STRATEGY_ERROR: Final = "STRATEGY_RUNTIME_ERROR_REDACTED"
LOOKAHEAD_REPLAY_ERROR: Final = "LOOKAHEAD_REPLAY_INCONSISTENT"
LOOKAHEAD_COVERAGE_INSUFFICIENT: Final = "LOOKAHEAD_COVERAGE_INSUFFICIENT"
HOST_START_FAILED: Final = "HOST_START_FAILED"  # technical: says nothing about the strategy
AUDIT_WRITE_FAILED: Final = "ZONE_B_AUDIT_WRITE_FAILED"
LEAKAGE_COVERAGE_LIMITS: Final = (
    "Finite replay checks exercise positions at or shortly before listed cuts. "
    "Lookahead strictly between cuts can go undetected, so passing does not prove causality."
)
PRIMARY_COST_MODEL: Final = "perp:stress/robust_1"
ISOLATION_DOCKER: Final = "DOCKER_TIER_A"
ISOLATION_SUBPROCESS: Final = "RESTRICTED_SUBPROCESS"
RUN_EVENT_TYPE: Final = "ZONE_B_STRATEGY_RUN"
REGISTRATION_EVENT_TYPE: Final = "ZONE_B_COHORT_REGISTERED"
ATTEMPT_EVENT_TYPE: Final = "ZONE_B_ATTEMPT_CLAIMED"
EVENT_VISIBILITY: Final = "ZONE_B_INTERNAL"
RUNNER_POLICY_VERSION: Final = "zone_b_trusted_runner/2.0"
ENTRY_FUNCTION: Final = "compute_forecast"
SIGNAL_COLUMN: Final = "target_position"
# Unlevered NAV capital base: a target position is a fraction of NAV in [-1, 1].
MAX_ABS_TARGET_POSITION: Final = 1.0
APPROVED_VIEW_COLUMNS: Final = ("ts", "symbol", "open", "high", "low", "close", "volume")
SELECTION_RULES: Final = ("ALL_MEETING_CRITERIA", "BEST_BY_PRIMARY_ENDPOINT")
PRIMARY_ENDPOINTS: Final = ("net_sharpe", "net_calmar")
ECONOMIC_RULE: Final = "CALMAR_OR_SHARPE"
# Every statistic the judge decides on must be pre-registered; trade_count is descriptive.
DECISION_STATISTICS: Final = ("net_calmar", "net_sharpe", "max_drawdown")
SUPPORTED_STATISTICS: Final = (*DECISION_STATISTICS, "trade_count")
METRICS_SUMMARY_KEYS: Final = SUPPORTED_STATISTICS
# Economic thresholds involve no hypothesis-test p-values, so no multiplicity adjustment
# can be applied; any other declared adjustment is unsupported and refused.
SUPPORTED_ADJUSTMENTS: Final = ("NONE",)
CRITERIA_LIMITS: Final = ("min_net_calmar", "min_net_sharpe", "max_drawdown_abs")
CRITERIA_KEYS: Final = frozenset({"economic_rule", *CRITERIA_LIMITS})
RELEASABLE_FIELDS: Final = (
    "cohort_id",
    "candidate_id",
    "evidence_class",
    "decision",
    "metrics_summary",
    "released_at_utc",
)
DEFAULT_LEAKAGE_CUTS: Final = 3
# The simulator metrics a run result carries (the judge checks exactly this set).
_SIMULATION_METRICS: Final = (
    "net_calmar",
    "net_sharpe",
    "max_drawdown",
    "trade_count",
    "net_cagr",
    "total_return",
    "pessimistic_cost_ratio",
    "zero_fee_info_ratio",
    "c_star_one_way_bp",
)
IDENTIFIER: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
_MAX_SOURCE_BYTES: Final = 1024 * 1024
_STDERR_TAIL_BYTES: Final = 16 * 1024
_MAX_TIMEOUT_SEC: Final = 3_600
_MAX_LABEL_CHARS: Final = 200
_SIGNALS_FILE: Final = "signals.parquet"
_META_FILE: Final = "run_meta.json"
_STAGE_DIR: Final = "stage"
_SHA256: Final = re.compile(r"[0-9a-f]{64}")
_TIMESTAMP_FORMAT: Final = "%Y-%m-%dT%H:%M:%S.%fZ"
from core.paths import REPO_ROOT as _REPO_ROOT
from core.paths import SRC_ROOT

_DEFAULT_FACTSHEET: Final = SRC_ROOT / "silos" / "crypto" / "factsheet.yaml"
DEFAULT_RELEASE_POLICY: Final = _REPO_ROOT / "policies" / "release_policy.yaml"
_SIGNAL_ERRORS: Final[tuple[type[BaseException], ...]] = (
    OSError,
    ValueError,
    TypeError,
    pl.exceptions.PolarsError,
    pl.exceptions.PanicException,
    PolicyViolationError,  # raised by _epoch_ms for a malformed 'ts' column
)

Isolation = Literal["DOCKER_TIER_A", "RESTRICTED_SUBPROCESS"]
Clock = Callable[[], datetime]
CutSeedFactory = Callable[[], int]
# Local ledger tables whose history decides exposure; each row carries a monotonic seq_id.
HISTORY_TABLES: Final = (
    "cohorts",
    "record_idempotency",
    "exposures",
    "artifact_refs",
    "cards",
    "runs",
    "verdicts",
    "events",
)
_ANCHOR_TIMES: Final = ("cohort_created_at_utc", "idempotency_created_at_utc")
_ANCHOR_DIGESTS: Final = ("cohort_row_sha256", "ledger_identity_sha256", "history_sha256")
_ANCHOR_KEYS: Final = frozenset({"cohort_seq_id", "history_seq", *_ANCHOR_TIMES, *_ANCHOR_DIGESTS})


def _os_cut_seed() -> int:
    """A fresh secret seed from the OS CSPRNG for one run's randomized replay cuts."""
    return secrets.randbits(64)


class CodeHashMismatchError(PolicyViolationError):
    """The strategy code differs from the human-approved frozen snapshot."""


class _ReplayFailedError(Exception):
    """A causality replay run produced no usable signals (internal to the runner)."""


# --------------------------------------------------------------------------------------
# time, hashing and Zone B guards (shared with the judge and the release filter)
# --------------------------------------------------------------------------------------


def system_clock() -> datetime:
    return datetime.now(UTC)


def stamp(moment: datetime) -> str:
    if moment.tzinfo is None:
        raise PolicyViolationError("Zone B clocks must return timezone-aware datetimes")
    return moment.astimezone(UTC).strftime(_TIMESTAMP_FORMAT)


def utc_now() -> str:
    return stamp(system_clock())


def parse_utc(value: object, label: str) -> datetime:
    if not isinstance(value, str):
        raise PolicyViolationError(f"{label} must be an ISO 8601 UTC string")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise PolicyViolationError(f"{label} is not ISO 8601") from None
    if parsed.tzinfo is None or parsed.utcoffset() != UTC.utcoffset(None):
        raise PolicyViolationError(f"{label} must be in UTC")
    return parsed.astimezone(UTC)


def _ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


def _norm(path: Path) -> str:
    return os.path.normcase(str(Path(path).resolve(strict=False)))


def _within(child: str, parent: str) -> bool:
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


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _is_redirect(st: os.stat_result) -> bool:
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & reparse)


def _lexical(path: Path) -> str:
    return os.path.normcase(os.path.abspath(path))


def _assert_zone_b_private(path: Path, zone_map: dict[ZoneId, ZonePaths]) -> None:
    paths = zone_map[ZoneId.ZONE_B]
    for normalize in (_lexical, _norm):
        target = normalize(path)
        if not _within(target, normalize(paths.root)):
            raise ZoneAccessDeniedError("private filesystem path is outside Zone B")
        for zone in (ZoneId.ZONE_A, ZoneId.ZONE_C):
            if _within(target, normalize(zone_map[zone].root)):
                raise ZoneAccessDeniedError("private filesystem path overlaps Zone A or C")
        for protected in (paths.sealed_vault, paths.vault_dir, paths.secrets_dir):
            if protected is not None and _within(target, normalize(protected)):
                raise ZoneAccessDeniedError("private filesystem path overlaps the vault or secrets")
    assert_zone_boundary(ZoneId.ZONE_B, path, zone_map)


class ZoneBAuditSink:
    """Write audit records through a fixed, verified private directory chain."""

    def __init__(
        self,
        *,
        zone_b_paths: ZonePaths,
        zone_map: Mapping[ZoneId, ZonePaths],
        relative: tuple[str, ...],
    ) -> None:
        if (
            not isinstance(zone_b_paths, ZonePaths)
            or zone_b_paths.zone is not ZoneId.ZONE_B
            or set(zone_map) != set(ZoneId)
        ):
            raise ZoneAccessDeniedError("the audit sink needs the complete Zone B layout")
        mapped = zone_map[ZoneId.ZONE_B]
        try:
            if (
                not isinstance(mapped, ZonePaths)
                or mapped.zone is not ZoneId.ZONE_B
                or any(
                    normalize(left) != normalize(right)
                    for left, right in (
                        (mapped.root, zone_b_paths.root),
                        (mapped.ledger_db, zone_b_paths.ledger_db),
                    )
                    for normalize in (_lexical, _norm)
                )
            ):
                raise ZoneAccessDeniedError("the audit sink layout disagrees with Zone B")
        except (OSError, RuntimeError) as exc:
            raise ZoneAccessDeniedError("cannot resolve the Zone B audit layout") from exc
        if not relative or any(
            not part or part in (".", "..") or re.fullmatch(r"[a-zA-Z0-9_.-]+", part) is None
            for part in relative
        ):
            raise ZoneAccessDeniedError("the audit sink requires relative directory components")
        layout = dict(zone_map)
        layout[ZoneId.ZONE_B] = zone_b_paths
        leaf = Path(os.path.abspath(zone_b_paths.root))
        chain = [leaf]
        for component in relative:
            leaf /= component
            chain.append(leaf)
        try:
            self._identities = tuple(
                (path, self._prepare_directory(path, layout)) for path in chain
            )
            self._leaf = leaf.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise ZoneAccessDeniedError("cannot prepare the Zone B audit directory") from exc

    @staticmethod
    def _prepare_directory(path: Path, layout: dict[ZoneId, ZonePaths]) -> tuple[int, int]:
        try:
            state = os.lstat(path)
        except FileNotFoundError:
            _assert_zone_b_private(path, layout)
            try:
                path.mkdir(mode=0o700)
            except FileExistsError:
                # Another sink may have created this same component.
                pass
            state = os.lstat(path)
        if _is_redirect(state) or not stat.S_ISDIR(state.st_mode):
            raise ZoneAccessDeniedError("redirected or non-directory audit path")
        _assert_zone_b_private(path, layout)
        _assert_zone_b_private(path.resolve(strict=True), layout)
        return state.st_dev, state.st_ino

    def _verify_directories(self) -> None:
        for path, identity in self._identities:
            state = os.lstat(path)
            if (
                _is_redirect(state)
                or not stat.S_ISDIR(state.st_mode)
                or (state.st_dev, state.st_ino) != identity
            ):
                raise ZoneAccessDeniedError("Zone B audit directory changed")

    def write_json(self, payload: Mapping[str, Any]) -> str:
        data = json.dumps(
            dict(payload),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        flags |= getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            self._verify_directories()
            descriptor = os.open(self._leaf / f"{uuid.uuid4().hex}.json", flags, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(data)
        except OSError as exc:
            raise ZoneAccessDeniedError("cannot write the Zone B audit record") from exc
        return _sha256_hex(data)


def _read_regular(path: Path, label: str) -> bytes:
    """Bytes of a regular file that is not a link or reparse point."""
    try:
        st = os.lstat(path)
    except OSError:
        raise PolicyViolationError(f"{label} is missing or unreadable: {path}") from None
    if _is_redirect(st) or not stat.S_ISREG(st.st_mode):
        raise PolicyViolationError(f"{label} must be a regular file: {path}")
    if st.st_size > _MAX_SOURCE_BYTES:
        raise PolicyViolationError(f"{label} exceeds {_MAX_SOURCE_BYTES} bytes: {path}")
    return Path(path).read_bytes()


def _label(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > _MAX_LABEL_CHARS:
        raise PolicyViolationError(f"{name} must be a non-blank string of at most 200 chars")
    return value


def _real(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PolicyViolationError(f"{label} must be a real number")
    result = float(value)
    if not math.isfinite(result):
        raise PolicyViolationError(f"{label} must be finite")
    return result


# --------------------------------------------------------------------------------------
# frozen cohort contract (every supported term is validated; anything else fails closed)
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class FrozenTerms:
    """The validated, supported evaluation terms of one frozen cohort contract."""

    cohort: CohortContract
    contract_sha256: str
    campaign_id: str
    silo: SiloId
    symbol: str  # symbols[0], kept for single-instrument callers
    symbols: tuple[str, ...]  # every frozen instrument (A1: one, A3: a cross-section)
    tick_bp: float
    window_start: datetime
    window_end: datetime
    evaluation_at: datetime
    frozen_at: datetime
    release_at: datetime | None
    selection_rule: str
    endpoint: str
    min_calmar: float
    min_sharpe: float
    max_drawdown: float


def frozen_terms(cohort: CohortContract) -> FrozenTerms:
    if not isinstance(cohort, CohortContract):
        raise TypeError("cohort must be a CohortContract")
    cohort = CohortContract.model_validate(cohort.model_dump(mode="python"))
    ids = [cohort.cohort_id, *cohort.candidate_ids]
    if any(IDENTIFIER.fullmatch(value) is None for value in ids):
        raise PolicyViolationError("cohort and candidate ids must be plain identifiers")
    if not cohort.candidate_ids or len(set(cohort.candidate_ids)) != len(cohort.candidate_ids):
        raise PolicyViolationError("cohort candidate_ids must be non-empty and unique")
    if cohort.selection_rule not in SELECTION_RULES:
        raise PolicyViolationError(
            f"cohort selection_rule {cohort.selection_rule!r} is not one of {SELECTION_RULES}"
        )
    if cohort.primary_endpoint not in PRIMARY_ENDPOINTS:
        raise PolicyViolationError(
            f"cohort primary_endpoint {cohort.primary_endpoint!r} is not one of {PRIMARY_ENDPOINTS}"
        )
    statistics = cohort.statistics
    if len(set(statistics)) != len(statistics) or not set(statistics) <= set(SUPPORTED_STATISTICS):
        raise PolicyViolationError(
            f"cohort statistics must be unique entries of {SUPPORTED_STATISTICS}"
        )
    needed = {*DECISION_STATISTICS, cohort.primary_endpoint}
    if not needed <= set(statistics):
        raise PolicyViolationError(
            f"cohort statistics must pre-register every decision metric {sorted(needed)}"
        )
    if cohort.adjustment not in SUPPORTED_ADJUSTMENTS or cohort.alpha_allocation:
        raise PolicyViolationError(
            f"cohort adjustment must be one of {SUPPORTED_ADJUSTMENTS} with no alpha_allocation"
        )
    if cohort.interim_evaluation or cohort.sequential_procedure is not None:
        raise PolicyViolationError("interim (sequential) cohort evaluation is not supported")
    if cohort.test_count < len(cohort.candidate_ids):
        raise PolicyViolationError("cohort test_count is below its number of candidates")
    if len(set(cohort.release_fields)) != len(cohort.release_fields) or not set(
        cohort.release_fields
    ) <= set(RELEASABLE_FIELDS):
        raise PolicyViolationError(
            f"cohort release_fields must be unique entries of {RELEASABLE_FIELDS}"
        )
    criteria = cohort.criteria
    if set(criteria) != CRITERIA_KEYS:
        raise PolicyViolationError(
            f"cohort criteria must pre-register exactly {sorted(CRITERIA_KEYS)}; "
            f"got {sorted(criteria)}"
        )
    if criteria["economic_rule"] != ECONOMIC_RULE:
        raise PolicyViolationError(f"cohort criteria.economic_rule must be {ECONOMIC_RULE!r}")
    limits = {key: _real(criteria[key], f"criteria.{key}") for key in CRITERIA_LIMITS}
    if limits["max_drawdown_abs"] < 0:
        raise PolicyViolationError("criteria.max_drawdown_abs must be non-negative")

    scope = cohort.evidence_scope
    campaign = scope.get("campaign_id")
    if not isinstance(campaign, str) or not campaign.strip():
        raise PolicyViolationError("cohort evidence_scope.campaign_id is required")
    try:
        silo = SiloId(scope.get("silo"))
    except ValueError:
        raise PolicyViolationError("cohort evidence_scope.silo must be a SiloId") from None
    raw_symbols = scope.get("symbols")
    symbols = (
        [s for s in raw_symbols if isinstance(s, str)] if isinstance(raw_symbols, list) else []
    )
    if (
        not isinstance(raw_symbols, list)
        or not symbols
        or len(symbols) != len(raw_symbols)
        or any(IDENTIFIER.fullmatch(s) is None for s in symbols)
        or len({s.casefold() for s in symbols}) != len(symbols)
    ):
        raise PolicyViolationError(
            "cohort evidence_scope.symbols must be a non-empty list of unique instrument ids"
        )

    basis = cohort.cost_basis
    if basis.get("cost_model") != PRIMARY_COST_MODEL:
        raise PolicyViolationError(
            f"Zone B evaluation uses the Stage 3 primary pessimistic cost "
            f"{PRIMARY_COST_MODEL!r}; cohort cost_basis names {basis.get('cost_model')!r}"
        )
    tick = _real(basis.get("tick_bp"), "cohort cost_basis.tick_bp")
    if tick < 0:
        raise PolicyViolationError("cohort cost_basis.tick_bp must be non-negative")

    window = cohort.evaluation_window
    start = parse_utc(window.get("start_utc"), "evaluation_window.start_utc")
    end = parse_utc(window.get("end_utc"), "evaluation_window.end_utc")
    evaluation_at = parse_utc(cohort.evaluation_at, "evaluation_at")
    frozen_at = parse_utc(cohort.frozen_at, "frozen_at")
    release_at = None if cohort.release_at is None else parse_utc(cohort.release_at, "release_at")
    if end <= start:
        raise PolicyViolationError("cohort evaluation_window must end after it starts")
    if evaluation_at < end:
        raise PolicyViolationError("cohort evaluation_at precedes the end of its window")
    if frozen_at > evaluation_at:
        raise PolicyViolationError("cohort frozen_at is after its evaluation_at")
    if release_at is not None and release_at < evaluation_at:
        raise PolicyViolationError("cohort release_at precedes its evaluation_at")
    return FrozenTerms(
        cohort=cohort,
        contract_sha256=canonical_json_hash(cohort),
        campaign_id=campaign,
        silo=silo,
        symbol=symbols[0],
        symbols=tuple(symbols),
        tick_bp=tick,
        window_start=start,
        window_end=end,
        evaluation_at=evaluation_at,
        frozen_at=frozen_at,
        release_at=release_at,
        selection_rule=cohort.selection_rule,
        endpoint=cohort.primary_endpoint,
        min_calmar=limits["min_net_calmar"],
        min_sharpe=limits["min_net_sharpe"],
        max_drawdown=limits["max_drawdown_abs"],
    )


# --------------------------------------------------------------------------------------
# trusted registration and attempt claims (Zone B ledger)
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Registration:
    terms: FrozenTerms
    code_sha256: dict[str, str]
    release_policy_sha256: str
    approved_by: str
    registered_at: datetime
    # Zone A exposure ledger pinned at registration (absent for unpinned registrations).
    exposure_ledger_path: str | None = None
    exposure_cohort_anchor: dict[str, Any] | None = None


def exposure_scope_covers_run(terms: FrozenTerms) -> bool:
    """Whether the exposure scope names every evaluated instrument and spans the whole window.

    Exposure checks compare the scope's ``instruments``/``markets`` and ``start_utc``/
    ``end_utc``; the run evaluates every one of ``symbols`` over ``evaluation_window``. A
    scope missing any evaluated instrument or covering a narrower interval would make those
    checks miss evaluated observations, so independence requires it to cover them all.
    """
    scope = terms.cohort.evidence_scope
    start = scope_time(scope.get("start_utc"))
    end = scope_time(scope.get("end_utc"), end=True)
    instruments = known_scope_terms(scope.get("instruments"))
    return (
        all(symbol.casefold() in instruments for symbol in terms.symbols)
        and bool(known_scope_terms(scope.get("markets")))
        and start is not None
        and end is not None
        and start <= terms.window_start
        and terms.window_end <= end
    )


def exposure_history_pin(
    connection: sqlite3.Connection, high_water: Mapping[str, int] | None = None
) -> dict[str, Any]:
    """Digest of the ledger identity and of every history row up to the high-water marks.

    Without ``high_water`` the current maxima are pinned. Later appends stay outside the
    digest, but a different database at the same path (another identity row or any other
    row up to the marks) yields a different digest.
    """
    identity = connection.execute("SELECT * FROM ledger_identity WHERE singleton = 1").fetchall()
    if len(identity) != 1:
        raise PolicyViolationError("the exposure ledger has no single identity row")
    marks: dict[str, int] = {}
    digest = hashlib.sha256()
    for table in HISTORY_TABLES:
        if high_water is None:
            (mark,) = connection.execute(f"SELECT COALESCE(MAX(seq_id), 0) FROM {table}").fetchone()
        else:
            mark = high_water[table]
        marks[table] = int(mark)
        rows = connection.execute(
            f"SELECT * FROM {table} WHERE seq_id <= ? ORDER BY seq_id", (marks[table],)
        )
        for row in rows:
            digest.update(f"{table}:{canonical_json_hash(dict(row))}\n".encode())
    return {
        "ledger_identity_sha256": canonical_json_hash(dict(identity[0])),
        "history_seq": marks,
        "history_sha256": digest.hexdigest(),
    }


def _exposure_cohort_anchor(
    exposure_ledger: AppendOnlyLedger, terms: FrozenTerms
) -> dict[str, Any]:
    """Anchor the local cohort pre-registration and the ledger history it relies on."""
    if not isinstance(exposure_ledger, AppendOnlyLedger):
        raise TypeError("exposure_ledger must be an AppendOnlyLedger")
    if exposure_ledger.zone is not ZoneId.ZONE_A:
        raise ZoneAccessDeniedError(
            f"zone_mismatch: the exposure ledger must be a ZONE_A ledger, "
            f"not {exposure_ledger.zone.value}"
        )
    if not exposure_scope_covers_run(terms):
        raise PolicyViolationError(
            "cohort evidence_scope must name the evaluated instrument and span the whole "
            "evaluation_window to pin an exposure ledger"
        )
    cohort_id = terms.cohort.cohort_id
    with exposure_ledger._reader() as connection:
        cohorts = connection.execute(
            "SELECT * FROM cohorts WHERE cohort_id = ?", (cohort_id,)
        ).fetchall()
        idempotency = connection.execute(
            "SELECT * FROM record_idempotency WHERE table_name = ? AND idempotency_key = ?",
            ("cohorts", cohort_id),
        ).fetchall()
        history = exposure_history_pin(connection)
    if len(cohorts) != 1:
        raise PolicyViolationError(
            f"cohort {cohort_id!r} has no single local pre-registration in the exposure ledger"
        )
    cohort_row = dict(cohorts[0])
    policy_hash = json.loads(cohort_row["payload_json"]).get("policy_hash")
    local_scope = json.loads(cohort_row["evidence_scope_json"])
    if policy_hash != terms.contract_sha256 or canonical_json_hash(
        local_scope
    ) != canonical_json_hash(terms.cohort.evidence_scope):
        raise PolicyViolationError(
            f"cohort {cohort_id!r} local pre-registration differs from the frozen contract"
        )
    if len(idempotency) != 1:
        raise PolicyViolationError(
            f"cohort {cohort_id!r} local pre-registration has no single idempotency record"
        )
    idem_row = dict(idempotency[0])
    if idem_row["row_seq_id"] != cohort_row["seq_id"]:
        raise PolicyViolationError(
            f"cohort {cohort_id!r} idempotency record names another pre-registration row"
        )
    anchor = {
        "cohort_seq_id": int(cohort_row["seq_id"]),
        "cohort_created_at_utc": str(cohort_row["created_at_utc"]),
        "idempotency_created_at_utc": str(idem_row["created_at_utc"]),
        "cohort_row_sha256": canonical_json_hash(cohort_row),
        **history,
    }
    return _restored_anchor(anchor, cohort_id)


def _restored_anchor(value: object, cohort_id: str) -> dict[str, Any]:
    """The anchor, only if every field has its exact format (fails closed otherwise)."""
    malformed = PolicyViolationError(f"cohort {cohort_id!r} exposure anchor is malformed")
    if not isinstance(value, dict) or set(value) != _ANCHOR_KEYS:
        raise malformed
    seq_id, marks = value["cohort_seq_id"], value["history_seq"]
    if (
        type(seq_id) is not int
        or seq_id < 1
        or not isinstance(marks, dict)
        or set(marks) != set(HISTORY_TABLES)
        or any(type(mark) is not int or mark < 0 for mark in marks.values())
        or seq_id > marks["cohorts"]
        or any(
            type(value[key]) is not str or _SHA256.fullmatch(value[key]) is None
            for key in _ANCHOR_DIGESTS
        )
    ):
        raise malformed
    for key in _ANCHOR_TIMES:
        try:
            parse_utc(value[key], key)
        except PolicyViolationError:
            raise malformed from None
    return {**value, "history_seq": dict(marks)}


def zone_b_event(
    event_type: str,
    *,
    node_id: str,
    campaign_id: str,
    silo: SiloId,
    spec_hash: str,
    actor: str,
    timestamp: str,
    payload: dict[str, Any],
    idempotency_key: str,
    correlation_id: str | None = None,
    policy_version: str = RUNNER_POLICY_VERSION,
) -> LedgerEvent:
    return LedgerEvent(
        event_id="zbev_" + canonical_json_hash({"event_type": event_type, **payload}),
        event_type=event_type,
        timestamp=timestamp,
        actor=actor,
        node_id=node_id,
        campaign_id=campaign_id,
        silo=silo,
        spec_hash=spec_hash,
        policy_version=policy_version,
        visibility=EVENT_VISIBILITY,
        correlation_id=correlation_id,
        idempotency_key=idempotency_key,
        payload=payload,
    )


def register_frozen_cohort(
    zone_b_ledger: AppendOnlyLedger,
    cohort: CohortContract,
    *,
    code_sha256: Mapping[str, str],
    approved_by: str,
    release_policy_path: Path = DEFAULT_RELEASE_POLICY,
    clock: Clock = system_clock,
    exposure_ledger: AppendOnlyLedger | None = None,
) -> Registration:
    """Record the human-approved frozen contract, code digests and release policy digest.

    Registration must happen at or after ``frozen_at`` and strictly before
    ``evaluation_at``. A cohort id is registered once: the same terms are idempotent,
    different terms are refused. With ``exposure_ledger`` (Zone A) the registration also
    pins that ledger's file and the cohort's local pre-registration row, so the judge can
    later refuse an exposure binding resolved from any other ledger or row.
    """
    ledger = require_zone_b_ledger(zone_b_ledger)
    terms = frozen_terms(cohort)
    approver = _label(approved_by, "approved_by")
    if not isinstance(code_sha256, Mapping) or set(code_sha256) != set(terms.cohort.candidate_ids):
        raise PolicyViolationError("code_sha256 must name exactly the cohort's candidates")
    digests = {str(k): v for k, v in sorted(code_sha256.items())}
    if any(not isinstance(v, str) or _SHA256.fullmatch(v) is None for v in digests.values()):
        raise PolicyViolationError("code digests must be lowercase hex SHA-256 values")
    policy_sha = _sha256_hex(_read_regular(Path(release_policy_path), "release policy"))
    now = clock()
    if now < terms.frozen_at:
        raise PolicyViolationError("a cohort cannot be registered before its frozen_at")
    if now >= terms.evaluation_at:
        raise PolicyViolationError("a cohort must be registered before its evaluation_at")
    payload: dict[str, Any] = {
        "cohort_id": terms.cohort.cohort_id,
        "contract": terms.cohort.model_dump(mode="json", exclude_none=False),
        "contract_sha256": terms.contract_sha256,
        "code_sha256": dict(digests),
        "release_policy_sha256": policy_sha,
        "approved_by": approver,
    }
    if exposure_ledger is not None:
        payload["exposure_cohort_anchor"] = _exposure_cohort_anchor(exposure_ledger, terms)
        payload["exposure_ledger_path"] = _norm(exposure_ledger.db_path)
    try:
        ledger.append_event(
            zone_b_event(
                REGISTRATION_EVENT_TYPE,
                node_id=terms.cohort.cohort_id,
                campaign_id=terms.campaign_id,
                silo=terms.silo,
                spec_hash=terms.contract_sha256,
                actor="zone_b.freeze_registration",
                timestamp=stamp(now),
                payload=payload,
                idempotency_key=f"{REGISTRATION_EVENT_TYPE}:{terms.cohort.cohort_id}",
            )
        )
    except AppendOnlyViolationError:
        raise PolicyViolationError(
            f"cohort {terms.cohort.cohort_id!r} is already registered with other terms"
        ) from None
    return require_registration(ledger, terms.cohort)


def load_registration(ledger: AppendOnlyLedger, cohort_id: str) -> Registration | None:
    rows = ledger.query_events(
        table="events", filters={"event_type": REGISTRATION_EVENT_TYPE, "node_id": cohort_id}
    )
    if not rows:
        return None
    if len(rows) != 1:
        raise PolicyViolationError(f"cohort {cohort_id!r} has conflicting registrations")
    payload = json.loads(rows[0]["payload_json"])
    terms = frozen_terms(CohortContract.model_validate(payload["contract"]))
    if terms.contract_sha256 != payload["contract_sha256"] or terms.cohort.cohort_id != cohort_id:
        raise PolicyViolationError(f"cohort {cohort_id!r} registration is inconsistent")
    ledger_path: str | None = None
    anchor: dict[str, Any] | None = None
    pinned = "exposure_ledger_path" in payload
    if pinned != ("exposure_cohort_anchor" in payload):
        raise PolicyViolationError(f"cohort {cohort_id!r} exposure ledger pin is malformed")
    if pinned:  # both keys present: neither may be null or malformed
        ledger_path = payload["exposure_ledger_path"]
        if (
            not isinstance(ledger_path, str)
            or not ledger_path.strip()
            or ledger_path != ledger_path.strip()
            # A fully qualified path: on Windows a drive-less rooted path (\foo\bar) or an
            # incomplete UNC path (\\server, \\server\) is not absolute.
            or not Path(ledger_path).is_absolute()
        ):
            raise PolicyViolationError(f"cohort {cohort_id!r} exposure ledger pin is malformed")
        anchor = _restored_anchor(payload["exposure_cohort_anchor"], cohort_id)
    return Registration(
        terms=terms,
        code_sha256=dict(payload["code_sha256"]),
        release_policy_sha256=str(payload["release_policy_sha256"]),
        approved_by=str(payload["approved_by"]),
        registered_at=parse_utc(rows[0]["event_timestamp_utc"], "registration timestamp"),
        exposure_ledger_path=ledger_path,
        exposure_cohort_anchor=anchor,
    )


def require_registration(ledger: AppendOnlyLedger, cohort: CohortContract) -> Registration:
    """The registration of ``cohort``; its contract must be exactly the registered one."""
    if not isinstance(cohort, CohortContract):
        raise TypeError("cohort must be a CohortContract")
    registration = load_registration(ledger, cohort.cohort_id)
    if registration is None:
        raise PolicyViolationError(
            f"cohort {cohort.cohort_id!r} has no registered frozen contract in Zone B"
        )
    if canonical_json_hash(cohort) != registration.terms.contract_sha256:
        raise PolicyViolationError("cohort contract is not the registered frozen contract")
    return registration


def _attempt_node(cohort_id: str, candidate_id: str) -> str:
    return f"{cohort_id}/{candidate_id}"


def _claim_attempt(
    ledger: AppendOnlyLedger,
    registration: Registration,
    candidate_id: str,
    run_id: str,
    moment: datetime,
) -> None:
    """Atomically claim the single evaluation attempt of a candidate (no retries).

    The ledger writes under an exclusive lock with a unique idempotency key; a second
    claim carries a different run id, so it is refused even when two claims race.
    """
    terms = registration.terms
    node = _attempt_node(terms.cohort.cohort_id, candidate_id)
    payload: dict[str, Any] = {
        "cohort_id": terms.cohort.cohort_id,
        "candidate_id": candidate_id,
        "run_id": run_id,
        "strategy_sha256": registration.code_sha256[candidate_id],
        "contract_sha256": terms.contract_sha256,
    }
    try:
        ledger.append_event(
            zone_b_event(
                ATTEMPT_EVENT_TYPE,
                node_id=node,
                campaign_id=terms.campaign_id,
                silo=terms.silo,
                spec_hash=registration.code_sha256[candidate_id],
                actor="zone_b.trusted_runner",
                timestamp=stamp(moment),
                payload=payload,
                idempotency_key=f"{ATTEMPT_EVENT_TYPE}:{node}",
                correlation_id=terms.cohort.cohort_id,
            )
        )
    except AppendOnlyViolationError:
        raise _attempt_used(terms.cohort.cohort_id, candidate_id) from None


def _attempt_used(cohort_id: str, candidate_id: str) -> PolicyViolationError:
    return PolicyViolationError(
        f"candidate {candidate_id!r} of cohort {cohort_id!r} already used its "
        "single evaluation attempt; a re-run needs a new cohort"
    )


def claimed_run_id(ledger: AppendOnlyLedger, cohort_id: str, candidate_id: str) -> str | None:
    rows = ledger.query_events(
        table="events",
        filters={
            "event_type": ATTEMPT_EVENT_TYPE,
            "node_id": _attempt_node(cohort_id, candidate_id),
        },
    )
    if len(rows) != 1:
        return None
    run_id = json.loads(rows[0]["payload_json"]).get("run_id")
    return run_id if isinstance(run_id, str) else None


def recorded_result(
    ledger: AppendOnlyLedger, cohort_id: str, candidate_id: str
) -> dict[str, Any] | None:
    """The result of the candidate's finished run; ``None`` if there is none on record.

    Runs recorded before results were kept have only its hash. The judge checks that hash.
    """
    run_id = claimed_run_id(ledger, cohort_id, candidate_id)
    if run_id is None:
        return None
    rows = ledger.query_events(
        table="events", filters={"event_type": RUN_EVENT_TYPE, "node_id": run_id}
    )
    result = json.loads(rows[0]["payload_json"]).get("result") if len(rows) == 1 else None
    return result if isinstance(result, dict) else None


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
        "leakage_coverage": result["leakage_coverage"],
        "audit_ref": result["audit_ref"],
        "audit_sha256": audit_sha256,
        # The run is never repeated, so a judge interrupted after it needs the result itself.
        "result": dict(result),
    }
    return zone_b_event(
        RUN_EVENT_TYPE,
        node_id=str(result["run_id"]),
        campaign_id=str(result["campaign_id"]),
        silo=SiloId(result["silo"]),
        spec_hash=str(result["strategy_sha256"]),
        actor="zone_b.trusted_runner",
        timestamp=utc_now(),
        payload=payload,
        idempotency_key=f"{RUN_EVENT_TYPE}:{result['run_id']}",
        correlation_id=str(result["cohort_id"]),
    )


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
# Tell the parent that the strategy starts now, then give up the pipe: nothing the strategy
# does can take this back.
os.write(1, b"1")
null = os.open(os.devnull, os.O_WRONLY)
os.dup2(null, 1)
os.close(null)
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

    Same output contract as the Tier A sandbox (``signals.parquet`` + ``run_meta.json``;
    stdout discarded; stderr kept as a bounded tail for the internal audit log). A child that
    ends before the harness reaches the strategy is a host start failure, whatever its exit
    code; afterwards no exit code is one, because the strategy could choose it. The child's
    working directory and stderr file live in the caller's private ``scratch_dir``. It
    provides no network, filesystem or resource isolation, so the Trusted Judge never
    accepts its results as evidence (``NON_ISOLATED_EXECUTION``).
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
        self,
        *,
        data_dir: Path,
        strategy_file: Path,
        spec_file: Path,
        output_dir: Path,
        scratch_dir: Path,
    ) -> SandboxExecutionResult:
        started = time.monotonic()
        bars = Path(data_dir) / "bars.parquet"
        for path in (bars, Path(strategy_file), Path(spec_file)):
            if not path.is_file():
                raise PolicyViolationError(f"sandbox input is missing: {path.name}")
        if any(Path(output_dir).iterdir()) or any(Path(scratch_dir).iterdir()):
            raise PolicyViolationError("output_dir and scratch_dir must be empty before a run")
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
        stderr_path = Path(scratch_dir) / "stderr.log"
        with open(stderr_path, "xb") as stderr:
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=stderr,
                    env={},
                    cwd=scratch_dir,
                )
            except OSError as exc:
                wall, reason = time.monotonic() - started, f"cannot start the process: {exc}"
                return SandboxExecutionResult("RUNTIME_ERROR", None, wall, -1, reason, True)
            returncode: int | None
            try:
                began, _ = proc.communicate(timeout=self.timeout_sec)
                returncode = proc.returncode
            except subprocess.TimeoutExpired:
                proc.kill()
                began, _ = proc.communicate()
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
        exit_code = -1 if returncode is None else returncode
        return SandboxExecutionResult(status, None, wall, exit_code, snippet, not began)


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
# market data view
# --------------------------------------------------------------------------------------


def _resolve_candidate(cohort: CohortContract, candidate_id: str | None) -> str:
    if candidate_id is None:
        if len(cohort.candidate_ids) != 1:
            raise PolicyViolationError(
                "candidate_id is required when the cohort registers several candidates"
            )
        return cohort.candidate_ids[0]
    if not isinstance(candidate_id, str) or candidate_id not in cohort.candidate_ids:
        raise PolicyViolationError("candidate_id is not registered in this cohort")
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


def _epoch_ms(series: pl.Series, label: str) -> NDArray[np.int64]:
    """Lossless epoch ms (sub-millisecond ``Datetime`` values are refused, not truncated)."""
    try:
        return epoch_ms(series, label)
    except ValueError as exc:
        raise PolicyViolationError(str(exc)) from None


def _raw_target_dtype_error(signals: pl.DataFrame) -> str | None:
    """Why the strategy's raw ``target_position`` dtype is refused, checked before any cast."""
    dtype = signals.schema[SIGNAL_COLUMN]
    if dtype == pl.Boolean or not dtype.is_numeric():
        return f"target_position must be a real numeric column, not {dtype}"
    return None


@dataclass(frozen=True)
class _DeclaredGrid:
    """The declared bar grid ``start + k * step`` (``k >= 0``) up to ``end``, inclusive.

    Funding is aligned to it before the evaluation attempt is claimed, without reading
    protected bars; the loaded bars must later be exactly this grid. Membership is checked
    arithmetically, so a small step never materializes a large array.
    """

    start: int
    end: int
    step: int

    def contains_all(self, ts_ms: NDArray[np.int64]) -> bool:
        on_step = (ts_ms - self.start) % self.step == 0
        return bool(np.all((ts_ms >= self.start) & (ts_ms <= self.end) & on_step))

    def equals(self, grid_ts: NDArray[np.int64]) -> bool:
        return (
            grid_ts.size > 0
            and int(grid_ts[0]) == self.start
            and bool(np.all(np.diff(grid_ts) == self.step))
            and int(grid_ts[-1]) <= self.end < int(grid_ts[-1]) + self.step
        )


def _declared_grid(terms: FrozenTerms, bar_interval_ms: object) -> _DeclaredGrid:
    """The grid ``window_start + k * bar_interval_ms <= window_end`` (``k >= 0``).

    A trailing partial interval is allowed (the last bar starts at or before
    ``window_end``, so a window ending at ``23:59:59Z`` keeps its last hourly bar), but the
    grid must hold at least the two bars an evaluation needs: ``window_start +
    bar_interval_ms <= window_end``. Checked before the attempt is claimed and before any
    OOS byte is read.
    """
    if (
        isinstance(bar_interval_ms, bool)
        or not isinstance(bar_interval_ms, int)
        or bar_interval_ms <= 0
    ):
        raise PolicyViolationError("funding needs a positive integer bar_interval_ms")
    start, end = _ms(terms.window_start), _ms(terms.window_end)
    if start + bar_interval_ms > end:
        raise PolicyViolationError(
            "bar_interval_ms leaves fewer than two bars in the cohort evaluation_window"
        )
    return _DeclaredGrid(start, end, bar_interval_ms)


@dataclass(frozen=True)
class _View:
    """The approved view and its keys.

    ``frame`` holds one row per ``(ts, symbol)``: in input order for a single instrument
    (already strictly increasing), sorted by ``(ts, symbol)`` for a cross-section. ``row_ts``
    and ``row_symbols`` are its per-row keys (``row_symbols`` is ``None`` for one instrument,
    whose strategy output needs no ``symbol`` column) and ``grid_ts`` its shared timestamps.
    """

    frame: pl.DataFrame
    row_ts: NDArray[np.int64]
    row_symbols: tuple[str, ...] | None
    grid_ts: NDArray[np.int64]


def _approved_view(bars: object, terms: FrozenTerms) -> _View:
    """Validate the bars against the frozen instruments and window, then cut the view."""
    if not isinstance(bars, pl.DataFrame):
        raise PolicyViolationError("oos_bars_loader must return a polars DataFrame")
    missing = [c for c in ("ts", "symbol", "close") if c not in bars.columns]
    if missing:
        raise PolicyViolationError(f"OOS bars are missing required columns {missing}")
    if bars.height < 2 * len(terms.symbols):
        raise PolicyViolationError("OOS evaluation needs at least two bars")
    symbols = bars["symbol"]
    if (
        symbols.dtype != pl.String
        or symbols.null_count()
        or set(symbols.unique().to_list()) != set(terms.symbols)
    ):
        raise PolicyViolationError("OOS bars are not the frozen instrument of the cohort")
    row_ts = _epoch_ms(bars["ts"], "OOS bars")
    names = np.asarray(symbols.to_list(), dtype=np.str_)
    grid: NDArray[np.int64] | None = None
    for symbol in terms.symbols:
        own = row_ts[names == symbol]  # this instrument's bars in input order
        if np.any(np.diff(own) <= 0):
            raise PolicyViolationError("OOS bar timestamps must be strictly increasing")
        if grid is None:
            grid = own
        elif not np.array_equal(own, grid):
            raise PolicyViolationError("OOS bars of every symbol must share one timestamp grid")
    if grid is None or grid.size < 2:
        raise PolicyViolationError("OOS evaluation needs at least two bars")
    ts = grid
    steps = np.diff(ts)
    if np.any(steps <= 0):
        raise PolicyViolationError("OOS bar timestamps must be strictly increasing")
    if np.any(steps != steps[0]):
        raise PolicyViolationError("OOS bars must lie on a regular grid without gaps")
    step = int(steps[0])
    start, end = _ms(terms.window_start), _ms(terms.window_end)
    if int(ts[0]) < start or int(ts[-1]) > end:
        raise PolicyViolationError("OOS bars fall outside the cohort evaluation_window")
    if int(ts[0]) - start >= step or end - int(ts[-1]) >= step:
        raise PolicyViolationError("OOS bars do not cover the whole cohort evaluation_window")
    try:
        close = bars["close"].cast(pl.Float64, strict=True)
    except pl.exceptions.PolarsError:
        raise PolicyViolationError("OOS bar 'close' must be numeric") from None
    prices = close.to_numpy()
    if close.null_count() or not np.all(np.isfinite(prices)) or np.any(prices <= 0):
        raise PolicyViolationError("OOS bar 'close' must be finite and positive")
    view = bars.select([c for c in APPROVED_VIEW_COLUMNS if c in bars.columns])
    if len(terms.symbols) == 1:
        return _View(frame=view, row_ts=row_ts, row_symbols=None, grid_ts=ts)
    view = view.sort(["ts", "symbol"])
    return _View(
        frame=view,
        row_ts=_epoch_ms(view["ts"], "OOS bars"),
        row_symbols=tuple(view["symbol"].to_list()),
        grid_ts=ts,
    )


def _position_panel(positions: NDArray[np.float64], view: _View) -> NDArray[np.float64]:
    """Positions per bar (one instrument) or as an ``(n_symbols, n_bars)`` panel."""
    if view.row_symbols is None:
        return positions
    return positions.reshape(view.grid_ts.size, -1).T


def _sandbox_perspective(zone_map: Mapping[ZoneId, ZonePaths]) -> dict[ZoneId, ZonePaths]:
    """Zone map as the Tier A runner must see it when the evaluating zone is Zone B.

    ``DockerTierARunner`` treats the ``ZONE_A`` entry as the one zone whose files a sandbox
    may mount and protects every other zone root plus all sealed vaults and secrets. For
    protected evaluation the mountable zone is Zone B (its private stage only, never the
    vault or secrets), so the entries swap: Zone A's root becomes protected.
    """
    return {
        ZoneId.ZONE_A: zone_map[ZoneId.ZONE_B],
        ZoneId.ZONE_B: zone_map[ZoneId.ZONE_A],
        ZoneId.ZONE_C: zone_map[ZoneId.ZONE_C],
    }


def _active_cut_coverage(
    ts_ms: NDArray[np.int64],
    positions: NDArray[np.float64] | None,
    leakage_cuts: int,
    *,
    rng_seed: int | None = None,
) -> dict[str, Any]:
    """Replay cuts: fixed default/active-quantile cuts plus, with ``rng_seed``, secret ones.

    The fixed cuts are a public function of the bars and the positions, so a strategy could
    behave causally exactly there. ``rng_seed`` (drawn from the OS CSPRNG per run and never
    returned) adds ``max(2, leakage_cuts)`` unpredictable interior cuts, preferably at active
    bars. The seed itself is not part of the returned coverage.

    ``positions`` is one value per bar of ``ts_ms`` or, for a cross-section, an
    ``(n_symbols, n_bars)`` panel; a bar is active when any instrument holds a position.
    """
    if rng_seed is not None and (
        isinstance(rng_seed, bool) or not isinstance(rng_seed, int) or rng_seed < 0
    ):
        raise PolicyViolationError("rng_seed must be a non-negative integer")
    if positions is not None and positions.ndim == 2:
        positions = np.where(np.any(positions != 0.0, axis=0), 1.0, 0.0)
    active = np.flatnonzero(positions != 0.0) if positions is not None else np.array([], dtype=int)
    cuts = set(_default_cuts(ts_ms, leakage_cuts))
    first = last = None
    active_cuts: list[int] = []
    if active.size:
        first, last = int(ts_ms[active[0]]), int(ts_ms[active[-1]])
        quantiles = max(3, leakage_cuts)
        indices = {int(active[0]), int(active[-1])}
        indices.update(
            int(active[round(j * (active.size - 1) / (quantiles + 1))])
            for j in range(1, quantiles + 1)
        )
        cuts.update(int(ts_ms[min(index, ts_ms.size - 2)]) for index in indices)
        active_cuts = sorted(cut for cut in cuts if first <= cut <= last)
    if rng_seed is not None:
        cuts.update(_random_cuts(ts_ms, active, cuts, max(2, leakage_cuts), rng_seed))
        if first is not None and last is not None:
            active_cuts = sorted(cut for cut in cuts if first <= cut <= last)
    return {
        "active_bar_count": int(active.size),
        "first_active_ts_ms": first,
        "last_active_ts_ms": last,
        "cuts_ms": sorted(cuts),
        "active_cuts_ms": active_cuts,
        "covered": False,
        "randomized": rng_seed is not None,
        "limits": LEAKAGE_COVERAGE_LIMITS,
    }


def _random_cuts(
    ts_ms: NDArray[np.int64],
    active: NDArray[np.int64],
    taken: set[int],
    extra: int,
    rng_seed: int,
) -> list[int]:
    """Up to ``extra`` new interior cut timestamps, active bars first, without replacement."""
    rng = np.random.default_rng(rng_seed)
    interior = ts_ms.size - 1  # a cut must leave at least one later bar
    preferred = sorted(
        {int(idx) for idx in active if 0 <= int(idx) < interior and int(ts_ms[idx]) not in taken}
    )
    drawn: list[int] = []
    if preferred:
        count = min(extra, len(preferred))
        drawn = [int(i) for i in rng.choice(preferred, size=count, replace=False)]
    if len(drawn) < extra:
        chosen = set(drawn)
        rest = [
            idx for idx in range(interior) if idx not in chosen and int(ts_ms[idx]) not in taken
        ]
        if rest:
            count = min(extra - len(drawn), len(rest))
            drawn.extend(int(i) for i in rng.choice(rest, size=count, replace=False))
    return [int(ts_ms[idx]) for idx in drawn]


# --------------------------------------------------------------------------------------
# runner
# --------------------------------------------------------------------------------------


def _single_symbol_signals(
    path: Path, ts_ms: NDArray[np.int64]
) -> tuple[NDArray[np.float64] | None, str]:
    """Single-instrument target positions aligned to the bar rows (sorted by ``ts``)."""
    try:
        signals = pl.read_parquet(path, columns=["ts", SIGNAL_COLUMN])
        refused = _raw_target_dtype_error(signals)
        if refused is not None:
            return None, refused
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
    if gross_leverage_exceeds(values[:, None], MAX_ABS_TARGET_POSITION):
        return None, f"|target_position| exceeds {MAX_ABS_TARGET_POSITION}"
    return values.astype(np.float64, copy=False), "ok"


def _cross_section_signals(
    path: Path, ts_ms: NDArray[np.int64], symbols: tuple[str, ...]
) -> tuple[NDArray[np.float64] | None, str]:
    """Cross-sectional target positions aligned to bar rows sorted by ``(ts, symbol)``."""
    try:
        signals = pl.read_parquet(path, columns=["ts", "symbol", SIGNAL_COLUMN])
        if signals["symbol"].dtype != pl.String:
            return None, "signal 'symbol' must be a string column"
        refused = _raw_target_dtype_error(signals)
        if refused is not None:
            return None, refused
        signals = signals.sort(["ts", "symbol"])
        signal_ts = _epoch_ms(signals["ts"], "signals")
        positions = signals[SIGNAL_COLUMN].cast(pl.Float64, strict=True)
    except _SIGNAL_ERRORS as exc:
        return None, f"unusable strategy output: {type(exc).__name__}: {exc}"
    if (
        signals.height != ts_ms.size
        or not np.array_equal(signal_ts, ts_ms)
        or tuple(signals["symbol"].to_list()) != symbols
    ):
        return None, "signal (ts, symbol) keys do not match the approved bars one-to-one"
    values = positions.to_numpy()
    if positions.null_count() or not np.all(np.isfinite(values)):
        return None, "target_position contains null or non-finite values"
    # Rows are the bars' (ts, symbol) keys, whole timestamps only: one row per symbol per bar.
    width = len(set(symbols))
    if values.size % width:
        return None, "signal rows do not form whole bars of every symbol"
    if gross_leverage_exceeds(values.reshape(-1, width), MAX_ABS_TARGET_POSITION):
        return None, f"gross sum |target_position| exceeds {MAX_ABS_TARGET_POSITION}"
    return values.astype(np.float64, copy=False), "ok"


class ZoneBTrustedRunner:
    """Execute frozen strategy code in a sandbox and account for it on the Zone B host."""

    def __init__(
        self,
        zone_b_paths: ZonePaths,
        vault_root: Path,
        docker_runner: DockerTierARunner | RestrictedSubprocessRunner,
        zone_b_ledger: AppendOnlyLedger,
        *,
        zone_map: Mapping[ZoneId, ZonePaths] | None = None,
        factsheet_path: Path = _DEFAULT_FACTSHEET,
        clock: Clock = system_clock,
        leakage_cuts: int = DEFAULT_LEAKAGE_CUTS,
        cut_seed_factory: CutSeedFactory | None = None,
    ) -> None:
        if not isinstance(zone_b_paths, ZonePaths) or zone_b_paths.zone is not ZoneId.ZONE_B:
            raise ZoneAccessDeniedError("the trusted runner operates only on ZONE_B paths")
        vault = zone_b_paths.sealed_vault
        if vault is None or _norm(Path(vault_root)) != _norm(vault):
            raise ZoneAccessDeniedError("vault_root must be the Zone B sealed vault")
        if isinstance(leakage_cuts, bool) or not isinstance(leakage_cuts, int) or leakage_cuts < 1:
            raise PolicyViolationError("leakage_cuts must be a positive integer")
        if cut_seed_factory is not None and not callable(cut_seed_factory):
            raise TypeError("cut_seed_factory must be callable")
        self._cut_seed_factory: CutSeedFactory = (
            _os_cut_seed if cut_seed_factory is None else cut_seed_factory
        )
        self._ledger = require_zone_b_ledger(zone_b_ledger, zone_b_paths)
        if isinstance(docker_runner, DockerTierARunner):
            if zone_map is None:
                zone_map = docker_runner._zone_map
            self._isolation: Isolation = "DOCKER_TIER_A"
        elif isinstance(docker_runner, RestrictedSubprocessRunner):
            if zone_map is None:
                raise PolicyViolationError("the offline runner needs the explicit zone_map")
            self._isolation = "RESTRICTED_SUBPROCESS"
        else:
            raise TypeError(
                "docker_runner must be a DockerTierARunner (or the offline "
                f"RestrictedSubprocessRunner), got {type(docker_runner).__name__}"
            )
        if set(zone_map) != set(ZoneId):
            raise ZoneAccessDeniedError("zone_map must define ZONE_A, ZONE_B and ZONE_C")
        mapped = zone_map[ZoneId.ZONE_B]
        if _norm(mapped.root) != _norm(zone_b_paths.root) or _norm(mapped.ledger_db) != _norm(
            zone_b_paths.ledger_db
        ):
            raise ZoneAccessDeniedError("zone_map does not describe these Zone B paths")
        self._zone_map: dict[ZoneId, ZonePaths] = dict(zone_map)
        self._zone_map[ZoneId.ZONE_B] = zone_b_paths
        self._sandbox = docker_runner
        self._tier_a: DockerTierARunner | None = (
            DockerTierARunner(docker_runner.config, zone_map=_sandbox_perspective(self._zone_map))
            if isinstance(docker_runner, DockerTierARunner)
            else None
        )
        self._factsheet, self._primary = _load_primary_profile(factsheet_path)
        self._clock = clock
        self._cuts = leakage_cuts
        self._stage_root = zone_b_paths.root / _STAGE_DIR
        self._assert_zone_b_private(self._stage_root)
        self._audit_sink = ZoneBAuditSink(
            zone_b_paths=zone_b_paths, zone_map=zone_map, relative=("audit", "strategy_runs")
        )

    # ------------------------------------------------------------------ private paths
    def _assert_zone_b_private(self, path: Path) -> None:
        """``path`` must be inside Zone B and unreachable from Zone A or C (05 §5)."""
        _assert_zone_b_private(path, self._zone_map)

    def _private_dir(self, path: Path) -> Path:
        """Create (or accept) a real directory at ``path`` after checking where it lands."""
        self._assert_zone_b_private(path)
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:
            pass
        st = os.lstat(path)
        if _is_redirect(st) or not stat.S_ISDIR(st.st_mode):
            raise ZoneAccessDeniedError("Zone B staging directory is redirected or not a directory")
        self._assert_zone_b_private(path.resolve(strict=True))
        return path

    def _new_stage(self, run_id: str) -> Path:
        self._private_dir(self._stage_root)
        stage = self._stage_root / run_id
        self._assert_zone_b_private(stage)
        stage.mkdir(mode=0o700)  # a fresh, never reused directory per run
        return self._private_dir(stage)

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
    @staticmethod
    def _check_funding(funding: pl.DataFrame, terms: FrozenTerms, grid: _DeclaredGrid) -> None:
        if isinstance(funding, pl.DataFrame) and funding.is_empty():
            window = (grid.start, grid.end)
            raise PolicyViolationError(f"DATA_GAP: the funding feed is empty over {window} ms")
        try:
            rows = validate_funding(funding, terms.symbols)
        except (ValueError, pl.exceptions.PolarsError) as exc:
            raise PolicyViolationError(f"invalid funding rows: {exc}") from None
        if not grid.contains_all(rows["ts_ms"].to_numpy().astype(np.int64, copy=False)):
            raise PolicyViolationError(
                "invalid funding rows: a funding timestamp is not on the bar grid"
            )
        missing = missing_funding(funding, terms.symbols, grid.start, grid.end)
        if missing:
            gaps = {s: f"{len(g)} gaps, first {g[0]} ms" for s, g in missing.items()}
            raise PolicyViolationError(f"DATA_GAP: funding lacks settlements: {gaps}")

    def run_isolated_strategy(
        self,
        *,
        strategy_file: Path,
        expected_sha256: str,
        cohort_contract: CohortContract,
        oos_bars_loader: Callable[[], pl.DataFrame],
        candidate_id: str | None = None,
        funding: pl.DataFrame | Callable[[], pl.DataFrame] | None = None,
        bar_interval_ms: int | None = None,
        admit: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """4계층 실행:
        1. Strategy Code는 Docker(--network none --read-only) 안에서 승인된 view 데이터만 받아
           신호/포지션 의도만 생성.
        2. Trusted Simulation Runner가 Zone B 호스트에서 시계/체결/비관비용(perp:stress/robust_1)
           /NAV 회계 직접 계산.
        3. 전략 코드의 예외/로그/stdout은 Zone B 내부 감사 로그에만 남기고 호출자에게 원문 미반환.

        ``funding`` (optional, host-supplied ``ts``/``symbol``/``funding_rate`` rows or their
        loader) adds realized funding cash flows through ``evaluation.simulator``. A loader is
        called only after ``evaluation_at`` and only while the attempt is unused. Funding
        requires the trusted ``bar_interval_ms``: before the attempt is claimed (and before any
        OOS bar is read) the rows are checked against the frozen instruments and the declared grid
        ``window_start + k * bar_interval_ms``; the loaded bars must then lie on that grid.
        A feed that lacks settlements (``evaluation.funding_coverage``) is refused there too:
        the simulator would count each one as zero.

        ``admit`` runs once every check has passed, right before the attempt is claimed; if it
        raises, the attempt stays unused.
        """
        if not isinstance(cohort_contract, CohortContract):
            raise TypeError("cohort_contract must be a CohortContract")
        registration = require_registration(self._ledger, cohort_contract)
        terms = registration.terms
        funding_grid: _DeclaredGrid | None = None
        if funding is not None:
            funding_grid = _declared_grid(terms, bar_interval_ms)
        elif bar_interval_ms is not None:
            raise PolicyViolationError("bar_interval_ms is only used to align funding rows")
        candidate = _resolve_candidate(terms.cohort, candidate_id)
        frozen_sha = registration.code_sha256[candidate]
        if expected_sha256 != frozen_sha:
            raise CodeHashMismatchError(
                "expected_sha256 is not the frozen digest registered for this candidate"
            )
        now = self._clock()
        if now < terms.evaluation_at:
            raise PolicyViolationError(
                "protected data may not be read before the cohort's evaluation_at"
            )
        if claimed_run_id(self._ledger, terms.cohort.cohort_id, candidate) is not None:
            raise _attempt_used(terms.cohort.cohort_id, candidate)
        rows: pl.DataFrame | None = None
        if funding is not None and funding_grid is not None:
            rows = funding() if callable(funding) else funding
            self._check_funding(rows, terms, funding_grid)
        source = self._frozen_source(strategy_file, frozen_sha)
        run_id = f"zbrun_{uuid.uuid4().hex}"
        # Secret per-run replay randomness, drawn before the attempt is claimed. Neither seed
        # is ever placed in the result, the coverage, the ledger or the audit record.
        raw_seed = self._cut_seed_factory()
        if isinstance(raw_seed, bool) or not isinstance(raw_seed, int) or raw_seed < 0:
            raise PolicyViolationError("cut_seed_factory must return a non-negative integer")
        perturb_seed = int(
            hashlib.sha256(f"{run_id}:{raw_seed}:perturb".encode()).hexdigest()[:16], 16
        ) & ((1 << 63) - 1)
        if admit is not None:
            admit()
        _claim_attempt(self._ledger, registration, candidate, run_id, now)

        # The private stage is created and verified before any OOS byte is read; the bars are
        # read only after the attempt is claimed, so exactly once per candidate.
        stage = self._new_stage(run_id)
        replay_details: list[str] = []
        try:
            approved = _approved_view(oos_bars_loader(), terms)
            if funding_grid is not None and not funding_grid.equals(approved.grid_ts):
                raise PolicyViolationError("OOS bars do not lie on the declared funding bar grid")
            view = approved.frame
            main = self._private_dir(stage / "main")
            sandbox, view_sha = self._sandbox_call(main, view, source)
            positions, host_detail = self._read_signals(
                sandbox, main / "out", frozen_sha, view_sha, approved.row_ts, approved.row_symbols
            )
            coverage = _active_cut_coverage(
                approved.grid_ts,
                None if positions is None else _position_panel(positions, approved),
                self._cuts,
                rng_seed=raw_seed,
            )
            causal: bool | None = None
            host_start_failed = sandbox.host_start_failed
            if positions is not None:
                try:
                    causal, replay_details = self._causality_replay(
                        stage,
                        view,
                        positions,
                        source,
                        frozen_sha,
                        coverage,
                        perturb_seed=perturb_seed,
                        multi_symbol=approved.row_symbols is not None,
                    )
                except HostStartFailedError as exc:
                    host_start_failed = True
                    replay_details = [f"replay not run: {exc}"]
        finally:
            shutil.rmtree(stage)

        post_freeze = terms.window_start >= max(terms.frozen_at, registration.registered_at)
        result: dict[str, Any] = {
            "run_id": run_id,
            "cohort_id": terms.cohort.cohort_id,
            "candidate_id": candidate,
            "campaign_id": terms.campaign_id,
            "silo": terms.silo.value,
            "cohort_contract_sha256": terms.contract_sha256,
            "strategy_sha256": frozen_sha,
            "bars_view_sha256": view_sha,
            "isolation": self._isolation,
            "execution_status": "INVALID",
            "error": REDACTED_STRATEGY_ERROR,
            "leakage_audit_passed": causal,
            "leakage_coverage": coverage,
            "symbol": terms.symbol,
            "window_covered": True,
            "post_freeze": post_freeze,
            "cost_model": PRIMARY_COST_MODEL,
            "period_start": None,
            "period_end": None,
            "metrics": {},
            "short_sample_warning": None,
            "account_ruined": None,
            "audit_ref": None,
        }
        if host_start_failed:
            result["error"] = HOST_START_FAILED
        elif positions is not None and coverage["covered"] is not True:
            result["error"] = LOOKAHEAD_COVERAGE_INSUFFICIENT
        elif positions is not None and causal is True:
            result.update(self._simulate(approved, positions, terms, rows))
            result["execution_status"] = "VALID"
            result["error"] = None
        elif positions is not None:
            result["error"] = LOOKAHEAD_REPLAY_ERROR  # quarantined: never advances
        audit_sha = None
        try:
            audit_sha = self._write_audit(result, sandbox, host_detail, replay_details)
            result["audit_ref"] = audit_sha  # the sink assigns the filename independently
        except (ZoneAccessDeniedError, TypeError, ValueError):
            result.update(
                execution_status="INVALID",
                error=HOST_START_FAILED if host_start_failed else AUDIT_WRITE_FAILED,
                metrics={},
                period_start=None,
                period_end=None,
                short_sample_warning=None,
                account_ruined=None,
            )
        self._ledger.append_event(_simulation_event(result, audit_sha256=audit_sha))
        return result

    def _sandbox_call(
        self, call_dir: Path, bars: pl.DataFrame, source: bytes
    ) -> tuple[SandboxExecutionResult, str]:
        """Stage one sandbox run inside ``call_dir`` (Zone B private) and execute it."""
        data_dir = self._private_dir(call_dir / "data")
        output = self._private_dir(call_dir / "out")
        scratch = self._private_dir(call_dir / "proc")
        bars_file = data_dir / "bars.parquet"
        bars.write_parquet(bars_file)
        view_sha = _sha256_hex(bars_file.read_bytes())
        strategy = call_dir / "strategy.py"
        strategy.write_bytes(source)
        spec = call_dir / "spec.json"
        spec.write_text(json.dumps({"entry_fn": ENTRY_FUNCTION}), encoding="utf-8")
        if self._tier_a is not None:
            # Mount the Zone B stage directly: Tier A's own staging would copy the bars into
            # the ambient temp directory, which may be readable from Zone A.
            cmd = self._tier_a.build_docker_cmd(
                data_dir=data_dir, strategy_file=strategy, spec_file=spec, output_dir=output
            )
            sandbox = self._tier_a._execute(cmd, output, time.monotonic())
        else:
            if not isinstance(self._sandbox, RestrictedSubprocessRunner):
                raise TypeError("offline execution needs a RestrictedSubprocessRunner")
            sandbox = self._sandbox.run_strategy(
                data_dir=data_dir,
                strategy_file=strategy,
                spec_file=spec,
                output_dir=output,
                scratch_dir=scratch,
            )
        return sandbox, view_sha

    @staticmethod
    def _read_signals(
        sandbox: SandboxExecutionResult,
        output: Path,
        expected_sha256: str,
        view_sha: str,
        ts_ms: NDArray[np.int64],
        symbols: tuple[str, ...] | None = None,
    ) -> tuple[NDArray[np.float64] | None, str]:
        """Target positions, or ``None`` plus an internal-only reason the output is unusable.

        ``ts_ms`` (and, for a cross-section, ``symbols``) are the per-row keys of the bars the
        strategy saw; the positions come back aligned to those rows.
        """
        if sandbox.status != "OK" or sandbox.signals_path is None:
            return None, f"sandbox status {sandbox.status} (exit {sandbox.exit_code})"
        meta = json.loads((output / _META_FILE).read_text(encoding="utf-8"))
        if not isinstance(meta, dict) or meta.get("strategy_sha256") != expected_sha256:
            raise CodeHashMismatchError("the sandbox executed code other than the frozen hash")
        if meta.get("bars_sha256") != view_sha:
            raise PolicyViolationError("the sandbox read bars other than the approved view")
        if symbols is not None:
            return _cross_section_signals(sandbox.signals_path, ts_ms, symbols)
        return _single_symbol_signals(sandbox.signals_path, ts_ms)

    def _causality_replay(
        self,
        stage: Path,
        view: pl.DataFrame,
        main_positions: NDArray[np.float64],
        source: bytes,
        frozen_sha: str,
        coverage: dict[str, Any],
        *,
        perturb_seed: int,
        multi_symbol: bool = False,
    ) -> tuple[bool, list[str]]:
        """Re-run the strategy on prefixes and future-perturbed views in fresh sandboxes.

        A position at ``t`` must not change when bars after ``t`` are removed or perturbed
        (05 §5 dynamic prefix-truncation / future-perturbation checks). For a cross-section
        the signals carry ``symbol`` and are compared per ``(ts, symbol)``; every replay view
        keeps whole timestamps, so a cut covers all instruments of a bar. A replay that the
        host cannot start raises ``HostStartFailedError``.
        """
        counter = itertools.count(1)
        failures: list[str] = []
        keys = ["ts", "symbol"] if multi_symbol else ["ts"]

        def frame(bars: pl.DataFrame, positions: NDArray[np.float64]) -> pl.DataFrame:
            return bars.select(keys).with_columns(pl.Series(SIGNAL_COLUMN, positions))

        main_signals = frame(view, main_positions)
        full_calls = itertools.count(1)

        def signal_fn(bars: pl.DataFrame) -> pl.DataFrame:
            # The audit asks for the full view four times. The first answer is the main run
            # and the second is a fresh run (the determinism check compares the two); later
            # full-view answers are the main run again.
            if bars.equals(view) and next(full_calls) != 2:
                return main_signals.clone()
            call_dir = self._private_dir(stage / f"replay_{next(counter)}")
            try:
                ts = _epoch_ms(bars["ts"], "replay bars")
                names = tuple(bars["symbol"].to_list()) if multi_symbol else None
                sandbox, sha = self._sandbox_call(call_dir, bars, source)
                positions, detail = self._read_signals(
                    sandbox, call_dir / "out", frozen_sha, sha, ts, names
                )
            finally:
                shutil.rmtree(call_dir)
            if sandbox.host_start_failed:
                raise HostStartFailedError(f"{detail}\n{sandbox.stderr_snippet}")
            if positions is None:
                failures.append(f"{detail}\n{sandbox.stderr_snippet}")
                raise _ReplayFailedError(detail)
            return frame(bars, positions)

        try:
            audit = audit_strategy_leakage(signal_fn, view, n_cuts=self._cuts, seed=perturb_seed)
            prefix_ok, prefix_detail = run_prefix_truncation_test(
                signal_fn, view, coverage["cuts_ms"]
            )
            future_ok, future_detail = run_future_perturbation_test(
                signal_fn, view, coverage["cuts_ms"], seed=perturb_seed
            )
        except (
            _ReplayFailedError,
            LookaheadViolationError,
            ValueError,
            TypeError,
            RuntimeError,
            pl.exceptions.PolarsError,
        ) as exc:
            return False, [f"replay aborted: {type(exc).__name__}: {exc}", *failures]
        coverage["covered"] = bool(coverage["active_cuts_ms"]) and not any(
            "INCOMPLETE" in detail for detail in (prefix_detail, future_detail)
        )
        return audit.passed and prefix_ok and future_ok, [
            *audit.details,
            prefix_detail,
            future_detail,
            *failures,
        ]

    def _simulate(
        self,
        view: _View,
        positions: NDArray[np.float64],
        terms: FrozenTerms,
        funding: pl.DataFrame | None,
    ) -> dict[str, Any]:
        """Host-side clock, fills, robust_1 cost, funding and NAV via the unified simulator.

        A position decided at bar ``t`` executes at the close of bar ``t+1``
        (``evaluation.simulator``); Zone A in-sample accounting uses the same function.
        """
        frame = view.frame
        symbols = (
            pl.Series("symbol", [terms.symbol] * frame.height, dtype=pl.String)
            if view.row_symbols is None
            else frame["symbol"]
        )
        bars = pl.DataFrame({"ts": frame["ts"], "symbol": symbols, "close": frame["close"]})
        signals = pl.DataFrame(
            {"ts": frame["ts"], "symbol": symbols, SIGNAL_COLUMN: positions.astype(np.float64)}
        )
        try:
            simulation = simulate_target_positions(
                bars,
                signals,
                factsheet=self._factsheet,
                tick_bp_by_symbol=terms.tick_bp,
                funding=funding,
                max_gross_leverage=MAX_ABS_TARGET_POSITION,
                order_type="TAKER",
            )
        except (ValueError, pl.exceptions.PolarsError) as exc:
            raise PolicyViolationError(f"trusted simulation refused its inputs: {exc}") from None
        metrics = {key: simulation.metrics[key] for key in _SIMULATION_METRICS}
        first_ms = int(view.grid_ts[0])
        return {
            "period_start": (
                simulation.period_start
                if first_ms % 86_400_000 == 0
                else stamp(datetime.fromtimestamp(first_ms / 1000, UTC))
            ),
            "period_end": simulation.period_end,
            "metrics": metrics,
            "short_sample_warning": simulation.short_sample_warning,
            "account_ruined": simulation.account_ruined,
        }

    def _write_audit(
        self,
        result: Mapping[str, Any],
        sandbox: SandboxExecutionResult,
        host_detail: str,
        replay_details: list[str],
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
            "causality_replay": replay_details,
            "leakage_coverage": result["leakage_coverage"],
            "recorded_at_utc": utc_now(),
        }
        return self._audit_sink.write_json(record)
