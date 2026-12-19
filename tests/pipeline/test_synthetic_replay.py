"""T3_03: full-pipeline synthetic replay (09 §3.5b, E1 T06, F01) and its synthetic DGPs.

Docker tests run the real replay: mock CLI skills, Tier A containers, an isolated leakage
audit and a zone-local append-only ledger under pytest ``tmp_path``. Guard tests call the
public API with one invalid input at a time and check that nothing was written.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
import subprocess
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
import pytest
import yaml

import evaluation.synthetic.full_pipeline_replay as replay
from core.contracts import EvidenceStatus, ExecutionStatus, VerdictDecision, ZoneId
from evaluation.sandbox.docker_runner import CONTAINER_PREFIX
from evaluation.statistics.cost_models import CostFeasibilityResult
from evaluation.synthetic import dgp
from evaluation.synthetic.dgp import (
    BAR_MS,
    POSITIVE_FIXTURE_TRUTH,
    generate_null_garch_factor_panel,
    generate_positive_fixtures,
)
from evaluation.synthetic.full_pipeline_replay import (
    CAVEAT_NOTICE,
    LEDGER_FILENAME,
    ReplayConfigurationError,
    ReplayReport,
    run_full_pipeline_replay,
    verify_replay_ledger,
)
from registry.ledger import AppendOnlyLedger

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SYMBOL = re.compile(r"^SYNTH_\d{3}$")
_REAL_NAMES = ("BTC", "ETH", "USDT", "SOL", "BNB", "XRP", "KOSPI", "KOSDAQ", "SPY")
_REAL_DATE = re.compile(r"20(?:19|2[0-6])-[01]\d-[0-3]\d")
_EPOCH_2020_MS = 1_577_836_800_000  # 2020-01-01T00:00:00Z
_PAYLOAD_COLUMNS = (
    "payload_json",
    "window_json",
    "result_json",
    "evidence_scope_json",
    "scope_json",
)


# --------------------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Replay:
    report: ReplayReport
    root: Path

    @property
    def ledger_path(self) -> Path:
        return self.root / LEDGER_FILENAME

    def ledger(self) -> AppendOnlyLedger:
        ledger = AppendOnlyLedger(self.ledger_path, ZoneId.ZONE_A)
        ledger.initialize()
        return ledger

    def rows(self, table: str, **filters: Any) -> list[dict[str, Any]]:
        return self.ledger().query_events(table=table, filters=filters or None, limit=100_000)

    def campaigns(self) -> list[str]:
        return sorted({str(row["campaign_id"]) for row in self.rows("cycle_plans")})

    def events(self, kind: str, campaign_id: str) -> list[dict[str, Any]]:
        return [
            _json(row["payload_json"])
            for row in self.rows("events", event_type=kind, campaign_id=campaign_id)
        ]


def _json(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


def _docker_leftovers() -> list[str]:
    listed = subprocess.run(
        ["docker", "ps", "-a", "--filter", f"name={CONTAINER_PREFIX}", "--format", "{{.Names}}"],
        check=True,
        capture_output=True,
        encoding="utf-8",
    )
    return [line for line in listed.stdout.splitlines() if line.strip()]


def _run(factory: pytest.TempPathFactory, name: str, *, n_runs: int, dgp_mode: str) -> _Replay:
    root = factory.mktemp(name)
    report = run_full_pipeline_replay(
        n_runs=n_runs,
        dgp_mode=dgp_mode,  # type: ignore[arg-type]
        seed=42,
        tmp_root=root,
    )
    return _Replay(report, root)


@pytest.fixture(scope="module")
def smoke_null(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_Replay]:
    yield _run(tmp_path_factory, "smoke_null", n_runs=2, dgp_mode="null")
    assert _docker_leftovers() == []


@pytest.fixture(scope="module")
def smoke_positive(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_Replay]:
    yield _run(tmp_path_factory, "smoke_positive", n_runs=1, dgp_mode="positive")
    assert _docker_leftovers() == []


def _copy_ledger(source: Path, target: Path) -> Path:
    with closing(sqlite3.connect(source)) as src, closing(sqlite3.connect(target)) as dst:
        src.backup(dst)
    return target


def _tamper(source: Path, target: Path, table: str, where: str, *args: Any) -> AppendOnlyLedger:
    """Delete rows from a copy of a ledger (test-only: its append-only triggers are dropped)."""
    path = _copy_ledger(source, target)
    with closing(sqlite3.connect(path)) as conn:
        triggers = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = ?", (table,)
        ).fetchall()
        for (name,) in triggers:
            conn.execute(f'DROP TRIGGER "{name}"')
        deleted = conn.execute(f'DELETE FROM "{table}" WHERE {where}', args).rowcount
        conn.commit()
    assert deleted >= 1, f"tamper matched no {table} row"
    ledger = AppendOnlyLedger(path, ZoneId.ZONE_A)
    ledger.initialize()
    return ledger


def _assert_no_side_effects(root: Path) -> None:
    assert list(root.iterdir()) == []


# --------------------------------------------------------------------------------------
# spec §7 required tests
# --------------------------------------------------------------------------------------


@pytest.mark.docker
def test_smoke_replay_1_to_2_runs_classified_as_smoke_test_with_none_fdr(
    smoke_null: _Replay, smoke_positive: _Replay
) -> None:
    for result, runs in ((smoke_null, 2), (smoke_positive, 1)):
        report = result.report
        assert report.n_runs == runs
        assert report.classification == "PIPELINE_SMOKE_TEST"
        assert report.estimated_fdr is None
        assert report.leakage_detected_count == 0
        assert report.ledger_complete is True
        assert CAVEAT_NOTICE in report.caveat_notice
        assert "fdr verified" not in report.caveat_notice.lower()
        campaigns = result.campaigns()
        assert len(campaigns) == runs
        ledger = result.ledger()
        for campaign in campaigns:
            assert verify_replay_ledger(ledger, campaign) == []
            started = result.events("REPLAY_RUN_STARTED", campaign)
            assert [event["classification"] for event in started] == ["PIPELINE_SMOKE_TEST"]
            # The procedure really ran: fixed observation, bounded EDA, cards, Tier A tests.
            assert len(result.rows("observations", campaign_id=campaign)) == 3
            assert 1 <= len(result.rows("eda_requests", campaign_id=campaign)) <= 3
            cards = result.rows("cards", campaign_id=campaign)
            assert len(cards) == 13 and sum(card["is_refinement"] for card in cards) == 1
            skills = {e["skill"] for e in result.events("MOCK_CLI_INVOCATION", campaign)}
            assert skills >= {
                "eda_plan",
                "eda_interpret",
                "hypothesis_card",
                "implement_and_debug",
                "refine_card",
            }
            runs_rows = result.rows("runs", campaign_id=campaign)
            assert {_json(r["payload_json"])["sandbox_mode"] for r in runs_rows} == {
                "DOCKER_TIER_A"
            }
            assert {_json(r["payload_json"])["leakage_audit_mode"] for r in runs_rows} == {
                "ISOLATED_INTERPRETER_TRUSTED_FIXTURE"
            }
            assert {r["execution_status"] for r in runs_rows} == {"VALID"}
        # T06: no path writes a false-discovery number or a verified-FDR claim.
        for table in ("events", "cycle_plans", "verdicts"):
            for row in result.rows(table):
                text = str(row["payload_json"]).lower()
                assert "estimated_fdr" not in text and "fdr verified" not in text
    assert _docker_leftovers() == []


def test_synthetic_data_has_no_real_asset_names_or_dates() -> None:
    frames = {"null": generate_null_garch_factor_panel()}
    frames.update(generate_positive_fixtures())
    frames["replay_null"] = replay._panel("null", 7)
    frames["replay_positive"] = replay._panel("positive", 7)
    for name, frame in frames.items():
        symbols = frame["symbol"].unique().to_list()
        assert symbols and all(_SYMBOL.fullmatch(symbol) for symbol in symbols), name
        assert not any(real in symbol for symbol in symbols for real in _REAL_NAMES), name
        assert frame.schema["ts"] == pl.Int64, name
        ts = frame["ts"]
        values = ts.to_numpy()
        assert int(values.min()) == 0 and int(values.max()) < _EPOCH_2020_MS, name
        assert bool((ts % BAR_MS == 0).all()), name
        for column, dtype in frame.schema.items():
            assert not isinstance(dtype, (pl.Date, pl.Datetime)), (name, column)
            if dtype == pl.String:
                assert not frame[column].str.contains(_REAL_DATE.pattern).any(), (name, column)


@pytest.mark.docker
def test_replay_ledger_payloads_carry_no_real_asset_names_or_dates(smoke_null: _Replay) -> None:
    with closing(sqlite3.connect(smoke_null.ledger_path)) as conn:
        tables = [
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        ]
        scanned = 0
        for table in tables:
            columns = [row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')]
            for column in (c for c in columns if c in _PAYLOAD_COLUMNS):
                for (value,) in conn.execute(f'SELECT "{column}" FROM "{table}"'):
                    text = str(value)
                    scanned += 1
                    assert not _REAL_DATE.search(text), (table, column, text[:200])
                    assert not any(real in text for real in _REAL_NAMES), (table, column)
    assert scanned > 100


@pytest.mark.docker
def test_null_winner_passes_same_spec_placebo_while_replay_flags_selection_bias(
    smoke_null: _Replay, smoke_positive: _Replay
) -> None:
    campaign = smoke_null.campaigns()[0]
    [diagnostic] = smoke_null.events("REPLAY_SELECTION_DIAGNOSTIC", campaign)
    # The winner is the version tuned in-sample on the noise panel (selection + tuning).
    assert diagnostic["winner"].endswith(":v2")
    fixed = diagnostic["fixed_strategy_placebo"]
    assert fixed["status"] == "APPLICABLE" and fixed["draws"] == 50
    assert fixed["real_sharpe"] > fixed["placebo_p95"] and fixed["passed"] is True
    selection = diagnostic["selection_inclusive_null"]
    assert selection["draws"] == 50
    assert diagnostic["winner_net_t"] <= selection["p95_selected_net_t"]
    assert selection["passed"] is False
    assert diagnostic["selection_bias_flagged"] is True
    assert diagnostic["promotion"].startswith("NONE")
    # A passed diagnostic never promotes: no lifecycle event beyond the freeze rule exists.
    kinds = {row["event_type"] for row in smoke_null.rows("events", campaign_id=campaign)}
    assert not kinds & {"FROZEN", "LIVE_PILOT_READY", "REPORTED", "OOS_EVALUATED"}
    assert kinds & {"FREEZE_PENDING", "NO_FREEZE"}

    # Control: with a planted mechanism the same diagnostic does not flag the winner.
    [positive_campaign] = smoke_positive.campaigns()
    [planted] = smoke_positive.events("REPLAY_SELECTION_DIAGNOSTIC", positive_campaign)
    truth = POSITIVE_FIXTURE_TRUTH["weak_linear_alpha"]["mechanism_family"]
    assert planted["winner_family"] == truth
    assert planted["selection_inclusive_null"]["passed"] is True
    assert planted["selection_bias_flagged"] is False
    [holdout] = smoke_positive.events("HOLDOUT_EVALUATED", positive_campaign)
    assert holdout["status"] == "HOLDOUT_CONFIRMED" and holdout["net_t"] >= 2.0
    [plan] = smoke_positive.rows("cycle_plans", campaign_id=positive_campaign)
    payload = _json(plan["payload_json"])
    assert payload["discovery"] is True and payload["false_discovery"] is False


# --------------------------------------------------------------------------------------
# repeated experiment (T06: only 20+ runs may report a false-discovery number)
# --------------------------------------------------------------------------------------


@pytest.mark.docker
def test_twenty_runs_are_a_repeated_experiment_with_measured_fdr(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    result = _run(tmp_path_factory, "repeated_null", n_runs=20, dgp_mode="null")
    report = result.report
    assert report.classification == "REPEATED_FALSE_DISCOVERY_EXPERIMENT"
    assert report.ledger_complete is True and report.leakage_detected_count == 0
    campaigns = result.campaigns()
    assert len(campaigns) == 20
    false_discoveries = 0
    for campaign in campaigns:
        [plan] = result.rows("cycle_plans", campaign_id=campaign)
        payload = _json(plan["payload_json"])
        holdouts = result.events("HOLDOUT_EVALUATED", campaign)
        confirmed = [h for h in holdouts if h["status"] == "HOLDOUT_CONFIRMED"]
        # Under the null DGP every discovery is false.
        assert payload["discovery"] is bool(confirmed)
        assert payload["false_discovery"] is payload["discovery"]
        false_discoveries += int(payload["false_discovery"])
    assert report.estimated_fdr is not None
    assert report.estimated_fdr == pytest.approx(false_discoveries / 20, abs=0.0)
    assert "synthetic null DGP" in report.caveat_notice
    assert CAVEAT_NOTICE in report.caveat_notice
    assert _docker_leftovers() == []


# --------------------------------------------------------------------------------------
# replay failure paths through Docker
# --------------------------------------------------------------------------------------

_LEAKY_SOURCE = replay._STRATEGY_SOURCE.replace(
    '        past = pl.col("close") / pl.col("close").shift(lookback).over("symbol") - 1.0\n',
    '        past = pl.col("close") / pl.col("close").shift(lookback).over("symbol") - 1.0\n'
    '        if candidate["family"] == "MOMENTUM" and lookback == 1 and horizon == 1:\n'
    '            past = pl.col("close").shift(-1).over("symbol") / pl.col("close") - 1.0\n'
    '        if candidate["family"] == "REVERSAL" and lookback == 1 and horizon == 1:\n'
    "            direction = direction * 20.0\n",
)


@pytest.mark.docker
def test_leaky_and_oversized_candidates_are_invalid_and_never_selected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _LEAKY_SOURCE != replay._STRATEGY_SOURCE
    monkeypatch.setattr(replay, "_STRATEGY_SOURCE", _LEAKY_SOURCE)
    report = run_full_pipeline_replay(n_runs=1, dgp_mode="null", seed=42, tmp_root=tmp_path)
    assert report.leakage_detected_count == 1
    assert report.ledger_complete is True
    result = _Replay(report, tmp_path)
    [campaign] = result.campaigns()
    cards = {
        (c["card_id"], c["version"]): _json(c["payload_json"])["spec"]
        for c in result.rows("cards", campaign_id=campaign)
    }
    verdicts = result.rows("verdicts", campaign_id=campaign)
    by_tag = {tag: v for v in verdicts for tag in _json(v["failure_tags_json"])}
    leak, oversized = by_tag["LOOKAHEAD_LEAKAGE"], by_tag["IMPL_DEFECT"]
    for verdict, family in ((leak, "MOMENTUM"), (oversized, "REVERSAL")):
        assert verdict["execution_status"] == "INVALID" and verdict["stage"] == 0
        spec = cards[(verdict["card_id"], verdict["card_version"])]
        assert (spec["mechanism_family"], spec["lookback_bars"], spec["horizon_bars"]) == (
            family,
            1,
            1,
        )
    assert "prefix_truncation: FAILED" in _json(leak["payload_json"])["metrics"]["failure"]
    assert "within [-1, 1]" in _json(oversized["payload_json"])["metrics"]["failure"]
    [diagnostic] = result.events("REPLAY_SELECTION_DIAGNOSTIC", campaign)
    assert diagnostic["winner"].split(":v")[0] not in {leak["card_id"], oversized["card_id"]}
    assert _docker_leftovers() == []


_CRASHING_SOURCE = replay._STRATEGY_SOURCE.replace(
    '    ordered = bars.sort("symbol", "ts")\n',
    '    raise RuntimeError("strategy crashed")\n    ordered = bars.sort("symbol", "ts")\n',
)
# Runs on the full IS panel (12 x 1000 rows) but raises on any truncated prefix.
_TRUNCATION_CRASH_SOURCE = replay._STRATEGY_SOURCE.replace(
    '    ordered = bars.sort("symbol", "ts")\n',
    '    if bars.height < 12000:\n        raise RuntimeError("prefix refused")\n'
    '    ordered = bars.sort("symbol", "ts")\n',
)


@pytest.mark.docker
@pytest.mark.parametrize(
    ("source", "reason"),
    [(_CRASHING_SOURCE, "Tier A"), (_TRUNCATION_CRASH_SOURCE, "leakage audit failed")],
    ids=["sandbox_failure", "audit_failure"],
)
def test_execution_failures_invalidate_every_card_without_counting_leakage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str, reason: str
) -> None:
    assert source != replay._STRATEGY_SOURCE
    monkeypatch.setattr(replay, "_STRATEGY_SOURCE", source)
    report = run_full_pipeline_replay(n_runs=1, dgp_mode="null", seed=42, tmp_root=tmp_path)
    assert report.leakage_detected_count == 0 and report.ledger_complete is True
    result = _Replay(report, tmp_path)
    [campaign] = result.campaigns()
    verdicts = result.rows("verdicts", campaign_id=campaign)
    assert len(verdicts) == 12
    for verdict in verdicts:
        assert verdict["execution_status"] == "INVALID"
        assert _json(verdict["failure_tags_json"]) == ["IMPL_DEFECT"]
        assert reason in _json(verdict["payload_json"])["metrics"]["failure"]
    assert result.events("REPLAY_SELECTION_DIAGNOSTIC", campaign) == [
        {"classification": "PIPELINE_SMOKE_TEST", "winner": None}
    ]
    assert len(result.events("NO_FREEZE", campaign)) == 1
    assert sum(c["is_refinement"] for c in result.rows("cards", campaign_id=campaign)) == 0
    assert _docker_leftovers() == []


# Valid on the IS panel; fails or misbehaves only on the longer hold-out history.
_HOLDOUT_CRASH_SOURCE = replay._STRATEGY_SOURCE.replace(
    '    ordered = bars.sort("symbol", "ts")\n',
    '    if bars.height > 12000:\n        raise RuntimeError("holdout refused")\n'
    '    ordered = bars.sort("symbol", "ts")\n',
)
_HOLDOUT_OVERSIZED_SOURCE = replay._STRATEGY_SOURCE.replace(
    '        direction = 1.0 if candidate["family"] == "MOMENTUM" else -1.0\n',
    '        direction = 1.0 if candidate["family"] == "MOMENTUM" else -1.0\n'
    "        if bars.height > 12000:\n            direction = direction * 50.0\n",
)


@pytest.mark.docker
@pytest.mark.parametrize(
    ("source", "reason"),
    [(_HOLDOUT_CRASH_SOURCE, "Tier A"), (_HOLDOUT_OVERSIZED_SOURCE, "within [-1, 1]")],
    ids=["holdout_sandbox_failure", "holdout_contract_violation"],
)
def test_invalid_holdout_execution_is_recorded_and_never_a_discovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str, reason: str
) -> None:
    assert source != replay._STRATEGY_SOURCE
    monkeypatch.setattr(replay, "_STRATEGY_SOURCE", source)
    report = run_full_pipeline_replay(n_runs=1, dgp_mode="positive", seed=42, tmp_root=tmp_path)
    assert report.ledger_complete is True
    result = _Replay(report, tmp_path)
    [campaign] = result.campaigns()
    assert len(result.events("FREEZE_PENDING", campaign)) == 1
    [holdout] = result.events("HOLDOUT_EVALUATED", campaign)
    assert holdout["status"] == "INVALID" and reason in holdout["failure"]
    [plan] = result.rows("cycle_plans", campaign_id=campaign)
    assert _json(plan["payload_json"])["discovery"] is False
    assert _docker_leftovers() == []


# --------------------------------------------------------------------------------------
# ledger completeness: every required record is checked
# --------------------------------------------------------------------------------------

_NULL_TAMPERS: list[tuple[str, str, str]] = [
    ("cycle_plans", "1 = 1", "cycle_plans: exactly one COMPLETED plan"),
    ("events", "event_type = 'REPLAY_RUN_STARTED'", "exactly one REPLAY_RUN_STARTED"),
    (
        "events",
        "event_type = 'REPLAY_SELECTION_DIAGNOSTIC'",
        "exactly one REPLAY_SELECTION_DIAGNOSTIC",
    ),
    ("observations", "1 = 1", "observations: no fixed monitoring panel"),
    ("exposures", "source = 'FIXED_MONITORING'", "has no exposure"),
    ("eda_requests", "1 = 1", "eda_requests: the bounded EDA sub-loop left no request"),
    ("eda_queries", "1 = 1", "needs one query"),
    ("exposures", "source = 'EXPLORATORY_EDA'", "EDA query"),
    ("trials", "card_id IS NULL", "has no trial"),
    ("events", "event_type = 'SPEC_LOCKED'", "no matching SPEC_LOCKED event"),
    ("exposures", "source = 'IS_EXECUTION'", "has no IS execution exposure"),
    ("runs", "stage = 0", "needs runs in stage order"),
    ("verdicts", "stage = 1", "has no verdict"),
    ("trials", "card_id IS NOT NULL", "has no trial linked to its terminal run"),
    ("events", "event_type = 'NO_FREEZE'", "exactly one FREEZE_PENDING or NO_FREEZE"),
    ("cards", "1 = 1", "cards: no card was registered"),
]
_SKILLS = ("eda_plan", "eda_interpret", "hypothesis_card", "implement_and_debug")


@pytest.mark.docker
@pytest.mark.parametrize(("table", "where", "message"), _NULL_TAMPERS)
def test_ledger_check_reports_each_missing_record(
    smoke_null: _Replay, tmp_path: Path, table: str, where: str, message: str
) -> None:
    campaign = smoke_null.campaigns()[0]
    assert verify_replay_ledger(smoke_null.ledger(), campaign) == []
    ledger = _tamper(smoke_null.ledger_path, tmp_path / "copy.sqlite", table, where)
    problems = verify_replay_ledger(ledger, campaign)
    assert any(message in problem for problem in problems), problems


@pytest.mark.docker
@pytest.mark.parametrize("skill", _SKILLS)
def test_ledger_check_requires_every_mock_cli_skill(
    smoke_null: _Replay, tmp_path: Path, skill: str
) -> None:
    campaign = smoke_null.campaigns()[0]
    ledger = _tamper(
        smoke_null.ledger_path,
        tmp_path / "copy.sqlite",
        "events",
        "event_type = 'MOCK_CLI_INVOCATION' AND json_extract(payload_json, '$.skill') = ?",
        skill,
    )
    problems = verify_replay_ledger(ledger, campaign)
    assert f"events: mock CLI skill {skill} was never invoked" in problems


@pytest.mark.docker
def test_ledger_check_rejects_a_run_that_does_not_use_the_locked_spec(
    smoke_null: _Replay, tmp_path: Path
) -> None:
    campaign = smoke_null.campaigns()[0]
    path = _copy_ledger(smoke_null.ledger_path, tmp_path / "copy.sqlite")
    with closing(sqlite3.connect(path)) as conn:
        for (name,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'runs'"
        ).fetchall():
            conn.execute(f'DROP TRIGGER "{name}"')
        assert conn.execute("UPDATE runs SET spec_hash = 'forged' WHERE stage = 1").rowcount
        conn.commit()
    ledger = AppendOnlyLedger(path, ZoneId.ZONE_A)
    ledger.initialize()
    assert any("does not use the locked spec" in p for p in verify_replay_ledger(ledger, campaign))


@pytest.mark.docker
@pytest.mark.parametrize(
    ("table", "where", "message"),
    [
        ("exposures", "source = 'HOLDOUT_EVALUATION'", "has no hold-out exposure"),
        ("events", "event_type = 'HOLDOUT_EVALUATED'", "needs one hold-out result"),
        ("events", "event_type = 'FREEZE_PENDING'", "exactly one FREEZE_PENDING or NO_FREEZE"),
    ],
)
def test_ledger_check_requires_holdout_records_after_a_freeze(
    smoke_positive: _Replay, tmp_path: Path, table: str, where: str, message: str
) -> None:
    [campaign] = smoke_positive.campaigns()
    assert verify_replay_ledger(smoke_positive.ledger(), campaign) == []
    ledger = _tamper(smoke_positive.ledger_path, tmp_path / "copy.sqlite", table, where)
    problems = verify_replay_ledger(ledger, campaign)
    assert any(message in problem for problem in problems), problems


# --------------------------------------------------------------------------------------
# input guards: one invalid argument at a time, nothing written
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("n_runs", [0, -1, True, 2.0, "2", None])
def test_invalid_n_runs_is_refused_before_any_write(tmp_path: Path, n_runs: Any) -> None:
    with pytest.raises(ReplayConfigurationError, match="n_runs must be a positive int"):
        run_full_pipeline_replay(n_runs=n_runs, tmp_root=tmp_path)
    _assert_no_side_effects(tmp_path)


@pytest.mark.parametrize("n_runs", [3, 10, 19])
def test_three_to_nineteen_runs_are_neither_smoke_nor_experiment(
    tmp_path: Path, n_runs: int
) -> None:
    with pytest.raises(ReplayConfigurationError, match="false-discovery experiment"):
        run_full_pipeline_replay(n_runs=n_runs, tmp_root=tmp_path)
    _assert_no_side_effects(tmp_path)


@pytest.mark.parametrize("mode", ["NULL", "alternative", "", None])
def test_unknown_dgp_mode_is_refused(tmp_path: Path, mode: Any) -> None:
    with pytest.raises(ReplayConfigurationError, match="dgp_mode must be"):
        run_full_pipeline_replay(dgp_mode=mode, tmp_root=tmp_path)
    _assert_no_side_effects(tmp_path)


@pytest.mark.parametrize("seed", [-1, True, 1.5, "42"])
def test_invalid_seed_is_refused(tmp_path: Path, seed: Any) -> None:
    with pytest.raises(ReplayConfigurationError, match="seed must be a non-negative int"):
        run_full_pipeline_replay(seed=seed, tmp_root=tmp_path)
    _assert_no_side_effects(tmp_path)


def test_tmp_root_must_be_a_path(tmp_path: Path) -> None:
    with pytest.raises(ReplayConfigurationError, match="must be a pathlib.Path"):
        run_full_pipeline_replay(tmp_root=str(tmp_path))  # type: ignore[arg-type]
    _assert_no_side_effects(tmp_path)


def test_tmp_root_must_exist(tmp_path: Path) -> None:
    with pytest.raises(ReplayConfigurationError, match="existing directory"):
        run_full_pipeline_replay(tmp_root=tmp_path / "missing")
    _assert_no_side_effects(tmp_path)


def test_tmp_root_must_be_empty(tmp_path: Path) -> None:
    (tmp_path / LEDGER_FILENAME).write_text("previous ledger", encoding="utf-8")
    with pytest.raises(ReplayConfigurationError, match="must be empty"):
        run_full_pipeline_replay(tmp_root=tmp_path)
    assert [p.name for p in tmp_path.iterdir()] == [LEDGER_FILENAME]
    assert (tmp_path / LEDGER_FILENAME).read_text(encoding="utf-8") == "previous ledger"


def test_tmp_root_inside_the_repository_is_refused() -> None:
    target = Path(__file__).resolve().parent
    before = sorted(p.name for p in target.iterdir())
    with pytest.raises(ReplayConfigurationError, match="outside the repository"):
        run_full_pipeline_replay(tmp_root=target)
    assert sorted(p.name for p in target.iterdir()) == before


def test_tmp_root_inside_an_external_repo_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    external = tmp_path / "crypto_research"
    inside = external / "scratch"
    inside.mkdir(parents=True)
    monkeypatch.setattr(replay, "_EXTERNAL_REPOS", (external,))
    with pytest.raises(ReplayConfigurationError, match="outside the repository"):
        run_full_pipeline_replay(tmp_root=inside)
    _assert_no_side_effects(inside)


# --------------------------------------------------------------------------------------
# ReplayReport enforces T06 on every construction path
# --------------------------------------------------------------------------------------

_SMOKE: dict[str, Any] = {
    "n_runs": 2,
    "classification": "PIPELINE_SMOKE_TEST",
    "estimated_fdr": None,
    "leakage_detected_count": 0,
    "ledger_complete": True,
    "caveat_notice": CAVEAT_NOTICE,
}
_REPEATED: dict[str, Any] = {
    **_SMOKE,
    "n_runs": 20,
    "classification": "REPEATED_FALSE_DISCOVERY_EXPERIMENT",
    "estimated_fdr": 0.05,
}


def _report(base: dict[str, Any], **changes: Any) -> ReplayReport:
    arguments: dict[str, Any] = {**base, **changes}
    return ReplayReport(**arguments)


def test_valid_reports_construct() -> None:
    assert _report(_SMOKE).estimated_fdr is None
    assert _report(_SMOKE, n_runs=1).n_runs == 1
    assert _report(_REPEATED).estimated_fdr == 0.05
    assert _report(_REPEATED, estimated_fdr=None).estimated_fdr is None


@pytest.mark.parametrize(
    ("changes", "error", "message"),
    [
        ({"estimated_fdr": 0.0}, ValueError, "PIPELINE_SMOKE_TEST with estimated_fdr=None"),
        (
            {"classification": "REPEATED_FALSE_DISCOVERY_EXPERIMENT"},
            ValueError,
            "PIPELINE_SMOKE_TEST with estimated_fdr=None",
        ),
        ({"n_runs": 5}, ValueError, "neither a smoke test nor repeated"),
        ({"n_runs": 0}, ValueError, "positive int"),
        ({"n_runs": True}, ValueError, "positive int"),
        ({"leakage_detected_count": -1}, ValueError, "non-negative int"),
        ({"leakage_detected_count": False}, ValueError, "non-negative int"),
        ({"ledger_complete": 1}, TypeError, "must be a bool"),
        ({"caveat_notice": "Synthetic replay passed."}, ValueError, "fixed synthetic-replay"),
        (
            {"caveat_notice": CAVEAT_NOTICE + " FDR verified."},
            ValueError,
            "must not claim a verified FDR",
        ),
    ],
)
def test_smoke_report_guards(changes: dict[str, Any], error: type[Exception], message: str) -> None:
    with pytest.raises(error, match=re.escape(message)):
        _report(_SMOKE, **changes)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"classification": "PIPELINE_SMOKE_TEST"}, "are a REPEATED_FALSE_DISCOVERY_EXPERIMENT"),
        ({"estimated_fdr": 1.5}, "finite float in [0, 1]"),
        ({"estimated_fdr": -0.1}, "finite float in [0, 1]"),
        ({"estimated_fdr": math.nan}, "finite float in [0, 1]"),
        ({"estimated_fdr": True}, "finite float in [0, 1]"),
        ({"estimated_fdr": 1}, "finite float in [0, 1]"),
    ],
)
def test_repeated_report_guards(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=re.escape(message)):
        _report(_REPEATED, **changes)


# --------------------------------------------------------------------------------------
# pure replay helpers
# --------------------------------------------------------------------------------------


def _bars() -> pl.DataFrame:
    return pl.DataFrame(
        {
            "ts": [0, BAR_MS, 0, BAR_MS],
            "symbol": ["SYNTH_001", "SYNTH_001", "SYNTH_002", "SYNTH_002"],
        }
    ).with_columns(pl.col("ts").cast(pl.Int64))


def _signals(**changes: Any) -> pl.DataFrame:
    bars = _bars()
    frame = bars.with_columns(
        pl.lit("c:v1").alias("candidate_id"),
        pl.lit(0.25).alias("target"),
        pl.col("ts").alias("event_ms"),
        (pl.col("ts") + BAR_MS - 1).alias("available_ms"),
        (pl.col("ts") + BAR_MS - 1).alias("decision_ms"),
        (pl.col("ts") + BAR_MS).alias("execution_ms"),
    )
    return frame.with_columns(**changes) if changes else frame


def test_valid_signals_have_no_problem() -> None:
    assert replay._signal_problems(_signals(), _bars(), ["c:v1"]) == {}


@pytest.mark.parametrize(
    ("frame", "message"),
    [
        (_signals().drop("decision_ms"), "lacks columns ['decision_ms']"),
        (pl.concat([_signals(), _signals(candidate_id=pl.lit("x:v1"))]), "unregistered"),
        (pl.concat([_signals(), _signals().head(1)]), "every bar exactly once"),
        (_signals().head(3), "every bar exactly once"),
        (_signals(ts=pl.col("ts") + 7), "not supplied"),
        (_signals(target=pl.lit(None, dtype=pl.Float64)), "finite"),
        (_signals(target=pl.lit(math.inf)), "finite"),
        (_signals(target=pl.lit(-1.5)), "within [-1, 1]"),
        (_signals(event_ms=pl.col("ts") + 1), "market clock"),
        (_signals(available_ms=pl.col("ts") + BAR_MS), "market clock"),
        (_signals(decision_ms=pl.col("ts")), "market clock"),
        (_signals(execution_ms=pl.col("ts") + BAR_MS - 1), "market clock"),
    ],
)
def test_signal_contract_violations_are_named(frame: pl.DataFrame, message: str) -> None:
    problems = replay._signal_problems(frame, _bars(), ["c:v1"])
    assert list(problems) == ["c:v1"] and message in problems["c:v1"]


def _audit(passed: bool, details: list[str] | None = None) -> dict[str, Any]:
    return {"passed": passed, "details": details or []}


def test_leakage_interpretation() -> None:
    keys = ["a:v1", "b:v1"]
    assert replay._leakage_failures({"batch": _audit(True), "candidates": {}}, keys) == (0, {})
    missing = replay._leakage_failures({}, keys)
    assert missing[0] == 0 and {tag for _, tag in missing[1].values()} == {"IMPL_DEFECT"}
    assert set(missing[1]) == set(keys)
    leaking = replay._leakage_failures(
        {
            "batch": _audit(False),
            "candidates": {
                "a:v1": _audit(False, ["prefix_truncation: FAILED"]),
                "b:v1": _audit(True),
            },
        },
        keys,
    )
    assert leaking == (1, {"a:v1": ("prefix_truncation: FAILED", "LOOKAHEAD_LEAKAGE")})
    unattributed = replay._leakage_failures(
        {"batch": _audit(False), "candidates": {"a:v1": _audit(False)}}, keys
    )
    assert unattributed[0] == 1
    assert unattributed[1]["b:v1"][1] == "IMPL_DEFECT"
    unexplained = replay._leakage_failures(
        {"batch": _audit(False), "candidates": {"a:v1": _audit(True), "b:v1": _audit(True)}},
        keys,
    )
    assert unexplained[0] == 0
    assert {reason for reason, _ in unexplained[1].values()} == {
        "the batch failed its leakage audit but no single candidate did"
    }


def _factsheet() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(
        (_REPO_ROOT / "silos" / "crypto" / "factsheet.yaml").read_text(encoding="utf-8")
    )
    return loaded


def test_costs_follow_the_pessimistic_stage3_profile() -> None:
    factsheet = _factsheet()
    profile = factsheet["cost_models"][factsheet["stage_3_primary"]]
    rate = (
        profile["one_way_fee_bp"] + replay._SYNTHETIC_TICK_BP * profile["one_way_slippage_ticks"]
    ) / 1e4
    weights = np.array([[0.5, -0.5], [0.5, 0.5], [0.0, 0.5]])
    forward = np.array([[0.01, 0.0], [0.0, 0.02], [0.03, -0.01]])
    perf = replay._performance(weights, forward, factsheet)
    turnover = np.array([1.0, 1.0, 0.5])
    np.testing.assert_allclose(perf.gross, [0.005, 0.01, -0.005])
    np.testing.assert_allclose(perf.net, perf.gross - turnover * rate)
    assert perf.cost["scenario"] == "perp:stress/robust_1"


def _perf(gross: list[float], net: list[float], feasible: bool = True) -> Any:
    return replay._Performance(
        np.asarray(gross), np.asarray(net), {"feasible_under_pessimistic": feasible}
    )


_RISING = [0.01 + 0.001 * (i % 3) for i in range(40)]
_NOISY = [0.001 * ((-1) ** i) for i in range(40)]


@pytest.mark.parametrize(
    ("perf", "stages", "tag"),
    [
        (_perf(_NOISY, _NOISY), 2, "INSUFFICIENT_EVIDENCE"),
        (_perf(_RISING, _NOISY), 3, "ECONOMIC_THRESHOLD_NOT_MET"),
        (_perf(_RISING, _RISING, feasible=False), 3, "ECONOMIC_THRESHOLD_NOT_MET"),
        (
            _perf(_RISING, [3 * x for x in _RISING[:20]] + [-0.001 + n for n in _NOISY[:20]]),
            4,
            "INSUFFICIENT_EVIDENCE",
        ),
    ],
)
def test_stage_rules_stop_at_the_first_failed_stage(perf: Any, stages: int, tag: str) -> None:
    verdicts = replay._stage_verdicts(perf)
    assert [v.stage for v in verdicts] == list(range(stages))
    assert all(v.decision is VerdictDecision.ADVANCE for v in verdicts[:-1])
    last = verdicts[-1]
    assert last.evidence is EvidenceStatus.INCONCLUSIVE and last.decision is VerdictDecision.REJECT
    assert last.tags == (tag,) and last.execution is ExecutionStatus.VALID


def test_stage_rules_advance_a_consistent_profitable_candidate() -> None:
    verdicts = replay._stage_verdicts(_perf(_RISING, _RISING))
    assert [(v.stage, v.decision) for v in verdicts] == [
        (stage, VerdictDecision.ADVANCE) for stage in range(4)
    ]
    assert all(v.evidence is EvidenceStatus.SUPPORTED_IN_SCOPE for v in verdicts)


def test_triage_marks_an_exact_duplicate() -> None:
    first = replay._Candidate("card_a", 1, "MOMENTUM", 4, 8)
    twin = replay._Candidate("card_b", 1, "MOMENTUM", 4, 8)
    other = replay._Candidate("card_c", 1, "REVERSAL", 4, 8)
    triaged = replay._triage([first, twin, other], ["SYNTH_001"])
    assert [label for _, label in triaged] == ["READY", "EXACT_DUPLICATE", "READY"]


def _cost_result(**changes: Any) -> CostFeasibilityResult:
    fields: dict[str, Any] = {
        "method": "perp:stress/robust_1",
        "order_type": "TAKER",
        "capital_base": "NAV",
        "expected_gross_pnl_ratio": 0.0,
        "turnover_notional_ratio": 2.5,
        "pessimistic_cost_ratio": 0.01,
        "base_cost_ratio": 0.005,
        "zero_fee_info_ratio": 0.0,
        "c_star_one_way_bp": None,
        "feasible_under_pessimistic": False,
        "blocked_reason": None,
    }
    fields.update(changes)
    return CostFeasibilityResult(**fields)


_COST_WEIGHTS = np.array([[0.5, -0.5], [0.5, 0.5], [0.0, 0.5]])
_COST_FORWARD = np.array([[0.01, 0.0], [0.0, 0.02], [0.03, -0.01]])


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        (
            {"pessimistic_cost_ratio": None, "blocked_reason": "no taker profile"},
            "taker cost model unavailable: no taker profile",
        ),
        (
            {"turnover_notional_ratio": None, "blocked_reason": "no turnover"},
            "taker cost model unavailable: no turnover",
        ),
        # The model priced a different turnover than the replay traded.
        ({"turnover_notional_ratio": 5.0}, "per-bar costs do not reconcile"),
    ],
)
def test_cost_model_failures_stop_the_replay(
    monkeypatch: pytest.MonkeyPatch, changes: dict[str, Any], message: str
) -> None:
    def fake(*_: Any, **__: Any) -> CostFeasibilityResult:
        return _cost_result(**changes)

    monkeypatch.setattr(replay, "compute_pessimistic_cost_and_c_star", fake)
    with pytest.raises(RuntimeError, match=re.escape(message)):
        replay._performance(_COST_WEIGHTS, _COST_FORWARD, _factsheet())


def test_cost_model_stub_that_reconciles_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    # Control for the guard above: the same stub with a consistent total passes.
    def fake(*_: Any, **__: Any) -> CostFeasibilityResult:
        return _cost_result(pessimistic_cost_ratio=0.01, turnover_notional_ratio=2.5)

    monkeypatch.setattr(replay, "compute_pessimistic_cost_and_c_star", fake)
    perf = replay._performance(_COST_WEIGHTS, _COST_FORWARD, _factsheet())
    np.testing.assert_allclose(perf.gross - perf.net, np.array([1.0, 1.0, 0.5]) * 0.004)


def test_selection_scores_rank_an_undefined_t_last() -> None:
    assert replay._score(0.0) == 0.0
    assert replay._score(None) == -math.inf
    defined = replay._Assessed(
        replay._Candidate("card_b", 1, "MOMENTUM", 1, 1),
        [],
        None,
        _perf([0.0, 0.0, 0.0], [0.001, -0.001, 0.0]),
    )
    undefined = replay._Assessed(replay._Candidate("card_a", 1, "MOMENTUM", 1, 1), [], None, None)
    assert min([undefined, defined], key=replay._selection_key) is defined


# --------------------------------------------------------------------------------------
# DGP guards and invariants
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "error", "message"),
    [
        ({"n_symbols": 1}, ValueError, "n_symbols must be between 2 and 999, got 1"),
        ({"n_symbols": 1000}, ValueError, "n_symbols must be between 2 and 999, got 1000"),
        ({"n_symbols": True}, TypeError, "n_symbols must be an int, got bool"),
        ({"n_symbols": 12.0}, TypeError, "n_symbols must be an int, got float"),
        ({"n_bars": 199}, ValueError, "n_bars must be between 200 and 1000000, got 199"),
        ({"n_bars": 1_000_001}, ValueError, "n_bars must be between 200 and 1000000"),
        ({"n_bars": "2000"}, TypeError, "n_bars must be an int, got str"),
        ({"seed": -1}, ValueError, "seed must be between 0 and"),
        ({"seed": None}, TypeError, "seed must be an int, got NoneType"),
    ],
)
def test_null_panel_arguments_are_checked(
    kwargs: dict[str, Any], error: type[Exception], message: str
) -> None:
    with pytest.raises(error, match=re.escape(message)):
        generate_null_garch_factor_panel(**kwargs)


@pytest.mark.parametrize(
    ("seed", "error", "message"),
    [
        (-1, ValueError, "seed must be between 0 and"),
        (False, TypeError, "seed must be an int, got bool"),
        (2.5, TypeError, "seed must be an int, got float"),
    ],
)
def test_positive_fixture_seed_is_checked(seed: Any, error: type[Exception], message: str) -> None:
    with pytest.raises(error, match=re.escape(message)):
        generate_positive_fixtures(seed=seed)


def test_null_panel_bounds_are_accepted() -> None:
    panel = generate_null_garch_factor_panel(n_symbols=2, n_bars=200, seed=0)
    assert panel.height == 400 and panel["symbol"].unique().sort().to_list() == [
        "SYNTH_001",
        "SYNTH_002",
    ]


def test_synthetic_symbols_are_bounded() -> None:
    assert dgp.synthetic_symbols(1) == ["SYNTH_001"]
    assert dgp.synthetic_symbols(999)[-1] == "SYNTH_999"
    with pytest.raises(ValueError, match="n_symbols must be between 1 and 999, got 0"):
        dgp.synthetic_symbols(0)


@pytest.mark.parametrize(
    "returns",
    [
        np.array([[0.01, math.nan], [0.0, 0.0]]),
        np.array([[0.01, math.inf], [0.0, 0.0]]),
        np.array([[0.01, -1.0], [0.0, 0.0]]),
    ],
    ids=["nan", "inf", "total_loss"],
)
def test_panel_refuses_impossible_returns(returns: np.ndarray[Any, Any]) -> None:
    with pytest.raises(ValueError, match="finite and greater than -100%"):
        dgp._panel(np.random.default_rng(0), returns)


def test_panel_refuses_a_misaligned_feature() -> None:
    returns = np.zeros((3, 2))
    with pytest.raises(ValueError, match=re.escape("extra column 'x' must have shape (3, 2)")):
        dgp._panel(np.random.default_rng(0), returns, {"x": np.zeros((2, 3))})
    frame = dgp._panel(np.random.default_rng(0), returns, {"x": np.ones((3, 2))})
    assert frame["x"].to_list() == [1.0] * 6


def test_positive_fixtures_must_match_their_ground_truth(monkeypatch: pytest.MonkeyPatch) -> None:
    extended = {**dgp.POSITIVE_FIXTURE_TRUTH, "undocumented_alpha": {"direction": 1}}
    monkeypatch.setattr(dgp, "POSITIVE_FIXTURE_TRUTH", extended)
    with pytest.raises(RuntimeError, match="out of step"):
        dgp.generate_positive_fixtures()


def test_null_panel_preserves_market_structure() -> None:
    """09 §3.5b: volatility clustering, fat tails, a common factor and a structural break,
    with no predictable mean."""
    panel = generate_null_garch_factor_panel()
    wide = panel.pivot(on="symbol", index="ts", values="return").sort("ts").drop("ts")
    returns = wide.to_numpy()
    half = returns.shape[0] // 2

    def autocorr(values: np.ndarray[Any, Any]) -> float:
        return float(np.corrcoef(values[:-1], values[1:])[0, 1])

    squared = [autocorr(returns[:, i] ** 2) for i in range(returns.shape[1])]
    assert float(np.mean(squared)) > 0.05  # volatility clustering
    centred = returns - returns.mean(axis=0)
    kurtosis = (centred**4).mean(axis=0) / (centred**2).mean(axis=0) ** 2
    assert float(np.median(kurtosis)) > 3.5  # fat tails (normal = 3)
    corr = np.corrcoef(returns.T)
    assert float(corr[np.triu_indices_from(corr, 1)].mean()) > 0.2  # common factor
    assert float(returns[half:].std()) > 1.2 * float(returns[:half].std())  # structural break
    levels = [autocorr(returns[:, i]) for i in range(returns.shape[1])]
    assert abs(float(np.mean(levels))) < 0.05  # no predictable mean


def _audit_bars() -> pl.DataFrame:
    return generate_null_garch_factor_panel(n_symbols=2, n_bars=200, seed=3).select(
        "ts", "symbol", "open", "high", "low", "close", "volume"
    )


def test_audit_output_must_be_an_object(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = (
        "import sys\nfrom pathlib import Path\n"
        "(Path(sys.argv[1]) / 'audit.json').write_text('[]', encoding='utf-8')\n"
    )
    monkeypatch.setattr(replay, "_AUDIT_RUN", script)
    with pytest.raises(TypeError, match="leakage audit output must be a JSON object"):
        replay._audit(tmp_path, replay._STRATEGY_SOURCE, {"candidates": []}, _audit_bars(), 1)
    assert list(tmp_path.iterdir()) == []  # the audit directory is removed


def test_audit_of_the_fixture_strategy_passes(tmp_path: Path) -> None:
    params = {
        "candidates": [
            {"candidate_id": "c:v1", "family": "MOMENTUM", "lookback_bars": 4, "horizon_bars": 8}
        ]
    }
    result = replay._audit(tmp_path, replay._STRATEGY_SOURCE, params, _audit_bars(), 1)
    assert result["batch"]["passed"] is True and result["candidates"] == {}
    assert list(tmp_path.iterdir()) == []
