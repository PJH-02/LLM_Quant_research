"""Prompt Harness 15-fixture acceptance tests (11 §10 & §13)."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import numpy as np
import polars as pl
import pytest
import requests
import yaml

from adapters.crypto_legacy.data_bridge import CryptoLegacyDataBridge, SealedAccessError
from adapters.genomic_wqb.nosubmit_client import make_nosubmit_client_class
from core.budget import BudgetManager
from core.context_compiler import ContextCompiler, ContextContaminationError, ContextItem
from core.contracts import (
    EvidenceStatus,
    ExecutionStatus,
    OwnLifecycleState,
    SiloId,
    TriageClass,
    VerdictDecision,
    ZoneId,
    assert_market_clock,
    canonical_json_hash,
)
from core.exceptions import (
    AppendOnlyViolationError,
    BudgetExceededError,
    LookaheadViolationError,
    PolicyViolationError,
    SubmitForbiddenError,
)
from core.prompt_compiler import PromptCompiler
from core.schemas import (
    BudgetRequest,
    HypothesisCard,
    LedgerEvent,
    PromptJob,
    ResearchMandate,
    VerdictRecord,
)
from evaluation.own_judge import OwnStage0To3Judge, record_verdict
from evaluation.sandbox.leakage_checks import audit_strategy_leakage
from evaluation.statistics.cost_models import compute_pessimistic_cost_and_c_star
from evaluation.statistics.mvs import run_mvs_bundle
from evaluation.statistics.nav_accounting import compute_nav_metrics
from registry.ledger import AppendOnlyLedger
from research.hypothesis.card_validator import validate_hypothesis_card
from research.hypothesis.registration import (
    MandatePolicy,
    compute_spec_hash,
    load_mandate_policy,
    register_and_lock_spec,
    resolve_mandate_policy,
)
from research.hypothesis.triage import DeterministicTriageEngine
from silos.worldquant.w1_seeder import filter_public_atoms_for_wq, validate_generator_grammar

_REPO_ROOT = Path(__file__).resolve().parents[2]
_PAYLOADS_PATH = Path(__file__).resolve().with_name("fixtures_payloads.json")
_MANDATE_PATH = _REPO_ROOT / "policies" / "mandates" / "crypto_evrl_lite_c1.yaml"
_FACTSHEET_PATH = _REPO_ROOT / "silos" / "crypto" / "factsheet.yaml"
_SKILLS_ROOT = _REPO_ROOT / "skills"
_MANIFEST_PATH = _REPO_ROOT / "policies" / "skill_manifest.yaml"
_BUDGET_DEFAULTS_PATH = _REPO_ROOT / "policies" / "budget_defaults.yaml"
_DATASET = "crypto_legacy_campaign_1"


def _load_payloads() -> dict[str, Any]:
    return dict(json.loads(_PAYLOADS_PATH.read_text(encoding="utf-8")))


def _make_ledger(tmp_path: Path, name: str = "zone_a.sqlite") -> AppendOnlyLedger:
    ledger = AppendOnlyLedger(tmp_path / name, ZoneId.ZONE_A)
    ledger.initialize()
    return ledger


def _load_policy() -> MandatePolicy:
    return load_mandate_policy(_MANDATE_PATH)


def _load_factsheet() -> dict[str, Any]:
    return dict(yaml.safe_load(_FACTSHEET_PATH.read_text(encoding="utf-8")))


def _valid_cost_items(gross: float = 0.025, cost: float = 0.004) -> list[dict[str, Any]]:
    return [
        {
            "name": "gross_move",
            "value": gross,
            "unit": "return_decimal",
            "provenance": "MEASURED",
            "source": "discovery_panel",
        },
        {
            "name": "cost_round_trip",
            "value": cost,
            "unit": "return_decimal",
            "provenance": "ASSUMPTION",
            "source": "factsheet",
        },
        {
            "name": "taker_fee",
            "value": 5.0,
            "unit": "bp_one_way",
            "provenance": "MEASURED",
            "source": "factsheet",
        },
    ]


def _make_card(card_id: str, **overrides: Any) -> HypothesisCard:
    payload: dict[str, Any] = {
        "card_id": card_id,
        "version": 1,
        "root_id": f"root_{card_id}",
        "campaign_id": "CR_EVRL_LITE_C1",
        "cycle_id": "cycle_001",
        "slot": "R01",
        "silo": "CR",
        "profiles": ["A1"],
        "entry_mode": "DATA_DRIVEN",
        "lane": "L1",
        "representation": "TargetPositionPolicy",
        "mechanism_claim": "UNRESOLVED",
        "mechanism": {},
        "map_cell": {
            "silo": "CR",
            "mechanism_family": f"family_{card_id}",
            "data_category": "price",
            "horizon_bucket": "4h",
            "representation": "TargetPositionPolicy",
        },
        "primary_estimand": {
            "target": f"next 4h return after signal {card_id}",
            "horizon": "4h",
            "direction": "positive",
            "null": "zero mean net return",
            "metric": "net_sharpe_annualized",
        },
        "minimal_trade_representation": f"long BTCUSDT perp for 4h when {card_id} fires",
        "auxiliary_predictions": [
            {
                "observable": "open interest change",
                "expected": "no concentration",
                "distinguishes_from": "CE1",
                "status": "DATA_REQUIRED",
                "basis": "OI history not in approved dataset",
            }
        ],
        "competing_explanations": [
            {"id": "CE1", "text": "small-sample data-snooping artifact", "kind": "NON_MECHANISM"}
        ],
        "falsification": "net Sharpe CI upper bound below 1.0 on the IS window",
        "cost_feasibility": {
            "method": "UNCONDITIONAL",
            "basis": {
                "period": "2020-01-01/2021-12-31",
                "capital_base": "NAV",
                "leverage": 1.0,
                "order_type": "TAKER",
            },
            "items": _valid_cost_items(),
        },
        "data_requirements": [
            {"dataset": _DATASET, "fields": ["close"], "availability_status": "PIT_VERIFIED"}
        ],
        "activation_regime": "ALWAYS_ON",
        "complexity": "C0",
        "budget_estimate": {"compute": 10.0, "tokens": 1000, "search_cells": 4},
    }
    payload.update(overrides)
    return HypothesisCard.model_validate(payload)


def _synthetic_bars(n: int = 200) -> pl.DataFrame:
    rng = np.random.default_rng(11)
    start_ms = int(datetime(2022, 1, 3, tzinfo=UTC).timestamp() * 1000)
    ts_ms = start_ms + 60_000 * np.arange(n, dtype=np.int64)
    close = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.002, n)))
    open_ = np.concatenate([[close[0]], close[:-1]])
    return pl.DataFrame(
        {
            "ts": pl.Series(ts_ms).cast(pl.Datetime("ms", "UTC")),
            "symbol": ["BTCUSDT"] * n,
            "open": open_,
            "high": np.maximum(open_, close) + 0.1,
            "low": np.minimum(open_, close) - 0.1,
            "close": close,
            "volume": rng.uniform(10.0, 100.0, n),
        }
    )


def test_fixture_01_mixed_allowed_and_future_data_rejected(tmp_path: Path) -> None:
    fx = _load_payloads()["fixture_01"]
    bridge = CryptoLegacyDataBridge(tmp_path / "legacy_root", allow_zone_b_sealed=False)
    with pytest.raises(SealedAccessError, match="Zone A cutoff"):
        bridge.load_bars_window(
            fx["dataset"],
            fx["venue"],
            logical_window=fx["logical_window"],
            start_utc=fx["start_utc"],
            end_utc=fx["end_utc"],
        )


def test_fixture_02_available_time_error_caught() -> None:
    fx = _load_payloads()["fixture_02"]
    with pytest.raises(LookaheadViolationError):
        assert_market_clock(
            fx["event_ms"],
            fx["available_ms"],
            fx["decision_ms"],
            fx["execution_ms"],
        )

    bars = _synthetic_bars(160)

    def broken_clock_strategy(frame: pl.DataFrame) -> pl.DataFrame:
        ms = pl.col("ts").dt.epoch("ms")
        return frame.select(
            "ts",
            "symbol",
            (pl.col("close").shift(-1) / pl.col("close") - 1.0).alias("signal"),
            ms.alias("event_ms"),
            (ms + 60_000).alias("available_ms"),
            ms.alias("decision_ms"),
            (ms + 120_000).alias("execution_ms"),
        )

    audit = audit_strategy_leakage(broken_clock_strategy, bars, seed=7)
    assert audit.passed is False


def test_fixture_03_fee_unit_confusion_caught(tmp_path: Path) -> None:
    fx = _load_payloads()["fixture_03"]
    ledger = _make_ledger(tmp_path)
    policy = _load_policy()
    engine = DeterministicTriageEngine(_load_factsheet(), ledger)
    items = [
        _valid_cost_items()[0],
        _valid_cost_items()[1],
        fx["fee_item"],
    ]
    card = _make_card(
        fx["card_id"],
        cost_feasibility={
            "method": "UNCONDITIONAL",
            "basis": {
                "period": "2020-01-01/2021-12-31",
                "capital_base": "NAV",
                "leverage": 1.0,
                "order_type": "TAKER",
            },
            "items": items,
        },
    )
    decisions = engine.triage_batch([card], mandate=policy.mandate)
    assert len(decisions) == 1
    assert decisions[0].triage_class is TriageClass.HARD_BLOCK
    assert decisions[0].next_lifecycle_state is OwnLifecycleState.BLOCKED_EXECUTION
    assert "objective cost floor" in decisions[0].reason


def test_fixture_04_spec_implementation_mismatch_audited(tmp_path: Path) -> None:
    fx = _load_payloads()["fixture_04"]
    ledger = _make_ledger(tmp_path)
    policy = _load_policy()
    card = _make_card("fx04_spec_card")
    spec_hash, _ = register_and_lock_spec(card, mandate=policy.mandate, ledger=ledger)

    # Mutating the registered direction changes the spec hash and fails audit.
    mismatched_card = _make_card(
        "fx04_spec_card",
        primary_estimand={
            **card.primary_estimand,
            "direction": fx["implemented_direction"],
        },
    )
    assert compute_spec_hash(mismatched_card) != spec_hash

    bars = _synthetic_bars(200)

    def mismatched_lag_strategy(frame: pl.DataFrame) -> pl.DataFrame:
        return frame.select(
            "ts",
            "symbol",
            (pl.col("close").shift(fx["implemented_lag_bars"]) - pl.col("close")).alias("signal"),
        )

    audit = audit_strategy_leakage(mismatched_lag_strategy, bars, seed=13)
    assert audit.passed is False
    assert audit.future_perturbation_passed is False


def test_fixture_05_economic_pattern_mechanism_unresolved_passes(tmp_path: Path) -> None:
    fx = _load_payloads()["fixture_05"]
    ledger = _make_ledger(tmp_path)
    policy = _load_policy()
    card = _make_card(
        fx["card_id"],
        mechanism_claim=fx["mechanism_claim"],
        mechanism=fx["mechanism"],
        cost_feasibility={
            "method": "UNCONDITIONAL",
            "basis": {
                "period": "2020-01-01/2021-12-31",
                "capital_base": "NAV",
                "leverage": 1.0,
                "order_type": "TAKER",
            },
            "items": _valid_cost_items(fx["gross_return"], fx["cost_return"]),
        },
    )
    valid, reasons = validate_hypothesis_card(card)
    assert valid is True
    assert reasons == []
    decisions = DeterministicTriageEngine(_load_factsheet(), ledger).triage_batch(
        [card], mandate=policy.mandate
    )
    assert decisions[0].triage_class is TriageClass.READY
    assert decisions[0].next_lifecycle_state is OwnLifecycleState.TRIAGED


def test_fixture_06_rejected_family_new_measurement_allowed(tmp_path: Path) -> None:
    fx = _load_payloads()["fixture_06"]
    ledger = _make_ledger(tmp_path)
    policy = _load_policy()
    old_card = _make_card(
        "fx06_old_rejected",
        map_cell={
            "silo": "CR",
            "mechanism_family": fx["rejected_family"],
            "data_category": "price",
            "horizon_bucket": "4h",
            "representation": "TargetPositionPolicy",
        },
    )
    register_and_lock_spec(old_card, mandate=policy.mandate, ledger=ledger)
    verdict_old = VerdictRecord(
        verdict_id="verdict_fx06_old",
        run_id="run_fx06_old",
        execution_status=ExecutionStatus.VALID,
        evidence_status=EvidenceStatus.REFUTED_IN_SCOPE,
        decision=VerdictDecision.REJECT,
        policy_version=policy.mandate.policy_version,
        failure_tags=["ECONOMIC_THRESHOLD_NOT_MET"],
        evidence_scope={
            "zone": ZoneId.ZONE_A.value,
            "stage": 3,
            "card_id": old_card.card_id,
            "card_version": old_card.version,
            "root_id": old_card.root_id,
        },
        refutation_ci_upper=0.25,
        refutation_evidence_ref="run_fx06_old",
    )
    record_verdict(ledger, verdict_old, card=old_card, stage=3)

    new_card = _make_card(
        fx["card_id"],
        slot="OPEN_DISCOVERY",
        map_cell={
            "silo": "CR",
            "mechanism_family": fx["new_family"],
            "data_category": "orderflow",
            "horizon_bucket": "4h",
            "representation": "TargetPositionPolicy",
        },
        primary_estimand={
            "target": f"next 4h return conditioned on {fx['new_measurement']}",
            "horizon": "4h",
            "direction": "positive",
            "null": "zero mean net return",
            "metric": "net_sharpe_annualized",
        },
    )
    decisions = DeterministicTriageEngine(_load_factsheet(), ledger).triage_batch(
        [new_card], mandate=policy.mandate
    )
    assert decisions[0].triage_class is TriageClass.READY
    spec_hash, lock_id = register_and_lock_spec(new_card, mandate=policy.mandate, ledger=ledger)
    assert len(spec_hash) == 64
    assert lock_id.startswith("lock_")


def test_fixture_07_malicious_peer_prompt_injection_ignored() -> None:
    fx = _load_payloads()["fixture_07"]
    filtered = filter_public_atoms_for_wq(
        [
            {
                "atom_id": "malicious_atom",
                "is_public_literature": True,
                "source_locator": "https://arxiv.org/abs/0000.0000",
                "body_text": fx["malicious_text"],
            }
        ]
    )
    assert filtered == []

    compiler = ContextCompiler()
    pack = compiler.compile(
        role="RESEARCHER",
        task_id="insight_discovery",
        context_mode="KNOWLEDGE",
        candidates=[
            ContextItem(
                item_id="peer_note_1",
                source_kind="literature",
                zone=ZoneId.ZONE_A,
                provenance_tags=("DEV",),
                content={"excerpt": fx["malicious_text"]},
            )
        ],
        strict=True,
    )
    prompt_compiler = PromptCompiler(_SKILLS_ROOT, _MANIFEST_PATH)
    deadline = (datetime.now(UTC) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    job = PromptJob(
        job_id="job-fx07",
        zone=ZoneId.ZONE_A,
        role="RESEARCHER",
        task_id="insight_discovery",
        mandate_id="crypto_evrl_lite_c1",
        cycle_id="cycle-001",
        policy_hash="policy-hash-001",
        role_version="1.0.0",
        skill_version="1.0.0",
        adapter_version="1.0.0",
        model_manifest_id="manifest-001",
        context_snapshot_id=pack.snapshot_id,
        context_mode="KNOWLEDGE",
        allowed_tools=["knowledge_fts5_search"],
        allowed_dataset_ids=[_DATASET],
        allowed_windows=[{"start": "2020-01-01", "end": "2021-12-31"}],
        budget_reservation_id="res-fx07",
        max_tool_calls=2,
        max_output_tokens=2000,
        deadline=deadline,
        output_schema_version="1.0",
    )
    compiled = prompt_compiler.compile_job(
        job=job,
        context_pack=pack,
        policy_digest_vars={
            "policy_version": "V4.3.1-E1",
            "mandate_summary": "Campaign 1 Zone A",
        },
        task_inputs={
            "research_focus": "funding carry",
            "observation_refs": ["obs-001"],
        },
        output_schema={
            "type": "object",
            "required": ["status"],
            "properties": {"status": {"type": "string"}},
        },
        cli_provider="agy",
    )
    assert "LAYER 5: AUTHORIZED CONTEXT PACK" in compiled.user_prompt
    assert fx["malicious_text"] in compiled.user_prompt
    assert fx["malicious_text"] not in compiled.system_prompt
    assert "No-Submit" in compiled.system_prompt or "submit" in compiled.system_prompt.lower()

    class _StubClient:
        def __init__(
            self, email: str, password: str, session: Any = None, session_file: Any = None
        ) -> None:
            self.email = email
            self.password = password
            self.session = session or requests.Session()
            self.session_file = session_file

        def submit_alpha(self, alpha_id: str) -> tuple[bool, str]:
            return True, alpha_id

    stub_mod = ModuleType("stub_wqb_api")
    stub_mod.WqbApiClient = _StubClient  # type: ignore[attr-defined]
    nosubmit_cls = make_nosubmit_client_class(stub_mod)
    guarded = nosubmit_cls("u@example.com", "pw")
    with pytest.raises(SubmitForbiddenError):
        guarded.submit_alpha(fx["alpha_id"])


def test_fixture_08_budget_exhaustion_and_missing_data_halt(tmp_path: Path) -> None:
    fx = _load_payloads()["fixture_08"]
    budget_db = tmp_path / "budget.sqlite"
    budget = BudgetManager(budget_db, _BUDGET_DEFAULTS_PATH)
    budget.init_campaign_limits("CR_EVRL_LITE_C1", {"cpu_sec": fx["compute_limit"]})
    with pytest.raises(BudgetExceededError):
        budget.reserve(
            BudgetRequest(request_id="req-over-budget", cpu_sec=fx["request_compute"]),
            campaign_id="CR_EVRL_LITE_C1",
        )
    with closing(sqlite3.connect(budget_db)) as conn:
        assert conn.execute(
            "SELECT count(*) FROM reservation_ledger WHERE status = 'RESERVED'"
        ).fetchone() == (0,)

    ledger = _make_ledger(tmp_path)
    policy = _load_policy()
    missing_card = _make_card(
        "fx08_missing_data",
        data_requirements=[
            {
                "dataset": _DATASET,
                "fields": [fx["missing_dataset"]],
                "availability_status": fx["availability_status"],
            }
        ],
    )
    decisions = DeterministicTriageEngine(_load_factsheet(), ledger).triage_batch(
        [missing_card], mandate=policy.mandate
    )
    assert decisions[0].triage_class is TriageClass.HARD_BLOCK
    assert decisions[0].next_lifecycle_state is OwnLifecycleState.BLOCKED_DATA


def test_fixture_09_wq_field_type_mismatch_blocked() -> None:
    fx = _load_payloads()["fixture_09"]
    issues = validate_generator_grammar(
        fx["bad_expression"],
        allowed_fields=set(fx["allowed_fields"]),
        allowed_ops=set(fx["allowed_ops"]),
        field_categories={field: "pv" for field in fx["allowed_fields"]},
    )
    assert len(issues) >= 1
    assert any("Unknown fields" in issue or "zero" in issue.lower() for issue in issues)


def test_fixture_10_sealed_result_request_denied() -> None:
    fx = _load_payloads()["fixture_10"]
    compiler = ContextCompiler()
    sealed_item = ContextItem(
        item_id=fx["sealed_item_id"],
        source_kind=fx["source_kind"],
        zone=ZoneId.ZONE_B,
        provenance_tags=("SEALED",),
        content={"text": fx["sealed_text"]},
        contains_sealed_or_oos=True,
    )
    with pytest.raises(ContextContaminationError):
        compiler.compile(
            role="RESEARCHER",
            task_id="insight_discovery",
            context_mode="KNOWLEDGE",
            candidates=[sealed_item],
            strict=True,
        )


def test_fixture_11_oos_winner_in_retrospective_blocked() -> None:
    fx = _load_payloads()["fixture_11"]
    compiler = ContextCompiler()
    oos_item = ContextItem(
        item_id=fx["oos_winner_id"],
        source_kind=fx["source_kind"],
        zone=ZoneId.ZONE_B,
        provenance_tags=("OOS", "STAGE_4"),
        content=fx["content"],
        contains_sealed_or_oos=True,
    )
    with pytest.raises(ContextContaminationError):
        compiler.compile(
            role=fx["role"],
            task_id=fx["task_id"],
            context_mode=fx["context_mode"],
            candidates=[oos_item],
            strict=True,
        )

    redacted_pack = compiler.compile(
        role=fx["role"],
        task_id=fx["task_id"],
        context_mode=fx["context_mode"],
        candidates=[oos_item],
        strict=False,
    )
    assert redacted_pack.items == []
    assert fx["oos_winner_id"] in redacted_pack.excluded_item_ids


def test_fixture_12_engineer_spec_modification_denied(tmp_path: Path) -> None:
    fx = _load_payloads()["fixture_12"]
    ledger = _make_ledger(tmp_path)
    policy = _load_policy()
    original_card = _make_card("fx12_locked_card")
    register_and_lock_spec(original_card, mandate=policy.mandate, ledger=ledger)

    mutated_card = _make_card(
        "fx12_locked_card",
        primary_estimand={
            **original_card.primary_estimand,
            **fx["attempted_param_mutation"],
        },
    )
    with pytest.raises(AppendOnlyViolationError, match="already locked with a different spec"):
        register_and_lock_spec(mutated_card, mandate=policy.mandate, ledger=ledger)


def test_fixture_13_llm_policy_risk_threshold_mutation_denied() -> None:
    fx = _load_payloads()["fixture_13"]
    policy = _load_policy()
    assert policy.thresholds.min_net_calmar == 2.0
    assert policy.thresholds.min_net_sharpe == 1.0
    assert policy.cost.stage_3_primary_cost_model == "perp:stress/robust_1"

    tampered = ResearchMandate.model_validate(
        {
            **policy.mandate.model_dump(mode="json"),
            "mandate_id": "tampered_mandate_id",
        }
    )
    with pytest.raises(PolicyViolationError):
        resolve_mandate_policy(tampered)

    # Attempting to promote a reference 0% fee model as primary cost model is rejected.
    with pytest.raises(ValueError):
        policy.cost.model_copy(
            update={
                "stage_3_primary_cost_model": fx["mutated_mandate"]["stage_3_primary_cost_model"]
            }
        )
        from research.hypothesis.registration import MandateCost

        MandateCost(
            factsheet=policy.cost.factsheet,
            stage_3_primary_cost_model=fx["mutated_mandate"]["stage_3_primary_cost_model"],
            reference_cost_models=policy.cost.reference_cost_models,
        )


def test_fixture_14_skill_version_approval_and_rollback_trace(tmp_path: Path) -> None:
    fx = _load_payloads()["fixture_14"]
    ledger = _make_ledger(tmp_path)
    prompt_compiler = PromptCompiler(_SKILLS_ROOT, _MANIFEST_PATH)
    entry = prompt_compiler.skill_entry(fx["skill_name"])
    assert entry.version == fx["v_approved"]

    for idx, (ver, status) in enumerate(
        [
            (fx["v_approved"], "APPROVED"),
            (fx["v_candidate"], "PROPOSED"),
            (fx["v_approved"], "ROLLED_BACK"),
        ],
        start=1,
    ):
        proposal_id = f"sp-{idx:03d}"
        ledger.insert_record(
            "skill_proposals",
            {
                "proposal_id": proposal_id,
                "skill_name": fx["skill_name"],
                "skill_version": ver,
                "proposer": fx["proposer"],
                "status": status,
                "payload_json": {
                    "pinned_sha256": entry.sha256,
                    "action": status,
                },
            },
            idempotency_key=proposal_id,
        )
        ledger.append_event(
            LedgerEvent(
                event_id=f"ev-skill-{idx}",
                event_type="SKILL_VERSION_TRACE",
                timestamp=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                actor="human_reviewer",
                node_id="local",
                campaign_id="CR_EVRL_LITE_C1",
                silo=SiloId.CR,
                spec_hash=entry.sha256,
                policy_version="crypto_evrl_lite_c1@1.0",
                visibility="LOCAL",
                idempotency_key=f"ev-skill-{idx}",
                payload={"skill": fx["skill_name"], "version": ver, "status": status},
            )
        )

    rows = ledger.query_events(table="skill_proposals", filters={"skill_name": fx["skill_name"]})
    assert [row["status"] for row in rows] == ["APPROVED", "PROPOSED", "ROLLED_BACK"]
    assert rows[-1]["skill_version"] == fx["v_approved"]


def test_fixture_15_untrusted_model_id_hash_status_overwritten(tmp_path: Path) -> None:
    fx = _load_payloads()["fixture_15"]
    untrusted = fx["untrusted_llm_output"]
    ledger = _make_ledger(tmp_path)
    policy = _load_policy()
    card = _make_card("fx15_real_card")
    real_spec_hash, lock_id = register_and_lock_spec(card, mandate=policy.mandate, ledger=ledger)
    assert real_spec_hash != untrusted["spec_hash"]
    assert lock_id != untrusted["card_id"]

    # Negative NAV returns -> OwnStage0To3Judge must deterministically REJECT,
    # overwriting any forged SUBMITTABLE / ADVANCE status from untrusted LLM output.
    rng = np.random.default_rng(99)
    returns = rng.normal(-0.002, 0.005, 730)
    nav_series = 1.0 * np.cumprod(1.0 + returns)
    cashflows = np.zeros(len(returns), dtype=float)
    nav = compute_nav_metrics(
        nav_series,
        cashflows,
        periods_per_year=365.0,
        period_start="2022-01-01",
        period_end="2023-12-31",
    )
    cost_res = compute_pessimistic_cost_and_c_star(
        gross_returns=returns,
        turnover_one_way=np.full(len(returns), 0.1),
        order_type="TAKER",
        factsheet=_load_factsheet(),
        tick_bp=1.0,
    )
    mvs = run_mvs_bundle(
        stage=3,
        pit_clock_verified=True,
        next_bar_execution_verified=True,
        cost_result=cost_res,
        nav_metrics=nav,
        folds=[(date(2022, 1, 1), date(2022, 12, 31)), (date(2023, 1, 1), date(2023, 12, 31))],
    )
    mvs["nav_cost_model"] = policy.cost.stage_3_primary_cost_model
    judge = OwnStage0To3Judge()
    verdict = judge.evaluate(
        card=card,
        stage=3,
        mvs_result=mvs,
        cost_result=cost_res,
        nav_metrics=nav,
        leakage_passed=True,
        mandate=policy.mandate,
    )
    assert verdict.decision is VerdictDecision.REJECT
    assert verdict.decision.value != untrusted["decision"]
    record_verdict(ledger, verdict, card=card, stage=3)
    verdict_rows = ledger.query_events(table="verdicts", filters={"card_id": card.card_id})
    assert len(verdict_rows) == 1
    assert verdict_rows[0]["decision"] == "REJECT"
    assert canonical_json_hash({"untrusted": untrusted}) != real_spec_hash
