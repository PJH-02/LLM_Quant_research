"""evolve: which fields may stand for a quantity, and how event fields become continuous.

The descriptions are copied from the real USA/TOP3000/delay 1 catalogue of 2026-12-25.
"""

from __future__ import annotations

from typing import Any

import pytest

from silos.worldquant.catalog import WQCatalog
from silos.worldquant.evolve import EvolveEngine
from silos.worldquant.grammar import GrammarError, Node, walk
from tests.unit.test_wq_evolve import (
    CATALOG,
    TEMPLATES,
    engine,
    policy,
    rebuilt,
    seed_spec,
    with_fields,
)

type Row = tuple[str, str, str]  # id, category, description
BY_ID = {t.id: t for t in TEMPLATES}

GOOD: dict[str, list[Row]] = {
    "estimate_revision": [
        ("a1", "analyst", "Median of Estimations of Net Profit - upcoming 4 years"),
        ("a2", "analyst", "Earnings per share - mean of estimations"),
        ("a3", "analyst", "Consensus estimate for earnings per share for current fiscal year"),
    ],
    "estimate_disagreement": [
        ("a4", "analyst", "Standard deviation of analyst estimates of EBITDA"),
        ("a5", "analyst", "Earnings per share - standard deviation of estimations"),
    ],
    "operating_profitability": [
        ("f1", "fundamental", "[Quarterly] Operating Income"),
        ("f2", "fundamental", "value of quarterly field: Operating Income"),
        ("f3", "fundamental", "Annual Gross Profit"),
    ],
    "earnings_yield": [("f4", "fundamental", "Quarterly net income (loss)")],
    "asset_growth": [("f5", "fundamental", "value of annual field: Total Assets (U.S.$)")],
    "low_volatility": [("p1", "pv", "Daily total return of the security")],
    "volume_attention": [("p2", "pv", "Average daily trading volume over the past 20 days.")],
    "sentiment_drift": [
        (
            "n1",
            "news",
            "Average positive sentiment score across articles for the stock on that day",
        ),
        ("n2", "sentiment", "Event Sentiment Score (0-100) based on the tone of the news"),
    ],
    "attention_overreaction": [
        ("n3", "news", "Total number of PR headlines mapped to the stock on that day (USA, D1)"),
        ("n4", "socialmedia", "relative sentiment volume"),
    ],
    "option_fear": [
        (
            "o1",
            "option",
            "Implied volatility of the at-the-money call for the stock with an expiration 10 days",
        ),
        ("o2", "option", "The average of IvCall30 and IvPut30"),
    ],
    "short_pressure": [
        ("s1", "shortinterest", "Integer percentile rank (1-100) of the stock’s short interest"),
    ],
}
BAD: dict[str, list[Row]] = {
    "estimate_revision": [
        ("b1", "analyst", "Mean estimate of earnings per share 4 weeks ago"),
        ("b2", "analyst", "Number of estimates of earnings per share"),
        ("b3", "analyst", "Mean estimate of net income, aggregated at industry level"),
    ],
    "estimate_disagreement": [("b4", "analyst", "Standard deviation of the price target")],
    "operating_profitability": [
        ("b5", "fundamental", "Operating income as a multiple of long-term debt"),
        ("b6", "fundamental", "EBITDA per diluted share"),
        ("b7", "fundamental", "Fiscal period end date for operating income"),
    ],
    "earnings_yield": [
        ("fnd3_q_retained_ear_fast_d1", "fundamental", "Retained earnings (net income kept)"),
        ("b8", "fundamental", "Net income growth over one year"),
    ],
    "asset_growth": [("b9", "fundamental", "Income taxes paid as % of total assets")],
    "low_volatility": [
        ("c1", "pv", "Cluster assignment based on returns"),
        ("c2", "pv", "Returns of an ETF"),
    ],
    "volume_attention": [("c3", "pv", "Volume weighted mean of Sentiment Average")],
    "sentiment_drift": [
        ("c4", "news", "Minimum positive sentiment score across pre-market news for the stock"),
        ("c5", "news", "Average negative sentiment score for the stock"),
        ("c6", "news", "Number of articles with positive sentiment"),
    ],
    "attention_overreaction": [
        ("c7", "socialmedia", "Number of predictions by an account across all assets"),
        ("c8", "news", "Number of words in the news story"),
    ],
    "option_fear": [("c9", "option", "Implied volatility ratio of the stock to SPY")],
    "short_pressure": [("d1", "shortinterest", "Sector percentile rank of short interest")],
}


