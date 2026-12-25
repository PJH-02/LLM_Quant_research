"""Resuming a publication, the pinned trust anchors, and each recorded-event check on its own."""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from evaluation.candidate_report import (
    IS_ATTEMPT_EVENT,
    REPORT_ACTOR,
    CandidateReportInputs,
    ParityReport,
    SchemaValidationError,
    build_candidate_report,
)
from evaluation.freeze import (
    OUTCOME_EVENT_TYPE,
    FreezeApprovalError,
    FrozenBundle13,
    append_card_event,
    bundle_digest,
    bundle_plain,
    ledger_payload,
    outcome_key,
    read_frozen,
)
from evaluation.freeze_trust import (
    TrustAnchors,
    load_trust_anchors,
    sign_freeze_authorization,
    utc_time,
)
from tests.unit.test_freeze_and_report import (
    APPROVED,
    APPROVER,
    CARD_ID,
    END,
    EVALUATED,
    FINALIZED,
    FROZEN,
    INPUTS,
    REGISTERED,
    REPORTED,
    SIGNED,
    START,
    Case,
    make_case,
)

BEFORE_OUTCOME = "2035-02-02T12:00:00Z"
AFTER_NOW = "2035-02-05T00:00:00Z"


@pytest.fixture
def case(tmp_path: Path) -> Case:
    return make_case(tmp_path)


@pytest.fixture(scope="module")
def published(tmp_path_factory: pytest.TempPathFactory) -> tuple[Case, FrozenBundle13]:
    """A finished publication. Tests change one ledger value through ``_altered`` only."""
    case = make_case(tmp_path_factory.mktemp("published"))
    bundle = case.ready()
    case.report(bundle)
    return case, bundle


@contextmanager
def _altered(case: Case, event_type: str, column: str, value: Any) -> Iterator[None]:
    """Rewrite one column of the sole event of a type, as someone editing the file could."""
    [row] = case.a.query_events(filters={"event_type": event_type})
    original = row[column]
    assert value != original

    def write(new: Any) -> None:
        with closing(sqlite3.connect(case.a.db_path, isolation_level=None)) as conn:
            trigger = conn.execute(
                "SELECT sql FROM sqlite_master WHERE name = 'trg_events_no_update'"
            ).fetchone()[0]
            conn.execute("DROP TRIGGER trg_events_no_update")
            changed = conn.execute(
                f"UPDATE events SET {column} = ? WHERE seq_id = ?", (new, row["seq_id"])
            ).rowcount
            conn.execute(trigger)
        assert changed == 1

    write(value)
    try:
        yield
    finally:
        write(original)


def _payload(case: Case, event_type: str) -> dict[str, Any]:
    [row] = case.a.query_events(filters={"event_type": event_type})
    return ledger_payload(row)


COLUMNS = {
    "actor": "own.untrusted_actor",
    "idempotency_key": "another-key",
    "policy_version": "another-policy",
    "campaign_id": "another-campaign",
    "silo": "WQ",
    "spec_hash": "a" * 64,
}
ENVELOPE = {
    "visibility": "PUBLIC",
    "attempt": 9,
    "schema_version": "9.9",
    "causation_id": "another-cause",
    "correlation_id": "another-correlation",
    "supersedes_event_id": "another-event",
}


def test_untouched_publication_resumes(published: tuple[Case, FrozenBundle13]) -> None:
    case, bundle = published
    before = case.state()
    assert case.report(bundle, name="other.md") == case.root / "report.md"
    assert case.state() == before


# --------------------------------------------------------------------------- REPORTED
@pytest.mark.parametrize(
    ("column", "value"),
    [
        *COLUMNS.items(),
        *ENVELOPE.items(),
        ("event_id", "another-event"),
        ("event_timestamp_utc", BEFORE_OUTCOME),
        ("event_timestamp_utc", AFTER_NOW),
        ("event_timestamp_utc", "not a time"),
    ],
)
def test_resume_refuses_a_forged_reported_event(
    published: tuple[Case, FrozenBundle13], column: str, value: Any
) -> None:
    case, bundle = published
    with _altered(case, "REPORTED", column, value):
        before = case.state()
        with pytest.raises(SchemaValidationError) as exc:
            case.report(bundle)
        assert exc.value.code == "R_REPORTED_EVENT"
        assert case.state() == before


