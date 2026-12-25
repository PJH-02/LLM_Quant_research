"""T2_01: Zone B 4-layer trust boundary (Strategy Code / Trusted Runner / Judge / Release Filter).

Every test works on an isolated zone layout (``load_zone_config(..., override_root=...)``)
under a neutral temporary directory: pytest's per-test directory names would embed
``zone_a``/``zone_b`` tokens from the test name, which the ledger refuses as a zone mismatch.

Timeline of the fixture cohort: frozen 2024-12-31T00:00Z, registered 2024-12-31T12:00Z,
OOS window 2025-01-01T00:00Z..2025-02-14T23:59:59Z (1,080 hourly bars), evaluation_at
2025-02-15T00:00Z; runs, judgement and releases happen at 2025-02-16T00:00Z unless a test
moves the injected clock.

Attempt-2 regressions are tagged with the review finding they reproduce (B1..B5, M1..M6).

MUTATION_KILLS (set ZONE_B_TEST_MUTATION to one row's name and run this module):

| Mutation | Killing pytest test ID |
| --- | --- |
| early_projection | test_release_refusal_is_identical_for_secret_variants |
| chained_refusal | test_release_refusal_is_identical_for_secret_variants |
| missing_embargo | test_release_refusal_is_identical_for_secret_variants |
| caller_after_snapshot | test_judge_ignores_caller_mutation_after_snapshot[claim] |
| dict_subclasses | test_judge_refuses_dict_subclass_results[outer] |
| default_cuts_only | test_active_cut_placement |
| runner_without_coverage | test_flat_strategy_is_coverage_insufficient |
| judge_without_coverage | test_judge_requires_active_coverage_even_with_a_passing_replay |
| audit_ancestor_redirect | test_audit_sink_rejects_private_ancestor_redirect |
| audit_write_identity | test_audit_sink_rejects_replaced_directory_identity |
| audit_recursive_mkdir | test_audit_sink_creates_components_individually |
| exposure_reference_ignored | test_unresolved_exposure_stays_historical[wrong-reference] |
| exposure_classifications_skipped | test_unresolved_exposure_stays_historical[extra-historical] |
| exposure_admission_skipped | test_unresolved_exposure_stays_historical[absent-admission] |
| exposure_historical_accepted | test_unresolved_exposure_stays_historical[extra-historical] |
"""

from __future__ import annotations

import dataclasses
import hashlib
import inspect
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import traceback
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from textwrap import dedent
from types import MappingProxyType
from typing import Any

import numpy as np
import polars as pl
import pytest
import yaml

from core.budget import BudgetManager
from core.contracts import (
    EvidenceClass,
    EvidenceStatus,
    ExecutionStatus,
    OwnLifecycleState,
    VerdictDecision,
    ZoneId,
    canonical_json_hash,
)
from core.exceptions import PolicyViolationError, ZoneAccessDeniedError
from core.schemas import CohortContract, VerdictRecord
from core.zones import ZonePaths, assert_zone_boundary, load_zone_config
from evaluation.cohort import LocalCohortManager
from evaluation.exposure import ExposureGraph, scope_time
from evaluation.sandbox.docker_runner import SANDBOX_DIR, DockerTierARunner, SandboxConfig
from evaluation.zone_b import (
    LOOKAHEAD_COVERAGE_INSUFFICIENT,
    REDACTED_STRATEGY_ERROR,
    RELEASE_REFUSED,
    CodeHashMismatchError,
    ReleaseFilter,
    RestrictedSubprocessRunner,
    ZoneBTrustedJudge,
    ZoneBTrustedRunner,
    lifecycle_after_zone_b_verdict,
    register_frozen_cohort,
    release_view,
)
from evaluation.zone_b import release_filter as release_module
from evaluation.zone_b import trusted_judge as judge_module
from evaluation.zone_b import trusted_runner as runner_module
from registry import ledger as ledger_module
from registry.ledger import AppendOnlyLedger

_REPO_ROOT = Path(__file__).resolve().parents[2]
_ZONES_YAML = _REPO_ROOT / "policies" / "zones.yaml"
_RELEASE_POLICY = _REPO_ROOT / "policies" / "release_policy.yaml"
_HOUR_MS = 3_600_000
_START = datetime(2025, 1, 1, tzinfo=UTC)
_N_BARS = 24 * 45  # 45 days of hourly bars: long enough to avoid the short-sample warning
_REGISTER_AT = datetime(2024, 12, 31, 12, tzinfo=UTC)
_RUN_AT = datetime(2025, 2, 16, tzinfo=UTC)
_SECRET_INDEX = 5
_SECRET_PRICE = 99999.0
_CANARY = "SECRET_PRICE_IS_99999"
_ROUND_TRIP_ONE_WAY_RATE = (5.0 + 1.0 * 1.0) / 10_000.0  # robust_1: 5bp fee + 1 tick (tick_bp=1)
_ALL_RELEASE_FIELDS = [
    "cohort_id",
    "candidate_id",
    "evidence_class",
    "decision",
    "metrics_summary",
    "released_at_utc",
]
_ALL_STATISTICS = ["net_calmar", "net_sharpe", "max_drawdown", "trade_count"]


_MUTATIONS: dict[str, tuple[Any, str, tuple[tuple[str, str], ...]]] = {
    "early_projection": (
        ReleaseFilter,
        "_release",
        (
            (
                "    terms = registration.terms",
                "    _project(stored, [], ())\n    terms = registration.terms",
            ),
        ),
    ),
    "chained_refusal": (
        ReleaseFilter,
        "filter_and_record_release",
        (("from None", "from ValueError('internal refusal cause')"),),
    ),
    "missing_embargo": (
        ReleaseFilter,
        "_release",
        (("if terms.release_at is not None and now < terms.release_at:", "if False:"),),
    ),
    "caller_after_snapshot": (
        ZoneBTrustedJudge,
        "evaluate_cohort",
        (("self._assess(snapshot[c], terms)", "self._assess(sim_results[c], terms)"),),
    ),
    "dict_subclasses": (
        judge_module,
        "_snapshot_results",
        (
            ("type(sim_results) is not dict", "not isinstance(sim_results, dict)"),
            ("type(value) is not dict", "not isinstance(value, dict)"),
            ("if kind is dict:", "if isinstance(value, dict):"),
        ),
    ),
    "default_cuts_only": (
        runner_module,
        "_active_cut_coverage",
        (
            (
                "        cuts.update(int(ts_ms[min(index, ts_ms.size - 2)]) for index in indices)\n",
                "",
            ),
        ),
    ),
    "runner_without_coverage": (
        ZoneBTrustedRunner,
        "run_isolated_strategy",
        (('if positions is not None and coverage["covered"] is not True:', "if False:"),),
    ),
    "judge_without_coverage": (
        ZoneBTrustedJudge,
        "_assess",
        (
            (
                'result.get("execution_status") == ExecutionStatus.VALID.value and missing_coverage',
                "False",
            ),
        ),
    ),
    "audit_ancestor_redirect": (
        runner_module.ZoneBAuditSink,
        "_prepare_directory",
        (
            (
                "_is_redirect(state) or not stat.S_ISDIR(state.st_mode)",
                "not stat.S_ISDIR(state.st_mode)",
            ),
        ),
    ),
    "audit_write_identity": (
        runner_module.ZoneBAuditSink,
        "write_json",
        (("        self._verify_directories()\n", ""),),
    ),
    "audit_recursive_mkdir": (
        runner_module.ZoneBAuditSink,
        "_prepare_directory",
        (("path.mkdir(mode=0o700)", "path.mkdir(mode=0o700, parents=True)"),),
    ),
    "exposure_reference_ignored": (
        judge_module,
        "resolve_exposure_binding",
        (('scope.get("exposure_check_ref") != cohort_id', "False"),),
    ),
    "exposure_classifications_skipped": (
        judge_module,
        "resolve_exposure_binding",
        (
            ("not classifications or period_start is None", "period_start is None"),
            ("for row in classifications:\n", "for row in ():\n"),
            (
                "data_min_event_utc=max(minima)",
                "data_min_event_utc=max(minima, default=terms.window_start)",
            ),
        ),
    ),
    "exposure_admission_skipped": (
        judge_module,
        "resolve_exposure_binding",
        (
            (
                (
                    "        if len(admitted) != 1:\n"
                    "            return None\n"
                    "        admission = dict(admitted[0])\n"
                    '        admission_payload = json.loads(admission["payload_json"])\n'
                    "        if (\n"
                    '            admission_payload.get("card_id") != candidate_id\n'
                    '            or admission_payload.get("policy_hash") != policy_hash\n'
                    "        ):\n"
                    "            return None\n"
                ),
                "        admission = {}\n",
            ),
        ),
    ),
    "exposure_historical_accepted": (
        judge_module,
        "_classification_minimum",
        (
            (
                'payload.get("evidence_class") != EvidenceClass.INDEPENDENT_OOS.value',
                'payload.get("evidence_class") not in ("INDEPENDENT_OOS", "HISTORICAL_PASS")',
            ),
        ),
    ),
}


@pytest.fixture(autouse=True)
def _apply_single_guard_mutation(monkeypatch: pytest.MonkeyPatch) -> None:
    mutation = os.environ.get("ZONE_B_TEST_MUTATION")
    if mutation is None:
        return
    owner, name, replacements = _MUTATIONS[mutation]
    original = getattr(owner, name)
    source = dedent(inspect.getsource(original))
    for before, after in replacements:
        assert source.count(before) == 1, f"mutation target changed: {mutation}"
        source = source.replace(before, after, 1)
    patched: dict[str, Any] = {}
    exec(  # noqa: S102 - only fixed mutations of local source, in this test process
        compile(source, f"<Zone B mutation: {mutation}>", "exec"), original.__globals__, patched
    )
    monkeypatch.setattr(owner, name, patched[name])


# --------------------------------------------------------------------------------------
# fixtures
# --------------------------------------------------------------------------------------


@dataclass
class _Clock:
    now: datetime = _RUN_AT

    def __call__(self) -> datetime:
        return self.now


@dataclass
class _Env:
    root: Path
    zone_map: dict[ZoneId, ZonePaths]
    zone_b: ZonePaths
    vault: Path
    ledger_b: AppendOnlyLedger
    ledger_a: AppendOnlyLedger
    clock: _Clock = field(default_factory=_Clock)


@pytest.fixture
def env(tmp_path_factory: pytest.TempPathFactory) -> _Env:
    root = tmp_path_factory.mktemp("ws")
    zone_map = load_zone_config(_ZONES_YAML, override_root=root / "zones")
    for paths in zone_map.values():
        paths.root.mkdir(parents=True)
    zone_b = zone_map[ZoneId.ZONE_B]
    assert zone_b.sealed_vault is not None
    zone_b.sealed_vault.mkdir()
    ledger_b = AppendOnlyLedger(zone_b.ledger_db, ZoneId.ZONE_B)
    ledger_b.initialize()
    ledger_a = AppendOnlyLedger(zone_map[ZoneId.ZONE_A].ledger_db, ZoneId.ZONE_A)
    ledger_a.initialize()
    return _Env(root, zone_map, zone_b, zone_b.sealed_vault, ledger_b, ledger_a)


def _bars(
    n: int = _N_BARS,
    *,
    drift: float = 0.0005,
    seed: int = 11,
    secret: bool = False,
    symbol: str = "BTCUSDT",
) -> pl.DataFrame:
    rng = np.random.default_rng(seed)
    close = 100.0 * np.exp(np.cumsum(drift + rng.normal(0.0, 0.002, n)))
    if secret:  # an OOS price the leaking strategy tries to smuggle out
        close[_SECRET_INDEX] = _SECRET_PRICE
    open_ = np.concatenate([[close[0]], close[:-1]])
    start_ms = int(_START.timestamp() * 1000)
    ts_ms = start_ms + _HOUR_MS * np.arange(n, dtype=np.int64)
    return pl.DataFrame(
        {
            "ts": pl.Series(ts_ms).cast(pl.Datetime("ms", "UTC")),
            "symbol": [symbol] * n,
            "open": open_,
            "high": np.maximum(open_, close) * 1.001,
            "low": np.minimum(open_, close) * 0.999,
            "close": close,
            "volume": rng.uniform(1.0, 50.0, n),
            # Never part of the approved view: must not reach the strategy.
            "vault_row_note": [f"vault-row-{i}" for i in range(n)],
        }
    )


def _cohort(candidates: tuple[str, ...] = ("cand-1",), **overrides: Any) -> CohortContract:
    data: dict[str, Any] = {
        "cohort_id": "cohort-o2-001",
        "evidence_scope": {
            "campaign_id": "crypto_c1",
            "silo": "CR",
            "market": "binance_usdm_perp",
            "symbols": ["BTCUSDT"],
            "window_exposed_before_evaluation": "UNKNOWN",
        },
        "candidate_ids": list(candidates),
        "selection_rule": "ALL_MEETING_CRITERIA",
        "evaluation_at": "2025-02-15T00:00:00Z",
        "evaluation_window": {
            "start_utc": "2025-01-01T00:00:00Z",
            "end_utc": "2025-02-14T23:59:59Z",
        },
        "purpose": "O2 protected OOS evaluation",
        "cost_basis": {"cost_model": "perp:stress/robust_1", "tick_bp": 1.0},
        "statistics": ["net_calmar", "net_sharpe", "max_drawdown"],
        "criteria": {
            "economic_rule": "CALMAR_OR_SHARPE",
            "min_net_calmar": 2.0,
            "min_net_sharpe": 1.0,
            "max_drawdown_abs": 0.25,
        },
        "primary_endpoint": "net_sharpe",
        "test_count": len(candidates),
        "adjustment": "NONE",
        "release_fields": ["cohort_id", "candidate_id", "evidence_class", "decision"],
        "reporting_rule": "report every candidate verdict",
        "frozen_at": "2024-12-31T00:00:00Z",
    }
    data.update(overrides)
    return CohortContract.model_validate(data)


def _unexposed_scope(**extra: Any) -> dict[str, Any]:
    scope: dict[str, Any] = {
        "campaign_id": "crypto_c1",
        "silo": "CR",
        "symbols": ["BTCUSDT"],
        "markets": ["binance_usdm_perp"],
        "instruments": ["BTCUSDT"],
        "start_utc": "2025-01-01T00:00:00Z",
        "end_utc": "2025-02-14T23:59:59Z",
        "window_exposed_before_evaluation": False,
        "exposure_check_ref": "cohort-o2-001",
    }
    scope.update(extra)
    return scope


_LONG_STRATEGY = """
import os

import polars as pl

_VIEW = {"ts", "symbol", "open", "high", "low", "close", "volume"}


def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:
    clean = set(bars.columns) == _VIEW and "API_KEY" not in os.environ
    return bars.select("ts").with_columns(
        pl.lit(1.0 if clean else 0.0).alias("target_position")
    )
"""

_SHORT_STRATEGY = """
import polars as pl


def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:
    return bars.select("ts").with_columns(pl.lit(-1.0).alias("target_position"))
"""

_LEAK_STRATEGY = """
import sys

import polars as pl


def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:
    price = bars["close"][5]
    print(f"stdout leak SECRET_PRICE_IS_{price}")
    print(f"stderr leak SECRET_PRICE_IS_{price}", file=sys.stderr)
    raise ValueError(f"SECRET_PRICE_IS_{price}")
"""

_BAD_OUTPUT_STRATEGY = """
import polars as pl


def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:
    # Drops bars and encodes a price in an extra column: both must stay inside Zone B.
    return bars.head(10).select("ts", pl.col("close").alias("target_position"))
"""

# The reviewer's probe (B4): the sign of the exact future return over the holding interval.
_LOOKAHEAD_STRATEGY = """
import polars as pl


def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:
    return bars.select(
        "ts",
        (pl.col("close").shift(-2) - pl.col("close").shift(-1))
        .sign()
        .fill_null(0.0)
        .cast(pl.Float64)
        .alias("target_position"),
    )
"""


def _constant_strategy(position: float) -> str:
    return (
        "import polars as pl\n\n\n"
        "def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:\n"
        f"    return bars.select('ts').with_columns(pl.lit({position!r}).alias('target_position'))\n"
    )


def _write_strategy(directory: Path, source: str) -> tuple[Path, str]:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"strategy_{uuid.uuid4().hex[:8]}.py"
    path.write_text(source, encoding="utf-8")
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def _register(
    env: _Env,
    cohort: CohortContract,
    digests: Mapping[str, str] | None = None,
    *,
    policy: Path = _RELEASE_POLICY,
    at: datetime = _REGISTER_AT,
    exposure_ledger: AppendOnlyLedger | None = None,
) -> runner_module.Registration:
    return register_frozen_cohort(
        env.ledger_b,
        cohort,
        code_sha256=digests or {c: "a" * 64 for c in cohort.candidate_ids},
        approved_by="pi-approval-desk",
        release_policy_path=policy,
        clock=lambda: at,
        exposure_ledger=exposure_ledger,
    )


def _prepare(
    env: _Env, cohort: CohortContract, sources: Mapping[str, str]
) -> dict[str, tuple[Path, str]]:
    """Write each candidate's frozen code and register the cohort with those digests."""
    files = {c: _write_strategy(env.root / "frozen", s) for c, s in sources.items()}
    _register(env, cohort, {c: sha for c, (_, sha) in files.items()})
    return files


def _subprocess_runner(
    env: _Env, *, cuts: int = 1, cut_seed_factory: Callable[[], int] | None = None
) -> ZoneBTrustedRunner:
    return ZoneBTrustedRunner(
        env.zone_b,
        env.vault,
        RestrictedSubprocessRunner(timeout_sec=120),
        env.ledger_b,
        zone_map=env.zone_map,
        clock=env.clock,
        leakage_cuts=cuts,
        cut_seed_factory=cut_seed_factory,
    )


def _run(
    runner: ZoneBTrustedRunner,
    files: Mapping[str, tuple[Path, str]],
    cohort: CohortContract,
    candidate: str,
    loader: Callable[[], pl.DataFrame] = _bars,
) -> dict[str, Any]:
    path, sha = files[candidate]
    return runner.run_isolated_strategy(
        strategy_file=path,
        expected_sha256=sha,
        cohort_contract=cohort,
        oos_bars_loader=loader,
        candidate_id=candidate,
    )


