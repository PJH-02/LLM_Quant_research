"""Verdict rules over the policy, the real check lists and hostile combinations."""

from __future__ import annotations

import itertools
import json
from pathlib import Path
from typing import Any

import pytest

from adapters.genomic_wqb.brain_reads import BrainReadError, Correlation, parse_correlation
from adapters.genomic_wqb.live_session import safe_text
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
    numbers = {"self_corr": 0.1, "prod_corr": 0.1}
    return evaluate_tier2_submission_checks(
        "A1", "wq_rc_main", "research_consultant", payload, **numbers | kwargs
    )


def official(**results: str) -> dict[str, Any]:
    checks = [{"name": name, "result": result} for name, result in results.items()]
    return with_required_checks({"checks": checks})


def without(name: str) -> dict[str, Any]:
    payload = official()
    payload["checks"] = [item for item in payload["checks"] if item["name"] != name]
    return payload


UNCONFIRMED = {
    "POOL_ORTHOGONAL",
    "POWER_POOL_DESCRIPTION_LENGTH",
    "POWER_POOL_DESCRIPTION_FORMAT",
}


def test_policy_covers_every_name_of_the_real_responses() -> None:
    decided = {
        *POLICY.required,
        *POLICY.exactly_one,
        *POLICY.when_present,
        *POLICY.informational,
    }
    assert not UNCONFIRMED & decided
    known = decided | UNCONFIRMED
    for response in ("check1", "check3", "ladder"):
        results = {item["name"]: item["result"] for item in REAL[response]["checks"]}
        assert results.keys() <= known
        assert POLICY.required.keys() <= results.keys()
        assert len(POLICY.exactly_one.keys() & results.keys()) == 1
        assert {n for n, r in results.items() if r == "WARNING"} <= {
            *POLICY.informational,
            *UNCONFIRMED,
        }


def test_real_lists_with_every_blocking_check_passed_name_the_open_question() -> None:
    """Synthetic change of real data: every check passes except the real warnings."""
    kept = POLICY.informational.keys() | UNCONFIRMED
    for response in ("check1", "check3", "ladder"):
        checks = [
            item if item["name"] in kept else {"name": item["name"], "result": "PASS"}
            for item in REAL[response]["checks"]
        ]
        warned = [item["name"] for item in checks if item["result"] != "PASS"]
        result = judge({"checks": checks}, requested={"region": "USA", "delay": 1})
        assert result.lifecycle_state is S.CHECK_UNVERIFIED
        assert result.report_summary["reason"].startswith("All required checks passed")
        assert "POOL_ORTHOGONAL" in result.report_summary["reason"]
        assert result.report_summary["warnings"] == warned
        details = result.report_summary["check_details"]
        assert [(d["name"], d["result"]) for d in details] == [
            (c["name"], c["result"]) for c in checks
        ]
        assert result.report_summary["unconfirmed_warnings"] == [
            name for name in warned if name in UNCONFIRMED
        ]

        decided = [{**c, "result": "PASS"} if c["name"] in UNCONFIRMED else c for c in checks]
        result = judge({"checks": decided}, requested={"region": "USA", "delay": 1})
        assert result.lifecycle_state is S.SUBMITTABLE
        assert set(result.check_snapshot.checks.values()) == {"PASS"}
        assert result.report_summary["warnings"]
        assert "unconfirmed_warnings" not in result.report_summary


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
        assert "unconfirmed_warnings" not in result.report_summary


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
    assert "SELF_CORRELATION 0.7 >= 0.7" in contradiction.report_summary["reason"]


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
    usable = isinstance(grid[0], str) and type(grid[1]) is int
    text = "never be SUBMITTABLE" if usable else "unusable"
    assert text in result.report_summary["reason"]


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
        "count": 3,
    }
    parsed = parse_correlation("self", body, "A1", safe_text)
    assert parsed == Correlation(0.55, (("C3", 0.55), ("B2", 0.41)), parsed.note)
    assert "alpha itself" in parsed.note
    # The max is the alpha itself, so only a full row count shows that nothing is cut off.
    for count in (None, 4, True, "3"):
        with pytest.raises(BrainReadError, match="every alpha"):
            parse_correlation("self", {**body, "count": count}, "A1", safe_text)
    # A max from another alpha shows it as well, and rounding takes the higher number.
    cut = {**correlation_body(0.55004, ("B2", 0.55), ("C3", 0.1)), "count": 90}
    assert parse_correlation("self", cut, "A1", safe_text).value == 0.55004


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
        correlation_body(0.85, ("A1", 1.0), ("B2", 0.2)),
        correlation_body(0.8, ("B2", 0.3)),
        correlation_body(0.8) | {"records": []},
        correlation_body(0.2) | {"status": "FAIL"},
        correlation_body(0.2) | {"status": "ERROR"},
        correlation_body(0.2) | {"source": "CACHED"},
        correlation_body(0.2) | {"max": None, "count": None},
    ],
)
def test_unexpected_self_correlation_shapes_fail_closed(body: Any) -> None:
    with pytest.raises(BrainReadError):
        parse_correlation("self", body, "A1", safe_text)


