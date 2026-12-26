"""Run the ten Zone A EVRL-Lite research steps and publish one completed cycle.

In-sample accounting has two execution contracts:

* ``compute_forecast(bars)`` returning ``ts``/``symbol``/``target_position`` (the unified
  Tier A contract). Fills, the Stage 3 primary pessimistic cost, realized funding and NAV
  come from ``evaluation.simulator.simulate_target_positions``, the very function the Zone B
  Trusted Runner uses out of sample, so IS and OOS accounting are identical.
* ``propose_orders(bars, params)`` returning next-bar orders (legacy). These go through the
  injected ``backtest`` or the legacy bridge.

Stage 2-3 evidence comes from a purged walk-forward, effective sample sufficiency, a HAC
t-statistic for overlapping horizons and a descriptive block bootstrap of daily net returns.
"""

from __future__ import annotations

import ast
import hashlib
import json
import math
import os
import re
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime, timedelta
from fractions import Fraction
from functools import partial
from pathlib import Path
from typing import Any, Literal, Protocol, cast
from uuid import uuid4

import numpy as np
import polars as pl
import yaml
from pydantic import ValidationError

from adapters.crypto_legacy.bt_bridge import build_cost_model, run_legacy_backtest
from adapters.crypto_legacy.data_bridge import CryptoLegacyDataBridge, MissingPartitionError
from core.budget import BudgetManager
from core.clock import utc_now_iso
from core.context_compiler import ContextCompiler, ContextItem
from core.contracts import (
    EvidenceStatus,
    ExecutionStatus,
    OwnLifecycleState,
    VerdictDecision,
    ZoneId,
    canonical_json_hash,
)
from core.exceptions import (
    BudgetExceededError,
    CliQuotaExhaustedError,
    HostStartFailedError,
    LookaheadViolationError,
    PolicyViolationError,
    ZoneAccessDeniedError,
)
from core.file_lock import exclusive_file_lock
from core.host_memory import MemoryPlan
from core.model_gateway import ModelGateway
from core.paths import REPO_ROOT as _ROOT
from core.prompt_compiler import EvrlMode, PromptCompiler
from core.schemas import (
    EDARequest,
    HypothesisCard,
    LedgerEvent,
    LessonRecord,
    ResearchMandate,
    VerdictRecord,
)
from core.work_dir import process_work_dir
from evaluation.candidate_report import IS_ATTEMPT_EVENT
from evaluation.funding_coverage import missing_funding
from evaluation.own_judge import OwnStage0To3Judge, lifecycle_after_verdict, record_verdict
from evaluation.sandbox.docker_runner import (
    HOST_START_EXIT_CODES,
    SANDBOX_DIR,
    DockerTierARunner,
)
from evaluation.sandbox.leakage_checks import LEAKAGE_ATOL
from evaluation.simulator import (
    SUPPORTED_ORDER_TYPES,
    SimulationResult,
    simulate_chunks,
    validate_funding,
)
from evaluation.statistics.bootstrap import BootstrapSummary, run_block_bootstrap
from evaluation.statistics.cost_models import (
    CostFeasibilityResult,
    compute_pessimistic_cost_and_c_star,
)
from evaluation.statistics.hac_ablation import HACResult, compute_hac_t_stat
from evaluation.statistics.mvs import MVSBar, run_mvs_bundle
from evaluation.statistics.nav_accounting import NAVMetrics, compute_nav_metrics
from evaluation.statistics.rank_ic import RankICResult, evaluate_rank_ic, rank_correlation
from evaluation.statistics.same_spec_placebo import PlaceboDiagnosticResult, run_same_spec_placebo
from evaluation.statistics.sample_sufficiency import (
    SampleSufficiencyResult,
    evaluate_sample_sufficiency,
)
from evaluation.statistics.selection_bias import compute_deflated_sharpe
from evaluation.statistics.walk_forward import WalkForwardResult, run_purged_walk_forward
from registry.ledger import AppendOnlyLedger
from research.diagnosis.procedural_handoff import derive_impl_defect_lessons
from research.hypothesis.behavioral_overlap import compute_behavioral_overlap
from research.hypothesis.card_validator import (
    INVALID_CARD,
    card_artifact_schema,
    card_requirements,
)
from research.hypothesis.registration import (
    RefinementLimitExceededError,
    register_and_lock_spec,
    resolve_mandate_policy,
)
from research.hypothesis.similarity import (
    COMPARISONS,
    SIGNALS,
    UNRESOLVED,
    approved_families,
    idea_of,
    located,
    map_cell_schema,
)
from research.hypothesis.triage import DeterministicTriageEngine, duration_seconds
from research.knowledge.fts_store import FTSKnowledgeStore
from research.observation.cross_eda import ALLOWED_STATISTICS
from research.observation.eda_runner import BoundedEDARunner
from research.observation.fixed_panels import run_fixed_monitoring
from research.requirements import listed, with_requirements

from .autopsy import (
    ARTIFACT_REJECTED,
    AUDIT_REJECTED,
    ArtifactRejectedError,
    AutopsyAndLessonExtractor,
    SkillRunner,
    stage_reached,
)
from .pieces import (
    LOOKBACK_NAME,
    SplitModeError,
    check_group,
    day_pieces,
    declared_lookback,
    epoch_grid,
    run_pieces,
    symbol_groups,
)
from .slot_allocator import FixedSlotAllocator, SlotAllocatorProtocol

_STEPS = [
    "ORIENT",
    "OBSERVE-FIXED",
    "OBSERVE-EXPLORE",
    "GENERATE",
    "TRIAGE",
    "REGISTER",
    "IMPLEMENT",
    "TEST(IS)",
    "AUTOPSY",
    "UPDATE",
]
_BACKTEST = Callable[[pl.DataFrame, pl.DataFrame, pl.DataFrame, dict[str, float]], dict[str, Any]]
_CLOCK = {"event_ms", "available_ms", "decision_ms", "execution_ms"}
_MINUTE_MS = 60_000
_OFFLINE_SOURCE = """import polars as pl

def propose_orders(bars, params):
    ms = pl.col("ts").dt.epoch("ms")
    hour = (ms // 3600000) + params["sample"]
    return bars.filter(ms % 3600000 == params["decision_minute"] * 60000).select(
        "ts", "symbol",
        pl.when(hour % 2 == 0).then(0.25).otherwise(-0.25).alias("target"),
        ms.alias("event_ms"), (ms + 59999).alias("available_ms"),
        (ms + 59999).alias("decision_ms"), (ms + 60000).alias("execution_ms"),
    )
"""
# Trusted synthetic fixture of the unified target-position contract (offline runs only).
_OFFLINE_FORECAST_SOURCE = """import polars as pl


def compute_forecast(bars):
    frame = bars.sort("symbol", "ts")
    momentum = (pl.col("close") / pl.col("close").shift(60) - 1.0).over("symbol")
    target = pl.when(momentum > 0).then(0.25).when(momentum < 0).then(-0.25).otherwise(0.0)
    return frame.select("ts", "symbol", target.alias("target_position"))
"""
# Offline execution runs outside any sandbox, so it only ever runs these trusted constants.
_TRUSTED_OFFLINE_SOURCES = frozenset({_OFFLINE_SOURCE, _OFFLINE_FORECAST_SOURCE})
_OFFLINE_RUN = """\
import json
import runpy
import sys
from dataclasses import asdict
from pathlib import Path
import polars as pl
from evaluation.sandbox.leakage_checks import audit_strategy_leakage

directory = Path(sys.argv[1])
bars = pl.read_parquet(directory / "bars.parquet")
spec = json.loads((directory / "spec.json").read_text(encoding="utf-8"))
entry = runpy.run_path(str(directory / "strategy.py"))[spec["entry_fn"]]
params = spec.get("params") or {}


def signal(frame):
    return entry(frame, params) if params else entry(frame)


signal(bars).write_parquet(directory / "signals.parquet")
audit = audit_strategy_leakage(signal, bars, seed=int(sys.argv[2]))
(directory / "audit.json").write_text(json.dumps(asdict(audit)), encoding="utf-8")
"""
FORECAST_ENTRY = "compute_forecast"
ORDERS_ENTRY = "propose_orders"
_FORECAST_CONTRACT = "tier_a_forecast_v1"
_ORDERS_CONTRACT = "tier_a_orders_v1"
_SIGNAL_COLUMN = "target_position"
# What an EDA result measured: without it a later prompt sees numbers of unknown meaning.
_EDA_DEFINITION = {
    "dataset_ids",
    "window",
    "time_alignment",
    "operation",
    "variables",
    "conditions",
    "statistic",
}
_MAX_GROSS_LEVERAGE = 1.0
BEHAVIORAL_OVERLAP = "BEHAVIORAL_OVERLAP"  # two Cards whose backtests moved together
_IS_DAILY_NET = "IS_DAILY_NET"  # the daily returns that later Cards are compared with
_LESSONS = 24  # that one cycle reads
_PROCEDURE_LESSONS = {"EVIDENCE_GAP", "DATA_GAP", "IMPL_DEFECT"}
_OVERLAP_CORRELATION = 0.9
_OVERLAP_DAYS = 60  # fewer common days say nothing about a correlation
# This family needs settlements, which a strategy does not see.
_FAMILIES_WITHOUT_BARS = {"funding_carry_dislocation"}
HYPOTHESIS_LIMIT = "HYPOTHESIS_LIMIT"  # the campaign has registered all it may
HOST_CAPACITY = "HOST_CAPACITY"  # a Card this machine cannot backtest; not a verdict on it
HOST_START_FAILED = "HOST_START_FAILED"  # the host could not start the sandbox; no verdict
DATA_GAP = "DATA_GAP"  # the archive lacks bars the Card needs; not a verdict on it
SPLIT_MODE_STOP = "SPLIT_MODE_STOP"  # a strategy only split mode refuses; not a verdict either
STATISTIC_NOT_IMPLEMENTED = "STATISTIC_NOT_IMPLEMENTED"  # nothing computes it yet; no verdict
# Statistics that ``run_mvs_bundle`` requires of a profile and that no code computes.
_MISSING_STATISTICS = {"A2": "half_life_and_cusum"}
TOO_FEW_SYMBOLS = "TOO_FEW_SYMBOLS"  # a comparison of symbols nobody could judge; no verdict
_CROSS_SECTION_PROFILE = "A3"
_PROPOSED_NEW = "PROPOSED_NEW"
# The bar columns a strategy may rely on.
_BAR_VALUES = ("open", "high", "low", "close", "volume")
_BAR_COLUMNS = ("ts", "symbol", *_BAR_VALUES)
# Every archived settlement of 2020-2024 (1,023,177 rows, 423 symbols) is stamped 0-47 ms after
# its minute, and no two of a symbol share a minute.
_MAX_SETTLEMENT_DELAY = timedelta(milliseconds=100)
_BAR_ROW_BYTES = 64  # six 8-byte columns and a 16-byte string view
_DAY_MINUTES = 1440.0
_LONGEST_HOLDING = 100 * 366 * 1440  # minutes
_YEAR_DAYS = 365.0  # crypto trades every calendar day (as evaluation.simulator)
# Purged walk-forward defaults for daily IS series (05 §4).
_WF_FOLDS = 3
_WF_PURGE = 1
_WF_EMBARGO = 1
_WF_MIN_FOLD = 10
_BOOTSTRAP_RESAMPLES = 500
_BOOTSTRAP_BLOCK = 5
# Default knowledge queries when the cycle offers no observation, map or lesson terms.
_DEFAULT_KNOWLEDGE_QUERIES = ("crypto", "funding", "momentum")
_MAX_CYCLE_QUERIES = 8
_MAX_KNOWLEDGE_QUERIES = 12
_KEYWORD = re.compile(r"[A-Za-z][A-Za-z0-9]{3,}")
_STOPWORDS = frozenset(
    {
        "about",
        "after",
        "against",
        "also",
        "and",
        "between",
        "campaign",
        "card",
        "cycle",
        "does",
        "evrl",
        "false",
        "from",
        "have",
        "hypotheses",
        "hypothesis",
        "into",
        "judged",
        "lesson",
        "lite",
        "none",
        "null",
        "only",
        "over",
        "primary",
        "stage",
        "than",
        "that",
        "their",
        "there",
        "this",
        "true",
        "under",
        "versus",
        "when",
        "with",
        "within",
        "without",
        "zone",
    }
)


def _entry_function(code: str) -> str | None:
    """The contract a source implements, read from its top-level functions (never executed)."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return None
    names = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
    if FORECAST_ENTRY in names:
        return FORECAST_ENTRY
    return ORDERS_ENTRY if ORDERS_ENTRY in names else None


def _daily_nav_returns(
    nav: np.ndarray[Any, np.dtype[np.float64]],
    stamps_ms: np.ndarray[Any, np.dtype[np.int64]],
) -> tuple[list[date], tuple[float, ...]]:
    """Compounded UTC-day NAV returns ``nav_end / nav_start - 1``.

    Interval ``k-1 -> k`` belongs to the day of ``stamps_ms[k]`` (as the simulator's daily
    bars). A day ending at a non-positive NAV (ruin stop) is ``-1.0``, never below.
    """
    ends: dict[date, int] = {}
    for index in range(1, len(nav)):
        ends[datetime.fromtimestamp(int(stamps_ms[index]) / 1000, UTC).date()] = index
    returns: list[float] = []
    previous = 0
    for end in ends.values():
        start_nav, end_nav = float(nav[previous]), float(nav[end])
        returns.append(-1.0 if end_nav <= 0.0 else max(end_nav / start_nav - 1.0, -1.0))
        previous = end
    return list(ends), tuple(returns)


def _keywords(*texts: object) -> list[str]:
    """Distinct lowercase content words, in order of first appearance."""
    found: list[str] = []
    for text in texts:
        values = text if isinstance(text, (list, tuple)) else [text]
        for value in values:
            if not isinstance(value, str):
                continue
            for word in _KEYWORD.findall(value.replace("_", " ")):
                token = word.lower()
                if token not in _STOPWORDS and token not in found:
                    found.append(token)
    return found


def _item(identifier: str, kind: str, content: dict[str, Any]) -> ContextItem:
    return ContextItem(identifier, kind, ZoneId.ZONE_A, ("DEV",), content)


def _validation_reason(error: ValidationError) -> str:
    """Pydantic's errors as ``path: reason``, without the rejected value or a URL."""
    return "; ".join(
        f"{'/'.join(map(str, item['loc'])) or '<root>'}: {item['msg']}" for item in error.errors()
    )


def _rejected_slot(card_id: str, route: str, reason: str) -> dict[str, Any]:
    return {"card_id": card_id, "slot": route, "state": INVALID_CARD, "reason": reason}


def _payload(row: dict[str, Any]) -> dict[str, Any]:
    return cast(dict[str, Any], json.loads(row["payload_json"]))


def _object_schema(properties: dict[str, Any], *required: str) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


