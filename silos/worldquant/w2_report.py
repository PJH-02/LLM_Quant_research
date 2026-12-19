"""T3_04: W2 comparison report (eligible/sim, families, CORR_BLOCKED ratio, realized reward)."""

from __future__ import annotations

import math
from pathlib import Path

from core.exceptions import PolicyViolationError
from silos.worldquant.w2_benchmark import EVIDENCE_LABEL, W2ArmMetrics

__all__ = ["render_w2_comparison_report"]

_DIAG_ARM = "RANDOM_GRAMMAR_DIAG"
_NA_REWARD = "N/A"
_NA_ROI = "N/A (실수령 전 ROI 주장 금지)"
_HEADER = (
    "| arm | sims | eligible | eligible/sim | distinct_families | CORR_BLOCKED 비율 | "
    "CLI calls | eligible/CLI call | 실수령 reward (USD) | ROI (USD/CLI call) |"
)
_RULE = "|---|---|---|---|---|---|---|---|---|---|"


def _bad(arm: str, what: str) -> PolicyViolationError:
    return PolicyViolationError(f"malformed metrics for {arm}: {what}")


def _validate(m: W2ArmMetrics) -> None:
    for name in ("sims_executed", "submittable_count", "distinct_families", "cli_calls_used"):
        v = getattr(m, name)
        if isinstance(v, bool) or not isinstance(v, int) or v < 0:
            raise _bad(m.arm_name, f"{name}={v!r}")
    for name in ("eligible_per_sim", "eligible_per_cli_call", "corr_blocked_ratio"):
        v = getattr(m, name)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0:
            raise _bad(m.arm_name, f"{name}={v!r}")
    if m.corr_blocked_ratio > 1:
        raise _bad(m.arm_name, f"corr_blocked_ratio={m.corr_blocked_ratio!r}")
    for name in ("realized_reward_usd", "roi_reported"):
        v = getattr(m, name)
        if v is not None and (
            isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
        ):
            raise _bad(m.arm_name, f"{name}={v!r}")
    reward = m.realized_reward_usd
    if m.roi_reported is not None and (reward is None or reward <= 0):
        raise PolicyViolationError(
            f"roi_reported for {m.arm_name} requires a realized positive reward (06 §8.5)"
        )


def _row(m: W2ArmMetrics) -> str:
    reward = _NA_REWARD if m.realized_reward_usd is None else f"{m.realized_reward_usd:.2f}"
    roi = _NA_ROI if m.roi_reported is None else f"{m.roi_reported:.4f}"
    return (
        f"| {m.arm_name} | {m.sims_executed} | {m.submittable_count} | {m.eligible_per_sim:.4f} | "
        f"{m.distinct_families} | {m.corr_blocked_ratio:.4f} | {m.cli_calls_used} | "
        f"{m.eligible_per_cli_call:.4f} | {reward} | {roi} |"
    )


def _clean_notes(notes: list[str]) -> list[str]:
    cleaned = [" ".join(n.split()) for n in notes if isinstance(n, str) and n.strip()]
    joined = "\n".join(cleaned)
    if not cleaned or "time_block_id" not in joined or "수동 제출" not in joined:
        raise PolicyViolationError(
            "confounding_notes must record time_block_id and the manual-submit before/after "
            "phase (06 §8.5)"
        )
    return cleaned


def render_w2_comparison_report(
    arms: list[W2ArmMetrics], *, confounding_notes: list[str], out_path: Path
) -> str:
    """Render and write the comparison report; nothing is written when a guard fails."""
    if not arms:
        raise PolicyViolationError("arms must be non-empty")
    names = [a.arm_name for a in arms]
    if len(set(names)) != len(names):
        raise PolicyViolationError(f"duplicate arm in report: {sorted(names)}")
    main = [a for a in arms if a.arm_name != _DIAG_ARM]
    diag = [a for a in arms if a.arm_name == _DIAG_ARM]
    if not main:
        raise PolicyViolationError(f"{_DIAG_ARM} cannot be reported as a standalone comparison")
    for arm in arms:
        _validate(arm)
    notes = _clean_notes(confounding_notes)

    lines = [
        "# WQ W2 순차 증분 비교 리포트",
        "",
        f"- evidence_label: `{EVIDENCE_LABEL}`",
        "- WQ 상업 평가 전용 결과이며 Own 증거가 아니다 (V06). 소규모 실험은 서술적이다.",
        "- 예상 보상은 ROI로 계산하지 않는다. 실수령 보상이 없으면 reward/ROI는 N/A이다 (06 §8.5).",
        "",
        "## Arm 비교 (Control vs Treatment 1 vs Treatment 2)",
        "",
        _HEADER,
        _RULE,
        *(_row(a) for a in main),
        "",
        "## Confounding 기록",
        "",
        *(f"- {n}" for n in notes),
    ]
    if diag:
        lines += [
            "",
            "## RANDOM_GRAMMAR_DIAG 진단 (단독 비교 대상 아님)",
            "",
            _HEADER,
            _RULE,
            *(_row(a) for a in diag),
        ]
    text = "\n".join(lines) + "\n"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(text, encoding="utf-8")
    return text
