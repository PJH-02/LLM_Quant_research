"""SYNTHETIC comparison of evolve with a plain scalar-reward GA at equal simulation counts.

The landscape below is invented: one easy, crowded price-volume peak whose alphas are too
correlated to use, and several modest regions elsewhere. It compares search mechanisms and says
nothing about whether any alpha earns money. A joined idea is worth the mean of its parts, so the
landscape cannot show whether joining ideas pays off in reality.

Every method gets the same number of simulations. evolve spends part of them on robustness checks;
only the search trials are measured here, and their number is part of the table.

Run ``python -m tests.unit.test_wq_evolve_landscape`` for the full table.
"""

from __future__ import annotations

import hashlib
import random
from collections import Counter
from collections.abc import Callable
from itertools import combinations
from statistics import mean, stdev
from typing import Any

from silos.worldquant.evolve import Candidate, EvolveEngine
from silos.worldquant.grammar import Node
from tests.unit.test_wq_evolve import POLICY, engine, policy

SIMS = 60
SEEDS = range(8)
# (field category, structure) -> peak Sharpe. The peak of the crowded region is the highest.
CROWDED = ("Price Volume", 2.4)
GOOD = {
    ("Analyst", "own_history"): 1.5,
    ("Fundamental", "level_ratio"): 1.45,
    ("Option", "change"): 1.5,
    ("News", "level"): 1.45,
    ("Social Media", "own_history"): 1.5,
    ("Short Interest", "own_history"): 1.45,
}


def _noise(text: str) -> float:
    """A fixed number in [-1, 1) for each text, the same in every process."""
    return int(hashlib.sha256(text.encode()).hexdigest()[:8], 16) / 2**31 - 1


def ideas(e: EvolveEngine, tree: Node) -> tuple[Node, ...]:
    """The parts of a joined idea, or the tree itself."""
    core = e.grammar.signed(tree)[1]
    return core.args if core.value == "add" else (core,)


def landscape(e: EvolveEngine) -> Callable[[str], dict[str, Any]]:
    def one(tree: Node) -> tuple[float, float, float]:
        niche, fields = e.niche(tree), "+".join(e.profile(tree).fields)
        noise = 0.35 * _noise(fields + niche.structure)
        if CROWDED[0] in niche.categories:
            return CROWDED[1] - 0.4 + noise, 0.5, 0.85
        peaks = [GOOD.get((category, niche.structure), 0.7) for category in niche.categories]
        return mean(peaks) + noise, 0.2, 0.4 + 0.1 * _noise(fields)

    def score(expression: str) -> dict[str, Any]:
        rows = [one(part) for part in ideas(e, e.grammar.parse(expression))]
        sharpe, turnover, corr = (mean(column) for column in zip(*rows, strict=True))
        # Neighbouring look-backs score almost the same, so real regions pass the robustness step.
        sharpe += 0.05 * _noise(expression)
        return {"sharpe": sharpe, "turnover": turnover, "corr": corr}

    return score


def measure(
    e: EvolveEngine, trees: list[Node], score: Callable[[str], dict[str, Any]]
) -> dict[str, float]:
    niches = [e.niche(tree) for tree in trees]
    categories = Counter(category for niche in niches for category in niche.categories)
    results = [score(e.grammar.render(tree)) for tree in trees]
    good = {
        (category, part.structure)
        for tree, result in zip(trees, results, strict=True)
        if result["sharpe"] >= 1.25 and result["corr"] < 0.7
        for part in map(e.niche, ideas(e, tree))
        for category in part.categories
    } & GOOD.keys()
    profiles = [e.profile(tree) for tree in trees]
    return {
        "search_trials": len(trees),
        "niches": len(set(niches)),
        "effective_niches": EvolveEngine._effective([str(niche) for niche in niches]),
        "largest_category": max(categories.values()) / len(trees),  # a joined idea counts in both
        "similarity": mean(e.similarity(a, b) for a, b in combinations(profiles, 2)),
        "good_regions": len(good),
        "mean_sharpe": mean(result["sharpe"] for result in results),
    }


def run_evolve(seed: int, *, draw_evenly: bool = True, **changes: Any) -> dict[str, float]:
    e = engine(seed=seed, policy=policy(**changes))
    if not draw_evenly:
        e._category_draws = e._template_draws = _Forgetful()
    score = landscape(e)
    e._runner.score = score  # type: ignore[attr-defined]
    assert e.run(SIMS)["sims_spent"] == SIMS
    return measure(e, [e.grammar.parse(trial["expression"]) for trial in e.trials], score)


class _Forgetful(Counter[str]):
    """Never counts, which turns the even draw of hypotheses into a random one."""

    def __getitem__(self, key: str) -> int:
        return 0


