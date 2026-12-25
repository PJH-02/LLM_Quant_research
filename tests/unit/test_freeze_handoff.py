"""Trust-anchor and handoff protocol verification with ephemeral signing keys."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from typing import Any, Literal

import polars as pl
import pytest
import yaml
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from core.contracts import EvidenceClass, OwnLifecycleState, ZoneId, canonical_json_hash
from core.exceptions import ZoneAccessDeniedError
from core.schemas import LedgerEvent
from core.zones import assert_zone_boundary
from evaluation.candidate_report import SchemaValidationError
from evaluation.exposure import ExposureGraph
from evaluation.freeze import ledger_payload
from evaluation.freeze_trust import GUARD_CODES as TRUST_CODES
from evaluation.freeze_trust import (
    HANDOFF_PURPOSE,
    HANDOFF_RECIPIENT,
    HANDOFF_SCHEMA,
    HandoffInvalidError,
    TrustAnchorError,
    handoff_key_id,
    load_trust_anchors,
    public_key_b64,
    sign_freeze_authorization,
    sign_handoff,
    utc_time,
    verify_freeze_handoff,
)
from evaluation.sandbox.docker_runner import DockerTierARunner
from evaluation.zone_b.freeze_handoff import (
    HANDOFF_EVENT_TYPE,
    HandoffRefusedError,
    issue_freeze_handoff,
    provision_handoff_key,
)
from evaluation.zone_b.release_filter import RELEASE_EVENT_TYPE, ReleaseFilter
from evaluation.zone_b.trusted_judge import (
    CLAIM_EVENT_TYPE,
    COHORT_EVENT_TYPE,
    ZoneBTrustedJudge,
    completion_event,
)
from evaluation.zone_b.trusted_runner import (
    RestrictedSubprocessRunner,
    ZoneBTrustedRunner,
    register_frozen_cohort,
)
from registry.ledger import AppendOnlyLedger
from tests.unit.test_freeze_and_report import (
    CARD_ID,
    EVALUATED,
    ISSUED,
    POLICY,
    REGISTERED,
    START,
    Case,
    make_case,
)

APPROVER = "human:researcher"


def anchor_data(key: Ed25519PrivateKey, human: Ed25519PrivateKey) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "zone_b_handoff_keys": [
            {
                "key_id": handoff_key_id(key.public_key()),
                "public_key_b64": public_key_b64(key.public_key()),
            }
        ],
        "human_approvers": [
            {
                "approver_id": APPROVER,
                "display_name": "연구자",
                "public_key_b64": public_key_b64(human.public_key()),
            }
        ],
    }


def write_anchors(path: Path, data: dict[str, Any]) -> Path:
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return path


def handoff_payload(projection: dict[str, Any] | None = None) -> dict[str, Any]:
    projection = {} if projection is None else projection
    return {
        "schema": HANDOFF_SCHEMA,
        "recipient": HANDOFF_RECIPIENT,
        "purpose": HANDOFF_PURPOSE,
        "issued_at_utc": "2025-03-02T00:00:00Z",
        "bundle_digest": "1" * 64,
        "authorization_digest": "2" * 64,
        "card_id": "card-own",
        "card_version": 1,
        "card_identity_digest": "3" * 64,
        "cohort_id": "cohort-own",
        "cohort_policy_sha256": "4" * 64,
        "release_policy_sha256": "5" * 64,
        "chronology": {
            "frozen_at_utc": "2024-12-29T00:00:00Z",
            "registered_at_utc": "2024-12-30T00:00:00Z",
            "evaluated_at_utc": "2025-03-01T00:00:00Z",
            "window_start_utc": "2025-01-01T00:00:00Z",
            "window_end_utc": "2025-02-01T00:00:00Z",
        },
        "stage": 4,
        "execution_status": "VALID",
        "evidence_status": "SUPPORTED_IN_SCOPE",
        "decision": "ADVANCE",
        "reason_codes": [],
        "evidence_class": "HISTORICAL_PASS",
        "effective_disposition": "LIVE_PILOT_READY",
        "released_projection": projection,
        "released_sha256": canonical_json_hash(projection),
        "zone_b_commitment": "6" * 64,
    }


@pytest.fixture
def keys() -> tuple[Ed25519PrivateKey, Ed25519PrivateKey]:
    return Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()


def test_anchor_unknown_key_rejected(
    tmp_path: Path, keys: tuple[Ed25519PrivateKey, Ed25519PrivateKey]
) -> None:
    data = anchor_data(*keys)
    data["outside_schema"] = True
    path = write_anchors(tmp_path / "anchors.yaml", data)
    before = path.read_bytes()
    with pytest.raises(TrustAnchorError) as exc:
        load_trust_anchors(path)
    assert exc.value.code == "T_ANCHOR_SCHEMA"
    assert list(tmp_path.iterdir()) == [path]
    assert path.read_bytes() == before


def test_anchor_reused_public_key_rejected(
    tmp_path: Path, keys: tuple[Ed25519PrivateKey, Ed25519PrivateKey]
) -> None:
    data = anchor_data(*keys)
    data["human_approvers"][0]["public_key_b64"] = data["zone_b_handoff_keys"][0]["public_key_b64"]
    path = write_anchors(tmp_path / "anchors.yaml", data)
    before = path.read_bytes()
    with pytest.raises(TrustAnchorError) as exc:
        load_trust_anchors(path)
    assert exc.value.code == "T_ANCHOR_DUPLICATE"
    assert list(tmp_path.iterdir()) == [path]
    assert path.read_bytes() == before


def test_anchor_reserved_actor_token_rejected(
    tmp_path: Path, keys: tuple[Ed25519PrivateKey, Ed25519PrivateKey]
) -> None:
    data = anchor_data(*keys)
    data["human_approvers"][0]["display_name"] = "Claude Reviewer"
    path = write_anchors(tmp_path / "anchors.yaml", data)
    before = path.read_bytes()
    with pytest.raises(TrustAnchorError) as exc:
        load_trust_anchors(path)
    assert exc.value.code == "T_ANCHOR_RESERVED_NAME"
    assert list(tmp_path.iterdir()) == [path]
    assert path.read_bytes() == before


def test_anchor_key_id_mismatch_rejected(
    tmp_path: Path, keys: tuple[Ed25519PrivateKey, Ed25519PrivateKey]
) -> None:
    data = anchor_data(*keys)
    data["zone_b_handoff_keys"][0]["key_id"] = "zbh-0000000000000000"
    path = write_anchors(tmp_path / "anchors.yaml", data)
    before = path.read_bytes()
    with pytest.raises(TrustAnchorError) as exc:
        load_trust_anchors(path)
    assert exc.value.code == "T_ANCHOR_KEY_ID"
    assert list(tmp_path.iterdir()) == [path]
    assert path.read_bytes() == before


def test_handoff_extra_payload_key_rejected(
    tmp_path: Path, keys: tuple[Ed25519PrivateKey, Ed25519PrivateKey]
) -> None:
    key, human = keys
    path = write_anchors(tmp_path / "anchors.yaml", anchor_data(key, human))
    anchors = load_trust_anchors(path)
    payload = handoff_payload()
    payload["raw_bars"] = ["CANARY"]
    envelope = sign_handoff(payload, key)
    before = path.read_bytes()
    with pytest.raises(HandoffInvalidError) as exc:
        verify_freeze_handoff(envelope, anchors=anchors)
    assert exc.value.code == "A_HANDOFF_SCHEMA"
    assert list(tmp_path.iterdir()) == [path]
    assert path.read_bytes() == before


@pytest.mark.parametrize("empty_envelope", [False, True])
def test_handoff_unsigned_empty_projection_rejected(
    tmp_path: Path, empty_envelope: bool, keys: tuple[Ed25519PrivateKey, Ed25519PrivateKey]
) -> None:
    key, human = keys
    path = write_anchors(tmp_path / "anchors.yaml", anchor_data(key, human))
    anchors = load_trust_anchors(path)
    payload = handoff_payload()

    envelope = (
        {}
        if empty_envelope
        else {"payload": payload, "key_id": handoff_key_id(key.public_key()), "signature_b64": ""}
    )
    before = path.read_bytes()
    with pytest.raises(HandoffInvalidError) as exc:
        verify_freeze_handoff(envelope, anchors=anchors)
    assert exc.value.code == "A_HANDOFF_SIGNATURE"
    assert list(tmp_path.iterdir()) == [path]
    assert path.read_bytes() == before


def test_handoff_signed_by_human_key_rejected(
    tmp_path: Path, keys: tuple[Ed25519PrivateKey, Ed25519PrivateKey]
) -> None:
    key, human = keys
    path = write_anchors(tmp_path / "anchors.yaml", anchor_data(key, human))
    anchors = load_trust_anchors(path)
    payload = handoff_payload()

    envelope = sign_handoff(payload, human)
    before = path.read_bytes()
    with pytest.raises(HandoffInvalidError) as exc:
        verify_freeze_handoff(envelope, anchors=anchors)
    assert exc.value.code == "A_HANDOFF_SIGNATURE"
    assert list(tmp_path.iterdir()) == [path]
    assert path.read_bytes() == before


def test_handoff_wrong_purpose_rejected(
    tmp_path: Path, keys: tuple[Ed25519PrivateKey, Ed25519PrivateKey]
) -> None:
    key, human = keys
    path = write_anchors(tmp_path / "anchors.yaml", anchor_data(key, human))
    anchors = load_trust_anchors(path)
    payload = handoff_payload()
    payload["purpose"] = "other-purpose"
    envelope = sign_handoff(payload, key)
    before = path.read_bytes()
    with pytest.raises(HandoffInvalidError) as exc:
        verify_freeze_handoff(envelope, anchors=anchors)
    assert exc.value.code == "A_HANDOFF_RECIPIENT"
    assert list(tmp_path.iterdir()) == [path]
    assert path.read_bytes() == before


def test_handoff_projection_digest_mismatch_rejected(
    tmp_path: Path, keys: tuple[Ed25519PrivateKey, Ed25519PrivateKey]
) -> None:
    key, human = keys
    path = write_anchors(tmp_path / "anchors.yaml", anchor_data(key, human))
    anchors = load_trust_anchors(path)
    payload = handoff_payload()
    payload["released_sha256"] = "0" * 64
    envelope = sign_handoff(payload, key)
    before = path.read_bytes()
    with pytest.raises(HandoffInvalidError) as exc:
        verify_freeze_handoff(envelope, anchors=anchors)
    assert exc.value.code == "A_HANDOFF_PROJECTION"
    assert list(tmp_path.iterdir()) == [path]
    assert path.read_bytes() == before


def test_handoff_nested_decision_rejected(
    tmp_path: Path, keys: tuple[Ed25519PrivateKey, Ed25519PrivateKey]
) -> None:
    key, human = keys
    path = write_anchors(tmp_path / "anchors.yaml", anchor_data(key, human))
    anchors = load_trust_anchors(path)
    payload = handoff_payload()
    payload["decision"] = {"raw_bars": ["CANARY"]}
    envelope = sign_handoff(payload, key)
    before = path.read_bytes()
    with pytest.raises(HandoffInvalidError) as exc:
        verify_freeze_handoff(envelope, anchors=anchors)
    assert exc.value.code == "A_HANDOFF_DOMAIN"
    assert list(tmp_path.iterdir()) == [path]
    assert path.read_bytes() == before


def test_handoff_disposition_contradicts_verdict_rejected(
    tmp_path: Path, keys: tuple[Ed25519PrivateKey, Ed25519PrivateKey]
) -> None:
    key, human = keys
    path = write_anchors(tmp_path / "anchors.yaml", anchor_data(key, human))
    anchors = load_trust_anchors(path)
    payload = handoff_payload()
    payload["effective_disposition"] = "REJECTED"
    envelope = sign_handoff(payload, key)
    before = path.read_bytes()
    with pytest.raises(HandoffInvalidError) as exc:
        verify_freeze_handoff(envelope, anchors=anchors)
    assert exc.value.code == "A_HANDOFF_DISPOSITION"
    assert list(tmp_path.iterdir()) == [path]
    assert path.read_bytes() == before


def evaluate(
    case: Case,
    *,
    docker: DockerTierARunner | RestrictedSubprocessRunner | None = None,
    approved_by: str = APPROVER,
    judge: bool = True,
) -> dict[str, Any]:
    paths = case.layout[ZoneId.ZONE_B]
    assert paths.sealed_vault is not None
    code_hash = hashlib.sha256(case.strategy.read_bytes()).hexdigest()
    register_frozen_cohort(
        case.b,
        case.cohort,
        approved_by=approved_by,
        code_sha256={CARD_ID: code_hash},
        release_policy_path=case.release_policy,
        clock=lambda: utc_time(REGISTERED),
    )
    runner = ZoneBTrustedRunner(
        paths,
        paths.sealed_vault,
        docker or RestrictedSubprocessRunner(),
        case.b,
        zone_map=case.layout,
        clock=lambda: utc_time(EVALUATED),
        leakage_cuts=3 if docker else 1,
    )
    dates = [utc_time(START) + timedelta(days=index) for index in range(31)]
    prices = [100.0 * 1.007**index * (1.0 + 0.007 * (index % 3)) for index in range(31)]
    bars = pl.DataFrame({"ts": dates, "symbol": ["BTCUSDT"] * len(dates), "close": prices})
    result = runner.run_isolated_strategy(
        strategy_file=case.strategy,
        expected_sha256=code_hash,
        cohort_contract=case.cohort,
        oos_bars_loader=lambda: bars,
        candidate_id=CARD_ID,
    )
    if judge:
        ZoneBTrustedJudge(clock=lambda: utc_time(EVALUATED)).evaluate_cohort(
            cohort=case.cohort,
            sim_results={CARD_ID: result},
            zone_b_ledger=case.b,
            exposure_ledger=case.a,
        )
    return result


def issue(case: Case, *, record: dict[str, Any] | None = None, at: str = ISSUED) -> dict[str, Any]:
    return issue_freeze_handoff(
        zone_b_ledger=case.b,
        zone_b_paths=case.layout[ZoneId.ZONE_B],
        zone_map=case.layout,
        release_policy_path=case.release_policy,
        trust_anchors_path=case.anchors,
        frozen_record=case.record() if record is None else record,
        cohort=case.cohort,
        candidate_id=CARD_ID,
        clock=lambda: utc_time(at),
    )


@pytest.fixture
def producer_case(tmp_path: Path) -> Case:
    return make_case(tmp_path, producer_key=True)


def test_producer_rejects_bundle_not_matching_authorization(producer_case: Case) -> None:
    case = producer_case
    case.approve()
    evaluate(case)
    changed = case.record()
    changed["bundle"]["thresholds"]["min_net_calmar"] = 123
    before = case.state()
    with pytest.raises(HandoffRefusedError) as exc:
        issue(case, record=changed)
    assert exc.value.code == "H_AUTH"
    assert case.state() == before


def test_producer_rejects_registration_approver_mismatch(producer_case: Case) -> None:
    case = producer_case
    case.approve()
    evaluate(case, approved_by="human:other")
    before = case.state()
    with pytest.raises(HandoffRefusedError) as exc:
        issue(case)
    assert exc.value.code == "H_REG"
    assert case.state() == before


def test_producer_rejects_registration_before_signature(producer_case: Case) -> None:
    case = producer_case
    case.approve()
    evaluate(case)
    record = case.record()
    request = record["authorization"]["payload"]
    request["signed_at_utc"] = EVALUATED
    record["authorization"] = sign_freeze_authorization(request, case.human, APPROVER).envelope()
    before = case.state()
    with pytest.raises(HandoffRefusedError) as exc:
        issue(case, record=record)
    assert exc.value.code == "H_CHRONO"
    assert case.state() == before


def test_producer_rejects_missing_stage4_verdict(
    producer_case: Case,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = producer_case
    case.approve()
    result = evaluate(case, judge=False)
    original = AppendOnlyLedger.insert_record

    def interrupt(
        ledger: AppendOnlyLedger,
        table: str,
        record: dict[str, Any],
        *,
        idempotency_key: str | None = None,
    ) -> int:
        if table == "verdicts":
            raise OSError("verdict not committed")
        return original(ledger, table, record, idempotency_key=idempotency_key)

    with monkeypatch.context() as patch:
        patch.setattr(AppendOnlyLedger, "insert_record", interrupt)
        with pytest.raises(OSError, match="verdict not committed"):
            ZoneBTrustedJudge(clock=lambda: utc_time(EVALUATED)).evaluate_cohort(
                cohort=case.cohort,
                sim_results={CARD_ID: result},
                zone_b_ledger=case.b,
            )
    before = case.state()
    with pytest.raises(HandoffRefusedError) as exc:
        issue(case)
    assert exc.value.code == "H_VERDICT"
    assert case.state() == before


@pytest.mark.parametrize("scope_version", ["missing", None, 2])
def test_producer_rejects_unbound_stage4_card_version(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scope_version: int | None | Literal["missing"],
) -> None:
    case = make_case(tmp_path, producer_key=True, scope_version=scope_version)
    # A freeze recorded before F_COHORT_CARD existed.
    monkeypatch.setattr("evaluation.freeze.require_oos_cohort", lambda *_: None)
    case.approve()
    evaluate(case)
    before = case.state()
    with pytest.raises(HandoffRefusedError) as exc:
        issue(case)
    assert exc.value.code == "H_VERDICT"
    assert case.state() == before


def test_producer_propagates_release_refusal_without_handoff_event(producer_case: Case) -> None:
    case = producer_case
    case.approve()
    evaluate(case)
    before_a, before_b, files = case.state()
    with pytest.raises(HandoffRefusedError) as exc:
        issue(case, at=EVALUATED)
    assert exc.value.code == "H_RELEASE"
    after_a, after_b, after_files = case.state()
    assert after_a == before_a
    assert after_files == files
    assert [row["event_type"] for row in after_b[len(before_b) :]] == ["ZONE_B_RELEASE_BLOCKED"]


def test_producer_second_issue_other_bundle_rejected(producer_case: Case) -> None:
    case = producer_case
    case.approve()
    evaluate(case)
    issue(case)
    changed = case.record()
    changed["bundle"]["thresholds"]["min_net_calmar"] = 123
    before = case.state()
    with pytest.raises(HandoffRefusedError) as exc:
        issue(case, record=changed)
    assert exc.value.code == "H_CONFLICT"
    assert case.state() == before


def test_producer_refuses_unprovisioned_key(tmp_path: Path) -> None:
    case = make_case(tmp_path)
    case.approve()
    before = case.state()
    with pytest.raises(HandoffRefusedError) as exc:
        issue(case)
    assert exc.value.code == "H_KEY"
    assert case.state() == before


def test_provisioned_key_is_private_and_never_overwritten(producer_case: Case) -> None:
    case = producer_case
    paths = case.layout[ZoneId.ZONE_B]
    assert paths.secrets_dir is not None
    key = paths.secrets_dir / "freeze_handoff_ed25519.pem"
    assert_zone_boundary(ZoneId.ZONE_B, key, case.layout)
    with pytest.raises(ZoneAccessDeniedError):
        assert_zone_boundary(ZoneId.ZONE_A, key, case.layout)
    digest = hashlib.sha256(key.read_bytes()).digest()
    with pytest.raises(HandoffRefusedError) as exc:
        provision_handoff_key(paths)
    assert exc.value.code == "H_KEY"
    assert hashlib.sha256(key.read_bytes()).digest() == digest


def test_release_commit_recovers_after_handoff_append_failure(
    producer_case: Case,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = producer_case
    case.approve()
    evaluate(case)
    original = AppendOnlyLedger.append_event

    def interrupt(ledger: AppendOnlyLedger, event: LedgerEvent) -> str:
        if event.event_type == HANDOFF_EVENT_TYPE:
            raise OSError("handoff append interrupted")
        return original(ledger, event)

    with monkeypatch.context() as patch:
        patch.setattr(AppendOnlyLedger, "append_event", interrupt)
        with pytest.raises(OSError, match="handoff append interrupted"):
            issue(case)
    releases = case.b.query_events(filters={"event_type": RELEASE_EVENT_TYPE})
    assert len(releases) == 1
    assert not case.b.query_events(filters={"event_type": HANDOFF_EVENT_TYPE})
    first = issue(case)
    assert issue(case) == first
    assert case.b.query_events(filters={"event_type": RELEASE_EVENT_TYPE}) == releases
    assert len(case.b.query_events(filters={"event_type": HANDOFF_EVENT_TYPE})) == 1


def test_restricted_runner_judge_filter_handoff_can_never_report(producer_case: Case) -> None:
    case = producer_case
    bundle = case.approve()
    result = evaluate(case)
    assert result["execution_status"] == "VALID"
    handoff = issue(case)
    payload = handoff["payload"]
    assert payload["execution_status"] == "INVALID"
    assert payload["evidence_class"] == "NOT_EVALUATED"
    assert "NON_ISOLATED_EXECUTION" in payload["reason_codes"]
    assert case.finalize(bundle, handoff) is OwnLifecycleState.INVALID
    with pytest.raises(SchemaValidationError) as exc:
        case.report(bundle)
    assert exc.value.code == "R_OUTCOME_NOT_READY"
    assert not (case.root / "report.md").exists()
    assert not case.a.query_events(filters={"event_type": "REPORTED"})
    assert "zbverdict_" not in str(handoff)
    assert "zbrun_" not in str(handoff)


@pytest.mark.docker
def test_docker_runner_to_candidate_report(tmp_path: Path) -> None:
    case = make_case(tmp_path, exposed=False, producer_key=True)
    bundle = case.approve()
    case.manager.assert_candidate_in_locked_cohort(
        case.cohort.cohort_id, CARD_ID, canonical_json_hash(case.cohort)
    )
    classification = case.manager.classify_evidence_class(
        cohort=case.cohort,
        exposure_graph=ExposureGraph(case.a),
        frozen_at_utc=case.cohort.frozen_at,
        data_min_event_utc=START,
        prospective_captured_utc=EVALUATED,
    )
    assert classification is EvidenceClass.INDEPENDENT_OOS
    result = evaluate(case, docker=DockerTierARunner(zone_map=case.layout))
    assert result["execution_status"] == "VALID"
    handoff = issue(case)
    assert handoff["payload"]["evidence_class"] == "INDEPENDENT_OOS"
    assert case.finalize(bundle, handoff) is OwnLifecycleState.LIVE_PILOT_READY
    report = case.report(bundle).read_text(encoding="utf-8")
    assert report.startswith("# Candidate Report\nEvidence class: INDEPENDENT_OOS\n")
    assert "HISTORICAL_PASS" not in report


GUARD_TESTS: dict[str, str] = {
    "A_HANDOFF_DISPOSITION": "test_handoff_disposition_contradicts_verdict_rejected",
    "A_HANDOFF_DOMAIN": "test_handoff_nested_decision_rejected",
    "A_HANDOFF_PROJECTION": "test_handoff_projection_digest_mismatch_rejected",
    "A_HANDOFF_RECIPIENT": "test_handoff_wrong_purpose_rejected",
    "A_HANDOFF_SCHEMA": "test_handoff_extra_payload_key_rejected",
    "A_HANDOFF_SIGNATURE": "test_handoff_unsigned_empty_projection_rejected",
    "F_ALREADY_FROZEN": "test_freeze_second_approval_rejected",
    "F_ANCHOR_PATH": "test_later_steps_refuse_another_trust_anchors_file",
    "F_ANCHOR_UNPINNED": "test_report_refuses_a_freeze_without_pinned_trust_anchors",
    "F_AUTH_APPROVER": "test_freeze_rejects_unregistered_approver_id",
    "F_AUTH_BINDING": "test_freeze_rejects_authorization_for_other_snapshot",
    "F_AUTH_SIGNATURE": "test_freeze_rejects_unregistered_key_signature",
    "F_CHRONO": "test_freeze_rejects_signature_after_cohort_frozen_at",
    "F_CHRONO_OUTCOME": "test_evaluation_before_freeze_rejected",
    "F_CHRONO_PROSPECTIVE": "test_prospective_cohort_freeze_at_window_start_rejected",
    "F_CLASS_CONTRADICTION": "test_historical_cohort_with_independent_handoff_rejected",
    "F_CLI_KEY_ENCRYPTION": "test_sign_cli_rejects_unencrypted_key",
    "F_CLI_KEY_PATH": "test_sign_cli_rejects_key_inside_repository",
    "F_CLI_TTY": "test_sign_cli_rejects_noninteractive_input",
    "F_COHORT_CARD": "test_freeze_rejects_cohort_of_another_card_version",
    "F_COST_CAPABILITY": "test_cost_maker_without_capability_rejected",
    "F_COST_MISSING": "test_cost_missing_primary_fee_rejected",
    "F_COST_PRIMARY": "test_cost_primary_scenario_swapped_rejected",
    "F_COST_TERM_UNRECOGNIZED": "test_cost_zero_fee_order_type_rejected",
    "F_COST_ZERO_PRIMARY": "test_cost_zero_fee_as_primary_rejected",
    "F_FROZEN_NOT_UNIQUE": "test_consumption_rejects_duplicate_frozen_records",
    "F_IS_DRIFT": "test_sole_frozen_record_copied_from_other_ledger_rejected",
    "F_IS_METRICS": "test_freeze_rejects_missing_is_metrics",
    "F_IS_RUN": "test_freeze_rejects_run_not_bound_to_code",
    "F_IS_STAGE": "test_freeze_rejects_stage2_run_with_stage3_verdict",
    "F_IS_VERDICT": "test_freeze_rejects_failing_is_verdict",
    "F_NOT_UTC": "test_freeze_rejects_a_time_that_registration_would_refuse",
    "F_OUTCOME_CONFLICT": "test_second_outcome_with_other_handoff_rejected",
    "F_PENDING": "test_freeze_requires_single_pending_record",
    "F_TRIALS_MISSING": "test_freeze_rejects_missing_trials",
    "F_TRIALS_UNATTRIBUTABLE": "test_freeze_rejects_unattributable_trial_row",
    "F_WINDOW_NOT_OOS": "test_freeze_rejects_window_before_the_oos_start",
    "F_ZONE": "test_wrong_ledger_role_refused",
    "H_AUTH": "test_producer_rejects_bundle_not_matching_authorization",
    "H_CHRONO": "test_producer_rejects_registration_before_signature",
    "H_CONFLICT": "test_producer_second_issue_other_bundle_rejected",
    "H_KEY": "test_producer_refuses_unprovisioned_key",
    "H_REG": "test_producer_rejects_registration_approver_mismatch",
    "H_RELEASE": "test_producer_propagates_release_refusal_without_handoff_event",
    "H_VERDICT": "test_producer_rejects_missing_stage4_verdict",
    "R_CARD_IDENTITY": "test_report_rejects_card_version_change",
    "R_CLOCK": "test_report_refuses_a_clock_before_the_outcome",
    "R_NEXT_RESEARCH": "test_resume_refuses_a_forged_next_research_event",
    "R_ATTEMPTS_MOVED": "test_report_is_not_recorded_with_counts_that_moved_meanwhile",
    "R_RUN_KEY": "test_report_refuses_a_run_without_idempotency_proof",
    "R_OUTCOME": "test_report_rejects_forged_ready_event_with_authentic_release",
    "R_OUTCOME_COUNT": "test_report_refuses_two_outcomes_even_if_first_is_authentic",
    "R_OUTCOME_NOT_READY": "test_report_rejects_actual_rejected_outcome",
    "R_PATH_EXISTS": "test_report_refuses_to_clobber_existing_path",
    "R_PATH_SUFFIX": "test_report_refuses_a_path_that_is_not_markdown",
    "R_PUBLISHED_CONTENT": "test_resume_refuses_a_fabricated_report_behind_a_perfect_event",
    "R_REPORTED_EVENT": "test_resume_refuses_a_forged_reported_event",
    "R_PUBLISHED_TAMPERED": "test_report_resume_detects_tampered_published_file",
    "R_RENDER": "test_report_rejects_duplicate_heading_render",
    "R_SCHEMA": "test_report_rejects_extra_input_field",
    "R_TEMPLATE": "test_report_rejects_modified_template",
    "T_ANCHOR_DUPLICATE": "test_anchor_reused_public_key_rejected",
    "T_ANCHOR_KEY_ID": "test_anchor_key_id_mismatch_rejected",
    "T_ANCHOR_RESERVED_NAME": "test_anchor_reserved_actor_token_rejected",
    "T_ANCHOR_SCHEMA": "test_anchor_unknown_key_rejected",
}


REVIEW_GUARD_TESTS: dict[str, tuple[str, str]] = {
    "freeze_trust.py:280": ("T_ANCHOR_SCHEMA", "test_anchor_size_limit_rejects_valid_yaml_prefix"),
    "freeze_trust.py:297": (
        "T_ANCHOR_SCHEMA",
        "test_anchor_refuses_row_with_extra_key_or_wrong_value_type",
    ),
    "candidate_report.py:326": ("R_SCHEMA", "test_report_refuses_beta_for_factor_absent_from_card"),
    "candidate_report.py:339": ("R_SCHEMA", "test_report_refuses_invalid_recorded_metrics"),
    "candidate_report.py:342": ("R_SCHEMA", "test_report_refuses_invalid_recorded_metrics"),
    "candidate_report.py:347": ("R_SCHEMA", "test_report_refuses_invalid_recorded_metrics"),
    "candidate_report.py:513": (
        "R_OUTCOME_COUNT",
        "test_report_refuses_two_outcomes_even_if_first_is_authentic",
    ),
    "freeze_handoff.py:230": (
        "H_RELEASE",
        "test_recovery_rejects_valid_but_changed_release_policy",
    ),
    "freeze_handoff.py:246": ("H_RELEASE", "test_recovery_rejects_duplicate_matching_releases"),
    "freeze_handoff.py:249": ("H_RELEASE", "test_recovery_rejects_corrupted_recorded_release"),
    "freeze_handoff.py:302": (
        "H_KEY",
        "test_producer_requires_preexisting_lock_even_with_valid_key",
    ),
    "freeze_handoff.py:375": ("H_CHRONO", "test_producer_refuses_claim_bound_to_another_contract"),
    "freeze_handoff.py:398": (
        "H_VERDICT",
        "test_producer_refuses_completion_bound_to_another_claim",
    ),
    "freeze.py:732": (
        "F_IS_DRIFT",
        "test_each_signed_is_identity_field_is_checked_against_the_ledger",
    ),
    "freeze_handoff.py:156": (
        "H_AUTH",
        "test_producer_refuses_forged_human_signature_on_valid_record",
    ),
    "freeze_trust.py:447": (
        "A_HANDOFF_DOMAIN",
        "test_signed_handoff_rejects_projection_contradictions_and_metric_domains",
    ),
    "freeze.py:761": (
        "F_AUTH_BINDING",
        "test_finalize_refuses_independently_mismatched_handoff_binding",
    ),
    "freeze.py:769": (
        "F_AUTH_BINDING",
        "test_finalize_refuses_independently_mismatched_handoff_binding",
    ),
}


def test_every_guard_code_has_isolated_test() -> None:
    import inspect
    import re

    from evaluation.candidate_report import GUARD_CODES as REPORT_CODES
    from evaluation.freeze import GUARD_CODES as FREEZE_CODES
    from evaluation.zone_b.freeze_handoff import GUARD_CODES as PRODUCER_CODES
    from tests.unit import test_freeze_and_report, test_report_resume

    declared = TRUST_CODES | FREEZE_CODES | REPORT_CODES | PRODUCER_CODES
    assert GUARD_TESTS.keys() == declared
    for code, name in (*GUARD_TESTS.items(), *REVIEW_GUARD_TESTS.values()):
        assert code in declared
        test = globals().get(name) or getattr(
            test_freeze_and_report, name, getattr(test_report_resume, name, None)
        )
        assert callable(test)
        assert re.search(
            r'assert exc\.value\.code == "' + re.escape(code) + '"', inspect.getsource(test)
        )


def test_anchor_yaml_duplicate_key_rejected(tmp_path: Path) -> None:
    path = tmp_path / "anchors.yaml"
    source = (
        'schema_version: "1.0"\nzone_b_handoff_keys: []\nhuman_approvers: []\nhuman_approvers: []\n'
    )
    path.write_text(source, encoding="utf-8")
    with pytest.raises(TrustAnchorError) as exc:
        load_trust_anchors(path)
    assert exc.value.code == "T_ANCHOR_DUPLICATE"
    assert path.read_text(encoding="utf-8") == source
    assert list(tmp_path.iterdir()) == [path]


def test_anchor_bad_public_key_length_rejected(
    tmp_path: Path,
    keys: tuple[Ed25519PrivateKey, Ed25519PrivateKey],
) -> None:
    data = anchor_data(*keys)
    data["human_approvers"][0]["public_key_b64"] = "AA=="
    path = write_anchors(tmp_path / "anchors.yaml", data)
    before = path.read_bytes()
    with pytest.raises(TrustAnchorError) as exc:
        load_trust_anchors(path)
    assert exc.value.code == "T_ANCHOR_SCHEMA"
    assert path.read_bytes() == before


def test_anchor_bad_approver_id_rejected(
    tmp_path: Path,
    keys: tuple[Ed25519PrivateKey, Ed25519PrivateKey],
) -> None:
    data = anchor_data(*keys)
    data["human_approvers"][0]["approver_id"] = "researcher"
    path = write_anchors(tmp_path / "anchors.yaml", data)
    before = path.read_bytes()
    with pytest.raises(TrustAnchorError) as exc:
        load_trust_anchors(path)
    assert exc.value.code == "T_ANCHOR_SCHEMA"
    assert path.read_bytes() == before


def test_anchor_size_limit_rejects_valid_yaml_prefix(
    tmp_path: Path,
    keys: tuple[Ed25519PrivateKey, Ed25519PrivateKey],
) -> None:
    path = write_anchors(tmp_path / "anchors.yaml", anchor_data(*keys))
    load_trust_anchors(path)
    with path.open("ab") as stream:
        stream.write(b"#" + b" " * (70 * 1024))
    before = path.read_bytes()
    with pytest.raises(TrustAnchorError) as exc:
        load_trust_anchors(path)
    assert exc.value.code == "T_ANCHOR_SCHEMA"
    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize(
    "changed_fields",
    [{"role": "researcher"}, {"display_name": 42}],
)
def test_anchor_refuses_row_with_extra_key_or_wrong_value_type(
    tmp_path: Path,
    keys: tuple[Ed25519PrivateKey, Ed25519PrivateKey],
    changed_fields: dict[str, Any],
) -> None:
    data = anchor_data(*keys)
    data["human_approvers"][0].update(changed_fields)
    path = write_anchors(tmp_path / "anchors.yaml", data)
    before = path.read_bytes()
    with pytest.raises(TrustAnchorError) as exc:
        load_trust_anchors(path)
    assert exc.value.code == "T_ANCHOR_SCHEMA"
    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize(
    "projection",
    [
        {"decision": "REJECT"},
        {"evidence_class": "INDEPENDENT_OOS"},
        {"metrics_summary": {"max_drawdown": 0.5}},
        {"metrics_summary": {"trade_count": 1.5}},
    ],
)
def test_signed_handoff_rejects_projection_contradictions_and_metric_domains(
    tmp_path: Path,
    keys: tuple[Ed25519PrivateKey, Ed25519PrivateKey],
    projection: dict[str, Any],
) -> None:
    key, human = keys
    path = write_anchors(tmp_path / "anchors.yaml", anchor_data(key, human))
    before = path.read_bytes()
    envelope = sign_handoff(handoff_payload(projection), key)
    with pytest.raises(HandoffInvalidError) as exc:
        verify_freeze_handoff(envelope, anchors=load_trust_anchors(path))
    assert exc.value.code == "A_HANDOFF_DOMAIN"
    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]


@pytest.fixture(scope="module")
def recorded_judgment(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Build one real Stage 4 judgment for the producer refusal fixtures."""
    source = make_case(tmp_path_factory.mktemp("recorded-judgment"))
    evaluate(source)
    return source.b.db_path


