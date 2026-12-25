"""T3_04: W2 comparison report (eligible/sim, families, CORR_BLOCKED ratio, realized reward)."""

from __future__ import annotations

from pathlib import Path

from core.exceptions import PolicyViolationError
from silos.worldquant.w2_benchmark import (
    EVIDENCE_LABEL,
    W2ArmMetrics,
    parse_confounding_notes,
    validate_arm_metrics,
    validate_report_evidence,
)

__all__ = ["render_w2_comparison_report"]

_DIAG_ARM = "RANDOM_GRAMMAR_DIAG"
_NA_REWARD = "N/A"
_NA_ROI = "N/A (실수령 전 ROI 주장 금지)"
_NA_ROI_NO_CALLS = "N/A (CLI call 0, 산출 불가)"
_HEADER = (
    "| arm | sims | eligible | eligible/sim | distinct_families | CORR_BLOCKED 비율 | "
    "CLI calls | eligible/CLI call | 실수령 reward (USD) | ROI (USD/CLI call) |"
)
_RULE = "|---|---|---|---|---|---|---|---|---|---|"


def _row(m: W2ArmMetrics) -> str:
    reward = m.realized_reward_usd
    received = reward is not None and reward > 0
    reward_cell = f"{reward:.2f}" if received and reward is not None else _NA_REWARD
    if m.roi_reported is not None:
        roi = f"{m.roi_reported:.4f}"
    elif received:
        roi = _NA_ROI_NO_CALLS
    else:
        roi = _NA_ROI
    return (
        f"| {m.arm_name} | {m.sims_executed} | {m.submittable_count} | {m.eligible_per_sim:.4f} | "
        f"{m.distinct_families} | {m.corr_blocked_ratio:.4f} | {m.cli_calls_used} | "
        f"{m.eligible_per_cli_call:.4f} | {reward_cell} | {roi} |"
    )


def _excluded_line(m: W2ArmMetrics) -> str:
    parts = [f"{reason}={count}" for reason, count in sorted(m.excluded_snapshots.items()) if count]
    return f"- {m.arm_name}: {', '.join(parts) if parts else 'none'}"


def render_w2_comparison_report(
    arms: list[W2ArmMetrics], *, confounding_notes: list[str], out_path: Path
) -> str:
    """Render scored arm metrics and write the comparison after validating its evidence."""
    if not arms:
        raise PolicyViolationError("arms must be non-empty")
    for arm in arms:
        validate_arm_metrics(arm)  # exact arm names first: no whitespace-altered diagnostic arm
    names = [a.arm_name for a in arms]
    if len(set(names)) != len(names):
        raise PolicyViolationError(f"duplicate arm in report: {sorted(names)}")
    main = [a for a in arms if a.arm_name != _DIAG_ARM]
    diag = [a for a in arms if a.arm_name == _DIAG_ARM]
    if not main:
        raise PolicyViolationError(f"{_DIAG_ARM} cannot be reported as a standalone comparison")
    records = parse_confounding_notes(confounding_notes, names)
    validate_report_evidence(arms, records)
    notes = [" ".join(n.split()) for n in confounding_notes if n.strip()]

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
        *(
            f"- {arm}: time_block_id={block}, manual_submit_phase={phase}"
            for arm, (block, phase) in sorted(records.items())
        ),
        *(f"- {n}" for n in notes),
        "",
        "## 제외 스냅샷 사유별 집계",
        "",
        *(_excluded_line(a) for a in arms),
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