def run_plain_ga(seed: int, *, correlation_aware: bool = False) -> dict[str, float]:
    """The usual design: one ranking by one number, the best third breeds.

    It uses the same grammar, first hypotheses and variation operators as evolve, and it does not
    pay twice for the same expression. ``correlation_aware`` gives blocked alphas a reward of zero.
    """
    rng = random.Random(seed)
    e = engine(seed=seed)
    score = landscape(e)
    size = POLICY.generation_size * 2

    def reward(tree: Node) -> float:
        result = score(e.grammar.render(tree))
        return 0.0 if correlation_aware and result["corr"] >= 0.7 else float(result["sharpe"])

    ranked: list[tuple[float, int, Candidate]] = []
    seen: set[str] = set()
    trees: list[Node] = []
    while len(trees) < SIMS:
        candidate = None
        if len(trees) >= size and rng.random() < 0.9:  # one in ten is new
            best = sorted(ranked, key=lambda row: (-row[0], row[1]))[: size // 3]
            parent = rng.choice(best)[2]
            if rng.random() < POLICY.crossover_share:
                candidate = e._crossover(parent, rng.choice(best)[2])
            else:
                index = rng.randrange(len(parent.parts))
                if (edited := e._edit(parent.parts[index])) is not None:
                    parts = [*parent.parts]
                    parts[index] = edited[0]
                    candidate = e._new(parts, (parent.id,), (edited[1],), 0)
        if candidate is None and (part := e._template_seed()) is not None:
            candidate = e._new([part], (), (), 0)
        assert candidate is not None
        text = e.grammar.render(candidate.tree)
        if text in seen or e._too_complex(candidate.tree) is not None:
            continue
        seen.add(text)
        trees.append(candidate.tree)
        ranked.append((reward(candidate.tree), len(trees), candidate))
    return measure(e, trees, score)


def average(rows: list[dict[str, float]]) -> dict[str, float]:
    return {key: mean(row[key] for row in rows) for key in rows[0]}


def test_evolve_spreads_more_than_a_plain_ga() -> None:
    evolve = average([run_evolve(seed) for seed in SEEDS])
    plain = average([run_plain_ga(seed) for seed in SEEDS])
    assert evolve["search_trials"] < plain["search_trials"] == SIMS
    assert evolve["effective_niches"] > 1.2 * plain["effective_niches"]
    assert evolve["largest_category"] < 0.7 * plain["largest_category"]
    assert evolve["similarity"] < plain["similarity"]


def test_a_joined_idea_counts_for_both_parts() -> None:
    e = engine()
    tree = e.grammar.parse("add(rank(ts_zscore(anl4_eps_mean, 63)), rank(ts_mean(returns, 63)))")
    assert [e.niche(part).structure for part in ideas(e, tree)] == ["own_history", "level"]
    result = measure(e, [tree, e.grammar.parse("rank(ts_mean(volume, 63))")], landscape(e))
    assert result["largest_category"] == 1.0  # Price Volume is in both trees


def test_the_crowded_peak_is_the_easy_one() -> None:
    e = engine()
    score = landscape(e)
    crowded = score("rank(ts_mean(returns, 5))")
    assert crowded["sharpe"] > max(GOOD.values()) and crowded["corr"] >= 0.7
    assert _noise("a") != _noise("b") and all(-1 <= _noise(str(n)) < 1 for n in range(100))


if __name__ == "__main__":
    seeds = range(40)
    table = {
        "evolve": [run_evolve(s) for s in seeds],
        "plain GA": [run_plain_ga(s) for s in seeds],
        "plain GA, blocked = 0": [run_plain_ga(s, correlation_aware=True) for s in seeds],
        "seeds only": [run_evolve(s, max_lineage_depth=0) for s in seeds],
        "no crossover": [run_evolve(s, crossover_share=0.0) for s in seeds],
        "random draw": [run_evolve(s, draw_evenly=False) for s in seeds],
        "no caps": [run_evolve(s, max_category_share=1.0, max_structure_share=1.0) for s in seeds],
    }
    print(f"SYNTHETIC landscape, {SIMS} simulations each, mean of {len(seeds)} seeds")
    print("In brackets: paired difference from evolve and twice its standard error")
    for name, rows in table.items():
        print(name)
        for key in rows[0]:
            gaps = [row[key] - base[key] for row, base in zip(rows, table["evolve"], strict=True)]
            error = 2 * stdev(gaps) / len(gaps) ** 0.5
            value = mean(row[key] for row in rows)
            print(f"  {key:17}{value:7.2f}  ({mean(gaps):+.2f} +- {error:.2f})")
