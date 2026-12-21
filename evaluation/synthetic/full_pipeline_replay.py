"""Full-pipeline synthetic replay (09 §3.5b, E1 T06).

One replay run walks the whole Zone A procedure on synthetic data: fixed observation, a
bounded EDA sub-loop, Card generation, triage, registration, Docker Tier A implementation,
leakage audit, Stage 0-3 judgement, refinement, the pre-registered selection rule, freezing
and a synthetic hold-out. A deterministic mock CLI stands in for the research models.

Campaign policy is shared, not copied. The replay calls the code the EVRL controller uses,
unchanged: ``HypothesisCard`` validation, ``DeterministicTriageEngine.triage_batch``,
``register_and_lock_spec`` (Card checks, spec lock, per-root refinement cap),
``run_mvs_bundle``, ``OwnStage0To3Judge``, ``lifecycle_after_verdict`` and
``record_verdict``. Those functions resolve their policy from
``policies/mandates/synthetic_replay_t3_03.yaml``. It is C1's thresholds, cost model, lanes
and refinement cap, with reduced batch budgets, on a fictional 1900s calendar where synthetic
bar ``k`` is day ``1900-01-01 + k``.

The replay does not drive ``research.cycle.controller.CycleController`` itself, because that
controller reads bars only through the crypto data bridge, pinned to the 2020+ calendar.
Each run gets its own Zone A append-only ledger under ``tmp_root``.

Eligibility (UD-01): only a Card whose Stage 3 verdict is ``ADVANCE`` may be refined,
selected, frozen or evaluated on the hold-out. A Card that ends ``INVALID``, ``INCONCLUSIVE +
REJECT`` or ``REFUTED_IN_SCOPE`` is terminal. F01 only accepts eligible cards and deliberately
tunes the in-sample leader on noise. The resulting diagnostic positions are recorded
separately and never registered or frozen.

T06 interpretation: one or two runs are a ``PIPELINE_SMOKE_TEST`` that checks the procedure
(no leakage, selection rule applied, complete records). They never produce a false
discovery number. Only a ``REPEATED_FALSE_DISCOVERY_EXPERIMENT`` reports one, and only when
at least 20 runs were evaluable (no operational failure). Even then it is a property of this
synthetic DGP, not of any real market. Every report notice is generated from fixed text and
validated against it.
"""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Final, Literal, cast

import numpy as np
import polars as pl
import yaml
from numpy.typing import NDArray

from core.contracts import (
    ExecutionStatus,
    OwnLifecycleState,
    VerdictDecision,
    ZoneId,
    canonical_json_hash,
)
from core.schemas import HypothesisCard, LedgerEvent, ResearchMandate, VerdictRecord
from evaluation.own_judge import OwnStage0To3Judge, lifecycle_after_verdict, record_verdict
from evaluation.sandbox.docker_runner import DockerTierARunner
from evaluation.statistics.cost_models import (
    CostFeasibilityResult,
    compute_pessimistic_cost_and_c_star,
)
from evaluation.statistics.mvs import MVSBar, run_mvs_bundle
from evaluation.statistics.nav_accounting import NAVMetrics, compute_nav_metrics
from evaluation.statistics.same_spec_placebo import (
    PlaceboDiagnosticResult,
    run_same_spec_placebo,
)
from evaluation.synthetic.dgp import (
    BAR_MS,
    POSITIVE_FIXTURE_TRUTH,
    generate_null_garch_factor_panel,
    generate_positive_fixtures,
    synthetic_date,
)
from registry.ledger import AppendOnlyLedger
from research.hypothesis.registration import (
    MandatePolicy,
    RefinementLimitExceededError,
    load_mandate_policy,
    register_and_lock_spec,
)
from research.hypothesis.triage import DeterministicTriageEngine, TriageDecision
from research.observation.cross_eda import compare_relationship, scan_response

__all__ = [
    "CAVEAT_NOTICE",
    "HOLDOUT_T_MIN",
    "LEDGER_FILENAME",
    "MANDATE_PATH",
    "REPEATED_MIN_RUNS",
    "SMOKE_MAX_RUNS",
    "FailureRecord",
    "ReplayConfigurationError",
    "ReplayReport",
    "RunOutcome",
    "aggregate_replay",
    "classify_run",
    "decide_holdout",
    "ledger_path",
    "repeated_notice",
    "run_full_pipeline_replay",
    "smoke_notice",
    "verify_replay_ledger",
]

CAVEAT_NOTICE: Final = (
    "Synthetic replay/fixture pass does NOT prove live market profitability or actual FDR"
)
SMOKE_MAX_RUNS: Final = 2
REPEATED_MIN_RUNS: Final = 20
LEDGER_FILENAME: Final = "zone_a_synthetic_replay.sqlite"

_ROOT: Final = Path(__file__).resolve().parents[2]
MANDATE_PATH: Final = _ROOT / "policies" / "mandates" / "synthetic_replay_t3_03.yaml"
_EXTERNAL_REPOS: Final = (
    Path.home() / "Desktop" / "crypto_research",
    Path.home() / "Desktop" / "GenomicWQB",
)
_SANDBOX_DIR: Final = _ROOT / "evaluation" / "sandbox"
_ACTOR: Final = "synthetic_replay"
_DATASET: Final = "synthetic_replay_bars"

# Synthetic panel and its windows (bar indices; bar k is the fictional day 1900-01-01 + k).
_N_SYMBOLS: Final = 12
_N_BARS: Final = 2_000
_DISCOVERY_END: Final = 400  # bars [0, 400): observation, EDA and Card evidence only
_IS_END: Final = 1_400  # bars [400, 1400): Stage 0-3 and refinement
_EDA_HORIZONS: Final = (1, 8, 16)
_EDA_T_MIN: Final = 2.0
HOLDOUT_T_MIN: Final = 2.0
_PLACEBO_DRAWS: Final = 50
_SYNTHETIC_TICK_BP: Final = 1.0  # assumed tick size of every SYNTH instrument, in bp
_PERIODS_PER_YEAR: Final = 365
_AUDIT_CUTS: Final = 3
_AUDIT_TIMEOUT_SEC: Final = 600
_QUERY_LIMIT: Final = 100_000
_PANELS: Final = ("FP01_NEXT_BAR_RETURN", "FP02_VOLATILITY_PERSISTENCE", "FP03_COMMON_FACTOR")
_GRID: Final = tuple(
    (family, lookback, horizon)
    for family in ("MOMENTUM", "REVERSAL")
    for lookback in (4, 16)
    for horizon in (1, 8)
)
_SELECTION_RULE: Final = (
    "eligible = registered card versions whose Stage 3 verdict is ADVANCE; winner = the "
    "eligible version with the largest IS net t-statistic (ties: lowest card_id, version); "
    "freeze the winner and evaluate it once on the untouched hold-out after a leakage audit on "
    "the same history; HOLDOUT_CONFIRMED needs hold-out net t >= 2"
)
_BAR_COLUMNS: Final = ("ts", "symbol", "open", "high", "low", "close", "volume")
_CLOCK: Final = ("event_ms", "available_ms", "decision_ms", "execution_ms")
_KEY_COLUMNS: Final = ("ts", "symbol", "candidate_id", "target")

# Trusted fixture strategy returned by the mock implement_and_debug skill. It computes every
# requested candidate in one Tier A container: target = direction * sign(k-bar return) / N,
# decided at the first bar of each h-bar block and held to the end of the block.
_STRATEGY_SOURCE = """\
import polars as pl

BAR_MS = 86400000


def propose_orders(bars, params):
    ordered = bars.sort("symbol", "ts")
    width = float(ordered["symbol"].n_unique())
    index = pl.col("ts") // BAR_MS
    frames = []
    for candidate in params["candidates"]:
        lookback = int(candidate["lookback_bars"])
        horizon = int(candidate["horizon_bars"])
        direction = 1.0 if candidate["family"] == "MOMENTUM" else -1.0
        past = pl.col("close") / pl.col("close").shift(lookback).over("symbol") - 1.0
        raw = (direction * past.sign() / width).fill_null(0.0)
        held = pl.when(index % horizon == 0).then(raw).otherwise(None)
        frames.append(
            ordered.select(
                "ts",
                "symbol",
                pl.lit(candidate["candidate_id"]).alias("candidate_id"),
                held.forward_fill().over("symbol").fill_null(0.0).alias("target"),
                pl.col("ts").alias("event_ms"),
                (pl.col("ts") + BAR_MS - 1).alias("available_ms"),
                (pl.col("ts") + BAR_MS - 1).alias("decision_ms"),
                (pl.col("ts") + BAR_MS).alias("execution_ms"),
            )
        )
    return pl.concat(frames)
"""
if f"\nBAR_MS = {BAR_MS}\n" not in _STRATEGY_SOURCE:
    raise RuntimeError("the fixture strategy clock is out of step with the synthetic bar")

_AUDIT_RUN: Final = """\
import json
import math
import runpy
import sys
from dataclasses import asdict
from pathlib import Path

import polars as pl

from evaluation.sandbox.leakage_checks import (
    audit_strategy_leakage,
    run_future_perturbation_test,
    run_prefix_truncation_test,
)

directory = Path(sys.argv[1])
seed = int(sys.argv[2])
cuts = int(sys.argv[3])
bars = pl.read_parquet(directory / "bars.parquet")
params = json.loads((directory / "spec.json").read_text(encoding="utf-8"))["params"]
propose = runpy.run_path(str(directory / "strategy.py"))["propose_orders"]
stamps = sorted(bars["ts"].unique().to_list())


def phase_cuts(subset):
    # Evenly spaced cuts miss a leak that shows only at the first bar of a holding block.
    # One cut at every phase of the longest common block, mid-sample and at the end.
    period = math.lcm(*(int(c["horizon_bars"]) for c in subset))
    middle = len(stamps) // 2
    chosen = {*range(middle, middle + period), *range(len(stamps) - 1 - period, len(stamps) - 1)}
    return sorted(stamps[i] for i in chosen if 0 <= i < len(stamps) - 1)


def audit(subset):
    def signal(frame):
        return propose(frame, {**params, "candidates": subset})

    result = asdict(audit_strategy_leakage(signal, bars, n_cuts=cuts, seed=seed))
    extra = phase_cuts(subset)
    prefix_ok, prefix_detail = run_prefix_truncation_test(signal, bars, extra)
    future_ok, future_detail = run_future_perturbation_test(signal, bars, extra, seed=seed)
    result["details"] += [f"phase_cuts_ms={extra}", prefix_detail, future_detail]
    result["prefix_truncation_passed"] = result["prefix_truncation_passed"] and prefix_ok
    result["future_perturbation_passed"] = result["future_perturbation_passed"] and future_ok
    result["passed"] = result["passed"] and prefix_ok and future_ok
    return result


# One audit of the whole batch; only a failed batch is re-audited per candidate.
batch = audit(params["candidates"])
results = {"batch": batch, "candidates": {}}
if not batch["passed"]:
    for candidate in params["candidates"]:
        results["candidates"][candidate["candidate_id"]] = audit([candidate])
(directory / "audit.json").write_text(json.dumps(results), encoding="utf-8")
"""


class ReplayConfigurationError(ValueError):
    """The requested replay cannot be run as asked; nothing was written."""


# --------------------------------------------------------------------------------------
# report notices: generated from fixed text, and nothing else is accepted
# --------------------------------------------------------------------------------------

_SMOKE_TEMPLATE: Final = (
    CAVEAT_NOTICE + ". PIPELINE_SMOKE_TEST: checks that the procedure runs without leakage, "
    "applies the selection rule and keeps complete records; no false-discovery number is "
    "estimated. Runs with an operational failure: {failed} of {runs}."
)
_REPORTED_TEMPLATE: Final = (
    CAVEAT_NOTICE + ". REPEATED_FALSE_DISCOVERY_EXPERIMENT: estimated_fdr is the mean per-run "
    "false discovery proportion of this procedure over {evaluable} evaluable runs of {runs} "
    "on the synthetic {mode} DGP only; DGP misspecification is possible."
)
_WITHHELD_TEMPLATE: Final = (
    CAVEAT_NOTICE + ". REPEATED_FALSE_DISCOVERY_EXPERIMENT: only {evaluable} of {runs} runs "
    "were evaluable and at least " + str(REPEATED_MIN_RUNS) + " are required; estimated_fdr "
    "is withheld."
)


def _pattern(template: str) -> re.Pattern[str]:
    escaped = re.escape(template)
    for name in ("failed", "runs", "evaluable"):
        escaped = escaped.replace(re.escape("{" + name + "}"), f"(?P<{name}>0|[1-9][0-9]*)")
    escaped = escaped.replace(re.escape("{mode}"), "(?P<mode>null|positive)")
    return re.compile(escaped)