@pytest.fixture
def judged_case(tmp_path: Path, recorded_judgment: Path) -> Case:
    policy = tmp_path / "release-policy.yaml"
    policy.write_bytes(POLICY.read_bytes())
    case = make_case(tmp_path, policy=policy, producer_key=True)
    with (
        closing(sqlite3.connect(recorded_judgment.as_uri() + "?mode=ro", uri=True)) as source,
        closing(sqlite3.connect(case.b.db_path)) as destination,
    ):
        source.backup(destination)
    case.approve()
    return case


def _record_filter_release(case: Case) -> dict[str, Any]:
    completion = completion_event(case.b, case.cohort.cohort_id)
    assert completion is not None
    return ReleaseFilter(
        case.release_policy,
        case.b,
        zone_b_paths=case.layout[ZoneId.ZONE_B],
        zone_map=case.layout,
        clock=lambda: utc_time(ISSUED),
    ).filter_and_record_release(
        verdict_id=completion["verdict_ids"][CARD_ID],
        recipient=HANDOFF_RECIPIENT,
        purpose=HANDOFF_PURPOSE,
    )


def _producer_state(case: Case) -> tuple[Any, ...]:
    return (
        case.state(),
        case.a.query_events(table="verdicts"),
        case.b.query_events(table="verdicts"),
        sorted(
            path.relative_to(case.root)
            for path in case.root.rglob("*")
            if path.is_file() and path.suffix not in {".sqlite-shm", ".sqlite-wal"}
        ),
    )