def rows(*fields: Row, **changes: Any) -> list[dict[str, Any]]:
    return [{"id": i, "category": c, "description": d} | changes for i, c, d in fields]


def pool(e: EvolveEngine, template: str) -> set[str]:
    return {f for o in e._options if o.template.id == template for f in (*o.fields, *o.against)}


@pytest.mark.parametrize("template", sorted(GOOD))
def test_a_pool_holds_the_quantity_and_not_what_only_mentions_it(template: str) -> None:
    good, bad = GOOD[template], BAD[template]
    found = pool(engine(catalog=with_fields(*rows(*good, *bad))), template)
    assert {row[0] for row in good} <= found
    assert not {row[0] for row in bad} & found


def test_the_denominator_is_the_size_of_the_company() -> None:
    membership = ("subindustry_top2000_1_5", "pv", "Market cap membership indicator, subindustry")
    good = ("pv20_mktcap", "pv", "Market Cap")
    e = engine(catalog=with_fields(*rows(membership, good)))
    found = pool(e, "earnings_yield")
    assert "pv20_mktcap" in found and "subindustry_top2000_1_5" not in found


def test_both_sides_of_a_ratio_have_the_same_unit() -> None:
    template = BY_ID["earnings_yield"].model_copy(update={"exclude": None})
    share = ("ni_ps", "Fundamental", "Net income per share")
    price = ("cap_ps", "Price Volume", "Market cap per share")
    ratio = ("ni_growth", "Fundamental", "Net income growth in percent")
    e = engine(catalog=with_fields(*rows(share, price, ratio)), templates=[template])
    pairs = {(e._unit(f), e._unit(g)) for o in e._options for f in o.fields for g in o.against}
    assert pairs == {("amount", "amount"), ("per_share", "per_share")}
    assert "ni_growth" not in pool(e, "earnings_yield")

    raw = CATALOG.model_dump()
    raw["fields"] = [f for f in raw["fields"] if f["id"] not in ("net_income", "operating_income")]
    raw["fields"] += [raw["fields"][0] | row for row in rows(share)]
    e = engine(catalog=WQCatalog.model_validate(raw), templates=[template])
    assert "same unit" in e.unusable_templates["earnings_yield"]


def test_a_w1_field_is_swapped_only_for_a_copy_of_itself() -> None:
    total = "Total assets"
    extra = rows(
        ("tot", "Fundamental", total),
        ("tot_2", "Fundamental", "total  assets."),
        ("tot_fast_d1", "Fundamental", total),
        ("tot_3", "Fundamental", "Total current assets"),
        ("accruals", "Fundamental", "Comprehensive Accruals / Total Assets"),
        ("other", "Fundamental", total),  # the same words, but nothing shows the same number
        ("blank", "Fundamental", ""),
        ("blank_2", "Fundamental", ""),
    )
    seeds = [seed_spec(f"rank(ts_mean({name}, 21))") for name in ("tot", "volume", "blank")]
    e = engine(catalog=with_fields(*extra), w1_seeds=seeds)
    pools = [part.hypothesis.pools for part, _ in e._w1]
    assert pools == [({"tot", "tot_2", "tot_fast_d1"},), ({"volume"},), ({"blank"},)]
    part = e._w1[1][0]
    assert e._replacements(part.hypothesis, "volume") == []
    e._limit = 60
    e._set_caps()
    swapped = rebuilt(e, e._new([part], ()), "rank(ts_mean(vwap, 21))")
    assert e._broken(swapped)


# ------------------------------------------------------------------ event fields


