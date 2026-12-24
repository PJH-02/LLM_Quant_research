"""Every rule the host enforces on an LLM artifact is stated in the prompt that asks for it.

For each stage the compiled prompt (the text sent on CLI stdin) is captured and checked against
the constants of the real validator, and an artifact that follows only the stated rules is
passed through that validator.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import pytest
from jsonschema import Draft202012Validator  # type: ignore[import-untyped]

from core.cli_adapters import CliInvocationResult, sha256_hex
from core.contracts import (
    CliProvider,
    EvidenceStatus,
    ExecutionStatus,
    JobStatus,
    LessonType,
    OwnLifecycleState,
    TriageClass,
    VerdictDecision,
)
from core.host_memory import plan_memory
from core.schemas import EDARequest, HypothesisCard, VerdictRecord
from evaluation.sandbox.leakage_checks import LEAKAGE_ATOL
from evaluation.simulator import SUPPORTED_ORDER_TYPES
from research.cycle import cli
from research.cycle.autopsy import _STATUS_RULE, ArtifactRejectedError, stage_reached
from research.cycle.controller import (
    _BAR_COLUMNS,
    _EDA_DEFINITION,
    _MAX_SETTLEMENT_DELAY,
    _OFFLINE_FORECAST_SOURCE,
    FORECAST_ENTRY,
    ORDERS_ENTRY,
    CycleController,
    _Implementation,
    _item,
)
from research.hypothesis import card_validator, triage
from research.hypothesis.card_validator import card_artifact_schema, validate_hypothesis_card
from research.hypothesis.registration import RefinementLimitExceededError
from research.observation import eda_runner
from research.observation.cross_eda import _COMPARISON, _NULL_TEST, _OPERATORS, _PERCENTILES
from research.requirements import REQUIREMENTS_HEADER

ROOT = Path(__file__).resolve().parents[2]
MANDATE = ROOT / "policies/mandates/crypto_evrl_lite_c1.yaml"
OBSERVATION = _item("obs-1", "OBSERVATION", {"value": 1.0})
Reply = dict[str, Any] | Callable[[str], dict[str, Any]]


def _controller(tmp_path: Path) -> CycleController:
    controller = cli.build_controller(
        MANDATE,
        tmp_path / "zone_a.sqlite",
        offline_fixture=True,
        memory=plan_memory("parallel", 16.0),
    )
    controller._unified_contract = True  # the production contract, on synthetic bars
    return controller


def _script(
    monkeypatch: pytest.MonkeyPatch, replies: dict[str, Reply], status: str = "OK"
) -> list[str]:
    """Answer each skill with ``replies`` and return the prompts exactly as the CLI got them."""
    prompts: list[str] = []

    def invoke(
        self: object, provider: CliProvider, model: str, prompt: str, **_: object
    ) -> CliInvocationResult:
        prompts.append(prompt)
        reply = replies[_job(prompt)["task_id"]]
        body = {"status": status, "artifact": reply(prompt) if callable(reply) else reply}
        output = json.dumps(body)
        digest = sha256_hex(prompt)
        return CliInvocationResult(
            provider, model, output, "", 0, 0.0, digest, sha256_hex(output), False
        )

    monkeypatch.setattr(cli._FixtureRunner, "invoke", invoke)
    return prompts


def _job(prompt: str) -> dict[str, Any]:
    contract = prompt.split("[JOB CONTRACT | controller-assigned, read-only]\n", 1)[1]
    return dict(json.JSONDecoder().raw_decode(contract)[0])


def _artifact_schema(prompt: str) -> dict[str, Any]:
    """The artifact schema of layer 6, decoded from the prompt text."""
    layer = prompt.split("=== LAYER 6: STRICT JSON OUTPUT SCHEMA", 1)[1].split("\n", 2)[2]
    return dict(json.JSONDecoder().raw_decode(layer)[0]["properties"]["artifact"])


def _rules(prompt: str) -> str:
    rules = str(_artifact_schema(prompt)["description"])
    assert rules.startswith(REQUIREMENTS_HEADER)
    return rules


def _card(**changes: Any) -> dict[str, Any]:
    """A Card written from the stated rules alone."""
    return {
        "card_id": "draft",
        "root_id": "draft",
        "silo": "CR",
        "lane": "L1",
        "profiles": ["A1"],
        "entry_mode": "KNOWLEDGE_DRIVEN",
        "representation": "TargetPositionPolicy",
        "mechanism_claim": "SPECIFIC",
        "mechanism": {"actor": "leveraged longs", "constraint": "margin"},
        "primary_estimand": {
            "target": "4h forward return",
            "horizon": "4h",
            "direction": "positive",
            "null": "zero mean",
            "metric": "net Sharpe",
            "symbols": ["SYNTH-A"],
        },
        "minimal_trade_representation": "long after a one-day rise, else flat",
        "auxiliary_predictions": [
            {
                "observable": "volume",
                "expected": "higher on signal days",
                "distinguishes_from": "CE1",
                "status": "TESTABLE",
                "basis": "bars volume",
            }
        ],
        "competing_explanations": [
            {"id": "CE1", "text": "chance", "kind": "NON_MECHANISM"},
            {"id": "CE2", "text": "beta exposure", "kind": "MECHANISM"},
        ],
        "falsification": "net Sharpe is not above zero",
        "cost_feasibility": {
            "method": "UNCONDITIONAL",
            "basis": {"period": "per trade", "capital_base": "NAV", "order_type": "TAKER"},
            "items": [
                {"name": "gross move", "value": 30, "unit": "bp", "provenance": "ASSUMPTION"},
                {"name": "cost round trip", "value": 12, "unit": "bp", "provenance": "ASSUMPTION"},
            ],
        },
        "data_requirements": [{"dataset": "bars_1m", "availability_status": "AVAILABLE"}],
        "activation_regime": "ALWAYS_ON",
        "complexity": "one rule",
        "budget_estimate": {"compute": 1},
        **changes,
    }


def _slot(route: str = "R02_R03", index: int = 1) -> dict[str, Any]:
    return {"slot_idx": index, "route": route, "effective_route": "R03", "context": []}


def _generate(
    controller: CycleController, *slots: dict[str, Any]
) -> tuple[list[HypothesisCard], list[dict[str, Any]]]:
    plan = {"cycle_id": f"{controller.mandate.campaign_id}:1", "seed": 42, "slots": list(slots)}
    return controller._generate(plan, [], [])


# ------------------------------------------------------------------------------ EDA plan
def _eda(prompt: str) -> dict[str, Any]:
    window = {"start": "2021-01-01T00:00:00Z", "end": "2021-01-01T04:00:00Z"}
    first = int(datetime.fromisoformat(window["start"]).timestamp() * 1000)
    return {
        "eda_request_id": "draft",
        "question_id": "draft",
        "research_question": "Does the return persist?",
        "dataset_ids": ["bars_1m"],
        "window": {**window, "zone_label": "DISCOVERY"},
        "time_alignment": {
            "event_ms": first,
            "available_ms": first + 59_999,
            "decision_ms": first + 59_999,
            "execution_ms": first + 60_000,
            "horizon_bars": 60,
        },
        "operation": "scan_response",
        "variables": ["close", "return"],
        "conditions": ["close > 0"],
        "statistic": "mean_return",
        "expected_direction": "positive",
        "competing_result": "zero",
        "expected_evaluated_cells": 1,
        "information_value": "baseline",
    }


def test_eda_prompt_states_every_rule_and_a_request_following_them_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = _controller(tmp_path)
    prompts = _script(
        monkeypatch,
        {"eda_plan": _eda, "eda_interpret": {"finding": "flat", "next_action": "PROPOSE_CARD"}},
    )
    results, status = controller._explore(f"{controller.mandate.campaign_id}:1", [OBSERVATION])
    assert (len(results), status) == (1, "PROPOSE_CARD")
    # The reader of a result, now and in the Card prompt, is told what was measured.
    asked = EDARequest.model_validate(_eda("")).model_dump(mode="json", include=_EDA_DEFINITION)
    assert results[0].content["request"] == asked
    assert "scan_response" in prompts[1] and "horizon_bars" in prompts[1]

    rules = _rules(prompts[0])
    window = controller._window("discovery")
    lower, upper = (datetime.fromisoformat(window[key]) for key in ("start_utc", "end_utc"))
    assert f"zone_label DISCOVERY from {lower.isoformat()} to {upper.isoformat()}" in rules
    clock = [canonical for canonical, _ in eda_runner._CLOCK_KEYS]
    assert all(key in rules for key in clock)
    assert all(name in rules for name in eda_runner.ALLOWED_OPERATIONS)
    assert all(name in rules for name in eda_runner.ALLOWED_STATISTICS)
    assert "bars_1m has close, high, low, open, return, volume" in rules
    assert "funding has funding_rate" in rules
    assert "open_interest" not in rules  # allowed by the mandate, but there is nothing to read
    assert " ".join(_OPERATORS) in rules
    for name, count in {**eda_runner._MAX_DATASETS, **eda_runner._ARITY}.items():
        assert f"{name} {count}" in rules
    options = ("horizon_bars", "window_bars", "max_lag", "left_symbol", "right_symbol")
    assert all(option in rules for option in options)
    for phrase in (
        f"but {eda_runner._INTERACTION_ARITY} with statistic {eda_runner._INTERACTION}",
        f"exactly {eda_runner._INTERACTION_CONDITIONS} conditions",
        f"label_horizon are integers of at least {eda_runner._MIN_HORIZON_BARS}",
        f"window_bars (at least {eda_runner._MIN_WINDOW_BARS})",
        f"max_lag (at least {eda_runner._MIN_LAG})",
        "dataset_ids is never empty",
        "from {} to {}".format(*_PERCENTILES),
        "never compare with true or false",
        "conditions apply to the first and can name only its variables",
        _COMPARISON.pattern,
        _NULL_TEST.pattern,
    ):
        assert phrase in rules, phrase
    assert "adaptive_flag is true" in rules and "expected_evaluated_cells" in rules


def test_eda_example_clock_passes_the_clock_check(tmp_path: Path) -> None:
    controller = _controller(tmp_path)
    rules = "\n".join(
        controller._eda.requirements(controller.mandate, observed_until="2021-01-01T23:59:59Z")
    )
    stated = rules.split("For the first bar of the window: ", 1)[1].split(".", 1)[0]
    clock = {key: int(value) for key, value in (pair.split() for pair in stated.split(", "))}
    request = EDARequest.model_validate({**_eda(""), "time_alignment": clock})
    eda_runner._clock(request)


def test_rolling_series_stays_out_of_the_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = _controller(tmp_path)
    request = _eda("")
    request.update(operation="compare_relationship", variables=["close", "volume"], conditions=[])
    request["time_alignment"].update(left_symbol="SYNTH-A", right_symbol="SYNTH-B")
    prompts = _script(
        monkeypatch,
        {"eda_plan": request, "eda_interpret": {"finding": "x", "next_action": "STOP_SCOPE"}},
    )
    _, status = controller._explore(f"{controller.mandate.campaign_id}:1", [OBSERVATION])
    assert status == "STOP_SCOPE"
    assert "statistic_by_lag" in prompts[1] and "rolling_correlations" not in prompts[1]
    [query] = controller.ledger.query_events(table="eda_queries")
    assert "rolling_correlations" in query["result_json"]


def test_each_dataset_supplies_its_own_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``return`` is derived from the bars, never looked for in the funding table."""
    controller = _controller(tmp_path)
    request = _eda("")
    request.update(
        operation="compare_relationship",
        dataset_ids=["bars_1m", "funding"],
        variables=["return", "funding_rate"],
        conditions=["return > -1"],
        statistic="rank_ic",
    )
    interpretation = {"finding": "x", "next_action": "STOP_SCOPE"}
    for changes in (
        {},
        {
            "dataset_ids": ["funding", "bars_1m"],
            "variables": ["funding_rate", "return"],
            "conditions": [],
        },
    ):
        _script(monkeypatch, {"eda_plan": {**request, **changes}, "eda_interpret": interpretation})
        results, status = controller._explore(f"{controller.mandate.campaign_id}:1", [OBSERVATION])
        assert (len(results), status) == (1, "STOP_SCOPE")


