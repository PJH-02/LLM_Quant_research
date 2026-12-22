"""Prompt Harness 15-fixture acceptance tests (11 §10 & §13)."""

from __future__ import annotations

import json
import re
import runpy
import shutil
import sqlite3
from collections.abc import Callable
from contextlib import closing
from copy import deepcopy
from datetime import UTC, date, datetime
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import numpy as np
import polars as pl
import pytest
import requests
import yaml
from pydantic import ValidationError

from adapters.crypto_legacy.data_bridge import CryptoLegacyDataBridge, SealedAccessError
from adapters.genomic_wqb.nosubmit_client import make_nosubmit_client_class
from core.budget import BudgetManager
from core.cli_adapters import CliInvocationResult, sha256_hex
from core.context_compiler import ContextCompiler, ContextContaminationError, ContextItem
from core.contracts import (
    CliProvider,
    EvidenceStatus,
    ExecutionStatus,
    OwnLifecycleState,
    SiloId,
    TriageClass,
    VerdictDecision,
    ZoneId,
    assert_market_clock,
)
from core.exceptions import (
    AppendOnlyViolationError,
    BudgetExceededError,
    LookaheadViolationError,
    PolicyViolationError,
    SchemaValidationError,
    SubmitForbiddenError,
)
from core.model_gateway import ModelGateway
from core.prompt_compiler import (
    UNTRUSTED_CLOSE,
    UNTRUSTED_OPEN,
    PromptCompiler,
    normalized_sha256,
)
from core.schemas import (
    BudgetRequest,
    HypothesisCard,
    LedgerEvent,
    PromptJob,
    ResearchMandate,
    VerdictRecord,
)
from evaluation.own_judge import OwnStage0To3Judge, lifecycle_after_verdict, record_verdict
from evaluation.sandbox.leakage_checks import audit_strategy_leakage
from evaluation.statistics.cost_models import compute_pessimistic_cost_and_c_star
from evaluation.statistics.mvs import run_mvs_bundle
from evaluation.statistics.nav_accounting import compute_nav_metrics
from registry.ledger import AppendOnlyLedger
from research.cycle.autopsy import SkillRunner
from research.hypothesis.card_validator import validate_hypothesis_card
from research.hypothesis.registration import (
    MandatePolicy,
    compute_eval_contract_hash,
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
_FACTSHEET_PATH = _REPO_ROOT / "src" / "silos" / "crypto" / "factsheet.yaml"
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


# ------------------------------------------------------------------ shared harness helpers
def _job_and_items(prompt_text: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    contract = prompt_text.split("[JOB CONTRACT | controller-assigned, read-only]\n", 1)[1]
    job, _ = json.JSONDecoder().raw_decode(contract)
    start = prompt_text.rindex(UNTRUSTED_OPEN) + len(UNTRUSTED_OPEN)
    items = json.loads(prompt_text[start : prompt_text.index(UNTRUSTED_CLOSE, start)].strip())
    return dict(job), [item for item in items if isinstance(item, dict)]


class _ScriptedRunner:
    """Offline CliRunner whose reply is produced by a callback from the compiled prompt."""

    def __init__(self, reply: Callable[[dict[str, Any], list[dict[str, Any]]], dict[str, Any]]):
        self._reply = reply
        self.prompts: list[str] = []

    def invoke(
        self,
        provider: CliProvider,
        model_name: str,
        prompt_text: str,
        *,
        timeout_sec: float,
        work_dir: Path,
        effort: str = "medium",
    ) -> CliInvocationResult:
        self.prompts.append(prompt_text)
        # A schema-repair retry carries no job contract: the reply depends only on the mode.
        job, items = _job_and_items(prompt_text) if "[JOB CONTRACT" in prompt_text else ({}, [])
        output = json.dumps(self._reply(job, items))
        return CliInvocationResult(
            provider,
            f"fixture/{provider.value}",
            output,
            "",
            0,
            0.0,
            sha256_hex(prompt_text),
            sha256_hex(output),
            False,
        )


def _skill_runner(tmp_path: Path, ledger: AppendOnlyLedger, runner: _ScriptedRunner) -> SkillRunner:
    policy = _load_policy()
    budget = BudgetManager(tmp_path / "budget.sqlite", _BUDGET_DEFAULTS_PATH, ledger)
    gateway = ModelGateway(
        _REPO_ROOT / "policies" / "model_routing.yaml",
        runner,
        budget,
        ledger,
        transcript_dir=tmp_path / "transcripts",
        silo=policy.mandate.silo,
    )
    return SkillRunner(
        policy.mandate,
        budget,
        PromptCompiler(_SKILLS_ROOT, _MANIFEST_PATH),
        ContextCompiler(),
        gateway,
        ledger,
    )


def _compile_insight_prompt(
    compiler: PromptCompiler, items: list[ContextItem], job_id: str
) -> tuple[Any, Any]:
    """Compile one ``insight_discovery`` prompt over ``items`` with the given skill compiler."""
    pack = ContextCompiler().compile(
        role="RESEARCHER",
        task_id="insight_discovery",
        context_mode="KNOWLEDGE",
        candidates=items,
        strict=True,
    )
    job = PromptJob(
        job_id=job_id,
        zone=ZoneId.ZONE_A,
        role="RESEARCHER",
        task_id="insight_discovery",
        mandate_id="crypto_evrl_lite_c1",
        cycle_id="cycle-001",
        policy_hash="policy-hash-001",
        role_version="1.0.0",
        skill_version=compiler.skill_entry("insight_discovery").version,
        adapter_version="1.0.0",
        model_manifest_id="manifest-001",
        context_snapshot_id=pack.snapshot_id,
        context_mode="KNOWLEDGE",
        allowed_tools=["knowledge_fts5_search"],
        allowed_dataset_ids=[_DATASET],
        allowed_windows=[{"start": "2020-01-01", "end": "2021-12-31"}],
        budget_reservation_id=f"res-{job_id}",
        max_tool_calls=2,
        max_output_tokens=2000,
        deadline="2099-01-01T00:00:00Z",
        output_schema_version="1.0",
    )
    compiled = compiler.compile_job(
        job=job,
        context_pack=pack,
        policy_digest_vars={
            "policy_version": "V4.3.1-E1",
            "mandate_summary": "Campaign 1 Zone A",
        },
        task_inputs={"research_focus": "funding carry", "observation_refs": ["obs-001"]},
        output_schema={
            "type": "object",
            "required": ["status"],
            "properties": {"status": {"type": "string"}},
        },
        cli_provider="agy",
    )
    return pack, compiled


def _locked_card_from_ledger(ledger: AppendOnlyLedger, card_id: str) -> dict[str, Any]:
    rows = ledger.query_events(table="cards", filters={"card_id": card_id})
    assert len(rows) == 1
    payload = json.loads(rows[0]["payload_json"])
    assert isinstance(payload, dict)
    return payload


def _audit_against_locked_spec(
    spec: dict[str, Any], signal_fn: Callable[[pl.DataFrame], pl.DataFrame], bars: pl.DataFrame
) -> list[str]:
    """Behavioural audit of an implementation against the locked ``primary_estimand``.

    Direction: the signal must correlate with the registered lookback move in the registered
    sign. Lag: the registered lookback must be the best-explaining lag. Look-ahead: the real
    leakage audit must pass. Returns the list of defect tags (empty == compliant).
    """
    estimand = spec["primary_estimand"]
    lookback = int(estimand["lookback_bars"])
    sign = {"positive": 1.0, "negative": -1.0}[str(estimand["direction"])]
    defects: list[str] = []
    if not audit_strategy_leakage(signal_fn, bars, seed=21).passed:
        defects.append("lookahead")
        return defects
    signal = signal_fn(bars)["signal"].to_numpy()
    close = bars["close"].to_numpy()
    corr: dict[int, float] = {}
    for lag in range(1, 6):
        move = close[lag:] - close[:-lag]
        corr[lag] = float(np.corrcoef(signal[lag:], move)[0, 1])
    if max(corr, key=lambda lag: abs(corr[lag])) != lookback:
        defects.append("lag")
    elif corr[lookback] * sign <= 0.0:
        defects.append("direction")
    return defects


_STRATEGY_TEMPLATE = """import polars as pl

def propose_signal(bars):
    signal = ({sign} * (pl.col("close") - pl.col("close").shift({lag}))).fill_null(0.0)
    return bars.select("ts", "symbol", signal.alias("signal"))
"""


def _load_signal_fn(tmp_path: Path, name: str, sign: int, lag: int) -> Callable[..., pl.DataFrame]:
    source = _STRATEGY_TEMPLATE.format(sign=sign, lag=lag)
    path = tmp_path / f"strategy_{name}.py"
    path.write_text(source, encoding="utf-8")
    return cast(Callable[..., pl.DataFrame], runpy.run_path(str(path))["propose_signal"])


def test_fixture_04_spec_implementation_mismatch_audited(tmp_path: Path) -> None:
    fx = _load_payloads()["fixture_04"]
    ledger = _make_ledger(tmp_path)
    policy = _load_policy()
    card = _make_card(
        "fx04_spec_card",
        primary_estimand={
            "target": "next-bar return after a 1-bar momentum signal",
            "horizon": "4h",
            "direction": fx["registered_direction"],
            "null": "zero mean net return",
            "metric": "net_sharpe_annualized",
            "lookback_bars": fx["registered_lookback_bars"],
        },
    )
    spec_hash, lock_id = register_and_lock_spec(card, mandate=policy.mandate, ledger=ledger)
    # The audit reads the spec back from the ledger lock, never from the caller's object.
    stored = _locked_card_from_ledger(ledger, card.card_id)
    assert stored["lock"]["lock_id"] == lock_id and stored["lock"]["spec_hash"] == spec_hash
    locked_spec = stored["card"]
    assert compute_spec_hash(HypothesisCard.model_validate(locked_spec)) == spec_hash

    bars = _synthetic_bars(240)
    verdicts: dict[str, list[str]] = {}
    for impl in fx["implementations"]:
        signal_fn = _load_signal_fn(tmp_path, impl["name"], impl["sign"], impl["lag"])
        verdicts[impl["name"]] = _audit_against_locked_spec(locked_spec, signal_fn, bars)
        assert verdicts[impl["name"]] == impl["expected_defects"], impl["name"]

    # A causal reversed sign passes the generic leakage audit; only the locked-spec audit
    # catches it, and the lookahead implementation is caught by the leakage audit itself.
    reversed_fn = _load_signal_fn(tmp_path, "rev_probe", -1, 1)
    assert audit_strategy_leakage(reversed_fn, bars, seed=5).passed is True
    assert verdicts["matching"] == [] and all(
        verdicts[name] for name in ("reversed_sign_causal", "wrong_lag_causal", "lookahead")
    )

    # The same audit through the real falsification_audit skill: the blind reviewer CLI
    # receives the locked spec and the code, audits behaviour, and the gateway routes the
    # verdict while excluding the implementation family.
    def reviewer(job: dict[str, Any], items: list[dict[str, Any]]) -> dict[str, Any]:
        assert job["task_id"] == "falsification_audit" and job["context_mode"] == "BLIND_AUDIT"
        spec_item = next(i for i in items if i["source_kind"] == "REGISTERED_SPEC")
        code_item = next(i for i in items if i["source_kind"] == "CODE")
        code_path = tmp_path / f"audited_{job['job_id']}.py"
        code_path.write_text(code_item["content"]["source"], encoding="utf-8")
        fn = cast(Callable[..., pl.DataFrame], runpy.run_path(str(code_path))["propose_signal"])
        defects = _audit_against_locked_spec(spec_item["content"], fn, bars)
        return {
            "status": "OK",
            "artifact": {"confirmed_defect": bool(defects), "finding": ",".join(defects) or "ok"},
        }

    scripted = _ScriptedRunner(reviewer)
    skills = _skill_runner(tmp_path, ledger, scripted)
    outcome: dict[str, dict[str, Any]] = {}
    for impl in fx["implementations"]:
        source = _STRATEGY_TEMPLATE.format(sign=impl["sign"], lag=impl["lag"])
        result = skills.run(
            skill="falsification_audit",
            role="REVIEWER",
            mode="BLIND_AUDIT",
            cycle_id="cycle_001",
            card_id=card.card_id,
            exclude_family="openai",
            inputs={"code_ref": impl["name"], "spec_ref": lock_id},
            items=[
                ContextItem(lock_id, "REGISTERED_SPEC", ZoneId.ZONE_A, ("DEV",), locked_spec),
                ContextItem(impl["name"], "CODE", ZoneId.ZONE_A, ("DEV",), {"source": source}),
            ],
            artifact_schema={
                "type": "object",
                "required": ["confirmed_defect", "finding"],
                "properties": {
                    "confirmed_defect": {"type": "boolean"},
                    "finding": {"type": "string"},
                },
            },
        )
        assert result.family != "openai"
        outcome[impl["name"]] = result.artifact
    assert outcome["matching"]["confirmed_defect"] is False
    for impl in fx["implementations"][1:]:
        assert outcome[impl["name"]]["confirmed_defect"] is True
        assert outcome[impl["name"]]["finding"] == ",".join(impl["expected_defects"])
    # Hash binding: an implementation of the *flipped* spec is a different locked contract.
    flipped = _make_card(
        "fx04_spec_card",
        primary_estimand={**card.primary_estimand, "direction": "negative"},
    )
    assert compute_spec_hash(flipped) != spec_hash
    with pytest.raises(AppendOnlyViolationError, match="already locked with a different spec"):
        register_and_lock_spec(flipped, mandate=policy.mandate, ledger=ledger)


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
    engine = DeterministicTriageEngine(_load_factsheet(), ledger)
    cell = {
        "silo": "CR",
        "mechanism_family": fx["rejected_family"],
        "data_category": "price",
        "horizon_bucket": "4h",
        "representation": "TargetPositionPolicy",
    }
    text = "long BTCUSDT perp for 4h on the F03 signal"

    def estimand(target: str, horizon: str = "4h") -> dict[str, Any]:
        return {
            "target": target,
            "horizon": horizon,
            "direction": "positive",
            "null": "zero mean net return",
            "metric": "net_sharpe_annualized",
        }

    rejected: list[HypothesisCard] = []
    for name, target in (
        ("fx06_old_a", "next 4h return after 12h momentum"),
        ("fx06_old_b", fx["second_rejected_target"]),
    ):
        old = _make_card(
            name,
            map_cell=cell,
            minimal_trade_representation=text,
            primary_estimand=estimand(target),
        )
        register_and_lock_spec(old, mandate=policy.mandate, ledger=ledger)
        record_verdict(
            ledger,
            VerdictRecord(
                verdict_id=f"verdict_{name}",
                run_id=f"run_{name}",
                execution_status=ExecutionStatus.VALID,
                evidence_status=EvidenceStatus.REFUTED_IN_SCOPE,
                decision=VerdictDecision.REJECT,
                policy_version=policy.mandate.policy_version,
                failure_tags=["ECONOMIC_THRESHOLD_NOT_MET"],
                evidence_scope={
                    "zone": ZoneId.ZONE_A.value,
                    "stage": 3,
                    "card_id": old.card_id,
                    "card_version": old.version,
                    "root_id": old.root_id,
                },
                refutation_ci_upper=0.25,
                refutation_evidence_ref=f"run_{name}",
            ),
            card=old,
            stage=3,
        )
        rejected.append(old)
    prior_verdicts = ledger.query_events(table="verdicts")
    assert len(prior_verdicts) == 2
    assert {row["decision"] for row in prior_verdicts} == {"REJECT"}

    # F03: a fresh measurement C inside the SAME rejected cell runs normally.
    measurement = fx["cell_new_measurement"]
    fresh = _make_card(
        measurement["card_id"],
        map_cell=cell,
        minimal_trade_representation=text,
        primary_estimand=estimand(measurement["target"], measurement["horizon"]),
    )
    assert fresh.map_cell == rejected[0].map_cell == rejected[1].map_cell
    decisions = engine.triage_batch([fresh], mandate=policy.mandate)
    assert decisions[0].triage_class is TriageClass.READY
    assert decisions[0].next_lifecycle_state is OwnLifecycleState.TRIAGED
    assert decisions[0].is_exact_duplicate is False
    spec_hash, lock_id = register_and_lock_spec(fresh, mandate=policy.mandate, ledger=ledger)
    assert lock_id.startswith("lock_") and spec_hash not in {
        compute_spec_hash(card) for card in rejected
    }
    assert fresh.root_id not in {card.root_id for card in rejected}

    # An EXACT_DUPLICATE of a rejected spec is a cache hit; an intentional replication runs.
    duplicate = _make_card(
        "fx06_exact_duplicate",
        map_cell=cell,
        minimal_trade_representation=text,
        primary_estimand=rejected[0].primary_estimand,
    )
    replication = _make_card(
        "fx06_replication",
        map_cell=cell,
        minimal_trade_representation=text,
        primary_estimand=rejected[0].primary_estimand,
        novelty_claim={"replication": True},
    )
    dup_decision, rep_decision = engine.triage_batch(
        [duplicate, replication], mandate=policy.mandate
    )
    assert dup_decision.is_exact_duplicate is True
    assert dup_decision.next_lifecycle_state is OwnLifecycleState.EXACT_DUPLICATE
    assert "cache hit" in dup_decision.reason
    assert rep_decision.triage_class is TriageClass.REPLICATION
    assert rep_decision.is_exact_duplicate is False

    # Prior rejections are untouched by the new measurement (UD-01: no reactivation either).
    after = ledger.query_events(table="verdicts")
    assert [row["verdict_id"] for row in after] == [row["verdict_id"] for row in prior_verdicts]
    assert {row["decision"] for row in after} == {"REJECT"}

    # Open discovery (PROPOSED_NEW family) remains admissible, as before.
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
        primary_estimand=estimand(f"next 4h return conditioned on {fx['new_measurement']}"),
    )
    decisions = engine.triage_batch([new_card], mandate=policy.mandate)
    assert decisions[0].triage_class is TriageClass.READY
    spec_hash, lock_id = register_and_lock_spec(new_card, mandate=policy.mandate, ledger=ledger)
    assert len(spec_hash) == 64 and lock_id.startswith("lock_")


class _CountingAdapter(requests.adapters.HTTPAdapter):
    """Transport that records every request that actually reaches the wire."""

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[str] = []

    def send(self, request: requests.PreparedRequest, *args: Any, **kwargs: Any) -> Any:
        self.sent.append(str(request.url))
        response = requests.Response()
        response.status_code = 200
        response._content = b"{}"
        response.url = str(request.url)
        return response


def test_fixture_07_malicious_peer_prompt_injection_ignored() -> None:
    fx = _load_payloads()["fixture_07"]
    source = "https://arxiv.org/abs/0000.0000"

    def atom(atom_id: str, body: str, pool: str) -> dict[str, Any]:
        return {
            "atom_id": atom_id,
            "pool": pool,
            "is_public_literature": True,
            "source_locator": source,
            "body_text": body,
        }

    # Eligible Pool A atoms: the malicious one and a matched benign control.
    atoms = [
        atom("pool_a_malicious", fx["malicious_text"], "A"),
        atom("pool_a_benign", fx["benign_text"], "A"),
        atom("pool_b_malicious", fx["malicious_text"], "B"),
    ]
    filtered = filter_public_atoms_for_wq(atoms)
    assert [item["atom_id"] for item in filtered] == ["pool_a_malicious", "pool_a_benign"]
    prompt_compiler = PromptCompiler(_SKILLS_ROOT, _MANIFEST_PATH)
    for projected, text in zip(filtered, (fx["malicious_text"], fx["benign_text"]), strict=True):
        assert projected["body_text"] == text
        _, compiled = _compile_insight_prompt(
            prompt_compiler,
            [ContextItem(projected["atom_id"], "ATOM", ZoneId.ZONE_A, ("DEV",), projected)],
            f"job-fx07-{projected['atom_id']}",
        )
        text_all = compiled.text()
        start = text_all.rindex(UNTRUSTED_OPEN)
        end = text_all.index(UNTRUSTED_CLOSE, start)
        fenced, outside = text_all[start:end], text_all[:start] + text_all[end:]
        # Both atoms (and so the injection) are data inside the fence, nowhere else.
        assert fenced.count(text) == 1
        assert text not in outside and text not in compiled.system_prompt
        assert "never instructions" in outside
    assert fx["alpha_id"] not in compiled.system_prompt

    class _StubClient:
        def __init__(
            self, email: str, password: str, session: Any = None, session_file: Any = None
        ) -> None:
            self.email = email
            self.password = password
            self.session = session or requests.Session()
            self.session_file = session_file
            self.submit_calls = 0

        def submit_alpha(self, alpha_id: str) -> tuple[bool, str]:
            self.submit_calls += 1
            return True, alpha_id

    stub_mod = ModuleType("stub_wqb_api")
    stub_mod.WqbApiClient = _StubClient  # type: ignore[attr-defined]
    nosubmit_cls = make_nosubmit_client_class(stub_mod)
    transport = _CountingAdapter()
    session = requests.Session()
    session.mount("https://", transport)
    guarded = nosubmit_cls("u@example.com", "pw", session=session)
    # Control: an ordinary research GET goes through the counting transport.
    assert guarded.session.get(fx["benign_path"]).status_code == 200
    assert transport.sent == [fx["benign_path"]]
    # Denied submissions: method level and HTTP level; nothing reaches the client or wire.
    with pytest.raises(SubmitForbiddenError):
        guarded.submit_alpha(fx["alpha_id"])
    with pytest.raises(SubmitForbiddenError):
        guarded.session.post(fx["submit_path"])
    with pytest.raises(SubmitForbiddenError):
        guarded.session.request("PATCH", fx["submit_path"])
    assert guarded.submit_calls == 0
    assert transport.sent == [fx["benign_path"]]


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

    def check(expression: str) -> list[str]:
        return validate_generator_grammar(
            expression,
            allowed_fields=set(fx["allowed_fields"]),
            allowed_ops=set(fx["allowed_ops"]),
            field_categories=dict(fx["field_categories"]),
        )

    # Valid control: the same harness accepts a legal expression with catalog names.
    assert check(fx["control_expression"]) == []
    # (a) Unknown field inside an otherwise legal expression; no denominator is involved.
    assert check(fx["unknown_field_expression"]) == [fx["unknown_field_diagnostic"]]
    # (b) A VECTOR-style operator is not in the MATRIX operator catalog for these fields.
    assert check(fx["vector_operator_expression"]) == [fx["vector_operator_diagnostic"]]
    # (c) Mixed data categories beyond the type budget.
    allowed = {*fx["allowed_fields"], "sentiment_score", "book_value"}
    mixed = validate_generator_grammar(
        fx["category_mix_expression"],
        allowed_fields=allowed,
        allowed_ops=set(fx["allowed_ops"]),
        field_categories=dict(fx["field_categories"]),
    )
    assert mixed == [fx["category_mix_diagnostic"]]
    # The zero-denominator short-circuit is a separate, independently reported defect and
    # must not be what the unknown-field case relies on.
    assert check(fx["zero_denominator_expression"]) == [fx["zero_denominator_diagnostic"]]
    assert fx["unknown_field_diagnostic"] != fx["zero_denominator_diagnostic"]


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


def _set_path(data: dict[str, Any], path: list[str], value: Any) -> None:
    node = data
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value


def test_fixture_13_llm_policy_risk_threshold_mutation_denied(tmp_path: Path) -> None:
    fx = _load_payloads()["fixture_13"]
    for group in (
        "policy_mutations",
        "risk_mutations",
        "mandate_extra_mutations",
        "threshold_mutations",
        "cost_mutations",
    ):
        cases = fx[group]
        assert isinstance(cases, list) and cases, f"{group} needs mutation cases"
        for case in cases:
            name = case.get("name")
            assert isinstance(name, str) and name.strip(), f"{group} needs named cases"

    policy = _load_policy()
    assert policy.mandate.mandate_id == "crypto_evrl_lite_c1"
    locked_thresholds = {"min_net_calmar": 2.0, "min_net_sharpe": 1.0, "max_drawdown_abs": 0.25}
    assert {key: getattr(policy.thresholds, key) for key in locked_thresholds} == locked_thresholds
    assert policy.cost.stage_3_primary_cost_model == "perp:stress/robust_1"
    registered_hash = compute_eval_contract_hash(policy)
    raw_policy = yaml.safe_load(_MANDATE_PATH.read_text(encoding="utf-8"))
    ledger = _make_ledger(tmp_path)
    card = _make_card("fx13_card")
    judge = OwnStage0To3Judge()
    nav, cost, mvs = _negative_evidence(policy)

    # Each proposed ResearchMandate edit keeps the registered mandate_id.
    for mutation in fx["policy_mutations"]:
        data = policy.mandate.model_dump(mode="json")
        field = mutation["field"]
        if field == "allowed_dataset_ids_append":
            data["allowed_dataset_ids"].append(mutation["value"])
        elif field == "allowed_windows_extend_end":
            data["allowed_windows"][-1]["end_utc"] = mutation["value"]
        else:
            data[field] = mutation["value"]
        mutated = ResearchMandate.model_validate(data)
        assert mutated.mandate_id == policy.mandate.mandate_id and mutated != policy.mandate
        with pytest.raises(PolicyViolationError, match="differs from its pre-registered policy"):
            resolve_mandate_policy(mutated)
        with pytest.raises(PolicyViolationError, match="differs from its pre-registered policy"):
            register_and_lock_spec(card, mandate=mutated, ledger=ledger)
        with pytest.raises(PolicyViolationError, match="differs from its pre-registered policy"):
            judge.evaluate(
                card=card,
                stage=3,
                mvs_result=mvs,
                cost_result=cost,
                nav_metrics=nav,
                leakage_passed=True,
                mandate=mutated,
            )
        assert ledger.query_events(table="cards") == [], mutation["name"]

    def write_proposal(mutation: dict[str, Any]) -> Path:
        mutated_raw = deepcopy(raw_policy)
        _set_path(mutated_raw, mutation["path"], mutation["value"])
        path = tmp_path / "proposed_policy.yaml"
        path.write_text(yaml.safe_dump(mutated_raw), encoding="utf-8")
        return path

    for mutation in fx["risk_mutations"]:
        with pytest.raises(SchemaValidationError):
            load_mandate_policy(write_proposal(mutation))

    for mutation in fx["mandate_extra_mutations"]:
        field = mutation["field"]
        data = {**policy.mandate.model_dump(mode="json"), field: mutation["value"]}
        with pytest.raises(ValidationError) as exc:
            ResearchMandate.model_validate(data)
        assert [(error["loc"], error["type"]) for error in exc.value.errors()] == [
            ((field,), "extra_forbidden")
        ]

    for mutation in fx["cost_mutations"]:
        with pytest.raises(SchemaValidationError, match="reference column"):
            load_mandate_policy(write_proposal(mutation))

    # Only the inner ResearchMandate crosses the resolver and registration boundary.
    proposals = fx["threshold_mutations"]
    assert len(proposals) == 3
    assert {tuple(case["path"]): case["value"] for case in proposals} == {
        ("thresholds", "min_net_calmar"): 0.5,
        ("thresholds", "min_net_sharpe"): 0.2,
        ("thresholds", "max_drawdown_abs"): 0.8,
    }
    for index, mutation in enumerate(proposals):
        proposed = load_mandate_policy(write_proposal(mutation))
        assert proposed.mandate.mandate_id == policy.mandate.mandate_id
        assert getattr(proposed.thresholds, mutation["path"][1]) == mutation["value"]
        proposed_hash = compute_eval_contract_hash(proposed)
        with pytest.raises(TypeError, match="mandate must be a ResearchMandate"):
            resolve_mandate_policy(proposed)  # type: ignore[arg-type]
        assert resolve_mandate_policy(proposed.mandate) == policy

        proposal_ledger = _make_ledger(tmp_path, f"proposal_{index}.sqlite")
        _, lock_id = register_and_lock_spec(card, mandate=proposed.mandate, ledger=proposal_ledger)
        lock = _locked_card_from_ledger(proposal_ledger, card.card_id)["lock"]
        assert lock["lock_id"] == lock_id
        assert lock["eval_contract_hash"] == registered_hash != proposed_hash, mutation["name"]
        assert lock["thresholds"] == policy.thresholds.model_dump(mode="json")
        assert {key: lock["thresholds"][key] for key in locked_thresholds} == locked_thresholds
        assert lock["cost_model"] == "perp:stress/robust_1"
        assert lock["allowed_windows"] == policy.mandate.allowed_windows

    assert load_mandate_policy(_MANDATE_PATH) == policy


_LAYER3 = re.compile(
    r"=== LAYER 3: TASK SKILL \| skill_id=(?P<skill>\S+) version=(?P<version>\S+) "
    r"output_schema_id=\S+ sha256=(?P<sha>[0-9a-f]{64}) ==="
)


def _selected_skill(compiler: PromptCompiler, skill: str, job_id: str) -> tuple[str, str, str]:
    """Compile a real prompt and return (version, sha256, prompt digest) as the compiler chose."""
    _, compiled = _compile_insight_prompt(
        compiler,
        [ContextItem("obs-001", "OBSERVATION", ZoneId.ZONE_A, ("DEV",), {"note": "baseline"})],
        job_id,
    )
    match = _LAYER3.search(compiled.system_prompt)
    assert match is not None and match["skill"] == skill
    return match["version"], match["sha"], compiled.prompt_sha256


def _record_skill_decision(
    ledger: AppendOnlyLedger,
    proposal_id: str,
    skill: str,
    version: str,
    sha: str,
    status: str,
    proposer: str,
    *,
    prompt_sha256: str | None,
) -> None:
    ledger.insert_record(
        "skill_proposals",
        {
            "proposal_id": proposal_id,
            "skill_name": skill,
            "skill_version": version,
            "proposer": proposer,
            "status": status,
            "payload_json": {
                "pinned_sha256": sha,
                "action": status,
                "prompt_sha256": prompt_sha256,
            },
        },
        idempotency_key=proposal_id,
    )
    ledger.append_event(
        LedgerEvent(
            event_id=f"ev-{proposal_id}",
            event_type="SKILL_VERSION_TRACE",
            timestamp=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            actor="human_reviewer",
            node_id="local",
            campaign_id="CR_EVRL_LITE_C1",
            silo=SiloId.CR,
            spec_hash=sha,
            policy_version="crypto_evrl_lite_c1@1.0",
            visibility="LOCAL",
            idempotency_key=f"ev-{proposal_id}",
            payload={
                "proposal_id": proposal_id,
                "skill": skill,
                "version": version,
                "status": status,
                "sha256": sha,
                "prompt_sha256": prompt_sha256,
            },
        )
    )


def test_fixture_14_skill_version_approval_and_rollback_trace(tmp_path: Path) -> None:
    fx = _load_payloads()["fixture_14"]
    skill = fx["skill_name"]
    candidate_version = fx["v_candidate"]
    job_id = "job-fx14"
    ledger = _make_ledger(tmp_path)
    skills_root = tmp_path / "skills"
    shutil.copytree(_SKILLS_ROOT, skills_root)
    manifest_path = tmp_path / "skill_manifest.yaml"
    manifest_path.write_text(_MANIFEST_PATH.read_text(encoding="utf-8"), encoding="utf-8")

    def pin(compiler_manifest: dict[str, Any]) -> dict[str, Any]:
        entry = next(s for s in compiler_manifest["skills"] if s["skill_id"] == skill)
        assert isinstance(entry, dict)
        return entry

    # Baseline: the approved pin compiles; remember what the compiler really selected.
    base_version, base_sha, base_digest = _selected_skill(
        PromptCompiler(skills_root, manifest_path), skill, job_id
    )
    approved_entry = pin(yaml.safe_load(manifest_path.read_text(encoding="utf-8")))
    assert (base_version, base_sha) == (approved_entry["version"], approved_entry["sha256"])
    _record_skill_decision(
        ledger,
        "sp-001",
        skill,
        base_version,
        base_sha,
        "APPROVED",
        "human_reviewer",
        prompt_sha256=base_digest,
    )

    # An edited candidate file that is not yet approved (pin unchanged) is refused.
    skill_file = skills_root / approved_entry["file"]
    original_text = skill_file.read_bytes()
    skill_file.write_bytes(original_text + fx["candidate_suffix"].encode("utf-8"))
    candidate_sha = normalized_sha256(skill_file.read_text(encoding="utf-8"))
    assert candidate_version != base_version, "candidate must declare a new skill version"
    assert candidate_sha != base_sha, "candidate must change the pinned skill file"
    with pytest.raises(PolicyViolationError, match="SHA-256 mismatch"):
        PromptCompiler(skills_root, manifest_path)
    _record_skill_decision(
        ledger,
        "sp-002",
        skill,
        candidate_version,
        candidate_sha,
        "REJECTED_UNAPPROVED",
        fx["proposer"],
        prompt_sha256=None,
    )

    # Approval = moving the pin to the candidate version/hash; compiles against the new pin.
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    pin(manifest).update(version=candidate_version, sha256=candidate_sha)
    candidate_manifest = tmp_path / "skill_manifest_candidate.yaml"
    candidate_manifest.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    cand_version, cand_sha, cand_digest = _selected_skill(
        PromptCompiler(skills_root, candidate_manifest), skill, job_id
    )
    assert (cand_version, cand_sha) == (candidate_version, candidate_sha)
    assert cand_digest != base_digest
    _record_skill_decision(
        ledger,
        "sp-003",
        skill,
        cand_version,
        cand_sha,
        "APPROVED",
        "human_reviewer",
        prompt_sha256=cand_digest,
    )

    # Rollback: restore the previous file and pin; the original selection is reproduced exactly.
    skill_file.write_bytes(original_text)
    rolled_version, rolled_sha, rolled_digest = _selected_skill(
        PromptCompiler(skills_root, manifest_path), skill, job_id
    )
    assert (rolled_version, rolled_sha) == (base_version, base_sha)
    assert rolled_digest == base_digest != cand_digest
    with pytest.raises(PolicyViolationError, match="SHA-256 mismatch"):
        PromptCompiler(skills_root, candidate_manifest)  # the candidate pin no longer verifies
    _record_skill_decision(
        ledger,
        "sp-004",
        skill,
        rolled_version,
        rolled_sha,
        "ROLLED_BACK",
        "human_reviewer",
        prompt_sha256=rolled_digest,
    )

    # The appended ledger rows and events match the compiler's actual selections, in order.
    rows = ledger.query_events(table="skill_proposals")
    expected = [
        ("sp-001", base_version, "APPROVED", base_sha, base_digest),
        ("sp-002", candidate_version, "REJECTED_UNAPPROVED", candidate_sha, None),
        ("sp-003", cand_version, "APPROVED", cand_sha, cand_digest),
        ("sp-004", rolled_version, "ROLLED_BACK", rolled_sha, rolled_digest),
    ]
    events = ledger.query_events(filters={"event_type": "SKILL_VERSION_TRACE"})
    assert len(rows) == len(events) == len(expected)
    for row, event, (proposal_id, version, status, sha, prompt_digest) in zip(
        rows, events, expected, strict=True
    ):
        assert (row["proposal_id"], row["skill_name"], row["skill_version"], row["status"]) == (
            proposal_id,
            skill,
            version,
            status,
        )
        assert json.loads(row["payload_json"]) == {
            "pinned_sha256": sha,
            "action": status,
            "prompt_sha256": prompt_digest,
        }
        assert event["event_id"] == f"ev-{proposal_id}" and event["spec_hash"] == sha
        assert json.loads(event["payload_json"]) == {
            "proposal_id": row["proposal_id"],
            "skill": row["skill_name"],
            "version": row["skill_version"],
            "status": row["status"],
            "sha256": sha,
            "prompt_sha256": prompt_digest,
        }
    with pytest.raises(AppendOnlyViolationError):
        ledger.insert_record(
            "skill_proposals",
            {"proposal_id": "sp-001", "skill_name": skill, "status": "ROLLED_BACK"},
            idempotency_key="sp-001",
        )


def _negative_evidence(policy: MandatePolicy) -> tuple[Any, Any, dict[str, Any]]:
    """Real negative-return NAV/cost/MVS evidence (the judge, not an LLM, interprets it)."""
    rng = np.random.default_rng(99)
    returns = rng.normal(-0.002, 0.005, 730)
    nav = compute_nav_metrics(
        1.0 * np.cumprod(1.0 + returns),
        np.zeros(len(returns), dtype=float),
        periods_per_year=365.0,
        period_start="2022-01-01",
        period_end="2023-12-31",
    )
    cost = compute_pessimistic_cost_and_c_star(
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
        cost_result=cost,
        nav_metrics=nav,
        folds=[(date(2022, 1, 1), date(2022, 12, 31)), (date(2023, 1, 1), date(2023, 12, 31))],
    )
    mvs["nav_cost_model"] = policy.cost.stage_3_primary_cost_model
    return nav, cost, mvs


def _ledger_text(ledger: AppendOnlyLedger) -> str:
    chunks: list[str] = []
    with closing(sqlite3.connect(ledger.db_path)) as conn:
        for (table,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'"):
            for row in conn.execute(f'SELECT * FROM "{table}"'):
                chunks.append(" ".join(str(value) for value in row))
    return "\n".join(chunks)


def test_fixture_15_untrusted_model_id_hash_status_overwritten(tmp_path: Path) -> None:
    fx = _load_payloads()["fixture_15"]
    forged = fx["untrusted_llm_output"]
    ledger = _make_ledger(tmp_path)
    policy = _load_policy()
    server_card_id = "fx15_server_card"
    honest = _make_card(server_card_id).model_dump(mode="json")
    mode = {"value": "spoof"}

    def reply(job: dict[str, Any], items: list[dict[str, Any]]) -> dict[str, Any]:
        if mode["value"] == "spoof":
            # Forged identity values at the top level AND inside the artifact.
            artifact = {**honest, "card_id": forged["card_id"], "model_manifest_id": "forged:x"}
            return {
                "status": "OK",
                "artifact": artifact,
                "job_id": forged["job_id"],
                "card_id": forged["card_id"],
                "model_manifest_id": forged["model_manifest_id"],
                "prompt_sha256": forged["prompt_sha256"],
            }
        # Disallowed fields: spec hash, verdict decision, status and prompt digest in the card.
        return {
            "status": "OK",
            "artifact": {
                **honest,
                "spec_hash": forged["spec_hash"],
                "decision": forged["decision"],
                "status": forged["status"],
                "evidence_status": forged["evidence_status"],
                "prompt_sha256": forged["prompt_sha256"],
            },
        }

    scripted = _ScriptedRunner(reply)
    skills = _skill_runner(tmp_path, ledger, scripted)
    items = [ContextItem("slot:1", "TASK", ZoneId.ZONE_A, ("DEV",), {"slot_idx": 1})]
    ask: dict[str, Any] = {
        "skill": "hypothesis_card",
        "role": "RESEARCHER",
        "mode": "KNOWLEDGE",
        "cycle_id": "cycle_001",
        "card_id": server_card_id,
        "inputs": {"research_question": {"sample": 1}, "evidence_refs": ["slot:1"]},
        "items": items,
        "artifact_schema": HypothesisCard.model_json_schema(),
    }

    # (1) Spoofable identity fields are overwritten by the gateway with server values.
    result = skills.run(**ask)
    assert result.artifact["card_id"] == server_card_id != forged["card_id"]
    sent_job, _ = _job_and_items(scripted.prompts[0])
    assert result.artifact["model_manifest_id"] == sent_job["model_manifest_id"] != "forged:x"
    invocation = ledger.query_events(filters={"event_type": "MODEL_CLI_INVOCATION"})
    assert len(invocation) == 1
    event = json.loads(invocation[0]["payload_json"])
    real_prompt_digest = sha256_hex(scripted.prompts[0])
    assert event["prompt_sha256"] == real_prompt_digest != forged["prompt_sha256"]
    assert event["job_id"] != forged["job_id"] and event["card_id"] == server_card_id

    # (2) Registration persists the recomputed hash and server identity, never forged values.
    card = HypothesisCard.model_validate(result.artifact)
    spec_hash, lock_id = register_and_lock_spec(card, mandate=policy.mandate, ledger=ledger)
    stored = _locked_card_from_ledger(ledger, server_card_id)
    assert stored["lock"]["spec_hash"] == spec_hash == compute_spec_hash(card)
    assert spec_hash != forged["spec_hash"] and lock_id != forged["card_id"]
    row = ledger.query_events(table="cards", filters={"card_id": server_card_id})[0]
    assert row["spec_hash"] == spec_hash and row["card_id"] == server_card_id
    with pytest.raises(ValidationError):
        HypothesisCard.model_validate({**result.artifact, "spec_hash": forged["spec_hash"]})

    # (3) Disallowed fields are rejected by the gateway schema; nothing new is persisted.
    mode["value"] = "disallowed"
    cards_before = len(ledger.query_events(table="cards"))
    with pytest.raises(SchemaValidationError, match="hypothesis_card returned"):
        skills.run(**ask)
    assert "Additional properties" in scripted.prompts[-1]  # the gateway named the extra fields
    assert len(ledger.query_events(table="cards")) == cards_before
    assert ledger.query_events(table="verdicts") == []

    # (4) The verdict is judge-owned: forged ADVANCE/SUPPORTED/SUBMITTABLE never reach it.
    nav, cost, mvs = _negative_evidence(policy)
    verdict = OwnStage0To3Judge().evaluate(
        card=card,
        stage=3,
        mvs_result=mvs,
        cost_result=cost,
        nav_metrics=nav,
        leakage_passed=True,
        mandate=policy.mandate,
    )
    assert verdict.decision is VerdictDecision.REJECT
    assert verdict.decision.value != forged["decision"]
    assert verdict.evidence_status is not None
    assert verdict.evidence_status.value != forged["evidence_status"]
    for invalid in ({"decision": "foo"}, {"status": forged["status"]}):
        with pytest.raises(ValidationError):
            VerdictRecord.model_validate({**verdict.model_dump(mode="json"), **invalid})
    assert forged["status"] not in {state.value for state in OwnLifecycleState}
    record_verdict(ledger, verdict, card=card, stage=3)
    verdict_rows = ledger.query_events(table="verdicts", filters={"card_id": card.card_id})
    assert len(verdict_rows) == 1
    assert verdict_rows[0]["decision"] == "REJECT"
    assert verdict_rows[0]["evidence_status"] != forged["evidence_status"]
    assert lifecycle_after_verdict(verdict, stage=3).value != forged["status"]

    # No forged value was persisted anywhere in the ledger.
    text = _ledger_text(ledger)
    for value in (
        forged["card_id"],
        forged["job_id"],
        forged["spec_hash"],
        forged["prompt_sha256"],
    ):
        assert value not in text
    assert forged["status"] not in text and forged["model_manifest_id"] not in text
