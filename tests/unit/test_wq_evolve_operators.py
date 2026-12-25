"""evolve: what every operator of the real catalogue may do, and why the others are left out."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from silos.worldquant.catalog import WQCatalog
from silos.worldquant.grammar import GrammarError, walk
from tests.unit.test_wq_evolve import CATALOG, POLICY, engine, seed_spec

OPERATORS = json.loads(
    (Path(__file__).parents[1] / "fixtures/wq/real_operators.json").read_text(encoding="utf-8")
)["operators"]
REAL = WQCatalog.model_validate(
    CATALOG.model_dump() | {"operators": [o | {"description": ""} for o in OPERATORS]}
)
SEED_ONLY = {"hump", "ts_delay", "group_neutralize", "vector_neut", "ts_arg_max", "ts_arg_min"}
GENERATED = {"ts_median", "ts_scale", "quantile"}


def test_every_real_operator_has_a_role_or_a_reason() -> None:
    e = engine(catalog=REAL)
    names = {o["name"] for o in OPERATORS}
    assert len(OPERATORS) == len(names) == 85
    assert e.grammar.signatures.keys() == e.grammar.role_of.keys()  # every role fits its text
    assert SEED_ONLY | GENERATED <= e.grammar.signatures.keys()
    assert e.grammar.excluded == {n: POLICY.exclusion_reasons[n] for n in e.grammar.excluded}
    # zero_fill is no name of BRAIN: it stands for add(x, 0, filter=true).
    assert names | {"zero_fill"} == e.grammar.signatures.keys() | e.grammar.excluded.keys()
    assert POLICY.exclusion_reasons.keys() <= names  # no reason for a name that does not exist


def test_only_the_simple_operators_are_generated() -> None:
    used: set[str] = set()
    for seed in range(25):
        e = engine(catalog=REAL, seed=seed)
        for trial in e.run(12)["trials"]:
            tree = e.grammar.parse(trial["expression"])
            used |= {n.value for _, n in walk(tree) if n.kind == "op"}
    assert used >= GENERATED
    assert not used & SEED_ONLY


@pytest.mark.parametrize(
    ("text", "direction"),
    [
        ("rank(ts_median(close, 21))", 1),
        ("-rank(ts_scale(close, 21))", -1),
        ("quantile(-ts_mean(close, 21))", -1),
        ("hump(-rank(ts_mean(close, 21)))", -1),
        ("rank(ts_delay(ts_sum(returns, 252), 21))", 1),
        ("rank(group_neutralize(-ts_mean(close, 21), industry))", -1),
        ("vector_neut(-rank(ts_mean(close, 21)), rank(cap))", -1),
        ("vector_neut(rank(ts_mean(close, 21)), -rank(cap))", 1),  # the sign of y has no effect
        ("rank(ts_arg_max(close, 252))", 1),
        ("-rank(ts_arg_max(close, 252))", -1),
        ("rank(ts_arg_max(-close, 252))", None),
        ("rank(ts_arg_min(close - vwap, 252))", None),
        # Between 0 and 1, so the reversed input gives 1 - y. Alone that is a plain reversal,
        ("rank(ts_scale(-returns, 21))", -1),
        ("rank(ts_mean(rank(-returns), 21))", -1),
        ("ts_zscore(rank(-returns), 21)", -1),
        ("rank(1 - ts_scale(returns, 21))", -1),
        ("rank(ts_scale(-returns, 21) - rank(ts_mean(close, 21)))", -1),
        ("ts_corr(rank(-returns), volume, 21)", -1),
        ("scale(ts_scale(-returns, 21))", -1),
        # but not beside another input that varies.
        ("rank(ts_scale(-returns, 21) * close)", None),
        ("rank(ts_rank(-returns, 21) * close)", None),
        ("rank(close / ts_scale(-returns, 21))", None),
        ("rank(ts_mean(rank(-returns) * volume, 21))", None),
        ("rank(ts_mean(group_rank(-returns, sector) * volume, 21))", None),
        ("rank(ts_mean((1 - returns) * volume, 21))", None),
        ("vector_neut(ts_scale(-returns, 21), close)", None),
        ("rank(ts_mean(scale(rank(-returns)), 21))", None),  # 1 - y over another sum each day
        ("rank(-ts_scale(-returns, 21) * close)", None),  # (y - 1) * z
        ("rank((ts_mean(close - vwap, 5) + 1) * volume)", None),
        # These reverse exactly, or nothing is reversed at all.
        ("rank(ts_mean((rank(returns) - 0.5) * volume, 21))", 1),
        ("rank(ts_zscore(-returns, 21) * close)", -1),
        ("rank(ts_scale(returns, 21) * close)", 1),
        ("rank(-ts_scale(returns, 21) * close)", -1),
        ("rank(ts_mean((returns + 1) * volume, 21))", 1),
        ("vector_neut(ts_scale(returns, 21), ts_scale(-close, 21))", 1),
    ],
)
def test_direction_of_a_seed(text: str, direction: int | None) -> None:
    e = engine(catalog=REAL)
    assert e.grammar.signed(e.grammar.parse(text))[0] == direction
    e = engine(catalog=REAL, w1_seeds=[seed_spec(text)])
    if direction is None:
        assert "direction" in e.rejected_seeds[0]["reason"]
    else:
        assert e._w1[0][0].hypothesis.direction == direction


@pytest.mark.parametrize(
    "text",
    [
        "vector_neut(rank(close), rank(2 * close))",
        "rank(vector_neut(close, 1))",
        "rank(vector_neut(close, vwap) - vector_neut(close, 3 * vwap))",
        "rank(ts_arg_max(close, 21) - ts_arg_max(2 * close, 21))",
        "rank(ts_arg_max(5, 21))",
        "rank(group_neutralize(2, industry))",
        "rank(ts_delay(close, 5) - ts_delay(close, 5))",
        "vector_neut(close, industry)",
        "group_neutralize(close, volume)",
        "hump(close, hump=0.5)",
    ],
)
def test_constant_or_mistyped_uses_are_refused(text: str) -> None:
    with pytest.raises(GrammarError):
        engine(catalog=REAL).grammar.parse(text)


@pytest.mark.parametrize(
    "text",
    [
        "vector_neut(ts_scale(returns, 21), ts_scale(-returns, 21))",
        "rank(ts_scale(returns, 21) / ts_scale(-returns, 21))",
        "rank(ts_scale(returns, 21) - ts_scale(-returns, 21))",  # 2 * y - 1
        "rank(ts_scale(-returns, 21) * close + ts_scale(returns, 21) * volume)",
    ],
)
def test_an_offset_is_no_proof_that_two_inputs_are_the_same(text: str) -> None:
    engine(catalog=REAL).grammar.parse(text)


@pytest.mark.parametrize(
    "text",
    [
        "rank(ts_scale(returns, 21) + ts_scale(-returns, 21))",  # always 1
        "rank(rank(rank(-close)) + rank(rank(close)))",
        "ts_corr(ts_scale(returns, 21), ts_scale(-returns, 21), 21)",
        "rank(ts_delta(close + 1, 5) - ts_delta(close, 5))",
    ],
)
def test_a_constant_is_found_behind_an_offset(text: str) -> None:
    with pytest.raises(GrammarError):
        engine(catalog=REAL).grammar.parse(text)


def test_an_unproven_reversal_has_a_shape_of_its_own() -> None:
    e = engine(catalog=REAL)

    def shape(text: str) -> str:
        return e.profile(e.grammar.parse(text)).shape

    plain = "rank(ts_scale(returns, 21) * close)"
    assert shape(plain) != shape("rank(ts_scale(-returns, 21) * close)")
    assert shape(plain) != shape("rank((ts_scale(returns, 21) + 1) * close)")
    assert shape(plain) == shape("-rank(ts_scale(returns, 63) * close)")
    assert shape("rank(ts_scale(returns, 21))") == shape("rank(ts_scale(-returns, 21))")


def test_the_high_of_a_reversed_input_is_another_thing() -> None:
    engine(catalog=REAL).grammar.parse("rank(ts_arg_max(close, 21) - ts_arg_max(-close, 21))")
    engine(catalog=REAL).grammar.parse("rank(ts_delay(close, 5) - close)")


def test_recency_is_its_own_structure() -> None:
    e = engine(catalog=REAL)
    niche = e.niche(e.grammar.parse("rank(ts_arg_max(close, 252))"))
    assert (niche.structure, niche.horizon) == ("recency", "long")


def test_reasons_are_sentences_for_a_person() -> None:
    for reason in set(POLICY.exclusion_reasons.values()):
        assert len(reason.split()) >= 6
        assert not re.search(r"MATRIX|VECTOR|infix|argument|signature", reason)


Z = "add({}, 0, filter=true)"


@pytest.mark.parametrize(
    "text",
    [
        "rank(ts_mean(scale(2 * returns) - 2 * scale(returns), 21))",
        "rank(ts_mean(scale(returns / 2) + scale(-3 * returns) * 2, 21))",
        "rank(ts_mean(scale(2 * returns) / close, 21))",
    ],
)
def test_the_size_of_the_input_of_scale_is_no_difference(text: str) -> None:
    engine(catalog=REAL).grammar.parse(text)


@pytest.mark.parametrize(
    "text",
    [
        "rank(ts_mean(scale(2 * returns) - scale(returns), 21))",
        "rank(ts_mean(scale(-2 * returns) + scale(returns), 21))",
        "rank(ts_mean(scale(returns / 4) / scale(returns), 21))",
        f"rank(ts_mean({Z.format(Z.format('returns'))} / {Z.format('returns')}, 21))",
        f"rank(ts_mean(ts_std_dev({Z.format(Z.format('returns'))} - {Z.format('returns')}, 21), 21))",
        f"rank(ts_mean({Z.format('-' + Z.format('returns'))} + {Z.format('returns')}, 21))",
        f"rank({Z.format(Z.format('returns') + ' * 2')} - 2 * {Z.format('returns')})",
        "rank(ts_mean(zscore(zscore(returns)) - zscore(returns), 21))",
        "rank(ts_mean(vector_neut(vector_neut(returns, close), close) / vector_neut(returns, close), 21))",
    ],
)
def test_the_same_values_in_another_dress_are_refused(text: str) -> None:
    with pytest.raises(GrammarError, match="cancels its inputs|same input twice"):
        engine(catalog=REAL).grammar.parse(text)


@pytest.mark.parametrize(
    ("text", "short"),
    [
        *((f"{op}({op}(returns))", f"{op}(returns)") for op in ("rank", "zscore", "scale")),
        *((f"{op}({op}(returns))", f"{op}(returns)") for op in ("quantile", "normalize")),
        *(
            (f"{op}({op}(returns, industry), industry)", f"{op}(returns, industry)")
            for op in ("group_rank", "group_zscore", "group_neutralize")
        ),
        ("vector_neut(vector_neut(returns, close), close)", "vector_neut(returns, close)"),
        (f"rank({Z.format(Z.format(Z.format('returns')))})", f"rank({Z.format('returns')})"),
    ],
)
def test_a_repeated_operator_that_changes_nothing_is_left_out(text: str, short: str) -> None:
    grammar = engine(catalog=REAL).grammar
    tree, changes = grammar.read(text)
    assert tree == grammar.parse(short) and changes and "the same" in changes[0]


@pytest.mark.parametrize(
    "text",
    [
        "rank(zscore(returns))",
        "group_neutralize(group_neutralize(returns, industry), subindustry)",
        "vector_neut(vector_neut(returns, close), volume)",
        "rank(ts_mean(ts_mean(returns, 5), 5))",
        f"rank({Z.format('returns / ' + Z.format('volume'))})",  # may divide by zero
        f"rank({Z.format('returns + ' + Z.format('volume'))})",
    ],
)
def test_a_second_operator_that_changes_something_stays(text: str) -> None:
    assert engine(catalog=REAL).grammar.read(text)[1] == []