def _artifact_rejections(controller: CycleController) -> list[dict[str, Any]]:
    rows = controller.ledger.query_events(filters={"event_type": "ARTIFACT_REJECTED"})
    return [json.loads(row["payload_json"]) for row in rows]


@pytest.mark.parametrize("changes", [{"operation": "guess"}, {"research_question": " "}])
def test_unusable_eda_plan_ends_only_the_exploration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changes: dict[str, Any]
) -> None:
    controller = _controller(tmp_path)
    _script(monkeypatch, {"eda_plan": {**_eda(""), **changes}})
    outcome = controller._explore(f"{controller.mandate.campaign_id}:1", [OBSERVATION])
    assert outcome == ([], "EDA_REQUEST_REJECTED")
    [rejection] = _artifact_rejections(controller)
    assert rejection["skill"] == "eda_plan" and next(iter(changes)) in rejection["reason"]


@pytest.mark.parametrize("status", [s.value for s in JobStatus if s is not JobStatus.OK])
def test_every_prompt_says_that_only_ok_delivers_the_artifact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    controller = _controller(tmp_path)
    prompts = _script(monkeypatch, {"hypothesis_card": _card()}, status)
    cards, [rejected] = _generate(controller, _slot())
    assert cards == [] and rejected["state"] == "INVALID_CARD"
    assert _STATUS_RULE in prompts[0]


