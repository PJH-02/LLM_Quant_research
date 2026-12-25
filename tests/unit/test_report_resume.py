"""Resuming a publication, the pinned trust anchors, and each recorded-event check on its own."""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any

import pytest

import evaluation.candidate_report as reporting
import registry.ledger as ledger_module
from evaluation.candidate_report import (
    IS_ATTEMPT_EVENT,
    REPORT_ACTOR,
    RUNS_SEEN,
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
from research.cycle import cli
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


def _copy(source: Path, target: Path) -> None:
    with closing(sqlite3.connect(source)) as old, closing(sqlite3.connect(target)) as new:
        old.backup(new)


def _unrecorded(case: Case, bundle: FrozenBundle13) -> tuple[bytes, bytes, dict[str, Any]]:
    """Publish, then take the ledger back to just before: the files stay, REPORTED is gone."""
    saved = case.root / "before.sqlite"
    _copy(case.a.db_path, saved)
    path = case.report(bundle)
    payload = _payload(case, "REPORTED")
    _copy(saved, case.a.db_path)
    assert not case.a.query_events(filters={"event_type": "REPORTED"})
    return path.read_bytes(), path.with_suffix(".json").read_bytes(), payload


def _forge_reported(
    case: Case, payload: dict[str, Any], markdown: bytes, sidecar: bytes, **changes: Any
) -> None:
    """An event identical in every field to the one ``build_candidate_report`` writes."""
    Path(payload["md_path"]).write_bytes(markdown)
    Path(payload["json_path"]).write_bytes(sidecar)
    append_card_event(
        case.a,
        case.card,
        event_type="REPORTED",
        key=f"own_reported:{CARD_ID}:1",
        actor=REPORT_ACTOR,
        at=REPORTED,
        payload={
            **payload,
            "md_sha256": hashlib.sha256(markdown).hexdigest(),
            "json_sha256": hashlib.sha256(sidecar).hexdigest(),
            **changes,
        },
    )


@pytest.mark.parametrize("content", ["honest", "arbitrary", "better_sharpe", "markdown_only"])
def test_resume_refuses_a_fabricated_report_behind_a_perfect_event(
    case: Case, content: str
) -> None:
    bundle = case.ready()
    markdown, sidecar, payload = _unrecorded(case, bundle)
    if content == "arbitrary":
        markdown, sidecar = b"Sharpe 99\n", b"{}\n"
    elif content != "honest":
        assert b'"sharpe": 1.3' in markdown and b'"sharpe": 1.3' in sidecar
        markdown = markdown.replace(b'"sharpe": 1.3', b'"sharpe": 9.9')
        if content == "better_sharpe":
            sidecar = sidecar.replace(b'"sharpe": 1.3', b'"sharpe": 9.9')
    _forge_reported(case, payload, markdown, sidecar)
    if content == "honest":  # the control: only the content is what the others are refused for
        assert case.report(bundle) == case.root / "report.md"
        return
    before = case.state()
    with pytest.raises(SchemaValidationError) as exc:
        case.report(bundle)
    assert exc.value.code == "R_PUBLISHED_CONTENT"
    assert case.state() == before  # above all, no NEXT_RESEARCH


# --------------------------------------------------------------------------- attempt counts
RESULTS = "is_and_oos_results_with_evidence_class"


def _attempt(case: Case, name: str) -> None:
    append_card_event(
        case.a,
        case.card,
        event_type=IS_ATTEMPT_EVENT,
        key=name,
        at=REPORTED,
        payload={"attempt_id": name, "root_id": case.card.root_id},
    )


def _run(
    case: Case,
    name: str,
    attempt: str | None,
    *,
    execution_status: str = "VALID",
    created_at_utc: str | None = None,
    keyed: bool = True,
) -> int:
    [run] = case.a.query_events(table="runs", filters={"card_id": CARD_ID})
    record: dict[str, Any] = {
        **{key: run[key] for key in ("policy_version", "spec_hash", "code_hash", "stage")},
        "run_id": name,
        "attempt": 1,
        "card_id": "other",
        "card_version": 1,
        "root_id": case.card.root_id,
        "campaign_id": run["campaign_id"],
        "execution_status": execution_status,
        "payload_json": {} if attempt is None else {"is_attempt_id": attempt},
    }
    if created_at_utc is not None:
        record["created_at_utc"] = created_at_utc
    return case.a.insert_record("runs", record, idempotency_key=name if keyed else None)


def _with_attempts(
    markdown: bytes, sidecar: bytes, attempts: dict[str, Any]
) -> tuple[bytes, bytes]:
    def text(value: Any) -> bytes:
        return json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8")

    data = json.loads(sidecar)
    old = text(data["sections"][RESULTS])
    assert text(data) + b"\n" == sidecar and markdown.count(old) == 1
    data["sections"][RESULTS]["attempts_without_run"] = attempts
    return markdown.replace(old, text(data["sections"][RESULTS])), text(data) + b"\n"


TRUE_COUNTS = {"family": 5, "campaign": 5, "complete": False}


@pytest.mark.parametrize(
    "attempts",
    [
        TRUE_COUNTS,
        {"family": -100, "campaign": -5, "complete": True},
        {"family": 0, "campaign": 0, "complete": True},
        {**TRUE_COUNTS, "family": 4},
        {**TRUE_COUNTS, "campaign": 6},
        {**TRUE_COUNTS, "complete": True},
    ],
    ids=["true", "negative", "hidden", "one-less", "one-more", "complete"],
)
def test_resume_recounts_the_attempts_behind_a_perfect_event(
    case: Case, attempts: dict[str, Any]
) -> None:
    bundle = case.ready()
    for number in range(5):
        _attempt(case, f"lost-{number}")
    markdown, sidecar, payload = _unrecorded(case, bundle)
    assert json.loads(sidecar)["sections"][RESULTS]["attempts_without_run"] == TRUE_COUNTS
    _forge_reported(case, payload, *_with_attempts(markdown, sidecar, attempts))
    if attempts == TRUE_COUNTS:
        case.report(bundle)
        return
    before = case.state()
    with pytest.raises(SchemaValidationError) as exc:
        case.report(bundle)
    assert exc.value.code == "R_PUBLISHED_CONTENT"
    assert case.state() == before


@pytest.mark.parametrize("seen", [0, 99, -1, True, "1", None])
def test_resume_refuses_a_forged_count_of_the_runs_seen(case: Case, seen: Any) -> None:
    """Leaving out the old run would turn ``complete`` into True."""
    bundle = case.ready()
    markdown, sidecar, payload = _unrecorded(case, bundle)
    forged = _with_attempts(markdown, sidecar, {"family": 0, "campaign": 0, "complete": True})
    _forge_reported(case, payload, *forged, runs_seen_seq_id=seen)
    before = case.state()
    with pytest.raises(SchemaValidationError) as exc:
        case.report(bundle)
    assert exc.value.code == "R_REPORTED_EVENT"
    assert case.state() == before


def test_resume_counts_the_attempts_as_of_the_report(case: Case) -> None:
    bundle = case.ready()
    _attempt(case, "lost")
    path = case.report(bundle)
    results = json.loads(path.with_suffix(".json").read_bytes())["sections"][RESULTS]
    assert results["attempts_without_run"] == {"family": 1, "campaign": 1, "complete": False}
    _attempt(case, "later")
    _run(case, "late-run", "lost")  # would lower today's count
    _run(case, "unlogged-run", None)
    before = case.state()
    assert case.report(bundle) == path
    assert case.state() == before


@pytest.mark.parametrize("keyed", [True, False], ids=["backdated-keyed", "keyless"])
def test_resume_refuses_backdated_runs_inserted_after_reported(
    case: Case, monkeypatch: pytest.MonkeyPatch, keyed: bool
) -> None:
    """Reproduction A: post-REPORTED runs with caller-backdated created_at_utc (or no key)
    cannot satisfy a forged runs_seen_seq_id to hide lost IS_ATTEMPTs."""
    bundle = case.ready()
    existing = case.a.query_events(
        table="runs", filters={"campaign_id": str(case.card.campaign_id)}
    )
    max_seq_before = max(row["seq_id"] for row in existing)
    for number in range(5):
        _attempt(case, f"lost-{number}")
    saved = case.root / "with_5.sqlite"
    _copy(case.a.db_path, saved)

    for number in range(5):
        _run(case, f"tmp-cover-{number}", f"lost-{number}", execution_status="INVALID")
    md_zero, js_zero, payload_zero = _unrecorded(case, bundle)
    assert json.loads(js_zero)["sections"][RESULTS]["attempts_without_run"]["family"] == 0

    _copy(saved, case.a.db_path)
    predicted_seen = max_seq_before + 5
    with monkeypatch.context() as patch:
        patch.setattr(ledger_module, "_utc_now", lambda: "2035-02-04T00:00:00.000000Z")
        _forge_reported(case, payload_zero, md_zero, js_zero, **{RUNS_SEEN: predicted_seen})
        patch.setattr(ledger_module, "_utc_now", lambda: "2035-02-04T00:01:00.000000Z")
        last_seq = 0
        for number in range(5):
            last_seq = _run(
                case,
                f"post-cover-{number}",
                f"lost-{number}",
                execution_status="INVALID",
                created_at_utc="2020-01-01T00:00:00Z",
                keyed=keyed,
            )
    assert last_seq == predicted_seen
    before = case.state()
    with pytest.raises(SchemaValidationError) as exc:
        case.report(bundle)
    assert exc.value.code == ("R_REPORTED_EVENT" if keyed else "R_RUN_KEY")
    assert case.state() == before


@pytest.mark.parametrize("when", ["after-backdated", "before-postdated"])
def test_honest_resume_uses_idempotency_time_not_caller_created_at_utc(
    case: Case, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    """Reproduction B: caller-supplied runs.created_at_utc (backdated after REPORTED or
    postdated before REPORTED) does not break an honest resume."""
    bundle = case.ready()
    _attempt(case, "lost-0")
    if when == "before-postdated":
        with monkeypatch.context() as patch:
            patch.setattr(ledger_module, "_utc_now", lambda: "2035-02-03T23:59:00.000000Z")
            _run(case, "early-postdated", "other", created_at_utc="2099-01-01T00:00:00Z")

    append = reporting.append_card_event
    saved = case.root / "after_reported.sqlite"

    def stop_before_next(*args: Any, **kwargs: Any) -> str:
        if kwargs["event_type"] == "NEXT_RESEARCH":
            _copy(case.a.db_path, saved)
            raise RuntimeError("crash before NEXT_RESEARCH")
        return append(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(ledger_module, "_utc_now", lambda: "2035-02-04T00:00:00.000000Z")
        patch.setattr(reporting, "append_card_event", stop_before_next)
        with pytest.raises(RuntimeError, match="crash before NEXT_RESEARCH"):
            case.report(bundle)
    _copy(saved, case.a.db_path)
    assert len(case.a.query_events(filters={"event_type": "REPORTED"})) == 1
    assert not case.a.query_events(filters={"event_type": "NEXT_RESEARCH"})

    if when == "after-backdated":
        with monkeypatch.context() as patch:
            patch.setattr(ledger_module, "_utc_now", lambda: "2035-02-04T00:01:00.000000Z")
            _run(case, "late-backdated", "lost-0", created_at_utc="2020-01-01T00:00:00Z")

    path = case.report(bundle)
    assert path == case.root / "report.md"
    assert len(case.a.query_events(filters={"event_type": "NEXT_RESEARCH"})) == 1
    results = json.loads(path.with_suffix(".json").read_bytes())["sections"][RESULTS]
    assert results["attempts_without_run"] == {"family": 1, "campaign": 1, "complete": False}


def test_report_refuses_a_run_without_idempotency_proof(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A keyless run is refused before any file or REPORTED row is written, including on a race."""
    bundle = case.ready()
    saved = case.root / "before_unkeyed.sqlite"
    _copy(case.a.db_path, saved)

    _run(case, "unkeyed-run", "some-attempt", keyed=False)
    before = case.state()
    with pytest.raises(SchemaValidationError) as exc:
        case.report(bundle)
    assert exc.value.code == "R_RUN_KEY"
    assert "unkeyed-run" in str(exc.value)
    assert not list(case.root.glob("report.*"))
    assert not case.a.query_events(filters={"event_type": "REPORTED"})
    assert case.state() == before

    # Even if a keyless run arrives concurrently right before REPORTED commits, files are cleaned up.
    _copy(saved, case.a.db_path)
    append = reporting.append_card_event

    def inject_unkeyed(*args: Any, **kwargs: Any) -> str:
        if kwargs["event_type"] == "REPORTED":
            _run(case, "raced-unkeyed", "some-attempt", keyed=False)
        return append(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(reporting, "append_card_event", inject_unkeyed)
        with pytest.raises(SchemaValidationError) as exc:
            case.report(bundle)
    assert exc.value.code == "R_RUN_KEY"
    assert "raced-unkeyed" in str(exc.value)
    assert not list(case.root.glob("report.*"))
    assert not case.a.query_events(filters={"event_type": "REPORTED"})


def test_resume_refuses_a_run_without_idempotency_proof(case: Case) -> None:
    """A keyless run inserted after REPORTED is also refused with the same guard naming the run."""
    bundle = case.ready()
    case.report(bundle)
    _run(case, "late-unkeyed-run", "some-attempt", keyed=False)
    before = case.state()
    with pytest.raises(SchemaValidationError) as exc:
        case.report(bundle)
    assert exc.value.code == "R_RUN_KEY"
    assert "late-unkeyed-run" in str(exc.value)
    assert case.state() == before


@pytest.mark.parametrize("moved", ["attempt", "run"])
def test_report_is_not_recorded_with_counts_that_moved_meanwhile(
    case: Case, monkeypatch: pytest.MonkeyPatch, moved: str
) -> None:
    bundle = case.ready()
    append = reporting.append_card_event

    def late(*args: Any, **kwargs: Any) -> str:
        if kwargs["event_type"] == "REPORTED":
            _attempt(case, "late") if moved == "attempt" else _run(case, "late", None)
        return append(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(reporting, "append_card_event", late)
        with pytest.raises(SchemaValidationError) as exc:
            case.report(bundle)
    assert exc.value.code == "R_ATTEMPTS_MOVED"
    assert not case.a.query_events(filters={"event_type": "REPORTED"})
    assert not list(case.root.glob("report.*"))
    case.report(bundle)  # a plain retry counts again


def test_report_labels_what_the_ledger_cannot_check(
    published: tuple[Case, FrozenBundle13],
) -> None:
    sections = json.loads((published[0].root / "report.json").read_bytes())["sections"]
    labels = {
        name: section["unverified_operator_input"]
        for name, section in sections.items()
        if "unverified_operator_input" in section
    }
    assert labels == {
        "exposures_and_factor_betas": ["factor_betas", "notes"],
        "hedge_leg_margin_constraints": ["items"],
        "reproduction_and_parity": ["parity"],
        "known_limitations": ["items, except the last"],
    }
    markdown = (published[0].root / "report.md").read_text(encoding="utf-8")
    assert markdown.count('"unverified_operator_input"') == len(labels)


# --------------------------------------------------------------------------- crash before REPORTED
@pytest.mark.parametrize("left", [("md", "json"), ("md",), ("json",)], ids="-".join)
def test_retry_accepts_its_own_files_of_a_crashed_publication(
    case: Case, left: tuple[str, ...]
) -> None:
    bundle = case.ready()
    markdown, sidecar, payload = _unrecorded(case, bundle)
    for suffix in {"md", "json"} - set(left):
        (case.root / f"report.{suffix}").unlink()
    assert case.report(bundle) == case.root / "report.md"
    assert (case.root / "report.md").read_bytes() == markdown
    assert (case.root / "report.json").read_bytes() == sidecar
    assert _payload(case, "REPORTED") == payload
    assert len(case.a.query_events(filters={"event_type": "NEXT_RESEARCH"})) == 1


@pytest.mark.parametrize("name", ["report.md", "report.json"])
@pytest.mark.parametrize(
    "change", [lambda raw: raw + b"\n", lambda _raw: b""], ids=["more", "empty"]
)
def test_retry_refuses_and_keeps_a_file_that_differs(
    case: Case, name: str, change: Callable[[bytes], bytes]
) -> None:
    bundle = case.ready()
    _unrecorded(case, bundle)
    target = case.root / name
    target.write_bytes(change(target.read_bytes()))
    before = case.state()
    with pytest.raises(SchemaValidationError) as exc:
        case.report(bundle)
    assert exc.value.code == "R_PATH_EXISTS"
    assert case.state() == before


def test_retry_checks_file_size_before_reading_a_different_file(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = case.ready()
    _unrecorded(case, bundle)
    target = case.root / "report.md"
    target.write_bytes(b"short")
    real_read_bytes = Path.read_bytes

    def guard_read(self: Path) -> bytes:
        if self == target:
            raise AssertionError("read_bytes must not run when file size differs")
        return real_read_bytes(self)

    before = case.state()
    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", guard_read)
        with pytest.raises(SchemaValidationError) as exc:
            case.report(bundle)
    assert exc.value.code == "R_PATH_EXISTS"
    assert case.state() == before


def test_a_failed_retry_keeps_the_files_it_found(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = case.ready()
    _unrecorded(case, bundle)
    (case.root / "report.json").unlink()

    def fail(*_args: Any, **_kwargs: Any) -> str:
        raise OSError("disk full")

    before = case.state()
    with monkeypatch.context() as patch:
        patch.setattr(reporting, "append_card_event", fail)
        with pytest.raises(OSError, match="disk full"):
            case.report(bundle)
    assert case.state() == before  # report.md was there, report.json was not


@pytest.mark.parametrize("stopped", ["before-REPORTED", "before-NEXT_RESEARCH"])
def test_cli_finishes_a_stopped_publication_at_the_same_path(
    case: Case, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], stopped: str
) -> None:
    bundle = case.approve()
    bundle_json, handoff_json = case.root / "bundle.json", case.root / "handoff.json"
    bundle_json.write_text(json.dumps(bundle_plain(bundle)), encoding="utf-8")
    handoff_json.write_text(json.dumps(case.handoff()), encoding="utf-8")
    now = lambda: utc_time(REPORTED)
    monkeypatch.setattr(cli, "FreezeWorkflow", partial(cli.FreezeWorkflow, clock=now))
    monkeypatch.setattr(
        cli, "build_candidate_report", partial(cli.build_candidate_report, clock=now)
    )
    target = case.root / "out.md"
    command = ["finalize-report", "--ledger-path", str(case.a.db_path), "--bundle-json"]
    command += [str(bundle_json), "--handoff-json", str(handoff_json), "--trust-anchors"]
    command += [str(case.anchors), "--report-out", str(target)]

    # Before the outcome exists no file can be ours, and nothing may be recorded.
    target.write_text("old", encoding="utf-8")
    before = case.state()
    assert cli.main(command) == 2 and "refusing to overwrite" in capsys.readouterr().err
    assert case.state() == before
    target.unlink()

    append = reporting.append_card_event
    last = stopped.removeprefix("before-")

    def crash(*args: Any, **kwargs: Any) -> str:
        if kwargs["event_type"] == last:
            _copy(case.a.db_path, case.root / "crash.sqlite")
            for path in (target, target.with_suffix(".json")):
                shutil.copyfile(path, path.with_name("kept-" + path.name))
        return append(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(reporting, "append_card_event", crash)
        assert cli.main(command) == 0
    _copy(case.root / "crash.sqlite", case.a.db_path)
    kept = (case.root / "kept-out.md").read_bytes()
    assert not case.a.query_events(filters={"event_type": "NEXT_RESEARCH"})

    target.write_bytes(kept + b"\n")  # a changed file is still refused
    before = case.state()
    assert cli.main(command) == 2
    refusal = "R_PATH_EXISTS" if last == "REPORTED" else "R_PUBLISHED_TAMPERED"
    assert refusal in capsys.readouterr().err
    assert case.state() == before
    target.write_bytes(kept)

    assert cli.main(command) == 0
    assert target.read_bytes() == kept
    for event_type in ("REPORTED", "NEXT_RESEARCH"):
        assert len(case.a.query_events(filters={"event_type": event_type})) == 1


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
    ("column", "value"),
    [
        *COLUMNS.items(),
        *ENVELOPE.items(),
        ("event_id", "another-event"),
        ("event_timestamp_utc", EVALUATED),
    ],
)
def test_each_outcome_event_field_is_checked(
    published: tuple[Case, FrozenBundle13], column: str, value: Any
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
    ("column", "value"),
    [
        *(item for item in COLUMNS.items() if item[0] != "spec_hash"),
        *ENVELOPE.items(),
        ("event_id", "another-event"),
    ],
)
def test_each_frozen_event_field_is_checked(
    published: tuple[Case, FrozenBundle13], column: str, value: Any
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
