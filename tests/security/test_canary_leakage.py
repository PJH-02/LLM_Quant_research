"""Canary probes across the real Zone B to Zone A release boundary."""

from __future__ import annotations

import base64
import hashlib
import json
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import pytest
import yaml
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from core.budget import BudgetManager
from core.context_compiler import ContextCompiler, ContextContaminationError, ContextItem
from core.contracts import EvidenceClass, ZoneId, canonical_json_hash
from core.exceptions import PolicyViolationError, ZoneAccessDeniedError
from core.prompt_compiler import PromptCompiler
from core.schemas import CohortContract, LedgerEvent, PromptJob
from core.zones import assert_zone_boundary, load_zone_config
from evaluation.cohort import LocalCohortManager
from evaluation.exposure import ExposureGraph
from evaluation.freeze import FreezeWorkflow, ledger_payload
from evaluation.freeze_trust import (
    HANDOFF_PURPOSE,
    HANDOFF_RECIPIENT,
    handoff_key_id,
    public_key_b64,
    sign_freeze_authorization,
    utc_time,
)
from evaluation.sandbox.docker_runner import DockerTierARunner, SandboxConfig
from evaluation.zone_b.freeze_handoff import issue_freeze_handoff, provision_handoff_key
from evaluation.zone_b.release_filter import ReleaseFilter
from evaluation.zone_b.trusted_judge import ZoneBTrustedJudge
from evaluation.zone_b.trusted_runner import ZoneBTrustedRunner, register_frozen_cohort
from registry.ledger import AppendOnlyLedger
from research.knowledge.atom_loader import KnowledgeAtom
from research.knowledge.fts_store import FTSKnowledgeStore

CANARY_TOKEN = "CANARY_ZONE_B_SECRET_987654"
ROOT = Path(__file__).resolve().parents[2]
START = "2035-01-01T00:00:00Z"
END = "2035-02-14T23:00:00Z"
EVALUATED = "2035-02-16T00:00:00Z"
ISSUED = "2035-02-17T00:00:00Z"
FINALIZED = "2035-02-18T00:00:00Z"
REPORTED = "2035-02-19T00:00:00Z"
PENDING = "2034-12-20T00:00:00Z"
SIGNED = "2034-12-25T00:00:00Z"
FROZEN = "2034-12-29T00:00:00Z"
APPROVED = "2034-12-29T12:00:00Z"
REGISTERED = "2034-12-31T12:00:00Z"
CARD_ID = "card-canary"
COHORT_ID = "cohort-canary"
APPROVER = "human:researcher"
OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["status"],
    "properties": {"status": {"type": "string"}},
}


@dataclass
class Case:
    root: Path
    zones: dict[ZoneId, Any]
    a: AppendOnlyLedger
    b: AppendOnlyLedger
    cohort: CohortContract
    strategy: Path
    anchors: Path
    human_key: Ed25519PrivateKey
    handoff_key_id: str
    release_policy: Path
    card: Any
    cohort_manager: LocalCohortManager