def test_unusable_interpretation_keeps_the_measurement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = _controller(tmp_path)
    _script(monkeypatch, {"eda_plan": _eda, "eda_interpret": {"finding": "x"}})
    [result], status = controller._explore(f"{controller.mandate.campaign_id}:1", [OBSERVATION])
    assert status == "EDA_INTERPRETATION_REJECTED"
    assert result.content["interpretation"] is None and result.content["measured"]
    [rejection] = _artifact_rejections(controller)
    assert "next_action" in rejection["reason"]


# ------------------------------------------------------------------------ hypothesis Card
def test_card_prompt_states_every_validator_and_triage_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = _controller(tmp_path)
    prompts = _script(monkeypatch, {"hypothesis_card": _card()})
    _generate(controller, _slot())
    rules = _rules(prompts[0])
    policy = controller._policy
    for values in (
        card_validator._ESTIMAND_KEYS,
        card_validator._CAPITAL_BASES,
        card_validator._ORDER_TYPES,
        card_validator._PROVENANCE,
        card_validator._AUX_STATUSES,
        card_validator._AUX_TEXT_FIELDS,
        triage._READY_LEVEL,
        triage._PROBE_STATUSES,
        triage._MISSING_STATUSES,
        triage._LATENCY_KEYS,
        triage._UNIT_SECONDS,
        [f"{kind} uses {method}" for kind, method in triage._EXPECTED_METHOD.items()],
        controller.mandate.allowed_dataset_ids,
        policy.lanes,
        _BAR_COLUMNS,
        SUPPORTED_ORDER_TYPES,
    ):
        assert [value for value in values if value not in rules] == []
    for phrase in (
        "minimal_trade_representation and falsification",
        "distinguishes_from that equals the id of one entry of competing_explanations",
        "at least one entry with kind NON_MECHANISM",
        f"at least {card_validator._MIN_SPECIFIC_EXPLANATIONS} competing_explanations",
        "non-empty mechanism object",
        "no auxiliary prediction with status MECHANISM_UNRESOLVED",
        f"at least {policy.focus.min_horizon_seconds:g} s",
        f"below {policy.focus.latency_competition_max_seconds:g} s is blocked",
        "5 bp, 5 bps",
        "10 bp_round_trip",
        "0.05 pct_one_way",
        "0.01 pct_one_way is only 1 bp",
        "CARRY for profile A2 or order_type CARRY; ARBITRAGE for lane L3 or method EXECUTABLE_GAP;",
        "entries that share an id count as one",
        "any other order type never gets a valid run",
        "order_type MAKER is blocked",
        "starts with gross",
        "starts with cost",
        "primary_estimand.symbols",
        "Inside primary_estimand, never at the top level of the Card",
        "must not be PROPOSED_NEW",
        controller._sandbox.config.memory_limit,
        "One symbol has 1578240 rows, about 0.09 GB",
    ):
        assert phrase in rules, phrase


