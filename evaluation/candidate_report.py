"""Candidate Report generator: the Own terminal artifact (T2_03, 03 §6.3, UD-03).

Everything in the report comes from verified records: the freeze snapshot, the sealed Stage 3
evidence, and the OOS projection the Zone B Release Filter recorded (re-verified here against
Zone B). Caller arguments are consistency checks and the declared risk items; a value that
contradicts a record is refused. The report is a Markdown file plus a JSON sidecar; the ledger
then records ``REPORTED`` and ``NEXT_RESEARCH`` and nothing follows (no shadow, pilot, export).
"""

from __future__ import annotations

import json
import math
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from jinja2 import Environment, StrictUndefined

from core.contracts import EvidenceClass, OwnLifecycleState, canonical_json_hash
from core.exceptions import AppendOnlyViolationError, PolicyViolationError, SchemaValidationError
from core.schemas import HypothesisCard, LedgerEvent
from evaluation.freeze import (
    FREEZE_ACTOR,
    FREEZE_POLICY_VERSION,
    FreezeApprovalError,
    FreezeChain,
    FrozenBundle13,
    bundle_hash,
    bundle_plain,
    validate_cost_policy,
)
from registry.ledger import AppendOnlyLedger
from research.hypothesis.registration import compute_spec_hash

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
_EXPLICIT: Final = frozenset({"UNKNOWN", "NONE"})
_PERFORMANCE_KEYS: Final = ("max_drawdown", "calmar", "sharpe", "es", "recovery_period")
# Report metric -> the Stage 3 verdict metric it must equal when one is recorded.
_RECORDED_IS_METRIC: Final = {
    "max_drawdown": "max_drawdown",
    "calmar": "net_calmar",
    "sharpe": "net_sharpe",
}


def _fail(message: str) -> SchemaValidationError:
    return SchemaValidationError(message)


