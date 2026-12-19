"""Full-pipeline synthetic replay (09 §3.5b, E1 T06).

One replay run walks the whole Zone A procedure on synthetic data: fixed observation, a
bounded EDA sub-loop, Card generation, triage, registration, Docker Tier A implementation,
leakage audit, Stage 0-3 tests, one in-sample refinement, the pre-registered selection rule,
freezing and a synthetic hold-out. A deterministic mock CLI stands in for the research
models, and every step is written to a fresh, zone-local append-only ledger under
``tmp_root``.

The replay does not drive ``research.cycle.controller.CycleController`` itself: that
controller only accepts a mandate pre-registered under ``policies/`` and reads bars through
the crypto data bridge, whose windows are pinned to the Campaign 1 calendar (2020-01-01
onward). Synthetic data must carry no real date (09 §3.5b), so the replay applies the same
steps, building blocks and ledger tables (Cross-EDA operations, Docker Tier A, the leakage
audit, the pessimistic Stage 3 cost model, same-spec placebo, append-only Zone A ledger)
on a bar-index clock instead.

T06 interpretation: one or two runs are a ``PIPELINE_SMOKE_TEST`` that checks the procedure
(no leakage, selection rule applied, complete records). They never produce a false
discovery number. Only ``REPEATED_FALSE_DISCOVERY_EXPERIMENT`` (20 runs or more) reports one,
and even that is a property of this synthetic DGP, not of any real market.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Final, Literal

import numpy as np
import polars as pl
import yaml
from numpy.typing import NDArray

from core.contracts import (
    EvidenceStatus,
    ExecutionStatus,
    SiloId,
    VerdictDecision,
    ZoneId,
    canonical_json_hash,
)
from core.schemas import LedgerEvent, VerdictRecord
from evaluation.sandbox.docker_runner import DockerTierARunner
from evaluation.statistics.cost_models import compute_pessimistic_cost_and_c_star
from evaluation.statistics.same_spec_placebo import run_same_spec_placebo
from evaluation.synthetic.dgp import (
    BAR_MS,
    POSITIVE_FIXTURE_TRUTH,
    generate_null_garch_factor_panel,
    generate_positive_fixtures,
)
from registry.ledger import AppendOnlyLedger
from research.observation.cross_eda import compare_relationship, scan_response

__all__ = [
    "CAVEAT_NOTICE",
    "LEDGER_FILENAME",
    "REPEATED_MIN_RUNS",
    "SMOKE_MAX_RUNS",
    "ReplayReport",
    "run_full_pipeline_replay",
    "verify_replay_ledger",
]

CAVEAT_NOTICE: Final = (
    "Synthetic replay/fixture pass does NOT prove live market profitability or actual FDR"
)
SMOKE_MAX_RUNS: Final = 2
REPEATED_MIN_RUNS: Final = 20
LEDGER_FILENAME: Final = "zone_a_synthetic_replay.sqlite"
_FORBIDDEN_CLAIM: Final = "fdr verified"

_ROOT: Final = Path(__file__).resolve().parents[2]
_EXTERNAL_REPOS: Final = (
    Path.home() / "Desktop" / "crypto_research",
    Path.home() / "Desktop" / "GenomicWQB",
)
_FACTSHEET: Final = _ROOT / "silos" / "crypto" / "factsheet.yaml"
_SANDBOX_DIR: Final = _ROOT / "evaluation" / "sandbox"
_POLICY_VERSION: Final = "T3_03-synthetic-replay-v1"
_ACTOR: Final = "synthetic_replay"

# Reduced campaign budget on the synthetic panel (same rules as Zone A, smaller sizes).
_N_SYMBOLS: Final = 12
_N_BARS: Final = 2_000
_DISCOVERY_END: Final = 400  # bars [0, 400): observation and EDA only
_IS_END: Final = 1_400  # bars [400, 1400): Stage 0-3 and refinement
_EDA_CAP: Final = 3
_EDA_HORIZONS: Final = (1, 8, 16)
_STAGE_T_MIN: Final = 2.0
_HOLDOUT_T_MIN: Final = 2.0
_PLACEBO_DRAWS: Final = 50
_SYNTHETIC_TICK_BP: Final = 1.0  # assumed tick size of every SYNTH instrument, in bp
_AUDIT_CUTS: Final = 3
_AUDIT_TIMEOUT_SEC: Final = 600
_QUERY_LIMIT: Final = 100_000
_GRID: Final = tuple(
    (family, lookback, horizon)
    for family in ("MOMENTUM", "REVERSAL")
    for lookback in (1, 4, 16)
    for horizon in (1, 8)
)
_SELECTION_RULE: Final = (
    "winner = VALID card version with the largest IS net t-statistic (ties: lowest card_id, "
    "version); freeze the winner only if its Stage 3 verdict is ADVANCE; evaluate the frozen "
    "candidate once on the untouched hold-out; HOLDOUT_CONFIRMED needs hold-out net t >= 2"
)
_BAR_COLUMNS: Final = ("ts", "symbol", "open", "high", "low", "close", "volume")
_CLOCK: Final = ("event_ms", "available_ms", "decision_ms", "execution_ms")

# Trusted fixture strategy returned by the mock implement_and_debug skill. It computes every
# registered candidate in one Tier A container: target = direction * sign(k-bar return) / N,
# decided at the first bar of each h-bar block and held to the end of the block.
_STRATEGY_SOURCE = """\
import polars as pl