@pytest.mark.parametrize(
    "changes",
    [
        {},
        {
            "mechanism_claim": "UNRESOLVED",
            "mechanism": {},
            "competing_explanations": [{"id": "CE1", "text": "chance", "kind": "NON_MECHANISM"}],
        },
    ],
    ids=["specific", "unresolved"],
)
def test_card_following_the_stated_rules_is_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changes: dict[str, Any]
) -> None:
    controller = _controller(tmp_path)
    prompts = _script(monkeypatch, {"hypothesis_card": _card(**changes)})
    [card], rejected = _generate(controller, _slot())
    assert rejected == [] and len(prompts) == 1
    assert validate_hypothesis_card(card) == (True, [])
    [decision] = controller._triage.triage_batch([card], mandate=controller.mandate)
    assert decision.triage_class is TriageClass.READY, decision.reason
    assert decision.next_lifecycle_state is OwnLifecycleState.TRIAGED


def _broken(path: tuple[str | int, ...], value: Any) -> dict[str, Any]:
    card = deepcopy(_card())
    target: Any = card
    for key in path[:-1]:
        target = target[key]
    if value is None:
        del target[path[-1]]
    else:
        target[path[-1]] = value
    return card


@pytest.mark.parametrize(
    ("path", "value"),
    [
        *((("primary_estimand", key), None) for key in card_validator._ESTIMAND_KEYS),
        (("primary_estimand", "null"), " "),
        (("cost_feasibility", "basis"), None),
        (("cost_feasibility", "basis", "period"), None),
        (("cost_feasibility", "basis", "capital_base"), "EQUITY"),
        (("cost_feasibility", "basis", "order_type"), "MARKET"),
        (("cost_feasibility", "items"), []),
        (("auxiliary_predictions",), []),
        (("auxiliary_predictions", 0, "status"), "MECHANISM_UNRESOLVED"),
        (("competing_explanations", 0, "kind"), "MECHANISM"),
        (("competing_explanations",), [{"id": "CE1", "text": "x", "kind": "NON_MECHANISM"}]),
        (("mechanism",), {}),
        (("falsification",), " "),
    ],
)
def test_card_schema_catches_each_expressible_breach_for_repair(
    path: tuple[str | int, ...], value: Any
) -> None:
    validator = Draft202012Validator(card_artifact_schema())
    assert not list(validator.iter_errors(_card()))
    assert list(validator.iter_errors(_broken(path, value)))


def test_card_retry_names_the_error_and_a_second_breach_is_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = _controller(tmp_path)
    bad = _broken(("cost_feasibility", "basis", "capital_base"), "EQUITY")
    del bad["primary_estimand"]["null"]
    prompts = _script(monkeypatch, {"hypothesis_card": bad})
    cards, [rejected] = _generate(controller, _slot())
    assert cards == [] and len(prompts) == 2
    task, retry = prompts
    assert retry.startswith(task) and "EQUITY" in retry[len(task) :]
    for reason in ("'EQUITY' is not one of ['INVESTED_CAPITAL', 'NAV']", "'null' is a required"):
        assert reason in retry and reason in rejected["reason"]


def test_every_stated_minimum_fee_is_where_the_block_starts(tmp_path: Path) -> None:
    controller = _controller(tmp_path)
    [rule] = [r for r in controller._triage.requirements(controller._policy) if "contains fee" in r]
    stated = rule.split("in each unit is ", 1)[1].split(". So", 1)[0].split(", ")
    assert {text.split()[1] for text in stated} == set(triage._FEE_UNITS)
    for text in stated:
        value, unit = text.split()
        for amount, blocked in ((float(value), False), (float(value) * 0.99, True)):
            card = _card()
            card["cost_feasibility"]["items"].append(
                {"name": "taker fee", "value": amount, "unit": unit, "provenance": "MEASURED"}
            )
            [decision] = controller._triage.triage_batch(
                [HypothesisCard.model_validate(card)], mandate=controller.mandate
            )
            assert ("objective cost floor" in decision.reason) == blocked, text


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"profiles": ["A2", "A3"], "activation_regime": "EVENT_WINDOW"}, "CARRY"),
        ({"profiles": ["A3"], "activation_regime": "EVENT_WINDOW"}, "ARBITRAGE"),
    ],
)
def test_executable_gap_ranks_below_carry_and_above_the_rest_as_stated(
    changes: dict[str, Any], expected: str
) -> None:
    card = _card(**changes)
    card["cost_feasibility"]["method"] = "EXECUTABLE_GAP"
    assert triage.diagnose_cost(HypothesisCard.model_validate(card)).cost_type == expected