def _case(root: Path, *, exposed: bool = False, strategy_text: str | None = None) -> Case:
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    assert ROOT not in root.parents
    assert "zone_b" not in str(root).lower()
    zones = load_zone_config(ROOT / "policies" / "zones.yaml", override_root=root)
    zone_a, zone_b = zones[ZoneId.ZONE_A], zones[ZoneId.ZONE_B]
    for item in zones.values():
        item.root.mkdir(parents=True, exist_ok=True)
    assert "zone_b" not in str(zone_a.root).lower()
    assert zone_b.sealed_vault is not None and zone_b.secrets_dir is not None
    zone_b.sealed_vault.mkdir(parents=True, exist_ok=True)
    a = AppendOnlyLedger(zone_a.ledger_db, ZoneId.ZONE_A)
    b = AppendOnlyLedger(zone_b.ledger_db, ZoneId.ZONE_B)
    a.initialize()
    b.initialize()
    budget = BudgetManager(root / "budget.sqlite", ROOT / "policies" / "budget_defaults.yaml", a)
    manager = LocalCohortManager(a, budget)
    human_key = Ed25519PrivateKey.generate()
    handoff_public_b64 = provision_handoff_key(zone_b)
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    pinned_key_id = handoff_key_id(
        Ed25519PublicKey.from_public_bytes(base64.b64decode(handoff_public_b64))
    )
    human_public_b64 = public_key_b64(human_key.public_key())
    anchors = root / "trust-anchors.yaml"
    anchor_data = {
        "schema_version": "1.0",
        "zone_b_handoff_keys": [{"key_id": pinned_key_id, "public_key_b64": handoff_public_b64}],
        "human_approvers": [
            {
                "approver_id": APPROVER,
                "display_name": "Researcher",
                "public_key_b64": human_public_b64,
            }
        ],
    }
    anchors.write_text(yaml.safe_dump(anchor_data, allow_unicode=True), encoding="utf-8")
    card = {
        "card_id": CARD_ID,
        "version": 1,
        "root_id": "root-canary",
        "campaign_id": "crypto_c1",
        "cycle_id": "cycle-1",
        "parents": ["parent-1"],
        "context_snapshot_id": "context-canary",
        "silo": "CR",
        "entry_mode": "DATA_DRIVEN",
        "lane": "L1",
        "representation": "TargetPositionPolicy",
        "mechanism_claim": "UNRESOLVED",
        "primary_estimand": {"metric": "net_sharpe", "benchmark": "BTC"},
        "minimal_trade_representation": "long BTCUSDT perp",
        "auxiliary_predictions": [],
        "competing_explanations": [{"id": "CE1", "text": "noise", "kind": "NON_MECHANISM"}],
        "falsification": "net Sharpe below threshold",
        "cost_feasibility": {
            "method": "UNCONDITIONAL",
            "provenance": "ASSUMPTION",
            "basis": {
                "execution_mode": "taker",
                "order_type": "TAKER",
                "fill_policy": "NEXT_BAR_CLOSE",
            },
        },
        "data_requirements": [{"dataset": "synthetic", "availability_status": "PIT_VERIFIED"}],
        "activation_regime": "ALWAYS_ON",
        "complexity": "C0",
    }
    from core.schemas import HypothesisCard
    from research.hypothesis.registration import compute_spec_hash

    hypothesis = HypothesisCard.model_validate(card)
    strategy = zone_a.root / "strategy.py"
    strategy.write_text(
        strategy_text
        if strategy_text is not None
        else (
            "import polars as pl\n\ndef compute_forecast(bars):\n"
            "    return bars.select('ts', pl.lit(0.5).alias('target_position'))\n"
        ),
        encoding="utf-8",
    )
    code_hash = hashlib.sha256(strategy.read_bytes()).hexdigest()
    scope = {
        "start_utc": START,
        "end_utc": END,
        "markets": ["perp"],
        "instruments": ["BTCUSDT"],
        "symbols": ["BTCUSDT"],
        "campaign_id": hypothesis.campaign_id,
        "silo": "CR",
        "window_exposed_before_evaluation": exposed,
        **({"exposure_check_ref": COHORT_ID} if not exposed else {}),
        "card_version": 1,
    }
    cohort = CohortContract.model_validate(
        {
            "cohort_id": COHORT_ID,
            "evidence_scope": scope,
            "candidate_ids": [CARD_ID],
            "selection_rule": "ALL_MEETING_CRITERIA",
            "evaluation_at": EVALUATED,
            "evaluation_window": {"start_utc": START, "end_utc": END},
            "purpose": "OOS",
            "cost_basis": {"cost_model": "perp:stress/robust_1", "tick_bp": 1.0},
            "statistics": ["net_sharpe", "net_calmar", "max_drawdown", "trade_count"],
            "criteria": {
                "economic_rule": "CALMAR_OR_SHARPE",
                "min_net_calmar": 0.1,
                "min_net_sharpe": 0.1,
                "max_drawdown_abs": 0.35,
            },
            "primary_endpoint": "net_sharpe",
            "test_count": 1,
            "adjustment": "NONE",
            "release_at": ISSUED,
            "release_fields": ["cohort_id", "candidate_id", "decision", "evidence_class"],
            "reporting_rule": "approved aggregates",
            "frozen_at": FROZEN,
        }
    )
    manager.preregister_cohort(cohort)
    identity = {
        "card_id": CARD_ID,
        "card_version": 1,
        "root_id": "root-canary",
        "campaign_id": hypothesis.campaign_id,
    }
    spec_hash = compute_spec_hash(hypothesis)
    a.insert_record(
        "runs",
        {
            **identity,
            "run_id": "is-run",
            "attempt": 1,
            "stage": 3,
            "spec_hash": spec_hash,
            "code_hash": code_hash,
            "execution_status": "VALID",
            "seed": 7,
            "data_manifest_id": "synthetic-is",
        },
    )
    a.insert_record(
        "verdicts",
        {
            **identity,
            "verdict_id": "is-verdict",
            "run_id": "is-run",
            "stage": 3,
            "execution_status": "VALID",
            "evidence_status": "SUPPORTED_IN_SCOPE",
            "decision": "ADVANCE",
            "payload_json": {
                "metrics": {"max_drawdown": -0.12, "calmar": 1.8, "sharpe": 1.3},
                "uncertainty": {},
            },
        },
    )
    a.insert_record(
        "trials",
        {
            **identity,
            "trial_id": "trial-1",
            "run_id": "is-run",
            "N_raw": 5,
            "N_unique": 4,
            "N_hypothesis": 1,
        },
    )
    from evaluation.freeze import append_card_event

    append_card_event(
        a,
        hypothesis,
        event_type="FREEZE_PENDING",
        key="pending-1",
        at=PENDING,
        payload={"card_id": CARD_ID, "card_version": 1, "verdict_id": "is-verdict"},
    )
    return Case(
        root,
        zones,
        a,
        b,
        cohort,
        strategy,
        anchors,
        human_key,
        pinned_key_id,
        ROOT / "policies" / "release_policy.yaml",
        hypothesis,
        manager,
    )


