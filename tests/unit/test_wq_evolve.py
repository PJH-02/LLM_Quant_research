"""evolve: typed grammar, hypothesis-bound variation, caps, learning and robustness (offline)."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import replace as dc_replace
from pathlib import Path
from statistics import median
from typing import Any

import pytest
from pydantic import ValidationError

from adapters.genomic_wqb import module_guard
from adapters.genomic_wqb.headless_runner import WQCandidateSpec, WQSimOutcome
from core.contracts import WQLifecycleState, ZoneId
from core.exceptions import BudgetExceededError, PolicyViolationError
from core.paths import REPO_ROOT
from core.zones import load_zone_config
from registry.ledger import AppendOnlyLedger
from silos.worldquant import cli
from silos.worldquant.catalog import CatalogOperator, WQCatalog, load_catalog
from silos.worldquant.evolve import Candidate, EvolveEngine, Part, report_lines
from silos.worldquant.evolve_policy import EvolvePolicy, load_policy, load_templates
from silos.worldquant.grammar import Grammar, GrammarError, Node, parse_signature, walk
from silos.worldquant.judge import evaluate_tier2_submission_checks
from silos.worldquant.reports import append_report, read_entries, report_path
from tests.wq_official import with_required_checks

CATALOG_PATH = REPO_ROOT / "tests" / "fixtures" / "wq" / "catalog_test_fixture.json"
CATALOG = load_catalog(CATALOG_PATH)
POLICY = load_policy()
TEMPLATES = load_templates()
GRID = {"region": "USA", "universe": "TOP3000", "delay": 1}
RC = "wq_rc_main"
Score = Callable[[str], dict[str, Any]]


class SyntheticRunner:
    """Stands in for the guarded runner; ``score`` invents the result of an expression."""

    def __init__(self, score: Score) -> None:
        self.score = score
        self.calls: list[WQCandidateSpec] = []

    def iter_batch(
        self,
        candidates: Iterable[Any],
        *,
        campaign_id: str,
        check_account: str | None = None,
    ) -> Iterator[WQSimOutcome]:
        assert check_account == RC
        yield from map(self._one, candidates)

    def _one(self, spec: WQCandidateSpec) -> WQSimOutcome:
        self.calls.append(spec)
        given = {"sharpe": 0.8, "turnover": 0.3, "drawdown": 0.1, "corr": 0.2, "result": None}
        given |= self.score(spec.expression)
        if "accepted_then_lost" in given:  # as in AR-14: BRAIN took the job, the result is missing
            lost = {"error": "poll timeout"}
            slots = given["accepted_then_lost"]
            state = WQLifecycleState.SYNTAX_VALID
            return WQSimOutcome(spec, RC, None, state, lost, None, False, slots)
        if "error" in given:
            return WQSimOutcome(
                spec,
                RC,
                None,
                WQLifecycleState.SYNTAX_VALID,
                {"error": given["error"]},
                None,
                False,
                0,
            )
        corr = given["corr"]
        passed = "PASS" if given["sharpe"] >= 1.25 else "FAIL"
        checks = [
            {"name": "LOW_SHARPE", "result": given["result"] or passed},
            {"name": "SELF_CORRELATION", "result": "FAIL" if corr >= 0.7 else "PASS"},
            *({"name": name, "result": "WARNING"} for name in given.get("warnings", ())),
            {
                "name": "POWER_POOL_CORRELATION",
                "result": "PASS",
                "value": given.get("power_pool", 0.1),
                "limit": 0.5,
            },
        ]
        alpha = f"a{len(self.calls)}"
        result = evaluate_tier2_submission_checks(
            alpha,
            RC,
            "research_consultant",
            with_required_checks({"checks": checks, **GRID}),
            self_corr=corr,
            prod_corr=corr / 2,
        )
        metrics = {
            "Sharpe": given["sharpe"],
            "Turnover": given["turnover"],
            "Drawdown": given["drawdown"],
            "Fitness": 1.0,
            "Return": 0.1,
        }
        state = WQLifecycleState.METRIC_CHECKED
        return WQSimOutcome(spec, RC, alpha, state, {"metrics": metrics}, result, False, 1)


def engine(score: Score = lambda _: {}, **options: Any) -> EvolveEngine:
    options = {
        "account": RC,
        "campaign_id": "test",
        "seed": 0,
        "policy": POLICY,
        "templates": TEMPLATES,
        "record": lambda _: None,
    } | options
    return EvolveEngine(SyntheticRunner(score), options.pop("catalog", CATALOG), **options)


def seed_spec(expression: str, **changes: Any) -> WQCandidateSpec:
    genome = {"source_atom_ids": ["ATOM-1"], "economic_idea": "slow reaction", "family": "drift"}
    return dc_replace(
        WQCandidateSpec(expression, dict(GRID), genome, "drift", "w1_knowledge"), **changes
    )


def bare(e: EvolveEngine, expression: str) -> Candidate:
    """A candidate without a hypothesis."""
    return Candidate("c1", (), e.grammar.parse(expression))


def simulate(e: EvolveEngine, expression: str) -> tuple[WQSimOutcome, Any]:
    spec = WQCandidateSpec(expression, dict(GRID), None, "bare", "evolve")
    (outcome,) = e._runner.iter_batch([spec], campaign_id="test", check_account=RC)
    return outcome, e._measure(outcome)


def policy(**changes: Any) -> EvolvePolicy:
    return EvolvePolicy.model_validate(POLICY.model_dump() | changes)


# ------------------------------------------------------------------ grammar


def signature(
    name: str, definition: str, category: str = "Time Series"
) -> list[tuple[str, str, bool]]:
    operator = CatalogOperator(
        name=name, category=category, scope=("REGULAR",), definition=definition, description=""
    )
    return [(p.name, p.kind, p.by_keyword) for p in parse_signature(operator)]


@pytest.mark.parametrize(
    ("name", "definition", "expected"),
    [
        ("ts_decay_linear", "ts_decay_linear(x, d, dense=false)", ["x", "d"]),
        ("winsorize", "winsorize(x, std=4)", ["x"]),
        ("add", "add(x, y, filter = false), x + y", ["x", "y"]),
        ("multiply", "multiply(x ,y, ... , filter=false), x * y", ["x", "y"]),
        ("max", "max(x, y, ..)", ["x", "y"]),
        ("ts_backfill", 'ts_backfill(x,lookback = d, k=1, ignore="NAN")', ["x", "lookback"]),
        ("ts_quantile", "ts_quantile(x,d, driver=“gaussian” )", ["x", "d"]),
        ("quantile", "quantile(x, driver = gaussian, sigma = 1.0)", ["x"]),
        ("reverse", " - x", ["x"]),
    ],
)
def test_signature_is_read_from_the_definition(
    name: str, definition: str, expected: list[str]
) -> None:
    assert [arg[0] for arg in signature(name, definition)] == expected


def test_argument_kinds() -> None:
    assert signature("ts_corr", "ts_corr(x, y, d)") == [
        ("x", "MATRIX", False),
        ("y", "MATRIX", False),
        ("d", "WINDOW", False),
    ]
    assert signature("vec_avg", "vec_avg(x)", "Vector") == [("x", "VECTOR", False)]
    assert signature("group_rank", "group_rank(x, group)", "Group")[1] == ("group", "GROUP", False)
    assert signature("ts_backfill", "ts_backfill(x, lookback = d)")[1] == (
        "lookback",
        "WINDOW",
        True,
    )


@pytest.mark.parametrize(
    ("name", "definition"),
    [
        ("less", "input1 < input2"),
        ("if_else", "if_else(input1, input2, input 3)"),
        ("quantile", "quantile(x, driver = something, sigma = 1.0)"),
        ("bucket", 'bucket(rank(x), range="0, 1, 0.1" or buckets = "2,5")'),
        ("group_mean", "group_mean(x, weight, group)"),
        ("kth_element", "kth_element(x, d, k)"),
        ("ts_step", "ts_step(1)"),
        ("rank", "rank(x"),
        ("rank", "rank(x), rank(x, y)"),
        ("rank", "zscore(x)"),
        ("rank", ""),
        ("rank", "rank(x, rate=2, y)"),
        ("rank", "rank(x, x)"),
        ("rank", "rank(x, x=0)"),
        ("ts_mean", "ts_mean(x, d, d=10)"),
        ("ts_mean", "ts_mean(x, ..., d)"),
        ("divide", "divide(x,y), x * y"),
        ("divide", "divide(x,y), y / x"),
        ("rank", "rank(x), a != b"),
        ("rank", "rank(x, ..., ...)"),
    ],
)
def test_unclear_definitions_are_refused(name: str, definition: str) -> None:
    with pytest.raises(GrammarError):
        signature(name, definition)


def test_excluded_operators_are_listed_with_a_reason() -> None:
    grammar = Grammar(CATALOG, POLICY.roles, POLICY.commutative, 0.0, POLICY.exclusion_reasons)
    explained = {"less", "if_else", "kth_element", "bucket", "group_mean"}
    explained |= {"abs", "max", "signed_power"}
    assert set(grammar.excluded) == explained | {"combo_a"}
    assert all(grammar.excluded[n] == POLICY.exclusion_reasons[n] for n in explained)
    assert "regular" in grammar.excluded["combo_a"]
    assert all(grammar.excluded.values())
    assert "SYMBOL" in grammar.excluded_fields["ticker"]


def with_fields(*extra: dict[str, Any]) -> WQCatalog:
    raw = CATALOG.model_dump()
    base = next(f for f in raw["fields"] if f["id"] == "cap")
    return WQCatalog.model_validate(raw | {"fields": [*raw["fields"], *(base | e for e in extra)]})


def test_unusable_names_are_listed() -> None:
    raw = with_fields(
        *({"id": name} for name in ("a-b", "true", "NaN", "class", "rank"))
    ).model_dump()
    new = next(o for o in raw["operators"] if o["name"] == "bucket")
    new |= {"name": "brand_new", "definition": "brand_new(x)"}  # readable, but nobody judged it
    e = engine(catalog=WQCatalog.model_validate(raw))
    result = e.run(1)
    assert "result type" in result["excluded_operators"]["brand_new"]
    names = {"a-b", "true", "NaN", "class", "rank", "ticker", "rare_income"}
    listed = result["excluded_fields"]
    assert {name for row in listed.values() for name in row["fields"]} == names
    assert listed["coverage below 0.5"] == {"count": 1, "fields": ["rare_income"]}
    assert sum(row["count"] for row in listed.values()) == 7
    assert not names & e.grammar.fields.keys()


def test_thin_field_is_refused_in_a_seed_too() -> None:
    e = engine(w1_seeds=[seed_spec("rank(ts_mean(rare_income, 63))")])
    assert "coverage below 0.5" in e.rejected_seeds[0]["reason"]


def test_vector_fields_need_a_reducing_operator() -> None:
    raw = CATALOG.model_dump()
    raw["operators"] = [o for o in raw["operators"] if not o["name"].startswith("vec_")]
    e = engine(catalog=WQCatalog.model_validate(raw))
    assert e.run(20)["trials"]
    assert e.grammar.excluded_fields["nws_sentiment"] == "no usable operator reads a VECTOR"


@pytest.mark.parametrize(
    "text",
    [
        "rank(ts_mean(returns, 5) / 0)",
        "rank(ts_mean(returns, 5) * 0)",
        "rank(0 / ts_mean(returns, 5))",
        "ts_mean(1, 5)",
        "rank(1 - 1)",
        "rank(returns + (2 * 3))",
        "rank(ts_mean(returns - returns, 5))",
        "rank(ts_mean(returns / (2 * returns), 5))",
        "ts_corr(returns, -returns, 21)",
        "rank(multiply(close, volume) - multiply(volume, close))",
        "rank(sector)",
    ],
)
def test_constant_parts_are_refused(text: str) -> None:
    with pytest.raises(GrammarError):
        engine().grammar.parse(text)


@pytest.mark.parametrize(
    "text",
    [
        "rank(ts_mean(close, 5) / ts_mean(close, 21))",
        "rank((ts_mean(close, 5) + 1) / ts_mean(close, 5))",
        "rank((close - vwap) / (close + vwap))",
        "ts_corr(close / vwap, vwap, 21)",
        "rank(ts_mean(close + 1, 5) / ts_mean(close, 5))",
        "rank(close * close)",
    ],
)
def test_related_inputs_are_not_identical(text: str) -> None:
    engine().grammar.parse(text)


@pytest.mark.parametrize(
    "text",
    [
        "rank(ts_mean(-2 * close, 5) / ts_mean(close, 5))",
        "rank((close - vwap) / (vwap - close))",
        "rank((close + 1) - close)",
        "ts_corr(close + 1, -close, 21)",
        "rank(ts_std_dev(-close, 5) / ts_std_dev(close, 5))",
        "rank(rank(2 * close) - rank(close))",
    ],
)
def test_rewritten_constants_are_refused(text: str) -> None:
    with pytest.raises(GrammarError):
        engine().grammar.parse(text)


@pytest.mark.parametrize("window", ["9" * 400, "0" * 5 + "1", "10000000000"])
def test_absurd_look_back_is_a_rejected_seed(window: str) -> None:
    e = engine(w1_seeds=[seed_spec(f"rank(ts_mean(close, {window}))")])
    assert len(e.rejected_seeds) == 1


def test_deep_expression_is_a_rejected_seed() -> None:
    e = engine(w1_seeds=[seed_spec("rank(ts_mean(" + "close + " * 300 + "close, 5))")])
    assert "nested" in e.rejected_seeds[0]["reason"]


@pytest.mark.parametrize(
    ("text", "direction"),
    [
        ("rank(ts_mean(close, 5))", 1),
        ("-rank(ts_mean(close, 5))", -1),
        ("reverse(rank(ts_mean(close, 5)))", -1),
        ("-1 * rank(ts_mean(close, 5))", -1),
        ("rank(ts_mean(close, 5)) / -1", -1),
        ("0 - rank(ts_mean(close, 5))", -1),
        ("1 - rank(ts_mean(close, 5))", -1),
        ("rank(ts_mean(-close, 5))", -1),
        ("-rank(-2 * ts_mean(close, 5))", 1),
    ],
)
def test_every_way_to_write_a_sign_is_one_alpha(text: str, direction: int) -> None:
    e = engine(prior_expressions=["ts_mean(close, 63)", "rank(ts_mean(close, 63))"])
    tree = e.grammar.parse(text)
    assert e.grammar.signed(tree)[0] == direction
    assert e.profile(tree).shape == "rank(ts_mean(close,#))" and e._too_similar(tree)
    short = e.grammar.parse(text.replace("rank(", "add(0, "))  # also with one operator only
    assert e.grammar.signed(short)[0] == direction and e._too_similar(short)
    (part, _), *_ = engine(w1_seeds=[seed_spec(text)])._w1
    assert part.hypothesis.direction == direction


@pytest.mark.parametrize(
    "text",
    [
        "rank(ts_mean(vwap - close, 5))",
        "rank(1 / ts_mean(close, 5))",
        "rank((ts_mean(close, 5) + 1) / ts_mean(close, 5))",
        "rank(ts_mean(close, 5) * ts_mean(close, 5))",
        "rank(ts_mean(close, 5)) - rank(cap)",
    ],
)
def test_seed_with_unclear_direction_is_rejected(text: str) -> None:
    (rejected,) = engine(w1_seeds=[seed_spec(text)]).rejected_seeds
    assert "direction" in rejected["reason"]


@pytest.mark.parametrize(
    ("text", "written"),
    [
        ("-rank(ts_delta(close, 5))", "-rank(ts_delta(close, 5))"),
        ("rank(close / cap - 1)", "rank(subtract(divide(close, cap), 1))"),
        ("ts_backfill(close, 63)", "ts_backfill(close, lookback=63)"),
        ("ts_backfill(close, lookback=63)", "ts_backfill(close, lookback=63)"),
        ("-1 * rank(close)", "multiply(-1, rank(close))"),
        (
            "group_rank(vec_avg(nws_sentiment), sector)",
            "group_rank(vec_avg(nws_sentiment), sector)",
        ),
    ],
)
def test_parse_and_render(text: str, written: str) -> None:
    grammar = Grammar(CATALOG, POLICY.roles, POLICY.commutative)
    tree = grammar.parse(text)
    assert grammar.render(tree) == written
    assert grammar.parse(written) == tree


@pytest.mark.parametrize(
    "text",
    [
        "rank(unknown_field)",
        "made_up(close)",
        "abs(close)",  # excluded operator
        "rank(nws_sentiment)",  # VECTOR without a reduction
        "vec_avg(close)",
        "group_rank(close, volume)",
        "rank(sector)",
        "ts_mean(close, volume)",
        "ts_mean(close, 2.5)",
        "ts_mean(close, 0)",
        "ts_mean(close)",
        "ts_mean(close, 5, 6)",
        "winsorize(close, std=3)",
        "ts_mean(close, 5, d=6)",
        "close",
        "rank(close) > 0.5",
        "rank(close",
        "rank(close * 0.0000001)",
        "rank(True * close)",
        "close.real",
        "x = rank(close)",
    ],
)
def test_expressions_outside_the_catalogue_are_refused(text: str) -> None:
    with pytest.raises(GrammarError):
        Grammar(CATALOG, POLICY.roles, POLICY.commutative).parse(text)


def test_role_shape_mismatch_excludes_the_operator() -> None:
    raw = CATALOG.model_dump()
    for operator in raw["operators"]:
        if operator["name"] == "ts_corr":
            operator["definition"] = "ts_corr(x, d)"
    grammar = Grammar(WQCatalog.model_validate(raw), POLICY.roles)
    assert "role" in grammar.excluded["ts_corr"]


# ------------------------------------------------------------------ policy


@pytest.mark.parametrize(
    "change",
    [
        {"unknown": 1},
        {"seed_share": 0.0},
        {"seed_share": 1.1},
        {"objectives": {"Turnover": "lower"}},
        {"horizons": {"short": [21, 5], "medium": [63], "long": [252]}},
        {"roles": {"cross_section": ["rank"]}},
        {"outer_windows": [5, 504]},
        {"excluded_operators": [{"reason": "r", "operators": ["rank"]}]},
        {"excluded_operators": [{"reason": "", "operators": ["abs"]}]},
    ],
)
def test_policy_is_validated(change: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        policy(**change)


def test_every_template_matches_the_fixture() -> None:
    e = engine()
    assert e.unusable_templates == {}
    assert {o.template.id for o in e._options} == {t.id for t in TEMPLATES}
    fields = {o.template.id: o.fields for o in e._options}
    assert "rare_income" not in fields["operating_profitability"]  # coverage 0.1
    assert "anl4_eps_std" not in fields["estimate_revision"]
    assert "implied_volatility_mean_skew_30" not in fields["option_fear"]


# ------------------------------------------------------------------ generation


def test_three_simulations_give_three_different_niches() -> None:
    for seed in range(10):
        e = engine(seed=seed)
        result = e.run(3)
        assert result["sim_slots_consumed"] == len(result["trials"]) == 3
        assert result["distinct_niches"] == 3
        used = Counter(c for t in result["trials"] for c in t["niche"].split("|")[0].split("+"))
        assert max(used.values()) == 1
        for trial in result["trials"]:
            e.grammar.parse(trial["expression"])


def test_run_is_deterministic_for_a_seed() -> None:
    runs = [json.dumps(engine(seed=s).run(40)) for s in (7, 7, 8)]
    assert runs[0] == runs[1] != runs[2]


def test_variation_stays_inside_the_hypothesis() -> None:
    """Every part of every candidate keeps the sign, horizon and fields of its hypothesis."""
    joined = mutated = 0
    for seed in range(5):
        e = engine(lambda x: {"sharpe": 0.5 + len(x) % 7 / 10}, seed=seed)
        e.run(80)
        for candidate in e._candidates.values():
            assert candidate.depth <= POLICY.max_lineage_depth
            assert e._too_complex(candidate.tree) is None
            assert e.grammar.parse(e.grammar.render(candidate.tree)) == candidate.tree
            joined += len(candidate.parts) == 2
            mutated += bool(candidate.parents)
            assert len(candidate.changes) == bool(candidate.parents)
            for part in candidate.parts:
                h = part.hypothesis
                assert e.grammar.signed(part.tree)[0] == h.direction
                assert e.niche(part.tree).horizon == h.horizon
                assert e.niche(part.tree).categories == h.categories
                allowed = set().union(*h.pools) | set(POLICY.group_fields)
                assert {n.value for _, n in walk(part.tree) if n.kind == "field"} <= allowed
            if len(candidate.parts) == 2 and len(candidate.parents) == 2:
                assert "joined hypotheses" in candidate.changes[0]
    assert joined and mutated


@pytest.mark.skipif(
    not (module_guard.default_wqb_root() / "server" / "alpha_lint.py").is_file(),
    reason="GenomicWQB checkout not present",
)
def test_generated_expressions_pass_the_real_lint() -> None:
    lint = module_guard.load_pure_module("alpha_lint")
    for trial in engine(lambda _: {"sharpe": 0.9}).run(60)["trials"]:
        assert lint.validate_alpha(trial["expression"]) == []


def test_a_field_never_meets_itself() -> None:
    e = engine()
    for option in e._options:
        assert not set(option.fields) & set(option.against)
        assert len({e.grammar.fields[f].category for f in option.against}) <= 1
    assert "vwap" not in {f for o in e._options for f in o.against}


def rebuilt(e: EvolveEngine, candidate: Candidate, expression: str) -> Candidate:
    tree = e.grammar.parse(expression)
    return dc_replace(candidate, tree=tree, parts=(Part(candidate.parts[0].hypothesis, tree),))


def test_partner_field_of_another_category_breaks_the_hypothesis() -> None:
    catalog = with_fields({"id": "cap2", "category": "Price Other"})
    for seed in range(12):
        e = engine(lambda x: {"sharpe": 0.5 + len(x) % 7 / 10}, catalog=catalog, seed=seed)
        e.run(40)
        for candidate in e._candidates.values():
            for part in candidate.parts:
                assert e.niche(part.tree).categories == part.hypothesis.categories
        assert "broken_hypothesis" not in e._skipped  # the pools already prevent it


@pytest.mark.parametrize(
    ("expression", "broken"),
    [
        ("-rank(ts_mean(returns, 21))", False),
        ("rank(ts_mean(returns, 21))", True),  # sign
        ("-rank(ts_mean(returns, 63))", True),  # horizon
        ("-rank(ts_mean(close, 21))", True),  # field outside the pool
        ("-rank(ts_mean(scl_sentiment, 21))", True),  # category
    ],
)
def test_final_check_compares_a_candidate_with_its_hypothesis(
    expression: str, broken: bool
) -> None:
    e = engine(w1_seeds=[seed_spec("-rank(ts_mean(returns, 5))")])
    candidate = e._new([e._w1[0][0]], ())
    assert not e._broken(candidate)
    assert e._broken(rebuilt(e, candidate, expression)) is broken


def test_robustness_is_outside_the_caps_but_inside_the_budget() -> None:
    e = engine(lambda _: {"sharpe": 1.6})
    result = e.run(60)
    searched, checked = result["sims_for_search"], result["sims_for_robustness"]
    assert searched + checked == result["attempts"] == len(e._runner.calls) <= 60  # type: ignore[attr-defined]
    assert checked > searched == len(result["trials"])
    assert sum(r["simulated"] for r in result["rounds"]) == searched
    assert max(e._category_trials.values()) <= 20 and max(e._structure_trials.values()) <= 20


@pytest.mark.parametrize("slots", [0, 1])
def test_refused_requests_end_the_run_but_are_no_simulations(slots: int) -> None:
    recorded: list[dict[str, Any]] = []
    e = engine(lambda _: {"accepted_then_lost": slots}, record=recorded.append)
    result = e.run(4)
    assert result["attempts"] == len(result["trials"]) == 4
    assert result["sim_slots_consumed"] == result["sims_for_search"] == 4 * slots
    assert result["by_kind"]["seed"]["trials"] == result["rounds"][0]["simulated"] == 4 * slots
    assert (result["distinct_hypotheses"] > 0) is (result["distinct_niches"] > 0) is (slots > 0)
    assert not any(t["measured"] for t in result["trials"])
    kind = "lost" if slots else "refused"
    assert [(t["accepted"], t["slots"], t["error_kind"]) for t in recorded] == [
        (bool(slots), slots, kind)
    ] * 4


def test_lint_refusals_and_cache_hits_are_no_simulations() -> None:
    e = engine()
    good = e._runner.iter_batch
    changes: list[dict[str, Any]] = [
        {"tier1_metrics": {"lint_issues": ["bad"]}, "tier2_result": None},
        {"cache_hit": True, "tier2_result": None},
        {},
    ]

    def iter_batch(*args: Any, **kwargs: Any) -> Iterator[WQSimOutcome]:
        for outcome in good(*args, **kwargs):
            change = changes[len(e.trials)]
            yield dc_replace(outcome, **change, sim_slots_consumed=0 if change else 1)

    e._runner.iter_batch = iter_batch  # type: ignore[method-assign]
    result = e.run(3)
    assert [t["error_kind"] for t in result["trials"]] == ["lint", "cached", None]
    assert (result["attempts"], result["by_kind"]["seed"]["trials"]) == (3, 1)


@pytest.mark.parametrize(
    ("fails_at", "calls", "verdict"),
    [(1, 1, "NOT_FINISHED"), (2, 2, "NOT_FINISHED"), (3, 3, "PASSED")],
)
def test_result_survives_a_ledger_that_cannot_be_written(
    fails_at: int, calls: int, verdict: str
) -> None:
    recorded: list[dict[str, Any]] = []

    def record(trial: dict[str, Any]) -> None:
        recorded.append(trial)
        if len(recorded) == fails_at:
            raise OSError("disk full")

    e = engine(lambda _: {"sharpe": 1.6}, record=record)
    result = e.run(9)
    assert "disk full" in result["run_error"] and result["stop_reason"] == "ERROR"
    assert len(e._runner.calls) == calls  # type: ignore[attr-defined]
    (trial,) = result["trials"]
    assert trial["state"] == "SUBMITTABLE" and trial["robustness"]["verdict"] == verdict
    assert len(e.reports) == (verdict == "PASSED")


def test_finished_trials_survive_a_later_crash() -> None:
    seen: list[str] = []

    def score(expression: str) -> dict[str, Any]:
        seen.append(expression)
        if len(seen) == 3:
            raise RuntimeError("lost connection")
        return {"sharpe": 1.6}

    e = engine(score)
    result = e.run(9)
    (trial,) = result["trials"]
    assert "lost connection" in result["run_error"] and not e.reports
    assert trial["robustness"]["verdict"] == "NOT_FINISHED"
    assert len(trial["robustness"]["neighbours"]) == 1


def test_a_run_without_any_result_raises_its_error() -> None:
    e = engine()
    e._runner.iter_batch = lambda *a, **k: 1 / 0  # type: ignore[method-assign]
    with pytest.raises(ZeroDivisionError):
        e.run(3)


def test_high_correlation_beside_a_fail_does_not_breed() -> None:
    e = engine(lambda _: {"sharpe": 0.6, "power_pool": 0.6})
    assert {t["state"] for t in e.run(12)["trials"]} == {"CHECKS_FAIL"}
    assert not parents(e)


def test_caps_and_seed_share() -> None:
    e = engine(lambda x: {"sharpe": 0.9})
    result = e.run(60)
    for counts in (e._category_trials, e._structure_trials):
        assert max(counts.values()) <= 20  # ceil(60 * 0.33)
    for r in result["rounds"][1:]:
        proposed = r["proposed_seeds"] + r["proposed_children"]
        assert r["proposed_seeds"] >= POLICY.seed_share * proposed


def test_effective_niches() -> None:
    assert EvolveEngine._effective(["a", "b", "c"]) == pytest.approx(3)
    assert EvolveEngine._effective(["a", "a", "a"]) == pytest.approx(1)


def test_every_simulation_is_recorded_with_how_it_was_made() -> None:
    recorded: list[dict[str, Any]] = []
    e = engine(lambda x: {"sharpe": 0.9 + len(x) % 9 / 10}, record=recorded.append)
    result = e.run(80)
    calls = e._runner.calls  # type: ignore[attr-defined]
    assert [t["expression"] for t in recorded] == [c.expression for c in calls]
    assert [t["kind"] for t in recorded] == [c.genome["origin"] for c in calls]
    # This catalogue lists no allowed settings, so none are tried.
    assert result["by_kind"].pop("settings")["trials"] == 0
    assert set(result["by_kind"]) == {"seed", "mutation", "crossover", "robustness"}
    for kind, row in result["by_kind"].items():
        mine = [t for t in recorded if t["kind"] == kind]
        assert mine and row["trials"] == row["measured"] == len(mine)
        assert row["passes"] == sum(t["passed"] for t in mine)
        assert row["median_sharpe"] == median(t["sharpe"] for t in mine)
    for trial in result["trials"]:
        assert trial["kind"] == ("seed", "mutation", "crossover")[len(trial["parents"])]
        assert (trial["kind"] == "crossover") is ("joined" in " ".join(trial["changes"]))
        for row in trial.get("robustness", {}).get("neighbours", []):
            assert row["kind"] == "robustness"


def test_lost_simulations_count_as_trials_without_a_sharpe() -> None:
    recorded: list[dict[str, Any]] = []
    result = engine(lambda _: {"accepted_then_lost": 1}, record=recorded.append).run(4)
    assert result["by_kind"]["seed"] == {
        "trials": 4,
        "measured": 0,
        "passes": 0,
        "median_sharpe": None,
    }
    assert [t["sharpe"] for t in recorded] == [None] * 4


def test_parents_are_drawn_evenly_over_niches() -> None:
    e = engine()
    _, m = simulate(e, "rank(ts_mean(close, 5))")
    assert m is not None
    crowd = [bare(e, f"rank(ts_mean({f}, 5))") for f in ("close", "volume", "vwap", "returns")]
    e._fronts = {e.niche(crowd[0].tree): [(c, m) for c in crowd]}
    single = bare(e, "rank(ts_zscore(cap, 63))")
    e._fronts[e.niche(single.tree)] = [(single, m)]
    picked = Counter(str(e._pick_parent()[0]) for _ in range(1000))  # type: ignore[index]
    assert len(picked) == 2 and min(picked.values()) > 430


@pytest.mark.parametrize(
    ("other", "similar"),
    [
        ("add(ts_zscore(volume, 5), rank(close))", True),  # order and look-back
        ("-add(rank(close), ts_zscore(volume, 252))", True),  # a flipped sign is not a new idea
        ("add(zscore(close), ts_zscore(volume, 63))", True),
        ("rank(ts_corr(anl4_eps_mean, anl4_sales_std, 63))", False),
    ],
)
def test_similar_expressions_are_skipped(other: str, similar: bool) -> None:
    e = engine(prior_expressions=["add(rank(close), ts_zscore(volume, 63))"])
    assert e._too_similar(e.grammar.parse(other)) is similar


def test_swapped_normaliser_and_sibling_field_are_similar() -> None:
    e = engine(prior_expressions=["rank(ts_zscore(anl4_eps_mean, 63))"])
    for text in (
        "zscore(ts_zscore(anl4_eps_mean, 63))",
        "rank(ts_rank(anl4_eps_mean, 126))",
        "rank(ts_zscore(anl4_eps_median, 63))",
    ):
        assert e._too_similar(e.grammar.parse(text)), text
    for text in ("rank(ts_zscore(anl4_ebitda_low, 63))", "rank(ts_delta(anl4_eps_mean, 63))"):
        assert not e._too_similar(e.grammar.parse(text)), text


def test_expressions_of_earlier_runs_are_not_repeated() -> None:
    first = [t["expression"] for t in engine().run(12)["trials"]]
    second = engine(prior_expressions=[*first, "outside(grammar)"])
    result = second.run(12)
    assert not {t["expression"] for t in result["trials"]} & set(first)
    assert (result["prior_checks"], result["prior_checks_outside_grammar"]) == (13, 1)


# ------------------------------------------------------------------ W1 seeds


def test_w1_seed_enters_with_its_source_and_fixed_look_backs() -> None:
    e = engine(w1_seeds=[seed_spec("-rank(ts_delta(anl4_eps_mean, 60))")])
    result = e.run(3)
    first = result["trials"][0]
    assert first["expression"] == "-rank(ts_delta(anl4_eps_mean, 63))"
    assert first["changes"] == ["look-back 60 -> 63 (fixed list)"]
    hypothesis = e._candidates["c1"].parts[0].hypothesis
    assert (hypothesis.source, hypothesis.direction, hypothesis.horizon) == ("ATOM-1", -1, "medium")
    assert "volume" not in set().union(*hypothesis.pools)
    assert result["rejected_w1_seeds"] == []


@pytest.mark.parametrize(
    "seed",
    [
        seed_spec("rank(ts_delta(nowhere, 5))"),
        seed_spec("rank(-returns)"),  # no look-back
        seed_spec("rank(ts_delta(close, 5))", genome=None),
        seed_spec("rank(ts_delta(close, 5))", settings=GRID | {"universe": "TOP500"}),
        seed_spec("rank(ts_delta(close, 5))", settings=GRID | {"decay": 7}),
        seed_spec("rank(ts_mean(close * 2 + 3, 5))"),  # two constants
    ],
)
def test_unusable_w1_seeds_are_listed(seed: WQCandidateSpec) -> None:
    e = engine(w1_seeds=[seed])
    (rejected,) = e.rejected_seeds
    assert rejected["expression"] == seed.expression and rejected["reason"]


def test_hypothesis_identity_covers_what_is_claimed() -> None:
    seeds = [
        seed_spec("rank(ts_delta(close, 5))"),
        seed_spec("-rank(ts_delta(close, 5))"),
        seed_spec("rank(ts_delta(close, 252))"),
        seed_spec("rank(ts_delta(anl4_eps_mean, 5))"),
    ]
    other = seeds[0].genome | {"economic_idea": "another idea"}  # type: ignore[operator]
    e = engine(w1_seeds=[*seeds, dc_replace(seeds[0], genome=other), seeds[0]])
    ids = [part.hypothesis.id for part, _ in e._w1]
    assert len(ids) == 6 and len(set(ids)) == 5 and ids[0] == ids[5]


@pytest.mark.parametrize("atoms", [[None], [""], ["  "], ["A", None], [], "A"])
def test_blank_atom_ids_are_refused(atoms: Any) -> None:
    genome = {"source_atom_ids": atoms, "economic_idea": "idea"}
    e = engine(w1_seeds=[seed_spec("rank(ts_delta(close, 5))", genome=genome)])
    assert "atoms" in e.rejected_seeds[0]["reason"]


# ------------------------------------------------------------------ learning


def parents(e: EvolveEngine) -> set[str]:
    return {c.id for front in e._fronts.values() for c, _ in front}


def test_correlated_candidates_never_become_parents() -> None:
    e = engine(lambda _: {"sharpe": 3.0, "corr": 0.7})
    result = e.run(20)
    assert {t["state"] for t in result["trials"]} == {"CORR_BLOCKED"}
    assert all(t["measured"] and not t["parents"] for t in result["trials"])
    assert not parents(e) and not e.reports


def test_failed_checks_with_metrics_teach_and_bad_sharpe_does_not_breed() -> None:
    e = engine(lambda _: {"sharpe": 0.6})
    assert e.run(12)["trials"][0]["state"] == "CHECKS_FAIL"
    assert parents(e)
    e = engine(lambda _: {"sharpe": -2.0})
    e.run(12)
    assert not parents(e)


@pytest.mark.parametrize(
    "given", [{"result": "PENDING"}, {"result": "ERROR"}, {"error": "timeout"}]
)
def test_unverified_results_teach_nothing_and_the_run_ends(given: dict[str, Any]) -> None:
    e = engine(lambda _: {"sharpe": 3.0, **given})
    result = e.run(8)
    assert len(result["trials"]) == 8 and not any(t["measured"] for t in result["trials"])
    assert not parents(e) and not e.reports


def test_pass_with_an_unexplained_warning_breeds_but_is_no_success() -> None:
    recorded: list[dict[str, Any]] = []
    e = engine(lambda _: {"sharpe": 1.6, "warnings": ["NEW_WARNING"]}, record=recorded.append)
    result = e.run(20)
    assert {t["state"] for t in result["trials"]} == {"CHECK_UNVERIFIED"}
    assert parents(e) and any(t["parents"] for t in result["trials"])
    assert result["sims_for_robustness"] == 0 and not e.reports
    assert all(t["measured"] and not t["passed"] for t in recorded)
    assert len(e.unconfirmed) == 20
    assert all(row["unconfirmed_warnings"] == ["NEW_WARNING"] for row in e.unconfirmed)


@pytest.mark.parametrize("given", [{"result": "PENDING"}, {"result": "WARNING"}, {"corr": 0.7}])
def test_a_warning_beside_another_open_point_does_not_breed(given: dict[str, Any]) -> None:
    e = engine(lambda _: {"sharpe": 1.6, "warnings": ["NEW_WARNING"], **given})
    e.run(12)
    assert not parents(e) and not e.unconfirmed


def test_pass_without_correlation_is_not_verified() -> None:
    e = engine()
    outcome, m = simulate(e, "rank(ts_mean(close, 5))")
    assert m is not None and outcome.tier2_result is not None
    summary = outcome.tier2_result.report_summary | {"prod_corr": None}
    passed = WQLifecycleState.SUBMITTABLE
    unread = dc_replace(outcome.tier2_result, lifecycle_state=passed, report_summary=summary)
    assert e._measure(dc_replace(outcome, tier2_result=unread)) is None


def test_front_keeps_trade_offs_only() -> None:
    e = engine()
    _, m = simulate(e, "rank(close)")
    assert m is not None
    better = dc_replace(m, metrics=m.metrics | {"Sharpe": 1.0})
    trade = dc_replace(m, metrics=m.metrics | {"Sharpe": 1.2, "Turnover": 0.6})
    unread = dc_replace(better, correlation=None)
    assert e._dominates(better, m) and not e._dominates(m, better) and not e._dominates(m, m)
    assert not e._dominates(trade, better) and not e._dominates(better, trade)
    assert e._dominates(better, unread)


def test_budget_exhaustion_keeps_the_finished_trials() -> None:
    e = engine()
    inner = e._runner.iter_batch

    def limited(candidates: Iterable[Any], **kwargs: Any) -> Any:
        def until_refused() -> Iterator[Any]:
            for spec in candidates:
                if len(e.trials) == 2:
                    raise BudgetExceededError("daily limit")
                yield spec

        return inner(until_refused(), **kwargs)  # type: ignore[arg-type]

    e._runner.iter_batch = limited  # type: ignore[method-assign]
    result = e.run(10)
    assert result["stop_reason"] == "BUDGET: daily limit" and len(result["trials"]) == 2


def test_exhausted_catalogue_stops_the_run() -> None:
    only = [t for t in TEMPLATES if t.id == "price_momentum"]
    result = engine(templates=only).run(50)
    assert result["stop_reason"] == "NO_NEW_CANDIDATE" and len(result["trials"]) < 10


# ------------------------------------------------------------------ robustness


def test_success_is_reported_only_after_its_neighbours() -> None:
    e = engine(lambda _: {"sharpe": 1.6}, templates=TEMPLATES[:1])
    result = e.run(3)
    (report,) = e.reports
    assert result["sim_slots_consumed"] == 3
    assert report["robustness"]["verdict"] == "PASSED"
    windows = [
        n["expression"].split(", ")[-1].rstrip(")") for n in report["robustness"]["neighbours"]
    ]
    center = report["expression"].split(", ")[-1].rstrip(")")
    assert (center, windows) in [("63", ["21", "126"]), ("126", ["63", "252"])]
    assert report["selection"]["simulations_before_in_run"] == 0
    assert report["selection"]["simulations_in_run_after_robustness"] == 3
    assert report["sub_universe_check"] == "PASS"
    assert report["hypotheses"][0]["id"].startswith("estimate_revision#")
    assert [c["id"] for c in report["lineage"]] == ["c1"]


@pytest.mark.parametrize(("short", "long"), [(5, 21), (126, 252), (21, 126)])
def test_neighbours_of_a_ratio_stay_ratios(short: int, long: int) -> None:
    e = engine(
        lambda _: {"sharpe": 1.6},
        w1_seeds=[seed_spec(f"rank(ts_mean(returns, {short}) / ts_mean(returns, {long}))")],
    )
    e.run(3)
    ladder = [3, 5, 21, 63, 126, 252, 504]
    sent = [c.expression for c in e._runner.calls]  # type: ignore[attr-defined]
    assert sent == [
        "rank(divide(ts_mean(returns, {}), ts_mean(returns, {})))".format(
            *(ladder[ladder.index(window) + step] for window in (short, long))
        )
        for step in (0, -1, 1)
    ]
    assert len(e.reports) == 1


def test_moved_look_backs_that_become_equal_reject_the_seed() -> None:
    e = engine(w1_seeds=[seed_spec("rank(ts_mean(returns, 5) / ts_mean(returns, 7))")])
    assert "same input twice" in e.rejected_seeds[0]["reason"]


@pytest.mark.parametrize("bad", ["rank(divide(X, X))", "center"])
def test_invalid_neighbour_costs_nothing_and_blocks_the_report(bad: str) -> None:
    e = engine(lambda _: {"sharpe": 1.6})
    x = Node("op", "ts_mean", (Node("field", "returns"), Node("window", "5")))
    same = Node("op", "rank", (Node("op", "divide", (x, x)),))
    real = e._neighbours
    e._neighbours = lambda tree: [real(tree)[0], tree if bad == "center" else same]  # type: ignore[method-assign]
    result = e.run(3)
    check = result["trials"][0]["robustness"]
    assert (check["verdict"], check["neighbours"]) == ("UNVERIFIED", [])
    assert result["sims_for_robustness"] == 0 and not e.reports


def test_lone_spike_is_rejected_and_does_not_breed() -> None:
    spike: list[str] = []

    def score(expression: str) -> dict[str, Any]:
        spike.append(expression)
        return {"sharpe": 2.0 if len(spike) == 1 else 0.3}

    e = engine(score)
    first = e.run(6)["trials"][0]
    assert first["state"] == "SUBMITTABLE" and first["robustness"]["verdict"] == "LONE_SPIKE"
    assert not e.reports and "c1" not in parents(e)


def test_success_without_budget_for_neighbours_is_not_reported() -> None:
    e = engine(lambda _: {"sharpe": 2.0})
    (trial,) = e.run(1)["trials"]
    assert trial["robustness"]["verdict"] == "NOT_RUN_BUDGET" and not e.reports


def test_unverified_neighbour_blocks_the_report() -> None:
    seen: list[str] = []

    def score(expression: str) -> dict[str, Any]:
        seen.append(expression)
        return {"sharpe": 2.0, "result": None if len(seen) == 1 else "PENDING"}

    e = engine(score)
    assert e.run(3)["trials"][0]["robustness"]["verdict"] == "UNVERIFIED" and not e.reports


def test_lineage_lists_every_ancestor() -> None:
    e = engine(lambda x: {"sharpe": 0.9 + len(x) % 5 / 10})
    e.run(80)
    child = max(e._candidates.values(), key=lambda c: c.depth)
    lineage = e._lineage(child)
    assert child.depth >= 2 and lineage[-1]["id"] == child.id and not lineage[0]["parents"]
    ids = [c["id"] for c in lineage]
    assert all(p in ids[: ids.index(c["id"])] for c in lineage for p in c["parents"])


# ------------------------------------------------------------------ command


@pytest.fixture
def command(tmp_path: Path) -> list[str]:
    server = tmp_path / "wqb" / "server"
    server.mkdir(parents=True)
    (server / "alpha_lint.py").write_text("def validate_alpha(e): return []\n", encoding="utf-8")
    (server / "research_v2.py").write_text(
        "def canonicalize(e, s, d): return {'canonical_key': e}\n", encoding="utf-8"
    )
    passing = with_required_checks({"checks": [{"name": "LOW_SHARPE", "result": "PASS"}]})
    metrics = {"Sharpe": "1.8", "Turnover": "0.3", "Return": "0.1", "Fitness": "1.2"}
    responses = {
        "simulations": {"default": {"progress_url": "progress"}},
        "polls": [{"status": "COMPLETE", "alpha": {"id": f"alpha{n}"}} for n in range(9)],
        "harvests": {"default": {"metrics": metrics | {"Drawdown": "0.05"}, "is_status": {}}},
        "checks": {"default": passing},
        "self_correlations": {"default": 0.2},
        "prod_correlations": {"default": 0.3},
    }
    fixture = tmp_path / "responses.json"
    fixture.write_text(json.dumps(responses), encoding="utf-8")
    return [
        "evolve",
        *("--override-root", str(tmp_path / "zones")),
        *("--wqb-root", str(tmp_path / "wqb")),
        *("--offline-fixture", str(fixture)),
        *("--catalog-file", str(CATALOG_PATH)),
        *("--campaign-id", "시험", "--sims", "3"),
    ]


def test_command_reports_and_remembers(
    command: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    results = []
    for _ in range(2):
        assert cli.main([*command, "--account", RC]) == 0
        results.append(json.loads(capsys.readouterr().out))
    first, second = results
    assert first["mode"] == "offline" and first["sim_slots_consumed"] == 3
    assert (first["prior_checks"], second["prior_checks"]) == (0, 3)
    assert first["trials"][0]["expression"] != second["trials"][0]["expression"]
    ledger = AppendOnlyLedger(Path(first["ledger_db"]), ZoneId.ZONE_C)
    ledger.initialize()
    rows = ledger.query_events(filters={"event_type": "WQ_SEARCH_TRIAL", "campaign_id": "시험"})
    trials = [json.loads(row["payload_json"]) for row in rows]
    assert [t["kind"] for t in trials] == ["seed", "robustness", "robustness"] * 2
    assert all(t["sharpe"] == 1.8 and t["passed"] for t in trials)
    kinds = {kind: row["trials"] for kind, row in first["by_kind"].items()}
    assert kinds == {"seed": 1, "mutation": 0, "crossover": 0, "settings": 0, "robustness": 2}
    report = Path(first["report_path"])
    assert report.is_relative_to(load_zone_config(
        REPO_ROOT / "policies" / "zones.yaml", override_root=tmp_path / "zones"
    )[ZoneId.ZONE_C].root)  # fmt: skip
    text = report.read_text(encoding="utf-8")
    assert "OFFLINE TEST" in text and "lineage c1" in text
    assert "submit" not in text.lower().replace("submittable", "")
    entries = json.loads(report.with_suffix(".json").read_text(encoding="utf-8"))["submittable"]
    assert [e["selection"]["checks_in_ledger_before_run"] for e in entries] == [0, 3]


def test_command_refuses_an_account_without_official_checks(
    command: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main([*command, "--account", "wq_std_worker_1"]) == 1
    assert "forbidden from Tier-2" in capsys.readouterr().err


def lines(number: int, entry: dict[str, Any]) -> list[str]:
    return [f"{number} {entry['alpha_id']}"]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"mode": "offline"}, "belongs to"),
        ({"campaign_id": "other"}, "belongs to"),
        ({"mode": None}, "belongs to"),
        ({"submittable": [{}]}, "entry 1"),
        ({"submittable": [None]}, "entry 1"),
        ({"submittable": {}}, "unexpected"),
    ],
)
def test_foreign_or_broken_report_is_refused(
    tmp_path: Path, change: dict[str, Any], message: str
) -> None:
    path = report_path(tmp_path, "wq_evolve", "camp")
    assert append_report(path, "camp", "live", [{"alpha_id": "a"}], lines)["report_error"] is None
    assert read_entries(path, "camp", "live", lines) == [{"alpha_id": "a"}]
    text = json.dumps(json.loads(path.read_text(encoding="utf-8")) | change)
    path.write_text(text, encoding="utf-8")
    with pytest.raises(PolicyViolationError, match=message):
        read_entries(path, "camp", "live", lines)
    assert append_report(path, "camp", "live", [{"alpha_id": "b"}], lines)["report_error"]
    assert path.read_text(encoding="utf-8") == text


@pytest.mark.parametrize("entry", [{}, None, {"alpha_id": "a"}])
def test_evolve_entries_are_checked_with_their_own_text(tmp_path: Path, entry: Any) -> None:
    path = report_path(tmp_path, "wq_evolve", "camp")
    content = {"campaign_id": "camp", "mode": "live", "submittable": [entry]}
    path.write_text(json.dumps(content), encoding="utf-8")
    with pytest.raises(PolicyViolationError, match="entry 1"):
        read_entries(path, "camp", "live", report_lines)


def test_report_names_do_not_collide(tmp_path: Path) -> None:
    ids = ["시험", "실험", "_", "a/b", "a b", "a_b", "Camp", "camp"]
    ids += [report_path(tmp_path, "k", "camp").stem.removeprefix("k_")]
    assert len({report_path(tmp_path, "k", i).name.lower() for i in ids}) == len(ids)


def test_old_plain_name_is_read_and_continued(tmp_path: Path) -> None:
    old = tmp_path / "wq_evolve_camp.json"
    content = {"campaign_id": "camp", "mode": "live", "submittable": [{"alpha_id": "a"}]}
    old.write_text(json.dumps(content), encoding="utf-8")
    before = old.read_bytes()
    path = report_path(tmp_path, "wq_evolve", "camp")
    append_report(path, "camp", "live", [{"alpha_id": "b"}], lines)
    assert [e["alpha_id"] for e in read_entries(path, "camp", "live", lines)] == ["a", "b"]
    assert old.read_bytes() == before
    # On Windows this id finds the file of "camp", which is not its own.
    assert read_entries(report_path(tmp_path, "wq_evolve", "CAMP"), "CAMP", "live", lines) == []


def test_live_text_asks_for_manual_submission(tmp_path: Path) -> None:
    path = report_path(tmp_path, "wq_evolve", "c")
    append_report(path, "c", "live", [], lines)
    assert "Manual submission only" in path.with_suffix(".md").read_text(encoding="utf-8")


def test_broken_report_stops_the_command_before_spending(
    command: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main([*command, "--account", RC]) == 0
    first = json.loads(capsys.readouterr().out)
    path = Path(first["report_path"]).with_suffix(".json")
    content = json.loads(path.read_text(encoding="utf-8")) | {"submittable": [{}]}
    path.write_text(json.dumps(content), encoding="utf-8")
    ledger = Path(first["ledger_db"])
    before = ledger.read_bytes()
    assert cli.main([*command, "--account", RC]) == 1
    assert "entry 1" in capsys.readouterr().err and ledger.read_bytes() == before


@pytest.mark.parametrize("failure", ["write", "run", "both"])
def test_paid_success_reaches_stdout(
    command: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure: str,
) -> None:
    def no_disk(*_: Any) -> None:
        raise OSError("disk full")

    real = EvolveEngine.run

    def crash(self: EvolveEngine, sims: int) -> dict[str, Any]:
        real(self, sims)
        raise RuntimeError("lost connection")

    if failure in ("write", "both"):
        monkeypatch.setattr("silos.worldquant.reports._replace", no_disk)
    if failure in ("run", "both"):
        monkeypatch.setattr(EvolveEngine, "run", crash)
    assert cli.main([*command, "--account", RC]) == 1
    captured = capsys.readouterr()
    output = json.loads(captured.out)
    assert output["submittable"][0]["alpha_id"].startswith("alpha")
    assert ("disk full" in captured.err) is (failure != "run")
    assert ("lost connection" in captured.err) is (failure != "write")
    assert (output["report_path"] is None) is (failure != "run")