@pytest.mark.parametrize("top", [None, True, "0.3", 1.5, float("nan")])
def test_unexpected_prod_correlation_fails_closed(top: Any) -> None:
    with pytest.raises(BrainReadError):
        parse_correlation("prod", {"max": top, "records": [[0.9, 1.0, 3]]}, "A1", safe_text)


@pytest.mark.parametrize("bad", [{"status": "FAIL"}, {"source": "CACHED"}, {"fallback": True}])
def test_a_prod_body_that_is_not_official_is_refused(bad: dict[str, Any]) -> None:
    with pytest.raises(BrainReadError):
        parse_correlation("prod", {"max": 0.1, **bad}, "A1", safe_text)


SECRET = "eyJhbGciOiJIUzI1NiJ9 https://x.invalid"


def test_raw_values_never_reach_a_message_or_the_record() -> None:
    columns = {"schema": {"properties": [{"name": SECRET}]}, "records": [[0.1]]}
    for kind, body in (("self", columns), ("prod", {"max": SECRET})):
        with pytest.raises(BrainReadError) as caught:
            parse_correlation(kind, body, "A1", safe_text)
        assert "eyJ" not in str(caught.value)
    entry = {"name": "HT_TURNOVER", "result": SECRET, "value": SECRET, "limit": [SECRET]}
    for extra in (entry, {"name": SECRET, "result": "PASS"}):
        payload = {**official(), "region": SECRET, "check_version": SECRET, "alpha_type": SECRET}
        payload["checks"] = [*payload["checks"], extra]
        result = judge(payload)
        assert result.lifecycle_state is S.CHECK_UNVERIFIED
        assert "eyJ" not in str(result)


REQUESTED = {"region": "USA", "universe": "TOP3000", "delay": 1}


@pytest.mark.parametrize(
    "grid",
    [
        {"region": "EUR"},
        {"universe": "TOP500"},
        {"delay": 0},
        {"delay": True},
        {"delay": 1.5},
        {"delay": "1"},
        {"region": None},
    ],
)
@pytest.mark.parametrize("place", ["root", "settings", "is", "is_settings"])
def test_a_response_for_another_grid_is_refused(grid: dict[str, Any], place: str) -> None:
    checks = official()["checks"]
    body: dict[str, Any] = {"is": {"checks": checks}}
    assert judge(body, requested=REQUESTED).lifecycle_state is S.SUBMITTABLE
    same = {**body, "settings": REQUESTED}
    assert judge(same, requested=REQUESTED).lifecycle_state is S.SUBMITTABLE
    if place == "root":
        body |= grid
    elif place == "settings":
        body["settings"] = grid
    else:
        body["is"] |= grid if place == "is" else {"settings": grid}
    result = judge(body, requested=REQUESTED)
    assert result.lifecycle_state is S.CHECK_UNVERIFIED
    assert next(iter(grid)) in result.report_summary["reason"]


def test_direct_calls_must_not_contain_two_grids() -> None:
    assert judge({**official(), "settings": {"delay": 0}}).lifecycle_state is S.CHECK_UNVERIFIED


