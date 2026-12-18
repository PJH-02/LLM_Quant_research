"""Trust-anchor and handoff protocol verification with ephemeral signing keys."""

from __future__ import annotations

import hashlib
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
from evaluation.zone_b.release_filter import RELEASE_EVENT_TYPE
from evaluation.zone_b.trusted_judge import ZoneBTrustedJudge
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
    tmp_path: Path, scope_version: int | None | Literal["missing"]
) -> None:
    case = make_case(tmp_path, producer_key=True, scope_version=scope_version)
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
    assert exc.value.code == "R_OUTCOME"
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
    "F_OUTCOME_CONFLICT": "test_second_outcome_with_other_handoff_rejected",
    "F_PENDING": "test_freeze_requires_single_pending_record",
    "F_TRIALS_MISSING": "test_freeze_rejects_missing_trials",
    "F_TRIALS_UNATTRIBUTABLE": "test_freeze_rejects_unattributable_trial_row",
    "F_ZONE": "test_wrong_ledger_role_refused",
    "H_AUTH": "test_producer_rejects_bundle_not_matching_authorization",
    "H_CHRONO": "test_producer_rejects_registration_before_signature",
    "H_CONFLICT": "test_producer_second_issue_other_bundle_rejected",
    "H_KEY": "test_producer_refuses_unprovisioned_key",
    "H_REG": "test_producer_rejects_registration_approver_mismatch",
    "H_RELEASE": "test_producer_propagates_release_refusal_without_handoff_event",
    "H_VERDICT": "test_producer_rejects_missing_stage4_verdict",
    "R_CARD_IDENTITY": "test_report_rejects_card_version_change",
    "R_OUTCOME": "test_report_rejects_forged_ready_event_with_authentic_release",
    "R_PATH_EXISTS": "test_report_refuses_to_clobber_existing_path",
    "R_PUBLISHED_TAMPERED": "test_report_resume_detects_tampered_published_file",
    "R_RENDER": "test_report_rejects_duplicate_heading_render",
    "R_SCHEMA": "test_report_rejects_extra_input_field",
    "R_TEMPLATE": "test_report_rejects_modified_template",
    "T_ANCHOR_DUPLICATE": "test_anchor_reused_public_key_rejected",
    "T_ANCHOR_KEY_ID": "test_anchor_key_id_mismatch_rejected",
    "T_ANCHOR_RESERVED_NAME": "test_anchor_reserved_actor_token_rejected",
    "T_ANCHOR_SCHEMA": "test_anchor_unknown_key_rejected",
}


def test_every_guard_code_has_isolated_test() -> None:
    import inspect
    import re

    from evaluation.candidate_report import GUARD_CODES as REPORT_CODES
    from evaluation.freeze import GUARD_CODES as FREEZE_CODES
    from evaluation.zone_b.freeze_handoff import GUARD_CODES as PRODUCER_CODES
    from tests.unit import test_freeze_and_report

    declared = TRUST_CODES | FREEZE_CODES | REPORT_CODES | PRODUCER_CODES
    assert GUARD_TESTS.keys() == declared
    for code, name in GUARD_TESTS.items():
        test = globals().get(name, getattr(test_freeze_and_report, name, None))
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