def _real(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _explicit(value: object) -> bool:
    return isinstance(value, str) and value in _EXPLICIT


def _number_or_unknown(value: object, label: str) -> None:
    if value != "UNKNOWN" and not _real(value):
        raise _fail(f"{label} must be a finite number or an explicit UNKNOWN")


def _performance(items: object, recorded: dict[str, Any]) -> None:
    label = "performance_index_metrics"
    if not isinstance(items, dict) or set(items) != set(_PERFORMANCE_KEYS):
        raise _fail(f"{label} must hold exactly {', '.join(_PERFORMANCE_KEYS)}")
    for key in _PERFORMANCE_KEYS:
        _number_or_unknown(items[key], f"{label}.{key}")
    drawdown = items["max_drawdown"]
    if _real(drawdown) and not -1.0 <= drawdown <= 0.0:
        raise _fail(f"{label}.max_drawdown must lie in [-1, 0]")
    recovery = items["recovery_period"]
    if _real(recovery) and recovery < 0:
        raise _fail(f"{label}.recovery_period must be non-negative")
    for key, metric in _RECORDED_IS_METRIC.items():
        stored = recorded.get(metric)
        if _real(stored) != _real(items[key]) or (_real(stored) and stored != items[key]):
            raise _fail(f"{label}.{key} must equal the recorded Stage 3 value or be UNKNOWN")


def _yearly(items: object) -> None:
    label = "yearly_and_stress_episode_table"
    if not isinstance(items, dict) or set(items) != {"yearly", "stress_episodes"}:
        raise _fail(f"{label} must hold yearly and stress_episodes")
    yearly, episodes = items["yearly"], items["stress_episodes"]
    if yearly != "UNKNOWN" and (
        not isinstance(yearly, dict)
        or not yearly
        or any(not (_text(y) and len(y) == 4 and y.isdigit()) for y in yearly)
        or any(not _real(v) for v in yearly.values())
    ):
        raise _fail(f"{label}.yearly must map years to finite returns or be UNKNOWN")
    if not _explicit(episodes) and (
        not isinstance(episodes, list)
        or not episodes
        or any(
            not isinstance(e, dict)
            or set(e) != {"episode", "return"}
            or not _text(e["episode"])
            or not _real(e["return"])
            for e in episodes
        )
    ):
        raise _fail(f"{label}.stress_episodes must list episode returns or be UNKNOWN or NONE")


def _exposures(items: object) -> None:
    label = "exposures_and_factor_betas"
    if not isinstance(items, dict) or set(items) != {"gross", "net", "factor_beta"}:
        raise _fail(f"{label} must hold gross, net and factor_beta")
    gross, net, beta = items["gross"], items["net"], items["factor_beta"]
    _number_or_unknown(gross, f"{label}.gross")
    _number_or_unknown(net, f"{label}.net")
    if _real(gross) and gross < 0:
        raise _fail(f"{label}.gross must be non-negative")
    if _real(gross) and _real(net) and abs(net) > gross:
        raise _fail(f"{label}.net cannot exceed gross exposure")
    if beta != "UNKNOWN" and (
        not isinstance(beta, dict) or not beta or any(not _real(v) for v in beta.values())
    ):
        raise _fail(f"{label}.factor_beta must map factors to finite betas or be UNKNOWN")


def _constraints(items: object) -> None:
    label = "hedge_leg_margin_constraints"
    if _explicit(items):
        return
    if (
        not isinstance(items, dict)
        or set(items) != {"hedge", "legs", "margin"}
        or any(not (_text(v) or _real(v)) for v in items.values())
    ):
        raise _fail(f"{label} must be UNKNOWN, NONE or state hedge, legs and margin")


def _overlay(items: object) -> None:
    if _explicit(items):
        return
    if not isinstance(items, dict) or not _text(items.get("name")):
        raise _fail("sizing_overlay must be UNKNOWN, NONE or a named overlay")


def _limitations(items: object) -> None:
    if not isinstance(items, list) or not items or not all(_text(item) for item in items):
        raise _fail("known_limitations must list non-blank statements (NONE if there are none)")


def _data_dependencies(card: HypothesisCard) -> list[dict[str, Any]]:
    items = [dict(item) for item in card.data_requirements]
    if not items or any(
        not _text(i.get("dataset")) or not _text(i.get("availability_status")) for i in items
    ):
        raise _fail("data_dependencies_and_pit needs a dataset and availability_status per entry")
    return items


def _parity(parity: dict[str, Any] | None) -> dict[str, Any]:
    if parity is None:
        return {"batch_vs_streaming_parity": "UNKNOWN"}
    if (
        not isinstance(parity, dict)
        or not _text(parity.get("method"))
        or not _text(parity.get("result"))
    ):
        raise _fail("reproduction_and_parity needs a method and a result")
    return dict(parity)


def _pretty(value: object) -> str:
    return json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False)


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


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
    zone_b_ledger: AppendOnlyLedger | None = None,
) -> Path:
    """03 §6.3 모든 필수 항목 검증 후 Markdown/JSON Candidate Report 출력 및 REPORTED -> NEXT_RESEARCH 기록."""
    if zone_b_ledger is None:
        raise PolicyViolationError("a Candidate Report is verified against the Zone B ledger")
    chain = FreezeChain(ledger, zone_b_ledger)
    verified, outcome = chain.verify_outcome(frozen_bundle)
    if (
        verified.card_id != card.card_id
        or frozen_bundle.spec_hash != compute_spec_hash(card)
        or frozen_bundle.feature_pipeline_hash
        != canonical_json_hash({"data_requirements": [dict(i) for i in card.data_requirements]})
    ):
        raise PolicyViolationError("the card is not the frozen candidate")
    if outcome["to_state"] != OwnLifecycleState.LIVE_PILOT_READY.value:
        raise PolicyViolationError("the card has no recorded LIVE_PILOT_READY outcome")
    stored_class = EvidenceClass(outcome["evidence_class"])
    if (
        not isinstance(evidence_class, EvidenceClass)
        or evidence_class is not stored_class
        or stored_class is EvidenceClass.NOT_EVALUATED
        or stored_class is not chain.authoritative_class(verified.cohort_id, verified.policy_hash)
    ):
        raise PolicyViolationError("evidence_class differs from the recorded OOS outcome")
    if oos_release != outcome["release"]:
        raise PolicyViolationError("oos_release is not the recorded Zone B release projection")
    if is_summary != verified.is_evidence:
        raise PolicyViolationError("is_summary is not the recorded Stage 3 evidence")
    if chain.events_for_card(OwnLifecycleState.REPORTED.value, card.card_id):
        raise PolicyViolationError("the Candidate Report of this card is already recorded")
    try:
        validate_cost_policy(frozen_bundle.costs_and_fill_policy)
    except FreezeApprovalError as exc:
        raise _fail(f"execution_mode_and_cost_assumptions invalid: {exc}") from None

    items = risk_items if isinstance(risk_items, dict) else {}
    missing = [
        name
        for name in (
            "performance_index_metrics",
            "yearly_and_stress_episode_table",
            "exposures_and_factor_betas",
            "hedge_leg_margin_constraints",
            "sizing_overlay",
            "known_limitations",
        )
        if name not in items or items[name] is None
    ]
    if missing:
        raise _fail("Candidate Report is missing required fields: " + ", ".join(missing))
    _performance(items["performance_index_metrics"], dict(verified.is_evidence["metrics"]))
    _yearly(items["yearly_and_stress_episode_table"])
    _exposures(items["exposures_and_factor_betas"])
    _constraints(items["hedge_leg_margin_constraints"])
    _overlay(items["sizing_overlay"])
    _limitations(items["known_limitations"])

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
            "spec_hash": frozen_bundle.spec_hash,
            "code_hash": frozen_bundle.code_hash,
            "feature_pipeline_hash": frozen_bundle.feature_pipeline_hash,
            "frozen_bundle_hash": bundle_hash(frozen_bundle),
            "frozen_at_utc": frozen_bundle.frozen_at_utc,
            "approved_by_human": frozen_bundle.approved_by_human,
        },
        "parameters": bundle_plain(frozen_bundle)["parameters"],
        "data_dependencies_and_pit": _data_dependencies(card),
        "execution_mode_and_cost_assumptions": bundle_plain(frozen_bundle)["costs_and_fill_policy"],
        "is_and_oos_results_with_evidence_class": {
            "evidence_class": stored_class.value,
            "is": verified.is_evidence,
            "oos": outcome["release"],
            "selection_bias_correction": {
                "adjustment": frozen_bundle.family_and_trials["adjustment"],
                "test_count": frozen_bundle.family_and_trials["test_count"],
                "candidate_ids": list(frozen_bundle.family_and_trials["candidate_ids"]),
            },
        },
        "performance_index_metrics": items["performance_index_metrics"],
        "yearly_and_stress_episode_table": items["yearly_and_stress_episode_table"],
        "exposures_and_factor_betas": items["exposures_and_factor_betas"],
        "hedge_leg_margin_constraints": items["hedge_leg_margin_constraints"],
        "sizing_overlay": items["sizing_overlay"],
        "reproduction_and_parity": {
            "parity": _parity(parity_report),
            "environment": bundle_plain(frozen_bundle)["seed_and_env"],
        },
        "known_limitations": items["known_limitations"],
    }

    environment = Environment(
        undefined=StrictUndefined, keep_trailing_newline=True, autoescape=False
    )
    environment.filters["pretty"] = _pretty
    template = environment.from_string(Path(template_path).read_text(encoding="utf-8"))
    historical = stored_class is EvidenceClass.HISTORICAL_PASS
    rendered = template.render(
        card_id=card.card_id,
        evidence_class=stored_class.value,
        historical_pass=historical,
        historical_pass_banner=HISTORICAL_PASS_BANNER,
        fields=REQUIRED_REPORT_FIELDS,
        sections=sections,
    )
    _check_rendering(rendered, sections, historical)

    sidecar_text = json.dumps(
        {
            "card_id": card.card_id,
            "evidence_class": stored_class.value,
            "lifecycle": [OwnLifecycleState.REPORTED.value, OwnLifecycleState.NEXT_RESEARCH.value],
            "frozen_bundle": bundle_plain(frozen_bundle),
            "sections": sections,
        },
        indent=2,
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
    )
    out = Path(out_md_path)
    sidecar = out.with_suffix(".json")
    if out.suffix != ".md" or out == sidecar:
        raise PolicyViolationError("the report path must be a distinct .md file")
    if out.exists() or sidecar.exists():
        raise PolicyViolationError("a report is never overwritten")
    out.parent.mkdir(parents=True, exist_ok=True)
    report_hash = canonical_json_hash({"markdown": rendered, "json": sidecar_text})
    published: list[Path] = []
    try:
        for target, content in ((out, rendered), (sidecar, sidecar_text)):
            staged = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
            try:
                staged.write_text(content, encoding="utf-8")
                os.link(staged, target)  # fails if the target exists: no clobbering
                published.append(target)
            finally:
                staged.unlink(missing_ok=True)
        for state in (OwnLifecycleState.REPORTED, OwnLifecycleState.NEXT_RESEARCH):
            key = f"own_report:{card.card_id}:{state.value}"
            try:
                ledger.append_event(
                    LedgerEvent.model_validate(
                        {
                            "event_id": key,
                            "event_type": state.value,
                            "timestamp": _now(),
                            "actor": FREEZE_ACTOR,
                            "node_id": card.card_id,
                            "campaign_id": verified.campaign_id,
                            "silo": verified.silo,
                            "spec_hash": frozen_bundle.spec_hash,
                            "policy_version": FREEZE_POLICY_VERSION,
                            "visibility": "LOCAL",
                            "correlation_id": verified.cohort_id,
                            "idempotency_key": key,
                            "payload": {
                                "card_id": card.card_id,
                                "cohort_id": verified.cohort_id,
                                "to_state": state.value,
                                "evidence_class": stored_class.value,
                                "bundle_hash": bundle_hash(frozen_bundle),
                                "report_path": out.name,
                                "report_sha256": report_hash,
                            },
                        }
                    )
                )
            except AppendOnlyViolationError:
                raise PolicyViolationError("the Candidate Report is already recorded") from None
    except BaseException:
        if not chain.events_for_card(OwnLifecycleState.REPORTED.value, card.card_id):
            for path in published:
                path.unlink(missing_ok=True)
        raise
    return out


def _check_rendering(rendered: str, sections: dict[str, Any], historical: bool) -> None:
    """Every section heading appears once, in order, followed by its own validated content."""
    positions: list[int] = []
    cursor = 0
    for name in REQUIRED_REPORT_FIELDS:
        heading = f"\n## {name}\n"
        at = rendered.find(heading, cursor)
        if at < 0:
            raise _fail(f"the report template omits the section {name}")
        positions.append(at)
        cursor = at + len(heading)
    ends = [*positions[1:], len(rendered)]
    for name, start, end in zip(REQUIRED_REPORT_FIELDS, positions, ends, strict=True):
        if _pretty(sections[name]) not in rendered[start:end]:
            raise _fail(f"the report template does not render the content of {name}")
    if historical and not 0 <= rendered.find(HISTORICAL_PASS_BANNER) < positions[0]:
        raise _fail("the HISTORICAL_PASS warning must precede the report sections")
    if not historical and "NOT INDEPENDENT_OOS" in rendered:
        raise _fail("an independent report must not carry the historical warning")