@pytest.mark.parametrize("place", ["root", "is", "other"])
@pytest.mark.parametrize(
    ("extra", "state"),
    [
        ({"required_checks": ["NEW"]}, S.CHECK_UNVERIFIED),
        ({"required_checks": None}, S.CHECK_UNVERIFIED),
        ({"required_checks": "LOW_SHARPE"}, S.CHECK_UNVERIFIED),
        ({"required_checks": [1]}, S.CHECK_UNVERIFIED),
        ({"requires_submit_only_check": True}, S.UNVERIFIABLE_WITHOUT_SUBMIT),
        ({"requires_submit_only_check": None}, S.CHECK_UNVERIFIED),
        ({"requires_submit_only_check": "false"}, S.CHECK_UNVERIFIED),
        ({"checks": []}, S.CHECK_UNVERIFIED),
        ({"checks": None}, S.CHECK_UNVERIFIED),
    ],
)
def test_control_fields_count_in_every_envelope(
    place: str, extra: dict[str, Any], state: WQLifecycleState
) -> None:
    body: dict[str, Any] = {"is": {"checks": official()["checks"]}}
    if place == "root":
        body |= extra
    elif place == "is":
        body["is"] |= extra
    else:
        body["other"] = {"deep": [extra]}
    assert judge(body, requested=REQUESTED).lifecycle_state is state


@pytest.mark.parametrize("name", ["SELF_CORRELATION", "LOW_SHARPE", "POWER_POOL_CORRELATION"])
@pytest.mark.parametrize("key", ["value", "limit"])
@pytest.mark.parametrize("bad", ["0.5", True, [0.5], {"a": 1}, float("nan"), 10**400])
def test_a_malformed_number_on_a_blocking_check_is_refused(name: str, key: str, bad: Any) -> None:
    payload = with_required_checks({"checks": [{"name": name, "result": "PASS", key: bad}]})
    assert judge(payload, self_corr=0.6).lifecycle_state is S.CHECK_UNVERIFIED


@pytest.mark.parametrize("which", ["self_corr", "prod_corr"])
@pytest.mark.parametrize("bad", [None, True, "0.1", 1.01, -1.01, float("nan"), float("inf")])
def test_the_judge_itself_needs_both_endpoint_numbers(which: str, bad: Any) -> None:
    result = judge(official(), **{which: bad})
    assert result.lifecycle_state is S.CHECK_UNVERIFIED
    assert "no usable endpoint number" in result.report_summary["reason"]


def test_official_pass_above_its_own_limit_is_a_contradiction() -> None:
    entry = {"name": "PROD_CORRELATION", "result": "PASS", "value": 0.8, "limit": 0.7}
    result = judge(with_required_checks({"checks": [entry]}))
    assert result.lifecycle_state is S.CHECK_UNVERIFIED
    assert result.report_summary["reason"].startswith("Contradiction")


@pytest.mark.parametrize("name", sorted(UNCONFIRMED))
def test_unconfirmed_warnings_are_named_for_the_user(name: str) -> None:
    result = judge(official(**{name: "WARNING", "HT_TURNOVER": "WARNING"}))
    reason = result.report_summary["reason"]
    assert result.lifecycle_state is S.CHECK_UNVERIFIED
    assert reason.startswith("All required checks passed. The meaning of these warnings")
    assert name in reason and "HT_TURNOVER" not in reason
    assert result.report_summary["warnings"] == [name, "HT_TURNOVER"]
    waiting = judge(official(**{name: "WARNING", "SELF_CORRELATION": "PENDING"}))
    assert waiting.lifecycle_state is S.CHECKS_PENDING
    assert name in waiting.report_summary["reason"]


def test_a_final_fail_still_reports_contradiction_and_unknown_grid() -> None:
    payload = official(LOW_SHARPE="FAIL")
    result = judge(payload, prod_corr=0.9)
    assert result.lifecycle_state is S.CHECKS_FAIL
    assert "Contradiction: PROD_CORRELATION 0.9 >= 0.7" in result.report_summary["reason"]
    other = judge({**payload, "region": "GLB"})
    assert other.lifecycle_state is S.CHECKS_FAIL
    assert "GLB/delay 1" in other.report_summary["reason"]


def test_only_exact_names_are_correlation_checks() -> None:
    result = judge(official(INCORRECT_UNITS="FAIL"))
    assert result.lifecycle_state is S.CHECKS_FAIL


