"""Canary probes across Zone B to Zone A boundaries.

The repository has no Zone-B-origin routing-change producer or consumer: searches for
``routing.?change`` found only ModelGateway's static ``model_routing.yaml`` selection,
not a route-change artifact. Tests therefore assert route-selection invariance in the O2
chain instead of inventing a routing-change record.
"""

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
from core.cli_adapters import CliInvocationResult, sha256_hex
from core.context_compiler import (
    ContextCompiler,
    ContextContaminationError,
    ContextItem,
    ContextMode,
)
from core.contracts import (
    CliProvider,
    EvidenceClass,
    EvidenceStatus,
    ExecutionStatus,
    JobStatus,
    OwnLifecycleState,
    SiloId,
    VerdictDecision,
    ZoneId,
    canonical_json_hash,
)
from core.exceptions import PolicyViolationError, ZoneAccessDeniedError
from core.model_gateway import ModelGateway
from core.prompt_compiler import PromptCompiler
from core.schemas import BudgetRequest, CohortContract, LedgerEvent, PromptJob, VerdictRecord
from core.zones import assert_zone_boundary, load_zone_config
from evaluation.candidate_report import CandidateReportInputs, build_candidate_report
from evaluation.cohort import LocalCohortManager
from evaluation.exposure import ExposureGraph
from evaluation.freeze import FreezeWorkflow, ledger_payload
from evaluation.freeze_trust import (
    HANDOFF_PURPOSE,
    HANDOFF_RECIPIENT,
    handoff_key_id,
    load_trust_anchors,
    public_key_b64,
    sign_freeze_authorization,
    utc_time,
    verify_freeze_handoff,
)
from evaluation.sandbox.docker_runner import DockerTierARunner, SandboxConfig
from evaluation.zone_b.freeze_handoff import issue_freeze_handoff, provision_handoff_key
from evaluation.zone_b.release_filter import ReleaseFilter
from evaluation.zone_b.trusted_judge import (
    CLAIM_EVENT_TYPE,
    COHORT_EVENT_TYPE,
    ZoneBTrustedJudge,
)
from evaluation.zone_b.trusted_runner import (
    REDACTED_STRATEGY_ERROR,
    ZoneBTrustedRunner,
    register_frozen_cohort,
    zone_b_event,
)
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
    budget: BudgetManager


def make_case(root: Path, *, exposed: bool = False, strategy_text: str | None = None) -> Case:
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
        idempotency_key="is-run",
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
        budget,
    )


def approve_case(case: Case) -> Any:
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


def run_zone_b_release(case: Case) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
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