_SMOKE_PATTERN: Final = _pattern(_SMOKE_TEMPLATE)
_REPORTED_PATTERN: Final = _pattern(_REPORTED_TEMPLATE)
_WITHHELD_PATTERN: Final = _pattern(_WITHHELD_TEMPLATE)


def smoke_notice(*, failed: int, runs: int) -> str:
    """The only notice a PIPELINE_SMOKE_TEST report may carry."""
    return _SMOKE_TEMPLATE.format(failed=failed, runs=runs)


def repeated_notice(*, evaluable: int, runs: int, mode: Literal["null", "positive"]) -> str:
    """The only notices a REPEATED_FALSE_DISCOVERY_EXPERIMENT report may carry."""
    if evaluable >= REPEATED_MIN_RUNS:
        return _REPORTED_TEMPLATE.format(evaluable=evaluable, runs=runs, mode=mode)
    return _WITHHELD_TEMPLATE.format(evaluable=evaluable, runs=runs)


@dataclass(frozen=True)
class ReplayReport:
    n_runs: int
    classification: Literal["PIPELINE_SMOKE_TEST", "REPEATED_FALSE_DISCOVERY_EXPERIMENT"]
    estimated_fdr: float | None  # n_runs <= 2 이면 반드시 None (추정 주장 금지!)
    leakage_detected_count: int
    ledger_complete: bool
    caveat_notice: str

    def __post_init__(self) -> None:
        if isinstance(self.n_runs, bool) or not isinstance(self.n_runs, int) or self.n_runs < 1:
            raise ValueError("n_runs must be a positive int")
        if self.n_runs <= SMOKE_MAX_RUNS:
            if self.classification != "PIPELINE_SMOKE_TEST" or self.estimated_fdr is not None:
                raise ValueError(
                    "T06: one or two runs are a PIPELINE_SMOKE_TEST with estimated_fdr=None"
                )
        elif self.n_runs < REPEATED_MIN_RUNS:
            raise ValueError(f"T06: {self.n_runs} runs are neither a smoke test nor repeated")
        elif self.classification != "REPEATED_FALSE_DISCOVERY_EXPERIMENT":
            raise ValueError("T06: 20 or more runs are a REPEATED_FALSE_DISCOVERY_EXPERIMENT")
        fdr = self.estimated_fdr
        if fdr is not None and (
            isinstance(fdr, bool)
            or not isinstance(fdr, float)
            or not math.isfinite(fdr)
            or not 0.0 <= fdr <= 1.0
        ):
            raise ValueError("estimated_fdr must be None or a finite float in [0, 1]")
        count = self.leakage_detected_count
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValueError("leakage_detected_count must be a non-negative int")
        if not isinstance(self.ledger_complete, bool):
            raise TypeError("ledger_complete must be a bool")
        if not isinstance(self.caveat_notice, str):
            raise TypeError("caveat_notice must be a str")
        self._check_notice()

    def _check_notice(self) -> None:
        notice = self.caveat_notice
        if self.classification == "PIPELINE_SMOKE_TEST":
            match = _SMOKE_PATTERN.fullmatch(notice)
            if match is None:
                raise ValueError("caveat_notice must be the fixed PIPELINE_SMOKE_TEST notice")
            if int(match["runs"]) != self.n_runs or int(match["failed"]) > self.n_runs:
                raise ValueError("caveat_notice counts do not match the report")
            return
        reported = _REPORTED_PATTERN.fullmatch(notice)
        withheld = _WITHHELD_PATTERN.fullmatch(notice)
        match = reported or withheld
        if match is None:
            raise ValueError("caveat_notice must be a fixed repeated-experiment notice")
        evaluable = int(match["evaluable"])
        if int(match["runs"]) != self.n_runs or evaluable > self.n_runs:
            raise ValueError("caveat_notice counts do not match the report")
        if reported is not None and (evaluable < REPEATED_MIN_RUNS or self.estimated_fdr is None):
            raise ValueError("a reported estimate needs 20 evaluable runs and a value")
        if withheld is not None and (
            evaluable >= REPEATED_MIN_RUNS or self.estimated_fdr is not None
        ):
            raise ValueError("a withheld estimate must be None with fewer than 20 evaluable runs")


# --------------------------------------------------------------------------------------
# input validation
# --------------------------------------------------------------------------------------