def test_card_rejected_after_its_schema_costs_only_its_slot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Distinct ids cannot be expressed in JSON Schema, so only the Card model catches them."""
    controller = _controller(tmp_path)
    same = _broken(("competing_explanations", 1, "id"), "CE1")
    answers = iter([same, _card()])
    prompts = _script(monkeypatch, {"hypothesis_card": lambda _: next(answers)})
    [card], [rejected] = _generate(controller, _slot(index=1), _slot("R04", 2))
    assert (len(prompts), card.slot, rejected["slot"]) == (2, "R04", "R02_R03")
    assert "distinct IDs" in rejected["reason"]
    [recorded] = _artifact_rejections(controller)
    assert (recorded["card_id"], recorded["reason"]) == (rejected["card_id"], rejected["reason"])


def test_unusable_discovery_question_costs_only_its_slot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = _controller(tmp_path)
    _script(monkeypatch, {"hypothesis_card": _card(), "open_discovery": {"question": ""}})
    [card], [rejected] = _generate(controller, _slot("OPEN_DISCOVERY", 1), _slot("R04", 2))
    assert (card.slot, rejected["slot"]) == ("R04", "OPEN_DISCOVERY")
    assert "open_discovery" in rejected["reason"]


def test_only_open_discovery_may_propose_a_new_family(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = _controller(tmp_path)
    card = _card(map_cell={"mechanism_family": "PROPOSED_NEW"})
    prompts = _script(monkeypatch, {"hypothesis_card": card, "open_discovery": {"question": "q"}})
    cards, rejected = _generate(controller, _slot("OPEN_DISCOVERY", 1), _slot("R04", 2))
    assert [card.slot for card in cards] == ["OPEN_DISCOVERY"]
    assert [entry["slot"] for entry in rejected] == ["R04"]
    assert "mechanism_family may be PROPOSED_NEW" in _rules(prompts[1])


def test_cycle_summary_and_ledger_give_every_rejection_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = _controller(tmp_path)
    dangling = _broken(("auxiliary_predictions", 0, "distinguishes_from"), "chance")

    def card(prompt: str) -> dict[str, Any]:
        slot = str(_job(prompt)["card_id"])
        first = card_ids.setdefault(slot, len(card_ids)) == 0
        return _card(falsification=" ") if first else dangling

    card_ids: dict[str, int] = {}
    eda = {**_eda(""), "dataset_ids": ["open_interest", "bars_1m"]}
    _script(
        monkeypatch,
        {"hypothesis_card": card, "open_discovery": {"question": "q"}, "eda_plan": eda},
    )
    result = controller.run_cycle(1, use_sandbox=False)
    assert (result["generated"], result["candidates"], result["valid"]) == (12, 11, 0)
    assert (result["registered"], result["backtests"], result["run_outcomes"]) == (0, 0, [])
    assert result["eda_rejections"] == ["Too many datasets for this EDA operation"]
    first, *rest = result["card_outcomes"]
    assert "falsification" in first["reason"]
    assert all("names no competing explanation" in entry["reason"] for entry in rest)
    [rejection] = result["artifact_rejections"]
    assert (rejection["skill"], rejection["reason"]) == ("hypothesis_card", first["reason"])
    [event] = controller.ledger.query_events(filters={"event_type": "CARD_REJECTED"})
    assert json.loads(event["payload_json"]) == first


def test_card_above_the_host_capacity_is_not_run_and_leaves_no_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = _controller(tmp_path)
    limit = controller._memory.max_symbols
    loaded: list[Any] = []
    load = controller._bridge.load_bars_window

    def loading(dataset: str, venue: str, **kwargs: Any) -> pl.DataFrame:
        loaded.extend(kwargs.get("symbols") or [])
        return load(dataset, venue, **kwargs)

    monkeypatch.setattr(controller._bridge, "load_bars_window", loading)
    sizes: list[int] = []

    def card(prompt: str) -> dict[str, Any]:
        sizes.append(limit if len(sizes) == 0 else limit + 1)
        # A repeated name is one symbol, so the first Card is exactly at the limit.
        names = [f"BIG{i}" for i in range(sizes[-1])] + ["BIG0"]
        estimand = {**_card()["primary_estimand"], "symbols": names}
        return _card(
            primary_estimand=estimand, minimal_trade_representation=_job(prompt)["card_id"]
        )

    prompts = _script(
        monkeypatch,
        {
            "eda_plan": _eda,
            "eda_interpret": {"finding": "x", "next_action": "PROPOSE_CARD"},
            "open_discovery": {"question": "q"},
            "hypothesis_card": card,
            "implement_and_debug": {"python_source": _OFFLINE_FORECAST_SOURCE},
        },
    )
    # Only the ready slots are executed; put every Card among them.
    controller._policy = controller._policy.model_copy(
        update={"budgets": controller._policy.budgets.model_copy(update={"ready_execute_m": 12})}
    )
    result = controller.run_cycle(1, use_sandbox=False)
    rules = _rules(next(p for p in prompts if _job(p)["task_id"] == "hypothesis_card"))
    assert f"names at most {limit} different symbols: the memory of this host" in rules

    stopped = [o for o in result["card_outcomes"] if o["state"] == "HOST_CAPACITY"]
    assert (len(stopped), result["registered"], len(result["run_outcomes"])) == (11, 1, 1)
    assert all(o["reason"].startswith(f"{limit + 1} symbols exceed the {limit}") for o in stopped)
    ids = {o["card_id"] for o in stopped}
    events = controller.ledger.query_events(filters={"event_type": "HOST_CAPACITY"}, limit=100)
    assert len(events) == 11
    assert f"BIG{limit}" not in loaded  # no bar of a larger Card was read
    for table in ("cards", "runs", "trials", "verdicts", "lessons", "exposures"):
        rows = json.dumps(controller.ledger.query_events(table=table, limit=10_000), default=str)
        assert not [card_id for card_id in ids if card_id in rows], table
    named = {
        row["event_type"]
        for row in controller.ledger.query_events(limit=10_000)
        if any(card_id in row["payload_json"] for card_id in ids)
    }
    # Drafted, triaged and stopped: no spec lock and no verdict event.
    assert named - {"HOST_CAPACITY", "TRIAGE_BATCH", "MODEL_CLI_INVOCATION"} == set()


@pytest.mark.parametrize(
    ("symbols", "order_type", "failure"),
    [
        ([1, 2, 3, 4, 5], "TAKER", "must declare symbols"),
        (["A", "B", "C", "D", ""], "TAKER", "must declare symbols"),
        (["A", "B", "C", "D", "E"], "MULTI_LEG", "'MULTI_LEG' cannot be backtested"),
    ],
)
def test_host_capacity_describes_only_an_otherwise_runnable_card(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    symbols: list[Any],
    order_type: str,
    failure: str,
) -> None:
    controller = _controller(tmp_path)
    draft = _card()
    draft["primary_estimand"]["symbols"] = symbols
    draft["cost_feasibility"]["basis"]["order_type"] = order_type
    _script(monkeypatch, {"hypothesis_card": draft})
    [card], _ = _generate(controller, _slot())
    assert controller._above_capacity(card) is None

    def unread(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("bars were loaded")

    monkeypatch.setattr(controller._bridge, "load_bars_window", unread)
    _script(monkeypatch, {"implement_and_debug": {"python_source": _OFFLINE_FORECAST_SOURCE}})
    impl = controller._implement(card, "spec", "lock", seed=1, use_sandbox=False, store=tmp_path)
    assert failure in impl.metadata["failure"]
    draft["primary_estimand"]["symbols"] = ["A", "B", "C", "D", "E"]
    draft["cost_feasibility"]["basis"]["order_type"] = "TAKER"
    assert controller._above_capacity(HypothesisCard.model_validate(draft)) is not None


def test_summary_keeps_the_reasons_of_a_cycle_after_many_earlier_rejections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = _controller(tmp_path)
    for index in range(501):  # one more than the default query limit
        controller._skills.rejection("hypothesis_card", "earlier", None, f"old {index}")
    _script(monkeypatch, {"eda_plan": {}, "hypothesis_card": {}, "open_discovery": {}})
    result = controller.run_cycle(1, use_sandbox=False)
    rejections = result["artifact_rejections"]
    assert len(rejections) == 13  # the EDA plan and twelve slots
    assert not [item for item in rejections if item["reason"].startswith("old")]


def test_summary_reports_the_refinement_limit_of_an_unregistered_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = _controller(tmp_path)

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise RefinementLimitExceededError("root has two refinements")

    monkeypatch.setattr("research.cycle.controller.register_and_lock_spec", refuse)
    _script(
        monkeypatch,
        {
            "eda_plan": _eda,
            "eda_interpret": {"finding": "x", "next_action": "PROPOSE_CARD"},
            "open_discovery": {"question": "q"},
            "hypothesis_card": lambda p: _card(minimal_trade_representation=_job(p)["card_id"]),
        },
    )
    result = controller.run_cycle(1, use_sandbox=False)
    assert (result["valid"], result["registered"]) == (12, 0)
    refused = [o for o in result["card_outcomes"] if o["state"] == "REFINEMENT_LIMIT"]
    assert refused and all(o["reason"] == "root has two refinements" for o in refused)
    # The rest are beyond the execution limit; no unregistered Card is reported as TRIAGED.
    assert {o["state"] for o in result["card_outcomes"]} == {"REFINEMENT_LIMIT", "DEFERRED"}


# ------------------------------------------------------------------------- implementation
def _bar_at_every_settlement(controller: CycleController, monkeypatch: pytest.MonkeyPatch) -> None:
    """The fixture has bars on three days; the simulator needs one wherever funding settles."""
    load = controller._bridge.load_bars_window

    def complete(dataset: str, venue: str, **kwargs: Any) -> pl.DataFrame:
        frame = load(dataset, venue, **kwargs)
        if dataset != "bars_1m" or kwargs["logical_window"] != "is":
            return frame
        settled = load("funding", venue, **kwargs).select("ts", "symbol")
        added = settled.join(frame, on=["symbol", "ts"], how="anti").sort("symbol", "ts")
        prices = added.join_asof(
            frame.sort("symbol", "ts"), on="ts", by="symbol", check_sortedness=False
        )
        return pl.concat([frame, prices.select(frame.columns)]).sort("symbol", "ts")

    monkeypatch.setattr(controller._bridge, "load_bars_window", complete)


def _implementation(
    controller: CycleController, monkeypatch: pytest.MonkeyPatch, reply: dict[str, Any], status: str
) -> tuple[_Implementation, str]:
    prompts = _script(monkeypatch, {"hypothesis_card": _card()})
    [card], _ = _generate(controller, _slot())
    prompts = _script(monkeypatch, {"implement_and_debug": reply}, status)
    _bar_at_every_settlement(controller, monkeypatch)
    # ``use_sandbox=False`` runs only the trusted fixture source, on synthetic bars.
    impl = controller._implement(
        card, "spec", "lock", seed=1, use_sandbox=False, store=controller.ledger.db_path.parent
    )
    return impl, prompts[0]


def test_implementation_prompt_states_the_contract_and_a_forecast_following_it_is_simulated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = _controller(tmp_path)
    source = {"python_source": _OFFLINE_FORECAST_SOURCE}
    impl, prompt = _implementation(controller, monkeypatch, source, "OK")
    rules = _rules(prompt)
    config = controller._sandbox.config
    for phrase in (
        "compute_forecast(bars) as a top-level function",
        ", ".join(_BAR_COLUMNS),
        "columns ts, symbol, target_position",
        "exactly one row for every input (ts, symbol) row",
        "never null or NaN",
        "is at most 1.0 with no tolerance",
        f"within {LEAKAGE_ATOL:g}",
        "identical output",
        "polars==",
        "numpy==",
        f"{config.memory_limit} memory, {config.cpus} CPUs, {config.timeout_sec} s",
        "do not model them",
    ):
        assert phrase in rules, phrase
    assert impl.leakage_passed, impl.metadata
    assert controller._measure_unified(impl, 1).fill_count > 0


def test_cards_are_assessed_one_at_a_time_and_release_their_tables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Twelve Cards of real in-sample bars do not fit in memory together."""
    controller = _controller(tmp_path)
    order: list[str] = []
    implement, test = controller._implement, controller._test

    def implementing(card: HypothesisCard, *args: Any, **kwargs: Any) -> _Implementation:
        order.append(f"implement {card.card_id}")
        impl = implement(card, *args, **kwargs)
        assert impl.bars.columns == list(_BAR_COLUMNS) and impl.signals is not None
        return impl

    def testing(impl: _Implementation, seed: int) -> Any:
        order.append(f"test {impl.card.card_id}")
        return test(impl, seed)

    monkeypatch.setattr(controller, "_implement", implementing)
    monkeypatch.setattr(controller, "_test", testing)
    kept: list[Any] = []
    record = controller._record_assessments
    monkeypatch.setattr(
        controller,
        "_record_assessments",
        lambda staged, done, cycle_id: (kept.extend(done), record(staged, done, cycle_id))[1],
    )
    result = controller.run_cycle(1, use_sandbox=False)
    assert result["registered"] == len(kept) > 1
    assert order == [
        f"{step} {done.implementation.card.card_id}"
        for done in kept
        for step in ("implement", "test")
    ]
    assert all(done.implementation.bars.is_empty() for done in kept)
    assert all(done.implementation.signals is None for done in kept)


