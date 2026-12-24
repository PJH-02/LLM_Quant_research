"""Quality-diversity search over hypothesis-bound expressions (docs/02, "WQ evolve").

Results compete only inside a niche (field categories x structure x horizon) and by Pareto
dominance, so one strong, crowded form cannot take over the run. Parents exist in memory during
one run and are never reported (UD-01). Nothing here can reach BRAIN except the guarded runner.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from adapters.genomic_wqb.headless_runner import (
    HeadlessGenomicRunner,
    WQCandidateSpec,
    WQSimOutcome,
)
from core.contracts import WQLifecycleState
from core.exceptions import BudgetExceededError
from silos.worldquant.catalog import CatalogField, WQCatalog
from silos.worldquant.evolve_policy import EvolvePolicy, HypothesisTemplate
from silos.worldquant.grammar import ROLE_SHAPES, Grammar, GrammarError, Node, replace, walk
from silos.worldquant.reports import RunMode, write_report

__all__ = ["EvolveEngine", "write_reports"]

_SUB_UNIVERSE_CHECK: Final = "LOW_SUB_UNIVERSE_SHARPE"
# Every other state (pending, unverified, error) says nothing about the expression.
_MEASURED: Final = frozenset(
    {WQLifecycleState.CHECKS_FAIL, WQLifecycleState.CORR_BLOCKED, WQLifecycleState.SUBMITTABLE}
)
_MEASURES: Final = ("level", "change", "own_history", "dispersion", "comovement")
_NORMALISERS: Final = frozenset({"cross_section", "group_norm"})
_SWAPPABLE: Final = _NORMALISERS | {*_MEASURES, "vector_reduce", "ratio"}


@dataclass(frozen=True)
class Hypothesis:
    """Fixed before the first simulation. ``pools`` are the fields that may replace each other."""

    id: str
    idea: str
    direction: int
    horizon: str
    categories: tuple[str, ...]
    source: str
    measures: tuple[str, ...]
    pools: tuple[frozenset[str], ...]

    @classmethod
    def create(
        cls,
        label: str,
        idea: str,
        direction: int,
        niche: Niche,
        *,
        source: str,
        measures: tuple[str, ...],
        pools: Iterable[frozenset[str]],
    ) -> Hypothesis:
        """The id covers what is claimed, so one source can state several hypotheses."""
        claim = json.dumps([idea, direction, niche.categories, niche.horizon])
        name = f"{label}#{hashlib.sha256(claim.encode()).hexdigest()[:8]}"
        return cls(
            name, idea, direction, niche.horizon, niche.categories, source, measures, tuple(pools)
        )

    def record(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "idea": self.idea,
            "direction": self.direction,
            "horizon": self.horizon,
            "field_categories": list(self.categories),
            "source": self.source,
        }


@dataclass(frozen=True)
class Part:
    """One hypothesis and its expression. A crossover holds two parts, a mutation changes one."""

    hypothesis: Hypothesis
    tree: Node


@dataclass(frozen=True)
class Candidate:
    id: str
    parts: tuple[Part, ...]
    tree: Node
    parents: tuple[str, ...] = ()
    changes: tuple[str, ...] = ()
    depth: int = 0


@dataclass(frozen=True)
class Niche:
    categories: tuple[str, ...]
    structure: str
    horizon: str

    def __str__(self) -> str:
        return f"{'+'.join(self.categories)}|{self.structure}|{self.horizon}"


@dataclass(frozen=True)
class Measurement:
    state: WQLifecycleState
    metrics: dict[str, float]
    correlation: float | None  # the higher of self and prod correlation, None when not read


@dataclass(frozen=True)
class _Profile:
    shape: str
    fields: tuple[str, ...]
    operators: frozenset[str]


@dataclass(frozen=True)
class _SeedOption:
    template: HypothesisTemplate
    category: str
    fields: tuple[str, ...]
    against: tuple[str, ...]


class EvolveEngine:
    def __init__(
        self,
        runner: HeadlessGenomicRunner,
        catalog: WQCatalog,
        *,
        account: str,
        campaign_id: str,
        seed: int,
        policy: EvolvePolicy,
        templates: Sequence[HypothesisTemplate],
        w1_seeds: Sequence[WQCandidateSpec] = (),
        prior_expressions: Iterable[str] = (),
    ) -> None:
        self._runner = runner
        self._catalog = catalog
        self._account = account
        self._campaign = campaign_id
        self._policy = policy
        self._rng = random.Random(seed)
        self.grammar = Grammar(catalog, policy.roles, policy.commutative)
        self._words = {
            f.id: frozenset(
                re.findall(r"[a-z]{3,}", f"{f.id} {f.description}".lower().replace("_", " "))
            )
            for f in self.grammar.fields.values()
        }
        self._groups = tuple(
            name
            for name in policy.group_fields
            if name in self.grammar.fields and self.grammar.fields[name].type == "GROUP"
        )

        self._shapes: set[str] = set()
        self._tried: list[_Profile] = []
        self._category_draws: Counter[str] = Counter()  # tried in earlier runs, drawn in this one
        self._template_draws: Counter[str] = Counter()
        self.prior_checks = 0
        self.prior_unread = 0
        for text in prior_expressions:
            self._remember_prior(text)

        self.unusable_templates: dict[str, str] = {}
        self._options = [option for t in templates for option in self._seed_options(t)]
        self.rejected_seeds: list[dict[str, str]] = []
        self._w1: list[tuple[Part, tuple[str, ...]]] = []
        for spec in w1_seeds:
            self._import_seed(spec)

        self._candidates: dict[str, Candidate] = {}
        self._category_trials: Counter[str] = Counter()
        self._structure_trials: Counter[str] = Counter()
        self._category_cap = self._structure_cap = 0
        self._skipped: Counter[str] = Counter()
        self._fronts: dict[Niche, list[tuple[Candidate, Measurement]]] = {}
        self._parent_draws: Counter[Niche] = Counter()
        self._hypotheses: set[str] = set()
        self._limit = self._spent = self._slots = self._robustness_sims = 0
        self.trials: list[dict[str, Any]] = []
        self.reports: list[dict[str, Any]] = []

    # ------------------------------------------------------------------ descriptions of a tree

    def niche(self, tree: Node) -> Niche:
        core = self.grammar.signed(tree)[1]
        categories = {self.grammar.fields[f].category for f in self._data_fields(tree)}
        roles = [self.grammar.role_of[n.value] for _, n in walk(core) if n.kind == "op"]
        measures = [role for role in roles if role in _MEASURES]
        if roles and roles[0] == "combine":
            structure = "combination"
        else:
            # The outermost measure names the structure; plain smoothing only when nothing else does.
            structure = next(
                (m for m in measures if m != "level"), measures[0] if measures else "other"
            )
            if "ratio" in roles:
                structure += "_ratio"
        return Niche(tuple(sorted(categories)), structure, self._horizon(tree))

    def _data_fields(self, tree: Node) -> set[str]:
        names = {n.value for _, n in walk(tree) if n.kind == "field"}
        return {name for name in names if self.grammar.fields[name].type != "GROUP"}

    def _horizon(self, tree: Node) -> str:
        longest = max((int(n.value) for _, n in walk(tree) if n.kind == "window"), default=0)
        return next((h for h, w in self._policy.horizons.items() if longest in w), "none")

    def profile(self, tree: Node) -> _Profile:
        core = self.grammar.signed(tree)[1]
        used = {n.value for _, n in walk(core) if n.kind == "op"}
        # The role counts beside the name, so rank and zscore are half the same operator.
        operators = used | {f"role:{self.grammar.role_of[name]}" for name in used}
        fields = tuple(sorted(self._data_fields(tree)))
        return _Profile(self.grammar.shape(core), fields, frozenset(operators))

    def _field_similarity(self, left: str, right: str) -> float:
        if left == right:
            return 1.0
        a, b = self._words[left], self._words[right]
        return len(a & b) / len(a | b) if a | b else 0.0

    @staticmethod
    def _operator_similarity(a: _Profile, b: _Profile) -> float:
        return len(a.operators & b.operators) / len(a.operators | b.operators)

    def similarity(self, a: _Profile, b: _Profile) -> float:
        """Mean of shared operators and best-matching fields, 1.0 for the same shape."""
        if a.shape == b.shape:
            return 1.0
        best = [max(self._field_similarity(f, g) for g in b.fields) for f in a.fields]
        best += [max(self._field_similarity(f, g) for f in a.fields) for g in b.fields]
        return (sum(best) / len(best) + self._operator_similarity(a, b)) / 2

    def _too_similar(self, tree: Node) -> bool:
        profile, limit = self.profile(tree), self._policy.max_similarity
        return profile.shape in self._shapes or any(
            # Even equal fields cannot reach the limit when too few operators are shared.
            (1 + self._operator_similarity(profile, other)) / 2 >= limit
            and self.similarity(profile, other) >= limit
            for other in self._tried
        )

    def _remember(self, tree: Node) -> None:
        profile = self.profile(tree)
        self._shapes.add(profile.shape)
        self._tried.append(profile)

    def _remember_prior(self, text: str) -> None:
        self.prior_checks += 1
        try:
            tree = self.grammar.parse(text)
        except GrammarError:
            self.prior_unread += 1  # outside this grammar, so it cannot be generated again either
            return
        self._remember(tree)
        self._category_draws.update(self.niche(tree).categories)

    # ------------------------------------------------------------------ hypotheses and seeds

    def _usable(self, field: CatalogField) -> bool:
        covered = field.coverage is None or field.coverage >= self._policy.min_coverage
        reducible = field.type == "MATRIX" or bool(self.grammar.by_role["vector_reduce"])
        return field.type != "GROUP" and covered and reducible

    def _matching(self, category: str, field: str, exclude: str | None) -> dict[str, list[str]]:
        """Matching field ids by exact catalogue category."""
        found: dict[str, list[str]] = {}
        for f in sorted(self.grammar.fields.values(), key=lambda f: (f.category, f.id)):
            text = f"{f.id} {f.description}"
            if (
                self._usable(f)
                and re.search(category, f.category, re.IGNORECASE)
                and re.search(field, text, re.IGNORECASE)
                and not (exclude and re.search(exclude, text, re.IGNORECASE))
            ):
                found.setdefault(f.category, []).append(f.id)
        return found

    def _seed_options(self, template: HypothesisTemplate) -> list[_SeedOption]:
        needed = set(template.measures) | {"cross_section"}
        if template.direction < 0:
            needed.add("reverse")
        if template.against and "comovement" not in template.measures:
            needed.add("ratio")
        missing = sorted(role for role in needed if not self.grammar.by_role[role])
        if missing:
            self.unusable_templates[template.id] = f"no catalogue operator for {', '.join(missing)}"
            return []
        partners: dict[str, list[str]] = {}
        if template.against:
            query = template.against
            partners = self._matching(query.category, query.field, query.exclude)
        both_sides = {f for ids in partners.values() for f in ids}
        fields = self._matching(template.category, template.field, template.exclude)
        fields = {
            c: left
            for c, ids in fields.items()
            if (left := [f for f in ids if f not in both_sides])
        }
        if not fields or (template.against and not partners):
            self.unusable_templates[template.id] = "no matching field in the catalogue"
            return []
        return [
            _SeedOption(template, category, tuple(ids), tuple(against))
            for category, ids in fields.items()
            for against in (partners.values() if template.against else [()])
        ]

    def _operand(self, field: str) -> Node:
        leaf = Node("field", field)
        if self.grammar.fields[field].type == "VECTOR":
            return Node("op", self._rng.choice(self.grammar.by_role["vector_reduce"]), (leaf,))
        return leaf

    def _template_seed(self) -> Part | None:
        if not self._options:
            return None
        option = min(
            self._options,
            key=lambda o: (
                self._category_draws[o.category],
                self._template_draws[o.template.id],
                self._rng.random(),
            ),
        )
        self._category_draws[option.category] += 1
        self._template_draws[option.template.id] += 1
        template = option.template
        measure = self._rng.choice(template.measures)
        operand = self._operand(self._rng.choice(option.fields))
        window = Node("window", str(self._rng.choice(self._policy.horizons[template.horizon])))
        args: tuple[Node, ...] = (operand, window)
        if option.against:
            partner = self._operand(self._rng.choice(option.against))
            if measure == "comovement":
                args = (operand, partner, window)
            else:
                ratio = self._rng.choice(self.grammar.by_role["ratio"])
                args = (Node("op", ratio, (operand, partner)), window)
        core = Node("op", self._rng.choice(self.grammar.by_role[measure]), args)
        tree = Node("op", self._rng.choice(self.grammar.by_role["cross_section"]), (core,))
        if template.direction < 0:
            tree = Node("op", "reverse", (tree,))
        pools = [frozenset(option.fields)]
        if option.against:
            pools.append(frozenset(option.against))
        hypothesis = Hypothesis.create(
            template.id,
            template.idea,
            template.direction,
            self.niche(tree),
            source="policies/wq_hypotheses.yaml",
            measures=template.measures,
            pools=pools,
        )
        return Part(hypothesis, tree)

    def _import_seed(self, spec: WQCandidateSpec) -> None:
        try:
            self._w1.append(self._w1_seed(spec))
        except GrammarError as exc:
            self.rejected_seeds.append({"expression": spec.expression, "reason": str(exc)})

    def _w1_seed(self, spec: WQCandidateSpec) -> tuple[Part, tuple[str, ...]]:
        grid = {k: getattr(self._catalog, k) for k in ("region", "universe", "delay")}
        if spec.settings != grid:
            raise GrammarError(f"settings must be exactly the catalogue grid {grid}")
        genome = spec.genome or {}
        atoms, idea = genome.get("source_atom_ids"), genome.get("economic_idea")
        if not isinstance(idea, str) or not idea.strip():
            raise GrammarError("a seed needs an economic idea")
        if (
            not isinstance(atoms, list)
            or not atoms
            or not all(isinstance(atom, str) and atom.strip() for atom in atoms)
        ):
            raise GrammarError("a seed needs the ids of its source atoms, none of them blank")
        tree, changes = self.grammar.parse(spec.expression), []
        for path, node in list(walk(tree)):
            if node.kind == "window":
                nearest = min(self._policy.windows, key=lambda w: (abs(w - int(node.value)), w))
                if str(nearest) != node.value:
                    changes.append(f"look-back {node.value} -> {nearest} (fixed list)")
                    tree = replace(tree, path, Node("window", str(nearest)))
        niche = self.niche(tree)
        if niche.horizon == "none":
            raise GrammarError("no look-back: the horizon is not stated and cannot be varied")
        if (problem := self._too_complex(tree)) is not None:
            raise GrammarError(problem)
        direction = self.grammar.signed(tree)[0]
        if direction is None:
            raise GrammarError("the direction cannot be told from the expression")
        names = sorted({n.value for _, n in walk(tree) if n.kind == "field"})
        fields = [self.grammar.fields[name] for name in names]
        roles = {self.grammar.role_of.get(n.value) for _, n in walk(tree) if n.kind == "op"}
        source = "+".join(sorted({atom.strip() for atom in atoms}))
        hypothesis = Hypothesis.create(
            f"w1:{spec.family}:{source}",
            idea.strip(),
            direction,
            niche,
            source=source,
            # A change may become scale-free, never the other way round.
            measures=("own_history",) if "change" in roles else (),
            pools=[self._related(f) for f in fields if f.type != "GROUP"],
        )
        return Part(hypothesis, tree), tuple(changes)

    def _related(self, field: CatalogField) -> frozenset[str]:
        related = {
            f.id
            for f in self.grammar.fields.values()
            if f.category == field.category
            and f.type == field.type
            and self._usable(f)
            and self._field_similarity(f.id, field.id) >= self._policy.related_field_min
        }
        return frozenset(related | {field.id})

    # ------------------------------------------------------------------ variation

    def _edit(self, part: Part) -> tuple[Part, str] | None:
        """One change that keeps the hypothesis: its sign, look-backs and field pools stay."""
        hypothesis, options = part.hypothesis, []
        for path, node in walk(part.tree):
            if node.kind == "field":
                pool = {f for p in hypothesis.pools if node.value in p for f in p} - {node.value}
                same = sorted(
                    f
                    for f in pool
                    if self.grammar.fields[f].type == self.grammar.fields[node.value].type
                )
                if same:
                    options.append((path, [Node("field", f) for f in same]))
            elif node.kind == "op":
                role = self.grammar.role_of[node.value]
                if role not in _SWAPPABLE:
                    continue
                roles = {role} | (set(hypothesis.measures) if role in _MEASURES else set())
                names = [
                    name
                    for r in sorted(roles)
                    for name in self.grammar.by_role[r]
                    if name != node.value and ROLE_SHAPES[r] == ROLE_SHAPES[role]
                ]
                nodes = [Node("op", name, node.args) for name in names]
                if role in _NORMALISERS:
                    nodes += self._other_normaliser(node, role)
                if nodes:
                    options.append((path, nodes))
        if not options:
            return None
        path, choices = self._rng.choice(options)
        new = self._rng.choice(choices)
        old = next(node for p, node in walk(part.tree) if p == path)
        group = (
            f" by {new.args[1].value}"
            if self.grammar.role_of.get(new.value) == "group_norm"
            else ""
        )
        return (
            Part(hypothesis, replace(part.tree, path, new)),
            f"{old.value} -> {new.value}{group}",
        )

    def _other_normaliser(self, node: Node, role: str) -> list[Node]:
        if role == "group_norm":
            return [Node("op", n, node.args[:1]) for n in self.grammar.by_role["cross_section"]]
        return [
            Node("op", name, (node.args[0], Node("field", group)))
            for name in self.grammar.by_role["group_norm"]
            for group in self._groups
        ]

    def _join(self, parts: Sequence[Part]) -> Node:
        if len(parts) == 1:
            return parts[0].tree
        return Node("op", self.grammar.by_role["combine"][0], tuple(p.tree for p in parts))

    def _pick_parent(self, exclude: Niche | None = None) -> tuple[Niche, Candidate] | None:
        """Take the least used niche first, then any member of its front."""
        open_niches = {
            niche: young
            for niche, front in self._fronts.items()
            if niche != exclude
            and (young := [c for c, _ in front if c.depth < self._policy.max_lineage_depth])
        }
        if not open_niches:
            return None
        niche = min(open_niches, key=lambda n: (self._parent_draws[n], self._rng.random()))
        self._parent_draws[niche] += 1
        return niche, self._rng.choice(open_niches[niche])

    def _child(self) -> Candidate | None:
        picked = self._pick_parent()
        if picked is None:
            return None
        niche, parent = picked
        if self.grammar.by_role["combine"] and self._rng.random() < self._policy.crossover_share:
            other = self._pick_parent(exclude=niche)
            if other is not None:
                return self._crossover(parent, other[1])
        parts = list(parent.parts)
        index = self._rng.randrange(len(parts))
        if (edited := self._edit(parts[index])) is None:
            return None
        parts[index], change = edited
        return self._new(parts, (parent.id,), (change,), parent.depth + 1)

    def _crossover(self, left: Candidate, right: Candidate) -> Candidate | None:
        parts = [self._rng.choice(left.parts), self._rng.choice(right.parts)]
        for part in parts:
            root = part.tree.args[0] if part.tree.value == "reverse" else part.tree
            if self.grammar.role_of.get(root.value) not in _NORMALISERS:
                return None  # adding values of unlike scale would silently drop one idea
        ids = [part.hypothesis.id for part in parts]
        if ids[0] == ids[1]:
            return None
        change = f"joined hypotheses {ids[0]} and {ids[1]}"
        return self._new(parts, (left.id, right.id), (change,), max(left.depth, right.depth) + 1)

    def _new(
        self, parts: Sequence[Part], parents: tuple[str, ...], changes: tuple[str, ...], depth: int
    ) -> Candidate:
        name = f"c{len(self._candidates) + 1}"
        return Candidate(name, tuple(parts), self._join(parts), parents, changes, depth)

    # ------------------------------------------------------------------ admission

    def _too_complex(self, tree: Node) -> str | None:
        nodes = [(len(path), node) for path, node in walk(tree)]
        limits = self._policy.complexity
        counts = {
            "max_depth": 1 + max(depth for depth, node in nodes if node.kind == "op"),
            "max_nodes": len(nodes),
            "max_fields": len(self.profile(tree).fields),
            "max_constants": sum(node.kind == "number" for _, node in nodes),
        }
        over = [name for name, count in counts.items() if count > getattr(limits, name)]
        return f"above {', '.join(over)}" if over else None

    def _broken(self, candidate: Candidate) -> bool:
        """The one check that a finished candidate still is what its hypotheses say."""
        try:
            self.grammar.check(candidate.tree)
        except GrammarError:
            return True
        for part in candidate.parts:
            h, niche = part.hypothesis, self.niche(part.tree)
            claim = (h.direction, h.categories, h.horizon)
            if (self.grammar.signed(part.tree)[0], niche.categories, niche.horizon) != claim:
                return True
            if not self._data_fields(part.tree) <= {f for pool in h.pools for f in pool}:
                return True
        return False

    def _refusal(self, candidate: Candidate) -> str | None:
        if self._broken(candidate):
            return "broken_hypothesis"
        if self._too_complex(candidate.tree) is not None:
            return "too_complex"
        niche = self.niche(candidate.tree)
        if any(self._category_trials[c] >= self._category_cap for c in niche.categories):
            return "category_cap"
        if self._structure_trials[niche.structure] >= self._structure_cap:
            return "structure_cap"
        return "too_similar" if self._too_similar(candidate.tree) else None

    def _admit(self, candidate: Candidate | None) -> Candidate | None:
        if candidate is None:
            return None
        if (reason := self._refusal(candidate)) is not None:
            self._skipped[reason] += 1
            return None
        self._candidates[candidate.id] = candidate
        # Robustness simulations never come here: the caps limit the search, not its checks.
        niche = self.niche(candidate.tree)
        self._category_trials.update(niche.categories)
        self._structure_trials[niche.structure] += 1
        self._remember(candidate.tree)
        return candidate

    def _set_caps(self) -> None:
        """A share of the budget, or an equal split when there are too few kinds to fill it."""
        categories = {o.category for o in self._options}
        structures = {
            m if o.template.against is None or m == "comovement" else f"{m}_ratio"
            for o in self._options
            for m in o.template.measures
        }
        for part, _ in self._w1:
            niche = self.niche(part.tree)
            categories.update(niche.categories)
            structures.add(niche.structure)

        def cap(share: float, kinds: int) -> int:
            return math.ceil(round(self._limit * max(share, 1 / max(kinds, 1)), 9))

        self._category_cap = cap(self._policy.max_category_share, len(categories))
        self._structure_cap = cap(self._policy.max_structure_share, len(structures))

    def _next_seed(self, w1_turn: bool) -> Candidate | None:
        for _ in range(self._policy.max_draws):
            if w1_turn and self._w1:
                part, changes = self._w1.pop(0)
            else:
                drawn = self._template_seed()
                if drawn is None:
                    return None
                part, changes = drawn, ()
            if (seed := self._admit(self._new([part], (), changes, 0))) is not None:
                return seed
        return None

    def _generation(self, size: int, seed_share: float) -> tuple[list[Candidate], int]:
        """New seeds come first, so a budget that runs out never cuts their share."""
        wanted = size if not self._fronts else math.ceil(round(size * seed_share, 9))
        seeds: list[Candidate] = []
        children: list[Candidate] = []

        def add_seeds(count: int) -> None:
            for _ in range(count):
                if (seed := self._next_seed(w1_turn=len(seeds) % 2 == 0)) is None:
                    return
                seeds.append(seed)

        add_seeds(wanted)
        share = self._policy.min_seed_share
        allowed = min(size - len(seeds), math.floor(len(seeds) * (1 - share) / share))
        for _ in range(self._policy.max_draws):
            if len(children) >= allowed:
                break
            if (child := self._admit(self._child())) is not None:
                children.append(child)
        if len(children) < allowed and len(seeds) == wanted:
            add_seeds(allowed - len(children))
        return seeds + children, len(seeds)

    # ------------------------------------------------------------------ simulation

    def _simulate(
        self, tree: Node, family: str, genome: dict[str, Any]
    ) -> tuple[WQSimOutcome, Measurement | None]:
        c = self._catalog
        spec = WQCandidateSpec(
            expression=self.grammar.render(tree),
            settings={
                "region": c.region,
                "universe": c.universe,
                "delay": c.delay,
                **self._policy.settings,
            },
            genome=genome,
            family=family,
            source_tag="evolve",
        )
        (outcome,) = self._runner.run_batch(
            [spec], campaign_id=self._campaign, check_account=self._account
        )
        self._slots += outcome.sim_slots_consumed
        # A failed request is spent too: BRAIN may have run it, and errors must not repeat forever.
        self._spent += max(1, outcome.sim_slots_consumed)
        return outcome, self._measure(outcome)

    def _measure(self, outcome: WQSimOutcome) -> Measurement | None:
        """The result as a lesson, or None when it teaches nothing."""
        result, report = outcome.tier2_result, outcome.tier1_metrics
        state = outcome.tier1_state if result is None else result.lifecycle_state
        metrics = report.get("metrics", {})
        if (
            outcome.cache_hit
            or "error" in report
            or state not in _MEASURED
            or any(name not in metrics for name in self._policy.objectives)
        ):
            return None
        known = []
        if result is not None:
            pair = (result.report_summary.get("self_corr"), result.report_summary.get("prod_corr"))
            known = [float(value) for value in pair if value is not None]
        if state is WQLifecycleState.SUBMITTABLE and len(known) < 2:
            return None  # a pass without both correlations is not verified
        return Measurement(
            state,
            {name: float(value) for name, value in metrics.items()},
            max(known) if known else None,
        )

    def _correlated(self, m: Measurement) -> bool:
        return m.state is WQLifecycleState.CORR_BLOCKED or (
            m.correlation is not None and m.correlation >= self._policy.correlation_limit
        )

    def _dominates(self, a: Measurement, b: Measurement) -> bool:
        def scores(m: Measurement) -> list[float]:
            signs = {"higher": 1.0, "lower": -1.0}
            values = [signs[way] * m.metrics[name] for name, way in self._policy.objectives.items()]
            return [*values, -(1.0 if m.correlation is None else m.correlation)]

        pairs = list(zip(scores(a), scores(b), strict=True))
        return all(x >= y for x, y in pairs) and any(x > y for x, y in pairs)

    def _keep_as_parent(self, candidate: Candidate, m: Measurement) -> None:
        if self._correlated(m) or m.metrics["Sharpe"] <= self._policy.min_parent_sharpe:
            return
        front = self._fronts.setdefault(self.niche(candidate.tree), [])
        if any(self._dominates(other, m) for _, other in front):
            return
        front[:] = [(c, other) for c, other in front if not self._dominates(m, other)]
        front.append((candidate, m))

    def _neighbours(self, tree: Node) -> list[Node]:
        """All look-backs one step down, and all one step up on the fixed list."""
        windows, found = self._policy.windows, []
        for step in (-1, 1):
            moved = tree
            for path, node in walk(tree):
                if node.kind == "window":
                    index = min(max(windows.index(int(node.value)) + step, 0), len(windows) - 1)
                    moved = replace(moved, path, Node("window", str(windows[index])))
            if moved != tree:
                found.append(moved)
        return found

    def _robustness(self, candidate: Candidate, center: Measurement) -> dict[str, Any]:
        neighbours = self._neighbours(candidate.tree)
        if not neighbours:
            return {"verdict": "NO_NEIGHBOUR", "neighbours": []}
        if self._limit - self._spent < len(neighbours):
            return {"verdict": "NOT_RUN_BUDGET", "neighbours": []}
        floor = self._policy.min_neighbour_sharpe_ratio * center.metrics["Sharpe"]
        rows: list[dict[str, Any]] = []
        for tree in neighbours:
            family, genome = (
                str(self.niche(tree)),
                {"evolve_id": candidate.id, "origin": "robustness"},
            )
            before = self._spent
            try:
                outcome, m = self._simulate(tree, family, genome)
            except BudgetExceededError:
                return {"verdict": "NOT_RUN_BUDGET", "neighbours": rows}
            self._robustness_sims += self._spent - before
            rows.append(self._result_row(outcome, m))
            if m is None:
                return {"verdict": "UNVERIFIED", "neighbours": rows}
            if m.metrics["Sharpe"] < floor:
                return {"verdict": "LONE_SPIKE", "neighbours": rows}
        return {"verdict": "PASSED", "neighbours": rows}

    @staticmethod
    def _result_row(outcome: WQSimOutcome, m: Measurement | None) -> dict[str, Any]:
        result, report = outcome.tier2_result, outcome.tier1_metrics
        row: dict[str, Any] = {
            "expression": outcome.candidate.expression,
            "alpha_id": outcome.tier1_alpha_id if result is None else result.alpha_id,
            "state": (outcome.tier1_state if result is None else result.lifecycle_state).value,
            "measured": m is not None,
            "metrics": dict(report.get("metrics", {})),
            "correlation": None if m is None else m.correlation,
        }
        if (problem := report.get("error") or report.get("lint_issues")) is not None:
            row["error"] = problem
        return row

    def _lineage(self, candidate: Candidate) -> list[dict[str, Any]]:
        """The candidate and all its ancestors, oldest first."""
        seen: dict[str, Candidate] = {}
        pending = [candidate]
        while pending:
            current = pending.pop()
            seen[current.id] = current
            pending += [self._candidates[p] for p in current.parents if p not in seen]
        return [
            {
                "id": c.id,
                "expression": self.grammar.render(c.tree),
                "parents": list(c.parents),
                "changes": list(c.changes),
            }
            for c in sorted(seen.values(), key=lambda c: int(c.id[1:]))
        ]

    def _evaluate(self, candidate: Candidate) -> None:
        niche = self.niche(candidate.tree)
        hypotheses = [part.hypothesis for part in candidate.parts]
        self._hypotheses.update(h.id for h in hypotheses)
        before = self._spent
        outcome, m = self._simulate(
            candidate.tree,
            str(niche),
            {"evolve_id": candidate.id, "hypotheses": [h.id for h in hypotheses]},
        )
        row = {
            "id": candidate.id,
            "niche": str(niche),
            "hypotheses": [h.id for h in hypotheses],
            "parents": list(candidate.parents),
            "changes": list(candidate.changes),
            **self._result_row(outcome, m),
        }
        self.trials.append(row)
        if m is None:
            return
        if m.state is WQLifecycleState.SUBMITTABLE and not self._correlated(m):
            row["robustness"] = self._robustness(candidate, m)
            if row["robustness"]["verdict"] != "PASSED":
                return
            self._report(candidate, outcome, row, before)
        self._keep_as_parent(candidate, m)

    def _report(
        self, candidate: Candidate, outcome: WQSimOutcome, row: dict[str, Any], before: int
    ) -> None:
        result = outcome.tier2_result
        if result is None:
            raise ValueError("SUBMITTABLE outcome without a Tier-2 result")
        self.reports.append(
            {
                **{
                    k: row[k] for k in ("alpha_id", "expression", "niche", "metrics", "correlation")
                },
                "settings": outcome.candidate.settings,
                "account_alias": result.account_alias,
                "checked_at_utc": result.checked_at_utc,
                "hypotheses": [part.hypothesis.record() for part in candidate.parts],
                "lineage": self._lineage(candidate),
                "robustness": row["robustness"],
                "sub_universe_check": result.check_snapshot.checks.get(
                    _SUB_UNIVERSE_CHECK, "NOT_PROVIDED"
                ),
                "selection": {
                    "simulations_before_in_run": before,
                    "simulations_in_run_after_robustness": self._spent,
                    "distinct_hypotheses_tried_in_run": len(self._hypotheses),
                    "checks_in_ledger_before_run": self.prior_checks,
                },
            }
        )

    # ------------------------------------------------------------------ run

    @staticmethod
    def _effective(niches: Sequence[str]) -> float:
        """exp(entropy): how many equally used niches would be this diverse."""
        total = len(niches)
        shares = [count / total for count in Counter(niches).values()]
        return math.exp(-sum(p * math.log(p) for p in shares)) if total else 0.0

    def run(self, sims: int) -> dict[str, Any]:
        if sims < 1:
            raise ValueError("sims must be positive")
        policy = self._policy
        self._limit = sims
        self._set_caps()
        seed_share, stop = policy.min_seed_share, "SIMS_USED"
        rounds: list[dict[str, Any]] = []
        while self._spent < sims:
            size = min(policy.generation_size, sims - self._spent)
            batch, seeds = self._generation(size, seed_share)
            if not batch:
                stop = "NO_NEW_CANDIDATE"
                break
            first = len(self.trials)
            try:
                for candidate in batch:
                    if self._spent >= sims:
                        break
                    self._evaluate(candidate)
            except BudgetExceededError as exc:
                stop = f"BUDGET: {exc}"
            niches = [str(row["niche"]) for row in self.trials[first:]]
            effective = self._effective(niches)
            low = bool(niches) and effective / len(niches) < policy.min_niche_evenness
            step = policy.seed_share_step if low else -policy.seed_share_step
            rounds.append(
                {
                    "generation": len(rounds),
                    "proposed_seeds": seeds,
                    "proposed_children": len(batch) - seeds,
                    "simulated": len(niches),
                    "effective_niches": round(effective, 3),
                    "seed_share": seed_share,
                }
            )
            seed_share = min(
                max(round(seed_share + step, 9), policy.min_seed_share), policy.max_seed_share
            )
            if stop != "SIMS_USED":
                break
        return {
            "stop_reason": stop,
            "sims_requested": sims,
            "sims_spent": self._spent,
            "sims_for_search": self._spent - self._robustness_sims,
            "sims_for_robustness": self._robustness_sims,
            "sim_slots_consumed": self._slots,
            "distinct_hypotheses": len(self._hypotheses),
            "distinct_niches": len({row["niche"] for row in self.trials}),
            "rounds": rounds,
            "trials": self.trials,
            "skipped_before_simulation": dict(sorted(self._skipped.items())),
            "reported": len(self.reports),
            "prior_checks": self.prior_checks,
            "prior_checks_outside_grammar": self.prior_unread,
            "rejected_w1_seeds": self.rejected_seeds,
            "excluded_operators": self.grammar.excluded,
            "excluded_fields": self.grammar.excluded_fields,
            "unusable_templates": self.unusable_templates,
            "categories_without_template": sorted(
                {f.category for f in self._catalog.fields if f.type in ("MATRIX", "VECTOR")}
                - {option.category for option in self._options}
            ),
        }


def write_reports(
    path: Path, campaign_id: str, mode: RunMode, entries: list[dict[str, Any]]
) -> None:
    lines: list[str] = []
    for number, e in enumerate(entries, 1):
        selection = e["selection"]
        lines += [
            f"## {number}. {e['alpha_id']}",
            f"- account_alias: `{e['account_alias']}`",
            f"- checked_at_utc: `{e['checked_at_utc']}`",
            f"- expression: `{e['expression']}`",
            f"- settings: `{json.dumps(e['settings'], sort_keys=True)}`",
            f"- metrics: `{json.dumps(e['metrics'], sort_keys=True)}`",
            f"- highest self/prod correlation: `{e['correlation']}`",
            f"- simulations before this one in the run: {selection['simulations_before_in_run']}",
            f"- hypotheses tried in the run: {selection['distinct_hypotheses_tried_in_run']}",
            f"- checks in the ledger before the run: {selection['checks_in_ledger_before_run']}",
            f"- sub-universe check: {e['sub_universe_check']}",
        ]
        lines += [f"- hypothesis `{h['id']}` ({h['source']}): {h['idea']}" for h in e["hypotheses"]]
        lines += [
            f"- robustness: `{n['expression']}` Sharpe {n['metrics']['Sharpe']}"
            for n in e["robustness"]["neighbours"]
        ]
        lines += [
            f"- lineage {c['id']} from {c['parents'] or 'seed'}: {c['changes']} `{c['expression']}`"
            for c in e["lineage"]
        ]
        lines.append("")
    write_report(path, campaign_id, mode, entries, lines)
