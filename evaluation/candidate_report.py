"""Candidate Report generator: the Own terminal artifact (T2_03, 03 §6.3, UD-03).

The report is a Markdown file plus a JSON sidecar. After it is written the ledger records
``REPORTED`` and ``NEXT_RESEARCH``; nothing else follows (no shadow, pilot or export state).
"""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from jinja2 import Environment, StrictUndefined

from core.contracts import EvidenceClass, OwnLifecycleState, canonical_json_hash
from core.exceptions import PolicyViolationError, SchemaValidationError
from core.schemas import HypothesisCard, LedgerEvent
from evaluation.freeze import FREEZE_ACTOR, FREEZE_POLICY_VERSION, FrozenBundle13, bundle_hash
from registry.ledger import AppendOnlyLedger

__all__ = ["HISTORICAL_PASS_BANNER", "REQUIRED_REPORT_FIELDS", "build_candidate_report"]

REQUIRED_REPORT_FIELDS: tuple[str, ...] = (
    "card_and_lineage",
    "code_and_spec_hash",
    "parameters",
    "data_dependencies_and_pit",
    "execution_mode_and_cost_assumptions",
    "is_and_oos_results_with_evidence_class",
    "performance_index_metrics",
    "yearly_and_stress_episode_table",
    "exposures_and_factor_betas",
    "hedge_leg_margin_constraints",
    "sizing_overlay",
    "reproduction_and_parity",
    "known_limitations",
)
HISTORICAL_PASS_BANNER: Final = "HISTORICAL_PASS (NOT INDEPENDENT_OOS)"
_MAX_EVENTS: Final = 100_000
# Items the caller supplies in ``risk_items`` under the report field's own name.
_RISK_FIELDS: Final = (
    "performance_index_metrics",
    "yearly_and_stress_episode_table",
    "exposures_and_factor_betas",
    "hedge_leg_margin_constraints",
    "sizing_overlay",
    "known_limitations",
)


def _present(value: object) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (dict, list, tuple, set)):
        return bool(value)
    return True


def _pretty(value: object) -> str:
    return json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False)


def _lifecycle_rows(
    ledger: AppendOnlyLedger, event_type: str, card_id: str
) -> list[dict[str, Any]]:
    rows = ledger.query_events(filters={"event_type": event_type}, limit=_MAX_EVENTS)
    return [row for row in rows if json.loads(row["payload_json"]).get("card_id") == card_id]


def _sections(
    *,
    card: HypothesisCard,
    bundle: FrozenBundle13,
    is_summary: dict[str, Any],
    oos_release: dict[str, Any],
    evidence_class: EvidenceClass,
    risk_items: dict[str, Any],
    parity_report: dict[str, Any] | None,
) -> dict[str, Any]:
    supplied_data = risk_items.get("data_dependencies_and_pit")
    sections: dict[str, Any] = {
        "card_and_lineage": {
            "card_id": card.card_id,
            "version": card.version,
            "root_id": card.root_id,
            "parents": card.parents or "NONE",
            "cycle_id": card.cycle_id or "NONE",
            "mechanism_claim": card.mechanism_claim,
            "primary_estimand": card.primary_estimand,
            "falsification": card.falsification,
        },
        "code_and_spec_hash": {
            "spec_hash": bundle.spec_hash,
            "code_hash": bundle.code_hash,
            "feature_pipeline_hash": bundle.feature_pipeline_hash,
            "frozen_bundle_hash": bundle_hash(bundle),
            "frozen_at_utc": bundle.frozen_at_utc,
            "approved_by_human": bundle.approved_by_human,
        },
        "parameters": bundle.parameters,
        "data_dependencies_and_pit": supplied_data
        if _present(supplied_data)
        else [dict(item) for item in card.data_requirements],
        "execution_mode_and_cost_assumptions": bundle.costs_and_fill_policy,
        "is_and_oos_results_with_evidence_class": (
            {"is": is_summary, "oos": oos_release, "evidence_class": evidence_class.value}
            if _present(is_summary) and _present(oos_release)
            else None
        ),
        "reproduction_and_parity": parity_report
        if _present(parity_report)
        else (risk_items.get("reproduction_and_parity") or "UNKNOWN"),
    }
    for name in _RISK_FIELDS:
        sections[name] = risk_items.get(name)
    return sections