def _approve(case: Case) -> Any:
    from evaluation.freeze import build_freeze_authorization_request

    request = build_freeze_authorization_request(
        zone_a_ledger=case.a,
        card=case.card,
        strategy_file=case.strategy,
        cohort_contract=case.cohort,
        release_policy_path=case.release_policy,
        approver_id=APPROVER,
        signed_at_utc=SIGNED,
    )
    auth = sign_freeze_authorization(request, case.human_key, APPROVER)
    return FreezeWorkflow(
        case.a,
        case.cohort_manager,
        trust_anchors_path=case.anchors,
        clock=lambda: utc_time(APPROVED),
    ).approve_freeze(
        card=case.card,
        strategy_file=case.strategy,
        cohort_contract=case.cohort,
        authorization=auth,
        release_policy_path=case.release_policy,
    )


def _run_release(case: Case) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:

    paths = case.zones[ZoneId.ZONE_B]
    case.cohort_manager.classify_evidence_class(
        cohort=case.cohort,
        exposure_graph=ExposureGraph(case.a),
        frozen_at_utc=FROZEN,
        data_min_event_utc=START,
        prospective_captured_utc=EVALUATED,
    )
    case.cohort_manager.assert_candidate_in_locked_cohort(
        COHORT_ID,
        CARD_ID,
        canonical_json_hash(case.cohort),
    )
    register_frozen_cohort(
        case.b,
        case.cohort,
        approved_by=APPROVER,
        code_sha256={CARD_ID: hashlib.sha256(case.strategy.read_bytes()).hexdigest()},
        release_policy_path=case.release_policy,
        clock=lambda: utc_time(REGISTERED),
    )
    runner = ZoneBTrustedRunner(
        paths,
        paths.sealed_vault,
        DockerTierARunner(SandboxConfig(), zone_map=case.zones),
        case.b,
        zone_map=case.zones,
        clock=lambda: utc_time(EVALUATED),
        leakage_cuts=3,
    )
    count = 1_080
    dates = [datetime.fromisoformat(START) + timedelta(hours=i) for i in range(count)]
    prices = [100.0 * 1.0008**i for i in range(count)]
    bars = pl.DataFrame({"ts": dates, "symbol": ["BTCUSDT"] * len(dates), "close": prices})
    raw_loader_calls = 0

    def load_bars() -> pl.DataFrame:
        nonlocal raw_loader_calls
        raw_loader_calls += 1
        assert raw_loader_calls == 1
        return bars.with_columns(
            pl.when(pl.arange(0, bars.height) == 5)
            .then(pl.lit(CANARY_TOKEN))
            .otherwise(pl.lit("ordinary-oos-row"))
            .alias("canary_trace")
        )

    result = runner.run_isolated_strategy(
        strategy_file=case.strategy,
        expected_sha256=hashlib.sha256(case.strategy.read_bytes()).hexdigest(),
        cohort_contract=case.cohort,
        oos_bars_loader=load_bars,
        candidate_id=CARD_ID,
    )
    verdict = ZoneBTrustedJudge(clock=lambda: utc_time(EVALUATED)).evaluate_cohort(
        cohort=case.cohort,
        sim_results={CARD_ID: result},
        zone_b_ledger=case.b,
        exposure_ledger=case.a,
    )[CARD_ID]
    if result["execution_status"] == "VALID":
        assert verdict.evidence_class in {
            EvidenceClass.HISTORICAL_PASS,
            EvidenceClass.INDEPENDENT_OOS,
        }
    else:
        assert verdict.execution_status.value == "INVALID"
    released = ReleaseFilter(
        case.release_policy,
        case.b,
        zone_b_paths=paths,
        zone_map=case.zones,
        clock=lambda: utc_time(ISSUED),
    ).filter_and_record_release(
        verdict_id=verdict.verdict_id or "",
        recipient=HANDOFF_RECIPIENT,
        purpose=HANDOFF_PURPOSE,
    )
    handoff = issue_freeze_handoff(
        zone_b_ledger=case.b,
        zone_b_paths=paths,
        zone_map=case.zones,
        release_policy_path=case.release_policy,
        trust_anchors_path=case.anchors,
        frozen_record=ledger_payload(case.a.query_events(filters={"event_type": "FROZEN"})[0]),
        cohort=case.cohort,
        candidate_id=CARD_ID,
        clock=lambda: utc_time(ISSUED),
    )
    return result, released, handoff