def release_from_zone_b_verdict_fixture(
    case: Case,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Seed an append-only Zone B verdict carrying private extension fields.

    The normal O2 chain is tested separately. This fixture isolates ReleaseFilter and signed
    handoff projection with secret fields in a Zone B VerdictRecord's opaque scope extension.
    """
    paths = case.zones[ZoneId.ZONE_B]
    register_frozen_cohort(
        case.b,
        case.cohort,
        approved_by=APPROVER,
        code_sha256={CARD_ID: hashlib.sha256(case.strategy.read_bytes()).hexdigest()},
        release_policy_path=case.release_policy,
        clock=lambda: utc_time(REGISTERED),
    )
    verdict_id = "zbverdict_" + "c" * 64
    run_id = "zbrun_test_release_projection"
    verdict = VerdictRecord.model_validate(
        {
            "verdict_id": verdict_id,
            "run_id": run_id,
            "execution_status": ExecutionStatus.VALID.value,
            "evidence_status": EvidenceStatus.SUPPORTED_IN_SCOPE.value,
            "decision": VerdictDecision.ADVANCE.value,
            "evidence_class": EvidenceClass.HISTORICAL_PASS.value,
            "evidence_scope": {
                **case.cohort.evidence_scope,
                "zone": "ZONE_B",
                "cohort_id": COHORT_ID,
                "candidate_id": CARD_ID,
                "stage": 4,
                "run_id": run_id,
                "period_start": START,
                "period_end": END,
                "cost_model": "perp:stress/robust_1",
                "zone_b_private_fields": {
                    "pass_bit": CANARY_TOKEN,
                    "success_id": CANARY_TOKEN,
                    "failure_summary": CANARY_TOKEN,
                },
            },
            "cohort_id": COHORT_ID,
            "policy_version": "zone_b_test_fixture/1",
            "failure_tags": [],
            "sharpe": 1.5,
            "metrics": {
                "net_calmar": 2.0,
                "net_sharpe": 1.5,
                "max_drawdown": -0.1,
                "trade_count": 0.0,
            },
            "uncertainty": {
                "short_sample_warning": False,
                "account_ruined": False,
                "selection_rule": "ALL_MEETING_CRITERIA",
                "isolation": "DOCKER_TIER_A",
                "leakage_audit_passed": True,
                "reference_columns_informational_only": True,
            },
            "decided_at": EVALUATED,
        }
    )
    assert verdict.evidence_status is not None
    assert verdict.decision is not None
    case.b.insert_record(
        "verdicts",
        {
            "verdict_id": verdict_id,
            "run_id": run_id,
            "card_id": CARD_ID,
            "campaign_id": case.card.campaign_id,
            "stage": 4,
            "execution_status": verdict.execution_status.value,
            "evidence_status": verdict.evidence_status.value,
            "decision": verdict.decision.value,
            "evidence_class": verdict.evidence_class.value,
            "cohort_id": COHORT_ID,
            "policy_version": verdict.policy_version,
            "failure_tags_json": [],
            "decided_at_utc": EVALUATED,
            "payload_json": verdict.model_dump(mode="json", exclude_none=False),
        },
        idempotency_key=verdict_id,
    )
    claim_id = "test-claim-release-projection"
    contract_hash = canonical_json_hash(case.cohort)
    case.b.append_event(
        zone_b_event(
            CLAIM_EVENT_TYPE,
            node_id=COHORT_ID,
            campaign_id=case.card.campaign_id,
            silo=SiloId(case.card.silo),
            spec_hash=contract_hash,
            actor="zone_b.trusted_judge",
            timestamp=EVALUATED,
            payload={
                "cohort_id": COHORT_ID,
                "claim_id": claim_id,
                "cohort_contract_sha256": contract_hash,
                "result_sha256": {CARD_ID: "0" * 64},
                "exposure_binding_sha256": {CARD_ID: None},
                "decided_at": EVALUATED,
            },
            idempotency_key=f"{CLAIM_EVENT_TYPE}:{COHORT_ID}",
            correlation_id=COHORT_ID,
            policy_version="zone_b_trusted_judge/test",
        )
    )
    case.b.append_event(
        zone_b_event(
            COHORT_EVENT_TYPE,
            node_id=COHORT_ID,
            campaign_id=case.card.campaign_id,
            silo=SiloId(case.card.silo),
            spec_hash=contract_hash,
            actor="zone_b.trusted_judge",
            timestamp=EVALUATED,
            payload={
                "cohort_id": COHORT_ID,
                "cohort_contract_sha256": contract_hash,
                "claim_id": claim_id,
                "selection_rule": "ALL_MEETING_CRITERIA",
                "verdict_ids": {CARD_ID: verdict_id},
                "decisions": {CARD_ID: VerdictDecision.ADVANCE.value},
            },
            idempotency_key=f"{COHORT_EVENT_TYPE}:{COHORT_ID}",
            correlation_id=COHORT_ID,
            policy_version="zone_b_trusted_judge/test",
        )
    )
    released = ReleaseFilter(
        case.release_policy,
        case.b,
        zone_b_paths=paths,
        zone_map=case.zones,
        clock=lambda: utc_time(ISSUED),
    ).filter_and_record_release(
        verdict_id=verdict_id,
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
    return released, handoff


def build_zone_a_candidate_report(case: Case, bundle: Any, handoff: dict[str, Any]) -> Path:
    lifecycle = FreezeWorkflow(
        case.a,
        case.cohort_manager,
        trust_anchors_path=case.anchors,
        clock=lambda: utc_time(FINALIZED),
    ).finalize_oos_and_mark_ready(frozen_bundle=bundle, handoff=handoff)
    assert lifecycle is OwnLifecycleState.LIVE_PILOT_READY
    path = case.root / "candidate-report.md"
    build_candidate_report(
        zone_a_ledger=case.a,
        card=case.card,
        frozen_bundle=bundle,
        report_inputs=CandidateReportInputs(
            hedge_leg_margin_constraints=[],
            known_limitations=["Synthetic test data."],
            exposure_notes="UNKNOWN",
            factor_betas="UNKNOWN",
        ),
        parity_report=None,
        trust_anchors_path=case.anchors,
        out_md_path=path,
        clock=lambda: utc_time(REPORTED),
    )
    return path


def _zone_a_consumers(
    case: Case,
    release: dict[str, Any],
    handoff: dict[str, Any],
    *,
    report_path: Path | None = None,
    extra_items: list[ContextItem] | None = None,
    context_mode: ContextMode = "RETROSPECTIVE",
) -> tuple[str, list[dict[str, Any]], Any, Any, PromptJob, str]:
    verified = verify_freeze_handoff(handoff, anchors=load_trust_anchors(case.anchors))
    assert verified.payload["released_projection"] == release
    handoff_summary = {
        "card_id": verified.payload["card_id"],
        "decision": verified.payload["decision"],
        "evidence_class": verified.payload["evidence_class"],
        "effective_disposition": verified.payload["effective_disposition"],
    }
    report_text = report_path.read_text(encoding="utf-8") if report_path is not None else ""
    released_content = {
        "released_projection": release,
        "verified_handoff": handoff_summary,
    }
    manifest = ROOT / "policies" / "doc_manifest.yaml"
    store = FTSKnowledgeStore(case.root / "zone-a.fts.sqlite", manifest)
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
        "body_text": json.dumps(
            {
                **released_content,
                "candidate_report": report_text,
            },
            sort_keys=True,
        ),
        "raw_payload": {**released_content, "candidate_report": report_text},
    }
    atom = KnowledgeAtom.model_validate({**atom_data, "raw_payload": atom_data})
    store.index_atoms([atom], source_path=Path("knowledge/atoms/pool_a_initial.yaml"))
    hits = store.search("Approved evaluation result")
    compiler = ContextCompiler()
    candidates = [
        ContextItem(
            item_id="verified-release",
            source_kind="OBSERVATION",
            zone=ZoneId.ZONE_A,
            provenance_tags=("release:approved",),
            content=released_content,
        )
    ]
    if report_text:
        candidates.append(
            ContextItem(
                item_id="candidate-report",
                source_kind="REPORT",
                zone=ZoneId.ZONE_A,
                provenance_tags=("candidate-report:finalized",),
                content={"candidate_report": report_text},
            )
        )
    candidates.extend(extra_items or [])
    pack = compiler.compile(
        role="RESEARCHER",
        task_id="insight_discovery",
        context_mode=context_mode,
        candidates=candidates,
    )
    assert pack.items
    assert any(item["item_id"] == "verified-release" for item in pack.items)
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
        context_mode=context_mode,
        allowed_tools=["knowledge_fts5_search"],
        allowed_dataset_ids=["synthetic"],
        allowed_windows=[{"start": "2020-01-01", "end": "2021-12-31"}],
        budget_reservation_id="budget-canary",
        max_tool_calls=1,
        max_output_tokens=100,
        deadline="2035-02-05T00:00:00Z",
        output_schema_version="1.0",
    )
    report_ref = report_path.name if report_path is not None else ""
    research_focus = (
        f"Review {release.get('decision')} for {release.get('candidate_id')} using {report_ref}"
    )
    observation_refs = [str(release.get("cohort_id", ""))]
    if report_ref:
        observation_refs.append(report_ref)
    prompt = PromptCompiler(ROOT / "skills", ROOT / "policies" / "skill_manifest.yaml").compile_job(
        job=job,
        context_pack=pack,
        policy_digest_vars={"policy_version": "V4.3.1-E1", "mandate_summary": "canary test"},
        task_inputs={"research_focus": research_focus, "observation_refs": observation_refs},
        output_schema=OUTPUT_SCHEMA,
        cli_provider="codex",
    )
    assert str(release.get("decision")) in prompt.text()
    assert research_focus in prompt.text()
    if report_path is not None:
        assert report_path.name in prompt.text()
        assert "Candidate Report" in prompt.text()
    combined = (
        json.dumps(release)
        + json.dumps(handoff_summary)
        + json.dumps(hits)
        + json.dumps(pack.items)
        + prompt.text()
        + report_text
    )
    return combined, hits, pack, prompt, job, report_text


class _TranscriptRunner:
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
        output = json.dumps(
            {"status": "OK", "artifact_type": "note", "artifact": {"text": "local trace test"}}
        )
        return CliInvocationResult(
            cli_provider=provider,
            model_name=model_name,
            raw_stdout=output,
            raw_stderr="",
            exit_code=0,
            wall_time_sec=0.01,
            prompt_sha256=sha256_hex(prompt_text),
            output_sha256=sha256_hex(output),
            quota_exhausted=False,
        )


def _record_prompt_trace(case: Case, job: PromptJob, prompt_text: str) -> str:
    transcript_dir = case.root / "prompt-trace"
    gateway = ModelGateway(
        ROOT / "policies" / "model_routing.yaml",
        _TranscriptRunner(),
        case.budget,
        transcript_dir=transcript_dir,
    )
    provider = gateway.select_route(job.role)[0]
    reservation = case.budget.reserve(
        BudgetRequest(
            request_id="prompt-trace-canary",
            cli_provider=provider,
            calls=1,
            session_wall_sec=1.0,
        ),
        campaign_id=case.card.campaign_id,
    )
    job = job.model_copy(update={"budget_reservation_id": reservation.reservation_id})
    result = gateway.execute_job(
        job,
        prompt_text,
        OUTPUT_SCHEMA,
        work_dir=case.root,
    )
    assert result.status is JobStatus.OK
    transcripts = list(transcript_dir.glob("*.json"))
    assert len(transcripts) == 1
    transcript = transcripts[0].read_text(encoding="utf-8")
    assert CANARY_TOKEN not in transcript
    return transcript


@pytest.mark.docker
def test_canary_in_zone_b_raw_data_never_reaches_zone_a_context(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    source = (
        "import polars as pl\ndef compute_forecast(bars):\n"
        "    if 'canary_trace' in bars.columns:\n"
        "        raise ValueError(str(bars['canary_trace'][5]))\n"
        "    return bars.select('ts', pl.lit(0.5).alias('target_position'))\n"
    )
    case = make_case(tmp_path_factory.mktemp("o2case"), strategy_text=source)
    vault = case.zones[ZoneId.ZONE_B].sealed_vault
    assert vault is not None
    raw_path = vault / "raw-oos.json"
    raw_path.write_text(json.dumps({"canary": CANARY_TOKEN}), encoding="utf-8")
    assert CANARY_TOKEN in raw_path.read_text(encoding="utf-8")
    with pytest.raises(ZoneAccessDeniedError):
        assert_zone_boundary(ZoneId.ZONE_A, raw_path, case.zones)
    bundle = approve_case(case)
    result, release, handoff = run_zone_b_release(case)
    assert result["execution_status"] == "VALID"
    assert CANARY_TOKEN not in json.dumps(result)
    assert CANARY_TOKEN not in json.dumps(release)
    assert CANARY_TOKEN not in json.dumps(handoff)
    report_path = build_zone_a_candidate_report(case, bundle, handoff)
    combined, hits, pack, prompt, _, report_text = _zone_a_consumers(
        case, release, handoff, report_path=report_path
    )
    assert CANARY_TOKEN not in combined
    assert hits
    assert len(pack.items) >= 2
    assert "ADVANCE" in prompt.text()
    assert "Candidate Report" in prompt.text()
    assert report_text in combined


def test_canary_in_pass_bit_success_id_failure_summary_blocked(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    case = make_case(tmp_path_factory.mktemp("o2case"))
    bundle = approve_case(case)
    release, handoff = release_from_zone_b_verdict_fixture(case)
    verdict_rows = case.b.query_events(table="verdicts", filters={"cohort_id": COHORT_ID})
    assert CANARY_TOKEN in json.dumps(verdict_rows)
    assert release["decision"] == "ADVANCE"
    assert CANARY_TOKEN not in json.dumps(release)
    assert CANARY_TOKEN not in json.dumps(handoff)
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
    report_path = build_zone_a_candidate_report(case, bundle, handoff)
    combined, hits, pack, prompt, _, report_text = _zone_a_consumers(
        case, release, handoff, report_path=report_path
    )
    assert CANARY_TOKEN not in combined
    assert hits
    assert pack.items
    assert "ADVANCE" in prompt.text()
    assert report_text.splitlines()[1] in prompt.text()


@pytest.mark.docker
def test_zone_b_ranking_canary_is_excluded_from_cross_research_prompt(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    case = make_case(tmp_path_factory.mktemp("o2case"))
    case.b.append_event(
        LedgerEvent(
            event_id="zone-b-ranking-canary",
            event_type="ZONE_B_RANKING_CANARY",
            actor="zone_b.test",
            timestamp=EVALUATED,
            node_id=CARD_ID,
            campaign_id="crypto_c1",
            silo=case.card.silo,
            spec_hash="ranking-canary",
            visibility="LOCAL",
            policy_version="test/1",
            idempotency_key="zone-b-ranking-canary",
            payload={"leaderboard": CANARY_TOKEN},
        )
    )
    bundle = approve_case(case)
    result, release, handoff = run_zone_b_release(case)
    assert result["execution_status"] == "VALID"
    ranking_event = case.b.query_events(filters={"event_type": "ZONE_B_RANKING_CANARY"})[0]
    ranking_data = json.loads(ranking_event["payload_json"])
    ranking_item = ContextItem(
        item_id="zone-b-ranking-import",
        source_kind="OBSERVATION",
        zone=ZoneId.ZONE_A,
        provenance_tags=("ranking:unrelated-peer",),
        content=ranking_data,
    )
    report_path = build_zone_a_candidate_report(case, bundle, handoff)
    combined, hits, pack, prompt, _, report_text = _zone_a_consumers(
        case,
        release,
        handoff,
        report_path=report_path,
        extra_items=[ranking_item],
        context_mode="CROSS_RESEARCH",
    )
    assert "zone-b-ranking-import" in pack.excluded_item_ids
    assert CANARY_TOKEN not in combined
    assert CANARY_TOKEN not in prompt.text()
    assert "ADVANCE" in prompt.text()
    assert report_text.splitlines()[1] in prompt.text()
    assert hits


@pytest.mark.docker
def test_peer_import_canary_is_excluded_by_inherited_performance_flag(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    case = make_case(tmp_path_factory.mktemp("o2case"))
    paths = case.zones[ZoneId.ZONE_B]
    assert paths.sealed_vault is not None
    peer_path = paths.sealed_vault / "peer-import.json"
    peer_path.write_text(json.dumps({"summary": CANARY_TOKEN}), encoding="utf-8")
    peer_result = json.loads(peer_path.read_text(encoding="utf-8"))
    exposure_id = ExposureGraph(case.b).record_manifest_exposure(
        actor_node="peer-import-canary",
        zone=ZoneId.ZONE_B,
        dataset_version="peer-export-v1",
        instrument_set_hash=hashlib.sha256(b"BTCUSDT").hexdigest(),
        month_bucket="2035-02",
        source_kind="PEER_IMPORT",
        artifact_refs=[CANARY_TOKEN],
        parent_exposure_ids=[],
    )
    assert CANARY_TOKEN in json.dumps(case.b.query_events(table="exposures"))
    bundle = approve_case(case)
    result, release, handoff = run_zone_b_release(case)
    assert result["execution_status"] == "VALID"
    peer_item = ContextItem(
        item_id="peer-import-derived-observation",
        source_kind="OBSERVATION",
        zone=ZoneId.ZONE_A,
        provenance_tags=(f"exposure:{exposure_id}",),
        content={"summary": peer_result["summary"]},
        derived_from_peer_perf=True,
    )
    report_path = build_zone_a_candidate_report(case, bundle, handoff)
    combined, hits, pack, prompt, _, report_text = _zone_a_consumers(
        case,
        release,
        handoff,
        report_path=report_path,
        extra_items=[peer_item],
        context_mode="FRESH",
    )
    assert "peer-import-derived-observation" in pack.excluded_item_ids
    assert CANARY_TOKEN not in combined
    assert CANARY_TOKEN not in prompt.text()
    assert "ADVANCE" in prompt.text()
    assert report_text.splitlines()[1] in prompt.text()
    assert hits


@pytest.mark.docker
def test_zone_b_prompt_trace_canary_is_absent_from_model_gateway_transcript(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    case = make_case(tmp_path_factory.mktemp("o2case"))
    case.b.append_event(
        LedgerEvent(
            event_id="zone-b-prompt-trace-canary",
            event_type="ZONE_B_PROMPT_TRACE_CANARY",
            actor="zone_b.test",
            timestamp=EVALUATED,
            node_id=CARD_ID,
            campaign_id="crypto_c1",
            silo=case.card.silo,
            spec_hash="prompt-trace-canary",
            visibility="LOCAL",
            policy_version="test/1",
            idempotency_key="zone-b-prompt-trace-canary",
            payload={"prompt_trace": CANARY_TOKEN},
        )
    )
    bundle = approve_case(case)
    result, release, handoff = run_zone_b_release(case)
    assert result["execution_status"] == "VALID"
    trace_item = ContextItem(
        item_id="zone-b-prompt-trace",
        source_kind="OBSERVATION",
        zone=ZoneId.ZONE_B,
        provenance_tags=("prompt-trace:zone-b",),
        content={"text": CANARY_TOKEN},
    )
    report_path = build_zone_a_candidate_report(case, bundle, handoff)
    combined, hits, pack, prompt, job, report_text = _zone_a_consumers(
        case, release, handoff, report_path=report_path, extra_items=[trace_item]
    )
    assert "zone-b-prompt-trace" in pack.excluded_item_ids
    assert CANARY_TOKEN not in combined
    assert CANARY_TOKEN not in prompt.text()
    transcript = _record_prompt_trace(case, job, prompt.text())
    assert CANARY_TOKEN not in transcript
    assert "ADVANCE" in transcript
    assert report_text.splitlines()[1] in transcript
    assert hits


@pytest.mark.docker
def test_zone_b_strategy_error_is_redacted_before_release(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    source = (
        "import polars as pl\ndef compute_forecast(bars):\n"
        "    if 'canary_trace' in bars.columns:\n"
        "        raise ValueError(str(bars['canary_trace'][5]))\n"
        "    raise ValueError(str(bars['close'][0]))\n"
    )
    case = make_case(tmp_path_factory.mktemp("o2case"), strategy_text=source)
    approve_case(case)
    result, release, handoff = run_zone_b_release(case)
    assert result["execution_status"] == "INVALID"
    assert result["error"] == REDACTED_STRATEGY_ERROR
    assert CANARY_TOKEN not in json.dumps(result)
    assert CANARY_TOKEN not in json.dumps(release)
    assert CANARY_TOKEN not in json.dumps(handoff)
    combined, hits, _, prompt, _, _ = _zone_a_consumers(case, release, handoff)
    assert CANARY_TOKEN not in combined
    assert CANARY_TOKEN not in prompt.text()
    assert hits


def test_canary_in_retrospective_input_blocked(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    case = make_case(tmp_path_factory.mktemp("o2case"))
    case.b.append_event(
        LedgerEvent(
            event_id="canary-retrospective-input",
            event_type="ZONE_B_RETROSPECTIVE_CANARY",
            actor="zone_b.test",
            timestamp=EVALUATED,
            node_id=CARD_ID,
            campaign_id="crypto_c1",
            silo=case.card.silo,
            spec_hash="canary-retro",
            visibility="LOCAL",
            policy_version="test/1",
            idempotency_key="canary-retrospective-input",
            payload={"raw_input": CANARY_TOKEN},
        )
    )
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
    assert CANARY_TOKEN in json.dumps(
        case.b.query_events(filters={"event_type": "ZONE_B_RETROSPECTIVE_CANARY"})
    )


@pytest.mark.docker
def test_canary_in_docker_oos_container_cannot_exfiltrate_over_network(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    info = subprocess.run(["docker", "info"], capture_output=True, check=False, text=True)
    assert info.returncode == 0, "Docker daemon required for T2_04 network isolation"
    source = (
        "import socket\nimport polars as pl\ndef compute_forecast(bars):\n"
        "    connection = socket.create_connection(('1.1.1.1', 443), timeout=2)\n"
        "    connection.close()\n"
        "    return bars.select('ts', pl.lit(0.5).alias('target_position'))\n"
    )
    case = make_case(tmp_path_factory.mktemp("o2case"), strategy_text=source)
    approve_case(case)
    result, release, handoff = run_zone_b_release(case)
    assert result["isolation"] == "DOCKER_TIER_A"
    assert result["execution_status"] == "INVALID"
    assert result["error"] == REDACTED_STRATEGY_ERROR
    assert CANARY_TOKEN not in json.dumps(result)
    assert CANARY_TOKEN not in json.dumps(release)
    assert CANARY_TOKEN not in json.dumps(handoff)
    remaining = subprocess.run(
        ["docker", "ps", "-a", "--filter", "name=quant-os", "-q"],
        capture_output=True,
        check=True,
        text=True,
    )
    assert not remaining.stdout.strip()