class _CountingLoader:
    def __init__(self, bars: Callable[[], pl.DataFrame] = _bars) -> None:
        self.calls = 0
        self._bars = bars

    def __call__(self) -> pl.DataFrame:
        self.calls += 1
        return self._bars()


def _events(ledger: AppendOnlyLedger, event_type: str) -> list[dict[str, Any]]:
    return ledger.query_events(table="events", filters={"event_type": event_type})


def _expected_nav(close: np.ndarray, positions: np.ndarray) -> np.ndarray:
    """Hand computation: decide at close t, execute at close t+1, pay robust_1 on the trade."""
    executed = np.concatenate([[0.0], positions[:-1]])
    returns = close[1:] / close[:-1] - 1.0
    traded = np.abs(np.diff(executed))
    net = executed[:-1] * returns - traded * _ROUND_TRIP_ONE_WAY_RATE
    return np.concatenate([[1.0], np.cumprod(1.0 + net)])


def _forged_result(
    env: _Env,
    cohort: CohortContract,
    candidate_id: str,
    *,
    net_calmar: float | None = 5.0,
    net_sharpe: float | None = 3.0,
    max_drawdown: float = -0.05,
    trade_count: float = 3.0,
    isolation: str = "DOCKER_TIER_A",
    execution_status: str = "VALID",
    short_sample_warning: bool = False,
    claim: bool = True,
    covered: bool = True,
    period_start: str = "2025-01-01",
) -> dict[str, Any]:
    """A simulation result recorded exactly as the trusted runner records one.

    The cohort is registered with placeholder digests and the candidate's single attempt
    is claimed for this run id, as the runner does before reading OOS data.
    """
    valid = execution_status == "VALID"
    run_id = f"zbrun_{uuid.uuid4().hex}"
    if claim:
        registered = runner_module.load_registration(env.ledger_b, cohort.cohort_id)
        registration = registered if registered is not None else _register(env, cohort)
        runner_module._claim_attempt(env.ledger_b, registration, candidate_id, run_id, _RUN_AT)
    result: dict[str, Any] = {
        "run_id": run_id,
        "cohort_id": cohort.cohort_id,
        "candidate_id": candidate_id,
        "campaign_id": "crypto_c1",
        "silo": "CR",
        "cohort_contract_sha256": canonical_json_hash(cohort),
        "strategy_sha256": "a" * 64,
        "bars_view_sha256": "b" * 64,
        "isolation": isolation,
        "execution_status": execution_status,
        "error": None if valid else REDACTED_STRATEGY_ERROR,
        "leakage_audit_passed": True if valid else None,
        "leakage_coverage": {"covered": covered},
        "symbol": "BTCUSDT",
        "window_covered": True,
        "post_freeze": True,
        "cost_model": "perp:stress/robust_1",
        "period_start": period_start,
        "period_end": "2025-02-14",
        "metrics": (
            {
                "net_calmar": net_calmar,
                "net_sharpe": net_sharpe,
                "max_drawdown": max_drawdown,
                "trade_count": trade_count,
                "net_cagr": 0.4,
                "total_return": 0.05,
                "pessimistic_cost_ratio": 0.0018,
                "zero_fee_info_ratio": 0.0003,
                "c_star_one_way_bp": 12.5,
            }
            if valid
            else {}
        ),
        "short_sample_warning": short_sample_warning if valid else None,
        "account_ruined": False if valid else None,
        "audit_ref": "forged.json",
    }
    env.ledger_b.append_event(runner_module._simulation_event(result))
    return result


def _judge(env: _Env) -> ZoneBTrustedJudge:
    return ZoneBTrustedJudge(clock=env.clock)


def _filter(env: _Env, policy: Path = _RELEASE_POLICY) -> ReleaseFilter:
    return ReleaseFilter(
        policy, env.ledger_b, zone_b_paths=env.zone_b, zone_map=env.zone_map, clock=env.clock
    )


def _audit_file(env: _Env, result: Mapping[str, Any]) -> Path:
    audit_dir = env.zone_b.root / "audit" / "strategy_runs"
    files = [
        path
        for path in audit_dir.glob("*.json")
        if hashlib.sha256(path.read_bytes()).hexdigest() == result["audit_ref"]
    ]
    assert len(files) == 1
    return files[0]


def _judged(
    env: _Env, cohort: CohortContract, **forged: Any
) -> tuple[dict[str, VerdictRecord], dict[str, dict[str, Any]]]:
    results = {c: _forged_result(env, cohort, c, **forged) for c in cohort.candidate_ids}
    verdicts = _judge(env).evaluate_cohort(
        cohort=cohort, sim_results=results, zone_b_ledger=env.ledger_b
    )
    return verdicts, results


def _formatted(excinfo: pytest.ExceptionInfo[BaseException]) -> str:
    return "".join(traceback.format_exception(excinfo.value))


def _verdict_id(verdict: VerdictRecord) -> str:
    assert verdict.verdict_id is not None
    return verdict.verdict_id


def test_release_signature_is_id_only(env: _Env) -> None:
    release = _filter(env).filter_and_record_release
    assert tuple(inspect.signature(release).parameters) == (
        "verdict_id",
        "recipient",
        "purpose",
        "approved_fields",
    )
    for keyword in ("raw_zone_b_verdict", "decision", "actor"):
        kwargs: dict[str, Any] = {keyword: {}}
        with pytest.raises(TypeError, match="unexpected keyword"):
            release(verdict_id="zbverdict_" + "0" * 64, recipient="r", purpose="p", **kwargs)


def test_result_snapshot_is_immutable() -> None:
    caller = {"candidate": {"metrics": {"net_sharpe": 0.2}, "sample": [1, (2, {"n": 3})]}}
    snapshot = judge_module._snapshot_results(caller)
    with pytest.raises(TypeError):
        snapshot["candidate"] = {}  # type: ignore[index]
    with pytest.raises(TypeError):
        snapshot["candidate"]["metrics"]["net_sharpe"] = 20.0
    with pytest.raises(TypeError):
        snapshot["candidate"]["sample"][1][1]["n"] = 20
    assert canonical_json_hash(judge_module._thaw(snapshot)) == canonical_json_hash(caller)


def _zone_a_entries(env: _Env) -> dict[str, tuple[int, int]]:
    root = env.zone_map[ZoneId.ZONE_A].root
    entries = {}
    for path in root.rglob("*"):
        state = path.stat()
        entries[str(path.relative_to(root))] = (state.st_size, state.st_mtime_ns)
    return entries