class _CycleLedger(AppendOnlyLedger):
    """Use the registry APIs on a private SQLite snapshot, then publish atomically."""

    def __init__(self, target: AppendOnlyLedger, connection: sqlite3.Connection) -> None:
        super().__init__(target.db_path, target.zone)
        self._columns = target._require_initialized()
        self._connection = connection
        self._journal: list[Callable[[AppendOnlyLedger], Any]] = []
        self._held = 0

    def hold(self) -> None:
        """Mark the writes that follow, none of them published yet, for ``withdraw``."""
        self._held = len(self._journal)
        self._connection.execute("SAVEPOINT held")

    def release(self) -> None:
        self._connection.execute("RELEASE held")

    def withdraw(self) -> None:
        """Drop every write since ``hold``, before anything reaches the real ledger."""
        self._connection.execute("ROLLBACK TO held")
        self._connection.execute("RELEASE held")
        del self._journal[self._held :]

    @contextmanager
    def _reader(self) -> Iterator[sqlite3.Connection]:
        yield self._connection

    @contextmanager
    def _writer(self) -> Iterator[sqlite3.Connection]:
        yield self._connection

    def insert_record(
        self,
        table: str,
        record: dict[str, Any],
        *,
        idempotency_key: str | None = None,
    ) -> int:
        seq_id = super().insert_record(table, record, idempotency_key=idempotency_key)
        self._journal.append(
            lambda ledger: ledger.insert_record(table, record, idempotency_key=idempotency_key),
        )
        return seq_id

    def append_event(
        self, event: LedgerEvent, *, guard: Callable[[sqlite3.Connection], None] | None = None
    ) -> str:
        event_id = super().append_event(event, guard=guard)
        self._journal.append(lambda ledger: ledger.append_event(event, guard=guard))
        return event_id

    def publish(self, target: AppendOnlyLedger) -> None:
        with target._writer() as connection:
            ledger = _CycleLedger(target, connection)
            for write in self._journal:
                write(ledger)


class MapUpdaterProtocol(Protocol):
    def update_from_verdicts(
        self,
        verdicts: list[VerdictRecord],
        lessons: list[LessonRecord],
        ledger: AppendOnlyLedger,
    ) -> dict[str, Any]: ...


class BasicEvrlLiteMapUpdater:
    """Record verdicts on their individual hypothesis and evidence scope."""

    def update_from_verdicts(
        self,
        verdicts: list[VerdictRecord],
        lessons: list[LessonRecord],
        ledger: AppendOnlyLedger,
    ) -> dict[str, Any]:
        if ledger.zone is not ZoneId.ZONE_A:
            raise ZoneAccessDeniedError("EVRL-Lite map requires a Zone A ledger")
        count = 0
        refs: dict[str, list[str]] = {}
        for lesson in lessons:
            refs.setdefault(lesson.hypothesis_version, []).append(lesson.lesson_id)
        for verdict in verdicts:
            scope = verdict.evidence_scope or {}
            if scope.get("zone") != ZoneId.ZONE_A.value:
                raise ZoneAccessDeniedError("map verdict requires Zone A evidence")
            outcomes: dict[EvidenceStatus | None, str] = {
                EvidenceStatus.REFUTED_IN_SCOPE: "REFUTED",
                EvidenceStatus.INCONCLUSIVE: "REJECTED_INCONCLUSIVE",
                EvidenceStatus.SUPPORTED_IN_SCOPE: "SUPPORTED",
            }
            outcome = outcomes.get(verdict.evidence_status)
            if (
                verdict.execution_status is not ExecutionStatus.VALID
                or outcome is None
                or (
                    verdict.evidence_status is EvidenceStatus.INCONCLUSIVE
                    and verdict.decision is not VerdictDecision.REJECT
                )
                or not verdict.verdict_id
            ):
                continue
            version = f"{scope['card_id']}:v{scope['card_version']}"
            ledger.insert_record(
                "scope_verdicts",
                {
                    "hypothesis_version": version,
                    "scope_json": scope,
                    "outcome": outcome,
                    "verdict_id": verdict.verdict_id,
                    "root_id": scope["root_id"],
                    "campaign_id": scope["campaign_id"],
                    "payload_json": {
                        "failure_tags": verdict.failure_tags,
                        "lessons": refs.get(version, []),
                    },
                },
                idempotency_key=verdict.verdict_id,
            )
            count += 1
        return {"scope_verdicts": count}


@dataclass(frozen=True)
class _Implementation:
    card: HypothesisCard
    spec_hash: str
    lock_id: str
    code: str
    family: str
    metadata: dict[str, Any]
    bars: pl.DataFrame
    signals: pl.DataFrame | None
    leakage_passed: bool
    # Stored (bars, signals) of a split run, in time order; ``bars`` and ``signals`` are empty.
    pieces: tuple[tuple[pl.LazyFrame, pl.LazyFrame], ...] = ()
    costs: _CostData | None = None


@dataclass(frozen=True)
class _CostData:
    """What the simulation needs beside the bars, read and checked before the strategy runs."""

    funding: pl.DataFrame
    ticks: dict[str, float]
    data_version: str


@dataclass(frozen=True)
class _Assessment:
    implementation: _Implementation
    verdicts: list[VerdictRecord]
    placebo: PlaceboDiagnosticResult | None
    trade_summary: dict[str, Any]
    backtest_summary: dict[str, Any]
    daily_net: dict[str, float] | None = None  # by date, for the comparison with other Cards


@dataclass(frozen=True)
class _Measured:
    """IS accounting of one implementation, before any judgement."""

    daily: pl.DataFrame  # date, net, trades, turnover (one row per UTC day)
    cost: CostFeasibilityResult
    nav: NAVMetrics
    placebo: PlaceboDiagnosticResult | None
    data_version: str
    fill_times: list[datetime]
    fill_symbols: list[str]
    fill_count: int
    bar_minutes: float
    calendar: tuple[date, date]
    metrics: dict[str, float | None] | None = None
    # Compounded daily NAV returns (one per ``daily`` row) for the statistics; ``None`` on the
    # legacy additive path, whose ``daily["net"]`` is then used as is.
    nav_returns: tuple[float, ...] | None = None
    rank_ic: RankICResult | None = None  # only for a Card that compares symbols


@dataclass(frozen=True)
class _Statistics:
    folds: list[tuple[date, date]]
    walk_forward: WalkForwardResult
    sufficiency: SampleSufficiencyResult
    overlapping_horizon: bool
    hac: HACResult | None
    bootstrap: BootstrapSummary | None


def _compares_symbols(card: HypothesisCard) -> bool:
    """Whatever profile it claims: a model may call a comparison of symbols directional."""
    compare = (card.map_cell or {}).get("compare")
    return _CROSS_SECTION_PROFILE in card.profiles or compare == COMPARISONS[1]


def _holding_minutes(card: HypothesisCard, bar_minutes: float) -> float:
    """The declared horizon, or zero. Of two statements the longer one is the cautious reading.

    It ends at ``_LONGEST_HOLDING``, beyond any window, so that no declaration overflows.
    """
    bars = card.primary_estimand.get("horizon_bars")
    seconds = duration_seconds(card.primary_estimand.get("horizon"))
    stated = max(
        min(bars, _LONGEST_HOLDING) * bar_minutes if type(bars) is int and bars >= 1 else 0.0,
        seconds / 60 if seconds is not None else 0.0,
    )
    return min(stated, float(_LONGEST_HOLDING))


class _BarsRead:
    """What a loader has read: rows for the exposure, and bars that no strategy may get.

    Judged on the frames as the archive holds them, before a cast could hide anything.
    """

    def __init__(self) -> None:
        self.rows = 0
        self._assumed = False
        self._unusable: dict[tuple[str, str], tuple[int, datetime | None]] = {}

    def add(self, bars: pl.DataFrame) -> None:
        self.rows += bars.height
        schema = bars.select(_BAR_COLUMNS).schema
        ts = pl.col("ts")
        needs = {
            "a timestamp on a minute": ts == ts.dt.truncate("1m"),
            f"finite numbers for {', '.join(_BAR_VALUES)}": pl.all_horizontal(
                pl.col(name).is_finite()
                if schema[name].is_float() or schema[name].is_integer()
                else pl.lit(False)
                for name in _BAR_VALUES
            ),
            "a positive close": pl.col("close").cast(pl.Float64, strict=False) > 0,
        }
        if "available_ms" in bars.columns:
            # A signal at bar t fills at the close of bar t+1, so bar t must be known before.
            execution_ms = ts.dt.epoch("ms") + 2 * _MINUTE_MS - 1
            needs["an availability before their execution"] = pl.col("available_ms") < execution_ms
        else:
            # The rule of the orders path: a bar without the column was known at its close.
            self._assumed = self._assumed or bars.height > 0
        for need, met in needs.items():
            unusable = bars.filter(met.fill_null(False).not_())
            for symbol, count, first in (
                unusable.group_by("symbol").agg(pl.len(), ts.min()).iter_rows()
            ):
                known, earliest = self._unusable.get((need, symbol), (0, None))
                stamps = [at for at in (earliest, first) if at is not None]
                self._unusable[need, symbol] = (known + count, min(stamps, default=None))

    def availability(self) -> str:
        """Where the availability of the bars comes from, once every one of them is usable."""
        if self._unusable:
            raise _DataGapError(
                "; ".join(
                    f"{symbol} has {count} bars without {need}, "
                    f"first {first.isoformat() if first else 'at an unknown time'}"
                    for (need, symbol), (count, first) in sorted(self._unusable.items())
                )
            )
        return "assumed at bar close" if self._assumed else "recorded"


class _DataGapError(ValueError):
    """The archive lacks what a Card needs or holds it malformed; nothing about the Card."""


class _ExecutionError(ValueError):
    """An implementation did not produce data conforming to the execution contract."""


def _iso_ms(stamp_ms: int) -> str:
    return datetime.fromtimestamp(stamp_ms / 1000, UTC).isoformat()


def _on_settlement_minutes(funding: pl.DataFrame) -> pl.DataFrame:
    """Drop the archive's stamping delay, and refuse any stamp that is not such a delay."""
    minute = pl.col("ts").dt.truncate("1m")
    late = funding.filter(pl.col("ts") - minute > _MAX_SETTLEMENT_DELAY)
    if late.height:
        raise _DataGapError(
            f"Funding settlement of {late['symbol'][0]} at {late['ts'][0]} is more than "
            f"{_MAX_SETTLEMENT_DELAY // timedelta(milliseconds=1)} ms after its minute"
        )
    settled = funding.with_columns(minute)
    shared = settled.filter(pl.struct("symbol", "ts").is_duplicated())
    if shared.height:
        raise _DataGapError(
            f"Two funding settlements of {shared['symbol'][0]} fall on {shared['ts'][0]}"
        )
    return settled