def test_recovery_rejects_valid_but_changed_release_policy(judged_case: Case) -> None:
    case = judged_case
    _record_filter_release(case)
    with case.release_policy.open("ab") as stream:
        stream.write(b"\n# Changes bytes while preserving the release rules.\n")
    before = _producer_state(case)
    with pytest.raises(HandoffRefusedError) as exc:
        issue(case)
    assert exc.value.code == "H_RELEASE"
    assert _producer_state(case) == before


def test_recovery_rejects_duplicate_matching_releases(judged_case: Case) -> None:
    case = judged_case
    first = _record_filter_release(case)
    assert _record_filter_release(case) == first
    assert len(case.b.query_events(filters={"event_type": RELEASE_EVENT_TYPE})) == 2
    before = _producer_state(case)
    with pytest.raises(HandoffRefusedError) as exc:
        issue(case)
    assert exc.value.code == "H_RELEASE"
    assert _producer_state(case) == before


@pytest.mark.parametrize("field", ["released", "released_sha256"])
def test_recovery_rejects_corrupted_recorded_release(
    judged_case: Case,
    monkeypatch: pytest.MonkeyPatch,
    field: str,
) -> None:
    case = judged_case
    append = AppendOnlyLedger.append_event

    def record_corrupted_release(ledger: AppendOnlyLedger, event: LedgerEvent) -> str:
        if ledger is case.b and event.event_type == RELEASE_EVENT_TYPE:
            payload = {**event.payload}
            payload[field] = {"decision": "REJECT"} if field == "released" else "0" * 64
            event = event.model_copy(update={"payload": payload})
        return append(ledger, event)

    with monkeypatch.context() as patch:
        patch.setattr(AppendOnlyLedger, "append_event", record_corrupted_release)
        _record_filter_release(case)

    before = _producer_state(case)
    with pytest.raises(HandoffRefusedError) as exc:
        issue(case)
    assert exc.value.code == "H_RELEASE"
    assert _producer_state(case) == before