def test_declined_implementation_is_an_invalid_run_with_its_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = _controller(tmp_path)
    impl, _ = _implementation(controller, monkeypatch, {"python_source": "x"}, "NEED_INPUT")
    [verdict] = controller._test(impl, 1).verdicts
    assert impl.code == "" and impl.metadata["code_hash"] is None
    assert verdict.execution_status is ExecutionStatus.INVALID
    assert "NEED_INPUT" in verdict.uncertainty["failure"]


@pytest.mark.parametrize("late", [0, 6])
def test_orders_are_checked_against_the_availability_of_the_bars_themselves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, late: int
) -> None:
    """An order claiming t+59999 on a bar available at t+60005 is refused in every mode."""
    controller = _controller(tmp_path)
    start = datetime(2022, 1, 1, tzinfo=UTC)
    t = int(start.timestamp() * 1000)
    bars = pl.DataFrame(
        {
            "ts": [start, start + timedelta(minutes=1)],
            "symbol": ["SYNTH-A"] * 2,
            **{name: [1.0, 1.0] for name in ("open", "high", "low", "close", "volume")},
            "available_ms": [t + 59_999 + late, t + 119_999],
        }
    ).with_columns(pl.col("ts").cast(pl.Datetime("ms", "UTC")))
    monkeypatch.setattr(controller._bridge, "load_bars_window", lambda *_, **__: bars)
    _script(monkeypatch, {"hypothesis_card": _card()})
    [card], _ = _generate(controller, _slot())
    orders = pl.DataFrame(
        {
            "ts": bars["ts"][:1],
            "symbol": ["SYNTH-A"],
            "target": [1.0],
            "event_ms": [t],
            "available_ms": [t + 59_999],
            "decision_ms": [t + 59_999],
            "execution_ms": [t + 60_000],
        }
    )
    for unified in (True, False):
        controller._unified_contract = unified
        loaded = controller._bars(card, ORDERS_ENTRY, {})
        impl = _Implementation(card, "s", "l", "", "", {}, loaded, orders, True)
        if late:
            with pytest.raises(ValueError, match="next-bar execution contract"):
                controller._orders(impl)
        else:
            assert controller._orders(impl).height == 1
        # A forecast claims no clock: the host itself executes it at the close of bar t+1,
        # after that availability. It gets exactly the columns of its contract.
        assert controller._bars(card, FORECAST_ENTRY, {}).columns == list(_BAR_COLUMNS)


