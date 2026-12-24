"""Verdict rules over the policy, the real check lists and hostile combinations."""

from __future__ import annotations

import itertools
import json
from pathlib import Path
from typing import Any

import pytest

from adapters.genomic_wqb.brain_reads import BrainReadError, Correlation, parse_correlation
from core.contracts import WQLifecycleState
from silos.worldquant.judge import (
    WQEvaluationResult,
    evaluate_tier2_submission_checks,
    load_required_checks,
)
from tests.wq_official import correlation_body, with_required_checks

REAL = json.loads(
    (Path(__file__).parents[1] / "fixtures/wq/real_checks_usa_d1.json").read_text(encoding="utf-8")
)
POLICY = load_required_checks("USA", 1)
assert POLICY is not None
S = WQLifecycleState


def judge(payload: dict[str, Any], **kwargs: Any) -> WQEvaluationResult:
    return evaluate_tier2_submission_checks(
        "A1", "wq_rc_main", "research_consultant", payload, **kwargs
    )


def official(**results: str) -> dict[str, Any]:
    checks = [{"name": name, "result": result} for name, result in results.items()]
    return with_required_checks({"checks": checks})


def without(name: str) -> dict[str, Any]:
    payload = official()
    payload["checks"] = [item for item in payload["checks"] if item["name"] != name]
    return payload


def test_policy_covers_every_name_of_the_real_responses() -> None:
    known = {*POLICY.required, *POLICY.when_present, *POLICY.informational}
    for response in ("check1", "check3"):
        results = {item["name"]: item["result"] for item in REAL[response]["checks"]}
        assert results.keys() <= known
        assert POLICY.required.keys() <= results.keys()
        assert {n for n, r in results.items() if r == "WARNING"} <= POLICY.informational.keys()


def test_real_lists_with_every_blocking_check_passed_would_be_submittable() -> None:
    """Synthetic change of real data: informational warnings alone must not block."""
    for response in ("check1", "check3"):
        checks = [
            item if item["name"] in POLICY.informational else {**item, "result": "PASS"}
            for item in REAL[response]["checks"]
        ]
        result = judge({"checks": checks, "region": "USA", "delay": 1})
        assert result.lifecycle_state is S.SUBMITTABLE
        assert set(result.check_snapshot.checks.values()) == {"PASS"}
        assert any(d["result"] == "WARNING" for d in result.report_summary["check_details"])


@pytest.mark.parametrize("name", [*POLICY.required, *POLICY.when_present])
@pytest.mark.parametrize("bad", ["PENDING", "WARNING", "FAIL", "ERROR", "UNVERIFIED", "NEW", None])
def test_a_blocking_check_that_is_not_pass_never_gives_submittable(
    name: str, bad: str | None
) -> None:
    if bad is None and name in POLICY.when_present:
        return  # it is not in every response
    payloads = [without(name) if bad is None else official(**{name: bad})]
    payloads.append({**payloads[0], "required_checks": ["LOW_SHARPE"]})
    payloads.append({**payloads[0], "required_checks": [name]})
    numbers = (None, 0.0, -0.5, 0.69, 0.7, 0.99)
    for payload, own, prod in itertools.product(payloads, numbers, numbers):
        result = judge(payload, self_corr=own, prod_corr=prod)
        assert result.lifecycle_state is not S.SUBMITTABLE
        assert result.check_snapshot.status is result.lifecycle_state


@pytest.mark.parametrize("bad", ["PENDING", "WARNING", "FAIL"])
def test_unknown_names_block_unless_they_pass(bad: str) -> None:
    expected = S.CHECKS_FAIL if bad == "FAIL" else S.CHECK_UNVERIFIED
    result = judge(official(BRAND_NEW=bad))
    assert result.lifecycle_state is expected and "BRAND_NEW" in result.report_summary["reason"]
    assert judge(official(BRAND_NEW="PASS")).lifecycle_state is S.SUBMITTABLE


def test_official_fail_is_final_while_others_are_pending() -> None:
    result = judge(official(LOW_SHARPE="FAIL", PROD_CORRELATION="PENDING"), prod_corr=0.9)
    assert result.lifecycle_state is S.CHECKS_FAIL
    assert result.report_summary["failed_names"] == ["LOW_SHARPE"]
    blocked = judge(official(LOW_SHARPE="FAIL", SELF_CORRELATION="FAIL"))
    assert blocked.lifecycle_state is S.CORR_BLOCKED
    assert set(blocked.report_summary["failed_names"]) == {"LOW_SHARPE", "SELF_CORRELATION"}
    error = judge(official(LOW_SHARPE="FAIL", LOW_FITNESS="ERROR"))
    assert error.lifecycle_state is S.CHECK_UNVERIFIED