@pytest.mark.parametrize(
    "change",
    [
        {"outcome_event_id": "another-outcome"},
        {"card_id": "another-card"},
        {"note": "extra key"},
        {"md_sha256": None},
        {"md_path": "report.md"},
        {"md_path": 7},
        {"json_path": "elsewhere.json"},
    ],
    ids=lambda change: "-".join(f"{key}={value}" for key, value in change.items()),
)
def test_resume_refuses_an_inconsistent_reported_payload(
    published: tuple[Case, FrozenBundle13], change: dict[str, Any]
) -> None:
    case, bundle = published
    payload = {**_payload(case, "REPORTED"), **change}
    if payload["md_sha256"] is None:
        del payload["md_sha256"]
    with _altered(case, "REPORTED", "payload_json", json.dumps(payload)):
        with pytest.raises(SchemaValidationError) as exc:
            case.report(bundle)
        assert exc.value.code == "R_REPORTED_EVENT"


def test_resume_refuses_a_report_path_in_another_zone(
    published: tuple[Case, FrozenBundle13],
) -> None:
    from core.contracts import ZoneId

    case, bundle = published
    target = case.layout[ZoneId.ZONE_B].root / "report.md"
    payload = {
        **_payload(case, "REPORTED"),
        "md_path": str(target),
        "json_path": str(target.with_suffix(".json")),
    }
    with _altered(case, "REPORTED", "payload_json", json.dumps(payload)):
        with pytest.raises(FreezeApprovalError) as exc:
            case.report(bundle)
        assert exc.value.code == "F_ZONE"


def test_resume_refuses_two_reported_events(case: Case) -> None:
    bundle = case.ready()
    case.report(bundle)
    append_card_event(
        case.a,
        case.card,
        event_type="REPORTED",
        key="second-report",
        actor=REPORT_ACTOR,
        at=REPORTED,
        payload=_payload(case, "REPORTED"),
    )
    before = case.state()
    with pytest.raises(SchemaValidationError) as exc:
        case.report(bundle)
    assert exc.value.code == "R_REPORTED_EVENT"
    assert case.state() == before


def _forge_reported(case: Case, markdown: bytes, sidecar: bytes) -> None:
    """An event identical in every field to the one ``build_candidate_report`` writes."""
    path = case.root / "forged.md"
    path.write_bytes(markdown)
    path.with_suffix(".json").write_bytes(sidecar)
    append_card_event(
        case.a,
        case.card,
        event_type="REPORTED",
        key=f"own_reported:{CARD_ID}:1",
        actor=REPORT_ACTOR,
        at=REPORTED,
        payload={
            "card_id": CARD_ID,
            "card_version": 1,
            "outcome_event_id": outcome_key(case.card),
            "md_path": str(path),
            "json_path": str(path.with_suffix(".json")),
            "md_sha256": hashlib.sha256(markdown).hexdigest(),
            "json_sha256": hashlib.sha256(sidecar).hexdigest(),
        },
    )


@pytest.mark.parametrize("content", ["arbitrary", "better_sharpe", "markdown_only"])
def test_resume_refuses_a_fabricated_report_behind_a_perfect_event(
    case: Case, published: tuple[Case, FrozenBundle13], content: str
) -> None:
    honest = published[0].root / "report.md"
    markdown = honest.read_bytes()
    sidecar = honest.with_suffix(".json").read_bytes()
    if content == "arbitrary":
        markdown, sidecar = b"Sharpe 99\n", b"{}\n"
    else:
        assert b'"sharpe": 1.3' in markdown and b'"sharpe": 1.3' in sidecar
        markdown = markdown.replace(b'"sharpe": 1.3', b'"sharpe": 9.9')
        if content == "better_sharpe":
            sidecar = sidecar.replace(b'"sharpe": 1.3', b'"sharpe": 9.9')
    bundle = case.ready()
    _forge_reported(case, markdown, sidecar)
    before = case.state()
    with pytest.raises(SchemaValidationError) as exc:
        case.report(bundle)
    assert exc.value.code == "R_PUBLISHED_CONTENT"
    assert case.state() == before  # above all, no NEXT_RESEARCH