def test_a_blocking_endpoint_number_shows_limit_and_peers() -> None:
    entry = {"name": "SELF_CORRELATION", "result": "PENDING", "limit": 0.5}
    peers = (("B2", 0.65), ("C3", 0.55), ("D4", 0.1))
    result = judge(with_required_checks({"checks": [entry]}), self_corr=0.65, self_peers=peers)
    assert result.lifecycle_state is S.CORR_BLOCKED
    assert "SELF_CORRELATION 0.65 >= 0.5 (with B2, C3)" in result.report_summary["reason"]
    assert result.corr_blocked_ids == ("B2", "C3")
    limits = {"SELF_CORRELATION": 0.5, "PROD_CORRELATION": 0.7}
    assert result.report_summary["correlation_limits"] == limits


@pytest.mark.parametrize("result", ["PASS", "WARNING"])
@pytest.mark.parametrize("name", ["POWER_POOL_CORRELATION", "NEW_CORRELATION"])
def test_every_correlation_is_held_to_its_own_limit(name: str, result: str) -> None:
    def with_value(value: Any) -> Any:
        entry = {"name": name, "result": result, "value": value, "limit": 0.5}
        checks = with_required_checks({"checks": []})["checks"]
        return judge({"checks": [*checks, entry]}, requested={"region": "USA", "delay": 1})

    for value in (0.5, 0.5387, 1.01, -1.01, 2):
        verdict = with_value(value)
        assert verdict.lifecycle_state is S.CHECK_UNVERIFIED
        assert "unconfirmed_warnings" not in verdict.report_summary
        assert name in verdict.report_summary["reason"]
    if result == "PASS":
        assert with_value(0.49).lifecycle_state is S.SUBMITTABLE


@pytest.mark.parametrize("status", ["FAILED", "IN_PROGRESS", "failed", "NEW", 1])
def test_only_a_known_final_status_is_trusted(status: Any) -> None:
    assert judge({**official(), "status": "COMPLETE"}).lifecycle_state is S.SUBMITTABLE
    assert judge({**official(), "status": status}).lifecycle_state is S.CHECK_UNVERIFIED
    with pytest.raises(BrainReadError, match="not final"):
        parse_correlation("prod", {"max": 0.2, "status": status}, "A1", str)


def test_metadata_of_other_things_does_not_block() -> None:
    extra = {
        "themes": [{"region": "GLB", "delay": 0, "status": "IN_PROGRESS"}],
        "classifications": [{"source": "USER"}],
    }
    assert judge({**official(), **extra}).lifecycle_state is S.SUBMITTABLE


@pytest.mark.parametrize("place", ["body", "is", "check"])
@pytest.mark.parametrize("section", ["themes", "classifications"])
@pytest.mark.parametrize(
    "control",
    [
        {"required_checks": ["OTHER"]},
        {"requires_submit_only_check": True},
        {"submit_only": True},
        {"corr_blocked_ids": ["B2"]},
        {"checks": []},
    ],
)
def test_a_control_field_in_metadata_is_refused(
    control: dict[str, Any], section: str, place: str
) -> None:
    payload, extra = official(), {section: [{"name": "x", **control}]}
    if place == "body":
        payload |= extra
    elif place == "is":
        payload["is"] = {"checks": payload["checks"], **extra}
    else:
        payload["checks"][0] |= extra
    result = judge(payload)
    assert result.lifecycle_state is S.CHECK_UNVERIFIED
    reason = result.report_summary["reason"]
    assert next(iter(control)) in reason and "in an unknown place" in reason


def test_a_correlation_body_must_belong_to_the_alpha_and_agree_with_its_count() -> None:
    for kind, body in (("prod", {"max": 0.2}), ("self", correlation_body(0.2))):
        assert parse_correlation(kind, {**body, "alpha_id": "A1"}, "A1", str).value == 0.2
        for key in ("id", "alpha_id"):
            with pytest.raises(BrainReadError, match="another alpha"):
                parse_correlation(kind, {**body, key: "B2"}, "A1", str)
    with pytest.raises(BrainReadError, match="count"):
        parse_correlation("self", correlation_body(0.2) | {"count": 0}, "A1", str)


# ------------------------------------------------------------------ the response on two datasets


def ladder(**changes: str) -> dict[str, Any]:
    """The real list with other results. A repeated name changes in every entry."""
    checks = [
        {**item, "result": changes.get(item["name"], item["result"])}
        for item in REAL["ladder"]["checks"]
    ]
    return {"checks": checks, "region": "USA", "universe": "TOP3000", "delay": 1}