class CycleController:
    def __init__(
        self,
        *,
        mandate: ResearchMandate,
        ledger: AppendOnlyLedger,
        budget_mgr: BudgetManager,
        prompt_compiler: PromptCompiler,
        context_compiler: ContextCompiler,
        gateway: ModelGateway,
        data_bridge: CryptoLegacyDataBridge,
        knowledge_store: FTSKnowledgeStore,
        triage_engine: DeterministicTriageEngine,
        own_judge: OwnStage0To3Judge,
        sandbox_runner: DockerTierARunner,
        memory: MemoryPlan,
        slot_allocator: SlotAllocatorProtocol | None = None,
        map_updater: MapUpdaterProtocol | None = None,
        skill_dir: Path | None = None,
        backtest: _BACKTEST | None = None,
        observation_bounds: tuple[str, str] | None = None,
        evrl_mode: EvrlMode = "LITE",
        sync_procedural_lessons: bool = False,
    ) -> None:
        if (
            ledger.zone is not ZoneId.ZONE_A
            or mandate.zone is not ZoneId.ZONE_A
            or data_bridge._allow_zone_b_sealed
        ):
            raise ZoneAccessDeniedError("EVRL-Lite requires a Zone A mandate and ledger")
        if evrl_mode not in ("LITE", "FULL"):
            raise PolicyViolationError(f"unknown EVRL mode {evrl_mode!r}")
        if not isinstance(sync_procedural_lessons, bool):
            raise TypeError("sync_procedural_lessons must be a bool")
        self.evrl_mode: EvrlMode = evrl_mode
        self._sync_lessons = sync_procedural_lessons
        self._policy = resolve_mandate_policy(mandate)
        self.mandate = mandate
        self.ledger = ledger
        self._contexts = context_compiler
        self._bridge = data_bridge
        self._knowledge = knowledge_store
        self._triage = triage_engine
        self._judge = own_judge
        self._sandbox = sandbox_runner
        self._slots = slot_allocator if slot_allocator is not None else FixedSlotAllocator()
        self._map = map_updater if map_updater is not None else BasicEvrlLiteMapUpdater()
        self._gateway = gateway
        self._hypothesis_cap = budget_mgr.campaign_hypotheses
        self._skills = SkillRunner(
            mandate, budget_mgr, prompt_compiler, context_compiler, gateway, ledger
        )
        self._autopsy = AutopsyAndLessonExtractor(
            prompt_compiler,
            context_compiler,
            gateway,
            skill_dir or _ROOT / "skills",
            skill_runner=self._skills,
        )
        self._eda_cap = min(3, self._policy.budgets.max_eda_per_question)
        self._eda = BoundedEDARunner(
            data_bridge, budget_mgr, ledger, max_eda_per_question=self._eda_cap
        )
        # Production IS (no injected backtest) asks for the unified target-position contract.
        self._unified_contract = backtest is None
        self._backtest = backtest if backtest is not None else self._legacy_backtest
        self._memory = memory
        self._factsheet = yaml.safe_load(
            (_ROOT / self._policy.cost.factsheet).read_text(encoding="utf-8")
        )
        self._mutex = ledger.db_path.with_suffix(".cycle.lock")
        self._observation_window = dict(self._window("discovery"))
        if observation_bounds is not None:
            start, end = observation_bounds
            lower = datetime.fromisoformat(self._observation_window["start_utc"])
            upper = datetime.fromisoformat(self._observation_window["end_utc"])
            if not lower <= datetime.fromisoformat(start) <= datetime.fromisoformat(end) <= upper:
                raise PolicyViolationError("Fixed monitoring range is outside the mandate")
            self._observation_window.update(start_utc=start, end_utc=end)

    def _window(self, name: str) -> dict[str, Any]:
        matches = [
            window for window in self.mandate.allowed_windows if window.get("window") == name
        ]
        if len(matches) != 1:
            raise PolicyViolationError(f"Expected exactly one {name} window in the mandate")
        return matches[0]

    def _event(
        self,
        ledger: AppendOnlyLedger,
        kind: str,
        key: str,
        payload: dict[str, Any],
        *,
        node_id: str = "local",
        spec_hash: str | None = None,
    ) -> None:
        event_id = f"evrl:{self.mandate.campaign_id}:{kind}:{key}"
        ledger.append_event(
            LedgerEvent(
                event_id=event_id,
                event_type=kind,
                timestamp=utc_now_iso(),
                actor="cycle_controller",
                node_id=node_id,
                campaign_id=self.mandate.campaign_id,
                silo=self.mandate.silo,
                spec_hash=spec_hash if spec_hash is not None else canonical_json_hash(payload),
                policy_version=self.mandate.policy_version,
                visibility="LOCAL",
                idempotency_key=event_id,
                payload=payload,
            )
        )

    def _orient(self, cycle_idx: int, seed: int) -> tuple[dict[str, Any], list[ContextItem]]:
        campaign = self.mandate.campaign_id
        cells = [
            {
                **_payload(row),
                **{key: row[key] for key in ("label", "mechanism_family")},
                **{key: row[key] for key in ("data_category", "horizon_bucket", "representation")},
            }
            for row in self.ledger.query_events(
                table="map_cells", filters={"silo": self.mandate.silo}
            )
        ]
        map_cells = list(cells)
        explored = {cell["mechanism_family"] for cell in cells if cell["label"] != "UNEXPLORED"}
        cells.extend(
            {
                "label": "UNEXPLORED",
                "mechanism_family": family,
                "data_category": "BARS",
                "data_available": True,
            }
            for family in approved_families()
            if family not in explored | _FAMILIES_WITHOUT_BARS
        )
        notable: list[dict[str, Any]] = []
        if cycle_idx > 0:
            observations = self.ledger.query_events(
                table="observations",
                filters={
                    "campaign_id": campaign,
                    "cycle_id": f"{campaign}:{cycle_idx - 1}",
                },
            )
            notable = [_payload(row) for row in observations if _payload(row)["is_notable"]]
            cells.extend(
                {"observation_refs": [row["observation_id"]], "panel": _payload(row)["panel_id"]}
                for row in observations
                if _payload(row)["is_notable"]
            )
        # A later row of the same lesson replaces it, for instance once its run turned out invalid.
        current = {
            row["lesson_id"]: row
            for row in self.ledger.query_events(table="lessons", limit=100_000)
        }
        known = [
            lesson
            for row in sorted(current.values(), key=lambda row: row["seq_id"])
            if row["status"] == "ACTIVE"
            and (lesson := _payload(row)).get("scope", {}).get("campaign_id") == campaign
        ]
        # What was learned about the market comes first, however many gaps came after it.
        market = [row for row in known if row.get("type") not in _PROCEDURE_LESSONS][-_LESSONS:]
        rest = [row for row in known if row.get("type") in _PROCEDURE_LESSONS]
        lessons = [*rest[max(0, len(rest) - _LESSONS + len(market)) :], *market]
        atom_limit = 12
        atoms_by_id: dict[str, dict[str, Any]] = {}
        for keyword in self._knowledge_queries(notable, map_cells, lessons):
            for atom in self._knowledge.search(keyword, limit=atom_limit):
                atoms_by_id.setdefault(atom["atom_id"], atom)
        cells.extend(
            {
                "atom_id": atom["atom_id"],
                "pool": atom["pool"],
                "name": atom["name"],
                "analogy": atom["is_public_literature"],
                "body": atom["body_text"],
                "scope": atom["evidence_scope"],
                "provenance": atom["claim_type"],
            }
            for atom in list(atoms_by_id.values())[:atom_limit]
        )
        factsheet = _item(
            "factsheet",
            "POLICY",
            {
                "cost_basis": self._policy.cost.stage_3_primary_cost_model,
                "profiles": self._evaluable_profiles(),
                "dataset_ids": self.mandate.allowed_dataset_ids,
            },
        )
        contexts = [factsheet]
        for i, cell in enumerate(cells):
            contexts.append(_item(f"cell:{i}", "ATOM", cell))
        for lesson in lessons:
            contexts.append(_item(lesson["lesson_id"], "DEV_LESSON", lesson))
        pack = self._contexts.compile(
            role="DIRECTOR",
            task_id="orient",
            context_mode="KNOWLEDGE",
            candidates=contexts,
            strict=True,
        )
        slots = self._slots.allocate(
            campaign_id=campaign,
            cycle_idx=cycle_idx,
            seed=seed,
            available_map_cells=cells,
            open_contradictions=[
                lesson for lesson in lessons if lesson.get("type") == "CONTRADICTION"
            ],
            lessons=lessons,
        )
        return (
            {
                "cycle_id": f"{campaign}:{cycle_idx}",
                "cycle_idx": cycle_idx,
                "seed": seed,
                "slots": slots,
                "context_snapshot_id": pack.snapshot_id,
                "max_eda_requests": self._eda_cap,
            },
            [factsheet],
        )

    def _knowledge_queries(
        self,
        observations: Sequence[dict[str, Any]],
        cells: Sequence[dict[str, Any]],
        lessons: Sequence[dict[str, Any]],
    ) -> tuple[str, ...]:
        """Knowledge search terms, most specific first (§14).

        Terms come from the previous cycle's notable observations, the silo's active map
        cells and recent active lessons (newest first). Without any such term the default
        queries apply. The mandate objective and focus profiles always follow. The result is
        deduplicated and bounded.
        """
        cycle_terms: list[str] = []
        for observation in observations:
            inner = observation.get("payload")
            details = inner if isinstance(inner, dict) else {}
            cycle_terms.extend(
                _keywords(
                    observation.get("panel_id"),
                    details.get("transform"),
                    details.get("statistic"),
                    details.get("panel"),
                )
            )
        for cell in cells:
            cycle_terms.extend(
                _keywords(
                    cell.get("label"), cell.get("mechanism_family"), cell.get("data_category")
                )
            )
        for lesson in reversed(lessons):
            cycle_terms.extend(_keywords(lesson.get("next_test")))
        queries = list(dict.fromkeys(cycle_terms))[:_MAX_CYCLE_QUERIES]
        if not queries:
            queries = list(_DEFAULT_KNOWLEDGE_QUERIES)
        profiles = [
            profile.get("description")
            for profile in self._evaluable_profiles()
            if isinstance(profile, dict)
        ]
        for term in _keywords(self.mandate.objective, profiles):
            if term not in queries:
                queries.append(term)
        return tuple(queries[:_MAX_KNOWLEDGE_QUERIES])

    def _observe(self) -> list[ContextItem]:
        window = self._observation_window
        records = run_fixed_monitoring(
            self._bridge,
            _ROOT / "policies/observation_panels.yaml",
            start_utc=window["start_utc"],
            end_utc=window["end_utc"],
            ledger=self.ledger,
        )
        return [_item(record.query_id, "OBSERVATION", asdict(record)) for record in records]

    def _explore(
        self,
        cycle_id: str,
        observations: list[ContextItem],
    ) -> tuple[list[ContextItem], str]:
        supported = sorted(
            ALLOWED_STATISTICS.intersection(self.mandate.allowed_statistics or ALLOWED_STATISTICS)
        )
        if not supported:
            return [], "NO_MANDATE_APPROVED_CROSS_EDA_STATISTIC"
        window = self._window("discovery")
        # The registered mandate uses *_utc; the bounded EDA API consumes start/end.
        mandate = self.mandate.model_copy(
            update={
                "allowed_windows": [
                    {
                        **window,
                        "start": window["start_utc"],
                        "end": window["end_utc"],
                        "zone_label": "DISCOVERY",
                    }
                ]
            }
        )
        requirements = self._eda.requirements(
            mandate, observed_until=self._observation_window["end_utc"]
        )
        refs = [item.item_id for item in observations]
        results: list[ContextItem] = []
        question = self.mandate.objective
        for attempt in range(self._eda_cap):
            try:
                request = self._skills.run(
                    skill="eda_plan",
                    role="RESEARCHER",
                    mode="EMPIRICAL",
                    cycle_id=cycle_id,
                    inputs={"observation_refs": refs, "research_question": question},
                    items=[
                        _item("eda-policy", "POLICY", {"statistics": supported, "window": window}),
                        *observations,
                        *results,
                    ],
                    artifact_schema=with_requirements(EDARequest.model_json_schema(), requirements),
                )
                parsed = EDARequest.model_validate(
                    {
                        **request.artifact,
                        "eda_request_id": f"{cycle_id}:eda:{attempt + 1}",
                        "question_id": f"{cycle_id}:question",
                        "observation_refs": refs,
                    }
                )
            except ArtifactRejectedError:
                return results, "EDA_REQUEST_REJECTED"
            except ValidationError as exc:
                self._skills.rejection("eda_plan", cycle_id, None, _validation_reason(exc))
                return results, "EDA_REQUEST_REJECTED"
            try:
                measured = self._eda.execute_request(
                    parsed,
                    mandate=mandate,
                    current_question_attempts=attempt,
                )
            except (BudgetExceededError, PolicyViolationError, LookaheadViolationError):
                return results, "EDA_REQUEST_REJECTED"
            # The per-bar series stays in the ledger; it would crowd the summary out of a prompt.
            measured.pop("rolling_correlations", None)
            asked = parsed.model_dump(mode="json", include=_EDA_DEFINITION)
            result = _item(parsed.eda_request_id, "EDA_RESULT", {"request": asked, **measured})
            interpret = partial(
                self._skills.run,
                skill="eda_interpret",
                role="RESEARCHER",
                mode="EMPIRICAL",
                cycle_id=cycle_id,
                inputs={
                    "eda_request_ref": parsed.eda_request_id,
                    "eda_result_ref": result.item_id,
                    "research_question": question,
                },
                items=[result],
                artifact_schema=_object_schema(
                    {
                        "finding": {"type": "string"},
                        "next_action": {
                            "enum": ["PROPOSE_CARD", "REQUEST_ONE_EDA", "DATA_GAP", "STOP_SCOPE"]
                        },
                    },
                    "finding",
                    "next_action",
                ),
            )
            try:
                interpretation = interpret()
            except ArtifactRejectedError:
                # The measurement stands without the model's reading of it.
                results.append(
                    _item(
                        result.item_id,
                        "EDA_RESULT",
                        {"request": asked, "measured": measured, "interpretation": None},
                    )
                )
                return results, "EDA_INTERPRETATION_REJECTED"
            results.append(
                _item(
                    result.item_id,
                    "EDA_RESULT",
                    {
                        "request": asked,
                        "measured": measured,
                        "interpretation": interpretation.artifact,
                    },
                )
            )
            action = str(interpretation.artifact["next_action"])
            if action != "REQUEST_ONE_EDA":
                return results, action
        return results, "EDA_CAP_REACHED"

    def _evaluable_profiles(self) -> list[dict[str, str]]:
        """The focus of the mandate without the profiles no Card can be judged on here."""
        closed = set(_MISSING_STATISTICS)
        if self._memory.max_symbols < self._policy.thresholds.cross_section.min_symbols:
            closed.add(_CROSS_SECTION_PROFILE)
        return [
            profile
            for profile in self._policy.focus.profiles
            if profile.get("profile") not in closed
        ]

    def _card_requirements(self, route: str, taken: Sequence[str] = ()) -> list[str]:
        """Everything a Card must satisfy to be registered and then backtested in-sample.

        ``taken`` names the ideas of this campaign without their results.
        """
        window = self._window("is")
        family = (
            f"map_cell.mechanism_family may be {_PROPOSED_NEW}."
            if route == "OPEN_DISCOVERY"
            else f"map_cell.mechanism_family must not be {_PROPOSED_NEW} in this slot."
        )
        return [
            *card_requirements(),
            *self._triage.requirements(self._policy),
            (
                "primary_estimand.symbols is a non-empty list of instrument names exactly as in "
                "the bars (Binance USDT-M perpetual names such as BTCUSDT). Every one must have "
                f"a bar for every minute from {window['start_utc']} to {window['end_utc']}, so it "
                "was listed before that window began and traded throughout."
            ),
            (
                f"primary_estimand.symbols names at most {self._memory.max_symbols} different symbols: "
                "the memory of this host cannot hold a larger one-minute backtest in the chosen "
                f"{self._memory.mode} mode. A larger Card is not run ({HOST_CAPACITY})."
            ),
            *(
                [
                    (
                        "The host runs the window in pieces, so the signal at bar t may depend on at "
                        f"most the {self._max_lookback()} one-minute bars before t. No expanding "
                        "window, no statistic since the start of the data, and no position whose "
                        "entry can be older than that."
                    ),
                    (
                        "The host first tests the strategy on groups of only "
                        f"{self._memory.group_symbols} of the symbols that together cover all of "
                        "them, so the trading rule must be defined for any such group and hold "
                        "positions with it: size any selection by the number of symbols present."
                    ),
                ]
                if self._splits
                else []
            ),
            (
                f"profiles must not contain {' or '.join(_MISSING_STATISTICS)}: the statistics "
                "they require are not implemented yet, so such a Card is not run "
                f"({STATISTIC_NOT_IMPLEMENTED})."
            ),
            self._cross_section_requirement(),
            (
                f"Only cost_feasibility.basis.order_type {listed(SUPPORTED_ORDER_TYPES)} can be "
                "backtested: a Card with any other order type never gets a valid run."
            ),
            (
                "The strategy sees one-minute bars with only these columns: "
                f"{', '.join(_BAR_COLUMNS)}. The trading signal must be computable from them; "
                "funding and every other dataset are not available to it."
            ),
            (
                "The strategy gets the bars of all symbols at once and must fit the sandbox "
                f"with its working copies: {self._sandbox_limits()} {self._bar_size()}"
            ),
            (
                "Inside primary_estimand, never at the top level of the Card, the host also reads "
                "these optional keys: lookback_bars (integer, at least 0) and horizon_bars "
                "(integer, at least 1), both counted in one-minute bars, endogenous_position "
                "(boolean) and overlapping_horizon (boolean)."
            ),
            family,
            (
                f"map_cell.signal is one of {listed(SIGNALS)}: does the position follow the past "
                "return it is based on (CONTINUATION), go against it (REVERSAL), or rest on "
                f"something else (OTHER)? map_cell.compare is one of {listed(COMPARISONS)}: is a "
                "symbol traded on its own data or on its rank among the symbols? The host fills in "
                f"the other coordinates. Use {UNRESOLVED} when no listed family fits."
            ),
            (
                "A Card with the same signal and compare as another root, and with lookback_bars "
                "and horizon_bars both within a factor of two of it, is a near duplicate and is "
                f"not run. Taken so far: {'; '.join(taken) if taken else 'none'}."
            ),
            (
                "card_id, root_id, version, campaign_id, cycle_id, slot, sample_id and the "
                "manifest fields are overwritten by the host: write any non-blank text for "
                "card_id and root_id and leave the others out."
            ),
        ]

    def _cross_section_requirement(self) -> str:
        rule = self._policy.thresholds.cross_section
        too_few = self._memory.max_symbols < rule.min_symbols
        return (
            f"A Card with profile {_CROSS_SECTION_PROFILE} or map_cell.compare {COMPARISONS[1]} "
            f"names at least {rule.min_symbols} symbols, or it is not run ({TOO_FEW_SYMBOLS})"
            + (", so this host can run none. " if too_few else ". ")
            + "It is also judged on the daily rank correlation between the positions decided at "
            "the 00:00 UTC bar and the returns over the declared horizon after execution: the "
            "mean must be significantly above zero, "
            f"{rule.positive_months} of {rule.of_months} months positive, and at least "
            f"{rule.min_days} days and {rule.min_day_share:.0%} of all days must have positions "
            "that differ between symbols."
        )

    def _sandbox_limits(self) -> str:
        config = self._sandbox.config
        return (
            f"{config.memory_limit} memory, {config.cpus} CPUs, {config.timeout_sec} s wall time "
            "per run and no network."
        )

    def _bar_size(self) -> str:
        window = self._window("is")
        start, end = (datetime.fromisoformat(window[key]) for key in ("start_utc", "end_utc"))
        rows = (end - start) // timedelta(minutes=1) + 1
        if self._splits:
            longest = max(last - first + 1 for first, last in self._pieces()) // _MINUTE_MS
            rows = longest + self._memory.overlap_days * 1440 + self._max_lookback()
        size = rows * _BAR_ROW_BYTES / 1024**3
        return (
            f"One symbol has {'at most ' if self._splits else ''}{rows} rows, about {size:.2f} GB "
            "in memory before any computation."
        )

    def _pieces(self) -> list[tuple[int, int]]:
        """The in-sample window as millisecond bounds: one piece unless the run splits it."""
        window = self._window("is")
        start, end = (
            round(datetime.fromisoformat(window[key]).timestamp() * 1000)
            for key in ("start_utc", "end_utc")
        )
        if self._memory.mode == "parallel":
            return [(start, end)]
        return day_pieces(start, end, self._memory.piece_days)

    @property
    def _splits(self) -> bool:
        return len(self._pieces()) > 1

    def _max_lookback(self) -> int:
        """Most bars of history a split run can prove: the shortest piece less the overlap."""
        shortest = min(last - first + 1 for first, last in self._pieces()) // _MINUTE_MS
        return shortest - self._memory.overlap_days * 1440

    def _generate(
        self,
        plan: dict[str, Any],
        base: list[ContextItem],
        observations: list[ContextItem],
    ) -> tuple[list[HypothesisCard], list[dict[str, Any]]]:
        """One Card per slot, and the slots whose answer never met the Card contract."""
        cards: list[HypothesisCard] = []
        rejected: list[dict[str, Any]] = []
        cycle_id = plan["cycle_id"]
        ideas = self._triage.tested_ideas(self.mandate.campaign_id)
        taken = list(dict.fromkeys(str(idea) for _, idea in ideas))
        for slot in plan["slots"]:
            route = slot["route"]
            sampling = slot["effective_route"]
            sample = f"{cycle_id}:{slot['slot_idx']}"
            card_id = "card_" + canonical_json_hash({"sample": sample, "seed": plan["seed"]})
            # Give each lesson its own compiler entry and keep its payload out of the task item.
            lesson_items = [
                _item(entry["lesson_id"], "DEV_LESSON", entry)
                for entry in slot["context"]
                if "lesson_id" in entry
            ]
            task = _item(
                f"slot:{sample}",
                "TASK",
                {
                    **slot,
                    "context": [entry for entry in slot["context"] if "lesson_id" not in entry],
                },
            )
            evidence = [*base, task, *lesson_items]
            if sampling in {"R01", "OPEN_DISCOVERY"} or route == "OPEN_DISCOVERY":
                evidence.extend(observations)
            question = {
                "route": sampling,
                "policy_slot": route,
                "sample": slot["slot_idx"],
                "scope": self.mandate.objective,
            }
            if route == "OPEN_DISCOVERY":
                question["instruction"] = (
                    "Propose a new mechanism family if warranted (PROPOSED_NEW)."
                )
                try:
                    discovery = self._skills.run(
                        skill="open_discovery",
                        role="RESEARCHER",
                        mode="EMPIRICAL",
                        cycle_id=cycle_id,
                        inputs={"discovery_scope": question},
                        items=evidence,
                        artifact_schema=_object_schema(
                            {"question": {"type": "string", "minLength": 1}}, "question"
                        ),
                    )
                except ArtifactRejectedError as exc:
                    rejected.append(_rejected_slot(card_id, route, str(exc)))
                    continue
                question["discovery_question"] = str(discovery.artifact["question"])
            schema = card_artifact_schema()
            extra = (_PROPOSED_NEW,) if route == "OPEN_DISCOVERY" else ()
            schema["properties"]["map_cell"] = map_cell_schema(*extra)
            schema["required"] = [*schema["required"], "map_cell"]
            try:
                result = self._skills.run(
                    skill="hypothesis_card",
                    role="RESEARCHER",
                    mode="KNOWLEDGE",
                    cycle_id=cycle_id,
                    card_id=card_id,
                    inputs={
                        "research_question": question,
                        "evidence_refs": [item.item_id for item in evidence],
                    },
                    items=evidence,
                    artifact_schema=with_requirements(
                        schema, self._card_requirements(route, taken)
                    ),
                )
            except ArtifactRejectedError as exc:
                rejected.append(_rejected_slot(card_id, route, str(exc)))
                continue
            raw = result.artifact
            parent_refs = [
                entry["hypothesis_version"]
                for entry in slot["context"]
                if isinstance(entry.get("hypothesis_version"), str)
                and entry.get("type") not in {"ECONOMIC_REJECT", "CLOSED_SCOPE"}
            ]
            root_id, parents = card_id, []
            if (
                route == "R06"
                and len(raw.get("parents", [])) == 1
                and raw["parents"][0] in parent_refs
            ):
                parent = raw["parents"][0].rsplit(":v", 1)[0]
                matching = self.ledger.query_events(
                    table="cards",
                    filters={"campaign_id": self.mandate.campaign_id, "card_id": parent},
                )
                if matching:
                    root_id, parents = matching[-1]["root_id"], [raw["parents"][0]]
            try:
                card = HypothesisCard.model_validate(
                    {
                        **raw,
                        "map_cell": located(raw),
                        "card_id": card_id,
                        "root_id": root_id,
                        "parents": parents,
                        "version": 1,
                        "campaign_id": self.mandate.campaign_id,
                        "silo": self.mandate.silo,
                        "cycle_id": cycle_id,
                        "slot": route,
                        "sample_id": sample,
                        "context_snapshot_id": result.snapshot_id,
                        "model_manifest_id": result.model_id,
                    }
                )
            except ValidationError as exc:
                # A rule JSON Schema cannot express, such as explanations sharing one id.
                reason = _validation_reason(exc)
                self._skills.rejection("hypothesis_card", cycle_id, card_id, reason)
                rejected.append(_rejected_slot(card_id, route, reason))
                continue
            if (card.map_cell or {}).get(
                "mechanism_family"
            ) == _PROPOSED_NEW and route != "OPEN_DISCOVERY":
                raise PolicyViolationError("PROPOSED_NEW requires an OPEN_DISCOVERY slot")
            cards.append(card)
            if (idea := idea_of(card)) is not None and str(idea) not in taken:
                taken.append(str(idea))
        return cards, rejected

    @staticmethod
    def _universe(card: HypothesisCard) -> list[str]:
        """The distinct symbols of a well-formed universe, in bar order."""
        universe = card.primary_estimand.get("symbols")
        if (
            not isinstance(universe, list)
            or not universe
            or any(not isinstance(symbol, str) or not symbol for symbol in universe)
        ):
            raise _ExecutionError("The registered primary estimand must declare symbols")
        return sorted(set(cast(list[str], universe)))

    def _check_order_type(self, card: HypothesisCard) -> None:
        """Refuse what the simulator cannot account for before any bar is loaded."""
        order_type = card.cost_feasibility.basis.get("order_type")
        if self._unified_contract and order_type not in SUPPORTED_ORDER_TYPES:
            raise _ExecutionError(
                f"order_type {order_type!r} cannot be backtested; "
                f"supported: {listed(SUPPORTED_ORDER_TYPES)}"
            )

    @staticmethod
    def _missing_statistic(card: HypothesisCard) -> str | None:
        """Why nothing could judge this Card however it performs, else ``None``."""
        missing = [
            f"{statistic} (profile {profile})"
            for profile, statistic in _MISSING_STATISTICS.items()
            if profile in card.profiles
        ]
        if not missing:
            return None
        return f"required statistic not implemented: {', '.join(missing)}; not run"

    def _too_few_symbols(self, card: HypothesisCard) -> str | None:
        """Why a Card that compares symbols names too few of them, else ``None``."""
        if not _compares_symbols(card):
            return None
        try:
            size = len(self._universe(card))
        except _ExecutionError:
            return None  # its run records that failure
        least = self._policy.thresholds.cross_section.min_symbols
        if size >= least:
            return None
        return f"a comparison of symbols needs at least {least} of them, not {size}; not run"

    def _above_capacity(self, card: HypothesisCard) -> str | None:
        """Why this host cannot backtest an otherwise runnable Card, else ``None``."""
        try:
            self._check_order_type(card)
            size = len(self._universe(card))
        except _ExecutionError:
            return None  # not runnable on any host: its run records that failure
        if size <= self._memory.max_symbols:
            return None
        return (
            f"{size} symbols exceed the {self._memory.max_symbols} this host can backtest "
            f"in {self._memory.mode} mode (policies/budget_defaults.yaml compute.memory_modes); "
            "not run"
        )

    def _archive_data(
        self, card: HypothesisCard, entry: str, store: Path, metadata: dict[str, Any]
    ) -> tuple[pl.DataFrame, list[pl.LazyFrame], _CostData]:
        """Everything that the Card reads from the archive, checked before its strategy runs.

        Later steps read nothing from the archive, so what fails there is the Card's own fault.
        Whatever is absent or malformed here raises ``_DataGapError``.
        """
        symbols = self._universe(card)
        try:
            if self._splits:
                bars = pl.DataFrame()
                stored = self._stored_bars(card, store, metadata)
            else:
                bars = self._bars(card, entry, metadata)
                stored = [bars.lazy()]
            metadata["missing_minutes"] = self._missing_minutes(card, stored)
            return bars, stored, self._cost_data(card, entry, pl.concat(stored))
        except _DataGapError:
            raise
        except MissingPartitionError as exc:  # it concerns every symbol of the Card
            raise _DataGapError(f"{', '.join(symbols)}: {exc}") from exc
        except (ValueError, pl.exceptions.PolarsError) as exc:
            raise _DataGapError(f"The archive data is malformed: {exc}") from exc

    def _cost_data(self, card: HypothesisCard, entry: str, bars: pl.LazyFrame) -> _CostData:
        """The funding and tick costs of the whole window, complete for every symbol."""
        symbols, window = self._universe(card), self._window("is")
        recorded = self._bridge.load_bars_window(
            "funding",
            "perp",
            logical_window="is",
            start_utc=window["start_utc"],
            end_utc=window["end_utc"],
            symbols=symbols,
        )
        funding = _on_settlement_minutes(recorded)
        self._require_funding(funding, symbols)
        validate_funding(funding, symbols)
        self._require_settlement_bars(funding, bars)
        try:
            ticks = self._bridge.load_tick_bp_table()
        except FileNotFoundError as exc:
            raise _DataGapError(f"{', '.join(symbols)}: the archive has no tick sizes") from exc
        if unpriced := [symbol for symbol in symbols if symbol not in ticks]:
            raise _DataGapError(f"No tick size for {unpriced}: slippage cannot be costed")
        _, data_version = self._bridge._data_root()
        # The legacy engine gets the feed as recorded.
        return _CostData(funding if entry == FORECAST_ENTRY else recorded, ticks, data_version)

    def _bars(self, card: HypothesisCard, entry: str, metadata: dict[str, Any]) -> pl.DataFrame:
        """The whole window in memory."""
        window = self._window("is")
        # One symbol at a time: a dozen symbols of the whole archive table, sorted together,
        # need several times the memory of the result.
        parts = []
        with self._exposing(card) as read:
            for symbol in self._universe(card):
                part = self._bridge.load_bars_window(
                    "bars_1m",
                    "perp",
                    logical_window="is",
                    start_utc=window["start_utc"],
                    end_utc=window["end_utc"],
                    symbols=[symbol],
                )
                read.add(part)
                contract = part.select(_BAR_COLUMNS)
                if entry == FORECAST_ENTRY:
                    # Exactly the columns of its contract. Orders keep every column: the host
                    # checks their clock against the bars' own ``available_ms``.
                    part = contract
                parts.append(part.sort("ts"))
        metadata["bar_availability"] = read.availability()
        return pl.concat(parts, rechunk=False)

    def _stored_bars(
        self, card: HypothesisCard, store: Path, metadata: dict[str, Any]
    ) -> list[pl.LazyFrame]:
        """The window as one parquet file per piece, for a forecast; only one is in memory."""
        universe = self._universe(card)
        stored: list[pl.LazyFrame] = []
        with self._exposing(card) as read:
            for number, bounds in enumerate(self._pieces()):
                start, end = (datetime.fromtimestamp(ms / 1000, UTC).isoformat() for ms in bounds)
                piece = self._bridge.load_bars_window(
                    "bars_1m",
                    "perp",
                    logical_window="is",
                    start_utc=start,
                    end_utc=end,
                    symbols=universe,
                )
                read.add(piece)
                path = store / f"bars-{number:03d}.parquet"
                piece.select(_BAR_COLUMNS).sort("symbol", "ts").write_parquet(path)
                stored.append(pl.scan_parquet(path))
        metadata["bar_availability"] = read.availability()
        return stored

    def _missing_minutes(self, card: HypothesisCard, stored: list[pl.LazyFrame]) -> dict[str, int]:
        """Minutes without a bar for each symbol of the Card, once all of them span the window.

        A declared symbol that has no bar on the first or the last day of the window, or in a
        whole piece of it, or lacks a bar that another symbol has, raises ``_DataGapError``. A
        shorter gap that all symbols share is only counted.
        Both memory modes judge the pieces of split mode, so they give the same answer.
        A repeated bar raises too.
        """
        stamp = pl.col("ts").dt.epoch("ms")
        bounds = self._pieces()
        pieces = stored
        if not self._splits:
            bounds = day_pieces(*bounds[0], self._memory.piece_days)
            pieces = [stored[0].filter(stamp.is_between(*piece)) for piece in bounds]
        by_piece = [
            piece.group_by("symbol")
            .agg(
                pl.col("ts").min().alias("first"),
                pl.col("ts").max().alias("last"),
                pl.col("ts").n_unique().alias("bars"),
                pl.len().alias("rows"),
            )
            .collect()
            for piece in pieces
        ]
        for row in pl.concat(by_piece).sort("first", "symbol").iter_rows(named=True):
            if repeated := row["rows"] - row["bars"]:
                raise _DataGapError(
                    f"{row['symbol']} has {repeated} repeated bars from {row['first'].isoformat()}"
                )
        spans = {
            row["symbol"]: row
            for row in pl.concat(by_piece)
            .group_by("symbol")
            .agg(
                pl.col("first").min(),
                pl.col("last").max(),
                pl.col("bars").sum(),
                pl.len().alias("pieces"),
            )
            .iter_rows(named=True)
        }
        grid = pl.concat([piece.select(stamp.unique()).collect() for piece in pieces])
        window = self._window("is")
        start, end = (datetime.fromisoformat(window[key]) for key in ("start_utc", "end_utc"))
        minutes = (end - start) // timedelta(minutes=1) + 1
        problems = []
        for symbol in self._universe(card):
            span = spans.get(symbol)
            if (
                span is None
                or (span["first"].date(), span["last"].date()) != (start.date(), end.date())
                or span["pieces"] < len(bounds)
            ):
                first, last = self._first_gap(stored, symbol)
                problems.append(
                    f"{symbol} lacks {minutes - (span['bars'] if span else 0)} minutes, "
                    f"first gap {first} to {last}"
                )
            elif span["bars"] < grid.height:
                lost = grid.join(self._bar_stamps(stored, symbol), on="ts", how="anti")["ts"]
                problems.append(
                    f"{symbol} lacks {lost.len()} minutes that other symbols have, "
                    f"first {_iso_ms(cast(int, lost.min()))}"
                )
        if problems:
            raise _DataGapError(
                f"The archive does not cover {start.isoformat()} to {end.isoformat()}: "
                f"{'; '.join(problems)}"
            )
        return {symbol: minutes - span["bars"] for symbol, span in sorted(spans.items())}

    @staticmethod
    def _bar_stamps(stored: list[pl.LazyFrame], symbol: str) -> pl.DataFrame:
        """The distinct bar timestamps of one symbol in epoch milliseconds."""
        return pl.concat(
            [
                piece.filter(pl.col("symbol") == symbol)
                .select(pl.col("ts").dt.epoch("ms"))
                .collect()
                for piece in stored
            ]
        ).unique()

    def _first_gap(self, stored: list[pl.LazyFrame], symbol: str) -> tuple[str, str]:
        """The first and the last minute of the first gap in the bars of one symbol."""
        stamps = self._bar_stamps(stored, symbol)["ts"]
        start, end = self._pieces()[0][0], self._pieces()[-1][1]
        edges = np.r_[
            start - _MINUTE_MS, np.sort(stamps.to_numpy()), end - end % _MINUTE_MS + _MINUTE_MS
        ]
        gap = int(np.argmax(np.diff(edges) > _MINUTE_MS))
        return _iso_ms(int(edges[gap]) + _MINUTE_MS), _iso_ms(int(edges[gap + 1]) - _MINUTE_MS)

    def _require_funding(self, funding: pl.DataFrame, symbols: list[str]) -> None:
        """Refuse a feed that lacks settlements of the window: each would count as zero.

        Judged on the whole window in both memory modes, by the rule Zone B uses.
        """
        start, end = self._pieces()[0][0], self._pieces()[-1][1]
        missing = missing_funding(funding, symbols, start, end)
        if missing:
            raise _DataGapError(
                "; ".join(
                    f"{symbol} lacks funding settlements: {len(gaps)} gap{'s'[: len(gaps) - 1]}, "
                    f"first {_iso_ms(gaps[0][0])} to {_iso_ms(gaps[0][1])}"
                    for symbol, gaps in missing.items()
                )
            )

    def _require_settlement_bars(self, funding: pl.DataFrame, bars: pl.LazyFrame) -> None:
        """Refuse bars that lack the one on which a settlement would be charged."""
        key = ["symbol", "ts"]
        settled = funding.select("symbol", pl.col("ts").dt.epoch("ms"))
        present = (
            bars.select("symbol", pl.col("ts").dt.epoch("ms"))
            .filter(pl.col("ts").is_in(settled["ts"].unique().to_list()))
            .collect()
        )
        lost = (
            settled.join(present, on=key, how="anti")
            .group_by("symbol")
            .agg(pl.len().alias("count"), pl.col("ts").min())
            .sort("symbol")
        )
        if lost.height:
            raise _DataGapError(
                "; ".join(
                    f"{symbol} lacks the bar of {count} funding "
                    f"settlement{'s' if count > 1 else ''}, first {_iso_ms(first)}"
                    for symbol, count, first in lost.iter_rows()
                )
            )

    @contextmanager
    def _exposing(self, card: HypothesisCard) -> Iterator[_BarsRead]:
        """Record the bars that the caller adds, also when reading then fails."""
        _, data_version = self._bridge._data_root()  # of what is read, and known to be readable
        read = _BarsRead()
        try:
            yield read
        finally:
            if read.rows:
                self._expose(card, read.rows, data_version)

    def _expose(self, card: HypothesisCard, bars_observed: int, data_version: str) -> None:
        scope = {
            **self._scope(card, 0),
            "data_version": data_version,
            "bars_observed": bars_observed,
        }
        exposure_id = "is_" + canonical_json_hash(scope)
        self.ledger.insert_record(
            "exposures",
            {
                "exposure_id": exposure_id,
                "evidence_scope_json": scope,
                "source": "IS_EXECUTION",
                "actor": "cycle_controller",
            },
            idempotency_key=exposure_id,
        )

    def _docker_signal(
        self,
        strategy: Path,
        spec: Path,
        work: Path,
        bars: pl.DataFrame,
    ) -> pl.DataFrame:
        with process_work_dir("run-", parent=work) as directory:
            data, out = directory / "data", directory / "out"
            data.mkdir()
            out.mkdir()
            bars.write_parquet(data / "bars.parquet")
            result = self._sandbox.run_strategy(
                data_dir=data,
                strategy_file=strategy,
                spec_file=spec,
                output_dir=out,
            )
            if result.host_start_failed:
                raise HostStartFailedError(result.stderr_snippet)
            if result.status != "OK" or result.signals_path is None:
                raise _ExecutionError(f"Tier A {result.status}: {result.stderr_snippet}")
            return pl.read_parquet(result.signals_path)

    def _forecast_requirements(self) -> list[str]:
        """What the sandbox, the leakage audit and the simulator check of a forecast."""
        window = self._window("is")
        packages = re.findall(
            r"^\s+(\w+==[\w.]+)",
            (SANDBOX_DIR / "Dockerfile.tier_a").read_text(encoding="utf-8"),
            re.MULTILINE,
        )
        return [
            (
                "python_source is the complete strategy module. No tool can be run in this job: "
                "the host runs the module afterwards, so claim no test result. Report an "
                "ambiguity in limitations and implement the most literal reading of the Spec; "
                "use NEED_INPUT only when no reading can be implemented."
            ),
            (
                f"Define {FORECAST_ENTRY}(bars) as a top-level function with that one argument, "
                "an eager polars DataFrame with columns "
                f"{', '.join(_BAR_COLUMNS)}, sorted by symbol then ts. It holds one-minute bars "
                f"of the Spec symbols {'for one part of the window ' if self._splits else ''}"
                f"from {window['start_utc']} to {window['end_utc']}; ts is the "
                "UTC start of the minute as Datetime in ms, and prices and volume are Float64."
            ),
            (
                f"Return an eager polars DataFrame with columns ts, symbol, {_SIGNAL_COLUMN}: "
                "exactly one row for every input (ts, symbol) row, no other row and no "
                f"duplicate, with ts and symbol unchanged. {_SIGNAL_COLUMN} is a finite float "
                "(never null or NaN; 0.0 during warm-up or without a signal), repeated on every "
                "minute for as long as the position is held."
            ),
            (
                f"On every bar the sum over symbols of the absolute {_SIGNAL_COLUMN} is at most "
                f"{_MAX_GROSS_LEVERAGE} with no tolerance: normalise so that rounding cannot "
                "exceed it."
            ),
            (
                "The value at bar t uses only bars up to and including t: rerunning on bars cut "
                "at t, or with every later bar changed, must give the same rows up to t within "
                f"{LEAKAGE_ATOL:g}. Do not use full-sample statistics or negative shifts, and use a "
                "resampled bar only from its last minute onward. Two identical runs must give "
                "identical output."
            ),
            *([self._lookback_requirement()] if self._splits else []),
            f"Installed packages: {', '.join(packages)} and the standard library.",
            (
                f"Limits: {self._sandbox_limits()} {self._bar_size()} Use vectorised polars or numpy, and write no "
                "file."
            ),
            (
                "The host applies execution at the close of bar t+1, fees, slippage and funding: "
                "do not model them."
            ),
        ]

    def _lookback_requirement(self) -> str:
        return (
            f"Assign the top-level constant {LOOKBACK_NAME} exactly once, as an integer literal "
            f"from 0 to {self._max_lookback()}: how many bars before bar t can change the value at "
            "t, counting nested windows one after another and any held position or other state. "
            f"The host calls {FORECAST_ENTRY} on consecutive parts of the window, each with at "
            f"least {LOOKBACK_NAME} earlier bars, and joins the results. The value at t must "
            "therefore not depend on where the frame starts: no expanding or cumulative statistic, "
            "no row counter, and calendar times taken from ts. The host first runs the module on "
            f"groups of only {self._memory.group_symbols} Spec symbols in alphabetical order (all "
            "at once when there are fewer) that together cover every symbol: each group on the "
            "whole window, with the leakage audit, and in parts. It must run and hold positions "
            "with every group, so derive every selection size from the symbols in the frame and "
            "never require a certain name or number. The two results must agree "
            f"on every bar, and with all symbols the parts must agree where they overlap: a "
            f"difference above {LEAKAGE_ATOL:g} stops the run."
        )

    def _execution_contract(self) -> tuple[str, dict[str, Any]]:
        """The contract an implementation is written to and audited against."""
        if self._unified_contract:
            contract = _FORECAST_CONTRACT
            capabilities: dict[str, Any] = {
                "entry_fn": "compute_forecast(bars)",
                "signals": ["ts", "symbol", _SIGNAL_COLUMN],
                _SIGNAL_COLUMN: (
                    "finite signed fraction of NAV for every (ts, symbol) bar; the gross "
                    f"sum of |target_position| per bar must not exceed {_MAX_GROSS_LEVERAGE}"
                ),
                "clock": (
                    "target_position at bar t uses data up to the close of bar t and is "
                    "executed by the host at the close of bar t+1"
                ),
                "data_columns": list(_BAR_COLUMNS),
                "accounting": "host simulator: perp:stress/robust_1 cost and realized funding",
                "taker_only": True,
            }
        else:
            contract = _ORDERS_CONTRACT
            capabilities = {
                "entry_fn": "propose_orders(bars, params)",
                "signals": ["ts", "symbol", "target", *sorted(_CLOCK)],
                "target": "finite signed quote notional in units of initial capital (1.0)",
                "clock": "ts is the minute start; decision is before the next bar opens",
                "data_columns": list(_BAR_COLUMNS),
                "taker_only": True,
            }
        return contract, capabilities

    def _implement(
        self,
        card: HypothesisCard,
        spec_hash: str,
        lock_id: str,
        *,
        seed: int,
        use_sandbox: bool,
        store: Path,
    ) -> _Implementation:
        """Write the strategy, run it and audit it; a split run keeps its data in ``store``."""
        metadata: dict[str, Any]
        spec_item = _item(lock_id, "REGISTERED_SPEC", card.model_dump(mode="json"))
        contract, capabilities = self._execution_contract()
        schema = _object_schema(
            {"python_source": {"type": "string", "minLength": 1}}, "python_source"
        )
        if self._unified_contract:
            schema = with_requirements(schema, self._forecast_requirements())
        try:
            result = self._skills.run(
                skill="implement_and_debug",
                role="ENGINEER",
                mode="FRESH",
                cycle_id=card.cycle_id or "",
                card_id=card.card_id,
                inputs={"spec_ref": lock_id, "capability_ref": contract},
                items=[spec_item, _item(contract, "DATA_SCHEMA", capabilities)],
                artifact_schema=schema,
            )
        except ArtifactRejectedError as exc:
            # No code exists, so the run is recorded as INVALID without a code hash.
            metadata = {
                "code_hash": None,
                "seed": seed,
                "spec_hash": spec_hash,
                "memory": self._memory.record(),
            }
            metadata["failure"] = str(exc)
            return _Implementation(
                card, spec_hash, lock_id, "", "", metadata, pl.DataFrame(), None, False
            )
        code = str(result.artifact["python_source"])
        entry = _entry_function(code)
        metadata = {
            "sandbox_mode": "DOCKER_TIER_A" if use_sandbox else "OFFLINE_ISOLATED",
            "spec_hash": spec_hash,
            "implementation_context_snapshot_id": result.snapshot_id,
            "implementation_model": result.model_id,
            "implementation_family": result.family,
            # The raw UTF-8 bytes the sandbox runs and a freeze later hashes from a file.
            "code_hash": hashlib.sha256(code.encode("utf-8")).hexdigest(),
            "strategy_source": code,
            "entry_fn": entry,
            "execution_contract": (
                _FORECAST_CONTRACT if entry == FORECAST_ENTRY else _ORDERS_CONTRACT
            ),
            "seed": seed,
            "memory": self._memory.record(),
        }
        bars = pl.DataFrame()
        signals = None
        pieces: tuple[tuple[pl.LazyFrame, pl.LazyFrame], ...] = ()
        costs = None
        passed = False
        try:
            if entry is None:
                raise _ExecutionError(
                    f"The implementation defines neither {FORECAST_ENTRY} nor {ORDERS_ENTRY}"
                )
            self._check_order_type(card)
            lookback = self._split_lookback(code, entry) if self._splits else 0
            bars, stored, costs = self._archive_data(card, entry, store, metadata)
            with process_work_dir("evrl-strategy-") as directory:
                work = directory
                strategy, spec = work / "strategy.py", work / "spec.json"
                strategy.write_bytes(code.encode("utf-8"))
                # A forecast gets no params: the Zone B runner calls compute_forecast(bars).
                spec_payload: dict[str, Any] = (
                    {"entry_fn": FORECAST_ENTRY}
                    if entry == FORECAST_ENTRY
                    else {
                        "entry_fn": ORDERS_ENTRY,
                        "params": {
                            "sample": int((card.sample_id or "0").rsplit(":", 1)[-1]),
                            "decision_minute": card.primary_estimand.get("decision_minute", 0),
                        },
                    }
                )
                spec.write_text(json.dumps(spec_payload), encoding="utf-8")
                if use_sandbox:

                    def invoke(frame: pl.DataFrame) -> pl.DataFrame:
                        return self._docker_signal(strategy, spec, work, frame)

                    def keep(number: int, frame: pl.DataFrame) -> pl.LazyFrame:
                        if not self._splits:
                            return frame.lazy()
                        path = store / f"signals-{number:03d}.parquet"
                        frame.write_parquet(path)
                        return pl.scan_parquet(path)

                    checks: dict[str, Any] = {
                        "signal": _SIGNAL_COLUMN,
                        "lookback_bars": lookback,
                        "overlap_ms": self._memory.overlap_days * 86_400_000,
                        "seed": seed,
                    }
                    kept: list[pl.LazyFrame] = []
                    checked = None
                    if self._splits:
                        groups = symbol_groups(self._universe(card), self._memory.group_symbols)
                        metadata["split_groups_passed"] = []
                        for group in groups:
                            metadata["split_group_failed"] = group  # until it has passed
                            checked = check_group(
                                invoke, stored, group, whole_card=len(groups) == 1, **checks
                            )
                            if checked is not None:
                                break
                            metadata["split_groups_passed"].append(group)
                            del metadata["split_group_failed"]
                    if checked is None:
                        kept, checked = run_pieces(invoke, stored, keep=keep, **checks)
                    audit = asdict(checked)
                    if self._splits:
                        pieces = tuple(zip(stored, kept, strict=False))  # fewer if it failed
                    elif kept:
                        signals = kept[0].collect()
                elif self._splits:
                    raise SplitModeError("Split mode runs strategies only in the sandbox")
                else:
                    if code not in _TRUSTED_OFFLINE_SOURCES:
                        raise _ExecutionError(
                            "Offline execution requires the trusted fixture strategy"
                        )
                    bars.write_parquet(work / "bars.parquet")
                    env = {
                        key: value
                        for key, value in os.environ.items()
                        if key.upper() in {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH"}
                    }
                    env.update(
                        PYTHONUTF8="1",
                        PYTHONDONTWRITEBYTECODE="1",
                        POLARS_MAX_THREADS="4",
                        OMP_NUM_THREADS="2",
                    )
                    command = [sys.executable, "-I", "-B", "-c", _OFFLINE_RUN]
                    try:
                        subprocess.run(
                            [*command, str(directory), str(seed)],
                            cwd=work,
                            env=env,
                            check=True,
                            timeout=90,
                            capture_output=True,
                            encoding="utf-8",
                        )
                    except subprocess.CalledProcessError as exc:
                        # Only the trusted fixture runs here, so its exit code is no forgery.
                        if exc.returncode in HOST_START_EXIT_CODES:
                            raise HostStartFailedError(str(exc)) from exc
                        raise
                    except OSError as exc:
                        raise HostStartFailedError(f"cannot start the process: {exc}") from exc
                    signals = pl.read_parquet(work / "signals.parquet")
                    audit = json.loads((work / "audit.json").read_text(encoding="utf-8"))
                metadata["leakage_audit"] = audit
                passed = audit["passed"] is True
        except SplitModeError as exc:
            metadata.update(not_run=SPLIT_MODE_STOP, not_run_reason=str(exc))
        except _DataGapError as exc:
            metadata.update(not_run=DATA_GAP, not_run_reason=str(exc))
        except HostStartFailedError as exc:
            metadata.update(not_run=HOST_START_FAILED, not_run_reason=str(exc))
        except (
            _ExecutionError,
            ValueError,
            subprocess.SubprocessError,
            pl.exceptions.PolarsError,
        ) as exc:
            metadata["failure"] = str(exc)
        return _Implementation(
            card,
            spec_hash,
            lock_id,
            code,
            result.family,
            metadata,
            bars,
            signals,
            passed,
            pieces,
            costs,
        )

    def _split_lookback(self, code: str, entry: str) -> int:
        """The declared look-back of a strategy that split mode can run."""
        if entry != FORECAST_ENTRY:
            raise SplitModeError(
                f"Split mode runs only {FORECAST_ENTRY}: the order-based engine needs the whole "
                "window in memory"
            )
        lookback = declared_lookback(code)
        if lookback > self._max_lookback():
            raise SplitModeError(
                f"{LOOKBACK_NAME} = {lookback} exceeds the {self._max_lookback()} bars that split "
                "mode can verify"
            )
        return lookback

    def _assess(
        self,
        card: HypothesisCard,
        spec_hash: str,
        lock_id: str,
        *,
        seed: int,
        use_sandbox: bool,
        trials: int,
    ) -> _Assessment:
        """Implement and test one Card, then release its bars and signals (GBs per Card).

        ``trials`` counts the Cards of the campaign so far, this one included.
        An assessment without a verdict is a stop that says nothing about the Card.
        """
        with process_work_dir("evrl-bars-") as store:
            impl = self._implement(
                card, spec_hash, lock_id, seed=seed, use_sandbox=use_sandbox, store=store
            )
            if "not_run" in impl.metadata:
                return _Assessment(impl, [], None, {}, {})
            assessment = self._test(impl, seed, trials)
        tested = replace(assessment.implementation, bars=pl.DataFrame(), signals=None, pieces=())
        return replace(assessment, implementation=tested)

    def _legacy_backtest(
        self,
        bars: pl.DataFrame,
        orders: pl.DataFrame,
        funding: pl.DataFrame,
        ticks: dict[str, float],
    ) -> dict[str, Any]:
        # The legacy bridge assumes truncated symbols delisted. Refuse that inference in live IS.
        ends = bars.group_by("symbol").agg(pl.col("ts").max().alias("last"))
        if ends["last"].n_unique() != 1:
            raise _ExecutionError("Uneven IS end dates require an approved delisting contract")
        scenario = self._policy.cost.stage_3_primary_cost_model
        cost = build_cost_model(scenario, ticks, self._bridge._legacy_root)
        return run_legacy_backtest(bars, orders, cost, funding)

    def _failed(
        self, impl: _Implementation, reason: str, *, tag: str = "IMPL_DEFECT"
    ) -> _Assessment:
        run_id = self._run_id(impl, 0)
        verdict = VerdictRecord(
            verdict_id=f"verdict_{run_id}",
            run_id=run_id,
            execution_status=ExecutionStatus.INVALID,
            evidence_status=None,
            decision=None,
            policy_version=self.mandate.policy_version,
            evidence_scope=self._scope(impl.card, 0),
            failure_tags=[tag],
            uncertainty={"failure": reason},
        )
        return _Assessment(impl, [verdict], None, {}, {})

    def _scope(self, card: HypothesisCard, stage: int) -> dict[str, Any]:
        return {
            "zone": self.ledger.zone.value,
            "stage": stage,
            "card_id": card.card_id,
            "card_version": card.version,
            "root_id": card.root_id,
            "campaign_id": self.mandate.campaign_id,
            "instruments_or_universe": card.primary_estimand.get("symbols"),
            "horizon": card.primary_estimand.get("horizon"),
            "data_window": self._window("is"),
            "representation": card.representation,
            "conditions": card.activation_regime,
            "cost_basis": self._policy.cost.stage_3_primary_cost_model,
        }

    @staticmethod
    def _run_id(impl: _Implementation, stage: int) -> str:
        return f"run_{impl.card.card_id}_{stage}"

    @staticmethod
    def _orders(impl: _Implementation) -> pl.DataFrame:
        signals = impl.signals
        if (
            signals is None
            or signals.is_empty()
            or not {"ts", "symbol", "target", *_CLOCK}.issubset(signals.columns)
        ):
            raise _ExecutionError("Missing executable targets or market-clock evidence")
        signal_ms = pl.col("ts").dt.epoch("ms")
        if not isinstance(signals.schema["ts"], pl.Datetime):
            signal_ms = pl.col("ts")
        signals = signals.with_columns(signal_ms.cast(pl.Int64).alias("_signal_ms"))
        bar_clock = pl.col("ts").dt.epoch("ms")
        observed_at = (
            pl.col("available_ms")
            if "available_ms" in impl.bars.columns
            else bar_clock + _MINUTE_MS - 1
        )
        known = impl.bars.select(
            "symbol", bar_clock.alias("_signal_ms"), observed_at.alias("_bar_available_ms")
        )
        signals = signals.join(known, on=["symbol", "_signal_ms"], how="left", validate="m:1")
        if (
            signals.select("symbol", "_signal_ms").is_duplicated().any()
            or signals.select(
                pl.any_horizontal(
                    ~pl.col("target").is_finite(),
                    pl.col("target").abs() > 1,
                    pl.col("event_ms") != pl.col("_signal_ms"),
                    pl.col("decision_ms") < pl.col("_signal_ms") + _MINUTE_MS - 1,
                    pl.col("available_ms") < pl.col("_bar_available_ms"),
                    pl.col("_bar_available_ms").is_null(),
                    pl.col("execution_ms") != pl.col("_signal_ms") + _MINUTE_MS,
                )
                .fill_null(True)
                .any()
            ).item()
        ):
            raise _ExecutionError(
                "Orders do not satisfy the registered next-bar execution contract"
            )
        if signals.join(
            known,
            left_on=["symbol", "execution_ms"],
            right_on=["symbol", "_signal_ms"],
            how="anti",
        ).height:
            raise _ExecutionError("A declared execution minute has no corresponding bar")
        return signals.select(
            "symbol",
            pl.from_epoch("_signal_ms", time_unit="ms")
            .dt.replace_time_zone("UTC")
            .cast(impl.bars.schema["ts"])
            .alias("signal_ts"),
            pl.col("target").cast(pl.Float64),
        )

    def _placebo(
        self,
        impl: _Implementation,
        prices: pl.DataFrame,
        orders: pl.DataFrame,
        seed: int,
        *,
        bar_ms: int = _MINUTE_MS,
        price: Literal["open", "close"] = "open",
    ) -> PlaceboDiagnosticResult | None:
        """Same-spec placebo; ``lookback_bars``/``horizon_bars`` count bars of ``bar_ms``.

        ``price`` is the execution price of the contract: the next open for legacy orders, the
        next close for a unified forecast.
        """
        estimand = impl.card.primary_estimand
        lookback, horizon = estimand.get("lookback_bars"), estimand.get("horizon_bars")
        if (
            type(lookback) is not int
            or lookback < 0
            or type(horizon) is not int
            or horizon < 1
            or estimand.get("endogenous_position") is not False
            or impl.card.representation != "TargetPositionPolicy"
            or orders["symbol"].n_unique() != 1
        ):
            return None
        bars = prices.filter(pl.col("symbol") == orders["symbol"][0])
        available = bars.select(
            "ts",
            (pl.col(price).shift(-1 - horizon) / pl.col(price).shift(-1) - 1).alias("forward"),
        )
        aligned = orders.join(available, left_on="signal_ts", right_on="ts").sort("signal_ts")
        aligned = aligned.drop_nulls("forward")
        steps = aligned["signal_ts"].dt.epoch("ms").diff().drop_nulls()
        if steps.is_empty() or steps.n_unique() != 1 or steps[0] <= 0:
            return None
        # The permutation index is a decision, which can be coarser than a minute bar.
        step = int(steps[0])
        return run_same_spec_placebo(
            aligned["target"].to_numpy(),
            aligned["forward"].to_numpy(),
            endogenous_position=False,
            unsynced_multileg=False,
            lookback_bars=math.ceil(lookback * bar_ms / step),
            horizon_bars=math.ceil(horizon * bar_ms / step),
            seed=seed,
        )

    def _record_attempt(self, impl: _Implementation) -> None:
        """Put a backtest on the main ledger before it runs, so that a stopped cycle keeps it."""
        attempt_id = uuid4().hex
        self._event(
            self.ledger,
            IS_ATTEMPT_EVENT,
            attempt_id,
            {
                "attempt_id": attempt_id,
                "card_id": impl.card.card_id,
                "card_version": impl.card.version,
                "root_id": impl.card.root_id,
                "cycle_id": impl.card.cycle_id,
                "spec_hash": impl.spec_hash,
                "code_hash": impl.metadata["code_hash"],
            },
            node_id=impl.card.card_id,
            spec_hash=impl.spec_hash,
        )
        impl.metadata["is_attempt_id"] = attempt_id  # its run, if one is recorded, names it

    def _measure_legacy(self, impl: _Implementation, seed: int) -> _Measured:
        """Legacy ``propose_orders`` accounting through the injected or legacy backtest."""
        card, costs = impl.card, cast(_CostData, impl.costs)
        orders = self._orders(impl)
        ticks, data_version = costs.ticks, costs.data_version
        funding = costs.funding.filter(pl.col("symbol").is_in(orders["symbol"].unique().to_list()))
        self._record_attempt(impl)
        backtest = self._backtest(impl.bars, orders, funding, ticks)
        daily_result = cast(pl.DataFrame, backtest["daily_nav"])
        fills = cast(pl.DataFrame, backtest["fills"])
        days = impl.bars.select(pl.col("ts").dt.date().alias("date")).unique().sort("date")
        daily = days.join(daily_result, on="date", how="left").fill_null(0)
        turnover = fills.group_by(
            pl.from_epoch("t_ms", time_unit="ms").dt.date().alias("date")
        ).agg(
            pl.col("notional").abs().sum().alias("turnover"),
            pl.len().alias("trades"),
        )
        daily = daily.join(turnover, on="date", how="left").fill_null(0)
        gross = daily["price"] + daily["funding"]
        weights = fills["notional"].abs() if fills.height else pl.Series([], dtype=pl.Float64)
        weighted_tick = 0.0
        if float(weights.sum()) > 0:
            weighted_tick = sum(
                abs(notional) * ticks[symbol]
                for symbol, notional in fills.select("symbol", "notional").iter_rows()
            ) / float(weights.sum())
        order_type = str(card.cost_feasibility.basis["order_type"])
        cost = compute_pessimistic_cost_and_c_star(
            gross.to_numpy(),
            daily["turnover"].to_numpy(),
            order_type=order_type,
            factsheet=self._factsheet,
            tick_bp=weighted_tick,
        )
        if order_type == "MULTI_LEG":
            ticks_used = fills["symbol"].replace_strict(ticks, return_dtype=pl.Float64)
            extra = (
                weights
                * ticks_used
                * float(self._factsheet["cost_models"]["multi_leg"]["legging_slippage_ticks"])
                / 10_000
            )
            charges = (
                fills.with_columns(extra.alias("legging"))
                .group_by(
                    pl.from_epoch("t_ms", time_unit="ms").dt.date().alias("date"),
                )
                .agg(pl.col("legging").sum())
            )
            daily = (
                daily.join(charges, on="date", how="left")
                .fill_null(0)
                .with_columns(
                    (pl.col("net") - pl.col("legging")).alias("net"),
                )
            )
        measured_cost = float(gross.sum()) - float(daily["net"].sum())
        if cost.pessimistic_cost_ratio is None or not math.isclose(
            measured_cost,
            cost.pessimistic_cost_ratio,
            abs_tol=1e-9,
        ):
            raise _ExecutionError("Measured fills do not reconcile with pessimistic cost")
        dates = cast(list[date], daily["date"].to_list())
        net = daily["net"].to_numpy()
        nav_series = np.r_[1.0, 1.0 + np.cumsum(net)]
        nav = compute_nav_metrics(
            nav_series,
            np.zeros(nav_series.size),
            periods_per_year=365,
            period_start=str(dates[0]),
            period_end=str(dates[-1]),
        )
        stamps = fills["t_ms"].to_list() if fills.height else []
        return _Measured(
            daily=daily.select("date", "net", "trades", "turnover"),
            cost=cost,
            nav=nav,
            placebo=self._placebo(impl, impl.bars, orders, seed),
            data_version=data_version,
            fill_times=[datetime.fromtimestamp(int(ms) / 1000, UTC) for ms in stamps],
            fill_symbols=[str(symbol) for symbol in fills["symbol"].to_list()]
            if fills.height
            else [],
            fill_count=fills.height,
            bar_minutes=self._bar_minutes(epoch_grid(impl.bars.lazy())),
            calendar=(dates[0], dates[-1]),
        )

    @staticmethod
    def _bar_minutes(stamps: np.ndarray[Any, np.dtype[np.int64]]) -> float:
        """The median bar interval in minutes (shared grid of every symbol)."""
        if stamps.size < 2:
            raise _ExecutionError("Insufficient IS bars")
        return float(np.median(np.diff(stamps))) / _MINUTE_MS

    def _measure_unified(self, impl: _Implementation, seed: int) -> _Measured:
        """Unified ``compute_forecast`` accounting through ``evaluation.simulator``.

        This is the same simulator, cost model, funding convention and NAV rule the Zone B
        Trusted Runner applies out of sample.
        """
        if not impl.pieces and (impl.signals is None or impl.signals.is_empty()):
            raise _ExecutionError("Missing target positions")
        # A whole window is one piece.
        pieces = impl.pieces or ((impl.bars.lazy(), cast(pl.DataFrame, impl.signals).lazy()),)
        all_bars = pl.concat([bars for bars, _ in pieces])
        symbols = all_bars.select(pl.col("symbol").unique().sort()).collect()["symbol"].to_list()

        def targets(signals: pl.LazyFrame) -> pl.DataFrame:
            columns = signals.collect_schema().names()
            if not {"ts", _SIGNAL_COLUMN}.issubset(columns):
                raise _ExecutionError("Missing target positions")
            if "symbol" not in columns:
                if len(symbols) != 1:
                    raise _ExecutionError("A cross-sectional forecast must name each symbol")
                signals = signals.with_columns(pl.lit(symbols[0]).alias("symbol"))
            return signals.select("ts", "symbol", _SIGNAL_COLUMN).collect()

        costs = cast(_CostData, impl.costs)
        funding, data_version = costs.funding, costs.data_version
        ticks = {symbol: costs.ticks[symbol] for symbol in symbols}
        order_type = str(impl.card.cost_feasibility.basis["order_type"])
        self._record_attempt(impl)
        simulation = simulate_chunks(
            (
                (bars.select("ts", "symbol", "close").collect(), targets(signals))
                for bars, signals in pieces
            ),
            factsheet=self._factsheet,
            tick_bp_by_symbol=ticks,
            funding=funding.select("ts", "symbol", "funding_rate"),
            max_gross_leverage=_MAX_GROSS_LEVERAGE,
            order_type=order_type,
        )
        daily = pl.DataFrame(
            {
                "date": [bar.date_utc for bar in simulation.daily_bars],
                "net": [float(bar.pnl_ratio or 0.0) for bar in simulation.daily_bars],
                "trades": [int(bar.trade_count or 0) for bar in simulation.daily_bars],
                "turnover": [float(bar.turnover_one_way or 0.0) for bar in simulation.daily_bars],
            },
            schema={
                "date": pl.Date,
                "net": pl.Float64,
                "trades": pl.Int64,
                "turnover": pl.Float64,
            },
        )
        if daily.is_empty():
            raise _ExecutionError("Insufficient IS bars")
        days, nav_returns = _daily_nav_returns(simulation.nav, simulation.bar_timestamps_ms)
        if days != cast(list[date], daily["date"].to_list()):
            raise _ExecutionError("Daily NAV returns do not align with the simulator's days")
        grid = np.concatenate([epoch_grid(bars) for bars, _ in pieces])
        bar_minutes = self._bar_minutes(grid)
        placebo = None
        if len(symbols) == 1:
            placebo = self._forecast_placebo(
                impl,
                all_bars.select("ts", "symbol", "close").collect(),
                pl.concat([targets(signals) for _, signals in pieces]),
                seed,
                bar_ms=round(bar_minutes * _MINUTE_MS),
            )
        first, last = (
            datetime.fromtimestamp(int(stamp) / 1000, UTC).date() for stamp in (grid[0], grid[-1])
        )
        fills = simulation.fills
        return _Measured(
            daily=daily,
            cost=simulation.cost_result,
            nav=self._judged_nav(simulation),
            placebo=placebo,
            data_version=data_version,
            fill_times=[
                datetime.fromtimestamp(int(ms) / 1000, UTC) for ms in fills["ts_ms"].to_list()
            ],
            fill_symbols=[str(symbol) for symbol in fills["symbol"].to_list()],
            fill_count=simulation.trade_count,
            bar_minutes=bar_minutes,
            calendar=(first, last),
            metrics=dict(simulation.metrics),
            nav_returns=nav_returns,
            rank_ic=(
                self._rank_ic(impl.card, all_bars, simulation, bar_minutes, (first, last))
                if _compares_symbols(impl.card)
                else None
            ),
        )

    def _rank_ic(
        self,
        card: HypothesisCard,
        bars: pl.LazyFrame,
        simulation: SimulationResult,
        bar_minutes: float,
        calendar: tuple[date, date],
    ) -> RankICResult | None:
        """Rank the positions decided at the first bar of each day against what they earned.

        The return runs over the declared horizon from the execution at the next close. Without a
        declared horizon there is nothing to compare with, and the check stays unmet.
        """
        holding = _holding_minutes(card, bar_minutes)
        if holding <= 0:
            return None
        stamps = simulation.bar_timestamps_ms
        day_ms, bar_ms = round(_DAY_MINUTES * _MINUTE_MS), round(bar_minutes * _MINUTE_MS)
        # Decided at the 00:00 bar, a position is held from the close of the bar after it. A day
        # that lacks one of the three bars is not measured, never measured at another time.
        midnight = stamps[stamps % day_ms == 0]
        opened = midnight + bar_ms
        closed = opened + round(holding * _MINUTE_MS)
        whole = np.isin(opened, stamps) & np.isin(closed, stamps)
        days = midnight[whole] // day_ms
        entry, leave = (np.searchsorted(stamps, at[whole]) for at in (opened, closed))
        symbols = sorted(simulation.positions_by_symbol)
        needed = np.union1d(stamps[entry], stamps[leave])
        daily: dict[date, float] = {}
        ts = pl.col("ts").dt.epoch("ms")
        closes = (
            bars.select(ts.alias("ts"), "symbol", pl.col("close").cast(pl.Float64))
            .filter(pl.col("ts").is_in(needed.tolist()))
            .collect()
        )
        # Every symbol has a bar at every timestamp of the simulated grid.
        table = closes.sort("symbol", "ts")["close"].to_numpy().reshape(len(symbols), -1).T
        first, last = (np.searchsorted(needed, stamps[at]) for at in (entry, leave))
        gains = table[last] / table[first] - 1
        held = np.column_stack([simulation.positions_by_symbol[name][entry] for name in symbols])
        for day, positions, returns in zip(days.tolist(), held, gains, strict=True):
            value = rank_correlation(positions, returns)
            if value is not None:
                daily[date(1970, 1, 1) + timedelta(days=day)] = value
        rule = self._policy.thresholds.cross_section
        return evaluate_rank_ic(
            daily,
            first=calendar[0],
            last=calendar[1],
            symbols=len(symbols),
            holding_days=holding / _DAY_MINUTES,
            positive_month_share=Fraction(rule.positive_months, rule.of_months),
            min_days=rule.min_days,
            min_day_share=rule.min_day_share,
        )

    def _forecast_placebo(
        self,
        impl: _Implementation,
        prices: pl.DataFrame,
        signals: pl.DataFrame,
        seed: int,
        *,
        bar_ms: int,
    ) -> PlaceboDiagnosticResult | None:
        """A forecast executes at the close of bar t+1: its placebo uses close-to-close."""
        bar_ts = prices.schema["ts"]
        signal_ts = pl.col("ts")
        if signals.schema["ts"].is_integer():
            # Integer epoch-ms timestamps (allowed by the contract) joined on the bars' clock.
            signal_ts = pl.from_epoch(pl.col("ts").cast(pl.Int64), time_unit="ms")
            zone = getattr(bar_ts, "time_zone", None)
            if zone is not None:
                signal_ts = signal_ts.dt.replace_time_zone(zone)
            signal_ts = signal_ts.cast(bar_ts)
        orders = signals.select(
            "symbol",
            signal_ts.alias("signal_ts"),
            pl.col(_SIGNAL_COLUMN).cast(pl.Float64).alias("target"),
        )
        return self._placebo(impl, prices, orders, seed, bar_ms=bar_ms, price="close")

    @staticmethod
    def _judged_nav(simulation: SimulationResult) -> NAVMetrics:
        """The simulator's NAV metrics; a ruin stop is scored as the total loss it is.

        The simulator stops at the first non-positive NAV, which may overshoot below zero
        (for example ``-0.5`` after a +150% move against a full short). The judge requires a
        drawdown within ``[-1, 0]``: the ruined path is floored at zero NAV (-100%) so the
        candidate is judged (and rejected) on its economics instead of being INVALID.
        """
        if not simulation.account_ruined:
            return simulation.nav_metrics
        nav = np.maximum(np.asarray(simulation.nav, dtype=np.float64), 0.0)
        stamps = np.asarray(simulation.bar_timestamps_ms, dtype=np.int64)
        return compute_nav_metrics(
            nav,
            np.zeros_like(nav),
            periods_per_year=_YEAR_DAYS
            * _DAY_MINUTES
            * _MINUTE_MS
            / float(np.median(np.diff(stamps))),
            period_start=simulation.period_start,
            period_end=simulation.period_end,
        )

    def _statistics(self, card: HypothesisCard, measured: _Measured, seed: int) -> _Statistics:
        """Purged walk-forward, effective sample sufficiency, HAC and block bootstrap."""
        daily = measured.daily
        dates = cast(list[date], daily["date"].to_list())
        net = (
            np.asarray(measured.nav_returns, dtype=np.float64)
            if measured.nav_returns is not None
            else daily["net"].cast(pl.Float64).to_numpy()
        )
        trades = [int(value) for value in daily["trades"].to_list()]
        if bool(np.any(net < -1.0)):
            # An additive daily loss beyond -100% is a ruined account, not a defect: it fails.
            walk_forward = WalkForwardResult(
                folds=(),
                positive_fold_ratio=None,
                worst_fold_return=None,
                fold_count=0,
                status="FAIL",
                reason="a daily net return is below -100% (ruined account)",
            )
        else:
            walk_forward = run_purged_walk_forward(
                dates,
                net,
                trades,
                n_folds=_WF_FOLDS,
                purge_bars=_WF_PURGE,
                embargo_bars=_WF_EMBARGO,
                min_fold_bars=_WF_MIN_FOLD,
                periods_per_year=365.0,
            )
        folds = [
            (date.fromisoformat(fold.start_date), date.fromisoformat(fold.end_date))
            for fold in walk_forward.folds
        ]
        if not folds:
            # Too short for walk-forward folds (INCONCLUSIVE): keep the plain chronology record.
            split = len(dates) // 2
            folds = [(dates[0], dates[split - 1]), (dates[split], dates[-1])] if split else []
        sufficiency = evaluate_sample_sufficiency(
            measured.fill_times,
            measured.calendar[0],
            measured.calendar[1],
            symbols=measured.fill_symbols,
        )
        estimand = card.primary_estimand
        holding = _holding_minutes(card, measured.bar_minutes)
        declared = estimand.get("overlapping_horizon")
        # A card may declare overlap; it can never declare a multi-day holding away.
        overlapping = declared is True or holding > _DAY_MINUTES
        hac = None
        if overlapping:
            # Daily observations: a multi-day holding sets the lag, otherwise the automatic one.
            hac = (
                compute_hac_t_stat(
                    net, holding_period_minutes=holding, obs_freq_minutes=_DAY_MINUTES
                )
                if holding > _DAY_MINUTES
                else compute_hac_t_stat(net)
            )
        bootstrap = None
        if net.size >= 2 and bool(np.all(net >= -1.0)):
            bootstrap = run_block_bootstrap(
                net,
                n_resamples=_BOOTSTRAP_RESAMPLES,
                block_length=min(_BOOTSTRAP_BLOCK, int(net.size)),
                periods_per_year=365.0,
                seed=seed,
            )
        return _Statistics(folds, walk_forward, sufficiency, overlapping, hac, bootstrap)

    def _test(self, impl: _Implementation, seed: int, trials: int) -> _Assessment:
        card = impl.card
        if not impl.leakage_passed:
            return self._failed(
                impl,
                impl.metadata.get("failure", "Leakage checks failed"),
            )
        try:
            if impl.metadata.get("entry_fn") == FORECAST_ENTRY:
                measured = self._measure_unified(impl, seed)
            else:
                measured = self._measure_legacy(impl, seed)
            stats = self._statistics(card, measured, seed)
        except (ValueError, KeyError, pl.exceptions.PolarsError) as exc:
            return self._failed(impl, str(exc))
        cost, nav, placebo, daily = measured.cost, measured.nav, measured.placebo, measured.daily
        contract, capabilities = self._execution_contract()
        run_audit = partial(
            self._skills.run,
            skill="falsification_audit",
            role="REVIEWER",
            mode="BLIND_AUDIT",
            cycle_id=card.cycle_id or "",
            card_id=card.card_id,
            exclude_family=impl.family,
            inputs={"code_ref": impl.metadata["code_hash"], "spec_ref": impl.lock_id},
            items=[
                _item(impl.lock_id, "REGISTERED_SPEC", card.model_dump(mode="json")),
                _item(str(impl.metadata["code_hash"]), "CODE", {"source": impl.code}),
                _item(contract, "DATA_SCHEMA", capabilities),
            ],
            artifact_schema=with_requirements(
                _object_schema(
                    {"confirmed_defect": {"type": "boolean"}, "finding": {"type": "string"}},
                    "confirmed_defect",
                    "finding",
                ),
                [
                    (
                        "confirmed_defect true makes the run INVALID; false lets the Judge score "
                        "it. A defect is lookahead, or any departure from the Spec or from the "
                        f"execution contract {contract}. Quote the lines in finding."
                    ),
                    (
                        "The host applies next-bar execution, fees, slippage and funding outside "
                        "this code, as the contract says."
                    ),
                ],
            ),
        )
        try:
            audit = run_audit()
        except ArtifactRejectedError as exc:
            # Without an audit the run cannot be judged.
            return self._failed(impl, str(exc), tag=AUDIT_REJECTED)
        impl.metadata.update(
            audit_context_snapshot_id=audit.snapshot_id,
            audit_model=audit.model_id,
            audit_family=audit.family,
            falsification=audit.artifact,
            data_version=measured.data_version,
        )
        verified = audit.artifact["confirmed_defect"] is False
        mvs_bars = [
            MVSBar(day, pnl, trades, traded)
            for day, pnl, trades, traded in daily.select(
                "date",
                "net",
                "trades",
                "turnover",
            ).iter_rows()
        ]
        sufficiency = stats.sufficiency
        net = daily["net"].to_list() if measured.nav_returns is None else list(measured.nav_returns)
        selection = compute_deflated_sharpe(
            np.asarray(net, dtype=np.float64),
            trials=trials,
            confidence_level=self._policy.thresholds.selection_confidence,
        )
        verifications: list[VerdictRecord] = []
        for stage in (0, 1, 2, 3):
            mvs = run_mvs_bundle(
                stage=cast(Literal[1, 2, 3], max(1, stage)),
                pit_clock_verified=verified,
                next_bar_execution_verified=True,
                cost_result=cost,
                placebo_result=placebo,
                nav_metrics=nav,
                bars=mvs_bars,
                factsheet=self._factsheet,
                folds=stats.folds,
                a2_regime="A2" in card.profiles,
                a3_panel=_compares_symbols(card),
                date_cluster_ic_result=(
                    None if measured.rank_ic is None else asdict(measured.rank_ic)
                ),
                overlapping_horizon=stats.overlapping_horizon,
                walk_forward_result=stats.walk_forward,
                sample_sufficiency_result=sufficiency,
                hac_result=stats.hac,
                bootstrap_result=stats.bootstrap,
                require_walk_forward=stage == 3,
            )
            mvs.update(run_id=self._run_id(impl, stage), nav_cost_model=cost.method)
            if stage == 3:
                # Every Card tested on the same years raises the best Sharpe that luck gives.
                mvs["checks"]["selection_bias"] = {
                    "status": "PASS" if selection.passed else "INCONCLUSIVE",
                    **asdict(selection),
                }
                mvs["required_checks"]["selection_bias"] = mvs["checks"]["selection_bias"]["status"]
            if stage >= 2:
                mvs["evidence"] = {
                    "sufficient": sufficiency.sufficient,
                    "effective_trades": sufficiency.effective_trades,
                    "active_days": sufficiency.active_days,
                    "calendar_days": sufficiency.calendar_days,
                }
            verdict = self._judge.evaluate(
                card=card,
                stage=stage,
                mvs_result=mvs,
                cost_result=cost,
                nav_metrics=nav,
                leakage_passed=verified,
                mandate=self.mandate,
            )
            scope = {
                **(verdict.evidence_scope or {}),
                **self._scope(card, stage),
                "data_version": measured.data_version,
            }
            verdict = verdict.model_copy(
                update={
                    "evidence_scope": scope,
                    "uncertainty": {
                        **verdict.uncertainty,
                        "mvs": json.loads(json.dumps(mvs, allow_nan=False)),
                    },
                }
            )
            verifications.append(verdict)
            if verdict.decision is not VerdictDecision.ADVANCE:
                break
        backtest_summary: dict[str, Any] = {
            "nav": asdict(nav),
            "cost": asdict(cost),
            "placebo": asdict(placebo) if placebo else None,
        }
        if measured.metrics is not None:
            backtest_summary["metrics"] = measured.metrics
            backtest_summary["accounting"] = "evaluation.simulator"
        return _Assessment(
            impl,
            verifications,
            placebo,
            {
                "fills": measured.fill_count,
                "one_way_turnover": float(daily["turnover"].sum()),
                "daily": daily.select("date", "net", "trades", "turnover")
                .filter(
                    pl.col("trades") > 0,
                )
                .with_columns(pl.col("date").cast(pl.String))
                .tail(10)
                .to_dicts(),
            },
            backtest_summary,
            dict(zip(daily["date"].cast(pl.String).to_list(), net, strict=True)),
        )

    def _record_overlap(self, staged: AppendOnlyLedger, assessment: _Assessment) -> list[str]:
        """Store the daily returns of a Card and name the earlier Cards that it repeats.

        The market sees what the wording hides. It changes no verdict: the Card is already
        tested and counted. The research map reads the event and marks the place as crowded.
        """
        verdict = assessment.verdicts[-1]
        if assessment.daily_net is None or verdict.execution_status is not ExecutionStatus.VALID:
            return []  # the returns of defective code show nothing about the idea
        card = assessment.implementation.card
        version = f"{card.card_id}:v{card.version}"
        mine = assessment.daily_net
        withdrawn = {
            row["hypothesis_version"]
            for row in staged.query_events(table="scope_verdicts", limit=100_000)
            if _payload(row).get("status") == "SUSPECT"
        } | {
            _payload(row)["hypothesis_version"]
            for row in staged.query_events(filters={"event_type": "CARD_SUSPECT"}, limit=100_000)
        }
        repeated = []
        for row in staged.query_events(
            filters={"event_type": _IS_DAILY_NET, "campaign_id": self.mandate.campaign_id},
            limit=100_000,
        ):
            other = _payload(row)
            days = [day for day in mine if day in other["net"]]
            if (
                other["root_id"] == card.root_id
                or other["hypothesis_version"] in withdrawn
                or len(days) < _OVERLAP_DAYS
            ):
                continue
            overlap = compute_behavioral_overlap(
                [mine[day] for day in days], [other["net"][day] for day in days]
            )
            if overlap.net_pnl_corr is None or overlap.net_pnl_corr < _OVERLAP_CORRELATION:
                continue
            repeated.append(other["hypothesis_version"])
            self._event(
                staged,
                BEHAVIORAL_OVERLAP,
                f"{version}|{other['hypothesis_version']}",
                {
                    "hypothesis_version": version,
                    "other_version": other["hypothesis_version"],
                    **asdict(overlap),
                },
            )
        self._event(
            staged,
            _IS_DAILY_NET,
            version,
            {"hypothesis_version": version, "root_id": card.root_id, "net": mine},
        )
        return repeated

    def _record_assessments(
        self,
        staged: AppendOnlyLedger,
        assessments: list[_Assessment],
        cycle_id: str,
    ) -> list[str]:
        freeze_pending = []
        for assessment in assessments:
            impl = assessment.implementation
            for verdict in assessment.verdicts:
                stage = stage_reached(verdict)
                staged.insert_record(
                    "runs",
                    {
                        "run_id": verdict.run_id,
                        "attempt": 1,
                        "card_id": impl.card.card_id,
                        "card_version": impl.card.version,
                        "root_id": impl.card.root_id,
                        "campaign_id": self.mandate.campaign_id,
                        "stage": stage,
                        "spec_hash": impl.spec_hash,
                        "execution_status": verdict.execution_status,
                        "policy_version": self.mandate.policy_version,
                        "code_hash": impl.metadata["code_hash"],
                        "data_manifest_id": impl.metadata.get("data_version"),
                        "seed": impl.metadata.get("seed"),
                        "payload_json": impl.metadata,
                    },
                    idempotency_key=verdict.run_id,
                )
                record_verdict(staged, verdict, card=impl.card, stage=stage)
            final = assessment.verdicts[-1]
            card = impl.card
            state = lifecycle_after_verdict(final, stage=stage_reached(final))
            if state is OwnLifecycleState.IS_EVALUATED:
                state = OwnLifecycleState.FREEZE_PENDING
                freeze_pending.append(card.card_id)
            # The freeze workflow resolves this event by card id, version and spec hash.
            self._event(
                staged,
                state.value,
                card.card_id,
                {
                    "card_id": card.card_id,
                    "card_version": card.version,
                    "verdict_id": final.verdict_id,
                    "cycle_id": cycle_id,
                },
                node_id=card.card_id,
                spec_hash=impl.spec_hash,
            )
        return freeze_pending

    def _run(
        self,
        staged: _CycleLedger,
        plan: dict[str, Any],
        base: list[ContextItem],
        *,
        seed: int,
        use_sandbox: bool,
    ) -> dict[str, Any]:
        cycle_id: str = plan["cycle_id"]
        # A paused cycle is lost, so pause before the first call and before each implementation.
        self._skills.require_reviewer()
        fixed = self._observe()
        for observation in fixed:
            staged.insert_record(
                "observations",
                {
                    "observation_id": observation.item_id,
                    "query_id": observation.item_id,
                    "campaign_id": self.mandate.campaign_id,
                    "cycle_id": cycle_id,
                    "silo": self.mandate.silo,
                    "window_json": self._observation_window,
                    "payload_json": observation.content,
                },
                idempotency_key=f"{cycle_id}:{observation.item_id}",
            )
        explored, eda_status = self._explore(cycle_id, fixed)
        generated, rejected = self._generate(plan, base, [*fixed, *explored])
        for rejection in rejected:
            self._event(staged, "CARD_REJECTED", rejection["card_id"], rejection)
        # Before triage, so that these Cards take no execution place from the others.
        cards, refused = [], []
        for card in generated:
            state = STATISTIC_NOT_IMPLEMENTED
            reason = self._missing_statistic(card)
            if reason is None:
                state, reason = TOO_FEW_SYMBOLS, self._too_few_symbols(card)
            if reason is None:
                cards.append(card)
                continue
            self._event(staged, state, card.card_id, {"reason": reason})
            refused.append(
                {
                    "card_id": card.card_id,
                    "slot": card.slot,
                    "state": state,
                    "reason": reason,
                }
            )
        decisions = self._triage.triage_batch(
            cards,
            mandate=self.mandate,
            m_limit=self._policy.budgets.ready_execute_m,
            seed=seed,
        )
        assessments: list[_Assessment] = []
        overlaps: dict[str, list[str]] = {}
        unregistered: dict[str, tuple[str, str]] = {}
        for card, decision in zip(cards, decisions, strict=True):
            if decision.next_lifecycle_state is not OwnLifecycleState.TRIAGED:
                continue
            reason = self._above_capacity(card)
            if reason is not None:
                # Not registered, so the same Card stays new for a machine with more memory.
                self._event(staged, HOST_CAPACITY, card.card_id, {"reason": reason})
                unregistered[card.card_id] = (HOST_CAPACITY, reason)
                continue
            # Every test on the same years makes a lucky pass more likely, so they are counted
            # over all cycles of the campaign. Refinements count as well.
            campaign = {"campaign_id": self.mandate.campaign_id}
            cap = self._hypothesis_cap
            earlier = len(staged.query_events(table="cards", filters=campaign, limit=cap))
            if earlier >= cap:
                reason = f"The campaign has registered {cap} hypotheses, the most it may"
                self._event(staged, HYPOTHESIS_LIMIT, card.card_id, {"reason": reason})
                unregistered[card.card_id] = (HYPOTHESIS_LIMIT, reason)
                continue
            self._skills.require_reviewer()
            staged.hold()
            try:
                spec_hash, lock_id = register_and_lock_spec(
                    card, mandate=self.mandate, ledger=staged
                )
            except RefinementLimitExceededError as exc:
                staged.release()
                self._event(staged, "REFINEMENT_LIMIT", card.card_id, {"reason": str(exc)})
                unregistered[card.card_id] = ("REFINEMENT_LIMIT", str(exc))
                continue
            assessment = self._assess(
                card,
                spec_hash,
                lock_id,
                seed=seed,
                use_sandbox=use_sandbox,
                trials=earlier + 1,
            )
            if assessment.verdicts:
                staged.release()
                assessments.append(assessment)
                continue
            # Like HOST_CAPACITY the Card stays new: no registration, verdict or trial. The event
            # keeps what was tried, and bars that were read are already recorded as exposure.
            staged.withdraw()
            tried = assessment.implementation.metadata
            state, reason = tried["not_run"], tried["not_run_reason"]
            self._event(
                staged,
                state,
                card.card_id,
                {
                    "reason": reason,
                    "card": card.model_dump(mode="json"),
                    "lock_id": lock_id,
                    "implementation": tried,
                },
            )
            unregistered[card.card_id] = (state, reason)
        freeze = self._record_assessments(staged, assessments, cycle_id)
        for assessment in assessments:
            if repeated := self._record_overlap(staged, assessment):
                overlaps[assessment.implementation.card.card_id] = repeated
        final = [assessment.verdicts[-1] for assessment in assessments]
        run_ids = {a.implementation.card.card_id: a.verdicts[-1].run_id for a in assessments}
        for card, decision in zip(cards, decisions, strict=True):
            if card.card_id not in run_ids:
                # Every trial must name a recorded run (freeze attributes the whole root family).
                continue
            unique = int(
                not decision.is_exact_duplicate
                and decision.next_lifecycle_state is not OwnLifecycleState.INVALID
            )
            staged.insert_record(
                "trials",
                {
                    "trial_id": card.card_id,
                    "run_id": run_ids[card.card_id],
                    "card_id": card.card_id,
                    "card_version": card.version,
                    "root_id": card.root_id,
                    "campaign_id": self.mandate.campaign_id,
                    "N_raw": 1,
                    "N_unique": unique,
                    "N_hypothesis": unique,
                    "payload_json": {
                        "cycle_id": cycle_id,
                        "triage_class": decision.triage_class.value,
                    },
                },
                idempotency_key=card.card_id,
            )
        lessons = []
        for assessment, verdict in zip(assessments, final, strict=True):
            impl = assessment.implementation
            lesson = self._autopsy.run_autopsy(
                card=impl.card,
                verdict=verdict,
                trade_summary=assessment.trade_summary,
                bt_summary=assessment.backtest_summary,
                campaign_id=self.mandate.campaign_id,
                impl_family=impl.family,
            )
            staged.insert_record(
                "lessons",
                {
                    "lesson_id": lesson.lesson_id,
                    "learning_kind": lesson.learning_kind,
                    "lesson_type": lesson.type,
                    "hypothesis_version": lesson.hypothesis_version,
                    "scope_json": lesson.scope,
                    "source_runs_json": lesson.source_runs,
                    "failed_prediction": lesson.failed_prediction,
                    "failure_tags_json": lesson.failure_tags,
                    "claim_type": lesson.claim_type,
                    "status": lesson.status,
                    "payload_json": lesson.model_dump(mode="json"),
                },
                idempotency_key=lesson.lesson_id,
            )
            lessons.append(lesson)
        # Full EVRL: backfill procedural IMPL_DEFECT lessons for any INVALID/BLOCKED Stage 0-3
        # verdict of the campaign still lacking one (after autopsy, which shares the ids).
        procedural = (
            list(derive_impl_defect_lessons(staged, self.mandate.campaign_id))
            if self._sync_lessons
            else []
        )
        map_summary = self._map.update_from_verdicts(final, lessons, staged)
        qualified = [
            assessment.placebo
            for assessment in assessments
            if assessment.placebo is not None
            and assessment.placebo.real_sharpe is not None
            and assessment.placebo.placebo_p95 is not None
        ]
        diagnostic = bool(qualified) and not any(
            cast(float, report.real_sharpe) > cast(float, report.placebo_p95)
            for report in qualified
        )
        return {
            "status": "COMPLETED",
            "cycle_idx": plan["cycle_idx"],
            "cycle_plan": plan,
            "steps": _STEPS,
            "memory": self._memory.record(),
            "generated": len(generated) + len(rejected),
            "candidates": len(generated),
            "valid": sum(
                d.next_lifecycle_state is not OwnLifecycleState.INVALID for d in decisions
            ),
            "registered": len(assessments),
            "backtests": sum(bool(assessment.backtest_summary) for assessment in assessments),
            "card_outcomes": [
                *rejected,
                *refused,
                *(
                    {
                        "card_id": card.card_id,
                        "slot": card.slot,
                        "state": state,
                        "reason": reason,
                    }
                    for card, decision in zip(cards, decisions, strict=True)
                    for state, reason in (
                        unregistered.get(
                            card.card_id, (decision.next_lifecycle_state.value, decision.reason)
                        ),
                    )
                ),
            ],
            "run_outcomes": [
                {
                    "card_id": assessment.implementation.card.card_id,
                    "stage": stage_reached(verdict),
                    "execution_status": verdict.execution_status.value,
                    "decision": verdict.decision.value if verdict.decision else None,
                    "failure_tags": verdict.failure_tags,
                    "failure": verdict.uncertainty.get("failure"),
                }
                for assessment, verdict in zip(assessments, final, strict=True)
            ],
            "observations": len(fixed),
            "eda_queries": len(explored),
            "eda_status": eda_status,
            "artifact_rejections": [
                {key: payload[key] for key in ("skill", "card_id", "reason")}
                for payload in map(
                    _payload,
                    self.ledger.query_events(
                        filters={"event_type": ARTIFACT_REJECTED, "correlation_id": cycle_id}
                    ),
                )
            ],
            "eda_rejections": [
                _payload(row)["rejection_reason"]
                for row in self.ledger.query_events(
                    table="eda_requests",
                    filters={"question_id": f"{cycle_id}:question", "status": "REJECTED"},
                )
            ],
            "stage2_survivors": sum(
                stage_reached(v) == 2 and v.decision is VerdictDecision.ADVANCE
                for assessment in assessments
                for v in assessment.verdicts
            ),
            "placebo_comparisons": len(qualified),
            "placebo_indistinguishable": diagnostic,
            "freeze_pending": freeze,
            "behavioral_overlaps": overlaps,
            "lessons": len(lessons),
            "procedural_lessons": procedural,
            "evrl_mode": self.evrl_mode,
            "map_update": map_summary,
        }

    def run_cycle(
        self, cycle_idx: int, *, seed: int = 42, use_sandbox: bool = True
    ) -> dict[str, Any]:
        if type(cycle_idx) is not int or cycle_idx < 0 or type(seed) is not int or seed < 0:
            raise ValueError("cycle_idx and seed must be non-negative integers")
        with exclusive_file_lock(self._mutex, timeout_sec=10.0):
            return self._run_locked(cycle_idx, seed=seed, use_sandbox=use_sandbox)

    def _run_locked(self, cycle_idx: int, *, seed: int, use_sandbox: bool) -> dict[str, Any]:
        campaign = self.mandate.campaign_id
        cycle_id = f"{campaign}:{cycle_idx}"
        committed = self.ledger.query_events(table="cycle_plans", filters={"cycle_id": cycle_id})
        if committed:
            previous = _payload(committed[0])
            if previous["cycle_plan"]["seed"] != seed or previous["use_sandbox"] != use_sandbox:
                raise PolicyViolationError("Completed cycle was recorded with different parameters")
            # Cycles recorded before the modes existed held the whole window in memory.
            mode = previous.get("memory", {"mode": "parallel"})["mode"]
            if mode != self._memory.mode:
                raise PolicyViolationError(
                    f"This ledger already holds cycle {cycle_idx} run in {mode} mode; use another "
                    f"--ledger-path to run it in {self._memory.mode} mode"
                )
            return previous
        plan, base = self._orient(cycle_idx, seed)
        with closing(sqlite3.connect(":memory:", isolation_level=None)) as connection:
            connection.row_factory = sqlite3.Row
            with self.ledger._reader() as source:
                source.backup(connection)
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA recursive_triggers=ON")
            staged = _CycleLedger(self.ledger, connection)
            try:
                result = self._run(staged, plan, base, seed=seed, use_sandbox=use_sandbox)
            except CliQuotaExhaustedError as exc:
                paused = {
                    "status": "PAUSED_QUOTA",
                    "cycle_idx": cycle_idx,
                    "cycle_plan": plan,
                    "memory": self._memory.record(),
                    "provider": exc.provider,
                    "cooldown_until_utc": exc.cooldown_until_utc,
                    "reason": str(exc),
                }
                self._event(self.ledger, "CYCLE_PAUSED_QUOTA", uuid4().hex, paused)
                return paused
            result["use_sandbox"] = use_sandbox
            previous_cycles = staged.query_events(
                table="cycle_plans",
                filters={"cycle_id": f"{campaign}:{cycle_idx - 1}"},
            )
            previous = _payload(previous_cycles[0]) if previous_cycles else {}
            if (
                result["stage2_survivors"] == 0
                and result["placebo_indistinguishable"]
                and previous.get("stage2_survivors") == 0
                and previous.get("placebo_indistinguishable")
            ):
                self._event(
                    staged,
                    "DIAGNOSTIC_WARNING",
                    cycle_id,
                    {
                        "cycle_idx": cycle_idx,
                        "cycle_id": cycle_id,
                        "message": "Two consecutive cycles had zero Stage 2 survivors and the measured "
                        "same-spec alignments were within their placebo distributions.",
                    },
                )
            staged.insert_record(
                "cycle_plans",
                {
                    "cycle_id": cycle_id,
                    "campaign_id": campaign,
                    "mandate_id": self.mandate.mandate_id,
                    "k_slots": len(plan["slots"]),
                    "status": "COMPLETED",
                    "payload_json": result,
                },
                idempotency_key=cycle_id,
            )
            staged.publish(self.ledger)
            return result

    def run_campaign(
        self,
        max_cycles: int = 2,
        *,
        seed: int = 42,
        use_sandbox: bool = True,
    ) -> list[dict[str, Any]]:
        if type(max_cycles) is not int or max_cycles < 0:
            raise ValueError("max_cycles must be a non-negative integer")
        results = []
        for cycle_idx in range(1, max_cycles + 1):
            result = self.run_cycle(cycle_idx, seed=seed, use_sandbox=use_sandbox)
            results.append(result)
            if result["status"] == "PAUSED_QUOTA":
                break
        return results