def test_generated_event_fields_are_filled_and_smoothed() -> None:
    news = 0
    for seed in range(30):
        e = engine(seed=seed)
        for trial in e.run(12)["trials"]:
            tree = e.grammar.parse(trial["expression"])
            places = e._operands(tree)
            events = {n.value for _, n in walk(tree) if n.kind == "field"} & e._events.keys()
            assert set(places.values()) == events
            news += bool(events)
            assert not e._too_complex(tree)
    assert news > 30


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "rank(ts_rank(vec_avg(nws_sentiment), 63))",
            "rank(ts_rank(ts_mean(ts_backfill(vec_avg(nws_sentiment), lookback=21), 21), 63))",
        ),
        (
            "rank(ts_delta(scl_sentiment, 5))",
            "rank(ts_delta(ts_mean(ts_backfill(scl_sentiment, lookback=21), 5), 5))",
        ),
        (  # filled for another time, and not averaged
            "rank(ts_zscore(ts_backfill(scl_buzz, 60), 63))",
            "rank(ts_zscore(ts_mean(ts_backfill(scl_buzz, lookback=21), 21), 63))",
        ),
        (  # the average is the idea here
            "rank(ts_mean(ts_backfill(vec_sum(nws_item_volume), 21), 5))",
            "rank(ts_mean(ts_mean(add(vec_sum(nws_item_volume), 0, filter=true), 5), 5))",
        ),
        ("rank(ts_rank(net_income, 63))", "rank(ts_rank(net_income, 63))"),
    ],
)
def test_a_w1_seed_on_an_event_field_is_made_continuous(text: str, expected: str) -> None:
    e = engine(w1_seeds=[seed_spec(text)])
    assert not e.rejected_seeds
    part, changes = e._w1[0]
    assert e.grammar.render(part.tree) == expected
    assert bool(changes) is (text != expected)
    assert all(" -> " in change for change in changes)
    # Written that way from the start, it is the same idea and nothing is left to change.
    again, unchanged = engine(w1_seeds=[seed_spec(expected)])._w1[0]
    assert again.tree == part.tree and not unchanged
    assert again.hypothesis.horizon == part.hypothesis.horizon


def test_preparation_is_no_part_of_the_idea() -> None:
    e = engine()
    bare = e.grammar.parse("rank(ts_rank(scl_sentiment, 63))")
    full, _ = e._prepared(bare, "medium")
    assert e.niche(full) == e.niche(bare)
    assert e.profile(full) == e.profile(bare)
    assert e._idea(full) == bare
    for moved, window in zip(e._neighbours(full), ("21", "126"), strict=True):
        assert (
            moved
            == e._prepared(e.grammar.parse(f"rank(ts_rank(scl_sentiment, {window}))"), "medium")[0]
        )


def test_variation_leaves_the_preparation_alone() -> None:
    e = engine(w1_seeds=[seed_spec("rank(ts_rank(scl_sentiment, 63))")])
    part = e._w1[0][0]
    seen = set()
    for _ in range(200):
        edited = e._edit(part)
        assert edited is not None
        tree, change = edited[0].tree, edited[1]
        seen.add(change)
        assert list(e._operands(tree)) == [(0, 0)]
        inside = [n.value for _, n in walk(tree.args[0].args[0]) if n.kind != "field"]
        assert inside == ["ts_mean", "ts_backfill", "21", "21"]
    assert "rank -> zscore" in seen


def test_a_missing_count_carries_no_old_attention() -> None:
    """Whether BRAIN has no story or no coverage that day is unknown. Old stories are not new."""
    fields = rows(
        ("heads", "News", "Raw count of mapped RavenPack Web headlines per stock-day (D1)"),
        ("arts", "News", "Total number of news articles considered for the entity."),
        ("norm", "News", "News headline count normalized by a reference or average value."),
        ("tone", "News", "Average sentiment of the number of news items"),
    )
    e = engine(catalog=with_fields(*fields))

    def text(name: str, reducer: str | None = None) -> str:
        return e.grammar.render(e._operand(name, "medium", reducer))

    assert text("heads") == "ts_mean(add(heads, 0, filter=true), 21)"
    assert text("arts") == "ts_mean(add(arts, 0, filter=true), 21)"
    assert text("nws_item_volume", "vec_sum").startswith("ts_mean(add(vec_sum(nws_item_volume), 0")
    for name in ("norm", "tone", "scl_buzz"):  # zero would be a statement about these
        assert text(name) == f"ts_mean(ts_backfill({name}, lookback=21), 21)"

    tree = e.grammar.parse("rank(ts_rank(ts_mean(add(heads, 0, filter=true), 21), 63))")
    assert e._idea(tree) == e.grammar.parse("rank(ts_rank(heads, 63))")
    assert e.grammar.parse(e.grammar.render(tree)) == tree
    assert e._too_complex(tree) is None
    moved, _ = e._neighbours(tree)
    assert "filter=true), 21), 21)" in e.grammar.render(moved)