@pytest.mark.parametrize("name", ["report.md", "report.json"])
@pytest.mark.parametrize("missing", [True, False])
def test_resume_checks_both_published_files(case: Case, name: str, missing: bool) -> None:
    bundle = case.ready()
    case.report(bundle)
    if missing:
        (case.root / name).unlink()
    else:
        (case.root / name).write_bytes((case.root / name).read_bytes() + b"\n")
    before = case.state()
    with pytest.raises(SchemaValidationError) as exc:
        case.report(bundle)
    assert exc.value.code == "R_PUBLISHED_TAMPERED"
    assert case.state() == before


def test_resume_keeps_the_published_annotations_and_attempt_counts(case: Case) -> None:
    """A retry may carry other notes, and the campaign may have moved on: neither is forgery."""
    bundle = case.ready()
    inputs = CandidateReportInputs.model_validate(
        {
            **INPUTS.model_dump(),
            "factor_betas": {"BTC": 0.5},
            "exposure_notes": "Long only, 한글",
            "hedge_leg_margin_constraints": [{"kind": "margin", "description": "3x at most"}],
        }
    )

    def report(given: CandidateReportInputs, parity: ParityReport | None) -> Path:
        return build_candidate_report(
            zone_a_ledger=case.a,
            card=case.card,
            frozen_bundle=bundle,
            report_inputs=given,
            parity_report=parity,
            trust_anchors_path=case.anchors,
            out_md_path=case.root / "report.md",
            clock=lambda: utc_time(REPORTED),
        )

    path = report(inputs, ParityReport(method="replay", result="equal"))
    append_card_event(
        case.a,
        case.card,
        event_type=IS_ATTEMPT_EVENT,
        key="later-attempt",
        at=REPORTED,
        payload={"attempt_id": "later-attempt", "root_id": case.card.root_id},
    )
    before = case.state()
    assert report(INPUTS, None) == path
    assert case.state() == before


# --------------------------------------------------------------------------- NEXT_RESEARCH
@pytest.mark.parametrize(
    ("column", "value"),
    [
        *COLUMNS.items(),
        *ENVELOPE.items(),
        ("event_id", "another-event"),
        ("event_timestamp_utc", FINALIZED),
    ],
)
def test_resume_refuses_a_forged_next_research_event(
    published: tuple[Case, FrozenBundle13], column: str, value: Any
) -> None:
    case, bundle = published
    with _altered(case, "NEXT_RESEARCH", column, value):
        with pytest.raises(SchemaValidationError) as exc:
            case.report(bundle)
        assert exc.value.code == "R_NEXT_RESEARCH"


def test_next_research_before_any_report_is_refused(case: Case) -> None:
    bundle = case.ready()
    append_card_event(
        case.a,
        case.card,
        event_type="NEXT_RESEARCH",
        key=f"own_next_research:{CARD_ID}:1",
        actor=REPORT_ACTOR,
        at=REPORTED,
        payload={
            "card_id": CARD_ID,
            "card_version": 1,
            "outcome_event_id": outcome_key(case.card),
        },
    )
    before = case.state()
    with pytest.raises(SchemaValidationError) as exc:
        case.report(bundle)
    assert exc.value.code == "R_NEXT_RESEARCH"
    assert case.state() == before


# --------------------------------------------------------------------------- outcome and path
@pytest.mark.parametrize(
    ("column", "value"), [*COLUMNS.items(), ("event_timestamp_utc", EVALUATED)]
)
def test_each_outcome_event_field_is_checked(
    published: tuple[Case, FrozenBundle13], column: str, value: str
) -> None:
    case, bundle = published
    with _altered(case, OUTCOME_EVENT_TYPE, column, value):
        with pytest.raises(SchemaValidationError) as exc:
            case.report(bundle)
        assert exc.value.code == "R_OUTCOME"


@pytest.mark.parametrize("field", ["handoff_digest", "from_state", "reason", "decision"])
def test_each_outcome_payload_field_is_checked(
    published: tuple[Case, FrozenBundle13], field: str
) -> None:
    case, bundle = published
    payload = {**_payload(case, OUTCOME_EVENT_TYPE), field: "changed"}
    with _altered(case, OUTCOME_EVENT_TYPE, "payload_json", json.dumps(payload)):
        with pytest.raises(SchemaValidationError) as exc:
            case.report(bundle)
        assert exc.value.code == "R_OUTCOME"