def _within(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
    except ValueError:
        return False
    return True


def _validated_root(tmp_root: object) -> Path:
    if not isinstance(tmp_root, Path):
        raise ReplayConfigurationError(
            f"tmp_root must be a pathlib.Path, got {type(tmp_root).__name__}"
        )
    if not tmp_root.is_dir():
        raise ReplayConfigurationError(f"tmp_root must be an existing directory: {tmp_root}")
    root = tmp_root.resolve(strict=True)
    for protected in (_ROOT, *_EXTERNAL_REPOS):
        resolved = protected.resolve(strict=False)
        if _within(root, resolved) or _within(resolved, root):
            raise ReplayConfigurationError(
                f"tmp_root must be outside the repository and the external repos: {root}"
            )
    if any(root.iterdir()):
        raise ReplayConfigurationError(f"tmp_root must be empty so no ledger is reused: {root}")
    return root


def _classification(
    n_runs: object,
) -> Literal["PIPELINE_SMOKE_TEST", "REPEATED_FALSE_DISCOVERY_EXPERIMENT"]:
    if isinstance(n_runs, bool) or not isinstance(n_runs, int) or n_runs < 1:
        raise ReplayConfigurationError(f"n_runs must be a positive int, got {n_runs!r}")
    if n_runs <= SMOKE_MAX_RUNS:
        return "PIPELINE_SMOKE_TEST"
    if n_runs < REPEATED_MIN_RUNS:
        raise ReplayConfigurationError(
            f"n_runs={n_runs}: 1-{SMOKE_MAX_RUNS} runs are a PIPELINE_SMOKE_TEST and at least "
            f"{REPEATED_MIN_RUNS} are needed for a false-discovery experiment (T06)"
        )
    return "REPEATED_FALSE_DISCOVERY_EXPERIMENT"


def _bar_window(window: dict[str, Any]) -> tuple[int, int]:
    """Synthetic bars covered by a mandate window: [first, last] inclusive."""
    start = datetime.fromisoformat(str(window["start_utc"])).date()
    end = datetime.fromisoformat(str(window["end_utc"])).date()
    origin = synthetic_date(0)
    return (start - origin).days, (end - origin).days


def _load_policy() -> MandatePolicy:
    """The synthetic mandate, checked against the replay's bar windows (fail closed)."""
    policy = load_mandate_policy(MANDATE_PATH)
    windows = {str(w["window"]): _bar_window(w) for w in policy.mandate.allowed_windows}
    expected = {"discovery": (0, _DISCOVERY_END - 1), "is": (_DISCOVERY_END, _IS_END - 1)}
    if windows != expected:
        raise ReplayConfigurationError(
            f"synthetic mandate windows {windows} differ from the replay bars {expected}"
        )
    oos = datetime.fromisoformat(policy.oos.start_utc).date()
    if oos != synthetic_date(_IS_END) or policy.oos.allowed_in_zone_a:
        raise ReplayConfigurationError("the synthetic hold-out must start after every window")
    return policy


# --------------------------------------------------------------------------------------
# small numeric helpers
# --------------------------------------------------------------------------------------


def _t_stat(values: NDArray[np.float64]) -> float | None:
    """Mean over its standard error; undefined for fewer than two points or zero variance."""
    if values.size < 2:
        return None
    deviation = float(np.std(values, ddof=1))
    if not math.isfinite(deviation) or deviation == 0.0:
        return None
    return float(np.mean(values)) / deviation * math.sqrt(values.size)


def _finite(value: float | None) -> float | None:
    return value if value is not None and math.isfinite(value) else None


def _score(net_t: float | None) -> float:
    """Selection score: an undefined t-statistic ranks below every defined one."""
    return net_t if net_t is not None else -math.inf


def _utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _window(start_bar: int, end_bar: int) -> dict[str, int]:
    """Bar-index window in milliseconds (no calendar is attached outside the mandate)."""
    return {"start_ms": start_bar * BAR_MS, "end_ms_exclusive": end_bar * BAR_MS}


# --------------------------------------------------------------------------------------
# candidates, market, P&L
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Spec:
    family: str
    lookback: int
    horizon: int

    @property
    def direction(self) -> float:
        return 1.0 if self.family == "MOMENTUM" else -1.0


def _key(card: HypothesisCard) -> str:
    return f"{card.card_id}:v{card.version}"


def _spec(card: HypothesisCard) -> _Spec:
    estimand = card.primary_estimand
    family = (card.map_cell or {}).get("mechanism_family")
    lookback, horizon = estimand.get("lookback_bars"), estimand.get("horizon_bars")
    if (
        family not in ("MOMENTUM", "REVERSAL")
        or type(lookback) is not int
        or type(horizon) is not int
        or lookback < 1
        or horizon < 1
    ):
        raise ValueError(f"card {_key(card)} does not describe a replay grid strategy")
    return _Spec(str(family), lookback, horizon)


def _params(cards: Sequence[HypothesisCard]) -> dict[str, Any]:
    out = []
    for card in cards:
        spec = _spec(card)
        out.append(
            {
                "candidate_id": _key(card),
                "family": spec.family,
                "lookback_bars": spec.lookback,
                "horizon_bars": spec.horizon,
            }
        )
    return {"candidates": out}


@dataclass(frozen=True)
class _Market:
    symbols: tuple[str, ...]
    open_: NDArray[np.float64]  # (T, N), rows are absolute bars
    close: NDArray[np.float64]

    def forward(self, start: int, end: int) -> NDArray[np.float64]:
        """Return earned by a position decided at bar t: bar t+1 open to close (t in window)."""
        realized = self.close[start + 1 : end + 1] / self.open_[start + 1 : end + 1] - 1.0
        return np.asarray(realized, dtype=np.float64)

    def weights(self, spec: _Spec, start: int, end: int) -> NDArray[np.float64]:
        """The fixture strategy's targets on bars [start, end), computed from history only.

        Used by the mock researcher to measure Card economics on the discovery window.
        """
        n_bars, width = self.close.shape
        past = np.full((n_bars, width), np.nan)
        past[spec.lookback :] = self.close[spec.lookback :] / self.close[: -spec.lookback] - 1.0
        raw = np.nan_to_num(spec.direction * np.sign(past) / width, nan=0.0)
        held = np.zeros_like(raw)
        current = np.zeros(width)
        for t in range(end):
            if t % spec.horizon == 0:
                current = raw[t]
            held[t] = current
        return np.asarray(held[start:end], dtype=np.float64)


def _market(panel: pl.DataFrame) -> _Market:
    symbols = tuple(sorted(panel["symbol"].unique().to_list()))
    frames = [panel.filter(pl.col("symbol") == s).sort("ts") for s in symbols]
    return _Market(
        symbols,
        np.stack([f["open"].to_numpy() for f in frames], axis=1).astype(np.float64),
        np.stack([f["close"].to_numpy() for f in frames], axis=1).astype(np.float64),
    )


def _signal_problems(
    signals: pl.DataFrame, bars: pl.DataFrame, candidate_ids: Sequence[str]
) -> dict[str, str]:
    """Stage 0 execution contract: one finite target per bar, next-bar clock, bounded size.

    Returns a reason for every candidate whose rows violate the contract. A missing (null)
    key or clock value is a violation; it is never skipped by a comparison.
    """
    required = {*_KEY_COLUMNS, *_CLOCK}
    missing = sorted(required - set(signals.columns))
    if missing:
        return dict.fromkeys(candidate_ids, f"signal output lacks columns {missing}")
    expected = bars.select("ts", "symbol")
    problems: dict[str, str] = {}
    unknown = set(signals["candidate_id"].unique().to_list()) - set(candidate_ids)
    for candidate_id in candidate_ids:
        rows = signals.filter(pl.col("candidate_id") == candidate_id)
        if unknown:
            problems[candidate_id] = f"signal output names unregistered candidates {unknown}"
            continue
        nulls = [c for c in ("ts", "symbol", *_CLOCK) if rows[c].null_count()]
        if nulls:
            problems[candidate_id] = f"market clock columns must not be null: {nulls}"
            continue
        if rows.height != expected.height or rows.select("ts", "symbol").is_duplicated().any():
            problems[candidate_id] = "signal rows must cover every bar exactly once"
            continue
        if rows.join(expected, on=["ts", "symbol"], how="anti").height:
            problems[candidate_id] = "signal rows name bars that were not supplied"
            continue
        target = rows["target"].cast(pl.Float64)
        if target.null_count() or not bool(target.is_finite().all()):
            problems[candidate_id] = "targets must be finite"
            continue
        if bool((target.abs() > 1.0).any()):
            problems[candidate_id] = "targets must lie within [-1, 1] of capital"
            continue
        violated = rows.select(
            pl.any_horizontal(
                pl.col("event_ms") != pl.col("ts"),
                pl.col("available_ms") != pl.col("ts") + BAR_MS - 1,
                pl.col("decision_ms") != pl.col("ts") + BAR_MS - 1,
                pl.col("execution_ms") != pl.col("ts") + BAR_MS,
            )
            .fill_null(True)
            .any()
        ).item()
        if violated:
            problems[candidate_id] = "market clock must be decision at bar close, next-bar fill"
    return problems


def _positions(
    signals: pl.DataFrame, candidate_id: str, symbols: Sequence[str], start: int, end: int
) -> NDArray[np.float64]:
    rows = signals.filter(
        pl.col("candidate_id") == candidate_id,
        pl.col("ts") >= start * BAR_MS,
        pl.col("ts") < end * BAR_MS,
    )
    wide = rows.pivot(on="symbol", index="ts", values="target").sort("ts")
    return wide.select(list(symbols)).to_numpy().astype(np.float64)


@dataclass(frozen=True)
class _Performance:
    gross: NDArray[np.float64]
    net: NDArray[np.float64]
    turnover: NDArray[np.float64]
    cost: CostFeasibilityResult

    @property
    def net_t(self) -> float | None:
        return _t_stat(self.net)


def _performance(
    weights: NDArray[np.float64],
    forward: NDArray[np.float64],
    factsheet: dict[str, Any],
) -> _Performance:
    """Per-bar gross and pessimistic-net P&L of positions held over the next bar."""
    gross = np.sum(weights * forward, axis=1)
    previous = np.vstack([np.zeros((1, weights.shape[1])), weights[:-1]])
    turnover = np.sum(np.abs(weights - previous), axis=1)
    cost = compute_pessimistic_cost_and_c_star(
        gross,
        turnover,
        order_type="TAKER",
        factsheet=factsheet,
        tick_bp=_SYNTHETIC_TICK_BP,
    )
    total_cost = cost.pessimistic_cost_ratio
    total_turnover = cost.turnover_notional_ratio
    if total_cost is None or total_turnover is None:
        raise RuntimeError(f"taker cost model unavailable: {cost.blocked_reason}")
    per_bar = turnover * (total_cost / total_turnover) if total_turnover > 0 else turnover * 0.0
    net = gross - per_bar
    if not math.isclose(float(gross.sum() - net.sum()), total_cost, rel_tol=1e-9, abs_tol=1e-12):
        raise RuntimeError("per-bar costs do not reconcile with the pessimistic cost model")
    return _Performance(gross, net, turnover, cost)


# --------------------------------------------------------------------------------------
# mock CLI (deterministic stand-in for the research models, 09 §3.5b / T3_03 §6)
# --------------------------------------------------------------------------------------


@dataclass
class _RunWriter:
    ledger: AppendOnlyLedger
    mandate: ResearchMandate
    cycle_id: str

    @property
    def campaign_id(self) -> str:
        return self.mandate.campaign_id

    def event(self, kind: str, key: str, payload: dict[str, Any]) -> None:
        event_id = f"replay:{self.cycle_id}:{kind}:{key}"
        self.ledger.append_event(
            LedgerEvent(
                event_id=event_id,
                event_type=kind,
                timestamp=_utc_now(),
                actor=_ACTOR,
                node_id="local",
                campaign_id=self.campaign_id,
                silo=self.mandate.silo,
                spec_hash=canonical_json_hash(payload),
                policy_version=self.mandate.policy_version,
                visibility="LOCAL",
                idempotency_key=event_id,
                payload=payload,
            )
        )

    def exposure(self, source: str, key: str, scope: dict[str, Any]) -> None:
        scope = {**scope, "campaign_id": self.campaign_id, "zone": ZoneId.ZONE_A.value}
        exposure_id = f"{source.lower()}_{canonical_json_hash({'key': key, **scope})[:32]}"
        self.ledger.insert_record(
            "exposures",
            {
                "exposure_id": exposure_id,
                "evidence_scope_json": scope,
                "source": source,
                "actor": _ACTOR,
                "payload_json": {"key": key},
            },
            idempotency_key=exposure_id,
        )


class _MockResearchCli:
    """Deterministic skill outputs; every invocation is recorded in the ledger."""

    def __init__(self, writer: _RunWriter) -> None:
        self._writer = writer
        self._calls = 0

    def invoke(self, skill: str, inputs: dict[str, Any], artifact: dict[str, Any]) -> Any:
        self._calls += 1
        job_id = f"{self._writer.cycle_id}:job:{self._calls:03d}:{skill}"
        self._writer.event(
            "MOCK_CLI_INVOCATION",
            job_id,
            {
                "job_id": job_id,
                "skill": skill,
                "provider": "MOCK_CLI",
                "input_sha256": canonical_json_hash(inputs),
                "output_sha256": canonical_json_hash(artifact),
                **({"inputs": inputs} if skill == "refine_card" else {}),
                "output": artifact if skill == "refine_card" else None,
            },
        )
        return artifact

    def eda_plan(self, attempt: int, refs: list[str]) -> dict[str, Any]:
        horizon = _EDA_HORIZONS[attempt]
        artifact = {
            "operation": "scan_response",
            "statistic": "rank_ic",
            "horizon_bars": horizon,
            "question": f"Does the past {horizon}-bar return predict the next {horizon} bars?",
            "expected_evaluated_cells": 1,
        }
        return dict(self.invoke("eda_plan", {"attempt": attempt, "refs": refs}, artifact))

    def eda_interpret(self, request_id: str, measured: dict[str, Any]) -> str:
        ic, count = measured.get("rank_ic"), measured.get("sample_count")
        strong = (
            ic is not None
            and isinstance(count, int)
            and count > 0
            and abs(float(ic)) * math.sqrt(count) >= _EDA_T_MIN
        )
        action = "PROPOSE_CARD" if strong else "REQUEST_ONE_EDA"
        artifact = {"finding": f"rank_ic={ic}", "next_action": action}
        return str(self.invoke("eda_interpret", {"request": request_id}, artifact)["next_action"])

    def hypothesis_cards(
        self,
        evidence: list[str],
        market: _Market,
        factsheet: dict[str, Any],
    ) -> list[HypothesisCard]:
        """One Card per grid cell, its economics measured on the discovery window only."""
        writer = self._writer
        raw = []
        for slot, (family, lookback, horizon) in enumerate(_GRID, start=1):
            spec = _Spec(family, lookback, horizon)
            card_id = (
                "card_"
                + canonical_json_hash(
                    {"cycle": writer.cycle_id, "slot": slot, "grid": [family, lookback, horizon]}
                )[:24]
            )
            raw.append(_card_payload(writer, card_id, 1, spec, market, factsheet, []))
        self.invoke(
            "hypothesis_card", {"cycle_id": writer.cycle_id, "evidence": evidence}, {"cards": raw}
        )
        # Model output is validated exactly as the controller validates it.
        return [HypothesisCard.model_validate(payload) for payload in raw]

    def implement(self, keys: list[str]) -> str:
        artifact = {"python_source": _STRATEGY_SOURCE}
        return str(self.invoke("implement_and_debug", {"specs": keys}, artifact)["python_source"])

    def refine(
        self, parent: HypothesisCard, market: _Market, factsheet: dict[str, Any]
    ) -> HypothesisCard:
        """Neighbouring parameter refinement of an eligible parent: twice the lookback."""
        spec = _spec(parent)
        child = _Spec(spec.family, spec.lookback * 2, spec.horizon)
        payload = _card_payload(
            self._writer,
            parent.card_id,
            parent.version + 1,
            child,
            market,
            factsheet,
            [_key(parent)],
            root_id=parent.root_id,
        )
        self.invoke("refine_card", {"parent": _key(parent)}, {"card": payload})
        return HypothesisCard.model_validate(payload)


def _card_payload(
    writer: _RunWriter,
    card_id: str,
    version: int,
    spec: _Spec,
    market: _Market,
    factsheet: dict[str, Any],
    parents: list[str],
    *,
    root_id: str | None = None,
) -> dict[str, Any]:
    """A complete Card for one grid strategy, with economics measured on discovery bars."""
    weights = market.weights(spec, 0, _DISCOVERY_END - 1)
    measured = _performance(weights, market.forward(0, _DISCOVERY_END - 1), factsheet)
    bars = float(weights.shape[0])
    cost_ratio = measured.cost.pessimistic_cost_ratio
    if cost_ratio is None:
        raise RuntimeError("discovery cost could not be measured")
    period = f"synthetic bars 0-{_DISCOVERY_END - 1} (discovery)"
    return {
        "card_id": card_id,
        "version": version,
        "root_id": root_id or card_id,
        "parents": parents,
        "campaign_id": writer.campaign_id,
        "cycle_id": writer.cycle_id,
        "slot": "SYNTHETIC_GRID" if version == 1 else "REFINEMENT",
        "silo": writer.mandate.silo.value,
        "profiles": ["A1"],
        "entry_mode": "DATA_DRIVEN",
        "lane": "L1",
        "representation": "TargetPositionPolicy",
        "mechanism_claim": "UNRESOLVED",
        "mechanism": {},
        "map_cell": {
            "silo": writer.mandate.silo.value,
            "mechanism_family": spec.family,
            "data_category": "price",
            "horizon_bucket": f"{spec.horizon}d",
            "representation": "TargetPositionPolicy",
        },
        "primary_estimand": {
            "target": f"net return of {spec.family} {spec.lookback}-bar sign positions",
            "horizon": f"{spec.horizon}d",
            "direction": "positive",
            "null": "zero mean net return",
            "metric": "net_sharpe_annualized",
            "symbols": list(market.symbols),
            "lookback_bars": spec.lookback,
            "horizon_bars": spec.horizon,
            "endogenous_position": False,
        },
        "minimal_trade_representation": (
            f"{spec.family} sign of the {spec.lookback}-bar return, equal weight across the "
            f"synthetic universe, rebalanced every {spec.horizon} bars"
        ),
        "auxiliary_predictions": [
            {
                "observable": "sign agreement of per-symbol IS P&L",
                "expected": "most symbols contribute with the same sign",
                "distinguishes_from": "CE1",
                "status": "TESTABLE",
                "basis": "per-symbol P&L is available from the IS run",
            }
        ],
        "competing_explanations": [
            {
                "id": "CE1",
                "text": "selection among grid cells on noise (multiple testing)",
                "kind": "NON_MECHANISM",
            }
        ],
        "falsification": "net Sharpe below 1.0 and net Calmar below 2.0 on the IS window",
        "cost_feasibility": {
            "method": "UNCONDITIONAL",
            "basis": {
                "period": period,
                "capital_base": "NAV",
                "leverage": 1.0,
                "order_type": "TAKER",
            },
            "items": [
                {
                    "name": "gross_expected_pnl",
                    "value": float(measured.gross.sum()) / bars,
                    "unit": "ratio_of_nav_per_bar",
                    "provenance": "MEASURED",
                    "source": "discovery window",
                    "period": period,
                },
                {
                    "name": "cost_execution",
                    "value": float(cost_ratio) / bars,
                    "unit": "ratio_of_nav_per_bar",
                    "provenance": "MEASURED",
                    "source": f"{measured.cost.method} on discovery turnover",
                    "period": period,
                },
            ],
        },
        "data_requirements": [
            {"dataset": _DATASET, "fields": ["close"], "availability_status": "PIT_VERIFIED"}
        ],
        "activation_regime": "ALWAYS_ON",
        "complexity": "C0",
        "budget_estimate": {"compute": 1.0, "tokens": 0, "search_cells": 1},
    }


# --------------------------------------------------------------------------------------
# observation and EDA
# --------------------------------------------------------------------------------------


def _observe(writer: _RunWriter, discovery: pl.DataFrame) -> list[str]:
    """Fixed monitoring panels (deterministic, no model) on the discovery window."""
    frame = discovery.with_columns(pl.col("return").abs().alias("volatility"))
    first, second = sorted(frame["symbol"].unique().to_list())[:2]
    pair = compare_relationship(
        frame.filter(pl.col("symbol") == first).select("ts", "symbol", value=pl.col("return")),
        frame.filter(pl.col("symbol") == second).select("ts", "symbol", value=pl.col("return")),
        window_bars=50,
        max_lag=0,
    )
    measured = {
        "FP01_NEXT_BAR_RETURN": scan_response(frame, target_col="return", horizon_bars=1),
        "FP02_VOLATILITY_PERSISTENCE": scan_response(
            frame, target_col="volatility", horizon_bars=1
        ),
        "FP03_COMMON_FACTOR": {"pair": [first, second], "correlation": pair["correlations"][0]},
    }
    refs = []
    for panel_id in _PANELS:
        observation_id = f"{writer.cycle_id}:{panel_id}"
        writer.ledger.insert_record(
            "observations",
            {
                "observation_id": observation_id,
                "query_id": observation_id,
                "campaign_id": writer.campaign_id,
                "cycle_id": writer.cycle_id,
                "silo": writer.mandate.silo.value,
                "window_json": _window(0, _DISCOVERY_END),
                "payload_json": {"panel_id": panel_id, "measured": measured[panel_id]},
            },
            idempotency_key=observation_id,
        )
        writer.exposure("FIXED_MONITORING", observation_id, {"window": _window(0, _DISCOVERY_END)})
        refs.append(observation_id)
    return refs


def _explore(
    writer: _RunWriter,
    cli: _MockResearchCli,
    discovery: pl.DataFrame,
    refs: list[str],
    cap: int,
) -> tuple[list[str], str]:
    """Bounded EDA sub-loop (mandate cap): scan k-bar returns against the next k bars."""
    queries: list[str] = []
    for attempt in range(min(cap, len(_EDA_HORIZONS))):
        plan = cli.eda_plan(attempt, refs)
        horizon = int(plan["horizon_bars"])
        request_id = f"{writer.cycle_id}:eda:{attempt + 1}"
        query_id = f"{request_id}:q1"
        blocks = discovery.filter((pl.col("ts") // BAR_MS) % horizon == horizon - 1).with_columns(
            pl.col("close").log().diff().over("symbol").alias("log_return")
        )
        measured = scan_response(
            blocks.with_columns(pl.col("log_return").alias("state_value")).drop_nulls(),
            target_col="log_return",
            horizon_bars=1,
        )
        writer.ledger.insert_record(
            "eda_requests",
            {
                "eda_request_id": request_id,
                "question_id": f"{writer.cycle_id}:question",
                "campaign_id": writer.campaign_id,
                "cycle_id": writer.cycle_id,
                "operation": plan["operation"],
                "statistic": plan["statistic"],
                "expected_evaluated_cells": plan["expected_evaluated_cells"],
                "adaptive_flag": 1,
                "status": "COMPLETED",
                "payload_json": {"request": plan, "observation_refs": refs},
            },
            idempotency_key=request_id,
        )
        writer.ledger.insert_record(
            "eda_queries",
            {
                "eda_query_id": query_id,
                "eda_request_id": request_id,
                "evaluated_cells": 1,
                "status": "COMPLETED",
                "result_json": measured,
            },
            idempotency_key=query_id,
        )
        writer.exposure("EXPLORATORY_EDA", query_id, {"window": _window(0, _DISCOVERY_END)})
        writer.ledger.insert_record(
            "trials",
            {
                "trial_id": query_id,
                "campaign_id": writer.campaign_id,
                "N_raw": 1,
                "N_unique": 1,
                "N_hypothesis": 0,
                "payload_json": {"eda_request_id": request_id, "status": "COMPLETED"},
            },
            idempotency_key=query_id,
        )
        queries.append(query_id)
        if cli.eda_interpret(request_id, measured) != "REQUEST_ONE_EDA":
            return queries, "PROPOSE_CARD"
    return queries, "EDA_CAP_REACHED"


# --------------------------------------------------------------------------------------
# triage and registration (shared campaign policy)
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Registered:
    card: HypothesisCard
    spec_hash: str
    lock_id: str


def _admit(
    writer: _RunWriter,
    engine: DeterministicTriageEngine,
    policy: MandatePolicy,
    cards: list[HypothesisCard],
    seed: int,
) -> tuple[list[TriageDecision], list[_Registered]]:
    """Triage the batch and register every card triage lets through (controller order)."""
    decisions = engine.triage_batch(
        cards, mandate=writer.mandate, m_limit=policy.budgets.ready_execute_m, seed=seed
    )
    registered: list[_Registered] = []
    for card, decision in zip(cards, decisions, strict=True):
        if decision.next_lifecycle_state is not OwnLifecycleState.TRIAGED:
            continue
        entry = _register(writer, card)
        if entry is not None:
            registered.append(entry)
    return decisions, registered


def _register(writer: _RunWriter, card: HypothesisCard) -> _Registered | None:
    """Lock the spec through the shared registration; a card over the refinement cap is
    recorded and skipped, never executed."""
    try:
        spec_hash, lock_id = register_and_lock_spec(
            card, mandate=writer.mandate, ledger=writer.ledger, is_refinement=card.version > 1
        )
    except RefinementLimitExceededError as exc:
        writer.event("REFINEMENT_LIMIT", _key(card), {"card": _key(card), "reason": str(exc)})
        return None
    return _Registered(card, spec_hash, lock_id)


# --------------------------------------------------------------------------------------
# implementation, leakage audit and Stage 0-3 judgement
# --------------------------------------------------------------------------------------


class _SandboxFailure(RuntimeError):
    """The Tier A container did not return signals."""


def _sandbox_signals(
    runner: DockerTierARunner,
    work: Path,
    source: str,
    params: dict[str, Any],
    bars: pl.DataFrame,
) -> pl.DataFrame:
    with TemporaryDirectory(dir=work, prefix="tier-a-") as directory:
        base = Path(directory)
        data, out = base / "data", base / "out"
        data.mkdir()
        out.mkdir()
        bars.write_parquet(data / "bars.parquet")
        (base / "strategy.py").write_text(source, encoding="utf-8")
        (base / "spec.json").write_text(
            json.dumps({"entry_fn": "propose_orders", "params": params}), encoding="utf-8"
        )
        result = runner.run_strategy(
            data_dir=data,
            strategy_file=base / "strategy.py",
            spec_file=base / "spec.json",
            output_dir=out,
        )
        if result.status != "OK" or result.signals_path is None:
            raise _SandboxFailure(f"Tier A {result.status}: {result.stderr_snippet}")
        return pl.read_parquet(result.signals_path)


def _audit(
    work: Path, source: str, params: dict[str, Any], bars: pl.DataFrame, seed: int
) -> dict[str, Any]:
    """Leakage audit in an isolated interpreter (trusted fixture source, ``python -I``)."""
    with TemporaryDirectory(dir=work, prefix="audit-") as directory:
        base = Path(directory)
        bars.write_parquet(base / "bars.parquet")
        (base / "strategy.py").write_text(source, encoding="utf-8")
        (base / "spec.json").write_text(json.dumps({"params": params}), encoding="utf-8")
        env = {
            key: value
            for key, value in os.environ.items()
            if key.upper() in {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH"}
        }
        env.update(
            PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1", POLARS_MAX_THREADS="4", OMP_NUM_THREADS="2"
        )
        subprocess.run(
            # -I ignores PYTHONUTF8, so UTF-8 mode is requested explicitly.
            [
                sys.executable,
                "-I",
                "-B",
                "-X",
                "utf8",
                "-c",
                _AUDIT_RUN,
                str(base),
                str(seed),
                str(_AUDIT_CUTS),
            ],
            cwd=base,
            env=env,
            check=True,
            timeout=_AUDIT_TIMEOUT_SEC,
            capture_output=True,
            encoding="utf-8",
            errors="backslashreplace",
        )
        results = json.loads((base / "audit.json").read_text(encoding="utf-8"))
    if not isinstance(results, dict):
        raise TypeError("leakage audit output must be a JSON object")
    return results


def _leakage_failures(
    audits: dict[str, Any], keys: Sequence[str]
) -> tuple[int, dict[str, tuple[str, str]]]:
    """Interpret the audit output: the count of leaking candidates and every failure.

    A passed batch audit clears every candidate. A failed batch must be attributed: each
    candidate that fails on its own is leakage, and a candidate without its own result, or a
    failed batch that no single candidate explains, is an implementation defect. Nothing
    unexplained passes.
    """
    batch = audits.get("batch")
    if not isinstance(batch, dict) or not isinstance(batch.get("passed"), bool):
        return 0, dict.fromkeys(keys, ("leakage audit returned no batch result", "IMPL_DEFECT"))
    if batch["passed"]:
        return 0, {}
    per_candidate = audits.get("candidates")
    per_candidate = per_candidate if isinstance(per_candidate, dict) else {}
    failures: dict[str, tuple[str, str]] = {}
    leaking = 0
    for key in keys:
        result = per_candidate.get(key)
        if not isinstance(result, dict) or not isinstance(result.get("passed"), bool):
            failures[key] = ("leakage audit returned no result for the candidate", "IMPL_DEFECT")
        elif not result["passed"]:
            leaking += 1
            failures[key] = ("; ".join(map(str, result.get("details", []))), "LOOKAHEAD_LEAKAGE")
    if not failures:
        reason = "the batch failed its leakage audit but no single candidate did"
        failures = dict.fromkeys(keys, (reason, "IMPL_DEFECT"))
    return leaking, failures


@dataclass(frozen=True)
class _Execution:
    """Signals of every candidate that passed the execution contract and the leakage audit."""

    signals: pl.DataFrame
    failures: dict[str, tuple[str, str]]
    leakage: int


def _execute(
    runner: DockerTierARunner,
    work: Path,
    source: str,
    cards: Sequence[HypothesisCard],
    bars: pl.DataFrame,
    seed: int,
) -> _Execution:
    """Tier A signals, the execution contract and a leakage audit on the same bars.

    Every failure fails closed: a candidate without clean signals and a passed audit is
    INVALID, never scored.
    """
    keys = [_key(card) for card in cards]
    params = _params(cards)
    try:
        signals = _sandbox_signals(runner, work, source, params, bars)
    except _SandboxFailure as exc:
        return _Execution(pl.DataFrame(), dict.fromkeys(keys, (str(exc), "IMPL_DEFECT")), 0)
    failures = {
        key: (reason, "IMPL_DEFECT")
        for key, reason in _signal_problems(signals, bars, keys).items()
    }
    pending = [key for key in keys if key not in failures]
    leakage = 0
    if pending:
        try:
            audits = _audit(work, source, params, bars, seed)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, TypeError) as exc:
            stderr = getattr(exc, "stderr", None)
            reason = f"leakage audit failed: {stderr[-1500:] if stderr else exc}"
            failures.update(dict.fromkeys(pending, (reason, "IMPL_DEFECT")))
        else:
            leakage, found = _leakage_failures(audits, pending)
            failures.update(found)
    return _Execution(signals, failures, leakage)


@dataclass(frozen=True)
class _Assessed:
    card: HypothesisCard
    spec_hash: str
    verdicts: list[VerdictRecord]
    weights: NDArray[np.float64] | None
    performance: _Performance | None

    @property
    def key(self) -> str:
        return _key(self.card)

    @property
    def valid(self) -> bool:
        return all(v.execution_status is ExecutionStatus.VALID for v in self.verdicts)

    @property
    def lifecycle(self) -> OwnLifecycleState:
        final = self.verdicts[-1]
        return lifecycle_after_verdict(final, stage=_verdict_stage(final))

    @property
    def eligible(self) -> bool:
        """UD-01: only a Stage 3 ADVANCE may be refined, selected or frozen."""
        return _eligible(self.verdicts)

    @property
    def net_t(self) -> float | None:
        return self.performance.net_t if self.performance is not None else None


def _verdict_stage(verdict: VerdictRecord) -> int:
    stage = (verdict.evidence_scope or {}).get("stage")
    if type(stage) is not int or stage not in (0, 1, 2, 3):
        raise ValueError(f"verdict {verdict.verdict_id!r} has no Stage 0-3 scope")
    return stage


def _eligible(verdicts: Sequence[VerdictRecord]) -> bool:
    return len(verdicts) == 4 and all(
        v.execution_status is ExecutionStatus.VALID
        and v.decision is VerdictDecision.ADVANCE
        and (v.evidence_scope or {}).get("stage") == stage
        for stage, v in enumerate(verdicts)
    )


def _run_id(card: HypothesisCard, stage: int) -> str:
    return f"run_{card.card_id}_v{card.version}_s{stage}"


def _invalid(
    writer: _RunWriter, card: HypothesisCard, reason: str, tag: str
) -> list[VerdictRecord]:
    """The controller's INVALID Stage 0 verdict for a candidate that never reached a test."""
    run_id = _run_id(card, 0)
    window: dict[str, Any] = _window(_DISCOVERY_END, _IS_END)
    return [
        VerdictRecord(
            verdict_id=f"verdict_{run_id}",
            run_id=run_id,
            execution_status=ExecutionStatus.INVALID,
            evidence_status=None,
            decision=None,
            policy_version=writer.mandate.policy_version,
            evidence_scope={
                "zone": ZoneId.ZONE_A.value,
                "stage": 0,
                "card_id": card.card_id,
                "card_version": card.version,
                "root_id": card.root_id,
                "campaign_id": writer.campaign_id,
                "window": window,
            },
            failure_tags=[tag],
            uncertainty={"failure": reason},
        )
    ]


def _nav(perf: _Performance, first_bar: int) -> NAVMetrics:
    """NAV net of the primary pessimistic cost, dated on the fictional synthetic calendar."""
    nav_series = np.r_[1.0, 1.0 + np.cumsum(perf.net)]
    return compute_nav_metrics(
        nav_series,
        np.zeros(nav_series.size),
        periods_per_year=_PERIODS_PER_YEAR,
        period_start=synthetic_date(first_bar).isoformat(),
        period_end=synthetic_date(first_bar + perf.net.size - 1).isoformat(),
    )


def _judge(
    writer: _RunWriter,
    judge: OwnStage0To3Judge,
    card: HypothesisCard,
    weights: NDArray[np.float64],
    forward: NDArray[np.float64],
    perf: _Performance,
    seed: int,
) -> list[VerdictRecord]:
    """Stage 0-3 exactly as the controller judges: MVS bundle, then the Own judge, stopping
    at the first stage that does not ADVANCE."""
    first_bar = _DISCOVERY_END + 1  # positions decided at bar t are realized on bar t + 1
    nav = _nav(perf, first_bar)
    dates: list[date] = [synthetic_date(first_bar + i) for i in range(perf.net.size)]
    split = len(dates) // 2
    folds = [(dates[0], dates[split - 1]), (dates[split], dates[-1])]
    previous = np.vstack([np.zeros((1, weights.shape[1])), weights[:-1]])
    trades = np.count_nonzero(weights != previous, axis=1)
    bars = [
        MVSBar(day, float(pnl), int(count), float(traded))
        for day, pnl, count, traded in zip(dates, perf.net, trades, perf.turnover, strict=True)
    ]
    spec = _spec(card)
    placebo: PlaceboDiagnosticResult = run_same_spec_placebo(
        weights,
        forward,
        endogenous_position=False,
        unsynced_multileg=False,
        is_cross_sectional=True,
        lookback_bars=spec.lookback,
        horizon_bars=spec.horizon,
        draws=_PLACEBO_DRAWS,
        seed=seed,
    )
    verdicts: list[VerdictRecord] = []
    for stage in (0, 1, 2, 3):
        mvs = run_mvs_bundle(
            stage=cast(Literal[1, 2, 3], max(1, stage)),
            # The execution contract and the leakage audit passed before any stage ran.
            pit_clock_verified=True,
            next_bar_execution_verified=True,
            cost_result=perf.cost,
            placebo_result=placebo,
            nav_metrics=nav,
            bars=bars,
            # The synthetic calendar has no stress episodes; the factsheet's are real dates.
            factsheet=None,
            folds=folds,
        )
        mvs.update(run_id=_run_id(card, stage), nav_cost_model=perf.cost.method)
        if stage >= 2:
            mvs["evidence"] = {"sufficient": bool(trades.sum() > 0)}
        verdict = judge.evaluate(
            card=card,
            stage=stage,
            mvs_result=mvs,
            cost_result=perf.cost,
            nav_metrics=nav,
            leakage_passed=True,
            mandate=writer.mandate,
        )
        verdict = verdict.model_copy(
            update={
                "evidence_scope": {
                    **(verdict.evidence_scope or {}),
                    "window": _window(_DISCOVERY_END, _IS_END),
                },
                "uncertainty": {
                    **verdict.uncertainty,
                    "mvs": json.loads(json.dumps(mvs, allow_nan=False)),
                    "is_net_t": _finite(perf.net_t),
                },
            }
        )
        verdicts.append(verdict)
        if verdict.decision is not VerdictDecision.ADVANCE:
            break
    return verdicts


def _assess(
    writer: _RunWriter,
    judge: OwnStage0To3Judge,
    entries: Sequence[_Registered],
    execution: _Execution,
    market: _Market,
    factsheet: dict[str, Any],
    seed: int,
) -> list[_Assessed]:
    forward = market.forward(_DISCOVERY_END, _IS_END - 1)
    out: list[_Assessed] = []
    for entry in entries:
        card = entry.card
        key = _key(card)
        if key in execution.failures:
            reason, tag = execution.failures[key]
            out.append(
                _Assessed(card, entry.spec_hash, _invalid(writer, card, reason, tag), None, None)
            )
            continue
        weights = _positions(execution.signals, key, market.symbols, _DISCOVERY_END, _IS_END - 1)
        perf = _performance(weights, forward, factsheet)
        verdicts = _judge(writer, judge, card, weights, forward, perf, seed)
        out.append(_Assessed(card, entry.spec_hash, verdicts, weights, perf))
    return out


def _record_assessment(
    writer: _RunWriter, item: _Assessed, metadata: dict[str, Any], triage_class: str
) -> None:
    """Runs, verdicts (``record_verdict``), the lifecycle event and the trial."""
    card = item.card
    for verdict in item.verdicts:
        stage = _verdict_stage(verdict)
        writer.ledger.insert_record(
            "runs",
            {
                "run_id": verdict.run_id,
                "attempt": 1,
                "card_id": card.card_id,
                "card_version": card.version,
                "root_id": card.root_id,
                "campaign_id": writer.campaign_id,
                "stage": stage,
                "spec_hash": item.spec_hash,
                "execution_status": verdict.execution_status.value,
                "policy_version": writer.mandate.policy_version,
                "code_hash": metadata["code_hash"],
                "payload_json": metadata,
            },
            idempotency_key=str(verdict.run_id),
        )
        record_verdict(writer.ledger, verdict, card=card, stage=stage)
    state = item.lifecycle
    if state is OwnLifecycleState.IS_EVALUATED:
        state = OwnLifecycleState.FREEZE_PENDING
    writer.event(
        state.value,
        item.key,
        {
            "card": item.key,
            "verdict_id": item.verdicts[-1].verdict_id,
            "cycle_id": writer.cycle_id,
        },
    )
    writer.ledger.insert_record(
        "trials",
        {
            "trial_id": item.key,
            "run_id": item.verdicts[-1].run_id,
            "card_id": card.card_id,
            "card_version": card.version,
            "root_id": card.root_id,
            "campaign_id": writer.campaign_id,
            "N_raw": 1,
            "N_unique": int(item.valid),
            "N_hypothesis": int(item.valid),
            "payload_json": {"cycle_id": writer.cycle_id, "triage_class": triage_class},
        },
        idempotency_key=item.key,
    )


def _record_unexecuted_trials(
    writer: _RunWriter,
    cards: Sequence[HypothesisCard],
    decisions: Sequence[TriageDecision],
    executed: set[str],
) -> None:
    """A trial for every batch card that was not executed (controller accounting)."""
    for card, decision in zip(cards, decisions, strict=True):
        if _key(card) in executed:
            continue
        unique = int(
            not decision.is_exact_duplicate
            and decision.next_lifecycle_state is not OwnLifecycleState.INVALID
        )
        writer.ledger.insert_record(
            "trials",
            {
                "trial_id": _key(card),
                "run_id": None,
                "card_id": card.card_id,
                "card_version": card.version,
                "root_id": card.root_id,
                "campaign_id": writer.campaign_id,
                "N_raw": 1,
                "N_unique": unique,
                "N_hypothesis": unique,
                "payload_json": {
                    "cycle_id": writer.cycle_id,
                    "triage_class": decision.triage_class.value,
                    "next_lifecycle_state": decision.next_lifecycle_state.value,
                },
            },
            idempotency_key=_key(card),
        )


# --------------------------------------------------------------------------------------
# selection, F01 diagnostic and hold-out
# --------------------------------------------------------------------------------------


def _selection_key(item: _Assessed) -> tuple[float, str, int]:
    return (-_score(item.net_t), item.card.card_id, item.card.version)


def _refinement_parent(assessed: Sequence[_Assessed]) -> _Assessed | None:
    """The eligible first version to refine, if any; a rejected card is terminal (UD-01)."""
    eligible = [item for item in assessed if item.eligible and item.card.version == 1]
    return min(eligible, key=_selection_key) if eligible else None


def _winner(assessed: Sequence[_Assessed]) -> _Assessed | None:
    eligible = [item for item in assessed if item.eligible]
    return min(eligible, key=_selection_key) if eligible else None


def _selection_null(
    weights: Sequence[NDArray[np.float64]],
    forward: NDArray[np.float64],
    factsheet: dict[str, Any],
    rng: np.random.Generator,
) -> list[float]:
    """Repeat selection and in-sample tuning on within-date label permutations.

    This is the selection-inclusive null of the F01 diagnostic: the same candidates, the same
    per-symbol sign tuning and the same max-net-t rule, applied where no position can align
    with its own instrument's future returns.
    """
    draws: list[float] = []
    for _ in range(_PLACEBO_DRAWS):
        shuffled = rng.permuted(forward, axis=1)
        scored = [(w, _performance(w, shuffled, factsheet)) for w in weights]
        leader, _ = max(scored, key=lambda pair: _score(pair[1].net_t))
        signs = np.where(np.sum(leader * shuffled, axis=0) >= 0, 1.0, -1.0)
        tuned = _performance(leader * signs, shuffled, factsheet)
        scores = [perf.net_t for _, perf in scored] + [tuned.net_t]
        draws.append(max(value for value in scores if value is not None))
    return draws


def _f01_diagnostic(
    assessed: Sequence[_Assessed],
    forward: NDArray[np.float64],
    factsheet: dict[str, Any],
    seed: int,
) -> dict[str, Any]:
    """Deliberately overfit diagnostic (09 §6 F01): tune the IS leader's per-symbol signs on
    the same data, then compare the fixed-strategy placebo with a selection-inclusive null.

    The tuned positions are never registered, never eligible and never frozen.
    """
    executed = [
        (item, item.weights) for item in assessed if item.eligible and item.weights is not None
    ]
    if not executed:
        return {"status": "NOT_APPLICABLE", "reason": "no eligible candidate"}
    leader, leader_weights = min(executed, key=lambda pair: _selection_key(pair[0]))
    signs = np.where(np.sum(leader_weights * forward, axis=0) >= 0, 1.0, -1.0)
    tuned = leader_weights * signs
    tuned_t = _performance(tuned, forward, factsheet).net_t
    placebo = run_same_spec_placebo(
        tuned,
        forward,
        endogenous_position=False,
        unsynced_multileg=False,
        is_cross_sectional=True,
        draws=_PLACEBO_DRAWS,
        seed=seed,
    )
    rng = np.random.default_rng(np.random.SeedSequence([seed, 1]))
    null_draws = _selection_null([weights for _, weights in executed], forward, factsheet, rng)
    selection_p95 = float(np.quantile(null_draws, 0.95))
    fixed_passed = (
        placebo.real_sharpe is not None
        and placebo.placebo_p95 is not None
        and placebo.real_sharpe > placebo.placebo_p95
    )
    selection_passed = tuned_t is not None and tuned_t > selection_p95
    return {
        "status": "APPLICABLE",
        "diagnostic_only": True,
        "tuned_from": leader.key,
        "tuned_net_t": _finite(tuned_t),
        "fixed_strategy_placebo": {
            "status": placebo.status,
            "real_sharpe": placebo.real_sharpe,
            "placebo_p95": placebo.placebo_p95,
            "empirical_p_descriptive": placebo.empirical_p_descriptive,
            "draws": placebo.draws,
            "passed": fixed_passed,
            "note": "same-spec placebo fixes the tuned positions and ignores selection",
        },
        "selection_inclusive_null": {
            "draws": len(null_draws),
            "p95_selected_net_t": selection_p95,
            "passed": selection_passed,
            "note": "selection and sign tuning repeated on label-permuted returns",
        },
        "selection_bias_flagged": bool(fixed_passed and not selection_passed),
        "promotion": "NONE: diagnostics never promote a candidate",
    }


_HoldoutStatus = Literal["HOLDOUT_CONFIRMED", "HOLDOUT_NOT_CONFIRMED", "INVALID"]


def decide_holdout(
    net_t: float | None, *, leakage_audit: Literal["PASSED", "FAILED"]
) -> _HoldoutStatus:
    """Apply the pre-registered rule to an independently audited hold-out statistic."""
    if leakage_audit == "FAILED":
        return "INVALID"
    if net_t is not None and math.isfinite(net_t) and net_t >= HOLDOUT_T_MIN:
        return "HOLDOUT_CONFIRMED"
    return "HOLDOUT_NOT_CONFIRMED"


@dataclass
class _Holdout:
    status: _HoldoutStatus
    leakage: int
    payload: dict[str, Any]


def _holdout(
    writer: _RunWriter,
    runner: DockerTierARunner,
    work: Path,
    source: str,
    bars: pl.DataFrame,
    market: _Market,
    winner: _Assessed,
    factsheet: dict[str, Any],
    seed: int,
) -> _Holdout:
    """Evaluate the frozen candidate once on bars the selection never saw.

    The candidate runs alone on its actual hold-out history (IS warm-up plus hold-out), and
    the same history is leakage-audited before any score is computed. An audit error, a
    contract violation or detected leakage makes the hold-out INVALID.
    """
    card = winner.card
    key = _key(card)
    history = bars.filter(pl.col("ts") // BAR_MS >= _DISCOVERY_END)
    window = _window(_IS_END, _N_BARS)
    writer.exposure("HOLDOUT_EVALUATION", key, {"card": key, "window": window})
    payload: dict[str, Any] = {"card": key, "window": window}
    execution = _execute(runner, work, source, [card], history, seed)
    if key in execution.failures:
        reason, tag = execution.failures[key]
        status = decide_holdout(None, leakage_audit="FAILED")
        payload.update(status=status, failure=reason, failure_tag=tag)
        writer.event("HOLDOUT_EVALUATED", key, payload)
        return _Holdout(status, execution.leakage, payload)
    weights = _positions(execution.signals, key, market.symbols, _IS_END, _N_BARS - 1)
    perf = _performance(weights, market.forward(_IS_END, _N_BARS - 1), factsheet)
    net_t = perf.net_t
    status = decide_holdout(net_t, leakage_audit="PASSED")
    payload.update(
        status=status,
        net_t=_finite(net_t),
        gross_t=_finite(_t_stat(perf.gross)),
        leakage_audit="PASSED",
    )
    writer.event("HOLDOUT_EVALUATED", key, payload)
    return _Holdout(status, 0, payload)


# --------------------------------------------------------------------------------------
# one run
# --------------------------------------------------------------------------------------


_RunStatus = Literal["EVALUABLE", "OPERATIONAL_FAILURE"]


@dataclass(frozen=True)
class FailureRecord:
    card: str
    stage: int | Literal["HOLDOUT"]
    verdict_id: str | None
    failure_tags: tuple[str, ...]

    def __post_init__(self) -> None:
        if self.stage != "HOLDOUT" and (type(self.stage) is not int or self.stage not in range(4)):
            raise ValueError("failure stage must be 0..3 or HOLDOUT")
        if (self.stage == "HOLDOUT") != (self.verdict_id is None):
            raise ValueError("only a hold-out failure has no verdict_id")


@dataclass(frozen=True)
class RunOutcome:
    run_status: _RunStatus
    failures: tuple[FailureRecord, ...]
    discovery: bool
    false_discovery: bool
    leakage_detected: int
    problems: tuple[str, ...]

    def __post_init__(self) -> None:
        if self.run_status != ("OPERATIONAL_FAILURE" if self.failures else "EVALUABLE"):
            raise ValueError("run_status must agree with operational failures")
        if self.false_discovery and not self.discovery:
            raise ValueError("false_discovery requires a discovery")
        if type(self.leakage_detected) is not int or self.leakage_detected < 0:
            raise ValueError("leakage_detected must be a non-negative int")


def classify_run(
    verdict_sequences: Mapping[str, Sequence[VerdictRecord]],
    holdout_payload: Mapping[str, Any] | None,
) -> tuple[_RunStatus, tuple[FailureRecord, ...]]:
    """Classify the run using every invalid verdict and any invalid hold-out."""
    failures = [
        FailureRecord(
            card, _verdict_stage(verdict), verdict.verdict_id, tuple(verdict.failure_tags)
        )
        for card, verdicts in verdict_sequences.items()
        for verdict in verdicts
        if verdict.execution_status is ExecutionStatus.INVALID
    ]
    if holdout_payload is not None and holdout_payload.get("status") == "INVALID":
        failures.append(
            FailureRecord(
                holdout_payload["card"], "HOLDOUT", None, (holdout_payload["failure_tag"],)
            )
        )
    failures.sort(key=lambda f: (f.card, 4 if f.stage == "HOLDOUT" else f.stage))
    return ("OPERATIONAL_FAILURE" if failures else "EVALUABLE"), tuple(failures)


def _failure_payload(failures: Sequence[FailureRecord]) -> list[dict[str, Any]]:
    return [
        {
            "card": f.card,
            "stage": f.stage,
            "verdict_id": f.verdict_id,
            "failure_tags": list(f.failure_tags),
        }
        for f in failures
    ]


def _false_discovery(discovery: bool, mode: str, family: str) -> bool:
    truth = POSITIVE_FIXTURE_TRUTH["weak_linear_alpha"]["mechanism_family"]
    return discovery and (mode == "null" or family != truth)


def aggregate_replay(
    outcomes: Sequence[RunOutcome], *, dgp_mode: Literal["null", "positive"]
) -> ReplayReport:
    """Summarize the replay, estimating FDR only over enough evaluable runs."""
    n_runs = len(outcomes)
    classification = _classification(n_runs)
    evaluable = [outcome for outcome in outcomes if outcome.run_status == "EVALUABLE"]
    estimate: float | None = None
    if classification == "PIPELINE_SMOKE_TEST":
        notice = smoke_notice(failed=n_runs - len(evaluable), runs=n_runs)
    else:
        if len(evaluable) >= REPEATED_MIN_RUNS:
            estimate = sum(outcome.false_discovery for outcome in evaluable) / len(evaluable)
        notice = repeated_notice(evaluable=len(evaluable), runs=n_runs, mode=dgp_mode)
    return ReplayReport(
        n_runs,
        classification,
        estimate,
        sum(outcome.leakage_detected for outcome in outcomes),
        all(not outcome.problems for outcome in outcomes),
        notice,
    )


def _run_once(
    writer: _RunWriter,
    policy: MandatePolicy,
    runner: DockerTierARunner,
    work: Path,
    panel: pl.DataFrame,
    *,
    dgp_mode: Literal["null", "positive"],
    run_seed: int,
    classification: str,
    factsheet: dict[str, Any],
) -> RunOutcome:
    market = _market(panel)
    bars = panel.select(_BAR_COLUMNS).sort("symbol", "ts")
    index = pl.col("ts") // BAR_MS
    discovery = panel.filter(index < _DISCOVERY_END)
    is_bars = bars.filter(index >= _DISCOVERY_END, index < _IS_END)
    writer.event(
        "REPLAY_RUN_STARTED",
        writer.cycle_id,
        {
            "classification": classification,
            "dgp_mode": dgp_mode,
            "run_seed": run_seed,
            "mandate_id": writer.mandate.mandate_id,
            "symbols": list(market.symbols),
            "windows": {
                "discovery": _window(0, _DISCOVERY_END),
                "is": _window(_DISCOVERY_END, _IS_END),
                "holdout": _window(_IS_END, _N_BARS),
            },
            "selection_rule": _SELECTION_RULE,
            "holdout_t_min": HOLDOUT_T_MIN,
        },
    )
    cli = _MockResearchCli(writer)
    refs = _observe(writer, discovery)
    queries, eda_status = _explore(
        writer, cli, discovery, refs, policy.budgets.max_eda_per_question
    )
    cards = cli.hypothesis_cards([*refs, *queries], market, factsheet)
    if len(cards) > policy.budgets.batch_k:
        raise RuntimeError("the mock CLI exceeded the mandate batch size")
    engine = DeterministicTriageEngine(factsheet, writer.ledger)
    decisions, registered = _admit(writer, engine, policy, cards, run_seed)
    source = cli.implement([_key(entry.card) for entry in registered])
    metadata = {
        "code_hash": canonical_json_hash({"python_source": source}),
        "sandbox_mode": "DOCKER_TIER_A",
        # The audit re-runs the trusted fixture source on truncated and perturbed bars in an
        # isolated host interpreter (python -I, minimal environment); signals come from Tier A.
        "leakage_audit_mode": "HOST_INTERPRETER_TRUSTED_FIXTURE",
        "run_seed": run_seed,
    }
    judge = OwnStage0To3Judge()
    triage_class = {d.card_id: d.triage_class.value for d in decisions}
    assessed: list[_Assessed] = []
    leakage = 0
    if registered:
        execution = _execute(
            runner, work, source, [entry.card for entry in registered], is_bars, run_seed
        )
        leakage += execution.leakage
        for entry in registered:
            writer.exposure(
                "IS_EXECUTION",
                _key(entry.card),
                {"card": _key(entry.card), "window": _window(_DISCOVERY_END, _IS_END)},
            )
        assessed = _assess(writer, judge, registered, execution, market, factsheet, run_seed)
        for item in assessed:
            _record_assessment(writer, item, metadata, triage_class[item.card.card_id])
    _record_unexecuted_trials(writer, cards, decisions, {item.key for item in assessed})

    # Refinement: only an eligible (Stage 3 ADVANCE) parent; a rejected card is terminal.
    parent = _refinement_parent(assessed)
    if parent is not None:
        child = cli.refine(parent.card, market, factsheet)
        child_entry = _register(writer, child)
        if child_entry is not None:
            execution = _execute(runner, work, source, [child], is_bars, run_seed)
            leakage += execution.leakage
            writer.exposure(
                "IS_EXECUTION",
                _key(child),
                {"card": _key(child), "window": _window(_DISCOVERY_END, _IS_END)},
            )
            [refined] = _assess(
                writer, judge, [child_entry], execution, market, factsheet, run_seed
            )
            _record_assessment(writer, refined, metadata, "REFINEMENT")
            assessed.append(refined)

    forward = market.forward(_DISCOVERY_END, _IS_END - 1)
    diagnostic = _f01_diagnostic(
        [item for item in assessed if item.card.version == 1], forward, factsheet, run_seed
    )
    writer.event(
        "REPLAY_SELECTION_DIAGNOSTIC",
        writer.cycle_id,
        {"classification": classification, **diagnostic},
    )

    eligible = sorted(item.key for item in assessed if item.eligible)
    winner = _winner(assessed)
    discovered = false_discovery = False
    holdout_payload = None
    if winner is None:
        writer.event("REPLAY_NO_FREEZE", writer.cycle_id, {"eligible": eligible})
    else:
        writer.event(
            "REPLAY_FREEZE",
            winner.key,
            {
                "card": winner.key,
                "eligible": eligible,
                "is_net_t": _finite(winner.net_t),
                "selection_rule": _SELECTION_RULE,
            },
        )
        held = _holdout(writer, runner, work, source, bars, market, winner, factsheet, run_seed)
        leakage += held.leakage
        holdout_payload = held.payload
        discovered = held.status == "HOLDOUT_CONFIRMED"
        false_discovery = _false_discovery(discovered, dgp_mode, _spec(winner.card).family)

    run_status, failures = classify_run(
        {item.key: item.verdicts for item in assessed}, holdout_payload
    )

    writer.ledger.insert_record(
        "cycle_plans",
        {
            "cycle_id": writer.cycle_id,
            "campaign_id": writer.campaign_id,
            "mandate_id": writer.mandate.mandate_id,
            "k_slots": len(cards),
            "status": "COMPLETED",
            "payload_json": {
                "classification": classification,
                "run_status": run_status,
                "operational_failures": _failure_payload(failures),
                "eda_status": eda_status,
                "eda_queries": len(queries),
                "candidates": len(cards),
                "registered": len(assessed),
                "refinements": sum(item.card.version > 1 for item in assessed),
                "leakage_detected": leakage,
                "discovery": discovered,
                "false_discovery": false_discovery,
            },
        },
        idempotency_key=writer.cycle_id,
    )
    problems = verify_replay_ledger(writer.ledger, writer.campaign_id)
    return RunOutcome(run_status, failures, discovered, false_discovery, leakage, tuple(problems))


# --------------------------------------------------------------------------------------
# ledger completeness: every record reconciled in both directions
# --------------------------------------------------------------------------------------


def _json(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


def verify_replay_ledger(ledger: AppendOnlyLedger, campaign_id: str) -> list[str]:
    """List every way a completed replay run's ledger is incomplete or inconsistent.

    Each expected record is checked from both sides: every fixed panel, EDA request, triaged
    and refined card version must have its lock, exposure, runs, verdicts, lifecycle and trial,
    and every such record must name an existing card, run or query. The refinement calls, the
    UD-01 eligibility of refined parents, the eligible set, the freeze and the hold-out are
    reconciled with each other. An empty list means the ledger is complete.
    """
    problems: list[str] = []

    def rows(table: str) -> list[dict[str, Any]]:
        return ledger.query_events(
            table=table, filters={"campaign_id": campaign_id}, limit=_QUERY_LIMIT
        )

    events: dict[str, list[dict[str, Any]]] = {}
    for row in rows("events"):
        events.setdefault(str(row["event_type"]), []).append(_json(row["payload_json"]))

    plans = rows("cycle_plans")
    cycle_id = ""
    if len(plans) != 1 or plans[0]["status"] != "COMPLETED":
        problems.append("[X01] cycle_plans: exactly one COMPLETED plan is required")
        plan: dict[str, Any] = {}
    else:
        plan = _json(plans[0]["payload_json"])
        cycle_id = str(plans[0]["cycle_id"])
    for kind in ("REPLAY_RUN_STARTED", "REPLAY_SELECTION_DIAGNOSTIC", "TRIAGE_BATCH"):
        if len(events.get(kind, [])) != 1:
            problems.append(f"[X02] events: exactly one {kind} is required")

    exposures: dict[str, list[str]] = {}
    for exposure in ledger.query_events(table="exposures", limit=_QUERY_LIMIT):
        if _json(exposure["evidence_scope_json"]).get("campaign_id") == campaign_id:
            key = _json(exposure["payload_json"])["key"]
            exposures.setdefault(str(exposure["source"]), []).append(str(key))

    def exposed(source: str, keys: set[str], what: str) -> None:
        recorded = exposures.get(source, [])
        for key in sorted(keys - set(recorded)):
            problems.append(f"[X03] exposures: {what} {key} has no {source} exposure")
        for key in sorted(set(recorded) - keys):
            problems.append(f"[X04] exposures: {source} exposure {key} names no {what}")
        for key in sorted({k for k in recorded if recorded.count(k) > 1}):
            problems.append(f"[X05] exposures: {what} {key} has more than one {source} exposure")

    # Fixed monitoring panels.
    observations = rows("observations")
    observed = {str(row["observation_id"]) for row in observations}
    if plan:
        expected = {f"{cycle_id}:{panel}" for panel in _PANELS}
        for missing in sorted(expected - observed):
            problems.append(f"[X06] observations: fixed panel {missing} is missing")
        for extra in sorted(observed - expected):
            problems.append(f"[X07] observations: {extra} is not a fixed panel")
    exposed("FIXED_MONITORING", observed, "observation")

    # Bounded EDA.
    invocations: dict[str, list[dict[str, Any]]] = {}
    for call in events.get("MOCK_CLI_INVOCATION", []):
        invocations.setdefault(str(call["skill"]), []).append(call)
    requests = {str(row["eda_request_id"]) for row in rows("eda_requests")}
    # eda_queries carry no campaign column; each run has a ledger of its own.
    queries = {
        str(q["eda_query_id"]): str(q["eda_request_id"])
        for q in ledger.query_events(table="eda_queries", limit=_QUERY_LIMIT)
    }
    if not requests:
        problems.append("[X08] eda_requests: the bounded EDA sub-loop left no request")
    for request in sorted(requests):
        if list(queries.values()).count(request) != 1:
            problems.append(f"[X09] eda_queries: request {request} needs exactly one query")
    for query, request in sorted(queries.items()):
        if request not in requests:
            problems.append(f"[X10] eda_queries: query {query} names no request")
    exposed("EXPLORATORY_EDA", set(queries), "EDA query")
    trials = {str(row["trial_id"]): row for row in rows("trials")}
    for query in sorted(queries):
        if query not in trials:
            problems.append(f"[X11] trials: EDA query {query} has no trial")
    for skill in ("eda_plan", "eda_interpret"):
        if len(invocations.get(skill, [])) != len(requests):
            problems.append(f"[X12] events: mock CLI skill {skill} calls differ from EDA requests")
    if plan and plan.get("eda_queries") != len(requests):
        problems.append("[X13] cycle_plans: eda_queries differs from the recorded EDA requests")

    # Card generation, triage and registration.
    for skill in ("hypothesis_card", "implement_and_debug"):
        if len(invocations.get(skill, [])) != 1:
            problems.append(f"[X14] events: mock CLI skill {skill} must be invoked exactly once")
    batch = events.get("TRIAGE_BATCH", [{}])[0].get("decisions", [])
    batch_keys = {f"{d['card_id']}:v{d['card_version']}" for d in batch}
    triaged = {
        f"{d['card_id']}:v{d['card_version']}"
        for d in batch
        if d["next_lifecycle_state"] == OwnLifecycleState.TRIAGED.value
    }
    limited = {str(e["card"]) for e in events.get("REFINEMENT_LIMIT", [])}
    cards = {f"{row['card_id']}:v{row['version']}": row for row in rows("cards")}
    first = {key for key, row in cards.items() if int(row["version"]) == 1}
    refined = {key for key, row in cards.items() if int(row["version"]) > 1}
    if not cards:
        problems.append("[X15] cards: no card was registered")
    for key in sorted((triaged - limited) - first):
        problems.append(f"[X16] cards: triaged card {key} was not registered")
    for key in sorted(first - triaged):
        problems.append(f"[X17] cards: card {key} was registered without passing triage")
    if plan and plan.get("candidates") != len(batch):
        problems.append("[X18] cycle_plans: candidates differs from the triage batch")
    if plan and plan.get("registered") != len(cards):
        problems.append("[X19] cycle_plans: registered differs from the card versions")
    if plan and plan.get("refinements") != len(refined):
        problems.append("[X20] cycle_plans: refinements differs from the refined card versions")

    started = (events.get("REPLAY_RUN_STARTED") or [{}])[0]
    if started.get("holdout_t_min") != HOLDOUT_T_MIN:
        problems.append("[L29] REPLAY_RUN_STARTED must pre-register the 2.0 hold-out threshold")
    if started.get("selection_rule") != _SELECTION_RULE or started.get("dgp_mode") not in (
        "null",
        "positive",
    ):
        problems.append("[X23] REPLAY_RUN_STARTED has an invalid selection rule or DGP mode")

    locks: dict[str, list[str]] = {}
    for lock in events.get("SPEC_LOCKED", []):
        lock_key = f"{lock['card_id']}:v{lock['version']}"
        locks.setdefault(lock_key, []).append(lock["spec_hash"])
    parent_links: dict[str, list[str]] = {}
    for key, card in sorted(cards.items()):
        locked = locks.get(key, [])
        if len(locked) > 1:
            problems.append(f"[L02] events: card {key} has more than one SPEC_LOCKED event")
        elif locked != [card["spec_hash"]]:
            problems.append(f"[L02] events: card {key} has no matching SPEC_LOCKED event")
        parents = _json(card["payload_json"])["card"].get("parents")
        if parents != _json(card["parents_json"]):
            problems.append(f"[L03] cards: {key} has inconsistent stored parents")
        if card["version"] == 1:
            if parents != []:
                problems.append(f"[L03] cards: first version {key} must have no parents")
        elif not isinstance(parents, list) or len(parents) != 1 or parents[0] not in cards:
            problems.append(f"[L03] cards: {key} must name one existing parent")
        else:
            parent = cards[parents[0]]
            if (card["card_id"], card["root_id"], card["version"]) != (
                parent["card_id"],
                parent["root_id"],
                parent["version"] + 1,
            ):
                problems.append(f"[L04] cards: {key} does not follow its parent's lineage")
        if isinstance(parents, list):
            parent_links[key] = parents
    for key in sorted(set(locks) - set(cards)):
        problems.append(f"[X24] events: SPEC_LOCKED {key} names no card")
    exposed("IS_EXECUTION", set(cards), "card")

    lifecycle: dict[str, list[tuple[OwnLifecycleState, dict[str, Any]]]] = {}
    for state in OwnLifecycleState:
        for event in events.get(state.value, []):
            lifecycle.setdefault(str(event["card"]), []).append((state, event))

    runs: dict[str, list[dict[str, Any]]] = {}
    run_ids: set[str] = set()
    for run in rows("runs"):
        run_key = f"{run['card_id']}:v{run['card_version']}"
        runs.setdefault(run_key, []).append(run)
        run_ids.add(run["run_id"])
    verdicts: dict[str, list[dict[str, Any]]] = {}
    for verdict in rows("verdicts"):
        verdicts.setdefault(verdict["run_id"], []).append(verdict)

    freezes = events.get("REPLAY_FREEZE", [])
    frozen = {str(f.get("card")) for f in freezes}
    for key in sorted((runs.keys() | frozen) - cards.keys()):
        problems.append(f"[L01] runs: run of {key} names no card (including freeze references)")
    for run_id in sorted(verdicts.keys() - run_ids):
        problems.append(f"[X25] verdicts: verdict of {run_id} names no run")
    for key in sorted(lifecycle.keys() - cards.keys()):
        problems.append(f"[X26] events: lifecycle event of {key} names no card")

    sequences: dict[str, list[VerdictRecord]] = {}
    for key, card in sorted(cards.items()):
        own = sorted(runs.get(key, []), key=lambda r: r["stage"])
        stages = [run["stage"] for run in own]
        if not stages or stages != list(range(len(stages))) or len(stages) > 4:
            problems.append(f"[L05] runs: card {key} needs runs in stage order from Stage 0")
        records: list[VerdictRecord] = []
        for index, run in enumerate(own):
            run_id = run["run_id"]
            if run["root_id"] != card["root_id"]:
                problems.append(f"[L06] runs: run {run_id} has the wrong root")
            if run["spec_hash"] != card["spec_hash"]:
                problems.append(f"[X27] runs: run {run_id} does not use the locked spec")
            matched = verdicts.get(run_id, [])
            if len(matched) != 1:
                problems.append(f"[L08] verdicts: run {run_id} has no verdict or has more than one")
                continue
            record = _reconcile_verdict(run, matched[0], problems)
            if record is None:
                continue
            records.append(record)
            # Check that a verdict has exactly the successor dictated by its stage and decision.
            continues = run["stage"] < 3 and record.decision is VerdictDecision.ADVANCE
            if continues != (index < len(own) - 1) or (
                index < len(own) - 1 and record.execution_status is not ExecutionStatus.VALID
            ):
                problems.append(f"[L07] runs: {run_id} violates stop at first non-ADVANCE")
            if index == len(own) - 1:
                _reconcile_lifecycle(
                    key, lifecycle.get(key, []), record, run["stage"], cycle_id, problems
                )
        sequences[key] = records

        trial = trials.get(key)
        if trial is None or trial["run_id"] != (own[-1]["run_id"] if own else None):
            problems.append(f"[L16] trials: card {key} has no trial linked to its terminal run")
        if trial is not None:
            if (trial["card_id"], trial["card_version"], trial["root_id"]) != (
                card["card_id"],
                card["version"],
                card["root_id"],
            ):
                problems.append(f"[L15] trials: trial {key} does not match the card identity")
            if own and len(records) == len(own):
                valid = int(all(v.execution_status is ExecutionStatus.VALID for v in records))
                if (trial["N_unique"], trial["N_hypothesis"]) != (valid, valid):
                    problems.append(f"[L17] trials: trial {key} has invalid counts")

    for key in sorted(batch_keys - cards.keys()):
        trial = trials.get(key)
        if trial is None or trial["run_id"] is not None:
            problems.append(
                f"[X28] trials: unexecuted batch card {key} needs a trial without a run"
            )
    for trial_id, trial in sorted(trials.items()):
        if trial_id in queries:
            continue
        if trial_id not in batch_keys and trial_id not in cards:
            problems.append(f"[L15] trials: trial {trial_id} names no batch card or card version")
        if trial["run_id"] is not None and trial["run_id"] not in run_ids:
            problems.append(f"[X29] trials: trial {trial_id} names a missing run")

    eligible = {
        key
        for key, records in sequences.items()
        if _eligible(records)
        and [state for state, _ in lifecycle.get(key, [])] == [OwnLifecycleState.FREEZE_PENDING]
    }

    def selection_key(key: str) -> tuple[float, str, int]:
        return (
            -_score(_ledger_net_t(sequences[key][-1])),
            cards[key]["card_id"],
            cards[key]["version"],
        )

    best_parent = min(first & eligible, key=selection_key, default=None)
    calls = invocations.get("refine_card", [])
    called: set[str] = set()
    if len(calls) > 1:
        problems.append(
            "[L19] events: refine_card returned the same card version twice or ran more than once"
        )
    for call in calls:
        output = _json(call["output"])["card"]
        child_key = f"{output['card_id']}:v{output['version']}"
        called.add(child_key)
        inputs = call.get("inputs", {})
        parent_key = inputs.get("parent")
        if child_key not in refined and child_key not in limited:
            problems.append(
                f"[X30] cards: refine_card output {child_key} was neither registered nor capped"
            )
        if output.get("parents") != [parent_key] or (
            child_key in cards and parent_links.get(child_key) != [parent_key]
        ):
            problems.append(f"[L18] events: {child_key} must name the input parent exactly once")
        if parent_key is None or parent_key != best_parent:
            problems.append(
                f"[L19] UD-01: {parent_key!r} is not the exact eligible refinement parent"
            )
        if parent_key in cards:
            parent = cards[parent_key]
            if (output["card_id"], output.get("root_id"), output["version"]) != (
                parent["card_id"],
                parent["root_id"],
                parent["version"] + 1,
            ):
                problems.append(f"[L04] events: refine_card output {child_key} has invalid lineage")
    for key in sorted((refined | (limited - batch_keys)) - called):
        problems.append(f"[X31] events: refined card {key} has no refine_card invocation")

    no_freeze = events.get("REPLAY_NO_FREEZE", [])
    if len(freezes) + len(no_freeze) != 1:
        problems.append("[X32] events: exactly one REPLAY_FREEZE or REPLAY_NO_FREEZE is required")
    for decision in [*freezes, *no_freeze]:
        if set(decision.get("eligible", [])) != eligible:
            problems.append("[X33] events: the freeze decision's eligible set differs from Stage 3")
    if no_freeze and eligible:
        problems.append("[X34] events: REPLAY_NO_FREEZE recorded although a card is eligible")
    winner = min(eligible, key=selection_key, default=None)
    for freeze in freezes:
        key = freeze.get("card")
        if key not in eligible:
            problems.append(f"[X35] events: frozen card {key} did not end Stage 3 ADVANCE")
        if key is None or key != winner:
            problems.append(f"[L20] events: frozen card {key} is not the selection-rule winner")
        if key in eligible and (
            "is_net_t" not in freeze
            or freeze["is_net_t"] != sequences[key][-1].uncertainty.get("is_net_t")
        ):
            problems.append(f"[L21] events: frozen card {key} has a different IS net t-statistic")
        if freeze.get("selection_rule") != started.get("selection_rule"):
            problems.append("[X36] events: freeze selection rule differs from REPLAY_RUN_STARTED")

    holdouts = events.get("HOLDOUT_EVALUATED", [])
    exposed("HOLDOUT_EVALUATION", frozen, "frozen card")
    if Counter(str(h.get("card")) for h in holdouts) != Counter(frozen):
        problems.append(
            "[L25] events: every frozen card needs exactly one hold-out result, and only it"
        )
    discoveries: list[str] = []
    invalid_holdouts: list[dict[str, Any]] = []
    for payload in holdouts:
        if payload.get("window") != started.get("windows", {}).get("holdout"):
            problems.append("[L28] events: hold-out window differs from REPLAY_RUN_STARTED")
        status = _reconcile_holdout(payload, problems)
        if status == "HOLDOUT_CONFIRMED":
            discoveries.append(str(payload.get("card")))
        if status == "INVALID":
            invalid_holdouts.append(payload)

    if plans and plan:
        stage_status, stage_failures = classify_run(sequences, None)
        failures = _failure_payload(stage_failures)
        for payload in invalid_holdouts:
            _, holdout_failures = classify_run({}, payload)
            failures.extend(_failure_payload(holdout_failures))
        failures.sort(key=lambda f: (f["card"], 4 if f["stage"] == "HOLDOUT" else f["stage"]))
        run_status = "OPERATIONAL_FAILURE" if invalid_holdouts else stage_status
        if (
            json.dumps(plan.get("operational_failures"), sort_keys=True)
            != json.dumps(failures, sort_keys=True)
            or plan.get("run_status") != run_status
        ):
            problems.append(
                "[L27] cycle_plans: run_status and operational failures differ from records"
            )
        leakage = sum("LOOKAHEAD_LEAKAGE" in f["failure_tags"] for f in failures)
        if plan.get("leakage_detected") != leakage:
            problems.append("[X39] cycle_plans: leakage_detected differs from recorded failures")
        discovered = bool(discoveries)
        false_discovery = any(
            _false_discovery(
                True,
                started.get("dgp_mode", ""),
                _json(cards[key]["payload_json"])["card"]["map_cell"]["mechanism_family"],
            )
            for key in discoveries
            if key in cards
        )
        if (
            plan.get("discovery") is not discovered
            or plan.get("false_discovery") is not false_discovery
        ):
            problems.append(
                "[L26] cycle_plans: discovery flags disagree with audited hold-out and DGP truth"
            )
    return problems


def _ledger_net_t(record: VerdictRecord) -> float | None:
    value = record.uncertainty.get("is_net_t")
    return value if type(value) is float and math.isfinite(value) else None


def _reconcile_verdict(
    run: Mapping[str, Any],
    row: Mapping[str, Any],
    problems: list[str],
) -> VerdictRecord | None:
    run_id = run["run_id"]
    payload = _json(row["payload_json"])
    scope = payload.get("evidence_scope") or {}
    if (
        row["stage"] != run["stage"]
        or "decision" not in payload
        or row["decision"] != payload["decision"]
    ):
        problems.append(f"[L09] verdicts: stage or decision differs for {run_id}")
    fields = ("card_id", "card_version", "root_id", "campaign_id", "stage")
    if any(
        type(scope.get(field)) is not type(run[field]) or scope.get(field) != run[field]
        for field in fields
    ) or any(row[field] != run[field] for field in fields[:-1]):
        problems.append(f"[L10] verdicts: card, campaign or stage scope differs for {run_id}")
    if not row["execution_status"] == payload.get("execution_status") == run["execution_status"]:
        problems.append(f"[L11] verdicts: execution_status differs for {run_id}")
    if payload.get("verdict_id") != row["verdict_id"] or payload.get("run_id") != run_id:
        problems.append(f"[L12] verdicts: verdict_id or run_id differs for {run_id}")
    if payload.get("failure_tags") != _json(row["failure_tags_json"]):
        problems.append(f"[X37] verdicts: failure tags differ for {run_id}")
    try:
        record = VerdictRecord.model_validate(payload)
    except ValueError:
        problems.append(f"[X38] verdicts: {run_id} payload is not a VerdictRecord")
        return None
    if "is_net_t" in record.uncertainty and (
        record.uncertainty["is_net_t"] is not None and _ledger_net_t(record) is None
    ):
        problems.append(f"[L21] verdicts: {run_id} has an invalid IS net t-statistic")
    return record


def _reconcile_lifecycle(
    key: str,
    lifecycle: Sequence[tuple[OwnLifecycleState, dict[str, Any]]],
    verdict: VerdictRecord,
    stage: int,
    cycle_id: str,
    problems: list[str],
) -> None:
    try:
        expected = lifecycle_after_verdict(verdict, stage=stage)
    except ValueError:
        problems.append(f"[L14] events: card {key} has no valid terminal lifecycle")
        return
    if expected is OwnLifecycleState.IS_EVALUATED:
        expected = OwnLifecycleState.FREEZE_PENDING
    if [state for state, _ in lifecycle] != [expected]:
        problems.append(f"[L14] events: card {key} needs one {expected.value} lifecycle event")
    for _, event in lifecycle:
        if event.get("verdict_id") != verdict.verdict_id or event.get("cycle_id") != cycle_id:
            problems.append(
                f"[L13] events: card {key} lifecycle has the wrong terminal verdict or cycle"
            )


def _reconcile_holdout(
    payload: Mapping[str, Any],
    problems: list[str],
) -> _HoldoutStatus | None:
    status = payload.get("status")
    if not {"card", "window", "status"} <= payload.keys() or status not in (
        "HOLDOUT_CONFIRMED",
        "HOLDOUT_NOT_CONFIRMED",
        "INVALID",
    ):
        problems.append("[L22] events: hold-out requires card, window and a recognized status")
        return None
    if status == "INVALID":
        if not all(
            isinstance(payload.get(k), str) and payload[k] for k in ("failure", "failure_tag")
        ):
            problems.append("[L22] events: invalid hold-out requires failure and failure_tag")
            return None
        if payload.get("leakage_audit") == "PASSED":
            problems.append("[L24] events: invalid hold-out cannot carry a passed audit")
        return decide_holdout(None, leakage_audit="FAILED")
    if not {"net_t", "leakage_audit"} <= payload.keys():
        problems.append("[L22] events: hold-out requires net_t and leakage_audit")
        return None
    net_t = payload["net_t"]
    if net_t is not None and (not isinstance(net_t, float) or not math.isfinite(net_t)):
        problems.append("[L22] events: hold-out net_t must be a finite float or null")
        return None
    if payload["leakage_audit"] != "PASSED":
        problems.append("[L24] events: a scored hold-out requires a passed leakage audit")
        return None
    expected = decide_holdout(net_t, leakage_audit="PASSED")
    if status != expected:
        problems.append("[L23] events: hold-out status disagrees with the pre-registered threshold")
    return expected


# --------------------------------------------------------------------------------------
# public entry point
# --------------------------------------------------------------------------------------


def ledger_path(root: Path, run_index: int) -> Path:
    """Ledger of run ``run_index`` (1-based) under a replay's ``tmp_root``."""
    return root / f"run_{run_index:02d}" / LEDGER_FILENAME


def _run_seed(seed: int, run_index: int) -> int:
    return int(np.random.SeedSequence([seed, run_index]).generate_state(1, dtype=np.uint32)[0])


def _panel(dgp_mode: Literal["null", "positive"], run_seed: int) -> pl.DataFrame:
    if dgp_mode == "null":
        return generate_null_garch_factor_panel(n_symbols=_N_SYMBOLS, n_bars=_N_BARS, seed=run_seed)
    panel = generate_positive_fixtures(seed=run_seed)["weak_linear_alpha"]
    return panel.select(*_BAR_COLUMNS, "return")


def run_full_pipeline_replay(
    *,
    n_runs: int = 2,
    dgp_mode: Literal["null", "positive"] = "null",
    seed: int = 42,
    tmp_root: Path,
) -> ReplayReport:
    """T06 강제:
    - n_runs <= 2 -> classification='PIPELINE_SMOKE_TEST', estimated_fdr=None (절대 오발견률 숫자 미생성!)
    - n_runs >= 20 -> REPEATED_FALSE_DISCOVERY_EXPERIMENT.

    Every argument is validated before anything is written. Runs 3-19 are refused: they are
    more than a smoke test but too few to say anything about false discoveries. A repeated
    experiment reports an estimate only over at least 20 evaluable runs; a run with any
    INVALID execution (in sample or on the hold-out) is an operational failure.
    """
    classification = _classification(n_runs)
    if dgp_mode not in ("null", "positive"):
        raise ReplayConfigurationError(f"dgp_mode must be 'null' or 'positive', got {dgp_mode!r}")
    if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
        raise ReplayConfigurationError(f"seed must be a non-negative int, got {seed!r}")
    root = _validated_root(tmp_root)
    policy = _load_policy()
    factsheet: dict[str, Any] = yaml.safe_load(
        (_ROOT / policy.cost.factsheet).read_text(encoding="utf-8")
    )

    runner = DockerTierARunner()
    runner.build_image_if_needed(_SANDBOX_DIR)
    work = root / "work"
    work.mkdir()
    outcomes: list[RunOutcome] = []
    for run_index in range(1, n_runs + 1):
        run_seed = _run_seed(seed, run_index - 1)
        path = ledger_path(root, run_index)
        path.parent.mkdir()
        ledger = AppendOnlyLedger(path, ZoneId.ZONE_A)
        ledger.initialize()
        cycle_id = f"{policy.mandate.campaign_id}:S{seed}_{dgp_mode.upper()}_R{run_index:02d}"
        outcomes.append(
            _run_once(
                _RunWriter(ledger, policy.mandate, cycle_id),
                policy,
                runner,
                work,
                _panel(dgp_mode, run_seed),
                dgp_mode=dgp_mode,
                run_seed=run_seed,
                classification=classification,
                factsheet=factsheet,
            )
        )

    return aggregate_replay(outcomes, dgp_mode=dgp_mode)
