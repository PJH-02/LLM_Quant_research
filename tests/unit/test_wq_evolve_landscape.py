"""SYNTHETIC comparison of evolve with a plain scalar-reward GA at equal simulation counts.

The landscape below is invented: one easy, crowded price-volume peak whose alphas are too
correlated to use, and several modest regions elsewhere. It shows that the search mechanism spreads
out instead of collapsing. It says nothing about whether any alpha earns money.

Run ``python -m tests.unit.test_wq_evolve_landscape`` for the full table.
"""

from __future__ import annotations

import hashlib
import random
from collections import Counter
from collections.abc import Callable
from itertools import combinations
from statistics import mean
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


def landscape(e: EvolveEngine) -> Callable[[str], dict[str, Any]]:
    def score(expression: str) -> dict[str, Any]:
        tree = e.grammar.parse(expression)
        niche = e.niche(tree)
        fields = "+".join(e.profile(tree).fields)
        # Neighbouring look-backs score almost the same, so real regions pass the robustness step.
        noise = 0.35 * _noise(fields + niche.structure) + 0.05 * _noise(expression)
        if CROWDED[0] in niche.categories:
            return {"sharpe": CROWDED[1] - 0.4 + noise, "turnover": 0.5, "corr": 0.85}
        peaks = [
            GOOD.get((category, niche.structure), 0.7) for category in niche.categories
        ]  # a combination is worth its parts, not more
        return {"sharpe": mean(peaks) + noise, "corr": 0.4 + 0.1 * _noise(fields)}

    return score


def regions(e: EvolveEngine, trees: list[Node], score: Callable[[str], dict[str, Any]]) -> int:
    found = set()
    for tree in trees:
        niche = e.niche(tree)
        result = score(e.grammar.render(tree))
        for category in niche.categories:
            passes = result["sharpe"] >= 1.25 and result["corr"] < 0.7
            if passes and (category, niche.structure) in GOOD:
                found.add((category, niche.structure))
    return len(found)


def measure(
    e: EvolveEngine, trees: list[Node], score: Callable[[str], dict[str, Any]]
) -> dict[str, float]:
    niches = Counter(str(e.niche(tree)) for tree in trees)
    families = Counter("+".join(e.niche(tree).categories) for tree in trees)
    profiles = [e.profile(tree) for tree in trees]
    return {
        "sims": len(trees),
        "niches": len(niches),
        "effective_niches": EvolveEngine._effective([str(e.niche(t)) for t in trees]),
        "largest_family": max(families.values()) / len(trees),
        "similarity": mean(e.similarity(a, b) for a, b in combinations(profiles, 2)),
        "good_regions": regions(e, trees, score),
        "mean_sharpe": mean(score(e.grammar.render(tree))["sharpe"] for tree in trees),
    }


def run_evolve(seed: int, **changes: Any) -> dict[str, float]:
    e = engine(seed=seed, policy=policy(**changes))
    score = landscape(e)
    e._runner.score = score  # type: ignore[attr-defined]
    e.run(SIMS)
    # Robustness simulations count as simulations here too.
    trees = [e.grammar.parse(spec.expression) for spec in e._runner.calls]  # type: ignore[attr-defined]
    return measure(e, trees, score)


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


def test_evolve_does_not_collapse_where_a_plain_ga_does() -> None:
    evolve = average([run_evolve(seed) for seed in SEEDS])
    plain = average([run_plain_ga(seed) for seed in SEEDS])
    assert evolve["sims"] == plain["sims"] == SIMS
    assert evolve["niches"] > plain["niches"]
    assert evolve["effective_niches"] > 1.5 * plain["effective_niches"]
    assert evolve["largest_family"] < 0.7 * plain["largest_family"]
    assert evolve["similarity"] < plain["similarity"]
    assert evolve["good_regions"] > plain["good_regions"]


def test_the_crowded_peak_is_the_easy_one() -> None:
    e = engine()
    score = landscape(e)
    crowded = score("rank(ts_mean(returns, 5))")
    assert crowded["sharpe"] > max(GOOD.values()) and crowded["corr"] >= 0.7
    assert _noise("a") != _noise("b") and all(-1 <= _noise(str(n)) < 1 for n in range(100))


if __name__ == "__main__":
    seeds = range(20)
    table = {
        "plain GA": [run_plain_ga(s) for s in seeds],
        "plain GA, blocked = 0": [run_plain_ga(s, correlation_aware=True) for s in seeds],
        "evolve, seeds only": [run_evolve(s, max_lineage_depth=0) for s in seeds],
        "seeds only, no caps": [
            run_evolve(s, max_lineage_depth=0, max_category_share=1.0, max_structure_share=1.0)
            for s in seeds
        ],
        "evolve, no crossover": [run_evolve(s, crossover_share=0.0) for s in seeds],
        "evolve": [run_evolve(s) for s in seeds],
    }
    print(f"SYNTHETIC landscape, {SIMS} simulations, mean of {len(seeds)} seeds")
    for name, rows in table.items():
        print(f"{name:22}", {key: round(value, 2) for key, value in average(rows).items()})
        pairs = [
            (a["good_regions"], b["good_regions"])
            for a, b in zip(table["evolve"], rows, strict=True)
        ]
        better, worse = sum(a > b for a, b in pairs), sum(a < b for a, b in pairs)
        print(f"{'':22} evolve finds more good regions in {better} seeds, fewer in {worse}")
