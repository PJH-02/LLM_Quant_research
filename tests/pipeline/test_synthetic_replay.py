"""T3_03: full-pipeline synthetic replay (09 §3.5b, E1 T06, F01, UD-01) and its synthetic DGPs.

Docker tests run the real replay: mock CLI skills, the shared campaign policy (triage,
registration, MVS bundle, Own judge), Tier A containers, an isolated leakage audit and one
Zone A append-only ledger per run under pytest ``tmp_path``. Guard tests call the code with
one invalid input at a time and check that nothing was written.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
import subprocess
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

import numpy as np
import polars as pl
import pytest
import yaml

import evaluation.synthetic.full_pipeline_replay as replay
from core.contracts import (
    EvidenceStatus,
    OwnLifecycleState,
    VerdictDecision,
    ZoneId,
)
from core.exceptions import PolicyViolationError
from core.schemas import HypothesisCard, VerdictRecord
from evaluation.own_judge import OwnStage0To3Judge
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
    MANDATE_PATH,
    ReplayConfigurationError,
    ReplayReport,
    ledger_path,
    repeated_notice,
    run_full_pipeline_replay,
    smoke_notice,
    verify_replay_ledger,
)
from registry.ledger import AppendOnlyLedger
from research.hypothesis import DeterministicTriageEngine, load_mandate_policy
from research.hypothesis.registration import resolve_mandate_policy

_REPO_ROOT = Path(__file__).resolve().parents[2]
_C1_PATH = _REPO_ROOT / "policies" / "mandates" / "crypto_evrl_lite_c1.yaml"
_CAMPAIGN = "SYNTH_REPLAY_T3_03"
_SYMBOL = re.compile(r"^SYNTH_\d{3}$")
_REAL_NAMES = ("BTC", "ETH", "USDT", "SOL", "BNB", "XRP", "KOSPI", "KOSDAQ", "SPY")
# A real ticker starts a token (BTC, BTCUSDT, SOL-PERP); inside a word (UNRESOLVED) it is not one.
_REAL_TOKEN = re.compile(r"(?<![A-Za-z])(?:" + "|".join(_REAL_NAMES) + ")")
_REAL_DATE = re.compile(r"20(?:19|2[0-6])-[01]\d-[0-3]\d")
_EPOCH_2020_MS = 1_577_836_800_000  # 2020-01-01T00:00:00Z
_IS_ROWS = 12 * 1_000  # IS bars passed to Tier A: 12 symbols x 1000 bars
_HISTORY_ROWS = 12 * 1_600  # hold-out history: IS warm-up plus hold-out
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


def _json(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


def _open(path: Path) -> AppendOnlyLedger:
    ledger = AppendOnlyLedger(path, ZoneId.ZONE_A)
    ledger.initialize()
    return ledger


@dataclass(frozen=True)
class _Replay:
    report: ReplayReport
    root: Path

    def path(self, run: int = 1) -> Path:
        return ledger_path(self.root, run)

    def ledger(self, run: int = 1) -> AppendOnlyLedger:
        return _open(self.path(run))

    def rows(self, table: str, run: int = 1, **filters: Any) -> list[dict[str, Any]]:
        return self.ledger(run).query_events(table=table, filters=filters or None, limit=100_000)

    def events(self, kind: str, run: int = 1) -> list[dict[str, Any]]:
        return [_json(row["payload_json"]) for row in self.rows("events", run, event_type=kind)]

    def plan(self, run: int = 1) -> dict[str, Any]:
        [row] = self.rows("cycle_plans", run)
        payload: dict[str, Any] = _json(row["payload_json"])
        return payload

    def triaged(self, run: int = 1) -> list[str]:
        [batch] = self.events("TRIAGE_BATCH", run)
        return [
            f"{d['card_id']}:v{d['card_version']}"
            for d in batch["decisions"]
            if d["next_lifecycle_state"] == "TRIAGED"
        ]


def _docker_leftovers() -> list[str]:
    listed = subprocess.run(
        ["docker", "ps", "-a", "--filter", f"name={CONTAINER_PREFIX}", "--format", "{{.Names}}"],
        check=True,
        capture_output=True,
        encoding="utf-8",
    )
    return [line for line in listed.stdout.splitlines() if line.strip()]


def _run(
    root: Path, *, n_runs: int, dgp_mode: Literal["null", "positive"], seed: int = 42
) -> _Replay:
    report = run_full_pipeline_replay(n_runs=n_runs, dgp_mode=dgp_mode, seed=seed, tmp_root=root)
    return _Replay(report, root)


@pytest.fixture(scope="module")
def smoke_null(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_Replay]:
    yield _run(tmp_path_factory.mktemp("smoke_null"), n_runs=2, dgp_mode="null")
    assert _docker_leftovers() == []


@pytest.fixture(scope="module")
def smoke_positive(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_Replay]:
    yield _run(tmp_path_factory.mktemp("smoke_positive"), n_runs=1, dgp_mode="positive")
    assert _docker_leftovers() == []


def _copy_ledger(source: Path, target: Path) -> Path:
    with closing(sqlite3.connect(source)) as src, closing(sqlite3.connect(target)) as dst:
        src.backup(dst)
    return target


def _tamper(source: Path, target: Path, sql: str, *args: Any, rows: int = 1) -> AppendOnlyLedger:
    """Change a copy of a ledger (test-only: its append-only triggers are dropped)."""
    path = _copy_ledger(source, target)
    with closing(sqlite3.connect(path)) as conn:
        triggers = conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'").fetchall()
        for (name,) in triggers:
            conn.execute(f'DROP TRIGGER "{name}"')
        changed = conn.execute(sql, args).rowcount
        conn.commit()
    assert changed == rows, f"tamper changed {changed} rows, expected {rows}: {sql}"
    return _open(path)


def _assert_no_side_effects(root: Path) -> None:
    assert list(root.iterdir()) == []


def _factsheet() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(
        (_REPO_ROOT / "silos" / "crypto" / "factsheet.yaml").read_text(encoding="utf-8")
    )
    return loaded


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
        assert report.caveat_notice == smoke_notice(failed=0, runs=runs)
        assert CAVEAT_NOTICE in report.caveat_notice
        assert sorted(p.name for p in result.root.iterdir()) == [
            *(f"run_{i:02d}" for i in range(1, runs + 1)),
            "work",
        ]
        for run in range(1, runs + 1):
            ledger = result.ledger(run)
            assert verify_replay_ledger(ledger, _CAMPAIGN) == []
            started = result.events("REPLAY_RUN_STARTED", run)
            assert [event["classification"] for event in started] == ["PIPELINE_SMOKE_TEST"]
            assert started[0]["mandate_id"] == "synthetic_replay_t3_03"
            plan = result.plan(run)
            assert plan["run_status"] == "EVALUABLE" and plan["operational_failures"] == []
            # The procedure really ran: fixed observation, bounded EDA, a full batch of
            # validated cards, shared triage (M = 4 plus at most one audit), Tier A tests.
            assert len(result.rows("observations", run)) == 3
            assert 1 <= len(result.rows("eda_requests", run)) <= 3
            [batch] = result.events("TRIAGE_BATCH", run)
            assert len(batch["decisions"]) == 8 and batch["m_limit"] == 4
            triaged = result.triaged(run)
            assert 1 <= len(triaged) <= 5
            cards = result.rows("cards", run)
            assert {f"{c['card_id']}:v{c['version']}" for c in cards if c["version"] == 1} == set(
                triaged
            )
            skills = {e["skill"] for e in result.events("MOCK_CLI_INVOCATION", run)}
            assert skills >= {"eda_plan", "eda_interpret", "hypothesis_card", "implement_and_debug"}
            runs_rows = result.rows("runs", run)
            payloads = [_json(r["payload_json"]) for r in runs_rows]
            assert {p["sandbox_mode"] for p in payloads} == {"DOCKER_TIER_A"}
            assert {p["leakage_audit_mode"] for p in payloads} == {
                "HOST_INTERPRETER_TRUSTED_FIXTURE"
            }
            assert {r["execution_status"] for r in runs_rows} == {"VALID"}
            # Verdicts come from the shared Own judge under the synthetic mandate.
            for verdict in result.rows("verdicts", run):
                record = _json(verdict["payload_json"])
                assert record["policy_version"] == "synthetic_replay_t3_03@1.0"
                assert record["evidence_scope"]["mandate_id"] == "synthetic_replay_t3_03"
                assert record["evidence_scope"]["period_start"].startswith("1901-")
            # T06: no path writes a false-discovery number or a verified-FDR claim.
            for table in ("events", "cycle_plans", "verdicts"):
                for row in result.rows(table, run):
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
    # Where a calendar is needed it is the fictional 1900s one, never a real trading day.
    assert dgp.synthetic_date(0).isoformat() == "1900-01-01"
    assert dgp.synthetic_date(1999).isoformat() == "1905-06-23"
    text = MANDATE_PATH.read_text(encoding="utf-8")
    assert not _REAL_DATE.search(text)
    assert not _REAL_TOKEN.search(text)


@pytest.mark.docker
def test_replay_ledger_payloads_carry_no_real_asset_names_or_dates(
    smoke_null: _Replay, smoke_positive: _Replay
) -> None:
    scanned = 0
    for path in (smoke_null.path(1), smoke_null.path(2), smoke_positive.path(1)):
        with closing(sqlite3.connect(path)) as conn:
            tables = [
                row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            ]
            for table in tables:
                columns = [row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')]
                for column in (c for c in columns if c in _PAYLOAD_COLUMNS):
                    for (value,) in conn.execute(f'SELECT "{column}" FROM "{table}"'):
                        text = str(value)
                        scanned += 1
                        assert not _REAL_DATE.search(text), (table, column, text[:200])
                        found = _REAL_TOKEN.search(text)
                        assert found is None, (table, column, text[:200])
    assert scanned > 200


@pytest.mark.docker
def test_null_winner_passes_same_spec_placebo_while_replay_flags_selection_bias(
    smoke_null: _Replay, smoke_positive: _Replay
) -> None:
    [diagnostic] = smoke_null.events("REPLAY_SELECTION_DIAGNOSTIC", 1)
    assert diagnostic["status"] == "APPLICABLE" and diagnostic["diagnostic_only"] is True
    # The diagnostic winner is the IS leader tuned in-sample on the noise panel.
    assert diagnostic["tuned_from"] in smoke_null.triaged(1)
    fixed = diagnostic["fixed_strategy_placebo"]
    assert fixed["status"] == "APPLICABLE" and fixed["draws"] == 50
    assert fixed["real_sharpe"] > fixed["placebo_p95"] and fixed["passed"] is True
    selection = diagnostic["selection_inclusive_null"]
    assert selection["draws"] == 50
    assert diagnostic["tuned_net_t"] <= selection["p95_selected_net_t"]
    assert selection["passed"] is False
    assert diagnostic["selection_bias_flagged"] is True
    assert diagnostic["promotion"].startswith("NONE")
    # Separate from eligibility: the tuned positions are never registered or frozen, and on
    # the noise panel no registered card survives the shared Stage 3 judge.
    for run in (1, 2):
        cards = smoke_null.rows("cards", run)
        assert all(card["version"] == 1 for card in cards)
        assert smoke_null.events("REPLAY_FREEZE", run) == []
        assert smoke_null.events("HOLDOUT_EVALUATED", run) == []
        assert len(smoke_null.events("REPLAY_NO_FREEZE", run)) == 1
        for verdict in smoke_null.rows("verdicts", run):
            if verdict["stage"] == 3:
                assert verdict["decision"] == "REJECT"
                assert verdict["evidence_status"] == "INCONCLUSIVE"
                assert "ECONOMIC_THRESHOLD_NOT_MET" in _json(verdict["failure_tags_json"])
        kinds = {row["event_type"] for row in smoke_null.rows("events", run)}
        assert not kinds & {"FREEZE_PENDING", "LIVE_PILOT_READY", "REPORTED", "OOS_EVALUATED"}

    # Control: with a planted mechanism the eligible winner is the planted family, it was
    # refined from an eligible parent and it is confirmed on the hold-out.
    [planted] = smoke_positive.events("REPLAY_SELECTION_DIAGNOSTIC")
    assert planted["selection_bias_flagged"] is False
    [freeze] = smoke_positive.events("REPLAY_FREEZE")
    truth = POSITIVE_FIXTURE_TRUTH["weak_linear_alpha"]["mechanism_family"]
    positive_cards = {f"{c['card_id']}:v{c['version']}": c for c in smoke_positive.rows("cards")}
    spec = _json(positive_cards[freeze["card"]]["payload_json"])["card"]
    assert spec["map_cell"]["mechanism_family"] == truth
    [holdout] = smoke_positive.events("HOLDOUT_EVALUATED")
    assert holdout["card"] == freeze["card"] and holdout["leakage_audit"] == "PASSED"
    assert holdout["status"] == "HOLDOUT_CONFIRMED" and holdout["net_t"] >= 2.0
    plan = smoke_positive.plan()
    assert plan["discovery"] is True and plan["false_discovery"] is False
    assert plan["refinements"] == 1


# --------------------------------------------------------------------------------------
# UD-01: the shared campaign policy decides eligibility (MAJOR 1 parity)
# --------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def policy() -> Any:
    return replay._load_policy()


@pytest.fixture(scope="module")
def positive_market() -> replay._Market:
    return replay._market(replay._panel("positive", replay._run_seed(42, 0)))


@pytest.fixture(scope="module")
def null_market() -> replay._Market:
    return replay._market(replay._panel("null", replay._run_seed(42, 0)))


def _writer(path: Path, policy: Any, cycle: str = "PARITY") -> replay._RunWriter:
    return replay._RunWriter(_open(path), policy.mandate, f"{_CAMPAIGN}:{cycle}")


def _card(
    writer: replay._RunWriter,
    market: replay._Market,
    card_id: str,
    family: str,
    lookback: int,
    horizon: int,
    *,
    version: int = 1,
    parents: list[str] | None = None,
) -> HypothesisCard:
    payload = replay._card_payload(
        writer,
        card_id,
        version,
        replay._Spec(family, lookback, horizon),
        market,
        _factsheet(),
        parents or [],
    )
    return HypothesisCard.model_validate(payload)


def test_admission_matches_the_shared_triage_for_rejected_duplicate_and_over_budget_cards(
    tmp_path: Path, policy: Any, positive_market: replay._Market
) -> None:
    writer = _writer(tmp_path / "replay.sqlite", policy)
    cards = [
        _card(writer, positive_market, f"card_m{lookback:02d}", "MOMENTUM", lookback, 1)
        for lookback in (2, 3, 4, 6, 8, 12)
    ]
    duplicate = _card(writer, positive_market, "card_dup", "MOMENTUM", 2, 1)
    invalid = cards[1].model_copy(update={"card_id": "card_bad", "falsification": "  "})
    batch = [*cards, duplicate, invalid]
    decisions, registered = replay._admit(
        writer, DeterministicTriageEngine(_factsheet(), writer.ledger), policy, batch, 7
    )
    # Parity: the replay's decisions are the shared engine's decisions on a fresh ledger.
    direct = DeterministicTriageEngine(_factsheet(), _open(tmp_path / "direct.sqlite"))
    assert decisions == direct.triage_batch(batch, mandate=policy.mandate, m_limit=4, seed=7)
    by_id = {d.card_id: d for d in decisions}
    assert by_id["card_dup"].is_exact_duplicate
    assert by_id["card_dup"].next_lifecycle_state is OwnLifecycleState.EXACT_DUPLICATE
    assert by_id["card_bad"].next_lifecycle_state is OwnLifecycleState.INVALID
    over_budget = [d for d in decisions if "not selected within M=4" in d.reason]
    assert over_budget and all(
        d.next_lifecycle_state is OwnLifecycleState.DEFERRED for d in over_budget
    )
    triaged = {d.card_id for d in decisions if d.next_lifecycle_state is OwnLifecycleState.TRIAGED}
    assert 4 <= len(triaged) <= 5
    # Only triaged cards are registered, each through the shared spec lock.
    assert {entry.card.card_id for entry in registered} == triaged
    rows = writer.ledger.query_events(table="cards", limit=100)
    assert {row["card_id"] for row in rows} == triaged
    locks = writer.ledger.query_events(table="events", filters={"event_type": "SPEC_LOCKED"})
    assert {_json(lock["payload_json"])["card_id"] for lock in locks} == triaged
    for lock in locks:
        assert _json(lock["payload_json"])["mandate_id"] == "synthetic_replay_t3_03"


def test_refinement_over_the_root_cap_is_recorded_and_never_executed(
    tmp_path: Path, policy: Any, positive_market: replay._Market
) -> None:
    writer = _writer(tmp_path / "replay.sqlite", policy)
    root = _card(writer, positive_market, "card_root", "MOMENTUM", 4, 1)
    assert replay._register(writer, root) is not None
    for version, lookback in ((2, 8), (3, 16)):
        child = _card(
            writer,
            positive_market,
            "card_root",
            "MOMENTUM",
            lookback,
            1,
            version=version,
            parents=[f"card_root:v{version - 1}"],
        )
        assert replay._register(writer, child) is not None
    capped = _card(
        writer, positive_market, "card_root", "MOMENTUM", 32, 1, version=4, parents=["card_root:v3"]
    )
    assert policy.budgets.max_refinements_per_root == 2
    assert replay._register(writer, capped) is None
    versions = [row["version"] for row in writer.ledger.query_events(table="cards", limit=100)]
    assert sorted(versions) == [1, 2, 3]
    [limit] = writer.ledger.query_events(table="events", filters={"event_type": "REFINEMENT_LIMIT"})
    assert _json(limit["payload_json"])["card"] == "card_root:v4"


def _assessed(
    writer: replay._RunWriter, market: replay._Market, card: HypothesisCard, spec_hash: str
) -> replay._Assessed:
    spec = replay._spec(card)
    weights = market.weights(spec, replay._DISCOVERY_END, replay._IS_END - 1)
    forward = market.forward(replay._DISCOVERY_END, replay._IS_END - 1)
    perf = replay._performance(weights, forward, _factsheet())
    verdicts = replay._judge(writer, OwnStage0To3Judge(), card, weights, forward, perf, 3)
    return replay._Assessed(card, spec_hash, verdicts, weights, perf)


def test_only_a_stage_3_advance_is_refined_selected_or_frozen(
    tmp_path: Path, policy: Any, positive_market: replay._Market, null_market: replay._Market
) -> None:
    writer = _writer(tmp_path / "replay.sqlite", policy)
    eligible = _assessed(
        writer, positive_market, _card(writer, positive_market, "card_e", "MOMENTUM", 4, 1), "h1"
    )
    rejected = _assessed(
        writer, null_market, _card(writer, null_market, "card_r", "MOMENTUM", 4, 8), "h2"
    )
    assert [v.stage for v in map(_stage, eligible.verdicts)] == [0, 1, 2, 3]
    assert eligible.eligible and eligible.lifecycle is OwnLifecycleState.IS_EVALUATED
    final = rejected.verdicts[-1]
    assert final.evidence_status is EvidenceStatus.INCONCLUSIVE
    assert final.decision is VerdictDecision.REJECT and not rejected.eligible
    # A rejected parent is terminal: no refinement, no selection, no freeze.
    assert replay._refinement_parent([rejected]) is None
    assert replay._winner([rejected]) is None
    assert replay._refinement_parent([rejected, eligible]) is eligible
    assert replay._winner([rejected, eligible]) is eligible
    # Even with a far larger IS t-statistic a rejected card stays out.
    assert rejected.performance is not None and eligible.performance is not None
    boosted = replace(
        rejected, performance=replace(rejected.performance, net=eligible.performance.net + 0.01)
    )
    assert boosted.net_t is not None and eligible.net_t is not None
    assert boosted.net_t > eligible.net_t
    assert replay._winner([boosted, eligible]) is eligible
    # REFUTED_IN_SCOPE is terminal too, and an INVALID run never qualifies.
    refuted = final.model_copy(
        update={
            "evidence_status": EvidenceStatus.REFUTED_IN_SCOPE,
            "failure_tags": ["STAT_NULL"],
        }
    )
    assert not replace(eligible, verdicts=[*eligible.verdicts[:3], refuted]).eligible
    invalid = replay._invalid(writer, eligible.card, "contract", "IMPL_DEFECT")
    assert not replace(eligible, verdicts=invalid).eligible
    # A refined version is only offered for an eligible first version.
    child = replace(eligible, card=eligible.card.model_copy(update={"version": 2}))
    assert replay._refinement_parent([child]) is None


@dataclass(frozen=True)
class _Stage:
    stage: int


def _stage(verdict: VerdictRecord) -> _Stage:
    return _Stage(replay._verdict_stage(verdict))


def test_judge_verdicts_follow_the_shared_rules(
    tmp_path: Path, policy: Any, positive_market: replay._Market
) -> None:
    writer = _writer(tmp_path / "replay.sqlite", policy)
    card = _card(writer, positive_market, "card_j", "MOMENTUM", 4, 1)
    item = _assessed(writer, positive_market, card, "h")
    for stage, verdict in enumerate(item.verdicts):
        assert verdict.evidence_scope is not None
        assert verdict.evidence_scope["stage"] == stage
        assert verdict.evidence_scope["mandate_id"] == "synthetic_replay_t3_03"
        mvs: Any = verdict.uncertainty["mvs"]
        assert mvs["stage"] == max(1, stage)
        assert verdict.run_id == f"run_card_j_v1_s{stage}"
    # A cost the judge cannot price is not ADVANCE at Stage 3 (shared economic rule).
    assert item.performance is not None
    blocked = replace(
        item.performance, cost=replace(item.performance.cost, feasible_under_pessimistic=False)
    )
    assert item.weights is not None
    forward = positive_market.forward(replay._DISCOVERY_END, replay._IS_END - 1)
    verdicts = replay._judge(writer, OwnStage0To3Judge(), card, item.weights, forward, blocked, 3)
    assert verdicts[-1].decision is VerdictDecision.REJECT
    assert "COST" in verdicts[-1].failure_tags


# --------------------------------------------------------------------------------------
# repeated experiment and operational failures (MAJOR 3)
# --------------------------------------------------------------------------------------


@pytest.mark.docker
def test_twenty_runs_are_a_repeated_experiment_with_measured_fdr(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    result = _run(tmp_path_factory.mktemp("repeated_null"), n_runs=20, dgp_mode="null")
    report = result.report
    assert report.classification == "REPEATED_FALSE_DISCOVERY_EXPERIMENT"
    assert report.ledger_complete is True and report.leakage_detected_count == 0
    false_discoveries = 0
    for run in range(1, 21):
        assert verify_replay_ledger(result.ledger(run), _CAMPAIGN) == []
        plan = result.plan(run)
        assert plan["run_status"] == "EVALUABLE"
        confirmed = [
            h for h in result.events("HOLDOUT_EVALUATED", run) if h["status"] == "HOLDOUT_CONFIRMED"
        ]
        # Under the null DGP every discovery is false.
        assert plan["discovery"] is bool(confirmed)
        assert plan["false_discovery"] is plan["discovery"]
        false_discoveries += int(plan["false_discovery"])
    assert report.estimated_fdr == false_discoveries / 20
    assert report.caveat_notice == repeated_notice(evaluable=20, runs=20, mode="null")
    assert _docker_leftovers() == []


@pytest.mark.docker
def test_failed_runs_never_produce_a_false_discovery_estimate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_: Any, **__: Any) -> pl.DataFrame:
        raise replay._SandboxFailure("Tier A injected failure")

    monkeypatch.setattr(replay, "_sandbox_signals", fail)
    result = _run(tmp_path, n_runs=20, dgp_mode="null")
    report = result.report
    assert report.estimated_fdr is None
    assert report.caveat_notice == repeated_notice(evaluable=0, runs=20, mode="null")
    assert "estimated_fdr is withheld" in report.caveat_notice
    for run in range(1, 21):
        plan = result.plan(run)
        assert plan["run_status"] == "OPERATIONAL_FAILURE"
        assert {f["card"] for f in plan["operational_failures"]} == set(result.triaged(run))
        # The failure records are kept.
        verdicts = result.rows("verdicts", run)
        assert verdicts and {v["execution_status"] for v in verdicts} == {"INVALID"}
        assert verify_replay_ledger(result.ledger(run), _CAMPAIGN) == []
    assert _docker_leftovers() == []


def _outcome(*, evaluable: bool, false_discovery: bool = False) -> replay._RunOutcome:
    return replay._RunOutcome(0, evaluable, false_discovery, false_discovery)


def test_report_notices_follow_the_evaluable_run_count() -> None:
    assert repeated_notice(evaluable=20, runs=21, mode="positive").endswith(
        "over 20 evaluable runs of 21 on the synthetic positive DGP only; DGP "
        "misspecification is possible."
    )
    assert repeated_notice(evaluable=19, runs=20, mode="null").endswith(
        "only 19 of 20 runs were evaluable and at least 20 are required; estimated_fdr is withheld."
    )
    ReplayReport(
        20,
        "REPEATED_FALSE_DISCOVERY_EXPERIMENT",
        None,
        0,
        True,
        repeated_notice(evaluable=19, runs=20, mode="null"),
    )
    with pytest.raises(ValueError, match="withheld estimate must be None"):
        ReplayReport(
            20,
            "REPEATED_FALSE_DISCOVERY_EXPERIMENT",
            0.0,
            0,
            True,
            repeated_notice(evaluable=19, runs=20, mode="null"),
        )


# --------------------------------------------------------------------------------------
# replay failure paths through Docker
# --------------------------------------------------------------------------------------

_LOOP = '    for candidate in params["candidates"]:\n'
_PAST = '        past = pl.col("close") / pl.col("close").shift(lookback).over("symbol") - 1.0\n'
_SORT = '    ordered = bars.sort("symbol", "ts")\n'
_DIRECTION = '        direction = 1.0 if candidate["family"] == "MOMENTUM" else -1.0\n'
_EVENT = '                pl.col("ts").alias("event_ms"),\n'


def _source(old: str, new: str) -> str:
    assert replay._STRATEGY_SOURCE.count(old) == 1
    return replay._STRATEGY_SOURCE.replace(old, new)


# The first requested candidate looks one bar ahead; the second sizes 20x capital.
# Keyed on the strategy spec, so the batch audit and each per-candidate audit agree: momentum
# with a 4-bar lookback (8-bar blocks) reads the next close; momentum 16/1 sizes 20x capital.
_LEAK_SPEC = ("MOMENTUM", 4, 8)
_OVERSIZED_SPEC = ("MOMENTUM", 16, 1)
_LEAKY_SOURCE = _source(
    _PAST,
    _PAST
    + '        if candidate["family"] == "MOMENTUM" and lookback == 4:\n'
    + '            past = pl.col("close").shift(-1).over("symbol") / pl.col("close") - 1.0\n'
    + '        if candidate["family"] == "MOMENTUM" and lookback == 16 and horizon == 1:\n'
    + "            direction = direction * 20.0\n",
)


def _keys_by_spec(result: _Replay) -> dict[tuple[str, int, int], str]:
    out = {}
    for row in result.rows("cards"):
        card = _json(row["payload_json"])["card"]
        estimand = card["primary_estimand"]
        spec = (
            card["map_cell"]["mechanism_family"],
            estimand["lookback_bars"],
            estimand["horizon_bars"],
        )
        out[spec] = f"{row['card_id']}:v{row['version']}"
    return out


@pytest.mark.docker
def test_leaky_and_oversized_candidates_are_invalid_and_never_selected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(replay, "_STRATEGY_SOURCE", _LEAKY_SOURCE)
    result = _run(tmp_path, n_runs=1, dgp_mode="null")
    report = result.report
    assert report.leakage_detected_count == 1 and report.ledger_complete is True
    assert report.caveat_notice == smoke_notice(failed=1, runs=1)
    keys = _keys_by_spec(result)
    # Precondition (fixed seed): both defective specs were triaged and registered.
    first, second = keys[_LEAK_SPEC], keys[_OVERSIZED_SPEC]
    rest = [key for key in result.triaged() if key not in {first, second}]
    assert rest
    assert all(row["version"] == 1 for row in result.rows("cards"))
    verdicts = {f"{v['card_id']}:v{v['card_version']}": v for v in result.rows("verdicts")}
    leak, oversized = verdicts[first], verdicts[second]
    for verdict, tag in ((leak, "LOOKAHEAD_LEAKAGE"), (oversized, "IMPL_DEFECT")):
        assert verdict["execution_status"] == "INVALID" and verdict["stage"] == 0
        assert _json(verdict["failure_tags_json"]) == [tag]
    assert "prefix_truncation: FAILED" in _json(leak["payload_json"])["uncertainty"]["failure"]
    assert "within [-1, 1]" in _json(oversized["payload_json"])["uncertainty"]["failure"]
    plan = result.plan()
    assert plan["run_status"] == "OPERATIONAL_FAILURE"
    assert {f["card"] for f in plan["operational_failures"]} == {first, second}
    [diagnostic] = result.events("REPLAY_SELECTION_DIAGNOSTIC")
    assert diagnostic.get("tuned_from") not in {first, second}
    assert all(verdicts[key]["execution_status"] == "VALID" for key in rest)
    assert _docker_leftovers() == []


_CRASHING_SOURCE = _source(_SORT, '    raise RuntimeError("strategy crashed")\n' + _SORT)
# Runs on the full IS panel but raises on any truncated prefix.
_TRUNCATION_CRASH_SOURCE = _source(
    _SORT,
    f'    if bars.height < {_IS_ROWS}:\n        raise RuntimeError("prefix refused")\n' + _SORT,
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
    monkeypatch.setattr(replay, "_STRATEGY_SOURCE", source)
    result = _run(tmp_path, n_runs=1, dgp_mode="null")
    report = result.report
    assert report.leakage_detected_count == 0 and report.ledger_complete is True
    assert report.caveat_notice == smoke_notice(failed=1, runs=1)
    verdicts = result.rows("verdicts")
    assert len(verdicts) == len(result.triaged()) >= 1
    for verdict in verdicts:
        assert verdict["execution_status"] == "INVALID"
        assert _json(verdict["failure_tags_json"]) == ["IMPL_DEFECT"]
        assert reason in _json(verdict["payload_json"])["uncertainty"]["failure"]
    [diagnostic] = result.events("REPLAY_SELECTION_DIAGNOSTIC")
    assert diagnostic["status"] == "NOT_APPLICABLE"
    assert len(result.events("REPLAY_NO_FREEZE")) == 1
    assert sum(c["version"] > 1 for c in result.rows("cards")) == 0
    assert result.plan()["run_status"] == "OPERATIONAL_FAILURE"
    assert _docker_leftovers() == []


# Each source is valid on the IS panel (and on its audit prefixes) and fails only on the
# longer hold-out history or its audit.
_HOLDOUT_CRASH_SOURCE = _source(
    _SORT,
    f'    if bars.height > {_IS_ROWS}:\n        raise RuntimeError("holdout refused")\n' + _SORT,
)
_HOLDOUT_OVERSIZED_SOURCE = _source(
    _DIRECTION,
    _DIRECTION
    + f"        if bars.height > {_IS_ROWS}:\n            direction = direction * 50.0\n",
)
_HOLDOUT_NULL_CLOCK_SOURCE = _source(
    _EVENT,
    "                pl.when(\n"
    f'                    (pl.col("ts") == pl.col("ts").min()) & pl.lit(bars.height > {_IS_ROWS})\n'
    "                )\n"
    "                .then(None)\n"
    '                .otherwise(pl.col("ts"))\n'
    '                .alias("event_ms"),\n',
)
_HOLDOUT_AUDIT_CRASH_SOURCE = _source(
    _SORT,
    f"    if {_IS_ROWS} < bars.height < {_HISTORY_ROWS}:\n"
    '        raise RuntimeError("holdout prefix refused")\n' + _SORT,
)
# The reviewer's regression: momentum switches to the next close only on the hold-out history.
_HOLDOUT_LOOKAHEAD_SOURCE = _source(
    _PAST,
    _PAST
    + f'        if candidate["family"] == "MOMENTUM" and bars.height > {_IS_ROWS}:\n'
    + '            past = pl.col("close").shift(-1).over("symbol") / pl.col("close") - 1.0\n'
    + "            horizon = 1\n",
)


@pytest.mark.docker
@pytest.mark.parametrize(
    ("source", "tag", "reason", "leakage"),
    [
        (_HOLDOUT_CRASH_SOURCE, "IMPL_DEFECT", "Tier A", 0),
        (_HOLDOUT_OVERSIZED_SOURCE, "IMPL_DEFECT", "within [-1, 1]", 0),
        (_HOLDOUT_NULL_CLOCK_SOURCE, "IMPL_DEFECT", "must not be null", 0),
        (_HOLDOUT_AUDIT_CRASH_SOURCE, "IMPL_DEFECT", "leakage audit failed", 0),
        (_HOLDOUT_LOOKAHEAD_SOURCE, "LOOKAHEAD_LEAKAGE", "FAILED", 1),
    ],
    ids=["sandbox_failure", "oversized", "null_clock", "audit_failure", "lookahead"],
)
def test_invalid_holdout_is_recorded_counted_and_never_a_discovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    source: str,
    tag: str,
    reason: str,
    leakage: int,
) -> None:
    monkeypatch.setattr(replay, "_STRATEGY_SOURCE", source)
    result = _run(tmp_path, n_runs=1, dgp_mode="positive")
    report = result.report
    assert report.ledger_complete is True
    assert report.leakage_detected_count == leakage
    assert report.caveat_notice == smoke_notice(failed=1, runs=1)
    [freeze] = result.events("REPLAY_FREEZE")
    [holdout] = result.events("HOLDOUT_EVALUATED")
    assert holdout["card"] == freeze["card"]
    assert holdout["status"] == "INVALID" and holdout["failure_tag"] == tag
    assert reason in holdout["failure"] and "net_t" not in holdout
    plan = result.plan()
    assert plan["discovery"] is False and plan["run_status"] == "OPERATIONAL_FAILURE"
    assert plan["operational_failures"] == [{"card": freeze["card"], "failure_tags": [tag]}]
    assert plan["leakage_detected"] == leakage
    # The IS evaluation itself was clean: the defect shows only on the hold-out history.
    assert {v["execution_status"] for v in result.rows("verdicts")} == {"VALID"}
    assert _docker_leftovers() == []


# --------------------------------------------------------------------------------------
# ledger completeness: every record reconciled in both directions (MAJOR 4)
# --------------------------------------------------------------------------------------

_NULL_TAMPERS: list[tuple[str, str]] = [
    ("DELETE FROM cycle_plans", "cycle_plans: exactly one COMPLETED plan"),
    (
        "DELETE FROM events WHERE event_type = 'REPLAY_RUN_STARTED'",
        "exactly one REPLAY_RUN_STARTED",
    ),
    (
        "DELETE FROM events WHERE event_type = 'REPLAY_SELECTION_DIAGNOSTIC'",
        "exactly one REPLAY_SELECTION_DIAGNOSTIC",
    ),
    ("DELETE FROM events WHERE event_type = 'TRIAGE_BATCH'", "exactly one TRIAGE_BATCH"),
    (
        "DELETE FROM observations WHERE observation_id LIKE '%FP01_NEXT_BAR_RETURN'",
        "fixed panel",
    ),
    (
        (
            "DELETE FROM exposures WHERE rowid = "
            "(SELECT min(rowid) FROM exposures WHERE source = 'FIXED_MONITORING')"
        ),
        "has no FIXED_MONITORING exposure",
    ),
    (
        "DELETE FROM eda_queries WHERE rowid = (SELECT min(rowid) FROM eda_queries)",
        "needs exactly one query",
    ),
    (
        "DELETE FROM eda_requests WHERE rowid = (SELECT min(rowid) FROM eda_requests)",
        "names no request",
    ),
    (
        (
            "DELETE FROM exposures WHERE rowid = "
            "(SELECT min(rowid) FROM exposures WHERE source = 'EXPLORATORY_EDA')"
        ),
        "has no EXPLORATORY_EDA exposure",
    ),
    (
        "DELETE FROM trials WHERE rowid = (SELECT min(rowid) FROM trials WHERE card_id IS NULL)",
        "has no trial",
    ),
    (
        (
            "DELETE FROM events WHERE event_id = (SELECT min(event_id) FROM events WHERE "
            "event_type = 'MOCK_CLI_INVOCATION' AND json_extract(payload_json, '$.skill') = "
            "'eda_plan')"
        ),
        "eda_plan calls differ",
    ),
    (
        (
            "DELETE FROM events WHERE event_type = 'MOCK_CLI_INVOCATION' AND "
            "json_extract(payload_json, '$.skill') = 'hypothesis_card'"
        ),
        "hypothesis_card must be invoked exactly once",
    ),
    (
        (
            "DELETE FROM events WHERE event_type = 'MOCK_CLI_INVOCATION' AND "
            "json_extract(payload_json, '$.skill') = 'implement_and_debug'"
        ),
        "implement_and_debug must be invoked exactly once",
    ),
    (
        "DELETE FROM cards WHERE rowid = (SELECT min(rowid) FROM cards)",
        "was not registered",
    ),
    (
        (
            "DELETE FROM events WHERE event_id = "
            "(SELECT min(event_id) FROM events WHERE event_type = 'SPEC_LOCKED')"
        ),
        "no matching SPEC_LOCKED event",
    ),
    (
        (
            "DELETE FROM exposures WHERE rowid = "
            "(SELECT min(rowid) FROM exposures WHERE source = 'IS_EXECUTION')"
        ),
        "has no IS_EXECUTION exposure",
    ),
    (
        "DELETE FROM runs WHERE rowid = (SELECT min(rowid) FROM runs WHERE stage = 0)",
        "names no run",
    ),
    (
        "DELETE FROM verdicts WHERE rowid = (SELECT min(rowid) FROM verdicts WHERE stage = 1)",
        "has no verdict",
    ),
    (
        "DELETE FROM trials WHERE rowid = (SELECT min(rowid) FROM trials WHERE run_id IS NOT NULL)",
        "has no trial linked to its terminal run",
    ),
    (
        (
            "DELETE FROM trials WHERE rowid = "
            "(SELECT min(rowid) FROM trials WHERE card_id IS NOT NULL AND run_id IS NULL)"
        ),
        "needs a trial without a run",
    ),
    (
        (
            "DELETE FROM events WHERE event_id = (SELECT min(event_id) FROM events WHERE "
            "event_type = 'REJECTED')"
        ),
        "lifecycle event",
    ),
    (
        "DELETE FROM events WHERE event_type = 'REPLAY_NO_FREEZE'",
        "exactly one REPLAY_FREEZE or REPLAY_NO_FREEZE",
    ),
    (
        (
            "UPDATE runs SET spec_hash = 'forged' WHERE rowid = "
            "(SELECT min(rowid) FROM runs WHERE stage = 1)"
        ),
        "does not use the locked spec",
    ),
    (
        (
            "UPDATE cycle_plans SET payload_json = "
            "json_set(payload_json, '$.run_status', 'OPERATIONAL_FAILURE')"
        ),
        "run_status and operational failures differ",
    ),
    (
        "UPDATE cycle_plans SET payload_json = json_set(payload_json, '$.registered', 99)",
        "registered differs",
    ),
    # Forged records, checked from the other direction (each rewrites one row).
    (
        (
            "UPDATE exposures SET payload_json = json_set(payload_json, '$.key', 'card_ghost:v1') "
            "WHERE rowid = (SELECT min(rowid) FROM exposures WHERE source = 'IS_EXECUTION')"
        ),
        "IS_EXECUTION exposure card_ghost:v1 names no card",
    ),
    (
        (
            "UPDATE exposures SET payload_json = json_set(payload_json, '$.key', "
            "(SELECT json_extract(payload_json, '$.key') FROM exposures WHERE source = "
            "'IS_EXECUTION' ORDER BY rowid DESC LIMIT 1)) WHERE rowid = "
            "(SELECT min(rowid) FROM exposures WHERE source = 'IS_EXECUTION')"
        ),
        "has more than one IS_EXECUTION exposure",
    ),
    (
        (
            "UPDATE observations SET observation_id = observation_id || '_EXTRA' "
            "WHERE observation_id LIKE '%FP03_COMMON_FACTOR'"
        ),
        "is not a fixed panel",
    ),
    (
        "UPDATE cycle_plans SET payload_json = json_set(payload_json, '$.eda_queries', 99)",
        "eda_queries differs",
    ),
    (
        "UPDATE cycle_plans SET payload_json = json_set(payload_json, '$.candidates', 99)",
        "candidates differs",
    ),
    (
        (
            "UPDATE events SET payload_json = json_set(payload_json, '$.decisions[' || "
            "(SELECT key FROM json_each(events.payload_json, '$.decisions') WHERE "
            "json_extract(value, '$.next_lifecycle_state') = 'TRIAGED' LIMIT 1) || "
            "'].next_lifecycle_state', 'DEFERRED') WHERE event_type = 'TRIAGE_BATCH'"
        ),
        "was registered without passing triage",
    ),
    (
        (
            "UPDATE events SET event_type = 'SPEC_LOCKED', payload_json = (SELECT payload_json "
            "FROM events WHERE event_type = 'SPEC_LOCKED' ORDER BY event_id LIMIT 1) "
            "WHERE event_id = (SELECT min(event_id) FROM events WHERE event_type = "
            "'MOCK_CLI_INVOCATION' AND json_extract(payload_json, '$.skill') = 'eda_plan')"
        ),
        "has more than one SPEC_LOCKED event",
    ),
    (
        (
            "UPDATE events SET payload_json = json_set(payload_json, '$.card_id', 'card_ghost') "
            "WHERE event_id = (SELECT min(event_id) FROM events WHERE event_type = 'SPEC_LOCKED')"
        ),
        "SPEC_LOCKED card_ghost:v1 names no card",
    ),
    (
        (
            "UPDATE runs SET card_id = 'card_ghost' WHERE rowid = "
            "(SELECT min(rowid) FROM runs WHERE stage = 1)"
        ),
        "run of card_ghost:v1 names no card",
    ),
    (
        "DELETE FROM runs WHERE rowid = (SELECT min(rowid) FROM runs WHERE stage = 1)",
        "needs runs in stage order from Stage 0",
    ),
    (
        (
            "UPDATE events SET payload_json = json_set(payload_json, '$.card', 'card_ghost:v1') "
            "WHERE event_id = (SELECT min(event_id) FROM events WHERE event_type = 'REJECTED')"
        ),
        "lifecycle event of card_ghost:v1 names no card",
    ),
    (
        (
            "UPDATE trials SET trial_id = 'card_ghost:v1' WHERE rowid = "
            "(SELECT min(rowid) FROM trials WHERE run_id IS NOT NULL)"
        ),
        "trial card_ghost:v1 names no batch card or card version",
    ),
    (
        (
            "UPDATE trials SET run_id = 'run_ghost' WHERE rowid = "
            "(SELECT min(rowid) FROM trials WHERE run_id IS NOT NULL)"
        ),
        "names a missing run",
    ),
    (
        (
            "UPDATE events SET payload_json = json_set(payload_json, '$.eligible', "
            "json('[\"card_ghost:v1\"]')) WHERE event_type = 'REPLAY_NO_FREEZE'"
        ),
        "eligible set differs from Stage 3",
    ),
]


@pytest.mark.docker
@pytest.mark.parametrize(("sql", "message"), _NULL_TAMPERS)
def test_ledger_check_reports_each_missing_or_forged_record(
    smoke_null: _Replay, tmp_path: Path, sql: str, message: str
) -> None:
    assert verify_replay_ledger(smoke_null.ledger(1), _CAMPAIGN) == []
    ledger = _tamper(smoke_null.path(1), tmp_path / "copy.sqlite", sql)
    problems = verify_replay_ledger(ledger, _CAMPAIGN)
    assert any(message in problem for problem in problems), problems


_POSITIVE_TAMPERS: list[tuple[str, str]] = [
    ("DELETE FROM cards WHERE version = 2", "neither registered nor capped"),
    (
        (
            "DELETE FROM events WHERE event_type = 'MOCK_CLI_INVOCATION' AND "
            "json_extract(payload_json, '$.skill') = 'refine_card'"
        ),
        "has no refine_card invocation",
    ),
    (
        (
            "DELETE FROM events WHERE event_type = 'FREEZE_PENDING' AND "
            "json_extract(payload_json, '$.card') LIKE '%:v2'"
        ),
        "lifecycle event",
    ),
    (
        (
            "UPDATE events SET event_type = 'REJECTED' WHERE event_type = 'FREEZE_PENDING' AND "
            "json_extract(payload_json, '$.card') = (SELECT json_extract(payload_json, "
            "'$.output.card.parents[0]') FROM events WHERE event_type = 'MOCK_CLI_INVOCATION' AND "
            "json_extract(payload_json, '$.skill') = 'refine_card')"
        ),
        "UD-01",
    ),
    (
        "DELETE FROM events WHERE event_type = 'REPLAY_FREEZE'",
        "exactly one REPLAY_FREEZE or REPLAY_NO_FREEZE",
    ),
    (
        (
            "UPDATE events SET payload_json = json_set(payload_json, '$.card', "
            "(SELECT json_extract(payload_json, '$.card') FROM events WHERE event_type = "
            "'FREEZE_PENDING' AND json_extract(payload_json, '$.card') LIKE '%:v1' "
            "ORDER BY event_id LIMIT 1)) WHERE event_type = 'REPLAY_FREEZE'"
        ),
        "is not the selection-rule winner",
    ),
    ("DELETE FROM events WHERE event_type = 'HOLDOUT_EVALUATED'", "exactly one hold-out result"),
    (
        "DELETE FROM exposures WHERE source = 'HOLDOUT_EVALUATION'",
        "has no HOLDOUT_EVALUATION exposure",
    ),
    (
        "UPDATE cycle_plans SET payload_json = json_set(payload_json, '$.refinements', 0)",
        "refinements differs",
    ),
    ("DELETE FROM eda_requests", "the bounded EDA sub-loop left no request"),
    (
        (
            "UPDATE events SET payload_json = (SELECT payload_json FROM events WHERE event_type = "
            "'MOCK_CLI_INVOCATION' AND json_extract(payload_json, '$.skill') = 'refine_card') "
            "WHERE event_id = (SELECT min(event_id) FROM events WHERE event_type = "
            "'MOCK_CLI_INVOCATION' AND json_extract(payload_json, '$.skill') = 'eda_plan')"
        ),
        "refine_card returned the same card version twice",
    ),
    (
        (
            "UPDATE events SET payload_json = json_set(payload_json, '$.eligible', json('[]')) "
            "WHERE event_type = 'REPLAY_FREEZE'"
        ),
        "eligible set differs from Stage 3",
    ),
    (
        "UPDATE events SET event_type = 'REPLAY_NO_FREEZE' WHERE event_type = 'REPLAY_FREEZE'",
        "REPLAY_NO_FREEZE recorded although a card is eligible",
    ),
    (
        (
            "UPDATE events SET event_type = 'REJECTED' WHERE event_type = 'FREEZE_PENDING' AND "
            "json_extract(payload_json, '$.card') = (SELECT json_extract(payload_json, '$.card') "
            "FROM events WHERE event_type = 'REPLAY_FREEZE')"
        ),
        "did not end Stage 3 ADVANCE",
    ),
]


@pytest.mark.docker
@pytest.mark.parametrize(("sql", "message"), _POSITIVE_TAMPERS)
def test_ledger_check_reconciles_refinement_freeze_and_holdout(
    smoke_positive: _Replay, tmp_path: Path, sql: str, message: str
) -> None:
    assert verify_replay_ledger(smoke_positive.ledger(), _CAMPAIGN) == []
    ledger = _tamper(smoke_positive.path(), tmp_path / "copy.sqlite", sql)
    problems = verify_replay_ledger(ledger, _CAMPAIGN)
    assert any(message in problem for problem in problems), problems


@pytest.mark.docker
def test_ledger_check_requires_a_registered_card(smoke_null: _Replay, tmp_path: Path) -> None:
    registered = len(smoke_null.rows("cards"))
    assert registered >= 1
    ledger = _tamper(
        smoke_null.path(1), tmp_path / "copy.sqlite", "DELETE FROM cards", rows=registered
    )
    problems = verify_replay_ledger(ledger, _CAMPAIGN)
    assert "cards: no card was registered" in problems, problems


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
# the synthetic mandate (coordinator conditions 1, 2 and 4)
# --------------------------------------------------------------------------------------


def test_synthetic_mandate_copies_c1_policy_and_resolves_only_by_its_own_id() -> None:
    c1 = load_mandate_policy(_C1_PATH)
    synthetic = load_mandate_policy(MANDATE_PATH)
    # Resolving C1 still returns C1 while the synthetic file is present, and vice versa.
    assert resolve_mandate_policy(c1.mandate) == c1
    assert resolve_mandate_policy(synthetic.mandate) == synthetic
    assert synthetic.mandate.mandate_id != c1.mandate.mandate_id
    assert synthetic.mandate.campaign_id != c1.mandate.campaign_id
    for name in ("lanes", "focus", "cost", "thresholds"):
        assert getattr(synthetic, name) == getattr(c1, name), name
    assert synthetic.budgets.max_refinements_per_root == c1.budgets.max_refinements_per_root
    assert synthetic.budgets.max_eda_per_question == c1.budgets.max_eda_per_question
    assert synthetic.budgets.batch_k < c1.budgets.batch_k
    assert synthetic.budgets.ready_execute_m < c1.budgets.ready_execute_m
    # The synthetic mandate never resolves under another id, nor C1 with synthetic fields.
    renamed = synthetic.mandate.model_copy(update={"mandate_id": "synthetic_replay_other"})
    with pytest.raises(PolicyViolationError, match="pre-registered exactly once"):
        resolve_mandate_policy(renamed)
    hybrid = c1.mandate.model_copy(update={"allowed_windows": synthetic.mandate.allowed_windows})
    with pytest.raises(PolicyViolationError, match="differs from its pre-registered policy"):
        resolve_mandate_policy(hybrid)
    assert "NEVER use it for real data" in MANDATE_PATH.read_text(encoding="utf-8")
    low, high = synthetic.window_bounds()
    assert low.year == 1900 and high.year == 1903


def _mandate_copy(tmp_path: Path, **changes: Any) -> Path:
    raw = yaml.safe_load(MANDATE_PATH.read_text(encoding="utf-8"))
    for dotted, value in changes.items():
        target = raw
        *parents, leaf = dotted.split("__")
        for part in parents:
            target = target[int(part)] if part.isdigit() else target[part]
        target[leaf] = value
    path = tmp_path / "synthetic.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"mandate__allowed_windows__1__end_utc": "1903-10-31T23:59:59.999Z"}, "differ from"),
        ({"mandate__allowed_windows__0__start_utc": "1900-01-02T00:00:00Z"}, "differ from"),
        ({"oos__start_utc": "1903-11-03T00:00:00Z"}, "hold-out must start after"),
    ],
)
def test_replay_refuses_a_mandate_out_of_step_with_its_bars(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changes: dict[str, Any], message: str
) -> None:
    monkeypatch.setattr(replay, "MANDATE_PATH", _mandate_copy(tmp_path))
    assert replay._load_policy().mandate.mandate_id == "synthetic_replay_t3_03"
    monkeypatch.setattr(replay, "MANDATE_PATH", _mandate_copy(tmp_path, **changes))
    with pytest.raises(ReplayConfigurationError, match=message):
        replay._load_policy()


# --------------------------------------------------------------------------------------
# ReplayReport accepts only the fixed notices (MAJOR 9)
# --------------------------------------------------------------------------------------

_SMOKE: dict[str, Any] = {
    "n_runs": 2,
    "classification": "PIPELINE_SMOKE_TEST",
    "estimated_fdr": None,
    "leakage_detected_count": 0,
    "ledger_complete": True,
    "caveat_notice": smoke_notice(failed=0, runs=2),
}
_REPEATED: dict[str, Any] = {
    **_SMOKE,
    "n_runs": 20,
    "classification": "REPEATED_FALSE_DISCOVERY_EXPERIMENT",
    "estimated_fdr": 0.05,
    "caveat_notice": repeated_notice(evaluable=20, runs=20, mode="null"),
}


def _report(base: dict[str, Any], **changes: Any) -> ReplayReport:
    arguments: dict[str, Any] = {**base, **changes}
    return ReplayReport(**arguments)


def test_valid_reports_construct() -> None:
    assert _report(_SMOKE).estimated_fdr is None
    assert _report(_SMOKE, n_runs=1, caveat_notice=smoke_notice(failed=1, runs=1)).n_runs == 1
    assert _report(_REPEATED).estimated_fdr == 0.05
    withheld = repeated_notice(evaluable=3, runs=20, mode="positive")
    assert _report(_REPEATED, estimated_fdr=None, caveat_notice=withheld).estimated_fdr is None
    assert CAVEAT_NOTICE in _SMOKE["caveat_notice"]


_SMOKE_TEXT = smoke_notice(failed=0, runs=2)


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
        ({"caveat_notice": None}, TypeError, "must be a str"),
        ({"caveat_notice": "Synthetic replay passed."}, ValueError, "fixed PIPELINE_SMOKE_TEST"),
        ({"caveat_notice": CAVEAT_NOTICE}, ValueError, "fixed PIPELINE_SMOKE_TEST"),
        (
            {"caveat_notice": _SMOKE_TEXT + " FDR  verified. estimated_fdr = 0.1."},
            ValueError,
            "fixed PIPELINE_SMOKE_TEST",
        ),
        (
            {"caveat_notice": _SMOKE_TEXT.replace("no false-discovery", "no  false-discovery")},
            ValueError,
            "fixed PIPELINE_SMOKE_TEST",
        ),
        ({"caveat_notice": _SMOKE_TEXT + " "}, ValueError, "fixed PIPELINE_SMOKE_TEST"),
        (
            {"caveat_notice": _SMOKE_TEXT.replace("0 of 2", "0.1 of 2")},
            ValueError,
            "fixed PIPELINE_SMOKE_TEST",
        ),
        (
            {"caveat_notice": _SMOKE_TEXT.replace("0 of 2", "00 of 2")},
            ValueError,
            "fixed PIPELINE_SMOKE_TEST",
        ),
        ({"caveat_notice": smoke_notice(failed=0, runs=1)}, ValueError, "counts do not match"),
        ({"caveat_notice": smoke_notice(failed=3, runs=2)}, ValueError, "counts do not match"),
    ],
)
def test_smoke_report_guards(changes: dict[str, Any], error: type[Exception], message: str) -> None:
    with pytest.raises(error, match=re.escape(message)):
        _report(_SMOKE, **changes)


_REPORTED_TEXT = repeated_notice(evaluable=20, runs=20, mode="null")


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"classification": "PIPELINE_SMOKE_TEST"}, "are a REPEATED_FALSE_DISCOVERY_EXPERIMENT"),
        ({"estimated_fdr": 1.5}, "finite float in [0, 1]"),
        ({"estimated_fdr": -0.1}, "finite float in [0, 1]"),
        ({"estimated_fdr": math.nan}, "finite float in [0, 1]"),
        ({"estimated_fdr": True}, "finite float in [0, 1]"),
        ({"estimated_fdr": 1}, "finite float in [0, 1]"),
        ({"caveat_notice": _SMOKE_TEXT}, "fixed repeated-experiment notice"),
        ({"caveat_notice": _REPORTED_TEXT + " FDR verified."}, "fixed repeated-experiment"),
        (
            {"caveat_notice": _REPORTED_TEXT.replace("null DGP", "real market")},
            "fixed repeated-experiment",
        ),
        (
            {"caveat_notice": _REPORTED_TEXT.replace("evaluable runs", "evaluable  runs")},
            "fixed repeated-experiment",
        ),
        (
            {"caveat_notice": repeated_notice(evaluable=20, runs=21, mode="null")},
            "counts do not match",
        ),
        ({"estimated_fdr": None}, "a reported estimate needs 20 evaluable runs and a value"),
        (
            {
                "n_runs": 25,
                "caveat_notice": _REPORTED_TEXT.replace(
                    "20 evaluable runs of 20", "19 evaluable runs of 25"
                ),
            },
            "a reported estimate needs 20 evaluable runs",
        ),
        (
            {"caveat_notice": repeated_notice(evaluable=19, runs=20, mode="null")},
            "a withheld estimate must be None",
        ),
        (
            {
                "estimated_fdr": None,
                "caveat_notice": repeated_notice(evaluable=19, runs=20, mode="null")
                + " FDR verified.",
            },
            "fixed repeated-experiment notice",
        ),
        (
            {
                "estimated_fdr": None,
                "caveat_notice": repeated_notice(evaluable=19, runs=20, mode="null").replace(
                    "only 19", "only 20"
                ),
            },
            "a withheld estimate must be None with fewer than 20",
        ),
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


_NULL_ONE = {
    column: pl.when(pl.int_range(pl.len()) == 2).then(None).otherwise(pl.col(column)).alias(column)
    for column in replay._CLOCK
}


@pytest.mark.parametrize(
    ("frame", "message"),
    [
        (_signals().drop("decision_ms"), "lacks columns ['decision_ms']"),
        (pl.concat([_signals(), _signals(candidate_id=pl.lit("x:v1"))]), "unregistered"),
        (pl.concat([_signals(), _signals().head(1)]), "every bar exactly once"),
        (_signals().head(3), "every bar exactly once"),
        # Same row count, one bar twice and one missing.
        (pl.concat([_signals().head(3), _signals().head(1)]), "every bar exactly once"),
        (_signals(ts=pl.col("ts") + 7), "not supplied"),
        (_signals(target=pl.lit(None, dtype=pl.Float64)), "finite"),
        (_signals(target=pl.lit(math.inf)), "finite"),
        (_signals(target=pl.lit(-1.5)), "within [-1, 1]"),
        (_signals(event_ms=pl.col("ts") + 1), "market clock"),
        (_signals(available_ms=pl.col("ts") + BAR_MS), "market clock"),
        (_signals(decision_ms=pl.col("ts")), "market clock"),
        (_signals(execution_ms=pl.col("ts") + BAR_MS - 1), "market clock"),
        *(
            (_signals(**{column: pl.lit(None, dtype=pl.Int64)}), "must not be null")
            for column in replay._CLOCK
        ),
        *((_signals().with_columns(_NULL_ONE[c]), "must not be null") for c in replay._CLOCK),
        (_signals(ts=pl.lit(None, dtype=pl.Int64)), "must not be null"),
        (_signals(symbol=pl.lit(None, dtype=pl.String)), "must not be null"),
    ],
)
def test_signal_contract_violations_are_named(frame: pl.DataFrame, message: str) -> None:
    problems = replay._signal_problems(frame, _bars(), ["c:v1"])
    assert list(problems) == ["c:v1"] and message in problems["c:v1"]


def test_a_null_clock_value_is_a_violation_even_without_the_null_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Second line of defence: a null comparison counts as a violation, never as a pass.
    frame = _signals().with_columns(_NULL_ONE["decision_ms"])
    monkeypatch.setattr(replay, "_CLOCK", ())
    problems = replay._signal_problems(frame, _bars(), ["c:v1"])
    assert problems == {"c:v1": "market clock must be decision at bar close, next-bar fill"}


def _audit_result(passed: bool, details: list[str] | None = None) -> dict[str, Any]:
    return {"passed": passed, "details": details or []}


def test_leakage_interpretation() -> None:
    keys = ["a:v1", "b:v1"]
    assert replay._leakage_failures({"batch": _audit_result(True), "candidates": {}}, keys) == (
        0,
        {},
    )
    for audits in ({}, {"batch": {"passed": "yes"}}, {"batch": {"passed": 1}}):
        missing = replay._leakage_failures(audits, keys)
        assert missing[0] == 0 and {tag for _, tag in missing[1].values()} == {"IMPL_DEFECT"}
        assert set(missing[1]) == set(keys), audits
    leaking = replay._leakage_failures(
        {
            "batch": _audit_result(False),
            "candidates": {
                "a:v1": _audit_result(False, ["prefix_truncation: FAILED"]),
                "b:v1": _audit_result(True),
            },
        },
        keys,
    )
    assert leaking == (1, {"a:v1": ("prefix_truncation: FAILED", "LOOKAHEAD_LEAKAGE")})
    unattributed = replay._leakage_failures(
        {"batch": _audit_result(False), "candidates": {"a:v1": _audit_result(False)}}, keys
    )
    assert unattributed[0] == 1
    assert unattributed[1]["b:v1"][1] == "IMPL_DEFECT"
    unexplained = replay._leakage_failures(
        {
            "batch": _audit_result(False),
            "candidates": {"a:v1": _audit_result(True), "b:v1": _audit_result(True)},
        },
        keys,
    )
    assert unexplained[0] == 0
    assert {reason for reason, _ in unexplained[1].values()} == {
        "the batch failed its leakage audit but no single candidate did"
    }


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
    np.testing.assert_allclose(perf.turnover, turnover)
    np.testing.assert_allclose(perf.net, perf.gross - turnover * rate)
    assert perf.cost.method == "perp:stress/robust_1"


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


def test_selection_scores_rank_an_undefined_t_last(
    tmp_path: Path, policy: Any, positive_market: replay._Market
) -> None:
    assert replay._score(0.0) == 0.0
    assert replay._score(None) == -math.inf
    writer = _writer(tmp_path / "replay.sqlite", policy)
    eligible = _assessed(
        writer, positive_market, _card(writer, positive_market, "card_b", "MOMENTUM", 4, 1), "h"
    )
    flat = replace(
        eligible,
        card=eligible.card.model_copy(update={"card_id": "card_a"}),
        performance=None,
    )
    assert flat.eligible and flat.net_t is None
    assert replay._winner([flat, eligible]) is eligible
    zero = replace(
        eligible,
        card=eligible.card.model_copy(update={"card_id": "card_c"}),
        performance=replace(eligible.performance, net=np.array([0.001, -0.001, 0.0])),  # type: ignore[type-var]
    )
    assert zero.net_t == 0.0
    assert replay._winner([flat, zero]) is zero


def test_card_specs_are_read_back_exactly(
    tmp_path: Path, policy: Any, positive_market: replay._Market
) -> None:
    writer = _writer(tmp_path / "replay.sqlite", policy)
    card = _card(writer, positive_market, "card_s", "REVERSAL", 16, 8)
    assert replay._spec(card) == replay._Spec("REVERSAL", 16, 8)
    assert replay._params([card]) == {
        "candidates": [
            {
                "candidate_id": "card_s:v1",
                "family": "REVERSAL",
                "lookback_bars": 16,
                "horizon_bars": 8,
            }
        ]
    }
    for estimand in ({"lookback_bars": 0}, {"horizon_bars": "8"}, {"lookback_bars": True}):
        broken = card.model_copy(update={"primary_estimand": {**card.primary_estimand, **estimand}})
        with pytest.raises(ValueError, match="does not describe a replay grid strategy"):
            replay._spec(broken)
    other = card.model_copy(
        update={"map_cell": {**(card.map_cell or {}), "mechanism_family": "CARRY"}}
    )
    with pytest.raises(ValueError, match="does not describe a replay grid strategy"):
        replay._spec(other)


def test_mock_strategy_weights_match_the_card_economics(positive_market: replay._Market) -> None:
    """The discovery measurement uses the fixture rule on past closes only."""
    spec = replay._Spec("MOMENTUM", 4, 8)
    weights = positive_market.weights(spec, 0, 40)
    assert weights.shape == (40, 12)
    assert np.all(weights[:4] == 0.0)  # no lookback yet
    assert np.all(np.abs(weights[8:]) == pytest.approx(1 / 12))
    assert np.all(weights[9:16] == weights[8])  # held through the 8-bar block
    changed = replace(positive_market, close=positive_market.close.copy())
    changed.close[30:] *= 2.0  # a later price never changes an earlier target
    np.testing.assert_array_equal(changed.weights(spec, 0, 30), weights[:30])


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


_BLOCK_LEAK_SOURCE = _source(
    _PAST,
    _PAST + '        past = pl.col("close").shift(-1).over("symbol") / pl.col("close") - 1.0\n',
)


def test_audit_catches_a_leak_that_shows_only_at_block_starts(tmp_path: Path) -> None:
    """The next close is read only at the first bar of each 8-bar block; evenly spaced cuts
    (bars 50, 100, 149 of 200) all miss a block start, the phase cuts do not."""
    params = {
        "candidates": [
            {"candidate_id": "c:v1", "family": "MOMENTUM", "lookback_bars": 4, "horizon_bars": 8}
        ]
    }
    result = replay._audit(tmp_path, _BLOCK_LEAK_SOURCE, params, _audit_bars(), 1)
    batch = result["batch"]
    assert batch["passed"] is False
    assert batch["prefix_truncation_passed"] is False
    assert batch["future_perturbation_passed"] is False
    default = [d for d in batch["details"] if d.startswith(("prefix_truncation", "future_pert"))]
    # The shared default cuts alone pass; only the phase cuts expose the leak.
    assert default[0].startswith("prefix_truncation: OK")
    assert default[1].startswith("future_perturbation: OK")
    assert default[2].startswith("prefix_truncation: FAILED")
    assert default[3].startswith("future_perturbation: FAILED")
    assert result["candidates"]["c:v1"]["passed"] is False


def test_audit_of_the_fixture_strategy_passes(tmp_path: Path) -> None:
    params = {
        "candidates": [
            {"candidate_id": "c:v1", "family": "MOMENTUM", "lookback_bars": 4, "horizon_bars": 8}
        ]
    }
    result = replay._audit(tmp_path, replay._STRATEGY_SOURCE, params, _audit_bars(), 1)
    assert result["batch"]["passed"] is True and result["candidates"] == {}
    assert list(tmp_path.iterdir()) == []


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


def test_synthetic_symbols_and_dates_are_bounded() -> None:
    assert dgp.synthetic_symbols(1) == ["SYNTH_001"]
    assert dgp.synthetic_symbols(999)[-1] == "SYNTH_999"
    with pytest.raises(ValueError, match="n_symbols must be between 1 and 999, got 0"):
        dgp.synthetic_symbols(0)
    with pytest.raises(ValueError, match="bar must be between 0 and 1000000, got -1"):
        dgp.synthetic_date(-1)
    with pytest.raises(TypeError, match="bar must be an int, got bool"):
        dgp.synthetic_date(True)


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


def test_changing_a_suffix_preserves_the_prefix() -> None:
    """MINOR: effects are centred analytically, so later values never move earlier returns."""
    rng = np.random.default_rng(5)
    signal = rng.normal(0.0, 1.0, (300, 4))
    state_x = rng.normal(0.0, 1.0, (300, 4)) > 0.0
    state_z = rng.random((300, 4)) < 0.3
    altered_signal = signal.copy()
    altered_signal[-1] = -5.0  # a last large negative shock
    altered_x, altered_z = state_x.copy(), state_z.copy()
    altered_x[-1], altered_z[-1] = True, True  # the final X/Z cell
    pairs = [
        (dgp._asymmetric_effect(signal, 0.01), dgp._asymmetric_effect(altered_signal, 0.01)),
        *(
            (
                dgp._regime_effect(state_x, state_z, 0.01, interaction=flag),
                dgp._regime_effect(altered_x, altered_z, 0.01, interaction=flag),
            )
            for flag in (True, False)
        ),
    ]
    for original, altered in pairs:
        assert not np.array_equal(original[-1], altered[-1])
        np.testing.assert_array_equal(original[:-1], altered[:-1])
        # Lagged into returns, the change reaches no bar before the one after it.
        np.testing.assert_array_equal(dgp._lagged(original), dgp._lagged(altered))
    # The centring constants are the analytical means of the DGP, not sample means.
    draws = np.random.default_rng(9).normal(0.0, 1.0, 2_000_000)
    assert float(dgp._asymmetric_effect(draws, 1.0).mean()) == pytest.approx(0.0, abs=2e-4)
    x = np.random.default_rng(10).normal(0.0, 1.0, 2_000_000) > 0.0
    z = np.random.default_rng(11).random(2_000_000) < 0.3
    for flag in (True, False):
        assert float(dgp._regime_effect(x, z, 1.0, interaction=flag).mean()) == pytest.approx(
            0.0, abs=2e-3
        )


def test_control_fixtures_leave_the_other_datasets_unchanged() -> None:
    """Appending the control datasets kept every earlier dataset's random stream."""
    fixtures = generate_positive_fixtures()
    assert set(fixtures) == set(POSITIVE_FIXTURE_TRUTH)
    assert list(fixtures)[-2:] == [
        "conditional_opposing_control",
        "conflicting_hypotheses_artifact_control",
    ]
    artifact = fixtures["conflicting_hypotheses_artifact_control"]
    share = float(artifact["low_liquidity"].mean())  # type: ignore[arg-type]
    assert 0.25 < share < 0.35