def test_the_real_response_on_two_datasets_is_judged() -> None:
    names = [item["name"] for item in REAL["ladder"]["checks"]]
    assert names.count("MATCHES_THEMES") == 2 and "LOW_2Y_SHARPE" not in names
    result = judge(ladder(), self_corr=0.5408, prod_corr=0.8359)
    assert result.lifecycle_state is S.CHECKS_FAIL
    assert result.report_summary["failed_names"] == [
        "LOW_SHARPE",
        "LOW_FITNESS",
        "IS_LADDER_SHARPE",
    ]
    assert "MATCHES_THEMES" in result.report_summary["warnings"]  # the worse of the two
    kept = [d for d in result.report_summary["check_details"] if d["name"] == "MATCHES_THEMES"]
    assert [d["result"] for d in kept] == ["PASS", "WARNING"]
    assert "IS_LADDER_SHARPE" in result.check_snapshot.required_checks
    assert "LOW_2Y_SHARPE" not in result.check_snapshot.required_checks


@pytest.mark.parametrize("first", ["PASS", "WARNING", "PENDING", "FAIL", "ERROR"])
@pytest.mark.parametrize("second", ["PASS", "WARNING", "PENDING", "FAIL", "ERROR"])
def test_a_repeated_informational_check_counts_with_its_worst_result(
    first: str, second: str
) -> None:
    def twice(one: str, two: str) -> WQEvaluationResult:
        payload = official()
        payload["checks"] += [{"name": "MATCHES_THEMES", "result": r} for r in (one, two)]
        return judge(payload)

    worst = min(first, second, key=["ERROR", "FAIL", "PENDING", "WARNING", "PASS"].index)
    once = judge(official(MATCHES_THEMES=worst))
    assert twice(first, second).lifecycle_state is once.lifecycle_state
    harmless = {first, second} <= {"PASS", "WARNING"}
    assert (once.lifecycle_state is S.SUBMITTABLE) is harmless


@pytest.mark.parametrize(
    "name", [*POLICY.required, "LOW_2Y_SHARPE", *POLICY.when_present, "POOL_ORTHOGONAL", "NEW"]
)
def test_any_other_repeated_check_is_refused(name: str) -> None:
    payload = official(**{name: "PASS"})
    assert judge(payload).lifecycle_state is S.SUBMITTABLE
    payload["checks"].append({"name": name, "result": "PASS"})
    result = judge(payload)
    assert result.lifecycle_state is S.CHECK_UNVERIFIED
    assert f"{name} appears more than once" in result.report_summary["reason"]


def test_a_repeated_check_that_the_response_requires_is_refused() -> None:
    payload = {**official(), "required_checks": ["MATCHES_THEMES"]}
    payload["checks"] += [{"name": "MATCHES_THEMES", "result": "PASS"}] * 2
    assert judge(payload).lifecycle_state is S.CHECK_UNVERIFIED


def test_exactly_one_of_the_two_sharpe_checks_must_pass() -> None:
    pair = list(POLICY.exactly_one)
    assert pair == ["LOW_2Y_SHARPE", "IS_LADDER_SHARPE"]
    for name in pair:
        assert judge(official(**{name: "PASS"})).lifecycle_state is S.SUBMITTABLE
        for bad in ("WARNING", "UNVERIFIED", "ERROR"):
            assert judge(official(**{name: bad})).lifecycle_state is S.CHECK_UNVERIFIED
        assert judge(official(**{name: "FAIL"})).lifecycle_state is S.CHECKS_FAIL
        assert judge(official(**{name: "PENDING"})).lifecycle_state is S.CHECKS_PENDING
    both = judge(official(LOW_2Y_SHARPE="PASS", IS_LADDER_SHARPE="PASS"))
    neither = judge(without("LOW_2Y_SHARPE"))
    for result in (both, neither):
        assert result.lifecycle_state is S.CHECK_UNVERIFIED
        assert "exactly one of" in result.report_summary["reason"]
    other = {**official(IS_LADDER_SHARPE="PASS"), "required_checks": ["LOW_2Y_SHARPE"]}
    assert judge(other).lifecycle_state is S.CHECK_UNVERIFIED
