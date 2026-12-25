"""Quality-diversity search over hypothesis-bound expressions (docs/02, "WQ evolve").

Results compete only inside a niche (field categories x structure x horizon) and by Pareto
dominance, so one strong, crowded form cannot take over the run. Parents exist in memory during
one run and are never reported (UD-01). Nothing here can reach BRAIN except the guarded runner.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import math
import random
import re
from collections import Counter, deque
from collections.abc import Callable, Collection, Generator, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from statistics import median
from typing import Any, Final

from adapters.genomic_wqb.headless_runner import (
    _UNKNOWN,
    HeadlessGenomicRunner,
    WQCandidateSpec,
    WQSimOutcome,
    each_outcome,
)
from adapters.genomic_wqb.sim_slots import BrainBusyError
from core.contracts import WQLifecycleState
from core.exceptions import BudgetExceededError
from silos.worldquant.catalog import CatalogField, WQCatalog
from silos.worldquant.evolve_policy import EventFields, EvolvePolicy, HypothesisTemplate
from silos.worldquant.grammar import (
    ROLE_SHAPES,
    ZERO_FILL,
    Grammar,
    GrammarError,
    Node,
    replace,
    walk,
)
from silos.worldquant.sim_settings import (
    GRID_NAMES,
    SettingsError,
    brain_names,
    complete_settings,
    refusal,
    settings_key,
)

__all__ = ["EvolveEngine", "report_lines"]

_SUB_UNIVERSE_CHECK: Final = "LOW_SUB_UNIVERSE_SHARPE"
# Every other state (pending, unverified, error) says nothing about the expression.
_MEASURED: Final = frozenset(
    {WQLifecycleState.CHECKS_FAIL, WQLifecycleState.CORR_BLOCKED, WQLifecycleState.SUBMITTABLE}
)
_TRIAL_KEYS: Final = (
    "expression",
    "settings",
    "alpha_id",
    "state",
    "measured",
    "accepted",
    "slots",
    "error_kind",
)
_MEASURES: Final = ("level", "change", "own_history", "dispersion", "comovement")
_NORMALISERS: Final = frozenset({"cross_section", "group_norm"})
_NEIGHBOURS: Final = 2  # of a pass: every look-back shorter, and longer. The same for settings.
# Words that say how often or how a value is reported, before the quantity itself.
_PREFIX: Final = re.compile(
    r"(?:(?:\[?(?:annual|quarterly|daily)\]?|the|raw|company)[\s:]+"
    r"|value of (?:annual|quarterly) field:\s*)*",
    re.IGNORECASE,
)
_COPY: Final = re.compile(r"(?:_fast_d1|_v?\d+)+$")  # the end of the name of a second copy
_FILL: Final = "ts_backfill"
_SMOOTH: Final = "ts_mean"
_KINDS: Final = ("seed", "mutation", "crossover", "settings", "robustness")  # how it was made
_SWAPPABLE: Final = _NORMALISERS | {*_MEASURES, "vector_reduce", "ratio"}


def _plain(text: str) -> str:
    """The text without case, extra white space and closing punctuation. Only that is ignored."""
    return " ".join(text.split()).casefold().rstrip(" .!?,;:…。")


def _claim_key(idea: str, direction: int, categories: tuple[str, ...], horizon: str) -> str:
    claim = json.dumps([idea, direction, categories, horizon])
    return hashlib.sha256(claim.encode()).hexdigest()[:8]


def _quantity(field: CatalogField) -> str:
    """The description from the quantity on."""
    text = field.description.strip()
    return text[_PREFIX.match(text).end() :]  # type: ignore[union-attr]


def _filled(node: Node, rule: EventFields) -> Node:
    """``node`` with a value on the days without an event."""
    if not rule.fill:
        return Node("op", ZERO_FILL, (node,))
    return Node("op", _FILL, (node, Node("window", str(rule.fill))))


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
    settings: Mapping[str, Any]  # where it starts
    reasons: Mapping[str, str]  # by setting, for each one that the idea chose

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
        settings: Mapping[str, Any],
        reasons: Mapping[str, str],
    ) -> Hypothesis:
        """The id covers what is claimed, so one source can state several hypotheses."""
        key = _claim_key(_plain(idea), direction, niche.categories, niche.horizon)
        return cls(
            id=f"{label}#{key}",
            idea=idea,
            direction=direction,
            horizon=niche.horizon,
            categories=niche.categories,
            source=source,
            measures=measures,
            pools=tuple(pools),
            settings=settings,
            reasons=reasons,
        )

    @property
    def key(self) -> str:
        """The claim alone, without who proposed it."""
        return self.id.rpartition("#")[2]

    def spelled(self, idea: str) -> str:
        """The key that versions before 2026-12-26 gave to this spelling of the idea."""
        return _claim_key(idea, self.direction, self.categories, self.horizon)

    def record(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "idea": self.idea,
            "direction": self.direction,
            "horizon": self.horizon,
            "field_categories": list(self.categories),
            "source": self.source,
            "settings_reasons": dict(self.reasons),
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
    settings: Mapping[str, Any] = field(default_factory=dict)
    reasons: Mapping[str, str] = field(default_factory=dict)
    variant: bool = False  # the parent's expression with one other setting

    @property
    def kind(self) -> str:
        if self.variant:
            return "settings"
        return ("seed", "mutation", "crossover")[len(self.parents)]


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
    above_a_limit: bool = False  # any correlation, by its own limit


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


# Asks for one simulation after the other and gets each result back.
type _Request = tuple[Node, Mapping[str, Any], str]
# None asks for nothing: it waits until the budget of another test may be free again.
type _Reply = tuple[WQSimOutcome, Measurement | None]
type _Evaluation = Generator[_Request | None, _Reply | None, None]


@dataclass(eq=False)
class _Job:
    """One simulation. ``number`` and ``known`` tell afterwards what a proposal could be based on."""

    candidate: Candidate
    tree: Node
    settings: Mapping[str, Any]
    kind: str
    evaluation: _Evaluation
    number: int = 0  # order of proposal
    known: int = 0  # results that were there at that moment


@dataclass(eq=False)
class _Generation:
    size: int
    wanted: int  # seeds come first, so a budget that runs out never cuts their share
    seeds: int = 0
    children: int = 0
    dry: bool = False  # no further seed can be found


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
        record: Callable[[dict[str, Any]], object],
        templates: Sequence[HypothesisTemplate],
        w1_seeds: Sequence[WQCandidateSpec] = (),
        prior_expressions: Iterable[str] = (),
        fixed_settings: Mapping[str, Any] | None = None,
        prior_settings: Mapping[str, Collection[str]] | None = None,
    ) -> None:
        self._runner = runner
        self._catalog = catalog
        self._account = account
        self._campaign = campaign_id
        self._policy = policy
        self._record = record  # called once for every simulation
        self._rng = random.Random(seed)
        self.grammar = Grammar(
            catalog,
            policy.roles,
            policy.commutative,
            policy.min_coverage,
            policy.exclusion_reasons,
        )
        self._events = self._event_rules()
        for f, rule in self._events.items():
            for name in (_FILL if rule.fill else ZERO_FILL, _SMOOTH):
                if name not in self.grammar.signatures:
                    self.grammar.fields.pop(f, None)
                    needed = "add with filter" if name == ZERO_FILL else name
                    self.grammar.excluded_fields[f] = f"has days without a value, needs {needed}"
                    break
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

        self._fixed = dict(fixed_settings or {})  # given by the user, so never varied
        self._grid = {name: getattr(catalog, name) for name in GRID_NAMES}
        self._base = complete_settings({**policy.settings, **self._fixed, **self._grid})
        if (problem := refusal(self._base, catalog.allowed_settings, grid=self._grid)) is not None:
            raise SettingsError(problem)
        self._ladders = self._allowed_ladders()
        self._per_pass = 2 * _NEIGHBOURS if self._ladders else _NEIGHBOURS  # at most
        self._prior_settings: dict[str, set[str]] = {}  # by the key at the end of an id
        for name, used in (prior_settings or {}).items():
            self._prior_settings.setdefault(name.rpartition("#")[2], set()).update(used)
        # Every spelling is known before the first candidate, so the order of the seeds is no matter.
        self._spellings: dict[str, set[str]] = {}
        ideas = [t.idea for t in templates]
        ideas += [str((s.genome or {}).get("economic_idea", "")).strip() for s in w1_seeds]
        for idea in ideas:
            self._spellings.setdefault(_plain(idea), set()).add(idea)
        self._held_settings: dict[str, dict[str, str]] = {}  # by hypothesis key, then candidate
        self._sent: set[str] = set()
        self._known: dict[str, tuple[WQSimOutcome, Measurement]] = {}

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
        self._kinds: dict[str, list[dict[str, Any]]] = {kind: [] for kind in _KINDS}
        self._hypotheses: set[str] = set()
        self._limit = self._attempts = self._slots = self._robustness_slots = 0
        self._queue: deque[_Job] = deque()  # neighbours of a pass, before any new proposal
        self._waiting: list[_Job] = []  # passes whose test has no budget yet
        self._running: dict[int, _Job] = {}
        self._owed: dict[str, int] = {}  # neighbours of a pass that have no result yet
        self._proposals = self._completions = 0
        self._last_order: dict[str, int] = {}  # of the result that is being handled
        self._generations: list[_Generation] = []
        self._generation_of: dict[str, int] = {}
        self._stop = "SIMS_USED"
        self._stop_error: str | None = None
        self.trials: list[dict[str, Any]] = []
        self.reports: list[dict[str, Any]] = []
        # For the user to look up in BRAIN: never successes, and only in the output.
        self.unconfirmed: list[dict[str, Any]] = []

    # ------------------------------------------------------------------ settings

    def _allowed_ladders(self) -> dict[str, tuple[str | int, ...]]:
        """The values that settings may move through. Empty when nothing may vary."""
        allowed = self._catalog.allowed_settings
        if allowed is None:
            return {}
        ladders = {
            name: tuple(v for v in ladder if allowed.problem({name: v}) is None)
            for name, ladder in self._policy.settings_search.items()
            if name not in self._fixed
        }
        return {name: ladder for name, ladder in ladders.items() if len(ladder) > 1}

    def _start(
        self, horizon: str, own: Mapping[str, Any] | None = None, reason: str = ""
    ) -> tuple[dict[str, Any], dict[str, str]]:
        """The settings that follow from an idea, and why. Nothing here has seen a result."""
        allowed = self._catalog.allowed_settings
        if allowed is None:
            return dict(self._base), {}
        rule = {h: r for h, r in self._policy.settings_by_horizon.items() if h == horizon}
        layers = [(r.values, r.reason) for r in rule.values()]
        settings, reasons = dict(self._base), {}
        for values, why in [*layers, *([(own, reason)] if own else [])]:
            for name, value in values.items():
                if name in self._fixed:
                    continue
                if (problem := allowed.problem({name: value})) is not None:
                    reasons[name] = f"{settings[name]} stays, because {problem}"
                    continue
                settings[name], reasons[name] = value, why
        return settings, reasons

    def _step(self, name: str, value: Any, step: int) -> Any:
        """The next value of a setting, or None at the end of its list."""
        ladder = self._ladders[name]
        if value in ladder:
            index = ladder.index(value) + step
            return ladder[index] if 0 <= index < len(ladder) else None
        if isinstance(value, str):  # a value without a place in the order
            return self._base[name] if step < 0 and self._base[name] in ladder else None
        numbers = [n for n in ladder if isinstance(n, int) and (n - value) * step > 0]
        return min(numbers, key=lambda n: abs(n - value), default=None)

    def _settings_neighbours(self, settings: Mapping[str, Any]) -> list[dict[str, Any]]:
        """Every searched setting one step down, and every one a step up."""
        found = []
        for step in (-1, 1):
            moved = {
                n: v for n in self._ladders if (v := self._step(n, settings[n], step)) is not None
            }
            if moved:
                found.append({**settings, **moved})
        return found

    def _key(self, tree: Node, settings: Mapping[str, Any]) -> str:
        return json.dumps([self.grammar.render(tree), dict(settings)], sort_keys=True)

    def _settings_of(self, hypothesis: Hypothesis, without: Collection[str] = ()) -> set[str]:
        """All settings that this idea was searched with, however the candidate was made.

        The key leaves out who proposed the idea, so another family name starts no new count. The
        test of a pass is not counted: it can only reject. ``without`` names candidates to ignore.
        """
        older = map(hypothesis.spelled, self._spellings.get(_plain(hypothesis.idea), ()))
        # Under "" stands what an old ledger row does not assign to an idea.
        prior = [self._prior_settings.get(k, set()) for k in ("", hypothesis.key, *older)]
        held = self._held_settings.get(hypothesis.key, {})
        return set().union(*prior, (s for name, s in held.items() if name not in without))

    def _too_many_settings(
        self, parts: Sequence[Part], settings: Mapping[str, Any], without: Collection[str] = ()
    ) -> bool:
        """Whether these settings would be one more than an idea may start from and vary to."""
        new, limit = settings_key(settings), 1 + self._policy.max_settings_variants
        used = [self._settings_of(part.hypothesis, without) for part in parts]
        return any(new not in found and len(found) >= limit for found in used)

    def _settings_child(self, parent: Candidate) -> Candidate | None:
        """The same expression with one setting one step away. A trial, but not a new idea."""
        options = [
            (name, value)
            for name in self._ladders
            for step in (-1, 1)
            if (value := self._step(name, parent.settings[name], step)) is not None
        ]
        options = [
            (name, value)
            for name, value in options
            if self._key(parent.tree, {**parent.settings, name: value}) not in self._sent
            and not self._too_many_settings(parent.parts, {**parent.settings, name: value})
        ]
        if not options:
            return None
        name, value = self._rng.choice(options)
        change = f"{name} {parent.settings[name]} -> {value}"
        return Candidate(
            f"c{len(self._candidates) + 1}",
            parent.parts,
            parent.tree,
            (parent.id,),
            (change,),
            parent.depth + 1,
            {**parent.settings, name: value},
            {**parent.reasons, name: f"one step from {parent.id}, tried after its result"},
            variant=True,
        )

    # ------------------------------------------------------------------ descriptions of a tree

    def niche(self, tree: Node) -> Niche:
        core = self._idea(self.grammar.signed(tree)[1])
        categories = {self.grammar.fields[f].category for f in self._data_fields(tree)}
        roles = [self.grammar.role_of[n.value] for _, n in walk(core) if n.kind == "op"]
        measures = [role for role in roles if role in _MEASURES or role == "recency"]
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

    # A prepared operand is a field with what its kind of data needs (policy ``event_fields``). That
    # is no part of the idea, so everything that describes, counts or varies one sees a bare field.

    def _event_rules(self) -> dict[str, EventFields]:
        """The first rule for every field that needs one."""
        found = {}
        for f in self.grammar.fields.values():
            for rule in self._policy.event_fields:
                if (
                    f.type in rule.types
                    and re.search(rule.category, f.category, re.IGNORECASE)
                    and re.match(rule.field, _quantity(f), re.IGNORECASE)
                    and not (rule.exclude and re.search(rule.exclude, f.description, re.IGNORECASE))
                ):
                    found[f.id] = rule
                    break
        return found

    def _operand(self, name: str, horizon: str, reducer: str | None = None) -> Node:
        """The field as a hypothesis may use it: one value a day, without gaps."""
        node = Node("field", name)
        if reducer:
            node = Node("op", reducer, (node,))
        if (rule := self._events.get(name)) is None:
            return node
        node = _filled(node, rule)
        if horizon in rule.mean:
            node = Node("op", _SMOOTH, (node, Node("window", str(rule.mean[horizon]))))
        return node

    def _source(self, node: Node) -> str | None:
        """The event field when ``node`` is only that field, reduced to one value a day."""
        if node.kind == "op" and self.grammar.role_of.get(node.value) == "vector_reduce":
            node = node.args[0]
        return node.value if node.kind == "field" and node.value in self._events else None

    def _operand_of(self, node: Node, smoothed: bool = True) -> str | None:
        """The field when ``node`` is exactly a prepared operand, else None."""
        days = None
        if smoothed and node.kind == "op" and node.value == _SMOOTH:
            days, node = node.args[1].value, node.args[0]
        if node.kind != "op" or node.value not in (_FILL, ZERO_FILL):
            return None
        if (name := self._source(node.args[0])) is None:
            return None
        rule = self._events[name]
        known = days is None or days in {str(n) for n in rule.mean.values()}
        return name if known and node == _filled(node.args[0], rule) else None

    def _operands(self, tree: Node) -> dict[tuple[int, ...], str]:
        """The place and field of every prepared operand."""

        def scan(node: Node, path: tuple[int, ...], smoothed: bool) -> None:
            if (name := self._operand_of(node, smoothed)) is not None:
                found[path] = name
                return
            for index, child in enumerate(node.args):
                scan(child, (*path, index), smoothed)

        found: dict[tuple[int, ...], str] = {}
        scan(tree, (), True)
        if found and not any(n.kind == "window" for _, n in _outside(tree, found)):
            found = {}  # the average is the only look-back, so it is the idea itself
            scan(tree, (), False)
        return found

    def _idea(self, tree: Node) -> Node:
        """The tree with every prepared operand written as its bare field."""
        for path, name in self._operands(tree).items():
            tree = replace(tree, path, Node("field", name))
        return tree

    def _filled(self, tree: Node) -> tuple[Node, list[str]]:
        """The same expression with the fixed filling wherever a seed fills an event field."""
        changes = []
        for path, node in list(walk(tree)):
            if node.kind != "op" or node.value != _FILL:
                continue
            if (name := self._source(node.args[0])) is None:
                continue
            if node != (fixed := _filled(node.args[0], self._events[name])):
                tree = replace(tree, path, fixed)
                before, after = self.grammar.render(node), self.grammar.render(fixed)
                changes.append(f"{before} -> {after} (fixed)")
        return tree, changes

    def _check_zeros(self, tree: Node) -> None:
        """Refuse a zero for a missing day except where the rule of the field asks for it.

        Fields without a rule are refused too: a missing price or profit is unknown, not zero, and
        nothing in the catalogue says otherwise.
        """
        for _, node in walk(tree):
            if node.kind == "op" and node.value == ZERO_FILL:
                name = self._source(node.args[0])
                if name is None or self._events[name].fill:
                    text = self.grammar.render(node)
                    raise GrammarError(f"{text}: only a raw count may be zero on a missing day")

    def _prepared(self, tree: Node, horizon: str) -> tuple[Node, list[str]]:
        """The same idea with every event field made continuous, and what was changed."""
        ready, changes = self._operands(tree), []
        places = dict(ready)
        for path, node in _outside(tree, ready):
            inside = path[:-1] in places  # the field below a vector operator that is listed already
            if not inside and (name := self._source(node)) is not None:
                places[path] = name
        for path, name in places.items():
            old = next(node for p, node in walk(tree) if p == path)
            reducers = [n.value for _, n in walk(old) if n.kind == "op"]
            reducers = [n for n in reducers if self.grammar.role_of[n] == "vector_reduce"]
            new = self._operand(name, horizon, reducers[0] if reducers else None)
            if new != old:
                tree = replace(tree, path, new)
                changes.append(f"{self.grammar.render(old)} -> {self.grammar.render(new)}")
        return tree, changes

    def _horizon(self, tree: Node) -> str:
        steps = walk(self._idea(tree))
        longest = max((int(n.value) for _, n in steps if n.kind == "window"), default=0)
        return next((h for h, w in self._policy.horizons.items() if longest in w), "none")

    def profile(self, tree: Node) -> _Profile:
        core = self._idea(self.grammar.signed(tree)[1])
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

    def _matching(self, category: str, field: str, exclude: str | None) -> dict[str, list[str]]:
        """Ids of the fields whose description starts with the quantity, by exact category."""
        found: dict[str, list[str]] = {}
        for f in sorted(self.grammar.fields.values(), key=lambda f: (f.category, f.id)):
            if not re.search(category, f.category, re.IGNORECASE):
                continue
            text = f"{f.id} {f.description}"
            if (
                re.match(field, _quantity(f), re.IGNORECASE)
                and not (exclude and re.search(exclude, text, re.IGNORECASE))
                and self._per_stock(f)
            ):
                found.setdefault(f.category, []).append(f.id)
        return found

    def _per_stock(self, f: CatalogField) -> bool:
        text = f"{f.id} {f.description}"
        return f.type != "GROUP" and not any(
            re.search(pattern, text, re.IGNORECASE) for pattern in self._policy.not_per_stock
        )

    def _unit(self, name: str) -> str:
        """What a field counts in, as far as its description tells."""
        f, units = self.grammar.fields[name], self._policy.units
        if re.search(units.relative, f.description, re.IGNORECASE):
            return "relative"
        return "per_share" if re.search(units.per_share, f.description, re.IGNORECASE) else "amount"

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
        options = [
            _SeedOption(template, category, tuple(ids), tuple(against))
            for category, ids in fields.items()
            for against in (partners.values() if template.against else [()])
        ]
        if "ratio" not in needed:
            return options
        same = []
        for option, unit in itertools.product(options, ("amount", "per_share")):
            mine = tuple(f for f in option.fields if self._unit(f) == unit)
            other = tuple(f for f in option.against if self._unit(f) == unit)
            if mine and other:
                same.append(_SeedOption(template, option.category, mine, other))
        if not same:
            self.unusable_templates[template.id] = "no two fields with the same unit for the ratio"
        return same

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
        operand = self._seed_operand(self._rng.choice(option.fields), template.horizon)
        window = Node("window", str(self._rng.choice(self._policy.horizons[template.horizon])))
        args: tuple[Node, ...] = (operand, window)
        if option.against:
            partner = self._seed_operand(self._rng.choice(option.against), template.horizon)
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
        rule = template.settings
        settings, reasons = self._start(
            template.horizon, rule.values if rule else None, rule.reason if rule else ""
        )
        hypothesis = Hypothesis.create(
            template.id,
            template.idea,
            template.direction,
            self.niche(tree),
            source="policies/wq_hypotheses.yaml",
            measures=template.measures,
            pools=pools,
            settings=settings,
            reasons=reasons,
        )
        return Part(hypothesis, tree)

    def _seed_operand(self, name: str, horizon: str) -> Node:
        reducer = None
        if self.grammar.fields[name].type == "VECTOR":
            reducer = self._rng.choice(self.grammar.by_role["vector_reduce"])
        return self._operand(name, horizon, reducer)

    def _import_seed(self, spec: WQCandidateSpec) -> None:
        try:
            self._w1.append(self._w1_seed(spec))
        except GrammarError as exc:
            self.rejected_seeds.append({"expression": spec.expression, "reason": str(exc)})

    def _w1_seed(self, spec: WQCandidateSpec) -> tuple[Part, tuple[str, ...]]:
        genome = spec.genome or {}
        own, why = self._own_settings(spec, genome.get("settings_reason"))
        atoms, idea = genome.get("source_atom_ids"), genome.get("economic_idea")
        if not isinstance(idea, str) or not idea.strip():
            raise GrammarError("a seed needs an economic idea")
        if (
            not isinstance(atoms, list)
            or not atoms
            or not all(isinstance(atom, str) and atom.strip() for atom in atoms)
        ):
            raise GrammarError("a seed needs the ids of its source atoms, none of them blank")
        tree, repeated = self.grammar.read(spec.expression)
        self._check_zeros(tree)
        tree, changes = self._filled(tree)
        changes = repeated + changes
        for path, node in list(_outside(tree, self._operands(tree))):
            if node.kind == "window":
                nearest = min(self._policy.windows, key=lambda w: (abs(w - int(node.value)), w))
                if str(nearest) != node.value:
                    changes.append(f"look-back {node.value} -> {nearest} (fixed list)")
                    tree = replace(tree, path, Node("window", str(nearest)))
        niche = self.niche(tree)
        if niche.horizon == "none":
            raise GrammarError("no look-back: the horizon is not stated and cannot be varied")
        tree, prepared = self._prepared(tree, niche.horizon)
        changes += prepared
        if (problem := self._invalid(tree)) is not None:  # moved look-backs can make inputs equal
            raise GrammarError(problem)
        direction = self.grammar.signed(tree)[0]
        if direction is None:
            raise GrammarError("the direction cannot be told from the expression")
        names = sorted({n.value for _, n in walk(tree) if n.kind == "field"})
        fields = [self.grammar.fields[name] for name in names]
        used = {n.value for _, n in walk(self._idea(tree)) if n.kind == "op"}
        roles = {self.grammar.role_of[name] for name in used}
        source = "+".join(sorted({atom.strip() for atom in atoms}))
        settings, reasons = self._start(niche.horizon, own, why)
        hypothesis = Hypothesis.create(
            f"w1:{spec.family}:{source}",
            idea.strip(),
            direction,
            niche,
            source=source,
            # A change may become scale-free, never the other way round.
            measures=("own_history",) if "change" in roles else (),
            pools=[self._related(f) for f in fields if f.type != "GROUP"],
            settings=settings,
            reasons=reasons,
        )
        return Part(hypothesis, tree), tuple(changes)

    def _own_settings(self, spec: WQCandidateSpec, reason: object) -> tuple[dict[str, Any], str]:
        """What a seed itself chose beyond the grid. It needs a reason and allowed values."""
        if {name: spec.settings.get(name) for name in GRID_NAMES} != self._grid:
            raise GrammarError(f"settings must be for the catalogue grid {self._grid}")
        try:
            given = brain_names(spec.settings)
            own = {name: value for name, value in given.items() if name not in GRID_NAMES}
            complete = complete_settings({**self._base, **own})
        except SettingsError as exc:
            raise GrammarError(str(exc)) from exc
        if (
            problem := refusal(complete, self._catalog.allowed_settings, grid=self._grid)
        ) is not None:
            raise GrammarError(problem)
        if other := sorted(n for n in own if n in self._fixed and complete[n] != self._fixed[n]):
            raise GrammarError(f"{', '.join(other)}: the command line fixed another value")
        # w1 writes the settings that the user fixed into every seed. Those are no choice of it.
        own = {name: value for name, value in own.items() if name not in self._fixed}
        if not own:
            return {}, ""
        if not isinstance(reason, str) or not reason.strip():
            raise GrammarError("settings need a reason")
        return {name: complete[name] for name in own}, reason.strip()

    def _related(self, field: CatalogField) -> frozenset[str]:
        """Copies of a W1 field. Only the same description under the same name shows one quantity.

        Shared words do not: volume is no price, and assets are no ratio to assets.
        """

        def copy_of(f: CatalogField) -> tuple[str, str]:
            return _COPY.sub("", f.id), _plain(f.description)

        related = {
            f.id
            for f in self.grammar.fields.values()
            if f.category == field.category
            and f.type == field.type
            and f.description.strip()
            and copy_of(f) == copy_of(field)
            and self._per_stock(f)
        }
        return frozenset(related | {field.id})

    # ------------------------------------------------------------------ variation

    def _edit(self, part: Part) -> tuple[Part, str] | None:
        """One change that keeps the hypothesis: its sign, look-backs and field pools stay."""
        hypothesis, options = part.hypothesis, []
        ready = self._operands(part.tree)
        for path, name in ready.items():
            same = self._replacements(hypothesis, name)
            if same:
                old = next(n for p, n in walk(part.tree) if p == path)
                options.append((path, [self._with_field(old, f) for f in same]))
        for path, node in _outside(part.tree, ready):
            if node.kind == "field":
                if same := self._replacements(hypothesis, node.value):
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
        before, after = (self._operand_of(n) or n.value for n in (old, new))
        return (
            Part(hypothesis, replace(part.tree, path, new)),
            f"{before} -> {after}{group}",
        )

    def _replacements(self, hypothesis: Hypothesis, name: str) -> list[str]:
        """Fields of the same pool that need the same preparation."""
        fields = self.grammar.fields
        pool = {f for p in hypothesis.pools if name in p for f in p} - {name}
        return sorted(
            f
            for f in pool
            if fields[f].type == fields[name].type and self._events.get(f) == self._events.get(name)
        )

    def _with_field(self, operand: Node, name: str) -> Node:
        if operand.kind == "field":
            return Node("field", name)
        return replace(operand, (0,), self._with_field(operand.args[0], name))

    def _other_normaliser(self, node: Node, role: str) -> list[Node]:
        if role == "group_norm":
            return [Node("op", n, node.args[:1]) for n in self.grammar.by_role["cross_section"]]
        return [
            Node("op", name, (node.args[0], Node("field", group)))
            for name in self.grammar.by_role["group_norm"]
            for group in self._groups
        ]

    def _pick_parent(self, exclude: Niche | None = None) -> tuple[Niche, Candidate] | None:
        """Every occupied niche is equally likely, however many members its front has."""
        open_niches = {
            niche: young
            for niche, front in self._fronts.items()
            if niche != exclude
            and (young := [c for c, _ in front if c.depth < self._policy.max_lineage_depth])
        }
        if not open_niches:
            return None
        niche, young = self._rng.choice(list(open_niches.items()))
        return niche, self._rng.choice(young)

    def _child(self) -> Candidate | None:
        picked = self._pick_parent()
        if picked is None:
            return None
        niche, parent = picked
        if self._ladders and self._rng.random() < self._policy.settings_share:
            return self._settings_child(parent)
        if self.grammar.by_role["combine"] and self._rng.random() < self._policy.crossover_share:
            other = self._pick_parent(exclude=niche)
            if other is not None:
                return self._crossover(parent, other[1])
        parts = list(parent.parts)
        index = self._rng.randrange(len(parts))
        if (edited := self._edit(parts[index])) is None:
            return None
        parts[index], change = edited
        return self._new(parts, (change,), parent)

    def _crossover(self, left: Candidate, right: Candidate) -> Candidate | None:
        parts = [self._rng.choice(left.parts), self._rng.choice(right.parts)]
        for part in parts:
            root = part.tree.args[0] if part.tree.value == "reverse" else part.tree
            if self.grammar.role_of.get(root.value) not in _NORMALISERS:
                return None  # adding values of unlike scale would silently drop one idea
        ids = [part.hypothesis.id for part in parts]
        if parts[0].hypothesis.key == parts[1].hypothesis.key:
            return None
        change = f"joined hypotheses {ids[0]} and {ids[1]}"
        if left.settings != right.settings:
            change += f", with the settings of {left.id}"
        return self._new(parts, (change,), left, right)

    def _new(
        self, parts: Sequence[Part], changes: tuple[str, ...], *parents: Candidate
    ) -> Candidate:
        """A seed starts with the settings of its hypothesis, a child with its first parent's."""
        origin = parents[0] if parents else parts[0].hypothesis
        name = f"c{len(self._candidates) + 1}"
        tree = parts[0].tree
        if len(parts) > 1:
            tree = Node("op", self.grammar.by_role["combine"][0], tuple(p.tree for p in parts))
        return Candidate(
            name,
            tuple(parts),
            tree,
            tuple(parent.id for parent in parents),
            changes,
            1 + max(parent.depth for parent in parents) if parents else 0,
            origin.settings,
            origin.reasons,
        )

    # ------------------------------------------------------------------ admission

    def _too_complex(self, tree: Node) -> str | None:
        nodes = [(len(path), node) for path, node in walk(self._idea(tree))]
        limits = self._policy.complexity
        counts = {
            "max_depth": 1 + max(depth for depth, node in nodes if node.kind == "op"),
            "max_nodes": len(nodes),
            "max_fields": len(self.profile(tree).fields),
            "max_constants": sum(node.kind == "number" for _, node in nodes),
        }
        over = [name for name, count in counts.items() if count > getattr(limits, name)]
        return f"above {', '.join(over)}" if over else None

    def _invalid(self, tree: Node) -> str | None:
        """Why this tree must not be simulated. Seeds, children and robustness checks all pass it."""
        try:
            self.grammar.check(tree)
        except GrammarError as exc:
            return str(exc)
        return self._too_complex(tree)

    def _broken(self, candidate: Candidate) -> bool:
        """The one check that a finished candidate still is what its hypotheses say."""
        for part in candidate.parts:
            h, niche = part.hypothesis, self.niche(part.tree)
            claim = (h.direction, h.categories, h.horizon)
            if (self.grammar.signed(part.tree)[0], niche.categories, niche.horizon) != claim:
                return True
            if not self._data_fields(part.tree) <= {f for pool in h.pools for f in pool}:
                return True
        return False

    def _refusal(self, candidate: Candidate) -> str | None:
        if self._invalid(candidate.tree) is not None:
            return "invalid"
        if self._broken(candidate):
            return "broken_hypothesis"
        if self._too_many_settings(candidate.parts, candidate.settings):
            return "settings_limit"
        niche = self.niche(candidate.tree)
        if any(self._category_trials[c] >= self._category_cap for c in niche.categories):
            return "category_cap"
        if self._structure_trials[niche.structure] >= self._structure_cap:
            return "structure_cap"
        if candidate.variant:  # its expression is its parent's, so only the settings must be new
            sent = self._key(candidate.tree, candidate.settings) in self._sent
            return "same_settings" if sent else None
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
        self._sent.add(self._key(candidate.tree, candidate.settings))
        for part in candidate.parts:
            held = self._held_settings.setdefault(part.hypothesis.key, {})
            held[candidate.id] = settings_key(candidate.settings)
        if not candidate.variant:
            self._remember(candidate.tree)
        return candidate

    def _give_back(self, candidate: Candidate) -> None:
        """Free the places of a candidate that BRAIN never got.

        The expression stays among the tried ones, or it would be proposed and refused forever.
        """
        niche = self.niche(candidate.tree)
        self._category_trials.subtract(niche.categories)
        self._structure_trials[niche.structure] -= 1
        for part in candidate.parts:
            del self._held_settings[part.hypothesis.key][candidate.id]

    def _may_fit_later(self, candidate: Candidate) -> bool:
        """Whether only running candidates, which may still be refused, hold the settings."""
        running = {job.candidate.id for job in self._running.values()}
        own = candidate.parts, candidate.settings
        return self._too_many_settings(*own) and not self._too_many_settings(*own, without=running)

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
            ready = (
                n
                for n, (part, _) in enumerate(self._w1)
                if not self._may_fit_later(self._new([part], ()))
            )
            if w1_turn and (number := next(ready, None)) is not None:
                part, changes = self._w1.pop(number)
            else:
                drawn = self._template_seed()
                if drawn is None:
                    return None
                part, changes = drawn, ()
            if (seed := self._admit(self._new([part], changes))) is not None:
                return seed
        return None

    def _propose(self) -> Candidate | None:
        """One candidate, made from every result there is now and from what is still running."""
        for _ in range(2):
            now = self._generations[-1] if self._generations else None
            if now is None or now.seeds + now.children >= now.size:
                now = self._new_generation()
            if (candidate := self._draw(now)) is not None:
                self._generation_of[candidate.id] = len(self._generations) - 1
                return candidate
            if not now.seeds + now.children:
                self._generations.pop()
                return None
            now.size = now.seeds + now.children  # nothing fits any more, so the next one starts
        return None

    def _new_generation(self) -> _Generation:
        size = min(self._policy.generation_size, self._left())
        share = self._policy.seed_share
        wanted = size if not self._fronts else math.ceil(round(size * share, 9))
        self._generations.append(_Generation(size, wanted))
        return self._generations[-1]

    def _draw(self, now: _Generation) -> Candidate | None:
        def next_seed() -> Candidate | None:
            seed = None if now.dry else self._next_seed(w1_turn=now.seeds % 2 == 0)
            now.dry = seed is None
            now.seeds += seed is not None
            return seed

        if now.seeds < now.wanted and (seed := next_seed()) is not None:
            return seed
        share = self._policy.seed_share
        allowed = min(now.size - now.seeds, math.floor(now.seeds * (1 - share) / share))
        if now.children >= allowed:
            return None
        for _ in range(self._policy.max_draws):
            if (child := self._admit(self._child())) is not None:
                now.children += 1
                return child
        return next_seed()

    # ------------------------------------------------------------------ simulation

    def _left(self) -> int:
        """Simulations that are neither used, running nor promised to the test of a pass."""
        searching = sum(job.kind != "robustness" for job in self._running.values())
        return self._limit - self._attempts - searching - sum(self._owed.values())

    def _reachable(self) -> int:
        """What may be left when the tests of earlier passes end at their next simulation."""
        testing = sum(job.kind == "robustness" for job in self._running.values())
        return self._left() + sum(self._owed.values()) - testing

    def _reserved(self) -> bool:
        """Whether one more proposal would take the test away from a pass that may still come.

        A pass without its test is not reported. When too little is left for a test in any case,
        waiting protects nothing, so the last simulations run together.
        """
        after, reachable = self._left() - 1, self._reachable()
        searching = [job.candidate for job in self._running.values() if job.kind != "robustness"]
        if not searching:  # only the proposal itself could need it, and it is not known yet
            return after < self._per_pass <= reachable - 1
        return any(after < len(self._unmeasured(c)) <= reachable for c in searching)

    def _search_job(self) -> _Job | None:
        """The next proposal, or None when there is no budget or no idea for one."""
        if self._left() < 1 or self._waiting or self._reserved():
            self._stop = "SIMS_USED"
            return None
        if (candidate := self._propose()) is None:
            self._stop = "NO_NEW_CANDIDATE"
            return None
        self._stop = "SIMS_USED"
        evaluation = self._evaluate(candidate, self._slots + len(self._running))
        request = next(evaluation)
        assert request is not None  # the first request is the candidate itself
        return _Job(candidate, *request, evaluation)

    def _jobs(self) -> Iterator[WQCandidateSpec | None]:
        """What to simulate next. The runner asks whenever BRAIN has room for one more."""
        while self._stop_error is None:
            job = self._queue.popleft() if self._queue else self._search_job()
            if job is None:
                if not self._running:
                    return
                yield None  # a running simulation may still change that
                continue
            self._proposals += 1
            job.number, job.known = self._proposals, self._completions
            self._running[job.number] = job
            yield self._spec(job)

    def _spec(self, job: _Job) -> WQCandidateSpec:
        candidate = job.candidate
        return WQCandidateSpec(
            expression=self.grammar.render(job.tree),
            settings=dict(job.settings),
            genome={
                "evolve_id": candidate.id,
                "origin": job.kind,
                "proposal": job.number,
                "hypotheses": [part.hypothesis.id for part in candidate.parts],
            },
            family=str(self.niche(candidate.tree)),
            source_tag="evolve",
        )

    def _finish(self, outcome: WQSimOutcome) -> None:
        """Count and record one result, then let its evaluation go on."""
        job = self._running.pop((outcome.candidate.genome or {})["proposal"])
        self._completions += 1
        self._slots += outcome.sim_slots_consumed
        # The limit counts every request, so that errors cannot repeat forever.
        self._attempts += max(1, outcome.sim_slots_consumed)
        if job.kind == "robustness":
            self._robustness_slots += outcome.sim_slots_consumed
            self._owed[job.candidate.id] -= 1
        if job.kind != "robustness" and _never_sent(outcome):
            self._give_back(job.candidate)
        m = self._measure(outcome)
        if m is not None:
            self._known[self._key(job.tree, job.settings)] = outcome, m
        row = self._result_row(outcome, m)
        trial = {
            "kind": job.kind,
            "evolve_id": job.candidate.id,
            "hypotheses": [part.hypothesis.id for part in job.candidate.parts],
            "changes": list(job.candidate.changes),
            **self._order(job),
            **{key: row[key] for key in _TRIAL_KEYS},
            "passed": m is not None and m.state is WQLifecycleState.SUBMITTABLE,
            "sharpe": None if m is None else m.metrics["Sharpe"],
        }
        if "unconfirmed_warnings" in row:
            self.unconfirmed.append({"kind": job.kind, "evolve_id": job.candidate.id, **row})
        self._kinds[job.kind].append(trial)
        interrupt: KeyboardInterrupt | None = None
        try:
            self._record(trial)
        # The result is paid for, so any error here must not lose it. run() stops instead.
        except (Exception, KeyboardInterrupt) as exc:  # noqa: BLE001
            error = f"{type(exc).__name__}: {exc}"
            self._stop_error = f"{self._stop_error}; {error}" if self._stop_error else error
            interrupt = exc if isinstance(exc, KeyboardInterrupt) else None
        self._last_order = self._order(job)
        self._resume(job, (outcome, m))
        waiting, self._waiting = self._waiting, []
        for other in waiting:
            self._resume(other, None)
        if interrupt is not None:
            raise interrupt

    def _resume(self, job: _Job, reply: _Reply | None) -> None:
        try:
            request = job.evaluation.send(reply)
        except StopIteration:
            return
        if request is None:
            self._waiting.append(job)
        else:
            self._queue.append(_Job(job.candidate, *request, job.evaluation))

    def _order(self, job: _Job) -> dict[str, int]:
        return {
            "proposal": job.number,
            "results_known_at_proposal": job.known,
            "completion": self._completions,
        }

    def _measure(self, outcome: WQSimOutcome) -> Measurement | None:
        """The result as a lesson, or None when it teaches nothing."""
        result, report = outcome.tier2_result, outcome.tier1_metrics
        state = outcome.tier1_state if result is None else result.lifecycle_state
        metrics = report.get("metrics", {})
        # Its numbers are verified. Only what the warning means for a submission is open.
        only_warnings = result is not None and "unconfirmed_warnings" in result.report_summary
        if (
            outcome.cache_hit
            or "error" in report
            or not (state in _MEASURED or only_warnings)
            or any(name not in metrics for name in self._policy.objectives)
        ):
            return None
        known = []
        if result is not None:
            pair = (result.report_summary.get("self_corr"), result.report_summary.get("prod_corr"))
            known = [float(value) for value in pair if value is not None]
        if (state is WQLifecycleState.SUBMITTABLE or only_warnings) and len(known) < 2:
            return None  # a pass without both correlations is not verified
        return Measurement(
            state,
            {name: float(value) for name, value in metrics.items()},
            max(known) if known else None,
            result is not None and "high_correlations" in result.report_summary,
        )

    def _correlated(self, m: Measurement) -> bool:
        above = m.correlation is not None and m.correlation >= self._policy.correlation_limit
        return m.state is WQLifecycleState.CORR_BLOCKED or m.above_a_limit or above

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
        """All look-backs one step down, and all one step up."""
        low, high = self._policy.outer_windows  # only here, so the edges of the list are tested too
        ladder, found = [low, *self._policy.windows, high], []
        for step in (-1, 1):
            moved = tree
            for path, node in _outside(tree, self._operands(tree)):
                if node.kind == "window":
                    window = ladder[ladder.index(int(node.value)) + step]
                    moved = replace(moved, path, Node("window", str(window)))
            found.append(moved)
        return found

    def _cases(self, candidate: Candidate) -> list[tuple[str, Node, Mapping[str, Any]]] | None:
        """What the test of a pass simulates, or None when it cannot be tested."""
        own = candidate.settings
        neighbours = self._neighbours(candidate.tree)
        if any(tree == candidate.tree or self._invalid(tree) for tree in neighbours):
            return None
        cases = [("look-back", tree, own) for tree in neighbours]
        return cases + [("settings", candidate.tree, s) for s in self._settings_neighbours(own)]

    def _unmeasured(self, candidate: Candidate) -> set[str]:
        """The cases that still need a simulation. A settings variant may have measured some."""
        cases = self._cases(candidate) or []
        return {self._key(tree, settings) for _, tree, settings in cases} - set(self._known)

    def _robustness(
        self, candidate: Candidate, center: Measurement, rows: list[dict[str, Any]]
    ) -> Generator[_Request | None, _Reply | None, str]:
        """The verdict. ``rows`` gets every finished neighbour, also if a later one raises."""
        if (cases := self._cases(candidate)) is None:
            return "UNVERIFIED"
        floor = self._policy.min_neighbour_sharpe_ratio * center.metrics["Sharpe"]
        try:
            while True:
                new = self._unmeasured(candidate)
                if self._stop_error is not None:
                    return "NOT_FINISHED"
                if len(new) <= self._left():
                    break
                if len(new) > self._reachable():
                    return "NOT_RUN_BUDGET"
                yield None  # the test of another pass may end early
            self._owed[candidate.id] = len(new)
            # One after the other, because the first may settle it.
            for varied, tree, settings in cases:
                if self._stop_error is not None:
                    return "NOT_FINISHED"
                key = self._key(tree, settings)
                order: dict[str, Any] = {"reused": True}
                m: Measurement | None
                if key in self._known:
                    outcome, m = self._known[key]
                    self._owed[candidate.id] -= key in new  # measured by another one since then
                else:
                    reply = yield tree, settings, "robustness"
                    assert reply is not None
                    outcome, m = reply
                    if outcome.cache_hit and key in self._known:
                        outcome, m = self._known[key]
                    else:
                        order = self._last_order
                rows.append(
                    {
                        "kind": "robustness",
                        "varied": varied,
                        **order,
                        **self._result_row(outcome, m),
                    }
                )
                if m is None:
                    stopped = self._stop_error is not None or "unfinished" in rows[-1]
                    return "NOT_FINISHED" if stopped else "UNVERIFIED"
                if m.metrics["Sharpe"] < floor:
                    return "LONE_SPIKE"
            return "PASSED"
        except BudgetExceededError:
            return "NOT_RUN_BUDGET"
        finally:
            self._owed.pop(candidate.id, None)

    @staticmethod
    def _result_row(outcome: WQSimOutcome, m: Measurement | None) -> dict[str, Any]:
        result, report = outcome.tier2_result, outcome.tier1_metrics
        slots = outcome.sim_slots_consumed
        error_kind = None
        if outcome.cache_hit:
            error_kind = "cached"
        elif "lint_issues" in report:
            error_kind = "lint"
        elif "error" in report:
            error_kind = "lost" if slots else "refused"
            if "answer_lost" in report:
                error_kind = "unknown"  # sent and counted, but BRAIN may not have taken it
        row: dict[str, Any] = {
            "accepted": slots > 0,  # counts as a simulation
            "slots": slots,
            "error_kind": error_kind,
            "expression": outcome.candidate.expression,
            "settings": outcome.candidate.settings,
            "alpha_id": outcome.tier1_alpha_id if result is None else result.alpha_id,
            "state": (outcome.tier1_state if result is None else result.lifecycle_state).value,
            "measured": m is not None,
            "metrics": dict(report.get("metrics", {})),
            "correlation": None if m is None else m.correlation,
        }
        if result is not None:
            for key in ("reason", "unconfirmed_warnings"):
                if key in result.report_summary:
                    row[key] = result.report_summary[key]
        if (problem := report.get("error") or report.get("lint_issues")) is not None:
            row["error"] = problem
        for key in ("locations", "unfinished"):
            if key in report:
                row[key] = report[key]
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
                "settings": dict(c.settings),
            }
            for c in sorted(seen.values(), key=lambda c: int(c.id[1:]))
        ]

    def _evaluate(self, candidate: Candidate, before: int) -> _Evaluation:
        """``before`` counts the simulations of this run that were sent earlier."""
        niche = self.niche(candidate.tree)
        hypotheses = [part.hypothesis for part in candidate.parts]
        reply = yield candidate.tree, candidate.settings, candidate.kind
        assert reply is not None
        outcome, m = reply
        if outcome.sim_slots_consumed:
            self._hypotheses.update(h.id for h in hypotheses)
        row = {
            "id": candidate.id,
            "kind": candidate.kind,
            "niche": str(niche),
            "hypotheses": [h.id for h in hypotheses],
            "parents": list(candidate.parents),
            "changes": list(candidate.changes),
            "settings_reasons": dict(candidate.reasons),
            **self._last_order,
            **self._result_row(outcome, m),
        }
        self.trials.append(row)
        if m is None:
            return
        if m.state is WQLifecycleState.SUBMITTABLE and not self._correlated(m):
            check = row["robustness"] = {
                "verdict": "NOT_FINISHED",
                "settings": self._settings_test(candidate.settings),
                "neighbours": [],
            }
            check["verdict"] = yield from self._robustness(candidate, m, check["neighbours"])
            if check["verdict"] != "PASSED":
                return
            self._report(candidate, outcome, row, before)
        self._keep_as_parent(candidate, m)

    def _settings_test(self, settings: Mapping[str, Any]) -> str:
        if self._settings_neighbours(settings):
            return f"one step around {', '.join(self._ladders)}"
        if not self._ladders:
            return f"NOT TESTED: {self._settings_status()}"
        stuck = [
            f"{name} {settings[name]} has no neighbour in {', '.join(map(str, ladder))}"
            for name, ladder in self._ladders.items()
        ]
        return f"NOT TESTED: {'; '.join(stuck)}"

    def _settings_status(self) -> str:
        if self._ladders:
            return f"searched: {', '.join(self._ladders)}"
        if self._catalog.allowed_settings is None:
            return "the catalogue has no allowed settings, so only the defaults are used"
        return "every searched setting is fixed or has only one allowed value"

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
                "settings_reasons": dict(candidate.reasons),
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
                    "simulations_in_run_after_robustness": self._slots,
                    "distinct_hypotheses_tried_in_run": len(self._hypotheses),
                    # Beside the first one of each idea.
                    "settings_variants_of_its_hypotheses": sum(
                        len(self._settings_of(part.hypothesis)) - 1 for part in candidate.parts
                    ),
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

    @staticmethod
    def _summary(trials: Sequence[dict[str, Any]]) -> dict[str, Any]:
        trials = [trial for trial in trials if trial["accepted"]]
        sharpes = [trial["sharpe"] for trial in trials if trial["measured"]]
        return {
            "trials": len(trials),
            "measured": len(sharpes),
            "passes": sum(trial["passed"] for trial in trials),
            "median_sharpe": median(sharpes) if sharpes else None,
        }

    @staticmethod
    def _end_check(job: _Job, exc: BudgetExceededError) -> None:
        """Tell the test of a pass that its next neighbour cannot be simulated."""
        try:
            job.evaluation.throw(exc)
        except StopIteration:
            pass

    def _rounds(self) -> list[dict[str, Any]]:
        niches: dict[int, list[str]] = {}
        for row in self.trials:
            if row["accepted"]:
                niches.setdefault(self._generation_of[row["id"]], []).append(row["niche"])
        return [
            {
                "generation": number,
                "proposed_seeds": generation.seeds,
                "proposed_children": generation.children,
                "simulated": len(niches.get(number, [])),
                "effective_niches": round(self._effective(niches.get(number, [])), 3),
            }
            for number, generation in enumerate(self._generations)
        ]

    def run(self, sims: int) -> dict[str, Any]:
        if sims < 1:
            raise ValueError("sims must be positive")
        self._limit = sims
        self._set_caps()
        stop: str | None = None
        error: str | None = None
        outcomes = self._runner.iter_batch(
            self._jobs(), campaign_id=self._campaign, check_account=self._account
        )
        try:
            each_outcome(outcomes, self._finish)
        except BudgetExceededError as exc:
            stop = f"BUDGET: {exc}"
            for job in [*self._queue, *self._running.values()]:
                if job.kind == "robustness":
                    self._end_check(job, exc)
            for job in self._waiting:
                self._end_check(job, exc)
        except (Exception, KeyboardInterrupt) as exc:
            if not self.trials:
                raise
            stop = "BRAIN_BUSY" if isinstance(exc, BrainBusyError) else "ERROR"
            error = f"{type(exc).__name__}: {exc}"
        if self._stop_error is not None:
            stop = "ERROR"
            repeated = error is None or error in self._stop_error
            error = self._stop_error if repeated else f"{self._stop_error}; {error}"
        unused: dict[str, list[str]] = {}
        for name, reason in self.grammar.excluded_fields.items():
            unused.setdefault(reason, []).append(name)
        return {
            **({"run_error": error} if error else {}),
            "stop_reason": stop or self._stop,
            "settings_search": self._settings_status(),
            "fixed_settings": self._fixed,
            "sims_requested": sims,
            "attempts": self._attempts,
            "sims_for_search": self._slots - self._robustness_slots,
            "sims_for_robustness": self._robustness_slots,
            "sim_slots_consumed": self._slots,
            "distinct_hypotheses": len(self._hypotheses),
            "distinct_niches": len({row["niche"] for row in self.trials if row["accepted"]}),
            "by_kind": {kind: self._summary(rows) for kind, rows in self._kinds.items()},
            "rounds": self._rounds(),
            "trials": self.trials,
            "skipped_before_simulation": dict(sorted(self._skipped.items())),
            "reported": len(self.reports),
            "prior_checks": self.prior_checks,
            "prior_checks_outside_grammar": self.prior_unread,
            "rejected_w1_seeds": self.rejected_seeds,
            "excluded_operators": self.grammar.excluded,
            "excluded_fields": {
                reason: {"count": len(names), "fields": names}
                for reason, names in sorted(unused.items())
            },
            "unusable_templates": self.unusable_templates,
            "categories_without_template": sorted(
                {f.category for f in self._catalog.fields if f.type in ("MATRIX", "VECTOR")}
                - {option.category for option in self._options}
            ),
        }


