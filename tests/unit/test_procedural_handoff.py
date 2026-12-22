"""Derive only eligible replay and controller lessons from the Zone A ledger."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from core.contracts import ZoneId, canonical_json_hash
from core.exceptions import AppendOnlyViolationError
from registry.ledger import AppendOnlyLedger
from research.diagnosis.procedural_handoff import (
    ProceduralHandoffError,
    derive_impl_defect_lessons,
)


def test_derivation_uses_only_development_verdict_queries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger = AppendOnlyLedger(tmp_path / "research.sqlite", ZoneId.ZONE_A)
    ledger.initialize()
    for index in range(4):
        stage = 4 if index == 3 else 0
        key = f"r{index + 1}"
        scope = {"campaign_id": "c1", "stage": stage, "card_id": "card_a", "card_version": 1}
        ledger.insert_record("runs", {**scope, "run_id": key, "spec_hash": "s1", "attempt": 1})
        ledger.insert_record(
            "verdicts",
            {
                **scope,
                "run_id": key,
                "verdict_id": f"v{index + 1}",
                "execution_status": "INVALID",
                "failure_tags_json": ["IMPL_DEFECT"],
                "payload_json": {"uncertainty": {"failure": "diagnostic"}},
            },
        )
    expected = tuple(
        "lesson_"
        + canonical_json_hash({"campaign_id": "c1", "version": "card_a:v1", "verdict": f"v{i}"})
        for i in range(1, 4)
    )
    query = ledger.query_events
    verdict_reads = []

    def capture(**kwargs: Any) -> list[dict[str, Any]]:
        if kwargs.get("table") == "verdicts":
            verdict_reads.append(kwargs["filters"])
        return query(**kwargs)

    monkeypatch.setattr(ledger, "query_events", capture)
    assert derive_impl_defect_lessons(ledger, "c1") == expected
    assert verdict_reads == [{"campaign_id": "c1", "stage": stage} for stage in range(4)]
    assert derive_impl_defect_lessons(ledger, "c1") == ()
    for row in ledger.query_events(table="lessons"):
        assert set(json.loads(row["payload_json"])) == {
            "lesson_id",
            "learning_kind",
            "type",
            "source_runs",
            "hypothesis_version",
            "scope",
            "failed_prediction",
            "failure_tags",
            "supported_competing_explanation",
            "next_test",
            "claim_type",
            "status",
            "expiry",
            "schema_version",
        }


@pytest.mark.parametrize("campaign", [" c1", "c1 ", "", "OOS_c1", "c?1"])
def test_handoff_refuses_invalid_campaign(tmp_path: Path, campaign: str) -> None:
    ledger = AppendOnlyLedger(tmp_path / "research.sqlite", ZoneId.ZONE_A)
    ledger.initialize()
    with pytest.raises(ProceduralHandoffError) as exc:
        derive_impl_defect_lessons(ledger, campaign)
    assert exc.value.code == "H_CAMPAIGN"
    assert ledger.query_events(table="lessons") == []


def _seed_verdict(ledger: AppendOnlyLedger, *, run_campaign: str = "c1", **changes: Any) -> None:
    scope = {"stage": 0, "card_id": "card_a", "card_version": 1}
    ledger.insert_record(
        "runs",
        {
            **scope,
            "campaign_id": run_campaign,
            "run_id": "r1",
            "spec_hash": "s1",
            "attempt": 1,
        },
    )
    ledger.insert_record(
        "verdicts",
        {
            **scope,
            "campaign_id": "c1",
            "run_id": "r1",
            "verdict_id": "v1",
            "execution_status": "INVALID",
            "failure_tags_json": ["IMPL_DEFECT"],
            **changes,
        },
    )


@pytest.mark.parametrize("case", ["superseded", "data_gap", "valid", "existing", "cited"])
def test_handoff_ignores_ineligible_verdicts_and_existing_lessons(
    tmp_path: Path, case: str
) -> None:
    ledger = AppendOnlyLedger(tmp_path / "research.sqlite", ZoneId.ZONE_A)
    ledger.initialize()
    change: dict[str, Any] = {}
    if case == "data_gap":
        change["failure_tags_json"] = ["IMPL_DEFECT", "DATA_GAP"]
    elif case == "valid":
        change["execution_status"] = "VALID"
    _seed_verdict(ledger, **change)
    if case == "superseded":
        ledger.insert_record(
            "verdicts",
            {
                "verdict_id": "v2",
                "run_id": "r1",
                "campaign_id": "c1",
                "stage": 0,
                "execution_status": "VALID",
                "supersedes_verdict_id": "v1",
            },
        )
    if case in {"existing", "cited"}:
        expected = "lesson_" + canonical_json_hash(
            {"campaign_id": "c1", "version": "card_a:v1", "verdict": "v1"}
        )
        ledger.insert_record(
            "lessons",
            {
                "lesson_id": expected if case == "existing" else "l1",
                "learning_kind": "PROCEDURAL",
                "lesson_type": "IMPL_DEFECT",
                "hypothesis_version": "card_a:v1",
                "scope_json": {},
                "source_runs_json": [] if case == "existing" else ["r1"],
                "status": "ACTIVE",
            },
        )
    before = ledger.query_events(table="lessons")
    assert derive_impl_defect_lessons(ledger, "c1") == ()
    assert ledger.query_events(table="lessons") == before


@pytest.mark.parametrize("code", ["H_PROVENANCE", "H_VERDICT_SHAPE", "H_LESSON_CONFLICT"])
def test_handoff_rejects_bad_provenance_and_storage_conflicts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    ledger = AppendOnlyLedger(tmp_path / "research.sqlite", ZoneId.ZONE_A)
    ledger.initialize()
    _seed_verdict(ledger, run_campaign="c2" if code == "H_PROVENANCE" else "c1")
    if code == "H_VERDICT_SHAPE":
        query = ledger.query_events

        def bad_verdict(**kwargs: Any) -> list[dict[str, Any]]:
            rows = query(**kwargs)
            if kwargs.get("table") == "verdicts":
                return [{**row, "failure_tags_json": "[7]"} for row in rows]
            return rows

        monkeypatch.setattr(ledger, "query_events", bad_verdict)
    if code == "H_LESSON_CONFLICT":

        def fail(*args: Any, **kwargs: Any) -> int:
            raise AppendOnlyViolationError("record conflict")

        monkeypatch.setattr(ledger, "insert_record", fail)
    with pytest.raises(ProceduralHandoffError) as exc:
        derive_impl_defect_lessons(ledger, "c1")
    assert exc.value.code == code
    with closing(sqlite3.connect(ledger.db_path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM lessons").fetchone() == (0,)
