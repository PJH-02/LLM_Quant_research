"""Compute descriptive campaign metrics from the pre-OOS Zone A ledger."""

from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from typing import Any

from core.contracts import ZoneId, canonical_json_hash
from core.exceptions import ZoneAccessDeniedError
from registry.ledger import AppendOnlyLedger

_ARM = ("route", "operator", "model_manifest", "skill_version", "context_mode")
_Row = dict[str, Any]
_CardKey = tuple[str, int]


def _development(payload: str) -> str:
    """SQL predicate so the result iterator only receives Dev rows.

    Legacy rows inherit the verified ledger zone. Reject explicit incompatible
    metadata at any supported scope/window level, even if another tag says IS.
    """
    prefixes = (
        "$",
        "$.evidence_scope",
        "$.scope",
        "$.window",
        "$.data_window",
        "$.evidence_scope.window",
        "$.evidence_scope.data_window",
        "$.scope.data_window",
    )
    tests = []
    for path in prefixes:
        for field in (
            "zone",
            "zone_label",
            "window",
            "logical_window",
            "evaluation_window",
            "partition",
        ):
            value = f"coalesce(upper(replace(trim(json_extract({payload}, '{path}.{field}')), '-', '_')), '')"
            tests.append(
                f"{value} NOT IN ('ZONE_B', 'ZONE_C', 'OOS', 'PROSPECTIVE', 'INDEPENDENT_OOS', 'HISTORICAL_PASS') "
                f"AND {value} NOT GLOB 'OOS_*' AND {value} NOT GLOB 'PROSPECTIVE_*'"
            )
        tests.append(f"coalesce(json_extract({payload}, '{path}.stage'), 0) <= 3")
        tests.append(f"coalesce(json_extract({payload}, '{path}.prospective'), 0) != 1")
    return " AND ".join(tests)


def _payload(row: _Row) -> _Row:
    value: _Row = json.loads(row["payload_json"])
    return value


def _measured_cost(value: object, field: str) -> float | None:
    if value is None:
        return None
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or not math.isfinite(value)
        or value < 0
    ):
        raise ValueError(f"{field} must be a finite non-negative measurement")
    return float(value)


def _ratio(count: int, total: int) -> float | None:
    return count / total if total else None


def _card_key(row: _Row) -> _CardKey:
    return row["card_id"], row["card_version"]