def _measured_with_funding(
    controller: CycleController,
    monkeypatch: pytest.MonkeyPatch,
    impl: _Implementation,
    change: Callable[[pl.DataFrame], pl.DataFrame],
) -> Any:
    load = controller._bridge.load_bars_window

    def changed(dataset: str, venue: str, **kwargs: Any) -> pl.DataFrame:
        frame = load(dataset, venue, **kwargs)
        return change(frame) if dataset == "funding" else frame

    with monkeypatch.context() as patch:
        patch.setattr(controller._bridge, "load_bars_window", changed)
        return controller._measure_unified(impl, 1)


def _shifted(milliseconds: int) -> Callable[[pl.DataFrame], pl.DataFrame]:
    return lambda frame: frame.with_columns(pl.col("ts") + timedelta(milliseconds=milliseconds))


def test_settlements_are_charged_on_their_minute_only_within_the_measured_delay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = _controller(tmp_path)
    impl, _ = _implementation(
        controller, monkeypatch, {"python_source": _OFFLINE_FORECAST_SOURCE}, "OK"
    )
    on_minute = controller._measure_unified(impl, 1)
    bound = _MAX_SETTLEMENT_DELAY // timedelta(milliseconds=1)
    for late in (47, bound):  # 47 ms is the largest delay in the archive
        measured = _measured_with_funding(controller, monkeypatch, impl, _shifted(late))
        assert measured.nav == on_minute.nav
    for off in (bound + 1, 29_000, -1):
        with pytest.raises(ValueError, match=f"more than {bound} ms after its minute"):
            _measured_with_funding(controller, monkeypatch, impl, _shifted(off))
    with pytest.raises(ValueError, match="Two funding settlements of SYNTH-A fall on"):
        _measured_with_funding(
            controller, monkeypatch, impl, lambda f: pl.concat([f, _shifted(47)(f)])
        )