def test_release_refusal_is_identical_for_secret_variants(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = []
    for name, calmar, sharpe, trades in (("a", 3.0, 2.0, 3.0), ("b", 0.1, 0.2, 4.0)):
        cohort = _cohort(
            cohort_id=f"cohort-{name}",
            release_fields=["candidate_id"],
            release_at="2025-03-01T00:00:00Z",
            statistics=_ALL_STATISTICS,
        )
        verdicts, _ = _judged(env, cohort, net_calmar=calmar, net_sharpe=sharpe, trade_count=trades)
        verdict = verdicts["cand-1"]
        assert verdict.metrics["trade_count"] == trades
        assert verdict.decision is (
            VerdictDecision.ADVANCE if name == "a" else VerdictDecision.REJECT
        )
        ids.append(_verdict_id(verdict))

    calls = []
    project = release_module._project

    def spy(*args: Any) -> dict[str, Any]:
        calls.append(args[1])
        return project(*args)

    monkeypatch.setattr(release_module, "_project", spy)
    correct = _filter(env)
    changed = _policy_copy(env, "  - confidential-marker\n")
    incorrect = _filter(env, changed)
    release_at = datetime(2025, 3, 1, tzinfo=UTC)
    zone_a_before = _zone_a_entries(env)
    cases = (
        (correct, _RUN_AT, "r", None),
        (incorrect, release_at, "r", None),
        (correct, release_at, "r", ["decision"]),
        (correct, release_at, "r", ["metrics_summary"]),
        (correct, release_at, " ", None),
    )
    returned: list[dict[str, Any]] = []
    for release, env.clock.now, recipient, fields in cases:
        observed = []
        for verdict_id in ids:
            with pytest.raises(PolicyViolationError) as refused:
                returned.append(
                    release.filter_and_record_release(
                        verdict_id=verdict_id,
                        recipient=recipient,
                        purpose="p",
                        approved_fields=fields,
                    )
                )
            error = refused.value
            assert error.__cause__ is None and error.__context__ is None
            observed.append(
                (
                    type(error),
                    str(error),
                    error.args,
                    _formatted(refused).replace(verdict_id, "<id>"),
                )
            )
        assert observed[0] == observed[1]
        assert observed[0][:3] == (PolicyViolationError, RELEASE_REFUSED, (RELEASE_REFUSED,))
    assert returned == [] and calls == []
    assert _zone_a_entries(env) == zone_a_before
    assert _events(env.ledger_b, "ZONE_B_RELEASE") == []
    for verdict_id in ids:
        for fields, expected in (([], {}), (None, {"candidate_id": "cand-1"})):
            assert (
                correct.filter_and_record_release(
                    verdict_id=verdict_id,
                    recipient="r",
                    purpose="p",
                    approved_fields=fields,
                )
                == expected
            )
    for event in _events(env.ledger_b, "ZONE_B_RELEASE"):
        payload = json.loads(event["payload_json"])
        assert payload["released_at_utc"] == payload["timestamp"]


@pytest.mark.parametrize(
    "kind",
    [
        TypeError,
        ValueError,
        KeyError,
        AttributeError,
        RecursionError,
        sqlite3.OperationalError,
        PolicyViolationError,
    ],
)
def test_release_internal_errors_are_uniform_and_audited(
    env: _Env, monkeypatch: pytest.MonkeyPatch, kind: type[Exception]
) -> None:
    verdicts, _ = _judged(env, _cohort())
    release = _filter(env)

    def fail_projection(*args: Any) -> dict[str, Any]:
        raise kind(_CANARY)

    monkeypatch.setattr(release_module, "_project", fail_projection)
    with pytest.raises(PolicyViolationError, match=f"^{RELEASE_REFUSED}$") as exc:
        release.filter_and_record_release(
            verdict_id=_verdict_id(verdicts["cand-1"]),
            recipient="r",
            purpose="p",
        )
    assert exc.value.__context__ is None and exc.value.__cause__ is None
    assert _CANARY not in _formatted(exc)
    assert _events(env.ledger_b, "ZONE_B_RELEASE") == []
    (entry,) = _events(env.ledger_b, "ZONE_B_RELEASE_BLOCKED")
    assert json.loads(entry["payload_json"])["reason"] == "internal_error"
    assert _CANARY not in entry["payload_json"]


@pytest.mark.parametrize("boundary", ["claim", "snapshot"])
def test_judge_ignores_caller_mutation_after_snapshot(
    env: _Env, monkeypatch: pytest.MonkeyPatch, boundary: str
) -> None:
    cohort = _cohort(release_fields=["metrics_summary"])
    result = _forged_result(env, cohort, "cand-1", net_calmar=0.1, net_sharpe=0.2)
    results = {"cand-1": result}
    digest = canonical_json_hash(result)

    def change_caller() -> None:
        result["metrics"]["net_sharpe"] = 20.0
        result["late_key"] = True

    if boundary == "claim":
        original_claim = ZoneBTrustedJudge._claim

        def claim(*args: Any) -> dict[str, Any]:
            value = original_claim(*args)
            change_caller()
            return value

        monkeypatch.setattr(ZoneBTrustedJudge, "_claim", staticmethod(claim))
    else:
        original_snapshot = judge_module._snapshot_results

        def snapshot(values: object) -> Mapping[str, Mapping[str, Any]]:
            value = original_snapshot(values)
            change_caller()
            return value

        monkeypatch.setattr(judge_module, "_snapshot_results", snapshot)
    verdict = _judge(env).evaluate_cohort(
        cohort=cohort,
        sim_results=results,
        zone_b_ledger=env.ledger_b,
    )["cand-1"]
    assert verdict.decision is VerdictDecision.REJECT
    persisted = judge_module.recorded_verdict(env.ledger_b, _verdict_id(verdict))
    assert persisted is not None and persisted.metrics["net_sharpe"] == 0.2
    assert persisted.metrics["net_calmar"] == 0.1
    claim_event = judge_module.find_evaluation_claim(env.ledger_b, cohort.cohort_id)
    assert claim_event is not None and claim_event["result_sha256"] == {"cand-1": digest}
    released = _filter(env).filter_and_record_release(
        verdict_id=_verdict_id(verdict),
        recipient="r",
        purpose="p",
    )
    assert released["metrics_summary"]["net_sharpe"] == 0.2


class _VariableDict(dict[str, Any]):
    def __init__(self, data: dict[str, Any], changed: dict[str, Any]) -> None:
        super().__init__(data)
        self.first = data
        self.changed = changed
        self.reads = 0

    def _current(self) -> dict[str, Any]:
        self.reads += 1
        return self.first if self.reads == 1 else self.changed

    def __getitem__(self, key: str) -> Any:
        return self._current()[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self._current().get(key, default)

    def items(self) -> Any:
        return self._current().items()

    def __iter__(self) -> Iterator[str]:
        return iter(self._current())


@pytest.mark.parametrize("placement", ["outer", "candidate", "metrics"])
def test_judge_refuses_dict_subclass_results(env: _Env, placement: str) -> None:
    cohort = _cohort()
    result = _forged_result(env, cohort, "cand-1")
    results = {"cand-1": result}
    changed_metrics = {**result["metrics"], "net_sharpe": 20.0}
    changed_result = {**result, "metrics": changed_metrics}
    if placement == "outer":
        foreign = _VariableDict(results, {"cand-1": changed_result})
        results = foreign
    elif placement == "candidate":
        foreign = _VariableDict(result, changed_result)
        results["cand-1"] = foreign
    else:
        foreign = _VariableDict(result["metrics"], changed_metrics)
        result["metrics"] = foreign
    with pytest.raises(PolicyViolationError):
        _judge(env).evaluate_cohort(cohort=cohort, sim_results=results, zone_b_ledger=env.ledger_b)
    assert foreign.reads == 0
    assert _events(env.ledger_b, "ZONE_B_COHORT_EVALUATION_CLAIM") == []
    assert env.ledger_b.query_events(table="verdicts") == []
    assert _events(env.ledger_b, "ZONE_B_COHORT_EVALUATED") == []


class _ForeignList(list[int]):
    pass


class _ForeignString(str):
    pass


class _ForeignFloat(float):
    pass


@pytest.mark.parametrize(
    "variant",
    [
        _ForeignList([1]),
        _ForeignString("foreign"),
        _ForeignFloat(0.5),
        np.float64(0.5),
        MappingProxyType({"x": 1}),
        float("inf"),
        float("nan"),
        {1: "not a string key"},
    ],
)
def test_result_snapshot_rejects_foreign_values(variant: object) -> None:
    with pytest.raises(PolicyViolationError):
        judge_module._snapshot_results({"candidate": {"value": variant}})


def test_result_snapshot_limits_depth_and_node_count() -> None:
    deep: Any = 0
    for _ in range(33):
        deep = [deep]
    for value in (deep, [0] * 10_000, {str(i): i for i in range(5_001)}):
        with pytest.raises(PolicyViolationError, match="size or depth|size limit"):
            judge_module._snapshot_results({"candidate": {"value": value}})


def _window_strategy(window: str, *, causal: bool = False) -> str:
    index = "pl.int_range(pl.len())"
    active = f"({index} < 120)" if window == "early" else f"({index} >= pl.len() - 120)"
    change = (
        "pl.col('close') - pl.col('close').shift(1)"
        if causal
        else ("pl.col('close').shift(-2) - pl.col('close').shift(-1)")
    )
    return (
        "import polars as pl\n"
        "def compute_forecast(b):\n"
        f"    forecast = ({change}).sign().fill_null(0.0)\n"
        f"    return b.select('ts', pl.when({active}).then(forecast)"
        ".otherwise(0.0).alias('target_position'))\n"
    )


def _check_window_replay(
    env: _Env, runner: ZoneBTrustedRunner, *, window: str, causal: bool = False
) -> None:
    cohort = _cohort()
    files = _prepare(env, cohort, {"cand-1": _window_strategy(window, causal=causal)})
    result = _run(runner, files, cohort, "cand-1")
    coverage = result["leakage_coverage"]
    assert coverage["covered"] is True
    assert coverage["first_active_ts_ms"] in coverage["cuts_ms"]
    assert coverage["active_cuts_ms"]
    assert 1 <= coverage["active_bar_count"] <= 120
    assert coverage["limits"] == runner_module.LEAKAGE_COVERAGE_LIMITS
    (event,) = _events(env.ledger_b, "ZONE_B_STRATEGY_RUN")
    assert json.loads(event["payload_json"])["leakage_coverage"] == coverage
    assert (
        json.loads(_audit_file(env, result).read_text(encoding="utf-8"))["leakage_coverage"]
        == coverage
    )
    if causal:
        assert result["execution_status"] == "VALID" and result["leakage_audit_passed"] is True
    else:
        assert result["execution_status"] == "INVALID" and result["leakage_audit_passed"] is False
        assert result["error"] == runner_module.LOOKAHEAD_REPLAY_ERROR
        verdict = _judge(env).evaluate_cohort(
            cohort=cohort,
            sim_results={"cand-1": result},
            zone_b_ledger=env.ledger_b,
        )["cand-1"]
        assert verdict.decision is not VerdictDecision.ADVANCE


def test_offline_early_window_lookahead_quarantined(env: _Env) -> None:
    _check_window_replay(env, _subprocess_runner(env, cuts=3), window="early")


def test_offline_late_window_lookahead_quarantined(env: _Env) -> None:
    _check_window_replay(env, _subprocess_runner(env, cuts=3), window="late")


def test_offline_early_window_causal_control_valid(env: _Env) -> None:
    _check_window_replay(env, _subprocess_runner(env, cuts=3), window="early", causal=True)


def _check_no_coverage(env: _Env, source: str, count: int) -> None:
    cohort = _cohort()
    files = _prepare(env, cohort, {"cand-1": source})
    result = _run(_subprocess_runner(env), files, cohort, "cand-1")
    assert result["execution_status"] == "INVALID"
    assert result["error"] == LOOKAHEAD_COVERAGE_INSUFFICIENT
    assert result["metrics"] == {}
    coverage = result["leakage_coverage"]
    assert coverage["covered"] is False and coverage["active_cuts_ms"] == []
    assert coverage["active_bar_count"] == count
    verdict = _judge(env).evaluate_cohort(
        cohort=cohort,
        sim_results={"cand-1": result},
        zone_b_ledger=env.ledger_b,
    )["cand-1"]
    assert (verdict.execution_status, verdict.evidence_status, verdict.decision) == (
        ExecutionStatus.INVALID,
        EvidenceStatus.INCONCLUSIVE,
        VerdictDecision.REJECT,
    )
    assert LOOKAHEAD_COVERAGE_INSUFFICIENT in verdict.failure_tags


def test_flat_strategy_is_coverage_insufficient(env: _Env) -> None:
    _check_no_coverage(env, _constant_strategy(0.0), 0)


def test_last_bar_only_strategy_is_coverage_insufficient(env: _Env) -> None:
    last_ts = int(_START.timestamp() * 1000) + (_N_BARS - 1) * _HOUR_MS
    _check_no_coverage(
        env,
        (
            "import polars as pl\n"
            "def compute_forecast(b):\n"
            f"    return b.select('ts', (pl.col('ts').dt.epoch('ms') == {last_ts})"
            ".cast(pl.Float64).alias('target_position'))\n"
        ),
        1,
    )


def test_judge_requires_active_coverage_even_with_a_passing_replay(env: _Env) -> None:
    verdicts, _ = _judged(env, _cohort(), covered=False)
    verdict = verdicts["cand-1"]
    assert verdict.execution_status is ExecutionStatus.INVALID
    assert verdict.evidence_class is EvidenceClass.NOT_EVALUATED
    assert verdict.evidence_status is EvidenceStatus.INCONCLUSIVE
    assert verdict.decision is VerdictDecision.REJECT
    assert LOOKAHEAD_COVERAGE_INSUFFICIENT in verdict.failure_tags


def test_explicit_replay_interruption_leaves_coverage_insufficient(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    cohort = _cohort()
    files = _prepare(env, cohort, {"cand-1": _LONG_STRATEGY})

    def interrupted(*args: Any, **kwargs: Any) -> tuple[bool, str]:
        raise RuntimeError("test interrupted the explicit future perturbation replay")

    monkeypatch.setattr(runner_module, "run_future_perturbation_test", interrupted)
    result = _run(_subprocess_runner(env), files, cohort, "cand-1")
    coverage = result["leakage_coverage"]
    assert coverage["active_cuts_ms"] and coverage["covered"] is False
    assert result["execution_status"] == "INVALID"
    assert result["error"] == LOOKAHEAD_COVERAGE_INSUFFICIENT
    assert result["leakage_audit_passed"] is False
    audit = _audit_file(env, result).read_text(encoding="utf-8")
    assert "test interrupted the explicit future perturbation replay" in audit


# --------------------------------------------------------------------------------------
# a child process that the host could not start says nothing about the strategy
# --------------------------------------------------------------------------------------

_DLL_INIT_FAILED = 0xC0000142 - 2**32  # as the C int that os._exit takes


def _failing_start(monkeypatch: pytest.MonkeyPatch, failing: int, how: str) -> None:
    """Let the host fail to start child number ``failing`` (0 is the main run)."""
    popen = subprocess.Popen
    started: list[int] = []

    def start(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
        started.append(1)
        if len(started) - 1 != failing:
            return popen(cmd, *args, **kwargs)
        if how == "refused":
            raise OSError("the paging file is too small")
        return popen(
            [sys.executable, "-I", "-c", f"import os; os._exit({_DLL_INIT_FAILED})"],
            *args,
            **kwargs,
        )

    monkeypatch.setattr(subprocess, "Popen", start)


def _run_and_judge(env: _Env, source: str) -> tuple[dict[str, Any], VerdictRecord]:
    cohort = _cohort()
    files = _prepare(env, cohort, {"cand-1": source})
    result = _run(_subprocess_runner(env, cuts=3), files, cohort, "cand-1")
    verdict = _judge(env).evaluate_cohort(
        cohort=cohort, sim_results={"cand-1": result}, zone_b_ledger=env.ledger_b
    )["cand-1"]
    with pytest.raises(PolicyViolationError, match="attempt"):  # spent, and never retried
        _run(_subprocess_runner(env), files, cohort, "cand-1")
    assert len(_events(env.ledger_b, "ZONE_B_ATTEMPT_CLAIMED")) == 1
    return result, verdict


@pytest.mark.parametrize("how", ["died", "refused"])
@pytest.mark.parametrize("failing", [0, 1, 6])  # 6: a perturbed run inside the leakage audit
def test_a_host_start_failure_is_no_result_of_the_strategy(
    env: _Env, monkeypatch: pytest.MonkeyPatch, failing: int, how: str
) -> None:
    _failing_start(monkeypatch, failing, how)
    result, verdict = _run_and_judge(env, _LONG_STRATEGY)
    assert result["error"] == "HOST_START_FAILED" and result["execution_status"] == "INVALID"
    assert result["leakage_audit_passed"] is None and result["metrics"] == {}
    assert (verdict.execution_status, verdict.evidence_status, verdict.decision) == (
        ExecutionStatus.INVALID,
        None,
        None,
    )
    assert verdict.failure_tags == ["HOST_START_FAILED", "EXPOSURE_UNVERIFIED"]
    assert lifecycle_after_zone_b_verdict(verdict) is OwnLifecycleState.INVALID


def test_a_host_start_failure_survives_a_failed_audit_write(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(*_: Any) -> str:
        raise ZoneAccessDeniedError("no audit")

    monkeypatch.setattr(runner_module.ZoneBAuditSink, "write_json", refused)
    _failing_start(monkeypatch, 1, "died")
    result, verdict = _run_and_judge(env, _LONG_STRATEGY)
    assert result["error"] == "HOST_START_FAILED" and result["audit_ref"] is None
    assert REDACTED_STRATEGY_ERROR not in verdict.failure_tags


@pytest.mark.parametrize("place", ["import", "call", "replay"])
def test_a_strategy_cannot_forge_a_host_start_failure(env: _Env, place: str) -> None:
    die = f"os.close(1) or os._exit({_DLL_INIT_FAILED})"
    source = (
        "import os\nimport polars as pl\n"
        + (f"{die}\n" if place == "import" else "")
        + "def compute_forecast(b):\n"
        + {
            "import": "",
            "call": f"    {die}\n",
            "replay": f"    b.height < {_N_BARS} and ({die})\n",
        }[place]
        + "    return b.select('ts').with_columns(pl.lit(1.0).alias('target_position'))\n"
    )
    result, verdict = _run_and_judge(env, source)
    assert result["execution_status"] == "INVALID"
    blamed = LOOKAHEAD_COVERAGE_INSUFFICIENT if place == "replay" else REDACTED_STRATEGY_ERROR
    assert result["error"] == blamed and blamed in verdict.failure_tags
    assert "HOST_START_FAILED" not in verdict.failure_tags


def test_active_cut_placement() -> None:
    ts = np.arange(_N_BARS, dtype=np.int64) * _HOUR_MS
    positions = np.zeros(_N_BARS)
    positions[300:421] = -1.0
    coverage = runner_module._active_cut_coverage(ts, positions, 1)
    assert coverage["cuts_ms"] == [int(ts[i]) for i in (300, 330, 360, 390, 420, 540)]
    assert coverage["active_cuts_ms"] == [int(ts[i]) for i in (300, 330, 360, 390, 420)]
    assert coverage["active_bar_count"] == 121


def _fixed_cuts(ts: np.ndarray, positions: np.ndarray, cuts: int = 1) -> list[int]:
    """The cuts a strategy could predict: no secret seed involved."""
    return list(runner_module._active_cut_coverage(ts, positions, cuts)["cuts_ms"])


def _view_ts(n: int = _N_BARS) -> np.ndarray:
    return int(_START.timestamp() * 1000) + _HOUR_MS * np.arange(n, dtype=np.int64)


def test_randomized_cut_placement_keeps_fixed_cuts_and_hides_the_seed() -> None:
    ts = np.arange(_N_BARS, dtype=np.int64) * _HOUR_MS
    positions = np.zeros(_N_BARS)
    positions[300:421] = -1.0
    fixed = runner_module._active_cut_coverage(ts, positions, 1)
    assert fixed["randomized"] is False
    seed = 9876543210123
    coverage = runner_module._active_cut_coverage(ts, positions, 1, rng_seed=seed)
    assert coverage == runner_module._active_cut_coverage(ts, positions, 1, rng_seed=seed)
    assert coverage["randomized"] is True
    assert str(seed) not in json.dumps(coverage) and "rng_seed" not in coverage
    extra = sorted(set(coverage["cuts_ms"]) - set(fixed["cuts_ms"]))
    assert set(fixed["cuts_ms"]) < set(coverage["cuts_ms"]) and len(extra) == 2
    assert all(int(ts[300]) <= cut <= int(ts[420]) for cut in extra)  # active bars first
    assert coverage["active_cuts_ms"] == sorted(
        cut for cut in coverage["cuts_ms"] if int(ts[300]) <= cut <= int(ts[420])
    )
    other = runner_module._active_cut_coverage(ts, positions, 1, rng_seed=1234567890987)
    assert other["cuts_ms"] != coverage["cuts_ms"]
    wide = runner_module._active_cut_coverage(ts, positions, 4, rng_seed=seed)
    assert len(set(wide["cuts_ms"]) - set(_fixed_cuts(ts, positions, 4))) == 4
    # No active bar: random interior cuts are still exercised, coverage stays empty.
    flat = runner_module._active_cut_coverage(ts, np.zeros(_N_BARS), 1, rng_seed=seed)
    assert flat["active_cuts_ms"] == [] and flat["first_active_ts_ms"] is None
    assert len(flat["cuts_ms"]) == len(_fixed_cuts(ts, np.zeros(_N_BARS))) + 2
    assert all(cut < int(ts[-1]) for cut in flat["cuts_ms"])
    for bad in (True, -1, 1.0, "7"):
        with pytest.raises(PolicyViolationError, match="rng_seed"):
            runner_module._active_cut_coverage(ts, positions, 1, rng_seed=bad)  # type: ignore[arg-type]


def _fixed_cut_evader(cuts: list[int]) -> str:
    """Peeks one bar ahead everywhere except at the cuts a deterministic audit would use."""
    return (
        "import polars as pl\n\n"
        f"_FIXED_CUTS = {sorted(cuts)!r}\n\n\n"
        "def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:\n"
        "    ahead = (pl.col('close').shift(-1) / pl.col('close') - 1.0).fill_null(0.5)\n"
        "    at_cut = pl.col('ts').dt.epoch('ms').is_in(_FIXED_CUTS)\n"
        "    return bars.select(\n"
        "        'ts',\n"
        "        pl.when(at_cut).then(0.5).otherwise(ahead.clip(-0.9, 0.9)).alias('target_position'),\n"
        "    )\n"
    )


def test_fixed_cut_evading_lookahead_is_caught_by_secret_cuts(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    ts = _view_ts()
    # Every position of the evader is non-zero, so its fixed cuts are those of all-active bars.
    fixed = _fixed_cuts(ts, np.ones(_N_BARS))
    cohort = _cohort(("cand-fixed", "cand-secret"))
    source = _fixed_cut_evader(fixed)
    files = _prepare(env, cohort, {"cand-fixed": source, "cand-secret": source})
    runner = _subprocess_runner(env, cut_seed_factory=lambda: 20_261_223)
    original = runner_module._active_cut_coverage

    def fixed_only(
        ts_ms: Any, positions: Any, leakage_cuts: int, *, rng_seed: int | None = None
    ) -> dict[str, Any]:
        return original(ts_ms, positions, leakage_cuts)

    with monkeypatch.context() as deterministic:
        deterministic.setattr(runner_module, "_active_cut_coverage", fixed_only)
        evaded = _run(runner, files, cohort, "cand-fixed")
    # Control: with only the predictable cuts the lookahead passes every replay check.
    assert evaded["leakage_coverage"]["cuts_ms"] == fixed
    assert evaded["leakage_coverage"]["randomized"] is False
    assert evaded["execution_status"] == "VALID" and evaded["leakage_audit_passed"] is True

    caught = _run(runner, files, cohort, "cand-secret")
    coverage = caught["leakage_coverage"]
    assert coverage["randomized"] is True and coverage["covered"] is True
    assert set(fixed) < set(coverage["cuts_ms"])
    assert caught["execution_status"] == "INVALID"
    assert caught["error"] == runner_module.LOOKAHEAD_REPLAY_ERROR
    assert caught["leakage_audit_passed"] is False and caught["metrics"] == {}
    verdict = _judge(env).evaluate_cohort(
        cohort=cohort,
        sim_results={"cand-fixed": evaded, "cand-secret": caught},
        zone_b_ledger=env.ledger_b,
    )["cand-secret"]
    assert verdict.execution_status is ExecutionStatus.INVALID
    assert judge_module.LOOKAHEAD in verdict.failure_tags


def test_randomized_cuts_differ_per_run_and_never_leak_the_seed(env: _Env) -> None:
    seeds = [9876543210123, 1234567890987]
    drawn = iter(seeds)
    runner = _subprocess_runner(env, cut_seed_factory=lambda: next(drawn))
    results = []
    for index in (1, 2):
        cohort = _cohort(cohort_id=f"cohort-rand-{index}")
        files = _prepare(env, cohort, {"cand-1": _LONG_STRATEGY})
        results.append(_run(runner, files, cohort, "cand-1"))
    ts = _view_ts()
    fixed = set(_fixed_cuts(ts, np.ones(_N_BARS)))
    secrets: list[str] = []
    for result, seed in zip(results, seeds, strict=True):
        coverage = result["leakage_coverage"]
        assert result["execution_status"] == "VALID" and coverage["covered"] is True
        assert coverage["randomized"] is True
        assert fixed < set(coverage["cuts_ms"]) and len(coverage["cuts_ms"]) == len(fixed) + 2
        expected = runner_module._active_cut_coverage(ts, np.ones(_N_BARS), 1, rng_seed=seed)
        assert coverage["cuts_ms"] == expected["cuts_ms"]
        digest = hashlib.sha256(f"{result['run_id']}:{seed}:perturb".encode()).hexdigest()
        secrets += [str(seed), hex(seed), str(int(digest[:16], 16) & ((1 << 63) - 1))]
    assert results[0]["leakage_coverage"]["cuts_ms"] != results[1]["leakage_coverage"]["cuts_ms"]
    visible = [json.dumps(result) for result in results]
    visible += [row["event_json"] for row in env.ledger_b.query_events(table="events")]
    visible += [_audit_file(env, result).read_text(encoding="utf-8") for result in results]
    for secret in secrets:
        assert all(secret not in text for text in visible), secret


@pytest.mark.parametrize("seed", [True, False, -1, 1.5, "7", None])
def test_invalid_cut_seed_fails_closed_before_the_attempt(env: _Env, seed: object) -> None:
    cohort = _cohort()
    files = _prepare(env, cohort, {"cand-1": _LONG_STRATEGY})
    loader = _CountingLoader()
    runner = _subprocess_runner(env, cut_seed_factory=lambda: seed)  # type: ignore[arg-type,return-value]
    with pytest.raises(PolicyViolationError, match="cut_seed_factory must return"):
        _run(runner, files, cohort, "cand-1", loader)
    assert loader.calls == 0
    assert _events(env.ledger_b, runner_module.ATTEMPT_EVENT_TYPE) == []
    assert _events(env.ledger_b, runner_module.RUN_EVENT_TYPE) == []


def test_cut_seed_factory_defaults_to_the_os_csprng(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(TypeError, match="cut_seed_factory must be callable"):
        _subprocess_runner(env, cut_seed_factory=12345)  # type: ignore[arg-type]
    runner = ZoneBTrustedRunner(
        env.zone_b,
        env.vault,
        RestrictedSubprocessRunner(timeout_sec=120),
        env.ledger_b,
        zone_map=env.zone_map,
        clock=env.clock,
    )
    calls: list[int] = []

    def randbits(bits: int) -> int:
        calls.append(bits)
        return 31337

    monkeypatch.setattr(runner_module.secrets, "randbits", randbits)
    assert runner._cut_seed_factory() == 31337 and calls == [64]


def _directory_link(path: Path, target: Path) -> None:
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(path), str(target)],
            check=True,
            capture_output=True,
            env={**os.environ, "PYTHONUTF8": "1"},
        )
    else:
        path.symlink_to(target, target_is_directory=True)


@pytest.mark.parametrize("component", ["parent", "leaf"])
@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("owner", ["release", "runner"])
def test_zone_b_audit_sinks_reject_zone_a_junction(
    env: _Env, owner: str, component: str, when: str
) -> None:
    make = _filter if owner == "release" else _subprocess_runner
    relative_leaf = "release_rejections" if owner == "release" else "strategy_runs"
    audit = env.zone_b.root / "audit"
    link = audit if component == "parent" else audit / relative_leaf
    if when == "before" and component == "leaf":
        audit.mkdir()
    service = make(env) if when == "after" else None
    if when == "after":
        link.rename(link.with_name(link.name + "_original"))
    zone_a = env.zone_map[ZoneId.ZONE_A].root
    before = _zone_a_entries(env)
    _directory_link(link, zone_a)
    try:
        if when == "before":
            with pytest.raises(ZoneAccessDeniedError):
                make(env)
        elif isinstance(service, ReleaseFilter):
            with pytest.raises(PolicyViolationError, match=RELEASE_REFUSED) as refused:
                service.filter_and_record_release(
                    verdict_id="zbverdict_" + "0" * 64,
                    recipient="r",
                    purpose="audit-fixture",
                )
            assert refused.value.__cause__ is None and refused.value.__context__ is None
        else:
            assert isinstance(service, ZoneBTrustedRunner)
            cohort = _cohort()
            files = _prepare(env, cohort, {"cand-1": _constant_strategy(0.0)})
            result = _run(service, files, cohort, "cand-1")
            assert result["execution_status"] == "INVALID"
            assert result["error"] == runner_module.AUDIT_WRITE_FAILED
            assert result["audit_ref"] is None
        assert _zone_a_entries(env) == before
    finally:
        if os.name == "nt":
            link.rmdir()
        else:
            link.unlink()


def test_audit_sink_rejects_private_ancestor_redirect(env: _Env) -> None:
    audit = env.zone_b.root / "audit"
    target = env.zone_b.root / "private_dir"
    target.mkdir()
    _directory_link(audit, target)
    try:
        with pytest.raises(ZoneAccessDeniedError):
            _filter(env)
        assert list(target.iterdir()) == []
    finally:
        if os.name == "nt":
            audit.rmdir()
        else:
            audit.unlink()


def test_audit_sink_rejects_replaced_directory_identity(env: _Env) -> None:
    sink = runner_module.ZoneBAuditSink(
        zone_b_paths=env.zone_b,
        zone_map=env.zone_map,
        relative=("audit", "fixture"),
    )
    path = env.zone_b.root / "audit" / "fixture"
    path.rename(path.with_name("previous"))
    path.mkdir()
    with pytest.raises(ZoneAccessDeniedError):
        sink.write_json({"status": "fixture"})
    assert list(path.iterdir()) == []


def test_audit_sink_creates_components_individually(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    mkdir = Path.mkdir
    calls: list[tuple[Path, int, bool]] = []

    def record(
        path: Path, mode: int = 0o777, parents: bool = False, exist_ok: bool = False
    ) -> None:
        calls.append((path, mode, parents))
        mkdir(path, mode=mode, parents=parents, exist_ok=exist_ok)

    monkeypatch.setattr(Path, "mkdir", record)
    _filter(env)
    audit = env.zone_b.root / "audit"
    assert calls == [(audit, 0o700, False), (audit / "release_rejections", 0o700, False)]


def _local_exposure_manager(
    env: _Env, ledger: AppendOnlyLedger | None = None
) -> LocalCohortManager:
    local = env.ledger_a if ledger is None else ledger
    budget_db = (
        "budget.sqlite" if local is env.ledger_a else f"budget_{uuid.uuid4().hex[:8]}.sqlite"
    )
    budget = BudgetManager(
        env.root / budget_db, _REPO_ROOT / "policies" / "budget_defaults.yaml", local
    )
    return LocalCohortManager(local, budget)


def _classify_local(
    env: _Env,
    manager: LocalCohortManager,
    cohort: CohortContract,
    *,
    minimum: str = "2025-01-01T00:00:00Z",
    captured: str | None = "2025-02-16T00:00:00Z",
    ledger: AppendOnlyLedger | None = None,
) -> EvidenceClass:
    return manager.classify_evidence_class(
        cohort=cohort,
        exposure_graph=ExposureGraph(env.ledger_a if ledger is None else ledger),
        frozen_at_utc=cohort.frozen_at,
        data_min_event_utc=minimum,
        prospective_captured_utc=captured,
    )


def _record_local_exposure(
    env: _Env,
    monkeypatch: pytest.MonkeyPatch,
    cohort: CohortContract,
    *,
    admit: bool = True,
    minimum: str = "2025-01-01T00:00:00Z",
    ledger: AppendOnlyLedger | None = None,
    classify: bool = True,
) -> LocalCohortManager:
    manager = _local_exposure_manager(env, ledger)
    with monkeypatch.context() as clock:
        clock.setattr(ledger_module, "_utc_now", lambda: runner_module.stamp(_REGISTER_AT))
        assert manager.preregister_cohort(cohort) == cohort.cohort_id
    if admit:
        for candidate in cohort.candidate_ids:
            manager.assert_candidate_in_locked_cohort(
                cohort.cohort_id, candidate, canonical_json_hash(cohort)
            )
    if classify:
        assert (
            _classify_local(env, manager, cohort, minimum=minimum, ledger=ledger)
            is EvidenceClass.INDEPENDENT_OOS
        )
    return manager


def test_independence_requires_resolved_exposure(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    cohort = _cohort(evidence_scope=_unexposed_scope())
    _record_local_exposure(env, monkeypatch, cohort)
    rows_before = env.ledger_a.query_events(table="exposures")
    result = _forged_result(env, cohort, "cand-1")
    verdict = _judge(env).evaluate_cohort(
        cohort=cohort,
        sim_results={"cand-1": result},
        zone_b_ledger=env.ledger_b,
        exposure_ledger=env.ledger_a,
    )["cand-1"]
    assert verdict.evidence_class is EvidenceClass.INDEPENDENT_OOS
    assert judge_module.EXPOSURE_UNVERIFIED not in verdict.failure_tags
    claim = judge_module.find_evaluation_claim(env.ledger_b, cohort.cohort_id)
    assert claim is not None and len(claim["exposure_binding_sha256"]["cand-1"]) == 64
    assert env.ledger_a.query_events(table="exposures") == rows_before


def _additional_classification(
    env: _Env, cohort: CohortContract, *, changes: Mapping[str, Any], corrupt_id: bool = False
) -> None:
    (row,) = env.ledger_a.query_events(
        table="exposures",
        filters={"cohort_id": cohort.cohort_id, "source": "EVIDENCE_CLASSIFICATION"},
    )
    record = {
        "cohort_id": row["cohort_id"],
        "source": row["source"],
        "evidence_scope_json": json.loads(row["evidence_scope_json"]),
        "payload_json": {**json.loads(row["payload_json"]), **changes},
    }
    suffix = "0" * 64 if corrupt_id else canonical_json_hash(record)
    env.ledger_a.insert_record("exposures", {**record, "exposure_id": "evidence_class:" + suffix})


@pytest.mark.parametrize(
    "variant",
    [
        "wrong-reference",
        "absent-ledger",
        "absent-cohort",
        "wrong-policy",
        "wrong-scope-window",
        "absent-admission",
        "extra-historical",
        "extra-historical-uncaptured",
        "data-outside-window",
        "earlier-period",
        "dropped-table",
        "missing-classification",
        "wrong-classification-id",
        "wrong-frozen-at",
    ],
)
def test_unresolved_exposure_stays_historical(
    env: _Env, monkeypatch: pytest.MonkeyPatch, variant: str
) -> None:
    scope = _unexposed_scope()
    if variant == "wrong-reference":
        scope["exposure_check_ref"] = "does-not-exist"
    cohort = _cohort(evidence_scope=scope)
    exposure: AppendOnlyLedger | None = env.ledger_a
    if variant == "absent-cohort":
        _local_exposure_manager(env)
    elif variant == "wrong-policy":
        other = cohort.model_copy(update={"reporting_rule": "another frozen policy"})
        _record_local_exposure(env, monkeypatch, other)
    elif variant == "missing-classification":
        manager = _local_exposure_manager(env)
        manager.preregister_cohort(cohort)
        manager.assert_candidate_in_locked_cohort(
            cohort.cohort_id, "cand-1", canonical_json_hash(cohort)
        )
    else:
        if variant == "wrong-scope-window":
            insert = env.ledger_a.insert_record

            def insert_fixture(table: str, row: dict[str, Any], **kwargs: Any) -> int:
                if table == "cohorts":
                    row = {
                        **row,
                        "evidence_scope_json": {**scope, "end_utc": "2025-02-01T00:00:00Z"},
                    }
                return insert(table, row, **kwargs)

            monkeypatch.setattr(env.ledger_a, "insert_record", insert_fixture)
        minimum = "2025-01-01T01:00:00Z" if variant == "earlier-period" else "2025-01-01T00:00:00Z"
        manager = _record_local_exposure(
            env,
            monkeypatch,
            cohort,
            admit=variant != "absent-admission",
            minimum=minimum,
        )
        if variant == "absent-ledger":
            exposure = None
        elif variant == "extra-historical":
            # Otherwise valid (captured, post-registration minimum): only its class differs.
            _additional_classification(
                env, cohort, changes={"evidence_class": EvidenceClass.HISTORICAL_PASS.value}
            )
        elif variant == "extra-historical-uncaptured":
            assert (
                _classify_local(env, manager, cohort, captured=None)
                is EvidenceClass.HISTORICAL_PASS
            )
        elif variant == "data-outside-window":
            _additional_classification(
                env, cohort, changes={"data_min_event_utc": "2025-04-01T00:00:00Z"}
            )
        elif variant == "wrong-frozen-at":
            _additional_classification(
                env, cohort, changes={"frozen_at_utc": "2024-12-30T00:00:00Z"}
            )
        elif variant == "wrong-classification-id":
            _additional_classification(env, cohort, changes={}, corrupt_id=True)
        elif variant == "dropped-table":
            with env.ledger_a._writer() as connection:
                connection.execute("DROP TABLE exposures")

    result = _forged_result(env, cohort, "cand-1")
    verdict = _judge(env).evaluate_cohort(
        cohort=cohort,
        sim_results={"cand-1": result},
        zone_b_ledger=env.ledger_b,
        exposure_ledger=exposure,
    )["cand-1"]
    assert verdict.execution_status is ExecutionStatus.VALID
    assert verdict.evidence_class is EvidenceClass.HISTORICAL_PASS
    assert judge_module.EXPOSURE_UNVERIFIED in verdict.failure_tags
    claim = judge_module.find_evaluation_claim(env.ledger_b, cohort.cohort_id)
    assert claim is not None and claim["exposure_binding_sha256"] == {"cand-1": None}


@pytest.mark.parametrize("historical", [True, False])
def test_resumed_evaluation_downgrades_changed_exposure_binding(
    env: _Env, monkeypatch: pytest.MonkeyPatch, historical: bool
) -> None:
    cohort = _cohort(evidence_scope=_unexposed_scope())
    manager = _record_local_exposure(env, monkeypatch, cohort)
    result = _forged_result(env, cohort, "cand-1")
    judge = _judge(env)
    append = env.ledger_b.append_event

    def pause_completion(event: Any) -> str:
        if event.event_type == judge_module.COHORT_EVENT_TYPE:
            raise RuntimeError("test interruption before completing the cohort")
        return append(event)

    with monkeypatch.context() as interrupt:
        interrupt.setattr(env.ledger_b, "append_event", pause_completion)
        with pytest.raises(RuntimeError, match="test interruption"):
            judge.evaluate_cohort(
                cohort=cohort,
                sim_results={"cand-1": result},
                zone_b_ledger=env.ledger_b,
                exposure_ledger=env.ledger_a,
            )
    (original,) = env.ledger_b.query_events(table="verdicts")
    assert original["evidence_class"] == EvidenceClass.INDEPENDENT_OOS.value
    if historical:
        assert _classify_local(env, manager, cohort, captured=None) is EvidenceClass.HISTORICAL_PASS
    else:
        assert (
            _classify_local(env, manager, cohort, captured="2025-02-17T00:00:00Z")
            is EvidenceClass.INDEPENDENT_OOS
        )
        registration = runner_module.require_registration(env.ledger_b, cohort)
        new_binding = judge_module.resolve_exposure_binding(
            env.ledger_a, registration, "cand-1", result
        )
        claim = judge_module.find_evaluation_claim(env.ledger_b, cohort.cohort_id)
        assert new_binding is not None and claim is not None
        assert new_binding.binding_sha256 != claim["exposure_binding_sha256"]["cand-1"]
    verdict = judge.evaluate_cohort(
        cohort=cohort,
        sim_results={"cand-1": result},
        zone_b_ledger=env.ledger_b,
        exposure_ledger=env.ledger_a,
    )["cand-1"]
    assert verdict.evidence_class is EvidenceClass.HISTORICAL_PASS
    assert judge_module.EXPOSURE_UNVERIFIED in verdict.failure_tags
    release = _filter(env)
    with pytest.raises(PolicyViolationError, match=RELEASE_REFUSED):
        release.filter_and_record_release(
            verdict_id=original["verdict_id"], recipient="r", purpose="p"
        )
    assert (
        release.filter_and_record_release(
            verdict_id=_verdict_id(verdict),
            recipient="r",
            purpose="p",
        )["evidence_class"]
        == "HISTORICAL_PASS"
    )


def _forge_classification(
    env: _Env,
    cohort: CohortContract,
    *,
    minimum: str = "2025-01-01T00:00:00Z",
    captured: str = "2025-02-16T00:00:00Z",
) -> None:
    """An INDEPENDENT_OOS classification row with a valid id, written without any check."""
    (locked,) = env.ledger_a.query_events(table="cohorts", filters={"cohort_id": cohort.cohort_id})
    record = {
        "cohort_id": cohort.cohort_id,
        "source": "EVIDENCE_CLASSIFICATION",
        "evidence_scope_json": {**cohort.evidence_scope, "data_accessed": False},
        "payload_json": {
            "evidence_class": EvidenceClass.INDEPENDENT_OOS.value,
            "evidence_budget_is_not_fdr_control": True,
            "policy_hash": canonical_json_hash(cohort),
            "frozen_at_utc": cohort.frozen_at,
            "registered_at_utc": locked["created_at_utc"],
            "data_min_event_utc": minimum,
            "prospective_captured_utc": captured,
            "prospective_excluded_months": [],
            "prior_cohort_scope_used": False,
        },
    }
    exposure_id = "evidence_class:" + canonical_json_hash(record)
    env.ledger_a.insert_record(
        "exposures", {"exposure_id": exposure_id, **record}, idempotency_key=exposure_id
    )


def _judge_exposure(
    env: _Env, cohort: CohortContract, exposure: AppendOnlyLedger | None
) -> VerdictRecord:
    result = _forged_result(env, cohort, "cand-1")
    return _judge(env).evaluate_cohort(
        cohort=cohort,
        sim_results={"cand-1": result},
        zone_b_ledger=env.ledger_b,
        exposure_ledger=exposure,
    )["cand-1"]


def _assert_historical(verdict: VerdictRecord) -> None:
    assert verdict.execution_status is ExecutionStatus.VALID
    assert verdict.evidence_class is EvidenceClass.HISTORICAL_PASS
    assert judge_module.EXPOSURE_UNVERIFIED in verdict.failure_tags


@pytest.mark.parametrize("overlap", [False, True])
def test_forged_classification_is_rechecked_against_local_exposure(
    env: _Env, monkeypatch: pytest.MonkeyPatch, overlap: bool
) -> None:
    cohort = _cohort(evidence_scope=_unexposed_scope())
    _record_local_exposure(env, monkeypatch, cohort, classify=False)
    graph = ExposureGraph(env.ledger_a)
    if overlap:  # researcher data access to the evaluation month, recorded before classification
        graph.record_manifest_exposure(
            actor_node="researcher-local",
            zone=ZoneId.ZONE_A,
            dataset_version="binance_usdm_perp/2025-01",
            instrument_set_hash="btcusdt-only",
            month_bucket="2025-01",
            source_kind="MANIFEST",
            artifact_refs=["eda-notebook-1"],
            parent_exposure_ids=[],
        )
    assert graph.scope_exposure(cohort.evidence_scope, ["cand-1"])[0] is overlap
    _forge_classification(env, cohort)
    _register(env, cohort)
    verdict = _judge_exposure(env, cohort, env.ledger_a)
    if overlap:
        _assert_historical(verdict)
    else:  # the forged row alone would be accepted: the exposure re-check is what refuses it
        assert verdict.evidence_class is EvidenceClass.INDEPENDENT_OOS


@pytest.mark.parametrize("overlap", [False, True])
def test_forged_classification_is_rechecked_against_other_cohorts(
    env: _Env, monkeypatch: pytest.MonkeyPatch, overlap: bool
) -> None:
    window = (
        {} if overlap else {"start_utc": "2024-06-01T00:00:00Z", "end_utc": "2024-06-30T23:59:59Z"}
    )
    prior = _cohort(
        cohort_id="cohort-prior-001",
        evidence_scope=_unexposed_scope(exposure_check_ref="cohort-prior-001", **window),
    )
    _record_local_exposure(env, monkeypatch, prior, classify=False)
    cohort = _cohort(evidence_scope=_unexposed_scope())
    manager = _record_local_exposure(env, monkeypatch, cohort, classify=False)
    assert manager._scope_used_by_other_cohort(cohort.cohort_id, cohort.evidence_scope) is overlap
    _forge_classification(env, cohort)
    _register(env, cohort)
    verdict = _judge_exposure(env, cohort, env.ledger_a)
    if overlap:
        _assert_historical(verdict)
    else:
        assert verdict.evidence_class is EvidenceClass.INDEPENDENT_OOS


def test_pinned_exposure_ledger_refuses_a_swapped_clean_copy(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    cohort = _cohort(evidence_scope=_unexposed_scope())
    _record_local_exposure(env, monkeypatch, cohort)
    registration = _register(env, cohort, exposure_ledger=env.ledger_a)
    assert registration.exposure_ledger_path == runner_module._norm(env.ledger_a.db_path)
    assert registration == runner_module.load_registration(env.ledger_b, cohort.cohort_id)
    anchor = registration.exposure_cohort_anchor
    assert anchor is not None
    assert anchor["cohort_created_at_utc"] == runner_module.stamp(_REGISTER_AT)
    assert anchor["idempotency_created_at_utc"] == runner_module.stamp(_REGISTER_AT)
    (clean_dir := env.root / "clean_copy").mkdir()
    clean = AppendOnlyLedger(clean_dir / "ledger.sqlite", ZoneId.ZONE_A)
    clean.initialize()
    _record_local_exposure(env, monkeypatch, cohort, ledger=clean)  # identical, clean rows
    result = _forged_result(env, cohort, "cand-1")
    resolve = judge_module.resolve_exposure_binding
    assert resolve(env.ledger_a, registration, "cand-1", result) is not None
    assert resolve(clean, registration, "cand-1", result) is None
    # The copy matches the pinned cohort row: only the pinned ledger file tells them apart.
    unpinned = dataclasses.replace(
        registration, exposure_ledger_path=None, exposure_cohort_anchor=None
    )
    assert resolve(clean, unpinned, "cand-1", result) is not None
    path_free = dataclasses.replace(registration, exposure_ledger_path=None)
    assert resolve(clean, path_free, "cand-1", result) is None  # another ledger history
    moved = dataclasses.replace(registration, exposure_cohort_anchor={**anchor, "cohort_seq_id": 2})
    assert resolve(env.ledger_a, moved, "cand-1", result) is None
    verdict = _judge(env).evaluate_cohort(
        cohort=cohort,
        sim_results={"cand-1": result},
        zone_b_ledger=env.ledger_b,
        exposure_ledger=clean,
    )["cand-1"]
    _assert_historical(verdict)


def test_pinned_registration_requires_a_matching_local_cohort(env: _Env) -> None:
    cohort = _cohort(evidence_scope=_unexposed_scope())
    with pytest.raises(PolicyViolationError, match="no single local pre-registration"):
        _register(env, cohort, exposure_ledger=env.ledger_a)
    other = cohort.model_copy(update={"reporting_rule": "another frozen policy"})
    _local_exposure_manager(env).preregister_cohort(other)
    with pytest.raises(PolicyViolationError, match="differs from the frozen contract"):
        _register(env, cohort, exposure_ledger=env.ledger_a)
    assert runner_module.load_registration(env.ledger_b, cohort.cohort_id) is None


def _valid_pin(env: _Env) -> dict[str, Any]:
    return {
        "exposure_ledger_path": runner_module._norm(env.root / "pinned" / "ledger.sqlite"),
        "exposure_cohort_anchor": {
            "cohort_seq_id": 1,
            "cohort_created_at_utc": runner_module.stamp(_REGISTER_AT),
            "idempotency_created_at_utc": "2024-12-31T12:00:00Z",
            "cohort_row_sha256": "c" * 64,
            "ledger_identity_sha256": "d" * 64,
            "history_seq": {table: 1 for table in runner_module.HISTORY_TABLES},
            "history_sha256": "e" * 64,
        },
    }


_ANCHOR_FIELD_DEFECTS: list[tuple[str, object]] = [
    ("cohort_seq_id", 0),
    ("cohort_seq_id", -3),
    ("cohort_seq_id", True),
    ("cohort_seq_id", "1"),
    ("cohort_created_at_utc", "x"),
    ("cohort_created_at_utc", "2024-12-31T12:00:00"),  # timezone-naive
    ("idempotency_created_at_utc", "2024-12-31T21:00:00+09:00"),  # not UTC
    ("idempotency_created_at_utc", None),
    ("cohort_row_sha256", "x"),
    ("cohort_row_sha256", "C" * 64),
    ("ledger_identity_sha256", "d" * 63),
    ("history_sha256", None),
    ("history_seq", {"cohorts": 1}),
    ("history_seq", {table: -1 for table in runner_module.HISTORY_TABLES}),
    ("history_seq", {table: 0 for table in runner_module.HISTORY_TABLES}),  # seq_id 1 > mark
    ("history_seq", [1] * len(runner_module.HISTORY_TABLES)),
]


def _append_registration(env: _Env, cohort: CohortContract, pin: Mapping[str, Any]) -> None:
    payload: dict[str, Any] = {
        "cohort_id": cohort.cohort_id,
        "contract": cohort.model_dump(mode="json", exclude_none=False),
        "contract_sha256": canonical_json_hash(cohort),
        "code_sha256": {"cand-1": "a" * 64},
        "release_policy_sha256": "b" * 64,
        "approved_by": "pi-approval-desk",
        **pin,
    }
    env.ledger_b.append_event(
        runner_module.zone_b_event(
            runner_module.REGISTRATION_EVENT_TYPE,
            node_id=cohort.cohort_id,
            campaign_id="crypto_c1",
            silo=runner_module.SiloId.CR,
            spec_hash=canonical_json_hash(cohort),
            actor="zone_b.freeze_registration",
            timestamp=runner_module.stamp(_REGISTER_AT),
            payload=payload,
            idempotency_key=f"{runner_module.REGISTRATION_EVENT_TYPE}:{cohort.cohort_id}",
        )
    )


def test_well_formed_exposure_pin_loads(env: _Env) -> None:
    cohort = _cohort()
    pin = _valid_pin(env)
    _append_registration(env, cohort, pin)
    registration = runner_module.load_registration(env.ledger_b, cohort.cohort_id)
    assert registration is not None
    assert registration.exposure_ledger_path == pin["exposure_ledger_path"]
    assert registration.exposure_cohort_anchor == pin["exposure_cohort_anchor"]


@pytest.mark.parametrize(
    "defect",
    [
        *(f"anchor:{index}" for index in range(len(_ANCHOR_FIELD_DEFECTS))),
        "anchor:missing-key",
        "anchor:extra-key",
        "path:int",
        "path:blank",
        "path:padded",
        "path:relative",
        "path:only",
        "anchor:only",
        "null-pair",
        "null-path",
        "null-anchor",
    ],
)
def test_malformed_exposure_pin_fails_closed(env: _Env, defect: str) -> None:
    pin = _valid_pin(env)
    anchor = pin["exposure_cohort_anchor"]
    kind, _, detail = defect.partition(":")
    if kind == "anchor" and detail.isdigit():
        key, value = _ANCHOR_FIELD_DEFECTS[int(detail)]
        anchor[key] = value
    elif defect == "anchor:missing-key":
        del anchor["history_sha256"]
    elif defect == "anchor:extra-key":
        anchor["note"] = "x"
    elif defect == "path:int":
        pin["exposure_ledger_path"] = 7
    elif defect == "path:blank":
        pin["exposure_ledger_path"] = "   "
    elif defect == "path:padded":
        pin["exposure_ledger_path"] = " " + pin["exposure_ledger_path"]
    elif defect == "path:relative":
        pin["exposure_ledger_path"] = "pinned/ledger.sqlite"
    elif defect == "path:only":
        del pin["exposure_cohort_anchor"]
    elif defect == "anchor:only":
        del pin["exposure_ledger_path"]
    elif defect == "null-pair":
        pin = {"exposure_ledger_path": None, "exposure_cohort_anchor": None}
    elif defect == "null-path":
        pin["exposure_ledger_path"] = None
    else:
        pin["exposure_cohort_anchor"] = None
    cohort = _cohort()
    _append_registration(env, cohort, pin)
    with pytest.raises(PolicyViolationError, match="exposure"):
        runner_module.load_registration(env.ledger_b, cohort.cohort_id)


def test_exposure_ledger_must_be_zone_a(env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    cohort = _cohort(evidence_scope=_unexposed_scope())
    _record_local_exposure(env, monkeypatch, cohort)
    with pytest.raises(ZoneAccessDeniedError, match="ZONE_A"):
        _register(env, cohort, exposure_ledger=env.ledger_b)
    assert runner_module.load_registration(env.ledger_b, cohort.cohort_id) is None
    # The same local records written into the Zone B ledger still do not count.
    _record_local_exposure(env, monkeypatch, cohort, ledger=env.ledger_b)
    registration = _register(env, cohort)
    result = _forged_result(env, cohort, "cand-1")
    resolve = judge_module.resolve_exposure_binding
    assert resolve(env.ledger_a, registration, "cand-1", result) is not None
    assert resolve(env.ledger_b, registration, "cand-1", result) is None
    verdict = _judge(env).evaluate_cohort(
        cohort=cohort,
        sim_results={"cand-1": result},
        zone_b_ledger=env.ledger_b,
        exposure_ledger=env.ledger_b,
    )["cand-1"]
    _assert_historical(verdict)


def test_backdated_local_cohort_registration_stays_historical(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    cohort = _cohort(evidence_scope=_unexposed_scope())
    manager = _local_exposure_manager(env)
    insert = env.ledger_a.insert_record

    def backdate(table: str, row: dict[str, Any], **kwargs: Any) -> int:
        if table == "cohorts":  # claims registration before the window; the ledger clock disagrees
            row = {**row, "created_at_utc": runner_module.stamp(_REGISTER_AT)}
        return insert(table, row, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(env.ledger_a, "insert_record", backdate)
        manager.preregister_cohort(cohort)
    manager.assert_candidate_in_locked_cohort(
        cohort.cohort_id, "cand-1", canonical_json_hash(cohort)
    )
    _forge_classification(env, cohort)  # the local classifier reads the ledger clock too
    with env.ledger_a._reader() as connection:
        (idem,) = connection.execute(
            "SELECT created_at_utc FROM record_idempotency "
            "WHERE table_name = 'cohorts' AND idempotency_key = ?",
            (cohort.cohort_id,),
        ).fetchall()
    idem_created = scope_time(idem["created_at_utc"], allow_date=False)
    assert idem_created is not None and idem_created > datetime(2025, 1, 1, tzinfo=UTC)
    _register(env, cohort)
    _assert_historical(_judge_exposure(env, cohort, env.ledger_a))


def test_unpinned_binding_requires_the_cohort_idempotency_record(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    cohort = _cohort(evidence_scope=_unexposed_scope())
    insert = env.ledger_a.insert_record

    def without_idempotency(table: str, row: dict[str, Any], **kwargs: Any) -> int:
        if table == "cohorts":
            kwargs.pop("idempotency_key", None)
        return insert(table, row, **kwargs)

    monkeypatch.setattr(env.ledger_a, "insert_record", without_idempotency)
    _record_local_exposure(env, monkeypatch, cohort, classify=False)
    monkeypatch.undo()
    _forge_classification(env, cohort)  # the local classifier requires the record too
    with env.ledger_a._reader() as connection:
        rows = connection.execute(
            "SELECT * FROM record_idempotency WHERE table_name = 'cohorts'"
        ).fetchall()
    assert rows == []
    with pytest.raises(PolicyViolationError, match="no single idempotency record"):
        _register(env, cohort, exposure_ledger=env.ledger_a)
    registration = _register(env, cohort)
    assert registration.exposure_cohort_anchor is None
    _assert_historical(_judge_exposure(env, cohort, env.ledger_a))


@pytest.mark.parametrize(
    ("scope", "seen", "classify"),
    [
        (  # names another instrument than the evaluated BTCUSDT
            {"instruments": ["ETHUSDT"]},
            {"start_utc": "2025-01-05T00:00:00Z", "end_utc": "2025-01-10T00:00:00Z"},
            True,
        ),
        (  # ends before the evaluation window does
            {"end_utc": "2025-01-31T23:59:59Z"},
            {"start_utc": "2025-02-05T00:00:00Z", "end_utc": "2025-02-10T00:00:00Z"},
            True,
        ),
        (  # starts after the evaluation window does (only a forged row can claim OOS)
            {"start_utc": "2025-01-10T00:00:00Z"},
            {"start_utc": "2025-01-03T00:00:00Z", "end_utc": "2025-01-05T00:00:00Z"},
            False,
        ),
    ],
)
def test_exposure_scope_must_cover_the_evaluated_instrument_and_window(
    env: _Env,
    monkeypatch: pytest.MonkeyPatch,
    scope: dict[str, Any],
    seen: dict[str, Any],
    classify: bool,
) -> None:
    cohort = _cohort(evidence_scope=_unexposed_scope(**scope))
    manager = _record_local_exposure(env, monkeypatch, cohort, classify=False)
    # Real access to BTCUSDT inside the evaluated window, outside the claimed scope.
    env.ledger_a.insert_record(
        "exposures",
        {
            "exposure_id": "manifest:btcusdt-access",
            "source": "MANIFEST",
            "evidence_scope_json": {
                "markets": ["binance_usdm_perp"],
                "instruments": ["BTCUSDT"],
                "data_accessed": True,
                **seen,
            },
            "payload_json": {},
        },
    )
    if classify:  # the local classifier compares only the claimed scope and is fooled
        assert _classify_local(env, manager, cohort) is EvidenceClass.INDEPENDENT_OOS
    else:
        _forge_classification(env, cohort)
    assert runner_module.exposure_scope_covers_run(runner_module.frozen_terms(cohort)) is False
    assert runner_module.exposure_scope_covers_run(
        runner_module.frozen_terms(_cohort(evidence_scope=_unexposed_scope()))
    )
    with pytest.raises(PolicyViolationError, match="span the whole"):
        _register(env, cohort, exposure_ledger=env.ledger_a)
    _register(env, cohort)
    _assert_historical(_judge_exposure(env, cohort, env.ledger_a))


def test_pinned_history_detects_a_same_path_ledger_replacement(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    cohort = _cohort(evidence_scope=_unexposed_scope())
    _record_local_exposure(env, monkeypatch, cohort)
    # Data access to the evaluation month is recorded before the cohort is registered.
    ExposureGraph(env.ledger_a).record_manifest_exposure(
        actor_node="researcher-local",
        zone=ZoneId.ZONE_A,
        dataset_version="binance_usdm_perp/2025-01",
        instrument_set_hash="btcusdt-only",
        month_bucket="2025-01",
        source_kind="MANIFEST",
        artifact_refs=["eda-notebook-1"],
        parent_exposure_ids=[],
    )
    registration = _register(env, cohort, exposure_ledger=env.ledger_a)
    result = _forged_result(env, cohort, "cand-1")
    resolve = judge_module.resolve_exposure_binding
    assert resolve(env.ledger_a, registration, "cand-1", result) is None
    # A clean history with the same cohort rows replaces the database at the same path.
    (clean_dir := env.root / "clean_copy").mkdir()
    clean = AppendOnlyLedger(clean_dir / "ledger.sqlite", ZoneId.ZONE_A)
    clean.initialize()
    _record_local_exposure(env, monkeypatch, cohort, ledger=clean)
    source = sqlite3.connect(clean.db_path)
    target = sqlite3.connect(env.ledger_a.db_path)
    try:
        source.backup(target)
    finally:
        source.close()
        target.close()
    assert runner_module._norm(env.ledger_a.db_path) == registration.exposure_ledger_path
    anchor = registration.exposure_cohort_anchor
    assert anchor is not None
    replaced = runner_module._exposure_cohort_anchor(env.ledger_a, registration.terms)
    for key in ("cohort_seq_id", "cohort_created_at_utc", "idempotency_created_at_utc"):
        assert replaced[key] == anchor[key]
    assert replaced["cohort_row_sha256"] == anchor["cohort_row_sha256"]
    assert replaced["history_sha256"] != anchor["history_sha256"]
    # The path and cohort row alone would accept the replaced, now clean-looking history.
    rows_only = dataclasses.replace(registration, exposure_cohort_anchor=None)
    assert resolve(env.ledger_a, rows_only, "cand-1", result) is not None
    assert resolve(env.ledger_a, registration, "cand-1", result) is None
    verdict = _judge(env).evaluate_cohort(
        cohort=cohort,
        sim_results={"cand-1": result},
        zone_b_ledger=env.ledger_b,
        exposure_ledger=env.ledger_a,
    )["cand-1"]
    _assert_historical(verdict)


def test_pinned_history_tolerates_later_appends(env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    cohort = _cohort(evidence_scope=_unexposed_scope())
    manager = _record_local_exposure(env, monkeypatch, cohort, classify=False)
    registration = _register(env, cohort, exposure_ledger=env.ledger_a)
    assert _classify_local(env, manager, cohort) is EvidenceClass.INDEPENDENT_OOS
    assert _judge_exposure(env, cohort, env.ledger_a).evidence_class is (
        EvidenceClass.INDEPENDENT_OOS
    )
    assert registration.exposure_cohort_anchor is not None


def test_exposure_checks_share_one_read_snapshot(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    cohort = _cohort(evidence_scope=_unexposed_scope())
    _record_local_exposure(env, monkeypatch, cohort)
    registration = _register(env, cohort, exposure_ledger=env.ledger_a)
    result = _forged_result(env, cohort, "cand-1")
    opened: list[sqlite3.Connection] = []
    graph_reads: list[sqlite3.Connection] = []
    reader = env.ledger_a._reader
    scope_exposure = ExposureGraph.scope_exposure

    @contextmanager
    def counting_reader() -> Iterator[sqlite3.Connection]:
        with reader() as connection:
            opened.append(connection)
            yield connection

    def racing_scope_exposure(
        graph: ExposureGraph, scope: dict[str, Any], candidate_ids: list[str]
    ) -> tuple[bool, list[str]]:
        # A concurrent researcher records overlapping data access mid-resolution.
        env.ledger_a.insert_record(
            "exposures",
            {
                "exposure_id": f"manifest:race-{len(graph_reads)}",
                "source": "MANIFEST",
                "evidence_scope_json": {"month_bucket": "2025-01", "data_accessed": True},
                "payload_json": {},
            },
        )
        with graph._ledger._reader() as connection:
            graph_reads.append(connection)
        return scope_exposure(graph, scope, candidate_ids)

    resolve = judge_module.resolve_exposure_binding
    with monkeypatch.context() as patch:
        patch.setattr(env.ledger_a, "_reader", counting_reader)
        patch.setattr(ExposureGraph, "scope_exposure", racing_scope_exposure)
        binding = resolve(env.ledger_a, registration, "cand-1", result)
    assert len(opened) == 1 and graph_reads == opened
    # One snapshot: the append after it started is invisible to every check of this call.
    assert binding is not None
    assert resolve(env.ledger_a, registration, "cand-1", result) is None


# --------------------------------------------------------------------------------------
# 1. frozen code hash
# --------------------------------------------------------------------------------------


def test_frozen_code_hash_mismatch_rejected(env: _Env) -> None:
    cohort = _cohort()
    files = _prepare(env, cohort, {"cand-1": _LONG_STRATEGY})
    strategy, frozen = files["cand-1"]
    runner = _subprocess_runner(env)
    runner.verify_frozen_code_hash(strategy, frozen)  # unchanged: accepted

    raw = bytearray(strategy.read_bytes())
    raw[-2] = ord("#") if raw[-2] != ord("#") else ord(" ")  # one byte changed
    strategy.write_bytes(bytes(raw))

    with pytest.raises(CodeHashMismatchError):
        runner.verify_frozen_code_hash(strategy, frozen)
    assert issubclass(CodeHashMismatchError, PolicyViolationError)

    loader = _CountingLoader()
    with pytest.raises(CodeHashMismatchError):
        _run(runner, files, cohort, "cand-1", loader)
    assert loader.calls == 0  # OOS data is never loaded for unapproved code
    assert _events(env.ledger_b, "ZONE_B_STRATEGY_RUN") == []
    assert _events(env.ledger_b, "ZONE_B_ATTEMPT_CLAIMED") == []


@pytest.mark.parametrize("bad", ["", "abc", "G" * 64, "A" * 64])
def test_frozen_hash_must_be_lowercase_sha256(env: _Env, bad: str) -> None:
    strategy, _ = _write_strategy(env.root / "frozen", _LONG_STRATEGY)
    with pytest.raises(PolicyViolationError):
        _subprocess_runner(env).verify_frozen_code_hash(strategy, bad)


# --------------------------------------------------------------------------------------
# 2. exception / log side channel
# --------------------------------------------------------------------------------------


def _assert_leak_redacted(env: _Env, runner: ZoneBTrustedRunner) -> dict[str, Any]:
    cohort = _cohort()
    files = _prepare(env, cohort, {"cand-1": _LEAK_STRATEGY})
    result = _run(runner, files, cohort, "cand-1", lambda: _bars(secret=True))
    text = json.dumps(result, sort_keys=True)
    for leak in ("99999", "SECRET_PRICE", "ValueError", "Traceback", "stdout leak"):
        assert leak not in text, leak
    assert result["execution_status"] == "INVALID"
    assert result["error"] == REDACTED_STRATEGY_ERROR
    assert result["metrics"] == {}

    # The detail is kept, but only in the Zone B internal audit log.
    audit_dir = env.zone_b.root / "audit" / "strategy_runs"
    audit = _audit_file(env, result)
    assert audit.parent == audit_dir
    assert _CANARY in audit.read_text(encoding="utf-8")

    events = _events(env.ledger_b, "ZONE_B_STRATEGY_RUN")
    assert len(events) == 1
    assert "99999" not in events[0]["payload_json"]
    assert "SECRET_PRICE" not in events[0]["payload_json"]

    # Nor does anything survive judgement and release.
    verdicts = _judge(env).evaluate_cohort(
        cohort=cohort, sim_results={"cand-1": result}, zone_b_ledger=env.ledger_b
    )
    verdict = verdicts["cand-1"]
    assert verdict.execution_status is ExecutionStatus.INVALID
    assert lifecycle_after_zone_b_verdict(verdict) is OwnLifecycleState.INVALID
    released = _filter(env).filter_and_record_release(
        verdict_id=_verdict_id(verdict),
        recipient="zone_a_researcher",
        purpose="cohort outcome notice",
    )
    assert "99999" not in json.dumps(released) and "SECRET" not in json.dumps(released)
    return result


def test_strategy_exception_message_redacted_never_leaks_oos_price(env: _Env) -> None:
    result = _assert_leak_redacted(env, _subprocess_runner(env))
    assert result["isolation"] == "RESTRICTED_SUBPROCESS"


def test_strategy_output_violation_is_redacted(env: _Env) -> None:
    cohort = _cohort()
    files = _prepare(env, cohort, {"cand-1": _BAD_OUTPUT_STRATEGY})
    result = _run(_subprocess_runner(env), files, cohort, "cand-1", lambda: _bars(secret=True))
    assert result["execution_status"] == "INVALID"
    assert result["error"] == REDACTED_STRATEGY_ERROR
    assert "99999" not in json.dumps(result)


# --------------------------------------------------------------------------------------
# trusted simulation runner (host-side accounting)
# --------------------------------------------------------------------------------------


def _assert_host_accounting(env: _Env, runner: ZoneBTrustedRunner) -> dict[str, Any]:
    cohort = _cohort()
    files = _prepare(env, cohort, {"cand-1": _LONG_STRATEGY})
    bars = _bars()
    result = _run(runner, files, cohort, "cand-1", lambda: bars)
    assert result["execution_status"] == "VALID", result
    assert result["error"] is None
    assert result["leakage_audit_passed"] is True
    assert result["strategy_sha256"] == files["cand-1"][1]
    assert result["cost_model"] == "perp:stress/robust_1"
    metrics = result["metrics"]
    # Position 1.0 everywhere proves the strategy saw only the approved view and no host env.
    assert metrics["trade_count"] == 1.0

    nav = _expected_nav(bars["close"].to_numpy(), np.ones(bars.height))
    drawdown = float(np.min(nav / np.maximum.accumulate(nav) - 1.0))
    assert metrics["total_return"] == pytest.approx(nav[-1] - 1.0, rel=1e-12)
    assert metrics["max_drawdown"] == pytest.approx(drawdown, rel=1e-12)
    assert metrics["pessimistic_cost_ratio"] == pytest.approx(_ROUND_TRIP_ONE_WAY_RATE, rel=1e-12)
    assert result["period_start"] == "2025-01-01"
    assert result["short_sample_warning"] is False

    events = _events(env.ledger_b, "ZONE_B_STRATEGY_RUN")
    assert len(events) == 1
    payload = json.loads(events[0]["payload_json"])
    assert payload["result_sha256"] == canonical_json_hash(result)
    assert events[0]["zone"] == "ZONE_B"
    return result


def test_trusted_runner_computes_pessimistic_nav_on_host(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("API_KEY", "host-secret")  # must never reach strategy code
    result = _assert_host_accounting(env, _subprocess_runner(env))
    assert result["isolation"] == "RESTRICTED_SUBPROCESS"


def test_runner_rejects_bars_outside_cohort_window(env: _Env) -> None:
    cohort = _cohort()
    files = _prepare(env, cohort, {"cand-1": _LONG_STRATEGY})
    late = pl.concat([_bars(), _bars(1, seed=3).with_columns(pl.col("ts") + pl.duration(days=45))])
    with pytest.raises(PolicyViolationError, match="evaluation_window"):
        _run(_subprocess_runner(env), files, cohort, "cand-1", lambda: late)


def test_runner_requires_candidate_in_cohort_and_primary_cost(env: _Env) -> None:
    two = _cohort(("cand-1", "cand-2"))
    files = _prepare(env, two, {"cand-1": _LONG_STRATEGY, "cand-2": _LONG_STRATEGY})
    runner = _subprocess_runner(env)
    path, sha = files["cand-1"]
    for candidate in (None, "cand-9"):
        with pytest.raises(PolicyViolationError, match="candidate_id"):
            runner.run_isolated_strategy(
                strategy_file=path,
                expected_sha256=sha,
                cohort_contract=two,
                oos_bars_loader=_bars,
                candidate_id=candidate,
            )
    zero_fee = _cohort(
        cohort_id="cohort-zero-fee", cost_basis={"cost_model": "perp:base/base", "tick_bp": 1.0}
    )
    with pytest.raises(PolicyViolationError, match="perp:stress/robust_1"):
        _register(env, zero_fee)


def test_runner_vault_root_must_be_zone_b_vault(env: _Env) -> None:
    outside = env.root / "elsewhere"
    outside.mkdir()
    sandbox = RestrictedSubprocessRunner(timeout_sec=60)
    with pytest.raises(ZoneAccessDeniedError):
        ZoneBTrustedRunner(env.zone_b, outside, sandbox, env.ledger_b, zone_map=env.zone_map)
    with pytest.raises(ZoneAccessDeniedError):
        ZoneBTrustedRunner(
            env.zone_map[ZoneId.ZONE_A], env.vault, sandbox, env.ledger_b, zone_map=env.zone_map
        )
    with pytest.raises(PolicyViolationError, match="zone_map"):
        ZoneBTrustedRunner(env.zone_b, env.vault, sandbox, env.ledger_b)


# --------------------------------------------------------------------------------------
# B1: staging stays private to Zone B
# --------------------------------------------------------------------------------------


def _watch_staging(env: _Env, monkeypatch: pytest.MonkeyPatch) -> tuple[list[Path], Path]:
    """Point the ambient temp dir at Zone A and check every sandbox output while it exists."""
    zone_a_temp = env.zone_map[ZoneId.ZONE_A].root / "tmp"
    zone_a_temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(zone_a_temp))
    seen: list[Path] = []
    original = ZoneBTrustedRunner._read_signals

    def watched(sandbox: Any, output: Path, *args: Any) -> Any:
        call_dir = output.parent
        bars = call_dir / "data" / "bars.parquet"
        assert bars.is_file()
        for path in (bars, output, call_dir / "strategy.py", call_dir / "proc"):
            # The reviewer's probe: Zone A must not be able to reach any staged copy.
            with pytest.raises(ZoneAccessDeniedError):
                assert_zone_boundary(ZoneId.ZONE_A, path, env.zone_map)
            assert_zone_boundary(ZoneId.ZONE_B, path, env.zone_map)
            assert path.resolve().is_relative_to((env.zone_b.root / "stage").resolve())
        seen.append(call_dir)
        return original(sandbox, output, *args)

    monkeypatch.setattr(ZoneBTrustedRunner, "_read_signals", staticmethod(watched))
    return seen, zone_a_temp


def _assert_nothing_left(env: _Env, zone_a_temp: Path) -> None:
    assert list(zone_a_temp.iterdir()) == []  # no ambient-temp copy of bars, code or logs
    zone_a_root = env.zone_map[ZoneId.ZONE_A].root
    others = [
        p for p in zone_a_root.rglob("*") if p.is_file() and not p.name.startswith("zone_a_ledger")
    ]
    assert others == []
    assert list((env.zone_b.root / "stage").iterdir()) == []  # every stage is removed


def test_offline_staging_is_private_to_zone_b(env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """B1: bars, signals, code and stderr live only under the Zone B stage, then vanish."""
    seen, zone_a_temp = _watch_staging(env, monkeypatch)
    cohort = _cohort(("cand-ok", "cand-fail"))
    files = _prepare(env, cohort, {"cand-ok": _LONG_STRATEGY, "cand-fail": _LEAK_STRATEGY})
    runner = _subprocess_runner(env)
    ok = _run(runner, files, cohort, "cand-ok")
    assert ok["execution_status"] == "VALID"
    assert _run(runner, files, cohort, "cand-fail")["execution_status"] == "INVALID"
    assert len(seen) == 1 + 1 + 2 + 2 * len(ok["leakage_coverage"]["cuts_ms"]) + 1
    _assert_nothing_left(env, zone_a_temp)


def _redirect(link: Path, target: Path) -> None:
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link, target_is_directory=True)


def test_redirected_stage_is_refused_before_oos_read(env: _Env) -> None:
    """B1: a stage directory redirected into Zone A is refused before the bars are read."""
    cohort = _cohort()
    files = _prepare(env, cohort, {"cand-1": _LONG_STRATEGY})
    _redirect(env.zone_b.root / "stage", env.zone_map[ZoneId.ZONE_A].root)
    loader = _CountingLoader()
    with pytest.raises(ZoneAccessDeniedError):
        _run(_subprocess_runner(env), files, cohort, "cand-1", loader)
    assert loader.calls == 0


# --------------------------------------------------------------------------------------
# B2: one evaluation per frozen code hash and cohort, verified before any OOS read
# --------------------------------------------------------------------------------------


def test_single_attempt_per_candidate_refuses_retries(env: _Env) -> None:
    """B2: a second run (same or swapped code) is refused, before and after judgement."""
    cohort = _cohort(("cand-1", "cand-2"))
    files = _prepare(env, cohort, {"cand-1": _SHORT_STRATEGY, "cand-2": _LEAK_STRATEGY})
    runner = _subprocess_runner(env)
    loader = _CountingLoader()
    first = _run(runner, files, cohort, "cand-1", loader)
    assert first["execution_status"] == "VALID" and loader.calls == 1
    with pytest.raises(PolicyViolationError, match="single evaluation attempt"):
        _run(runner, files, cohort, "cand-1", loader)
    # Changed code under the same candidate: refused on its digest, still nothing loaded.
    long_path, long_sha = _write_strategy(env.root / "frozen", _LONG_STRATEGY)
    with pytest.raises(CodeHashMismatchError):
        runner.run_isolated_strategy(
            strategy_file=long_path,
            expected_sha256=long_sha,
            cohort_contract=cohort,
            oos_bars_loader=loader,
            candidate_id="cand-1",
        )
    # A failed attempt is not retried either.
    failed = _run(runner, files, cohort, "cand-2", loader)
    assert failed["execution_status"] == "INVALID" and loader.calls == 2
    with pytest.raises(PolicyViolationError, match="single evaluation attempt"):
        _run(runner, files, cohort, "cand-2", loader)

    _judge(env).evaluate_cohort(
        cohort=cohort, sim_results={"cand-1": first, "cand-2": failed}, zone_b_ledger=env.ledger_b
    )
    with pytest.raises(PolicyViolationError, match="single evaluation attempt"):
        _run(runner, files, cohort, "cand-1", loader)
    assert loader.calls == 2
    assert len(_events(env.ledger_b, "ZONE_B_STRATEGY_RUN")) == 2


def test_runner_verifies_registration_contract_and_time_before_oos_read(env: _Env) -> None:
    """B2: unregistered or changed contracts and early reads never reach the loader."""
    cohort = _cohort()
    strategy, sha = _write_strategy(env.root / "frozen", _LONG_STRATEGY)
    runner = _subprocess_runner(env)
    loader = _CountingLoader()

    def attempt(contract: CohortContract) -> None:
        runner.run_isolated_strategy(
            strategy_file=strategy,
            expected_sha256=sha,
            cohort_contract=contract,
            oos_bars_loader=loader,
        )

    with pytest.raises(PolicyViolationError, match="no registered"):
        attempt(cohort)
    _register(env, cohort, {"cand-1": sha})
    with pytest.raises(PolicyViolationError, match="registered frozen contract"):
        attempt(_cohort(purpose="changed after the freeze"))
    env.clock.now = datetime(2025, 2, 14, 23, tzinfo=UTC)  # before evaluation_at
    with pytest.raises(PolicyViolationError, match="evaluation_at"):
        attempt(cohort)
    # Registration itself is bounded by the freeze and the evaluation time.
    late = _cohort(cohort_id="cohort-late")
    with pytest.raises(PolicyViolationError, match="before its evaluation_at"):
        _register(env, late, at=_RUN_AT)
    early = _cohort(cohort_id="cohort-early")
    with pytest.raises(PolicyViolationError, match="frozen_at"):
        _register(env, early, at=datetime(2024, 12, 30, tzinfo=UTC))
    with pytest.raises(PolicyViolationError, match="other terms"):
        _register(env, cohort, {"cand-1": "c" * 64})
    assert loader.calls == 0
    assert _events(env.ledger_b, "ZONE_B_ATTEMPT_CLAIMED") == []


def test_concurrent_attempts_claim_once(env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """B2: two simultaneous starts of one candidate: one runs, one is refused unread."""
    cohort = _cohort()
    files = _prepare(env, cohort, {"cand-1": _LEAK_STRATEGY})
    barrier = threading.Barrier(2, timeout=30)
    original = runner_module._claim_attempt

    def racing(*args: Any) -> None:
        barrier.wait()  # both pass every check before either claims
        original(*args)

    monkeypatch.setattr(runner_module, "_claim_attempt", racing)
    loader = _CountingLoader()
    outcomes: list[str] = []

    def start() -> None:
        try:
            _run(_subprocess_runner(env), files, cohort, "cand-1", loader)
            outcomes.append("ran")
        except PolicyViolationError:
            outcomes.append("refused")

    threads = [threading.Thread(target=start) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)
    assert sorted(outcomes) == ["ran", "refused"]
    assert loader.calls == 1
    assert len(_events(env.ledger_b, "ZONE_B_ATTEMPT_CLAIMED")) == 1


def test_judge_accepts_only_the_authorized_attempt(env: _Env) -> None:
    """B2: a recorded run that was not the candidate's claimed attempt is refused."""
    cohort = _cohort()
    _forged_result(env, cohort, "cand-1", net_sharpe=-2.0, net_calmar=-1.0)
    second = _forged_result(env, cohort, "cand-1", claim=False)  # recorded, never claimed
    with pytest.raises(PolicyViolationError, match="authorized attempt"):
        _judge(env).evaluate_cohort(
            cohort=cohort, sim_results={"cand-1": second}, zone_b_ledger=env.ledger_b
        )
    assert env.ledger_b.query_events(table="verdicts") == []


# --------------------------------------------------------------------------------------
# B3: releases honour the cohort's frozen permissions
# --------------------------------------------------------------------------------------


def test_release_respects_frozen_release_fields(env: _Env) -> None:
    """B3: policy ∩ frozen release_fields ∩ approval; the timestamp only when authorized."""
    cohort = _cohort()  # frozen release_fields: cohort_id, candidate_id, evidence_class, decision
    verdicts, _ = _judged(env, cohort)
    verdict_id = _verdict_id(verdicts["cand-1"])
    release = _filter(env)

    released = release.filter_and_record_release(
        verdict_id=verdict_id, recipient="zone_a_researcher", purpose="default"
    )
    assert released == {
        "cohort_id": "cohort-o2-001",
        "candidate_id": "cand-1",
        "evidence_class": "HISTORICAL_PASS",
        "decision": "ADVANCE",
    }
    empty = release.filter_and_record_release(
        verdict_id=verdict_id, recipient="zone_a_researcher", purpose="nothing", approved_fields=[]
    )
    assert empty == {}
    decision_only = release.filter_and_record_release(
        verdict_id=verdict_id,
        recipient="zone_a_researcher",
        purpose="decision only",
        approved_fields=["decision"],
    )
    assert decision_only == {"decision": "ADVANCE"}
    for widened in (["metrics_summary"], ["released_at_utc"], ["decision", "raw_trades"]):
        with pytest.raises(PolicyViolationError, match=RELEASE_REFUSED):
            release.filter_and_record_release(
                verdict_id=verdict_id,
                recipient="zone_a_researcher",
                purpose="widen",
                approved_fields=widened,
            )
    events = [json.loads(e["payload_json"]) for e in _events(env.ledger_b, "ZONE_B_RELEASE")]
    assert [e["fields"] for e in events] == [
        ["cohort_id", "candidate_id", "evidence_class", "decision"],
        [],
        ["decision"],
    ]
    assert all(e["timestamp"] == "2025-02-16T00:00:00.000000Z" for e in events)
    assert len(_events(env.ledger_b, "ZONE_B_RELEASE_BLOCKED")) == 3


def test_release_waits_for_release_at(env: _Env) -> None:
    cohort = _cohort(release_at="2025-03-01T00:00:00Z", release_fields=_ALL_RELEASE_FIELDS)
    verdicts, _ = _judged(env, cohort)
    with pytest.raises(PolicyViolationError, match=RELEASE_REFUSED):
        _filter(env).filter_and_record_release(
            verdict_id=_verdict_id(verdicts["cand-1"]), recipient="r", purpose="p"
        )
    env.clock.now = datetime(2025, 3, 1, tzinfo=UTC)
    released = _filter(env).filter_and_record_release(
        verdict_id=_verdict_id(verdicts["cand-1"]), recipient="r", purpose="p"
    )
    assert released["released_at_utc"] == "2025-03-01T00:00:00.000000Z"


# --------------------------------------------------------------------------------------
# 3-4. release filter
# --------------------------------------------------------------------------------------


def _verdict_fixture_fields(env: _Env, monkeypatch: pytest.MonkeyPatch, **fields: Any) -> None:
    insert = env.ledger_b.insert_record

    def store(table: str, record: Mapping[str, Any], **kwargs: Any) -> int:
        values = dict(record)
        if table == "verdicts":
            values["payload_json"] = {**values["payload_json"], **fields}
        return insert(table, values, **kwargs)

    monkeypatch.setattr(env.ledger_b, "insert_record", store)


def test_release_filter_strips_unapproved_fields_and_records_release_event(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    cohort = _cohort(release_fields=_ALL_RELEASE_FIELDS, statistics=_ALL_STATISTICS)
    _verdict_fixture_fields(
        env,
        monkeypatch,
        raw_trades=[{"ts": 1, "px": 101.5}],
        oos_bars=[[1, 100.0], [2, 101.0]],
        internal_debug="Traceback (most recent call last): sealed raw_bars",
    )
    verdicts, _ = _judged(env, cohort)
    released = _filter(env).filter_and_record_release(
        verdict_id=_verdict_id(verdicts["cand-1"]),
        recipient="zone_a_researcher",
        purpose="candidate report input",
    )
    assert set(released) == set(_ALL_RELEASE_FIELDS)
    for stripped in ("raw_trades", "oos_bars", "internal_debug", "evidence_scope", "failure_tags"):
        assert stripped not in released
    assert released["metrics_summary"] == {
        "net_calmar": 5.0,
        "net_sharpe": 3.0,
        "max_drawdown": -0.05,
        "trade_count": 3.0,
    }
    assert released["released_at_utc"] == "2025-02-16T00:00:00.000000Z"

    events = _events(env.ledger_b, "ZONE_B_RELEASE")
    assert len(events) == 1
    payload = json.loads(events[0]["payload_json"])
    assert payload["recipient"] == "zone_a_researcher"
    assert payload["purpose"] == "candidate report input"
    assert payload["cohort_id"] == "cohort-o2-001"
    assert payload["timestamp"] == released["released_at_utc"]
    assert payload["actor"]
    assert payload["fields"] == list(released)
    assert events[0]["zone"] == "ZONE_B"
    assert "Traceback" not in events[0]["payload_json"]


@pytest.mark.parametrize(
    ("field", "value", "registered"),
    [
        ("candidate_id", "cand-sealed-7", True),
        ("cohort_id", "cohort-traceback-1", True),
        ("decision", "ADVANCE Traceback (most recent call last)", False),
        ("decision", "C:\\QuantResearchOS\\zones\\zone_b\\sealed_vault\\btc", False),
        ("evidence_class", "see STDERR", False),
    ],
)
def test_release_filter_rejects_forbidden_pattern_in_allowed_field(
    env: _Env, monkeypatch: pytest.MonkeyPatch, field: str, value: str, registered: bool
) -> None:
    overrides: dict[str, Any] = {"release_fields": _ALL_RELEASE_FIELDS}
    candidate = "cand-1"
    if registered and field == "candidate_id":
        candidate = value
    elif registered:
        overrides["cohort_id"] = value
    cohort = _cohort((candidate,), **overrides)
    if not registered:
        _verdict_fixture_fields(env, monkeypatch, **{field: value})
    verdicts, _ = _judged(env, cohort)
    with pytest.raises(PolicyViolationError, match=RELEASE_REFUSED) as excinfo:
        _filter(env).filter_and_record_release(
            verdict_id=_verdict_id(verdicts[candidate]),
            recipient="zone_a_researcher",
            purpose="candidate report input",
        )
    assert value not in _formatted(excinfo)
    assert _events(env.ledger_b, "ZONE_B_RELEASE") == []
    blocked = _events(env.ledger_b, "ZONE_B_RELEASE_BLOCKED")
    assert len(blocked) == 1
    assert json.loads(blocked[0]["payload_json"])["reason"] == "forbidden_pattern_in_release"
    if not registered:
        assert value not in blocked[0]["payload_json"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("metrics", {"net_sharpe": [1.0, 2.0]}),
        ("decision", "price was 101.5 on Feb 2"),
        ("metrics", {"trade_count": -99999.125}),
    ],
)
def test_release_filter_rejects_time_series_and_free_text(
    env: _Env, monkeypatch: pytest.MonkeyPatch, field: str, value: Any
) -> None:
    cohort = _cohort(release_fields=_ALL_RELEASE_FIELDS, statistics=_ALL_STATISTICS)
    _verdict_fixture_fields(env, monkeypatch, **{field: value})
    verdicts, _ = _judged(env, cohort)
    release = _filter(env)
    with pytest.raises(PolicyViolationError, match=RELEASE_REFUSED):
        release.filter_and_record_release(
            verdict_id=_verdict_id(verdicts["cand-1"]), recipient="zone_a_researcher", purpose="x"
        )
    assert _events(env.ledger_b, "ZONE_B_RELEASE") == []
    (event,) = _events(env.ledger_b, "ZONE_B_RELEASE_BLOCKED")
    assert json.loads(event["payload_json"])["reason"] == "value_out_of_domain"


# --------------------------------------------------------------------------------------
# M2 / M3: release values come only from trusted records; errors echo nothing
# --------------------------------------------------------------------------------------


def _raw_verdict(**extra: Any) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "cohort_id": "cohort-o2-001",
        "candidate_id": "cand-1",
        "evidence_class": "HISTORICAL_PASS",
        "decision": "ADVANCE",
        "metrics_summary": {"net_sharpe": 2.2, "trade_count": 12.0},
        "evidence_scope": {"campaign_id": "crypto_c1", "silo": "CR", "zone": "ZONE_B"},
    }
    raw.update(extra)
    return raw


def test_release_refuses_unrecorded_or_mutated_verdicts(env: _Env) -> None:
    """M2: identifiers and metrics are never taken from the request."""
    release = _filter(env)
    for fabricated in (
        _raw_verdict(candidate_id=_CANARY),
        _raw_verdict(verdict_id="zbverdict_" + "0" * 64),
        _raw_verdict(metrics_summary={"trade_count": -99999.125}),
    ):
        with pytest.raises(PolicyViolationError, match=RELEASE_REFUSED) as excinfo:
            release.filter_and_record_release(
                verdict_id=fabricated.get("verdict_id", ""),
                recipient="zone_a_researcher",
                purpose="x",
            )
        assert _CANARY not in _formatted(excinfo) and "99999" not in _formatted(excinfo)

    cohort = _cohort(
        ("cand-1", "cand-2"), release_fields=_ALL_RELEASE_FIELDS, statistics=_ALL_STATISTICS
    )
    verdicts, _ = _judged(env, cohort)
    genuine = release_view(verdicts["cand-1"])
    mutations: list[dict[str, Any]] = [
        dict(genuine, candidate_id="cand-2"),
        dict(genuine, decision="REJECT"),
        dict(genuine, evidence_class="INDEPENDENT_OOS"),
        dict(genuine, metrics_summary={"trade_count": -99999.125}),
        dict(genuine, metrics_summary={"net_sharpe": 3.0000001}),
        dict(genuine, released_at_utc="2020-01-01T00:00:00Z"),
    ]
    for mutated in mutations:
        kwargs: dict[str, Any] = {"raw_zone_b_verdict": mutated}
        with pytest.raises(TypeError, match="unexpected keyword"):
            release.filter_and_record_release(
                verdict_id=genuine["verdict_id"],
                recipient="zone_a_researcher",
                purpose="x",
                **kwargs,
            )
    # Another candidate's verdict id cannot be presented with this candidate's values.
    other = verdicts["cand-2"]
    swapped = dict(genuine, verdict_id=other.verdict_id)
    kwargs = {"raw_zone_b_verdict": swapped}
    with pytest.raises(TypeError, match="unexpected keyword"):
        release.filter_and_record_release(
            verdict_id=_verdict_id(other),
            recipient="zone_a_researcher",
            purpose="x",
            **kwargs,
        )
    assert _events(env.ledger_b, "ZONE_B_RELEASE") == []
    rejections = list((env.zone_b.root / "audit" / "release_rejections").iterdir())
    assert len(rejections) == 3  # unresolved requests are audited inside Zone B
    for path in rejections:
        assert _CANARY not in path.read_text(encoding="utf-8")


def test_release_errors_never_echo_canaries(env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """M3: fixed messages, no exception chain, controlled rejection of malformed input."""
    cohort = _cohort(release_fields=_ALL_RELEASE_FIELDS, statistics=_ALL_STATISTICS)
    _verdict_fixture_fields(env, monkeypatch, uncertainty={"silo": _CANARY})
    verdicts, _ = _judged(env, cohort)
    verdict_id = _verdict_id(verdicts["cand-1"])
    release = _filter(env)
    probes: list[tuple[Any, Any, Any]] = [
        (verdict_id, [_CANARY], "r"),
        (verdict_id, [[_CANARY]], "r"),
        (verdict_id, {_CANARY: 1.0}, "r"),
        ({"verdict_id": [_CANARY]}, None, "r"),
        ([_CANARY], None, "r"),
        (verdict_id, _CANARY, "r"),
        (verdict_id, None, [_CANARY]),
    ]
    for identity, approved, recipient in probes:
        with pytest.raises(PolicyViolationError) as excinfo:
            release.filter_and_record_release(
                verdict_id=identity,
                recipient=recipient,
                purpose="x",
                approved_fields=approved,
            )
        assert excinfo.value.__cause__ is None and excinfo.value.__context__ is None
        assert _CANARY not in _formatted(excinfo)
    released = release.filter_and_record_release(
        verdict_id=verdict_id, recipient="zone_a_researcher", purpose="x"
    )
    assert _CANARY not in json.dumps(released)
    for event in env.ledger_b.query_events(table="events"):
        assert _CANARY not in event["payload_json"]


# --------------------------------------------------------------------------------------
# M4: the release policy can only narrow the four aggregates
# --------------------------------------------------------------------------------------


def _policy_copy(env: _Env, extra: str) -> Path:
    path = env.root / f"release_policy_{uuid.uuid4().hex[:6]}.yaml"
    path.write_text(_RELEASE_POLICY.read_text(encoding="utf-8") + extra, encoding="utf-8")
    return path


def test_release_policy_schema_and_narrowing_only(env: _Env) -> None:
    shipped = yaml.safe_load(_RELEASE_POLICY.read_text(encoding="utf-8"))
    assert set(shipped) == {"schema_version", "allowed_release_fields", "forbidden_patterns"}
    _filter(env)  # the T2_01 §4.1 schema without extensions loads as is
    widen = "metrics_summary_keys:\n  - net_sharpe\n  - wall_time_sec\n  - size\n  - " + _CANARY
    for extra in (widen + "\n", "extra_fields:\n  - wall_time_sec\n"):
        with pytest.raises(PolicyViolationError) as excinfo:
            _filter(env, _policy_copy(env, extra))
        assert _CANARY not in _formatted(excinfo)

    narrowed = _policy_copy(env, "metrics_summary_keys:\n  - net_sharpe\n")
    cohort = _cohort(release_fields=_ALL_RELEASE_FIELDS, statistics=_ALL_STATISTICS)
    _register(env, cohort, policy=narrowed)
    verdicts, _ = _judged(env, cohort)
    verdict_id = _verdict_id(verdicts["cand-1"])
    released = _filter(env, narrowed).filter_and_record_release(
        verdict_id=verdict_id, recipient="r", purpose="p"
    )
    assert released["metrics_summary"] == {"net_sharpe": 3.0}
    # The shipped policy is not the one frozen with this cohort: its releases are refused.
    with pytest.raises(PolicyViolationError, match=RELEASE_REFUSED):
        _filter(env).filter_and_record_release(verdict_id=verdict_id, recipient="r", purpose="p")


# --------------------------------------------------------------------------------------
# 5. Zone B ledger isolation
# --------------------------------------------------------------------------------------


def test_zone_b_runner_denies_zone_a_ledger(env: _Env) -> None:
    sandbox = RestrictedSubprocessRunner(timeout_sec=60)
    with pytest.raises(ZoneAccessDeniedError):
        ZoneBTrustedRunner(env.zone_b, env.vault, sandbox, env.ledger_a, zone_map=env.zone_map)
    with pytest.raises(ZoneAccessDeniedError):
        ReleaseFilter(_RELEASE_POLICY, env.ledger_a, zone_b_paths=env.zone_b, zone_map=env.zone_map)
    with pytest.raises(ZoneAccessDeniedError):
        _judge(env).evaluate_cohort(cohort=_cohort(), sim_results={}, zone_b_ledger=env.ledger_a)
    with pytest.raises(ZoneAccessDeniedError):
        register_frozen_cohort(
            env.ledger_a,
            _cohort(),
            code_sha256={"cand-1": "a" * 64},
            approved_by="pi",
            clock=lambda: _REGISTER_AT,
        )
    assert env.ledger_a.query_events(table="events") == []

    # A second Zone B ledger file that is not this zone's configured ledger is refused too.
    stray_dir = env.zone_b.root / "stray"
    stray_dir.mkdir()
    stray = AppendOnlyLedger(stray_dir / "other_ledger.sqlite", ZoneId.ZONE_B)
    stray.initialize()
    with pytest.raises(ZoneAccessDeniedError):
        ZoneBTrustedRunner(env.zone_b, env.vault, sandbox, stray, zone_map=env.zone_map)


# --------------------------------------------------------------------------------------
# trusted judge
# --------------------------------------------------------------------------------------


def test_judge_applies_preregistered_criteria(env: _Env) -> None:
    cohort = _cohort(("cand-pass", "cand-econ", "cand-short", "cand-sandbox"))
    results = {
        "cand-pass": _forged_result(env, cohort, "cand-pass"),
        "cand-econ": _forged_result(env, cohort, "cand-econ", net_calmar=0.5, net_sharpe=0.4),
        "cand-short": _forged_result(env, cohort, "cand-short", short_sample_warning=True),
        "cand-sandbox": _forged_result(
            env, cohort, "cand-sandbox", isolation="RESTRICTED_SUBPROCESS"
        ),
    }
    verdicts = _judge(env).evaluate_cohort(
        cohort=cohort, sim_results=results, zone_b_ledger=env.ledger_b
    )
    passed = verdicts["cand-pass"]
    assert passed.decision is VerdictDecision.ADVANCE
    assert passed.evidence_status is EvidenceStatus.SUPPORTED_IN_SCOPE
    # Exposure UNKNOWN never yields independent evidence.
    assert passed.evidence_class is EvidenceClass.HISTORICAL_PASS
    assert passed.cohort_id == cohort.cohort_id
    assert lifecycle_after_zone_b_verdict(passed) is OwnLifecycleState.LIVE_PILOT_READY

    econ = verdicts["cand-econ"]
    assert (econ.evidence_status, econ.decision) == (
        EvidenceStatus.INCONCLUSIVE,
        VerdictDecision.REJECT,
    )
    assert "ECONOMIC_THRESHOLD_NOT_MET" in econ.failure_tags
    assert lifecycle_after_zone_b_verdict(econ) is OwnLifecycleState.REJECTED

    short = verdicts["cand-short"]
    assert "INSUFFICIENT_EVIDENCE" in short.failure_tags
    assert short.decision is VerdictDecision.REJECT

    sandbox = verdicts["cand-sandbox"]
    assert sandbox.execution_status is ExecutionStatus.INVALID
    assert "NON_ISOLATED_EXECUTION" in sandbox.failure_tags

    rows = env.ledger_b.query_events(table="verdicts", filters={"cohort_id": cohort.cohort_id})
    assert sorted(r["card_id"] for r in rows) == sorted(cohort.candidate_ids)
    assert {r["stage"] for r in rows} == {4}
    assert len(_events(env.ledger_b, "ZONE_B_COHORT_EVALUATED")) == 1


def test_judge_best_by_primary_endpoint_selects_one(env: _Env) -> None:
    cohort = _cohort(("cand-a", "cand-b"), selection_rule="BEST_BY_PRIMARY_ENDPOINT")
    results = {
        "cand-a": _forged_result(env, cohort, "cand-a", net_sharpe=2.0),
        "cand-b": _forged_result(env, cohort, "cand-b", net_sharpe=4.0),
    }
    verdicts = _judge(env).evaluate_cohort(
        cohort=cohort, sim_results=results, zone_b_ledger=env.ledger_b
    )
    assert verdicts["cand-b"].decision is VerdictDecision.ADVANCE
    assert verdicts["cand-a"].decision is VerdictDecision.REJECT
    assert "NOT_SELECTED_BY_FROZEN_RULE" in verdicts["cand-a"].failure_tags


def test_judge_rejects_unregistered_or_missing_candidates_and_reevaluation(env: _Env) -> None:
    judge = _judge(env)
    cohort = _cohort(("cand-1", "cand-2"))
    one = _forged_result(env, cohort, "cand-1")
    two = _forged_result(env, cohort, "cand-2")
    extra = _forged_result(env, cohort, "cand-3", claim=False)
    with pytest.raises(PolicyViolationError, match="outside the frozen cohort"):
        judge.evaluate_cohort(
            cohort=cohort,
            sim_results={"cand-1": one, "cand-2": two, "cand-3": extra},
            zone_b_ledger=env.ledger_b,
        )
    with pytest.raises(PolicyViolationError, match="cand-2"):
        judge.evaluate_cohort(
            cohort=cohort, sim_results={"cand-1": one}, zone_b_ledger=env.ledger_b
        )
    # A contract changed after registration (criteria loosened) is refused.
    loosened = _cohort(
        ("cand-1", "cand-2"),
        criteria={
            "economic_rule": "CALMAR_OR_SHARPE",
            "min_net_calmar": 0.1,
            "min_net_sharpe": 0.1,
            "max_drawdown_abs": 0.9,
        },
    )
    with pytest.raises(PolicyViolationError, match="contract"):
        judge.evaluate_cohort(
            cohort=loosened, sim_results={"cand-1": one, "cand-2": two}, zone_b_ledger=env.ledger_b
        )
    assert env.ledger_b.query_events(table="verdicts") == []

    judge.evaluate_cohort(
        cohort=cohort, sim_results={"cand-1": one, "cand-2": two}, zone_b_ledger=env.ledger_b
    )
    with pytest.raises(PolicyViolationError, match="already evaluated"):
        judge.evaluate_cohort(
            cohort=cohort, sim_results={"cand-1": one, "cand-2": two}, zone_b_ledger=env.ledger_b
        )


def test_judge_rejects_tampered_or_unrecorded_results(env: _Env) -> None:
    judge = _judge(env)
    cohort = _cohort()
    genuine = _forged_result(env, cohort, "cand-1", net_sharpe=0.2, net_calmar=0.1)
    tampered = dict(genuine, metrics=dict(genuine["metrics"], net_sharpe=9.0))
    with pytest.raises(PolicyViolationError, match="does not match"):
        judge.evaluate_cohort(
            cohort=cohort, sim_results={"cand-1": tampered}, zone_b_ledger=env.ledger_b
        )
    unrecorded = dict(genuine, run_id="zbrun_never_recorded")
    with pytest.raises(PolicyViolationError, match="authorized attempt"):
        judge.evaluate_cohort(
            cohort=cohort, sim_results={"cand-1": unrecorded}, zone_b_ledger=env.ledger_b
        )
    other_code = dict(genuine, strategy_sha256="d" * 64)
    with pytest.raises(PolicyViolationError, match="registered frozen code"):
        judge.evaluate_cohort(
            cohort=cohort, sim_results={"cand-1": other_code}, zone_b_ledger=env.ledger_b
        )


def test_judge_refuses_evaluation_before_preregistered_time(env: _Env) -> None:
    cohort = _cohort(evaluation_at="2999-01-01T00:00:00Z")
    result = _forged_result(env, cohort, "cand-1")
    with pytest.raises(PolicyViolationError, match="evaluation_at"):
        _judge(env).evaluate_cohort(
            cohort=cohort, sim_results={"cand-1": result}, zone_b_ledger=env.ledger_b
        )


def test_judge_rejects_out_of_domain_metrics(env: _Env) -> None:
    """M2: recorded metrics outside their domain are refused, not judged."""
    probes: list[dict[str, Any]] = [
        {"trade_count": -3.0},
        {"trade_count": 2.5},
        {"max_drawdown": 0.1},
    ]
    for index, forged in enumerate(probes):
        cohort = _cohort(cohort_id=f"cohort-domain-{index}")
        result = _forged_result(env, cohort, "cand-1", **forged)
        with pytest.raises(PolicyViolationError, match="metric"):
            _judge(env).evaluate_cohort(
                cohort=cohort, sim_results={"cand-1": result}, zone_b_ledger=env.ledger_b
            )


# --------------------------------------------------------------------------------------
# M5: unsupported statistical contracts fail closed
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"statistics": ["trade_count"]}, "statistics"),
        ({"statistics": ["net_calmar", "net_sharpe", "max_drawdown", "hit_rate"]}, "statistics"),
        ({"statistics": ["net_calmar", "net_sharpe", "net_sharpe", "max_drawdown"]}, "statistics"),
        ({"adjustment": "UNIMPLEMENTED"}, "adjustment"),
        ({"adjustment": "HOLM"}, "adjustment"),
        ({"alpha_allocation": {"cand-1": 0.05}}, "adjustment"),
        ({"sequential_procedure": "OBRIEN_FLEMING"}, "sequential"),
        ({"interim_evaluation": True}, "sequential"),
        ({"selection_rule": "whatever looks best"}, "selection_rule"),
        ({"primary_endpoint": "net_cagr"}, "primary_endpoint"),
        ({"release_fields": ["decision", "wall_time_sec"]}, "release_fields"),
        ({"evidence_scope": {"campaign_id": "crypto_c1", "silo": "CR"}}, "symbols"),
        ({"evaluation_at": "2025-02-14T00:00:00Z"}, "evaluation_at"),
        (
            {
                "criteria": {
                    "economic_rule": "CALMAR_OR_SHARPE",
                    "min_net_calmar": 2.0,
                    "min_net_sharpe": 1.0,
                    "max_drawdown_abs": 0.25,
                    "min_hit_rate": 0.6,
                }
            },
            "criteria",
        ),
    ],
)
def test_unsupported_statistical_contracts_fail_closed(
    env: _Env, overrides: dict[str, Any], match: str
) -> None:
    """M5: nothing unsupported is registered, so nothing unsupported is ever judged."""
    cohort = _cohort(**overrides)
    with pytest.raises(PolicyViolationError, match=match):
        _register(env, cohort)
    with pytest.raises(PolicyViolationError, match=match):
        runner_module.frozen_terms(cohort)
    result = _forged_result(env, cohort, "cand-1", claim=False)
    with pytest.raises(PolicyViolationError):
        _judge(env).evaluate_cohort(
            cohort=cohort, sim_results={"cand-1": result}, zone_b_ledger=env.ledger_b
        )
    assert env.ledger_b.query_events(table="verdicts") == []


# --------------------------------------------------------------------------------------
# M1: racing or interrupted judges publish exactly once
# --------------------------------------------------------------------------------------


def test_racing_judges_publish_once(env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    cohort = _cohort(("cand-1", "cand-2"))
    results = {c: _forged_result(env, cohort, c) for c in cohort.candidate_ids}
    barrier = threading.Barrier(2, timeout=30)
    original = judge_module.find_evaluation_claim

    def racing(ledger: AppendOnlyLedger, cohort_id: str) -> dict[str, Any] | None:
        found = original(ledger, cohort_id)
        barrier.wait()  # both judges pass the read check before either writes
        return found

    monkeypatch.setattr(judge_module, "find_evaluation_claim", racing)
    outcomes: list[str] = []

    def evaluate() -> None:
        try:
            _judge(env).evaluate_cohort(
                cohort=cohort, sim_results=results, zone_b_ledger=env.ledger_b
            )
            outcomes.append("published")
        except PolicyViolationError:
            outcomes.append("refused")

    threads = [threading.Thread(target=evaluate) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert sorted(outcomes) == ["published", "refused"]
    rows = env.ledger_b.query_events(table="verdicts", filters={"cohort_id": cohort.cohort_id})
    assert sorted(r["card_id"] for r in rows) == ["cand-1", "cand-2"]
    assert len(_events(env.ledger_b, "ZONE_B_COHORT_EVALUATED")) == 1
    assert len(_events(env.ledger_b, "ZONE_B_COHORT_EVALUATION_CLAIM")) == 1


def test_interrupted_judge_resumes_without_duplicates(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    cohort = _cohort(("cand-1", "cand-2"))
    results = {c: _forged_result(env, cohort, c) for c in cohort.candidate_ids}
    original = env.ledger_b.append_event

    def crash_on_completion(event: Any) -> str:
        if event.event_type == "ZONE_B_COHORT_EVALUATED":
            raise OSError("simulated crash before the completion event")
        return original(event)

    monkeypatch.setattr(env.ledger_b, "append_event", crash_on_completion)
    with pytest.raises(OSError, match="simulated crash"):
        _judge(env).evaluate_cohort(cohort=cohort, sim_results=results, zone_b_ledger=env.ledger_b)
    monkeypatch.undo()
    first_rows = env.ledger_b.query_events(table="verdicts")
    assert len(first_rows) == 2 and _events(env.ledger_b, "ZONE_B_COHORT_EVALUATED") == []

    env.clock.now = _RUN_AT + timedelta(hours=5)  # the resume happens later
    verdicts = _judge(env).evaluate_cohort(
        cohort=cohort, sim_results=results, zone_b_ledger=env.ledger_b
    )
    rows = env.ledger_b.query_events(table="verdicts")
    assert len(rows) == 2
    assert {r["verdict_id"] for r in rows} == {v.verdict_id for v in verdicts.values()}
    assert {v.decided_at for v in verdicts.values()} == {"2025-02-16T00:00:00.000000Z"}
    assert len(_events(env.ledger_b, "ZONE_B_COHORT_EVALUATED")) == 1
    with pytest.raises(PolicyViolationError, match="already evaluated"):
        _judge(env).evaluate_cohort(cohort=cohort, sim_results=results, zone_b_ledger=env.ledger_b)


# --------------------------------------------------------------------------------------
# M6: the position and drawdown limits are exercised at and just beyond their bounds
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("position", "status"),
    [(1.0, "VALID"), (-1.0, "VALID"), (1.0 + 1e-9, "INVALID"), (-1.0 - 1e-9, "INVALID")],
)
def test_position_limit_boundary(env: _Env, position: float, status: str) -> None:
    cohort = _cohort()
    files = _prepare(env, cohort, {"cand-1": _constant_strategy(position)})
    result = _run(_subprocess_runner(env), files, cohort, "cand-1")
    assert result["execution_status"] == status
    if status == "INVALID":  # full length and aligned: only the magnitude is wrong
        assert result["error"] == REDACTED_STRATEGY_ERROR and result["metrics"] == {}
        audit = _audit_file(env, result)
        assert "target_position| exceeds" in audit.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("drawdown", "decision"),
    [(-0.25, VerdictDecision.ADVANCE), (-0.2500001, VerdictDecision.REJECT)],
)
def test_drawdown_limit_boundary(env: _Env, drawdown: float, decision: VerdictDecision) -> None:
    cohort = _cohort()
    verdicts, _ = _judged(env, cohort, max_drawdown=drawdown)  # profitable on both endpoints
    verdict = verdicts["cand-1"]
    assert verdict.decision is decision
    if decision is VerdictDecision.REJECT:
        assert verdict.failure_tags == [
            "ECONOMIC_THRESHOLD_NOT_MET",
            "MAX_DRAWDOWN",
            "EXPOSURE_UNVERIFIED",
        ]


# --------------------------------------------------------------------------------------
# B4: causality is enforced on the host
# --------------------------------------------------------------------------------------


def test_lookahead_strategy_is_quarantined(env: _Env) -> None:
    cohort = _cohort(("cand-peek", "cand-long"))
    files = _prepare(env, cohort, {"cand-peek": _LOOKAHEAD_STRATEGY, "cand-long": _LONG_STRATEGY})
    runner = _subprocess_runner(env)
    peek = _run(runner, files, cohort, "cand-peek")
    assert peek["execution_status"] == "INVALID"
    assert peek["error"] == "LOOKAHEAD_REPLAY_INCONSISTENT"
    assert peek["leakage_audit_passed"] is False and peek["metrics"] == {}
    audit = _audit_file(env, peek)
    assert "FAILED" in audit.read_text(encoding="utf-8")
    control = _run(runner, files, cohort, "cand-long")
    assert control["execution_status"] == "VALID" and control["leakage_audit_passed"] is True


# --------------------------------------------------------------------------------------
# B5: frozen instrument, full window coverage, post-freeze provenance
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("loader", "match"),
    [
        (lambda: _bars(symbol="ETHUSDT"), "frozen instrument"),
        (lambda: _bars().drop("symbol"), "symbol"),
        (lambda: _bars(24 * 30), "cover"),
        (lambda: _bars().slice(24), "cover"),
        (lambda: _bars().filter(pl.col("ts").dt.hour() != 7), "regular grid"),
    ],
)
def test_runner_rejects_wrong_instrument_or_partial_window(
    env: _Env, loader: Callable[[], pl.DataFrame], match: str
) -> None:
    cohort = _cohort()
    files = _prepare(env, cohort, {"cand-1": _LONG_STRATEGY})
    with pytest.raises(PolicyViolationError, match=match):
        _run(_subprocess_runner(env), files, cohort, "cand-1", loader)
    assert _events(env.ledger_b, "ZONE_B_STRATEGY_RUN") == []


def test_independent_oos_needs_post_freeze_window_and_exposure_provenance(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    cases: list[tuple[dict[str, Any], datetime, EvidenceClass]] = [
        ({"evidence_scope": _unexposed_scope()}, _REGISTER_AT, EvidenceClass.INDEPENDENT_OOS),
        (  # exposure claimed without naming the check that verified it
            {"evidence_scope": _unexposed_scope(exposure_check_ref=" ")},
            _REGISTER_AT,
            EvidenceClass.HISTORICAL_PASS,
        ),
        (  # frozen (and registered) only after the window ended: entirely pre-freeze data
            {
                "evidence_scope": _unexposed_scope(),
                "frozen_at": "2025-02-15T00:00:00Z",
                "evaluation_at": "2025-02-15T06:00:00Z",
            },
            datetime(2025, 2, 15, 1, tzinfo=UTC),
            EvidenceClass.HISTORICAL_PASS,
        ),
        (  # frozen in time, but registered after the window had started
            {"evidence_scope": _unexposed_scope()},
            datetime(2025, 1, 10, tzinfo=UTC),
            EvidenceClass.HISTORICAL_PASS,
        ),
        (
            {"evidence_scope": _unexposed_scope(window_exposed_before_evaluation=0)},
            _REGISTER_AT,
            EvidenceClass.HISTORICAL_PASS,
        ),
    ]
    for index, (overrides, registered_at, expected) in enumerate(cases):
        cohort_id = "cohort-o2-001" if index == 0 else f"cohort-scope-{index}"
        cohort = _cohort(cohort_id=cohort_id, **overrides)
        _register(env, cohort, at=registered_at)
        if index == 0:
            _record_local_exposure(env, monkeypatch, cohort)
        result = _forged_result(env, cohort, "cand-1")
        verdicts = _judge(env).evaluate_cohort(
            cohort=cohort,
            sim_results={"cand-1": result},
            zone_b_ledger=env.ledger_b,
            exposure_ledger=env.ledger_a,
        )
        assert verdicts["cand-1"].evidence_class is expected, index


# --------------------------------------------------------------------------------------
# Docker Tier A isolation (the production path)
# --------------------------------------------------------------------------------------


def _leftover_containers() -> list[str]:
    found: list[str] = []
    for flt in ("label=quant-os.sandbox=tier-a", "name=quant-os-"):
        proc = subprocess.run(
            ["docker", "ps", "-aq", "--filter", flt], capture_output=True, check=True
        )
        found += proc.stdout.decode("utf-8").split()
    return found


@pytest.fixture(scope="module")
def docker_tier_a() -> Iterator[Callable[[_Env], ZoneBTrustedRunner]]:
    info = subprocess.run(["docker", "info"], capture_output=True, check=False)
    if info.returncode != 0:
        pytest.fail("Docker daemon unavailable: T2_01 requires Docker (requires_docker: true)")
    DockerTierARunner(SandboxConfig(timeout_sec=120)).build_image_if_needed(SANDBOX_DIR)

    def make(env: _Env) -> ZoneBTrustedRunner:
        tier_a = DockerTierARunner(SandboxConfig(timeout_sec=120), zone_map=env.zone_map)
        return ZoneBTrustedRunner(env.zone_b, env.vault, tier_a, env.ledger_b, clock=env.clock)

    yield make
    assert _leftover_containers() == []


@pytest.mark.docker
def test_docker_strategy_exception_redacted(
    env: _Env, docker_tier_a: Callable[[_Env], ZoneBTrustedRunner]
) -> None:
    result = _assert_leak_redacted(env, docker_tier_a(env))
    assert result["isolation"] == "DOCKER_TIER_A"


@pytest.mark.docker
def test_docker_early_window_lookahead_quarantined(
    env: _Env, docker_tier_a: Callable[[_Env], ZoneBTrustedRunner]
) -> None:
    _check_window_replay(env, docker_tier_a(env), window="early")


@pytest.mark.docker
def test_docker_late_window_lookahead_quarantined(
    env: _Env, docker_tier_a: Callable[[_Env], ZoneBTrustedRunner]
) -> None:
    _check_window_replay(env, docker_tier_a(env), window="late")


@pytest.mark.docker
def test_docker_early_window_causal_control_valid(
    env: _Env, docker_tier_a: Callable[[_Env], ZoneBTrustedRunner]
) -> None:
    _check_window_replay(env, docker_tier_a(env), window="early", causal=True)


@pytest.mark.docker
def test_docker_end_to_end_private_causal_run_judge_release(
    env: _Env,
    docker_tier_a: Callable[[_Env], ZoneBTrustedRunner],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """B1 + B3 + B4 on the production path: Zone-B-only staging, causal replay, release."""
    seen, zone_a_temp = _watch_staging(env, monkeypatch)
    runner = docker_tier_a(env)
    cohort = _cohort(("cand-long", "cand-short", "cand-peek"), evidence_scope=_unexposed_scope())
    _record_local_exposure(env, monkeypatch, cohort)
    files = _prepare(
        env,
        cohort,
        {
            "cand-long": _LONG_STRATEGY,
            "cand-short": _SHORT_STRATEGY,
            "cand-peek": _LOOKAHEAD_STRATEGY,
        },
    )
    bars = _bars()
    results = {c: _run(runner, files, cohort, c, lambda: bars) for c in cohort.candidate_ids}
    long_result = results["cand-long"]
    assert long_result["isolation"] == "DOCKER_TIER_A"
    assert long_result["execution_status"] == "VALID"
    nav = _expected_nav(bars["close"].to_numpy(), np.ones(bars.height))
    assert long_result["metrics"]["total_return"] == pytest.approx(nav[-1] - 1.0, rel=1e-12)
    assert results["cand-peek"]["error"] == "LOOKAHEAD_REPLAY_INCONSISTENT"
    assert len(seen) == sum(
        2 + 2 * 3 + 2 * len(result["leakage_coverage"]["cuts_ms"]) for result in results.values()
    )
    _assert_nothing_left(env, zone_a_temp)

    verdicts = _judge(env).evaluate_cohort(
        cohort=cohort,
        sim_results=results,
        zone_b_ledger=env.ledger_b,
        exposure_ledger=env.ledger_a,
    )
    assert verdicts["cand-long"].decision is VerdictDecision.ADVANCE
    assert verdicts["cand-long"].evidence_class is EvidenceClass.INDEPENDENT_OOS
    assert verdicts["cand-short"].decision is VerdictDecision.REJECT
    assert "ECONOMIC_THRESHOLD_NOT_MET" in verdicts["cand-short"].failure_tags
    peek = verdicts["cand-peek"]
    assert peek.execution_status is ExecutionStatus.INVALID and peek.decision is None
    assert "LOOKAHEAD" in peek.failure_tags
    assert lifecycle_after_zone_b_verdict(peek) is OwnLifecycleState.INVALID

    released = _filter(env).filter_and_record_release(
        verdict_id=_verdict_id(verdicts["cand-long"]),
        recipient="zone_a_researcher",
        purpose="candidate report input",
    )
    # Exactly the frozen release_fields: no metrics and no release time.
    assert released == {
        "cohort_id": "cohort-o2-001",
        "candidate_id": "cand-long",
        "evidence_class": "INDEPENDENT_OOS",
        "decision": "ADVANCE",
    }