BAR_MS = 60000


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

_AUDIT_RUN: Final = """\
import json
import runpy
import sys
from dataclasses import asdict
from pathlib import Path

import polars as pl

from evaluation.sandbox.leakage_checks import audit_strategy_leakage

directory = Path(sys.argv[1])
seed = int(sys.argv[2])
cuts = int(sys.argv[3])
bars = pl.read_parquet(directory / "bars.parquet")
params = json.loads((directory / "spec.json").read_text(encoding="utf-8"))["params"]
propose = runpy.run_path(str(directory / "strategy.py"))["propose_orders"]


def audit(subset):
    def signal(frame):
        return propose(frame, {**params, "candidates": subset})

    return asdict(audit_strategy_leakage(signal, bars, n_cuts=cuts, seed=seed))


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
        if CAVEAT_NOTICE not in self.caveat_notice:
            raise ValueError("caveat_notice must state the fixed synthetic-replay caveat")
        if _FORBIDDEN_CLAIM in self.caveat_notice.lower():
            raise ValueError("caveat_notice must not claim a verified FDR")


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


def _utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _window(start_bar: int, end_bar: int) -> dict[str, int]:
    """Synthetic windows are bar-index milliseconds; no calendar date is ever attached."""
    return {"start_ms": start_bar * BAR_MS, "end_ms_exclusive": end_bar * BAR_MS}


# --------------------------------------------------------------------------------------
# signals, P&L and stage tests
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Candidate:
    card_id: str
    version: int
    family: str
    lookback: int
    horizon: int
    signs: tuple[float, ...] | None = None  # per-symbol refinement of version 2

    @property
    def key(self) -> str:
        return f"{self.card_id}:v{self.version}"

    def spec(self, symbols: Sequence[str]) -> dict[str, Any]:
        return {
            "mechanism_family": self.family,
            "lookback_bars": self.lookback,
            "horizon_bars": self.horizon,
            "universe": list(symbols),
            "weighting": "EQUAL_SIGN",
            "symbol_signs": list(self.signs) if self.signs is not None else None,
            "cost_basis": "perp:stress/robust_1",
        }


@dataclass(frozen=True)
class _Market:
    symbols: tuple[str, ...]
    open_: NDArray[np.float64]  # (T, N), rows are absolute bars
    close: NDArray[np.float64]

    def forward(self, start: int, end: int) -> NDArray[np.float64]:
        """Return earned by a position decided at bar t: bar t+1 open to close (t in window)."""
        realized = self.close[start + 1 : end + 1] / self.open_[start + 1 : end + 1] - 1.0
        return np.asarray(realized, dtype=np.float64)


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

    Returns a reason for every candidate whose rows violate the contract.
    """
    required = {"ts", "symbol", "candidate_id", "target", *_CLOCK}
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
        offsets = rows.select(
            (pl.col("event_ms") != pl.col("ts")).any(),
            (pl.col("available_ms") != pl.col("ts") + BAR_MS - 1).any(),
            (pl.col("decision_ms") != pl.col("ts") + BAR_MS - 1).any(),
            (pl.col("execution_ms") != pl.col("ts") + BAR_MS).any(),
        ).row(0)
        if any(offsets):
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
    cost: dict[str, Any]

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
    return _Performance(
        gross,
        net,
        {
            "scenario": cost.method,
            "pessimistic_cost_ratio": total_cost,
            "turnover_notional_ratio": total_turnover,
            "feasible_under_pessimistic": cost.feasible_under_pessimistic,
        },
    )


@dataclass(frozen=True)
class _StageVerdict:
    stage: int
    execution: ExecutionStatus
    evidence: EvidenceStatus | None
    decision: VerdictDecision | None
    tags: tuple[str, ...]
    metrics: dict[str, Any]


def _stage_verdicts(perf: _Performance) -> list[_StageVerdict]:
    """Stage 0-3 under the replay policy; stop at the first stage that does not ADVANCE."""
    gross_t, net_t = _t_stat(perf.gross), perf.net_t
    half = perf.net.size // 2
    halves = (_t_stat(perf.net[:half]), _t_stat(perf.net[half:]))
    metrics = {
        "gross_t": _finite(gross_t),
        "net_t": _finite(net_t),
        "half_net_t": [_finite(value) for value in halves],
        "cost": perf.cost,
    }
    advance = (ExecutionStatus.VALID, EvidenceStatus.SUPPORTED_IN_SCOPE, VerdictDecision.ADVANCE)
    checks: list[tuple[bool, str]] = [
        (True, ""),
        (gross_t is not None and gross_t >= _STAGE_T_MIN, "INSUFFICIENT_EVIDENCE"),
        (
            perf.cost["feasible_under_pessimistic"] is True
            and net_t is not None
            and net_t >= _STAGE_T_MIN,
            "ECONOMIC_THRESHOLD_NOT_MET",
        ),
        (all(value is not None and value > 0 for value in halves), "INSUFFICIENT_EVIDENCE"),
    ]
    out: list[_StageVerdict] = []
    for stage, (passed, tag) in enumerate(checks):
        if passed:
            out.append(_StageVerdict(stage, *advance, (), metrics))
            continue
        out.append(
            _StageVerdict(
                stage,
                ExecutionStatus.VALID,
                EvidenceStatus.INCONCLUSIVE,
                VerdictDecision.REJECT,
                (tag,),
                metrics,
            )
        )
        break
    return out