def test_report_without_an_outcome_is_refused(case: Case) -> None:
    bundle = case.approve()
    with pytest.raises(SchemaValidationError) as exc:
        case.report(bundle)
    assert exc.value.code == "R_OUTCOME_COUNT"


def _report_at(case: Case, bundle: FrozenBundle13, *, at: str, path: Path, anchors: Path) -> Path:
    return build_candidate_report(
        zone_a_ledger=case.a,
        card=case.card,
        frozen_bundle=bundle,
        report_inputs=INPUTS,
        parity_report=None,
        trust_anchors_path=anchors,
        out_md_path=path,
        clock=lambda: utc_time(at),
    )


def test_report_refuses_a_clock_before_the_outcome(
    published: tuple[Case, FrozenBundle13],
) -> None:
    case, bundle = published
    with pytest.raises(SchemaValidationError) as exc:
        _report_at(
            case, bundle, at=BEFORE_OUTCOME, path=case.root / "early.md", anchors=case.anchors
        )
    assert exc.value.code == "R_CLOCK"


def test_report_refuses_a_path_that_is_not_markdown(case: Case) -> None:
    bundle = case.ready()
    before = case.state()
    with pytest.raises(SchemaValidationError) as exc:
        case.report(bundle, name="report.txt")
    assert exc.value.code == "R_PATH_SUFFIX"
    assert case.state() == before


# --------------------------------------------------------------------------- trust anchors
def test_later_steps_refuse_another_trust_anchors_file(case: Case) -> None:
    bundle = case.approve()
    assert _payload(case, "FROZEN")["trust_anchors_path"] == str(case.anchors.resolve())
    pinned = case.anchors
    other = case.root / "other_anchors.yaml"
    shutil.copyfile(pinned, other)  # even with the same keys
    case.anchors = other
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        case.finalize(bundle)
    assert exc.value.code == "F_ANCHOR_PATH"
    assert case.state() == before

    case.anchors = pinned
    case.finalize(bundle)
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        _report_at(case, bundle, at=REPORTED, path=case.root / "report.md", anchors=other)
    assert exc.value.code == "F_ANCHOR_PATH"
    assert case.state() == before


def test_report_refuses_a_freeze_without_pinned_trust_anchors(
    published: tuple[Case, FrozenBundle13],
) -> None:
    case, bundle = published
    payload = _payload(case, "FROZEN")
    del payload["trust_anchors_path"]
    with _altered(case, "FROZEN", "payload_json", json.dumps(payload)):
        with pytest.raises(FreezeApprovalError) as exc:
            case.report(bundle)
        assert exc.value.code == "F_ANCHOR_UNPINNED"


@pytest.mark.parametrize("pinned", ["None", "", "trust_anchors.yaml"])
def test_anchors_without_a_file_never_match_a_pinned_path(
    published: tuple[Case, FrozenBundle13], pinned: str
) -> None:
    case, bundle = published
    loaded = load_trust_anchors(case.anchors)
    unsourced = TrustAnchors(loaded.zone_b_handoff_keys, loaded.human_approvers)
    with pytest.raises(FreezeApprovalError) as exc:
        read_frozen(case.a, bundle, unsourced)
    assert exc.value.code == "F_ANCHOR_PATH"
    payload = {**_payload(case, "FROZEN"), "trust_anchors_path": pinned}
    with _altered(case, "FROZEN", "payload_json", json.dumps(payload)):
        for anchors in (unsourced, replace(unsourced, source=Path(pinned))):
            with pytest.raises(FreezeApprovalError) as exc:
                read_frozen(case.a, bundle, anchors)
            assert exc.value.code == "F_ANCHOR_UNPINNED"


# --------------------------------------------------------------------------- FROZEN
@pytest.mark.parametrize(
    ("column", "value"), [item for item in COLUMNS.items() if item[0] != "spec_hash"]
)
def test_each_frozen_event_field_is_checked(
    published: tuple[Case, FrozenBundle13], column: str, value: str
) -> None:
    case, bundle = published
    with _altered(case, "FROZEN", column, value):
        with pytest.raises(FreezeApprovalError) as exc:
            case.report(bundle)
        assert exc.value.code == "F_AUTH_BINDING"