def build_candidate_report(
    *,
    card: HypothesisCard,
    frozen_bundle: FrozenBundle13,
    is_summary: dict[str, Any],
    oos_release: dict[str, Any],
    evidence_class: EvidenceClass,
    risk_items: dict[str, Any],
    parity_report: dict[str, Any] | None,
    template_path: Path,
    out_md_path: Path,
    ledger: AppendOnlyLedger,
) -> Path:
    """03 §6.3 모든 필수 항목 검증 후 Markdown/JSON Candidate Report 출력 및 REPORTED -> NEXT_RESEARCH 기록."""
    if evidence_class is EvidenceClass.NOT_EVALUATED or not isinstance(
        evidence_class, EvidenceClass
    ):
        raise PolicyViolationError("a Candidate Report requires an evaluated OOS evidence class")
    digest = bundle_hash(frozen_bundle)
    ready = [
        row
        for row in _lifecycle_rows(ledger, OwnLifecycleState.LIVE_PILOT_READY.value, card.card_id)
        if json.loads(row["payload_json"]).get("bundle_hash") == digest
    ]
    if len(ready) != 1 or frozen_bundle.spec_hash != canonical_json_hash(card):
        raise PolicyViolationError("the card has no recorded LIVE_PILOT_READY outcome")
    ready_payload = json.loads(ready[0]["payload_json"])
    if ready_payload.get("evidence_class") != evidence_class.value:
        raise PolicyViolationError("evidence_class differs from the recorded OOS outcome")
    if _lifecycle_rows(ledger, OwnLifecycleState.REPORTED.value, card.card_id):
        raise PolicyViolationError("the Candidate Report of this card is already recorded")

    sections = _sections(
        card=card,
        bundle=frozen_bundle,
        is_summary=is_summary,
        oos_release=oos_release,
        evidence_class=evidence_class,
        risk_items=risk_items,
        parity_report=parity_report,
    )
    missing = [name for name in REQUIRED_REPORT_FIELDS if not _present(sections.get(name))]
    if missing:
        raise SchemaValidationError(
            "Candidate Report is missing required fields (use an explicit UNKNOWN or NONE): "
            + ", ".join(missing)
        )

    environment = Environment(
        undefined=StrictUndefined, keep_trailing_newline=True, autoescape=False
    )
    environment.filters["pretty"] = _pretty
    template = environment.from_string(Path(template_path).read_text(encoding="utf-8"))
    context = {
        "card_id": card.card_id,
        "evidence_class": evidence_class.value,
        "historical_pass": evidence_class is EvidenceClass.HISTORICAL_PASS,
        "historical_pass_banner": HISTORICAL_PASS_BANNER,
        "fields": REQUIRED_REPORT_FIELDS,
        "sections": sections,
    }
    rendered = template.render(**context)
    absent = [name for name in REQUIRED_REPORT_FIELDS if f"## {name}" not in rendered]
    if absent or (
        evidence_class is EvidenceClass.HISTORICAL_PASS and HISTORICAL_PASS_BANNER not in rendered
    ):
        raise SchemaValidationError(
            "the report template omits required sections or the evidence banner: "
            + ", ".join(absent or ["historical_pass_banner"])
        )

    out = Path(out_md_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    sidecar = out.with_suffix(".json")
    sidecar_text = json.dumps(
        {
            "card_id": card.card_id,
            "evidence_class": evidence_class.value,
            "lifecycle": [OwnLifecycleState.REPORTED.value, OwnLifecycleState.NEXT_RESEARCH.value],
            "frozen_bundle": asdict(frozen_bundle),
            "sections": sections,
        },
        indent=2,
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
    )
    out.write_text(rendered, encoding="utf-8")
    sidecar.write_text(sidecar_text, encoding="utf-8")

    report_hash = canonical_json_hash({"markdown": rendered, "json": sidecar_text})
    for state in (OwnLifecycleState.REPORTED, OwnLifecycleState.NEXT_RESEARCH):
        key = f"own_report:{card.card_id}:{state.value}"
        payload: dict[str, Any] = {
            "card_id": card.card_id,
            "cohort_id": ready_payload["cohort_id"],
            "to_state": state.value,
            "evidence_class": evidence_class.value,
            "bundle_hash": digest,
            "report_path": str(out),
            "report_sha256": report_hash,
        }
        ledger.append_event(
            LedgerEvent.model_validate(
                {
                    "event_id": key,
                    "event_type": state.value,
                    "timestamp": _now(),
                    "actor": FREEZE_ACTOR,
                    "node_id": card.card_id,
                    "campaign_id": ready[0]["campaign_id"],
                    "silo": ready[0]["silo"],
                    "spec_hash": frozen_bundle.spec_hash,
                    "policy_version": FREEZE_POLICY_VERSION,
                    "visibility": "LOCAL",
                    "correlation_id": ready_payload["cohort_id"],
                    "idempotency_key": key,
                    "payload": payload,
                }
            )
        )
    return out


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