def test_endpoint_number_can_only_block() -> None:
    pending = official(PROD_CORRELATION="PENDING")
    assert judge(pending, prod_corr=0.1).lifecycle_state is S.CHECKS_PENDING
    blocked = judge(pending, prod_corr=0.7)
    assert blocked.lifecycle_state is S.CORR_BLOCKED
    assert "correlation endpoint" in blocked.report_summary["reason"]
    contradiction = judge(official(), self_corr=0.7)
    assert contradiction.lifecycle_state is S.CHECK_UNVERIFIED
    assert contradiction.report_summary["reason"].startswith("Contradiction")


def test_the_stricter_correlation_limit_applies() -> None:
    entry = {"name": "SELF_CORRELATION", "result": "PENDING"}
    for limit, expected in ((0.5, S.CORR_BLOCKED), (0.9, S.CHECKS_PENDING)):
        payload = with_required_checks({"checks": [{**entry, "limit": limit}]})
        assert judge(payload, self_corr=0.6).lifecycle_state is expected
    loose = with_required_checks({"checks": [{**entry, "limit": 0.9}]})
    assert judge(loose, self_corr=0.75).lifecycle_state is S.CORR_BLOCKED


@pytest.mark.parametrize(
    "grid", [("USA", 0), ("GLB", 1), (None, 1), ("USA", None), ("USA", True), ("usa", 1)]
)
def test_other_grids_have_no_required_set(grid: tuple[Any, Any]) -> None:
    payload = {**official(), "region": grid[0], "delay": grid[1]}
    payload["required_checks"] = ["LOW_SHARPE"]
    result = judge(payload)
    assert result.lifecycle_state is S.CHECK_UNVERIFIED
    assert "never be SUBMITTABLE" in result.report_summary["reason"]


@pytest.mark.parametrize("change", ["both_groups", "no_correlation", "extra_key"])
def test_a_broken_policy_is_refused(tmp_path: Path, change: str) -> None:
    text = (Path(__file__).parents[2] / "policies/wq_required_checks.yaml").read_text("utf-8")
    if change == "both_groups":
        text = text.replace("    informational:\n", "    informational:\n      LOW_SHARPE: x\n")
    elif change == "no_correlation":
        text = text.replace("      PROD_CORRELATION:", "      OTHER:")
    else:
        text += "    optional: {}\n"
    path = tmp_path / "policy.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError):
        load_required_checks("USA", 1, path)


def test_self_correlation_uses_its_column_and_skips_the_alpha_itself() -> None:
    names = ["id", "sharpe", "correlation", "margin"]
    body = {
        "schema": {"properties": [{"name": name} for name in names]},
        "records": [["A1", 0.9, 1.0, 0.1], ["B2", 0.99, 0.41, 0.2], ["C3", 0.95, 0.55, 0.3]],
        "max": 1.0,
    }
    assert parse_correlation("self", body, "A1") == Correlation(0.55, (("C3", 0.55), ("B2", 0.41)))
    # A cut list may miss the highest one, which BRAIN still gives as max.
    assert parse_correlation("self", {**body, "max": 0.8}, "X").value == 1.0
    assert parse_correlation("self", correlation_body(0.8, ("B2", 0.3)), "A1").value == 0.8


@pytest.mark.parametrize(
    "body",
    [
        None,
        [],
        {},
        {"max": 0.2},
        {"records": [[0.14], [0.23]]},
        {"schema": {"properties": [{"name": "id"}]}, "records": [["B2"]]},
        {"schema": {"properties": ["id", "correlation"]}, "records": [["B2", 0.1]]},
        correlation_body(0.2) | {"records": []} | {"max": None},
        correlation_body(0.2) | {"records": [["B2"]]},
        correlation_body(0.2) | {"records": [[None, 0.2]]},
        correlation_body(0.2) | {"max": True},
        correlation_body(0.2, ("B2", 0.2), ("B2", 0.1)),
        correlation_body(0.2, ("B2", 1.2)),
        correlation_body(0.2, ("B2", float("nan"))),
        correlation_body(1.0, ("A1", 1.0)),
    ],
)
def test_unexpected_self_correlation_shapes_fail_closed(body: Any) -> None:
    with pytest.raises(BrainReadError):
        parse_correlation("self", body, "A1")


@pytest.mark.parametrize("top", [None, True, "0.3", 1.5, float("nan")])
def test_unexpected_prod_correlation_fails_closed(top: Any) -> None:
    with pytest.raises(BrainReadError):
        parse_correlation("prod", {"max": top, "records": [[0.9, 1.0, 3]]}, "A1")