@pytest.mark.parametrize("field", ["card_id", "cohort_id"])
def test_each_frozen_payload_identity_is_checked(
    published: tuple[Case, FrozenBundle13], field: str
) -> None:
    case, bundle = published
    payload = {**_payload(case, "FROZEN"), field: "another"}
    with _altered(case, "FROZEN", "payload_json", json.dumps(payload)):
        with pytest.raises(FreezeApprovalError) as exc:
            case.report(bundle)
        assert exc.value.code == "F_AUTH_BINDING"


@pytest.mark.parametrize(
    "field",
    [
        "bundle_digest",
        "snapshot_digest",
        "card_identity_digest",
        "cohort_policy_sha256",
        "code_hash",
        "spec_hash",
        "card",
    ],
)
def test_each_signed_binding_is_checked_even_with_a_valid_signature(
    published: tuple[Case, FrozenBundle13], field: str
) -> None:
    case, bundle = published
    payload = _payload(case, "FROZEN")
    signed = payload["authorization"]["payload"]
    signed[field] = {**signed["card"], "slot": 99} if field == "card" else "b" * 64
    payload["authorization"] = sign_freeze_authorization(signed, case.human, APPROVER).envelope()
    with _altered(case, "FROZEN", "payload_json", json.dumps(payload)):
        with pytest.raises(FreezeApprovalError) as exc:
            case.report(bundle)
        assert exc.value.code == "F_AUTH_BINDING"


@pytest.mark.parametrize(
    "change", [{"frozen_at_utc": SIGNED}, {"approved_by_human": "human:another"}]
)
def test_bundle_must_carry_the_cohort_freeze_time_and_the_signer(
    published: tuple[Case, FrozenBundle13], change: dict[str, str]
) -> None:
    case, bundle = published
    forged = replace(bundle, **change)  # type: ignore[arg-type]
    payload = _payload(case, "FROZEN")
    signed = payload["authorization"]["payload"]
    signed["bundle_digest"] = payload["bundle_digest"] = bundle_digest(forged)
    payload["bundle"] = bundle_plain(forged)
    payload["authorization"] = sign_freeze_authorization(signed, case.human, APPROVER).envelope()
    with _altered(case, "FROZEN", "payload_json", json.dumps(payload)):
        with pytest.raises(FreezeApprovalError) as exc:
            case.report(forged)
        assert exc.value.code == "F_AUTH_BINDING"


# --------------------------------------------------------------------------- chronology
@pytest.mark.parametrize("at", [SIGNED, EVALUATED], ids=["before-freeze", "at-evaluation"])
def test_freeze_must_be_approved_between_freeze_time_and_evaluation(
    published: tuple[Case, FrozenBundle13], at: str
) -> None:
    case, bundle = published
    with _altered(case, "FROZEN", "event_timestamp_utc", at):
        with pytest.raises(FreezeApprovalError) as exc:
            case.report(bundle)
        assert exc.value.code == "F_CHRONO"


def test_freeze_must_follow_the_pending_event(published: tuple[Case, FrozenBundle13]) -> None:
    case, bundle = published
    with _altered(case, "FREEZE_PENDING", "event_timestamp_utc", REGISTERED):  # after APPROVED
        with pytest.raises(FreezeApprovalError) as exc:
            case.report(bundle)
        assert exc.value.code == "F_CHRONO"


@pytest.mark.parametrize(
    ("chronology", "issued"),
    [
        ({"frozen_at_utc": APPROVED}, None),
        ({"window_start_utc": REGISTERED}, None),
        ({"window_end_utc": START}, None),
        ({"registered_at_utc": SIGNED}, None),
        ({"registered_at_utc": EVALUATED}, None),
        ({"evaluated_at_utc": END}, None),
        ({}, FROZEN),
        ({}, REPORTED),
    ],
    ids=[
        "other-freeze-time",
        "other-window-start",
        "other-window-end",
        "registered-before-freeze",
        "registered-at-evaluation",
        "evaluated-too-early",
        "issued-before-evaluation",
        "issued-after-now",
    ],
)
def test_each_handoff_time_is_checked(
    published: tuple[Case, FrozenBundle13], chronology: dict[str, str], issued: str | None
) -> None:
    case, bundle = published
    times = {**case.handoff()["payload"]["chronology"], **chronology}
    changes = {} if issued is None else {"issued_at_utc": issued}
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        case.finalize(bundle, case.handoff(chronology=times, **changes))
    assert exc.value.code == "F_CHRONO_OUTCOME"
    assert case.state() == before