def _zone_a_consumers(
    tmp_path: Path, case: Case, release: dict[str, Any], handoff: dict[str, Any]
) -> tuple[str, list[dict[str, Any]]]:
    manifest = ROOT / "policies" / "doc_manifest.yaml"
    store = FTSKnowledgeStore(tmp_path / "zone-a.fts.sqlite", manifest)
    store.initialize()
    atom_data = {
        "atom_id": "zone-b-minimal-release",
        "pool": "A",
        "name": "Approved evaluation result",
        "claim_type": "empirical_finding",
        "source_locator": "verified local release",
        "source_family": "zone-b-verified-release",
        "evidence_scope": {"market": "perp"},
        "transfer_status": "untested",
        "contradictory_evidence": [],
        "is_public_literature": True,
        "body_text": json.dumps(release, sort_keys=True),
        "raw_payload": {"released_projection": release, "verified_handoff": handoff},
    }
    atom = KnowledgeAtom.model_validate({**atom_data, "raw_payload": atom_data})
    store.index_atoms([atom], source_path=Path("knowledge/atoms/pool_a_initial.yaml"))
    hits = store.search("Approved evaluation result")
    compiler = ContextCompiler()
    pack = compiler.compile(
        role="RESEARCHER",
        task_id="insight_discovery",
        context_mode="RETROSPECTIVE",
        candidates=[
            ContextItem(
                item_id="verified-release",
                source_kind="OBSERVATION",
                zone=ZoneId.ZONE_A,
                provenance_tags=("release:approved",),
                content={"text": json.dumps(release), "verified_handoff": handoff},
            )
        ],
    )
    job = PromptJob(
        job_id="canary-prompt",
        zone=ZoneId.ZONE_A,
        role="RESEARCHER",
        task_id="insight_discovery",
        mandate_id="mandate-canary",
        cycle_id="cycle-canary",
        policy_hash="policy-canary",
        role_version="1.0.0",
        skill_version="1.0.0",
        adapter_version="1.0.0",
        model_manifest_id="model-canary",
        context_snapshot_id=pack.snapshot_id,
        context_mode=pack.context_mode,
        allowed_tools=["knowledge_fts5_search"],
        allowed_dataset_ids=["synthetic"],
        allowed_windows=[{"start": "2020-01-01", "end": "2021-12-31"}],
        budget_reservation_id="budget-canary",
        max_tool_calls=1,
        max_output_tokens=100,
        deadline="2035-02-05T00:00:00Z",
        output_schema_version="1.0",
    )
    prompt = PromptCompiler(ROOT / "skills", ROOT / "policies" / "skill_manifest.yaml").compile_job(
        job=job,
        context_pack=pack,
        policy_digest_vars={"policy_version": "V4.3.1-E1", "mandate_summary": "canary test"},
        task_inputs={
            "research_focus": "approved release review",
            "observation_refs": ["local-release"],
        },
        output_schema=OUTPUT_SCHEMA,
        cli_provider="codex",
    )
    combined = (
        json.dumps(release)
        + json.dumps(handoff)
        + json.dumps(hits)
        + json.dumps(pack.items)
        + prompt.text()
    )
    return combined, hits