# ------------------------------------------------------------------ audit, autopsy, lessons
def test_audit_prompt_gives_the_contract_and_the_effect_of_a_defect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = _controller(tmp_path)
    impl, _ = _implementation(
        controller, monkeypatch, {"python_source": _OFFLINE_FORECAST_SOURCE}, "OK"
    )
    prompts = _script(
        monkeypatch, {"falsification_audit": {"confirmed_defect": False, "finding": "none"}}
    )
    assessment = controller._test(impl, 1)
    assert assessment.verdicts[0].execution_status is ExecutionStatus.VALID
    assert "confirmed_defect true makes the run INVALID" in _rules(prompts[0])
    assert "executed by the host at the close of bar t+1" in prompts[0]


def test_run_without_a_usable_audit_is_not_judged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = _controller(tmp_path)
    impl, _ = _implementation(
        controller, monkeypatch, {"python_source": _OFFLINE_FORECAST_SOURCE}, "OK"
    )
    _script(monkeypatch, {"falsification_audit": {"finding": "unsure"}})
    [verdict] = controller._test(impl, 1).verdicts
    assert verdict.execution_status is ExecutionStatus.INVALID
    assert verdict.decision is None and verdict.failure_tags == ["AUDIT_REJECTED"]
    assert "confirmed_defect" in verdict.uncertainty["failure"]
    lesson = controller._autopsy.run_autopsy(
        card=impl.card,
        verdict=verdict,
        trade_summary={},
        bt_summary={},
        campaign_id=controller.mandate.campaign_id,
    )
    assert lesson.type is LessonType.EVIDENCE_GAP  # not a defect of the code


def test_unusable_autopsy_leaves_the_lesson_of_the_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = _controller(tmp_path)
    _script(monkeypatch, {"hypothesis_card": _card()})
    [card], _ = _generate(controller, _slot())
    _script(monkeypatch, {"symmetric_autopsy": {"type": "GUESS"}})
    lesson = controller._autopsy.run_autopsy(
        card=card,
        verdict=VerdictRecord(
            verdict_id="v",
            run_id="r",
            execution_status=ExecutionStatus.VALID,
            evidence_status=EvidenceStatus.INCONCLUSIVE,
            decision=VerdictDecision.REJECT,
            policy_version=controller.mandate.policy_version,
            evidence_scope={"zone": "ZONE_A", "stage": 3},
            failure_tags=["ECONOMIC_THRESHOLD_NOT_MET"],
        ),
        trade_summary={},
        bt_summary={},
        campaign_id=controller.mandate.campaign_id,
    )
    assert lesson.type is LessonType.ECONOMIC_REJECT
    assert [item["skill"] for item in _artifact_rejections(controller)] == ["symmetric_autopsy"]


@pytest.mark.parametrize(
    ("tag", "status", "accepted"),
    [
        (
            "ECONOMIC_THRESHOLD_NOT_MET",
            EvidenceStatus.INCONCLUSIVE,
            {
                LessonType.ECONOMIC_REJECT,
                LessonType.BOUNDARY_CONDITION,
                LessonType.MECHANISM_EVIDENCE,
                LessonType.COMPETING_EVIDENCE,
                LessonType.CONTRADICTION,
            },
        ),
        ("INSUFFICIENT_EVIDENCE", EvidenceStatus.INCONCLUSIVE, {LessonType.EVIDENCE_GAP}),
        (
            "REFUTED",
            EvidenceStatus.REFUTED_IN_SCOPE,
            {LessonType.CLOSED_SCOPE, LessonType.CONTRADICTION},
        ),
    ],
)
def test_autopsy_prompt_states_what_the_host_keeps(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tag: str,
    status: EvidenceStatus,
    accepted: set[LessonType],
) -> None:
    controller = _controller(tmp_path)
    prompts = _script(monkeypatch, {"hypothesis_card": _card()})
    [card], _ = _generate(controller, _slot())
    verdict = VerdictRecord(
        verdict_id="v",
        run_id="r",
        execution_status=ExecutionStatus.VALID,
        evidence_status=status,
        decision=VerdictDecision.REJECT,
        policy_version=controller.mandate.policy_version,
        evidence_scope={"zone": "ZONE_A", "stage": 3},
        failure_tags=[tag],
        refutation_ci_upper=0.5,
    )
    assert stage_reached(verdict) == 3
    for kind in LessonType:
        reply = {"type": kind.value, "supported_competing_explanation": "CE2", "next_test": "n"}
        prompts = _script(monkeypatch, {"symmetric_autopsy": reply})
        lesson = controller._autopsy.run_autopsy(
            card=card,
            verdict=verdict,
            trade_summary={},
            bt_summary={},
            campaign_id=controller.mandate.campaign_id,
        )
        stated = _rules(prompts[0]).split("type is one of: ", 1)[1].split(";", 1)[0]
        assert set(stated.split(", ")) == {item.value for item in accepted}
        assert (lesson.type is kind) == (kind in accepted)
        assert "exactly one of these ids: CE1, CE2." in _rules(prompts[0])
        assert lesson.supported_competing_explanation == "CE2"
        dropped = "leave it null" in _rules(prompts[0])
        assert (lesson.next_test is None) == dropped


def test_cli_failure_still_aborts_the_cycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = _controller(tmp_path)

    def crash(self: object, provider: CliProvider, model: str, prompt: str, **_: object) -> Any:
        return CliInvocationResult(provider, model, "", "boom", 1, 0.0, "a", "b", False)

    monkeypatch.setattr(cli._FixtureRunner, "invoke", crash)
    with pytest.raises(Exception, match="CLI exit code 1") as caught:
        _generate(controller, _slot())
    assert not isinstance(caught.value, ArtifactRejectedError)
