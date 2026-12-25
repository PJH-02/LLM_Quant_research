"""W0.5 baseline engine: 0-LLM GA rounds over the headless runner (05 §7.2, 06 §8.3-8.5).

Candidate generation reuses the pure GenomicWQB ``genome_models`` / ``bandit`` /
``directed_mutation`` modules. Failure handling is deterministic: turnover failures queue a
directed decay/smoothing mutation, five consecutive failures of one check mark the family
DORMANT, ERROR / CHECK_UNVERIFIED results never train the bandit, and a SUBMITTABLE result is
only reported to disk -- no automated actor may submit (UD-04).
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any

from adapters.genomic_wqb import module_guard
from adapters.genomic_wqb.headless_runner import (
    HeadlessGenomicRunner,
    WQCandidateSpec,
    WQSimOutcome,
    each_outcome,
)
from core.contracts import WQLifecycleState
from core.paths import REPO_ROOT as _REPO_ROOT
from silos.worldquant.reports import RunMode, append_report, report_path

__all__ = ["DORMANT_THRESHOLD", "W05BaselineEngine"]

DORMANT_THRESHOLD = 5
_UNLEARNABLE = frozenset(
    {
        WQLifecycleState.CHECK_UNVERIFIED,
        WQLifecycleState.CHECKS_PENDING,
        WQLifecycleState.UNVERIFIABLE_WITHOUT_SUBMIT,
        WQLifecycleState.GENERATED,
    }
)
_TURNOVER_DIRECTIVES = ("decay", "smoothing")


def _mutation_class(spec: WQCandidateSpec) -> str:
    genome = spec.genome or {}
    return str(genome.get("directive") or genome.get("origin") or spec.source_tag)


def report_lines(number: int, e: dict[str, Any]) -> list[str]:
    return [
        f"## {number}. {e['alpha_id']}",
        f"- account_alias: `{e['account_alias']}`",
        f"- checked_at_utc: `{e['checked_at_utc']}`",
        f"- expression: `{e['expression']}`",
        f"- settings: `{json.dumps(e['settings'], sort_keys=True)}`",
        f"- snapshot: `{json.dumps(e['snapshot'], sort_keys=True)}`",
        "",
    ]


class W05BaselineEngine:
    def __init__(
        self,
        runner: HeadlessGenomicRunner,
        *,
        wqb_root: Path | None = None,
        reports_dir: Path | None = None,
        mode: RunMode = "live",
        datafield_palette: dict[str, Any] | list[str] | None = None,
    ) -> None:
        module_guard.install_import_guard()
        self._runner = runner
        self._wqb_root = wqb_root
        self._reports_dir = reports_dir if reports_dir is not None else _REPO_ROOT / "reports"
        self._mode = mode
        self._palette = self._palette_fields(datafield_palette)
        self._genome_models = module_guard.load_pure_module("genome_models", wqb_root=wqb_root)
        self._bandit = module_guard.load_pure_module("bandit", wqb_root=wqb_root)
        self._directed = module_guard.load_pure_module("directed_mutation", wqb_root=wqb_root)
        # state
        self.bandit_means: dict[str, float] = {}
        self.bandit_counts: dict[str, int] = {}
        self.elites: list[WQCandidateSpec] = []
        self.dormant_families: dict[str, str] = {}  # family -> first mutation class at dormancy
        self._dormant_classes: dict[str, set[str]] = {}  # family -> every dormant class
        self.directed_queue: list[WQCandidateSpec] = []
        self._streak: dict[str, tuple[str, int]] = {}  # family -> (check, consecutive failures)

    @staticmethod
    def _palette_fields(palette: dict[str, Any] | list[str] | None) -> list[str]:
        if palette is None:
            return []
        raw = palette.get("fields", list(palette)) if isinstance(palette, dict) else palette
        return [f for f in raw if isinstance(f, str) and f.strip()]

    # ------------------------------------------------------------------ generation

    def _is_blocked(self, spec: WQCandidateSpec) -> bool:
        """A DORMANT family resumes only when the mutation class changes."""
        return _mutation_class(spec) in self._dormant_classes.get(spec.family, set())

    def generate_candidates(
        self,
        *,
        round_num: int,
        n_candidates: int = 12,
        account_type: str = "research_consultant",
        extra_seeds: list[WQCandidateSpec] | None = None,
    ) -> list[WQCandidateSpec]:
        slots = self._bandit.select_slots(
            self.bandit_means,
            n_slots=n_candidates,
            explore_slots=max(1, n_candidates // 4),
            rng=random.Random(round_num),
        )
        population = self._genome_models.generate_population(
            account_type=account_type,
            round_num=round_num,
            forced_delay=1,
            n=n_candidates,
            slot_settings=slots,
        )
        specs: list[WQCandidateSpec] = []
        for item in population:
            genome = dict(item["genome"]) if isinstance(item.get("genome"), dict) else None
            family = str((genome or {}).get("family", "unknown"))
            genome_meta = dict(genome or {})
            genome_meta["origin"] = item.get("origin")
            genome_meta["directive"] = item.get("directive")
            specs.append(
                WQCandidateSpec(
                    expression=str(item["code"]),
                    settings=dict(item.get("settings") or {}),
                    genome=genome_meta,
                    family=family,
                    source_tag="w05_ga",
                )
            )
        if len(specs) < n_candidates:
            specs.extend(self._palette_seeds(n_candidates - len(specs)))
        merged = [*(extra_seeds or []), *self.directed_queue, *specs]
        self.directed_queue = []
        return [s for s in merged if not self._is_blocked(s)]

    def _palette_seeds(self, count: int) -> list[WQCandidateSpec]:
        seeds: list[WQCandidateSpec] = []
        for field in self._palette[:count]:
            seeds.append(
                WQCandidateSpec(
                    expression=f"rank(ts_delta({field}, 5))",
                    settings={"region": "USA", "delay": 1},
                    genome=None,
                    family="palette",
                    source_tag="random_grammar",
                )
            )
        return seeds

    # ------------------------------------------------------------------ outcome analysis

    @staticmethod
    def _failed_checks(outcome: WQSimOutcome) -> list[str]:
        if outcome.tier1_state is WQLifecycleState.GENERATED:
            return ["SYNTAX"]
        if "error" in outcome.tier1_metrics:
            return []
        if outcome.tier1_state is WQLifecycleState.CHECKS_FAIL:
            names = [str(n) for n in outcome.tier1_metrics.get("failed_checks", [])]
            return names or ["TIER1_METRICS"]
        result = outcome.tier2_result
        if result is None:
            return []
        details = result.report_summary.get("check_details", [])
        names = [str(d["name"]).upper() for d in details if d.get("result") == "FAIL"]
        if not names and result.lifecycle_state is WQLifecycleState.CORR_BLOCKED:
            names = ["CORRELATION"]
        return names

    @staticmethod
    def _final_state(outcome: WQSimOutcome) -> WQLifecycleState:
        if outcome.tier2_result is not None:
            return outcome.tier2_result.lifecycle_state
        return outcome.tier1_state

    def _learnable(self, outcome: WQSimOutcome) -> bool:
        if outcome.cache_hit or "error" in outcome.tier1_metrics:
            return False
        return self._final_state(outcome) not in _UNLEARNABLE

    @staticmethod
    def _reward(state: WQLifecycleState) -> float:
        if state is WQLifecycleState.SUBMITTABLE:
            return 1.0
        if state is WQLifecycleState.METRIC_CHECKED:
            return 0.5
        return 0.0

    def _update_bandit(self, spec: WQCandidateSpec, state: WQLifecycleState) -> None:
        settings = spec.settings
        assignment = {
            "universe": str(settings.get("universe", "TOP3000")),
            "neutralization": str(settings.get("neutralization", "INDUSTRY")),
            "decay_bucket": self._bandit.decay_to_bucket(settings.get("decay", 0)),
        }
        reward = self._reward(state)
        for key in self._bandit.arm_keys_for_assignment(assignment):
            n = self.bandit_counts.get(key, 0) + 1
            mean = self.bandit_means.get(key, 0.0)
            self.bandit_means[key] = mean + (reward - mean) / n
            self.bandit_counts[key] = n

    def _track_failures(self, spec: WQCandidateSpec, failed: list[str]) -> None:
        family = spec.family
        if not failed:
            self._streak.pop(family, None)
            return
        check = f"{failed[0]}|{_mutation_class(spec)}"  # streak is per check and mutation class
        prev_check, count = self._streak.get(family, ("", 0))
        count = count + 1 if prev_check == check else 1
        self._streak[family] = (check, count)
        if count >= DORMANT_THRESHOLD and not self._is_blocked(spec):
            mutation = _mutation_class(spec)
            self._dormant_classes.setdefault(family, set()).add(mutation)
            self.dormant_families.setdefault(family, mutation)

    def _queue_turnover_mutation(self, spec: WQCandidateSpec) -> None:
        issue = "Turnover of 100.0% is above cutoff of 70%."
        route = self._directed.route([issue], spec.expression)
        done = str((spec.genome or {}).get("directive", ""))
        directive = "smoothing" if done == "decay" else "decay"
        settings = dict(spec.settings)
        if directive == "decay":
            expression = f"ts_decay_linear({spec.expression}, 10)"
            settings["decay"] = str(int(float(settings.get("decay", 0))) + 4)
        else:
            expression = f"ts_mean({spec.expression}, 5)"
        genome = dict(spec.genome or {})
        genome.update(
            {"origin": "directed_mutation", "directive": directive, "route": route["strategy"]}
        )
        self.directed_queue.append(
            WQCandidateSpec(
                expression=expression,
                settings=settings,
                genome=genome,
                family=spec.family,
                source_tag="w05_ga",
            )
        )

    # ------------------------------------------------------------------ reporting

    @staticmethod
    def _report_entry(outcome: WQSimOutcome) -> dict[str, Any]:
        result = outcome.tier2_result
        if result is None:
            raise ValueError("SUBMITTABLE outcome without a Tier-2 result")
        return {
            "expression": outcome.candidate.expression,
            "settings": outcome.candidate.settings,
            "account_alias": result.account_alias,
            "alpha_id": result.alpha_id,
            "checked_at_utc": result.checked_at_utc,
            "snapshot": result.check_snapshot.model_dump(mode="json"),
        }

    # ------------------------------------------------------------------ round

    def run_round(
        self,
        *,
        campaign_id: str,
        round_num: int,
        extra_seeds: list[WQCandidateSpec] | None = None,
    ) -> dict[str, Any]:
        candidates = self.generate_candidates(round_num=round_num, extra_seeds=extra_seeds)
        counts: dict[str, int] = {}
        submittable: list[dict[str, Any]] = []
        learned = 0
        slots = 0
        lost: list[dict[str, Any]] = []  # accepted by BRAIN, but without a complete result
        not_sent: dict[str, int] = {}  # by reason
        run_error: str | None = None

        def handle(outcome: WQSimOutcome) -> None:
            nonlocal slots, learned
            spec = outcome.candidate
            state = self._final_state(outcome)
            counts[state.value] = counts.get(state.value, 0) + 1
            slots += outcome.sim_slots_consumed
            if "error" in outcome.tier1_metrics and not outcome.sim_slots_consumed:
                reason = str(outcome.tier1_metrics["error"])
                not_sent[reason] = not_sent.get(reason, 0) + 1
            if "locations" in outcome.tier1_metrics:
                lost.append(
                    {
                        "expression": spec.expression,
                        "metrics": outcome.tier1_metrics.get("metrics", {}),
                        "locations": outcome.tier1_metrics["locations"],
                        "error": outcome.tier1_metrics["error"],
                    }
                )
            if outcome.cache_hit:
                return
            if "error" in outcome.tier1_metrics or (
                state in _UNLEARNABLE and state is not WQLifecycleState.GENERATED
            ):
                return  # ERROR / undetermined checks: neither learning nor streak input
            if state is WQLifecycleState.SUBMITTABLE:
                submittable.append(self._report_entry(outcome))
            failed = self._failed_checks(outcome)
            self._track_failures(spec, failed)
            if any("TURNOVER" in name for name in failed):
                self._queue_turnover_mutation(spec)
            if self._learnable(outcome):
                self._update_bandit(spec, state)
                learned += 1
                if state in (WQLifecycleState.METRIC_CHECKED, WQLifecycleState.SUBMITTABLE):
                    self.elites.append(spec)

        try:
            each_outcome(self._runner.iter_batch(candidates, campaign_id=campaign_id), handle)
        except (Exception, KeyboardInterrupt) as exc:
            if not slots:
                raise
            run_error = f"{type(exc).__name__}: {exc}"
        saved: dict[str, str | None] = {"report_path": None, "report_error": None}
        if submittable:
            path = report_path(self._reports_dir, "wq_submittable", campaign_id)
            saved = append_report(path, campaign_id, self._mode, submittable, report_lines)
        return {
            "campaign_id": campaign_id,
            "round_num": round_num,
            "candidates": len(candidates),
            "state_counts": counts,
            "sim_slots_consumed": slots,
            "lost": lost,
            "not_sent": not_sent,
            "bandit_updates": learned,
            "dormant_families": dict(self.dormant_families),
            "directed_queue": len(self.directed_queue),
            "submittable": submittable,
            "submittable_reports": [saved["report_path"]] if saved["report_path"] else [],
            "report_error": saved["report_error"],
            "run_error": run_error,
        }