def _invalid_verdict(reason: str, tag: str) -> list[_StageVerdict]:
    return [_StageVerdict(0, ExecutionStatus.INVALID, None, None, (tag,), {"failure": reason})]


# --------------------------------------------------------------------------------------
# mock CLI (deterministic stand-in for the research models, 09 §3.5b / T3_03 §6)
# --------------------------------------------------------------------------------------


class _MockResearchCli:
    """Deterministic skill outputs; every invocation is recorded in the ledger."""

    def __init__(self, writer: _RunWriter) -> None:
        self._writer = writer
        self._calls = 0

    def invoke(self, skill: str, inputs: dict[str, Any], artifact: dict[str, Any]) -> Any:
        self._calls += 1
        job_id = f"{self._writer.campaign_id}:job:{self._calls:03d}:{skill}"
        self._writer.event(
            "MOCK_CLI_INVOCATION",
            job_id,
            {
                "job_id": job_id,
                "skill": skill,
                "provider": "MOCK_CLI",
                "input_sha256": canonical_json_hash(inputs),
                "output_sha256": canonical_json_hash(artifact),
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
            and abs(float(ic)) * math.sqrt(count) >= _STAGE_T_MIN
        )
        action = "PROPOSE_CARD" if strong else "REQUEST_ONE_EDA"
        artifact = {"finding": f"rank_ic={ic}", "next_action": action}
        return str(self.invoke("eda_interpret", {"request": request_id}, artifact)["next_action"])

    def hypothesis_cards(self, cycle_id: str, evidence: list[str]) -> list[_Candidate]:
        candidates = [
            _Candidate(
                "card_"
                + canonical_json_hash({"cycle": cycle_id, "slot": slot, "grid": list(cell)})[:24],
                1,
                cell[0],
                cell[1],
                cell[2],
            )
            for slot, cell in enumerate(_GRID, start=1)
        ]
        cards = [
            {
                "card_id": c.card_id,
                "family": c.family,
                "lookback_bars": c.lookback,
                "horizon_bars": c.horizon,
                "slot": slot,
            }
            for slot, c in enumerate(candidates, start=1)
        ]
        self.invoke(
            "hypothesis_card", {"cycle_id": cycle_id, "evidence": evidence}, {"cards": cards}
        )
        return candidates

    def implement(self, keys: list[str]) -> str:
        artifact = {"python_source": _STRATEGY_SOURCE}
        return str(self.invoke("implement_and_debug", {"specs": keys}, artifact)["python_source"])

    def refine(self, parent: _Candidate, symbol_pnl: list[float]) -> _Candidate:
        signs = tuple(1.0 if value >= 0 else -1.0 for value in symbol_pnl)
        artifact = {"parent": parent.key, "symbol_signs": list(signs)}
        self.invoke("refine_card", {"parent": parent.key, "symbol_pnl": symbol_pnl}, artifact)
        return _Candidate(parent.card_id, 2, parent.family, parent.lookback, parent.horizon, signs)


# --------------------------------------------------------------------------------------
# ledger writer
# --------------------------------------------------------------------------------------


@dataclass
class _RunWriter:
    ledger: AppendOnlyLedger
    campaign_id: str

    @property
    def cycle_id(self) -> str:
        return f"{self.campaign_id}:1"

    def event(self, kind: str, key: str, payload: dict[str, Any]) -> None:
        event_id = f"replay:{self.campaign_id}:{kind}:{key}"
        self.ledger.append_event(
            LedgerEvent(
                event_id=event_id,
                event_type=kind,
                timestamp=_utc_now(),
                actor=_ACTOR,
                node_id="local",
                campaign_id=self.campaign_id,
                silo=SiloId.CR,
                spec_hash=canonical_json_hash(payload),
                policy_version=_POLICY_VERSION,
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


@dataclass
class _RunOutcome:
    leakage_detected: int
    discovery: bool
    false_discovery: bool
    problems: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------------------
# replay steps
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
    panels = {
        "FP01_NEXT_BAR_RETURN": scan_response(frame, target_col="return", horizon_bars=1),
        "FP02_VOLATILITY_PERSISTENCE": scan_response(
            frame, target_col="volatility", horizon_bars=1
        ),
        "FP03_COMMON_FACTOR": {"pair": [first, second], "correlation": pair["correlations"][0]},
    }
    refs = []
    for panel_id, measured in panels.items():
        observation_id = f"{writer.cycle_id}:{panel_id}"
        writer.ledger.insert_record(
            "observations",
            {
                "observation_id": observation_id,
                "query_id": observation_id,
                "campaign_id": writer.campaign_id,
                "cycle_id": writer.cycle_id,
                "silo": SiloId.CR.value,
                "window_json": _window(0, _DISCOVERY_END),
                "payload_json": {"panel_id": panel_id, "measured": measured},
            },
            idempotency_key=observation_id,
        )
        writer.exposure("FIXED_MONITORING", observation_id, {"window": _window(0, _DISCOVERY_END)})
        refs.append(observation_id)
    return refs


def _explore(
    writer: _RunWriter, cli: _MockResearchCli, discovery: pl.DataFrame, refs: list[str]
) -> tuple[list[str], str]:
    """Bounded EDA sub-loop (cap 3): scan k-bar returns against the next k bars."""
    queries: list[str] = []
    for attempt in range(_EDA_CAP):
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


def _register(writer: _RunWriter, candidate: _Candidate, symbols: Sequence[str]) -> str:
    spec = candidate.spec(symbols)
    spec_hash = canonical_json_hash(spec)
    root = candidate.card_id
    writer.ledger.insert_record(
        "cards",
        {
            "card_id": candidate.card_id,
            "version": candidate.version,
            "root_id": root,
            "parents_json": [f"{root}:v1"] if candidate.version > 1 else [],
            "campaign_id": writer.campaign_id,
            "cycle_id": writer.cycle_id,
            "slot": "REFINEMENT" if candidate.version > 1 else "SYNTHETIC_GRID",
            "silo": SiloId.CR.value,
            "representation": "TargetPositionPolicy",
            "lifecycle_state": "REGISTERED",
            "triage_class": "READY",
            "spec_hash": spec_hash,
            "is_refinement": int(candidate.version > 1),
            "payload_json": {"spec": spec},
        },
        idempotency_key=candidate.key,
    )
    writer.event("SPEC_LOCKED", candidate.key, {"card": candidate.key, "spec_hash": spec_hash})
    return spec_hash


def _triage(cards: list[_Candidate], symbols: Sequence[str]) -> list[tuple[_Candidate, str]]:
    """Deterministic triage: an exact duplicate spec is never executed twice."""
    seen: set[str] = set()
    out = []
    for card in cards:
        digest = canonical_json_hash(card.spec(symbols))
        out.append((card, "EXACT_DUPLICATE" if digest in seen else "READY"))
        seen.add(digest)
    return out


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


class _SandboxFailure(RuntimeError):
    """The Tier A container did not return signals."""


def _audit(
    work: Path, source: str, params: dict[str, Any], bars: pl.DataFrame, seed: int
) -> dict[str, dict[str, Any]]:
    """Leakage audit of each candidate in an isolated interpreter (trusted fixture source)."""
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


def _record_assessment(
    writer: _RunWriter,
    candidate: _Candidate,
    spec_hash: str,
    verdicts: list[_StageVerdict],
    metadata: dict[str, Any],
) -> None:
    run_id = ""
    for verdict in verdicts:
        run_id = f"run_{candidate.card_id}_v{candidate.version}_s{verdict.stage}"
        writer.ledger.insert_record(
            "runs",
            {
                "run_id": run_id,
                "attempt": 1,
                "card_id": candidate.card_id,
                "card_version": candidate.version,
                "root_id": candidate.card_id,
                "campaign_id": writer.campaign_id,
                "stage": verdict.stage,
                "spec_hash": spec_hash,
                "execution_status": verdict.execution.value,
                "policy_version": _POLICY_VERSION,
                "code_hash": metadata["code_hash"],
                "payload_json": metadata,
            },
            idempotency_key=run_id,
        )
        record = VerdictRecord(
            verdict_id=f"verdict_{run_id}",
            run_id=run_id,
            execution_status=verdict.execution,
            evidence_status=verdict.evidence,
            decision=verdict.decision,
            policy_version=_POLICY_VERSION,
            failure_tags=list(verdict.tags),
        )
        writer.ledger.insert_record(
            "verdicts",
            {
                "verdict_id": record.verdict_id,
                "run_id": run_id,
                "card_id": candidate.card_id,
                "card_version": candidate.version,
                "root_id": candidate.card_id,
                "campaign_id": writer.campaign_id,
                "stage": verdict.stage,
                "execution_status": record.execution_status.value,
                "evidence_status": verdict.evidence.value if verdict.evidence else None,
                "decision": verdict.decision.value if verdict.decision else None,
                "policy_version": _POLICY_VERSION,
                "failure_tags_json": list(verdict.tags),
                "payload_json": {"metrics": verdict.metrics},
            },
            idempotency_key=record.verdict_id,
        )
    writer.ledger.insert_record(
        "trials",
        {
            "trial_id": candidate.key,
            "run_id": run_id,
            "card_id": candidate.card_id,
            "card_version": candidate.version,
            "root_id": candidate.card_id,
            "campaign_id": writer.campaign_id,
            "N_raw": 1,
            "N_unique": 1,
            "N_hypothesis": 1,
            "payload_json": {"cycle_id": writer.cycle_id, "triage_class": "READY"},
        },
        idempotency_key=candidate.key,
    )


@dataclass(frozen=True)
class _Assessed:
    candidate: _Candidate
    verdicts: list[_StageVerdict]
    weights: NDArray[np.float64] | None
    performance: _Performance | None

    @property
    def valid(self) -> bool:
        return self.verdicts[0].execution is ExecutionStatus.VALID

    @property
    def frozen_eligible(self) -> bool:
        last = self.verdicts[-1]
        return last.stage == 3 and last.decision is VerdictDecision.ADVANCE


def _score(net_t: float | None) -> float:
    """Selection score: an undefined t-statistic ranks below every defined one."""
    return net_t if net_t is not None else -math.inf


def _selection_key(item: _Assessed) -> tuple[float, str, int]:
    net_t = item.performance.net_t if item.performance is not None else None
    return (-_score(net_t), item.candidate.card_id, item.candidate.version)


def _selection_null(
    base: list[_Assessed],
    forward: NDArray[np.float64],
    factsheet: dict[str, Any],
    rng: np.random.Generator,
) -> list[float]:
    """Repeat refinement and selection on within-date label permutations of the returns.

    This is the selection-inclusive null of the replay: the same grid, the same in-sample
    sign refinement and the same max-net-t rule, applied where no position can align with
    its own instrument's future returns.
    """
    weights = [item.weights for item in base if item.valid and item.weights is not None]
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


def _run_once(
    writer: _RunWriter,
    runner: DockerTierARunner,
    work: Path,
    panel: pl.DataFrame,
    *,
    dgp_mode: Literal["null", "positive"],
    run_seed: int,
    classification: str,
    factsheet: dict[str, Any],
) -> _RunOutcome:
    market = _market(panel)
    symbols = market.symbols
    bars = panel.select(_BAR_COLUMNS).sort("symbol", "ts")
    index = pl.col("ts") // BAR_MS
    discovery = panel.filter(index < _DISCOVERY_END)
    is_bars = bars.filter(index >= _DISCOVERY_END, index < _IS_END)
    writer.event(
        "REPLAY_RUN_STARTED",
        writer.campaign_id,
        {
            "classification": classification,
            "dgp_mode": dgp_mode,
            "run_seed": run_seed,
            "symbols": list(symbols),
            "windows": {
                "discovery": _window(0, _DISCOVERY_END),
                "is": _window(_DISCOVERY_END, _IS_END),
                "holdout": _window(_IS_END, _N_BARS),
            },
            "selection_rule": _SELECTION_RULE,
            "stage_t_min": _STAGE_T_MIN,
            "holdout_t_min": _HOLDOUT_T_MIN,
        },
    )
    cli = _MockResearchCli(writer)
    refs = _observe(writer, discovery)
    queries, eda_status = _explore(writer, cli, discovery, refs)
    cards = cli.hypothesis_cards(writer.cycle_id, [*refs, *queries])
    ready = [card for card, triage in _triage(cards, symbols) if triage == "READY"]
    hashes = {card.key: _register(writer, card, symbols) for card in ready}
    source = cli.implement([card.key for card in ready])
    code_hash = canonical_json_hash({"python_source": source})
    params = {
        "candidates": [
            {
                "candidate_id": card.key,
                "family": card.family,
                "lookback_bars": card.lookback,
                "horizon_bars": card.horizon,
            }
            for card in ready
        ]
    }
    leakage = 0
    failures: dict[str, tuple[str, str]] = {}
    signals = pl.DataFrame()
    try:
        signals = _sandbox_signals(runner, work, source, params, is_bars)
    except _SandboxFailure as exc:
        failures = {card.key: (str(exc), "IMPL_DEFECT") for card in ready}
    if not failures:
        for key, reason in _signal_problems(signals, is_bars, list(hashes)).items():
            failures[key] = (reason, "IMPL_DEFECT")
        pending = [card.key for card in ready if card.key not in failures]
        try:
            audits = _audit(work, source, params, is_bars, run_seed)
        except subprocess.CalledProcessError as exc:
            reason = f"leakage audit failed: {exc.stderr[-1500:] if exc.stderr else exc}"
            failures.update(dict.fromkeys(pending, (reason, "IMPL_DEFECT")))
        else:
            leakage, found = _leakage_failures(audits, pending)
            failures.update(found)
    for card in ready:
        writer.exposure(
            "IS_EXECUTION", card.key, {"card": card.key, "window": _window(_DISCOVERY_END, _IS_END)}
        )

    forward = market.forward(_DISCOVERY_END, _IS_END - 1)
    assessed: list[_Assessed] = []
    for card in ready:
        if card.key in failures:
            reason, tag = failures[card.key]
            assessed.append(_Assessed(card, _invalid_verdict(reason, tag), None, None))
            continue
        weights = _positions(signals, card.key, symbols, _DISCOVERY_END, _IS_END - 1)
        perf = _performance(weights, forward, factsheet)
        assessed.append(_Assessed(card, _stage_verdicts(perf), weights, perf))
    metadata = {
        "code_hash": code_hash,
        "sandbox_mode": "DOCKER_TIER_A",
        # The audit re-runs the trusted fixture source on truncated and perturbed bars in an
        # isolated host interpreter (python -I, minimal environment); signals come from Tier A.
        "leakage_audit_mode": "ISOLATED_INTERPRETER_TRUSTED_FIXTURE",
        "run_seed": run_seed,
    }
    for item in assessed:
        _record_assessment(
            writer, item.candidate, hashes[item.candidate.key], item.verdicts, metadata
        )

    # Refinement: tune the per-symbol direction of the in-sample leader under the selection
    # metric (one extra version for one root, within the refinement budget).
    valid = [item for item in assessed if item.valid]
    refined: _Assessed | None = None
    if valid:
        leader = min(valid, key=_selection_key)
        assert leader.weights is not None
        symbol_pnl = [float(v) for v in np.sum(leader.weights * forward, axis=0)]
        child = cli.refine(leader.candidate, symbol_pnl)
        child_hash = _register(writer, child, symbols)
        writer.exposure(
            "IS_EXECUTION",
            child.key,
            {"card": child.key, "window": _window(_DISCOVERY_END, _IS_END)},
        )
        signs = np.asarray(child.signs, dtype=np.float64)
        weights = leader.weights * signs
        perf = _performance(weights, forward, factsheet)
        refined = _Assessed(child, _stage_verdicts(perf), weights, perf)
        _record_assessment(writer, child, child_hash, refined.verdicts, metadata)

    candidates = [item for item in [*assessed, refined] if item is not None and item.valid]
    outcome = _RunOutcome(leakage, discovery=False, false_discovery=False)
    diagnostic: dict[str, Any] = {"classification": classification, "winner": None}
    winner = min(candidates, key=_selection_key) if candidates else None
    if winner is not None and winner.weights is not None and winner.performance is not None:
        placebo = run_same_spec_placebo(
            winner.weights,
            forward,
            endogenous_position=False,
            unsynced_multileg=False,
            is_cross_sectional=True,
            draws=_PLACEBO_DRAWS,
            seed=run_seed,
        )
        rng = np.random.default_rng(np.random.SeedSequence([run_seed, 1]))
        null_draws = _selection_null(
            [item for item in assessed if item.valid], forward, factsheet, rng
        )
        selection_p95 = float(np.quantile(null_draws, 0.95))
        winner_t = winner.performance.net_t
        fixed_passed = (
            placebo.real_sharpe is not None
            and placebo.placebo_p95 is not None
            and placebo.real_sharpe > placebo.placebo_p95
        )
        selection_passed = winner_t is not None and winner_t > selection_p95
        diagnostic.update(
            winner=winner.candidate.key,
            winner_family=winner.candidate.family,
            winner_net_t=winner_t,
            fixed_strategy_placebo={
                "status": placebo.status,
                "real_sharpe": placebo.real_sharpe,
                "placebo_p95": placebo.placebo_p95,
                "empirical_p_descriptive": placebo.empirical_p_descriptive,
                "draws": placebo.draws,
                "passed": fixed_passed,
                "note": "same-spec placebo fixes the selected positions and ignores selection",
            },
            selection_inclusive_null={
                "draws": len(null_draws),
                "p95_selected_net_t": selection_p95,
                "passed": selection_passed,
                "note": "grid, refinement and selection repeated on label-permuted returns",
            },
            selection_bias_flagged=bool(fixed_passed and not selection_passed),
            frozen=winner.frozen_eligible,
            promotion="NONE: diagnostics never promote a candidate",
        )
    writer.event("REPLAY_SELECTION_DIAGNOSTIC", writer.campaign_id, diagnostic)

    if winner is not None and winner.frozen_eligible:
        writer.event(
            "FREEZE_PENDING",
            winner.candidate.key,
            {"card": winner.candidate.key, "selection_rule": _SELECTION_RULE},
        )
        outcome = _holdout(writer, runner, work, source, params, bars, market, winner, factsheet)
        outcome.leakage_detected = leakage
        truth = POSITIVE_FIXTURE_TRUTH["weak_linear_alpha"]["mechanism_family"]
        outcome.false_discovery = outcome.discovery and (
            dgp_mode == "null" or winner.candidate.family != truth
        )
    else:
        writer.event("NO_FREEZE", writer.campaign_id, {"reason": "no Stage 3 survivor won"})

    writer.ledger.insert_record(
        "cycle_plans",
        {
            "cycle_id": writer.cycle_id,
            "campaign_id": writer.campaign_id,
            "k_slots": len(cards),
            "status": "COMPLETED",
            "payload_json": {
                "classification": classification,
                "eda_status": eda_status,
                "eda_queries": len(queries),
                "registered": len(ready) + (1 if refined is not None else 0),
                "leakage_detected": leakage,
                "discovery": outcome.discovery,
                "false_discovery": outcome.false_discovery,
            },
        },
        idempotency_key=writer.cycle_id,
    )
    outcome.problems = verify_replay_ledger(writer.ledger, writer.campaign_id)
    return outcome


def _holdout(
    writer: _RunWriter,
    runner: DockerTierARunner,
    work: Path,
    source: str,
    params: dict[str, Any],
    bars: pl.DataFrame,
    market: _Market,
    winner: _Assessed,
    factsheet: dict[str, Any],
) -> _RunOutcome:
    """Evaluate the frozen candidate once on bars the selection never saw."""
    candidate = winner.candidate
    base_key = f"{candidate.card_id}:v1"
    single = {"candidates": [c for c in params["candidates"] if c["candidate_id"] == base_key]}
    history = bars.filter(pl.col("ts") // BAR_MS >= _DISCOVERY_END)
    writer.exposure(
        "HOLDOUT_EVALUATION",
        candidate.key,
        {"card": candidate.key, "window": _window(_IS_END, _N_BARS)},
    )
    payload: dict[str, Any] = {"card": candidate.key, "window": _window(_IS_END, _N_BARS)}
    discovery = False
    try:
        signals = _sandbox_signals(runner, work, source, single, history)
    except _SandboxFailure as exc:
        payload.update(status="INVALID", failure=str(exc))
    else:
        problems = _signal_problems(signals, history, [base_key])
        if problems:
            payload.update(status="INVALID", failure=problems[base_key])
        else:
            weights = _positions(signals, base_key, market.symbols, _IS_END, _N_BARS - 1)
            if candidate.signs is not None:
                weights = weights * np.asarray(candidate.signs, dtype=np.float64)
            perf = _performance(weights, market.forward(_IS_END, _N_BARS - 1), factsheet)
            net_t = perf.net_t
            discovery = net_t is not None and net_t >= _HOLDOUT_T_MIN
            payload.update(
                status="HOLDOUT_CONFIRMED" if discovery else "HOLDOUT_NOT_CONFIRMED",
                net_t=_finite(net_t),
                gross_t=_finite(_t_stat(perf.gross)),
            )
    writer.event("HOLDOUT_EVALUATED", candidate.key, payload)
    return _RunOutcome(0, discovery=discovery, false_discovery=False)


# --------------------------------------------------------------------------------------
# ledger completeness
# --------------------------------------------------------------------------------------


def verify_replay_ledger(ledger: AppendOnlyLedger, campaign_id: str) -> list[str]:
    """List every record a completed replay run must have left, but did not.

    An empty list means the run's ledger is complete: plan, observations, EDA requests with
    queries, exposures and trials; and for every registered card version a lock, an IS
    exposure, a trial and one verdict per run in stage order; plus the selection diagnostic,
    the freeze decision and, after a freeze, the hold-out exposure and result.
    """
    problems: list[str] = []

    def rows(table: str) -> list[dict[str, Any]]:
        return ledger.query_events(
            table=table, filters={"campaign_id": campaign_id}, limit=_QUERY_LIMIT
        )

    def payload(row: dict[str, Any], column: str = "payload_json") -> Any:
        value = row[column]
        return json.loads(value) if isinstance(value, str) else value

    events: dict[str, list[dict[str, Any]]] = {}
    for row in rows("events"):
        events.setdefault(str(row["event_type"]), []).append(row)
    plans = rows("cycle_plans")
    if len(plans) != 1 or plans[0]["status"] != "COMPLETED":
        problems.append("cycle_plans: exactly one COMPLETED plan is required")
    for kind in ("REPLAY_RUN_STARTED", "REPLAY_SELECTION_DIAGNOSTIC"):
        if len(events.get(kind, [])) != 1:
            problems.append(f"events: exactly one {kind} is required")
    observations = rows("observations")
    if not observations:
        problems.append("observations: no fixed monitoring panel was recorded")
    exposures: dict[str, set[str]] = {}
    for exposure in ledger.query_events(table="exposures", limit=_QUERY_LIMIT):
        scope = payload(exposure, "evidence_scope_json")
        if scope.get("campaign_id") == campaign_id:
            exposures.setdefault(str(exposure["source"]), set()).add(payload(exposure)["key"])
    for row in observations:
        if row["observation_id"] not in exposures.get("FIXED_MONITORING", set()):
            problems.append(f"exposures: observation {row['observation_id']} has no exposure")
    requests = rows("eda_requests")
    if not requests:
        problems.append("eda_requests: the bounded EDA sub-loop left no request")
    trials = {str(row["trial_id"]): row for row in rows("trials")}
    query_rows = ledger.query_events(table="eda_queries", limit=_QUERY_LIMIT)
    for request in requests:
        linked = [q for q in query_rows if q["eda_request_id"] == request["eda_request_id"]]
        if len(linked) != 1:
            problems.append(f"eda_queries: request {request['eda_request_id']} needs one query")
            continue
        query_id = str(linked[0]["eda_query_id"])
        if query_id not in exposures.get("EXPLORATORY_EDA", set()):
            problems.append(f"exposures: EDA query {query_id} has no exposure")
        if query_id not in trials:
            problems.append(f"trials: EDA query {query_id} has no trial")
    locks = {
        payload(row)["card"]: payload(row)["spec_hash"] for row in events.get("SPEC_LOCKED", [])
    }
    invocations = {payload(row)["skill"] for row in events.get("MOCK_CLI_INVOCATION", [])}
    for skill in ("eda_plan", "eda_interpret", "hypothesis_card", "implement_and_debug"):
        if skill not in invocations:
            problems.append(f"events: mock CLI skill {skill} was never invoked")
    cards = rows("cards")
    if not cards:
        problems.append("cards: no card was registered")
    runs = rows("runs")
    verdicts = {str(row["run_id"]): row for row in rows("verdicts")}
    for card in cards:
        key = f"{card['card_id']}:v{card['version']}"
        if locks.get(key) != card["spec_hash"]:
            problems.append(f"events: card {key} has no matching SPEC_LOCKED event")
        if key not in exposures.get("IS_EXECUTION", set()):
            problems.append(f"exposures: card {key} has no IS execution exposure")
        own = sorted(
            (
                r
                for r in runs
                if r["card_id"] == card["card_id"] and r["card_version"] == card["version"]
            ),
            key=lambda r: int(r["stage"]),
        )
        if [int(r["stage"]) for r in own] != list(range(len(own))) or not own:
            problems.append(f"runs: card {key} needs runs in stage order from Stage 0")
            continue
        for run in own:
            verdict = verdicts.get(str(run["run_id"]))
            if verdict is None or verdict["stage"] != run["stage"]:
                problems.append(f"verdicts: run {run['run_id']} has no verdict")
            elif run["spec_hash"] != card["spec_hash"]:
                problems.append(f"runs: run {run['run_id']} does not use the locked spec")
        trial = trials.get(key)
        if trial is None or trial["run_id"] != own[-1]["run_id"]:
            problems.append(f"trials: card {key} has no trial linked to its terminal run")
    freezes = events.get("FREEZE_PENDING", [])
    if len(freezes) + len(events.get("NO_FREEZE", [])) != 1:
        problems.append("events: exactly one FREEZE_PENDING or NO_FREEZE decision is required")
    for freeze in freezes:
        key = payload(freeze)["card"]
        if key not in exposures.get("HOLDOUT_EVALUATION", set()):
            problems.append(f"exposures: frozen card {key} has no hold-out exposure")
        if len(events.get("HOLDOUT_EVALUATED", [])) != 1:
            problems.append(f"events: frozen card {key} needs one hold-out result")
    return problems


# --------------------------------------------------------------------------------------
# public entry point
# --------------------------------------------------------------------------------------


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
    more than a smoke test but too few to say anything about false discoveries.
    """
    classification = _classification(n_runs)
    if dgp_mode not in ("null", "positive"):
        raise ReplayConfigurationError(f"dgp_mode must be 'null' or 'positive', got {dgp_mode!r}")
    if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
        raise ReplayConfigurationError(f"seed must be a non-negative int, got {seed!r}")
    root = _validated_root(tmp_root)
    factsheet = yaml.safe_load(_FACTSHEET.read_text(encoding="utf-8"))

    runner = DockerTierARunner()
    runner.build_image_if_needed(_SANDBOX_DIR)
    ledger = AppendOnlyLedger(root / LEDGER_FILENAME, ZoneId.ZONE_A)
    ledger.initialize()
    work = root / "work"
    work.mkdir()
    outcomes: list[_RunOutcome] = []
    for run_index in range(n_runs):
        run_seed = _run_seed(seed, run_index)
        campaign_id = f"SYNTH_REPLAY_S{seed}_{dgp_mode.upper()}_R{run_index + 1:02d}"
        outcomes.append(
            _run_once(
                _RunWriter(ledger, campaign_id),
                runner,
                work,
                _panel(dgp_mode, run_seed),
                dgp_mode=dgp_mode,
                run_seed=run_seed,
                classification=classification,
                factsheet=factsheet,
            )
        )

    estimated_fdr: float | None = None
    caveat = f"{CAVEAT_NOTICE}. "
    if classification == "PIPELINE_SMOKE_TEST":
        caveat += (
            "PIPELINE_SMOKE_TEST: checks that the procedure runs without leakage, applies the "
            "selection rule and keeps complete records; no false-discovery number is estimated."
        )
    else:
        # Benjamini-Hochberg convention per run: V / max(R, 1), averaged over runs.
        estimated_fdr = float(np.mean([float(o.false_discovery) for o in outcomes]))
        caveat += (
            "estimated_fdr is the mean per-run false discovery proportion of this procedure on "
            f"the synthetic {dgp_mode} DGP only; DGP misspecification is possible."
        )
    return ReplayReport(
        n_runs=n_runs,
        classification=classification,
        estimated_fdr=estimated_fdr,
        leakage_detected_count=sum(o.leakage_detected for o in outcomes),
        ledger_complete=all(not o.problems for o in outcomes),
        caveat_notice=caveat,
    )