def test_a_seed_that_fills_a_count_is_changed_and_says_so() -> None:
    e = engine(w1_seeds=[seed_spec("rank(ts_rank(ts_backfill(vec_sum(nws_item_volume), 60), 63))")])
    part, changes = e._w1[0]
    assert "ts_backfill" not in e.grammar.render(part.tree) and any("60" in c for c in changes)


@pytest.mark.parametrize(
    "text",
    [
        "rank(add(close, 1, filter=true))",
        "rank(add(close, volume, filter=true))",
        "rank(add(close, 0, filter=false))",
        "rank(add(close, 0, filter=1))",
        "rank(subtract(close, 0, filter=true))",
        "rank(zero_fill(close))",
        "rank(add(1, 0, filter=true))",
    ],
)
def test_only_the_zero_for_a_missing_day_may_be_written(text: str) -> None:
    with pytest.raises(GrammarError):
        engine().grammar.parse(text)


def test_without_that_option_counts_cannot_be_used() -> None:
    raw = CATALOG.model_dump()
    next(o for o in raw["operators"] if o["name"] == "add")["definition"] = "add(x, y), x + y"
    e = engine(catalog=WQCatalog.model_validate(raw))
    assert "filter" in e.grammar.excluded_fields["nws_item_volume"]
    assert "scl_buzz" in e.grammar.fields and e.run(6)["trials"]


def test_the_kind_of_field_decides_the_preparation() -> None:
    fields = rows(("rep_v", "Fundamental", "Operating Income"), type="VECTOR")
    e = engine(catalog=with_fields(*fields))
    text = e.grammar.render(e._operand("rep_v", "medium", "vec_avg"))
    assert text == "ts_backfill(vec_avg(rep_v), lookback=252)"
    assert e._operand("net_income", "medium") == Node("field", "net_income")


def test_without_the_operators_event_fields_cannot_be_used() -> None:
    raw = CATALOG.model_dump()
    raw["operators"] = [o for o in raw["operators"] if o["name"] != "ts_backfill"]
    e = engine(catalog=WQCatalog.model_validate(raw))
    assert (
        e.grammar.excluded_fields["scl_sentiment"] == "has days without a value, needs ts_backfill"
    )
    assert "sentiment_drift" in e.unusable_templates
    assert e.run(6)["trials"]


def test_a_broken_pattern_is_refused_when_the_policy_is_read() -> None:
    with pytest.raises(ValueError, match="regular expression"):
        policy(not_per_stock=["(open"])


@pytest.mark.parametrize(
    "inner",
    [
        "scl_buzz",  # its rule fills with the last value
        "ts_backfill(scl_buzz, 21)",
        "ts_mean(scl_buzz, 5)",
        "returns",  # no rule: a missing price is unknown and not zero
        "ts_delta(close, 5)",
        "vec_sum(nws_item_volume) + 1",
        "ts_mean(vec_sum(nws_item_volume), 5)",
        "-vec_sum(nws_item_volume)",
    ],
)
def test_a_zero_is_refused_where_no_rule_asks_for_it(inner: str) -> None:
    e = engine(w1_seeds=[seed_spec(f"rank(ts_mean(add({inner}, 0, filter=true), 21))")])
    (refused,) = e.rejected_seeds
    assert not e._w1 and "only a raw count may be zero" in str(refused)


@pytest.mark.parametrize("times", [1, 2, 3])
def test_a_count_may_say_zero_itself(times: int) -> None:
    text = "vec_sum(nws_item_volume)"
    for _ in range(times):
        text = f"add({text}, 0, filter=true)"
    e = engine(w1_seeds=[seed_spec(f"rank(ts_mean({text}, 21))")])
    ((part, _),) = e._w1
    assert e.grammar.render(part.tree).count("filter=true") == 1 and not e.rejected_seeds


def test_a_seed_says_what_was_left_out() -> None:
    e = engine(w1_seeds=[seed_spec("rank(rank(ts_mean(returns, 21)))")])
    ((_, changes),) = e._w1
    assert any("the same" in change for change in changes)