def test_producer_requires_preexisting_lock_even_with_valid_key(judged_case: Case) -> None:
    case = judged_case
    paths = case.layout[ZoneId.ZONE_B]
    assert paths.secrets_dir is not None
    assert (paths.secrets_dir / "freeze_handoff_ed25519.pem").is_file()
    lock = paths.secrets_dir / "freeze_handoff.lock"
    lock.unlink()
    before = _producer_state(case)
    with pytest.raises(HandoffRefusedError) as exc:
        issue(case)
    assert exc.value.code == "H_KEY"
    assert not lock.exists()
    assert _producer_state(case) == before


def _change_one_judge_event_read(
    case: Case,
    patch: pytest.MonkeyPatch,
    event_type: str,
    field: str,
    value: str,
) -> None:
    query = AppendOnlyLedger.query_events

    def query_changed_payload(
        ledger: AppendOnlyLedger,
        *,
        table: str = "events",
        filters: dict[str, Any] | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        rows = query(ledger, table=table, filters=filters, limit=limit)
        if (
            ledger is case.b
            and table == "events"
            and (filters or {}).get("event_type") == event_type
        ):
            assert len(rows) == 1
            payload = ledger_payload(rows[0])
            rows[0]["payload_json"] = json.dumps({**payload, field: value})
        return rows

    patch.setattr(AppendOnlyLedger, "query_events", query_changed_payload)


def test_producer_refuses_claim_bound_to_another_contract(
    judged_case: Case,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = judged_case
    _change_one_judge_event_read(
        case, monkeypatch, CLAIM_EVENT_TYPE, "cohort_contract_sha256", "0" * 64
    )
    before = _producer_state(case)
    with pytest.raises(HandoffRefusedError) as exc:
        issue(case)
    assert exc.value.code == "H_CHRONO"
    assert _producer_state(case) == before


def test_producer_refuses_completion_bound_to_another_claim(
    judged_case: Case,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = judged_case
    _change_one_judge_event_read(case, monkeypatch, COHORT_EVENT_TYPE, "claim_id", "other-claim")
    before = _producer_state(case)
    with pytest.raises(HandoffRefusedError) as exc:
        issue(case)
    assert exc.value.code == "H_VERDICT"
    assert _producer_state(case) == before


def test_producer_refuses_forged_human_signature_on_valid_record(judged_case: Case) -> None:
    case = judged_case
    record = case.record()
    payload = record["authorization"]["payload"]
    record["authorization"] = sign_freeze_authorization(
        payload,
        Ed25519PrivateKey.generate(),
        APPROVER,
    ).envelope()
    before = _producer_state(case)
    with pytest.raises(HandoffRefusedError) as exc:
        issue(case, record=record)
    assert exc.value.code == "H_AUTH"
    assert _producer_state(case) == before