def _never_sent(outcome: WQSimOutcome) -> bool:
    """Whether it is certain that BRAIN never ran this and nothing was spent.

    A repeat of a request whose answer was lost earlier is not certain. A cached result was run.
    """
    report = outcome.tier1_metrics
    if outcome.sim_slots_consumed or outcome.cache_hit or report.get("answer_lost"):
        return False
    if "locations" in report or "unfinished" in report:
        return False
    return "lint_issues" in report or ("error" in report and _UNKNOWN not in str(report["error"]))


def _moved(neighbour: dict[str, Any], entry: dict[str, Any]) -> str:
    changed = {k: v for k, v in neighbour["settings"].items() if v != entry["settings"].get(k)}
    return "".join(f"{name} {value}, " for name, value in changed.items())


def _outside(
    tree: Node, places: Collection[tuple[int, ...]]
) -> Iterator[tuple[tuple[int, ...], Node]]:
    """Every node that is not part of one of these places."""
    for path, node in walk(tree):
        if not any(path[: len(place)] == place for place in places):
            yield path, node


def report_lines(number: int, e: dict[str, Any]) -> list[str]:
    selection = e["selection"]
    lines = [
        f"## {number}. {e['alpha_id']}",
        f"- account_alias: `{e['account_alias']}`",
        f"- checked_at_utc: `{e['checked_at_utc']}`",
        f"- expression: `{e['expression']}`",
        f"- settings: `{json.dumps(e['settings'], sort_keys=True)}`",
        *(f"- why this {name}: {why}" for name, why in e["settings_reasons"].items()),
        f"- metrics: `{json.dumps(e['metrics'], sort_keys=True)}`",
        f"- highest self/prod correlation: `{e['correlation']}`",
        f"- simulations sent before this one in the run: {selection['simulations_before_in_run']}",
        f"- hypotheses tried in the run: {selection['distinct_hypotheses_tried_in_run']}",
        f"- settings variants of its idea: {selection['settings_variants_of_its_hypotheses']}",
        f"- checks in the ledger before the run: {selection['checks_in_ledger_before_run']}",
        f"- sub-universe check: {e['sub_universe_check']}",
    ]
    lines += [f"- hypothesis `{h['id']}` ({h['source']}): {h['idea']}" for h in e["hypotheses"]]
    lines += [
        f"- robustness ({n['varied']}): `{n['expression']}` {_moved(n, e)}"
        f"Sharpe {n['metrics']['Sharpe']}"
        for n in e["robustness"]["neighbours"]
    ]
    lines.append(f"- robustness of the settings: {e['robustness']['settings']}")
    lines += [
        f"- lineage {c['id']} from {c['parents'] or 'seed'}: {c['changes']} `{c['expression']}`"
        for c in e["lineage"]
    ]
    return [*lines, ""]