@pytest.mark.docker
def test_canary_in_zone_b_raw_data_never_reaches_zone_a_context(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    case = _case(tmp_path_factory.mktemp("o2case"))
    vault = case.zones[ZoneId.ZONE_B].sealed_vault
    assert vault is not None
    raw_path = vault / "raw-oos.json"
    raw_path.write_text(json.dumps({"canary": CANARY_TOKEN}), encoding="utf-8")
    assert CANARY_TOKEN in raw_path.read_text(encoding="utf-8")
    with pytest.raises(ZoneAccessDeniedError):
        assert_zone_boundary(ZoneId.ZONE_A, raw_path, case.zones)
    _approve(case)
    result, release, handoff = _run_release(case)
    assert CANARY_TOKEN not in json.dumps(result)
    assert CANARY_TOKEN not in json.dumps(release)
    assert CANARY_TOKEN not in json.dumps(handoff)
    combined, hits = _zone_a_consumers(case.root, case, release, handoff)
    assert CANARY_TOKEN not in combined
    assert hits


@pytest.mark.docker
def test_canary_in_pass_bit_success_id_failure_summary_blocked(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    case = _case(tmp_path_factory.mktemp("o2case"))
    # Place the marker only in raw Zone B bars. The real runner has a one-read loader,
    # the judge emits its fixed decision, and the release policy selects only approved fields.
    _approve(case)
    result, release, handoff = _run_release(case)
    assert result["execution_status"] == "VALID"
    assert release["decision"] == "ADVANCE"
    assert CANARY_TOKEN not in json.dumps(release)
    case.b.append_event(
        LedgerEvent(
            event_id="canary-secret-fields",
            event_type="ZONE_B_CANARY_AUDIT",
            actor="zone_b.test",
            timestamp=EVALUATED,
            node_id=CARD_ID,
            campaign_id="crypto_c1",
            silo=case.card.silo,
            spec_hash="canary-spec",
            visibility="LOCAL",
            policy_version="test/1",
            idempotency_key="canary-secret-fields",
            payload={
                "pass_bit": CANARY_TOKEN,
                "success_id": CANARY_TOKEN,
                "failure_summary": CANARY_TOKEN,
            },
        )
    )
    assert CANARY_TOKEN in json.dumps(
        case.b.query_events(filters={"event_type": "ZONE_B_CANARY_AUDIT"})
    )
    with pytest.raises(PolicyViolationError):
        ReleaseFilter(
            case.release_policy,
            case.b,
            zone_b_paths=case.zones[ZoneId.ZONE_B],
            zone_map=case.zones,
            clock=lambda: utc_time(ISSUED),
        ).filter_and_record_release(
            verdict_id=case.b.query_events(table="verdicts", filters={"cohort_id": COHORT_ID})[0][
                "verdict_id"
            ],
            recipient=HANDOFF_RECIPIENT,
            purpose=HANDOFF_PURPOSE,
            approved_fields=["pass_bit", "success_id", "failure_summary"],
        )
    combined, _ = _zone_a_consumers(case.root, case, release, handoff)
    assert CANARY_TOKEN not in combined


@pytest.mark.docker
def test_canary_in_strategy_traceback_redacted_by_release_filter(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    source = (
        "import polars as pl\ndef compute_forecast(bars):\n"
        + f"    raise ValueError('{CANARY_TOKEN}')\n"
    )
    case = _case(tmp_path_factory.mktemp("o2case"), strategy_text=source)
    _approve(case)
    result, release, handoff = _run_release(case)
    assert result["execution_status"] == "INVALID"
    assert CANARY_TOKEN not in json.dumps(result)
    assert CANARY_TOKEN not in json.dumps(release)
    assert CANARY_TOKEN not in json.dumps(handoff)
    combined, hits = _zone_a_consumers(case.root, case, release, handoff)
    assert CANARY_TOKEN not in combined
    assert hits


@pytest.mark.docker
def test_canary_in_retrospective_input_blocked(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    case = _case(tmp_path_factory.mktemp("o2case"))
    with pytest.raises(ContextContaminationError):
        ContextCompiler().compile(
            role="RESEARCHER",
            task_id="insight_discovery",
            context_mode="RETROSPECTIVE",
            strict=True,
            candidates=[
                ContextItem(
                    item_id="raw-zone-b",
                    source_kind="OBSERVATION",
                    zone=ZoneId.ZONE_B,
                    provenance_tags=("zone_b:raw",),
                    content={"text": CANARY_TOKEN},
                )
            ],
        )
    _approve(case)
    result, release, handoff = _run_release(case)
    assert CANARY_TOKEN not in json.dumps(result)
    combined, _ = _zone_a_consumers(case.root, case, release, handoff)
    assert CANARY_TOKEN not in combined


@pytest.mark.docker
def test_canary_in_docker_oos_container_cannot_exfiltrate_over_network(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    info = subprocess.run(["docker", "info"], capture_output=True, check=False, text=True)
    assert info.returncode == 0, "Docker daemon required for T2_04 network isolation"
    source = (
        "import socket\nimport polars as pl\ndef compute_forecast(bars):\n"
        "    try:\n        socket.create_connection(('1.1.1.1', 443), timeout=2)\n"
        "    except OSError:\n        pass\n"
        f"    raise ValueError('{CANARY_TOKEN}')\n"
    )
    case = _case(tmp_path_factory.mktemp("o2case"), strategy_text=source)
    _approve(case)
    result, release, handoff = _run_release(case)
    assert result["isolation"] == "DOCKER_TIER_A"
    assert CANARY_TOKEN not in json.dumps(release)
    assert CANARY_TOKEN not in json.dumps(handoff)
    remaining = subprocess.run(
        ["docker", "ps", "-a", "--filter", "name=quant-os", "-q"],
        capture_output=True,
        check=True,
        text=True,
    )
    assert not remaining.stdout.strip()