class ProcessStatsAggregator:
    def compute_stats(self, ledger: AppendOnlyLedger, campaign_id: str) -> list[dict[str, Any]]:
        if ledger.zone is not ZoneId.ZONE_A:
            raise ZoneAccessDeniedError("process statistics require a Zone A ledger")
        with ledger._reader() as connection:
            cards = {
                (row["card_id"], row["version"]): dict(row)
                for row in connection.execute(
                    f"SELECT card_id, version, route, operator, model_manifest, skill_version, context_mode, "
                    f"CASE WHEN lifecycle_state IN ('INVALID', 'EXACT_DUPLICATE') THEN lifecycle_state "
                    f"ELSE 'GENERATED' END AS lifecycle_state, triage_class, payload_json "
                    f"FROM cards WHERE campaign_id = ? AND {_development('payload_json')} ORDER BY seq_id",
                    (campaign_id,),
                )
            }
            plans: dict[str, _Row] = {}
            for row in connection.execute(
                "SELECT cycle_id, payload_json FROM cycle_plans WHERE campaign_id = ? AND status = 'COMPLETED'",
                (campaign_id,),
            ):
                plans[row["cycle_id"]] = _payload(dict(row))["cycle_plan"]
            routes = {
                canonical_json_hash(
                    {"sample": f"{cycle}:{slot['slot_idx']}", "seed": plan["seed"]}
                ): slot["route"]
                for cycle, plan in plans.items()
                for slot in plan["slots"]
            }
            events = [
                dict(row)
                for row in connection.execute(
                    f"SELECT event_type, payload_json FROM events WHERE campaign_id = ? AND zone = 'ZONE_A' "
                    f"AND event_type = 'TRIAGE_BATCH' AND {_development('payload_json')} ORDER BY seq_id",
                    (campaign_id,),
                )
            ]
            triage = {
                _card_key(decision): decision
                for event in events
                for decision in _payload(event)["decisions"]
            }
            trials: dict[_CardKey, Counter[str]] = defaultdict(Counter)
            for row in connection.execute(
                f"SELECT t.* FROM trials AS t WHERE t.campaign_id = ? AND {_development('t.payload_json')} "
                f"AND NOT EXISTS (SELECT 1 FROM runs AS r WHERE r.run_id = t.run_id "
                f"AND r.campaign_id = t.campaign_id AND (r.stage > 3 OR NOT ({_development('r.payload_json')}))) "
                f"ORDER BY t.seq_id",
                (campaign_id,),
            ):
                key = _card_key(dict(row))
                if key[0] is None or key[1] is None:
                    continue
                trials[key].update(
                    {field: row[field] for field in ("N_raw", "N_unique", "N_hypothesis")}
                )
                route = routes.get(key[0].removeprefix("card_"))
                if key not in cards and route:
                    cards[key] = {
                        "route": route,
                        "operator": None,
                        "model_manifest": None,
                        "skill_version": None,
                        "context_mode": None,
                        "lifecycle_state": "GENERATED",
                        "triage_class": _payload(dict(row)).get("triage_class"),
                        "payload_json": "{}",
                    }

            verdicts: dict[_CardKey, dict[int, _Row]] = defaultdict(dict)
            records = [
                dict(row)
                for row in connection.execute(
                    f"SELECT * FROM verdicts WHERE campaign_id = ? AND stage BETWEEN 0 AND 3 "
                    f"AND evidence_class = 'NOT_EVALUATED' AND {_development('payload_json')} ORDER BY seq_id",
                    (campaign_id,),
                )
            ]
            superseded = {row["supersedes_verdict_id"] for row in records}
            for record in records:
                if record["verdict_id"] not in superseded:
                    verdicts[_card_key(record)][record["stage"]] = record

            eda: dict[_CardKey, Counter[str]] = defaultdict(Counter)
            for row in connection.execute(
                f"SELECT card_id, card_version, status, expected_evaluated_cells FROM eda_requests "
                f"WHERE campaign_id = ? AND {_development('payload_json')}",
                (campaign_id,),
            ):
                eda_counts = eda[_card_key(dict(row))]
                eda_counts["eda_requests"] += 1
                eda_counts["eda_denied"] += int(row["status"] in {"REJECTED", "DENIED"})
                eda_counts["eda_expected_cells"] += row["expected_evaluated_cells"] or 0
            for row in connection.execute(
                f"SELECT r.card_id, r.card_version, q.evaluated_cells FROM eda_queries AS q "
                f"JOIN eda_requests AS r ON r.eda_request_id = q.eda_request_id "
                f"WHERE r.campaign_id = ? AND {_development('r.payload_json')} AND {_development('q.payload_json')} ",
                (campaign_id,),
            ):
                eda[_card_key(dict(row))]["eda_cells"] += row["evaluated_cells"] or 0

            run_costs: dict[_CardKey, dict[str, list[float]]] = defaultdict(
                lambda: defaultdict(list)
            )
            for record in connection.execute(
                f"SELECT r.card_id, r.card_version, r.payload_json, "
                f"(SELECT sum(b.cpu_sec) FROM budget_reservations AS b "
                f"WHERE b.reservation_id = r.budget_reservation_id AND b.campaign_id = r.campaign_id "
                f"AND b.event_type = 'SETTLE' AND {_development('b.payload_json')}) AS measured_cpu_sec "
                f"FROM runs AS r WHERE r.campaign_id = ? AND r.stage BETWEEN 0 AND 3 "
                f"AND {_development('r.payload_json')}",
                (campaign_id,),
            ):
                row = dict(record)
                payload = _payload(row)
                for field in ("compute_cost", "tokens", "usd_cost"):
                    value = _measured_cost(payload.get(field), field)
                    if value is None and field == "compute_cost":
                        value = _measured_cost(row["measured_cpu_sec"], "settled cpu_sec")
                    if value is not None:
                        run_costs[_card_key(row)][field].append(value)

        arms: dict[tuple[str | None, ...], list[_CardKey]] = defaultdict(list)
        for key, row in cards.items():
            arms[tuple(row[field] for field in _ARM)].append(key)
        result = []
        for arm in sorted(arms, key=lambda values: tuple(value or "" for value in values)):
            keys = arms[arm]
            counts: Counter[str] = Counter()
            families: Counter[str] = Counter()
            cost: dict[str, list[float]] = defaultdict(list)
            for key in keys:
                row = cards[key]
                payload = _payload(row)
                decision = triage.get(key, {})
                triage_state = decision.get("next_lifecycle_state")
                duplicates = (
                    triage_state or row["lifecycle_state"]
                ) == "EXACT_DUPLICATE" or decision.get("is_exact_duplicate") is True
                # The SQL projection strips evaluation lifecycle states. Only
                # generation status or an eligible triage decision informs validity.
                valid = (
                    triage_state != "INVALID"
                    if triage_state is not None
                    else row["lifecycle_state"] == "GENERATED"
                )
                counts["exact_duplicate_cards"] += int(duplicates)
                counts["valid_cards"] += int(valid and not duplicates)
                counts["triage_passed_cards"] += int(
                    decision.get("triage_class", row["triage_class"])
                    in {"READY", "PROBE_REQUIRED", "REPLICATION"},
                )
                counts["similar_link_cards"] += int(payload.get("similar_link") is True)
                cell = payload.get("card", payload).get("map_cell") or {}
                family = cell.get("mechanism_family")
                if isinstance(family, str) and family:
                    families[family] += 1
                counts.update(eda[key])
                counts.update(trials[key])
                for field, costs in run_costs[key].items():
                    cost[field].extend(costs)
                diagnostic: bool | None = None
                implementation_defect = False
                for stage, record in sorted(verdicts[key].items()):
                    counts[f"stage{stage}_evaluated"] += 1
                    counts[f"stage{stage}_survivors"] += int(
                        record["decision"] == "ADVANCE" and record["execution_status"] == "VALID",
                    )
                    flags = json.loads(record["failure_tags_json"])
                    implementation_defect |= "IMPL_DEFECT" in flags
                    report = (
                        _payload(record)
                        .get("uncertainty", {})
                        .get("mvs", {})
                        .get("checks", {})
                        .get("same_spec_placebo", {})
                    )
                    data = report.get("result") or {}
                    real, p95 = data.get("real_sharpe"), data.get("placebo_p95")
                    if (
                        report.get("status") == "DESCRIPTIVE"
                        and isinstance(real, (int, float))
                        and isinstance(p95, (int, float))
                    ):
                        diagnostic = real > p95
                counts["implementation_defects"] += int(implementation_defect)
                if diagnostic is not None:
                    counts["same_spec_comparisons"] += 1
                    counts["same_spec_passed"] += int(diagnostic)

            n = len(keys)
            stats: _Row = {
                "campaign_id": campaign_id,
                **dict(zip(_ARM, arm, strict=True)),
                "cards_generated": n,
            }
            stats["status"] = "INSUFFICIENT" if n < 30 else "SUFFICIENT"
            stats["mechanism_family_counts"] = dict(sorted(families.items()))
            for field in ("compute_cost", "tokens", "usd_cost"):
                stats[field] = math.fsum(cost[field]) if cost[field] else None
            for field in (
                "eda_requests",
                "eda_denied",
                "eda_cells",
                "eda_expected_cells",
                "N_raw",
                "N_unique",
                "N_hypothesis",
            ):
                stats[field] = counts[field]
            for metric, field in (
                ("valid_card", "valid_cards"),
                ("triage_pass", "triage_passed_cards"),
                ("exact_duplicate", "exact_duplicate_cards"),
                ("similar_link", "similar_link_cards"),
                ("implementation_defect", "implementation_defects"),
            ):
                stats[field] = counts[field]
                stats[metric + "_ratio"] = _ratio(counts[field], n)
            for stage in range(4):
                prefix = f"stage{stage}"
                survivors = counts[prefix + "_survivors"]
                evaluated = counts[prefix + "_evaluated"]
                stats[prefix + "_survivors"] = survivors
                stats[prefix + "_evaluated"] = evaluated
                stats[prefix + "_pass_rate"] = _ratio(survivors, evaluated)
            stats["same_spec_comparisons"] = counts["same_spec_comparisons"]
            stats["same_spec_pass_rate"] = _ratio(
                counts["same_spec_passed"], counts["same_spec_comparisons"]
            )
            result.append(stats)
        return result
