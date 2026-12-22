"""Run the shipped Full EVRL prompt over replay-produced procedural records."""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Literal

import pytest

from core.budget import BudgetManager
from core.context_compiler import ContextCompiler
from core.contracts import canonical_json_hash
from core.prompt_compiler import UNTRUSTED_CLOSE, UNTRUSTED_OPEN, PromptCompiler
from core.schemas import HypothesisCard
from evaluation.synthetic import full_pipeline_replay as replay
from registry.ledger import AppendOnlyLedger
from research.cycle.autopsy import AutopsyAndLessonExtractor
from research.diagnosis.retrospective import (
    ProceduralRetrospectiveEngine,
    RetrospectiveGenerationError,
    _scan,
)
from tests.unit.test_procedural_retrospective import (
    ROOT,
    ROUTING,
    FakeRunner,
    Harness,
    TrackingGateway,
    make_ledger,
    proposal_reply,
)


def _replay_defects(ledger: AppendOnlyLedger) -> tuple[str, ...]:
    mandate = replay._load_policy().mandate.model_copy(update={"campaign_id": "c1"})
    writer = replay._RunWriter(ledger, mandate, "cy1")
    expected = []
    for card_id in ("card_a", "card_b", "card_c"):
        card = HypothesisCard.model_construct(
            card_id=card_id, root_id=card_id, version=1, campaign_id="c1", cycle_id="cy1"
        )
        verdicts = replay._invalid(writer, card, "invalid input shape", "IMPL_DEFECT")
        replay._record_assessment(
            writer,
            replay._Assessed(card, "s1", verdicts, None, None),
            {"code_hash": "d1", "window": replay._window(0, 1)},
            "c1",
        )
        expected.append(
            "lesson_"
            + canonical_json_hash(
                {
                    "campaign_id": "c1",
                    "version": f"{card_id}:v1",
                    "verdict": verdicts[0].verdict_id,
                }
            )
        )
    return tuple(expected)


def _layer(prompt: str, number: int) -> str:
    heading = re.search(rf"(?m)^=== LAYER {number}: .* ===\n", prompt)
    assert heading is not None
    return prompt[heading.end() :].split(f"\n\n=== LAYER {number + 1}:", 1)[0].rstrip("\n")


def _verify_shipped_layers(prompt: str) -> None:
    context = (
        _layer(prompt, 5).split(UNTRUSTED_OPEN + "\n", 1)[1].split("\n" + UNTRUSTED_CLOSE, 1)[0]
    )
    _scan(context, "context raw")
    items = json.loads(context)
    _scan(items, "context parsed")
    assert len(items) == 3

    digest, contract = _layer(prompt, 1).split(
        "\n\n[JOB CONTRACT | controller-assigned, read-only]\n"
    )
    _scan(json.loads(contract), "job contract")
    template = (ROOT / "skills/global_policy_digest.md").read_text(encoding="utf-8").rstrip("\n")
    values = {
        "mandate_summary": "Procedural retrospective: improve research process only",
        "policy_version": "V4.3.1-E1",
    }
    _scan(values, "policy inputs")
    assert digest == re.sub(r"\{\{\s*(\w+)\s*\}\}", lambda m: json.dumps(values[m[1]]), template)

    layer3 = _layer(prompt, 3)
    task_inputs = {}
    for field in ("campaign_ref", "process_record_refs"):
        line = next(line for line in layer3.splitlines() if line.startswith(f"- {field} "))
        task_inputs[field] = json.loads(line.split(": ", 1)[1])
    _scan(task_inputs, "skill inputs")
    assert task_inputs["campaign_ref"] == "c1"
    assert len(task_inputs["process_record_refs"]) == 3
    template = (
        (ROOT / "skills/common/procedural_retrospective.md")
        .read_text(encoding="utf-8")
        .rstrip("\n")
    )
    assert layer3 == re.sub(
        r"\{\{\s*(\w+)\s*\}\}",
        lambda m: json.dumps(task_inputs[m[1]]),
        template,
    )


@pytest.mark.parametrize("mode", ["FULL", "LITE"])
def test_shipped_procedural_retrospective(tmp_path: Path, mode: Literal["FULL", "LITE"]) -> None:
    ledger = make_ledger(tmp_path)
    lesson_ids = _replay_defects(ledger)
    budget_path = tmp_path / "budget.sqlite"
    budget = BudgetManager(budget_path, ROOT / "policies/budget_defaults.yaml", ledger)
    runner = FakeRunner(proposal_reply(list(lesson_ids)))
    gateway = TrackingGateway(ROUTING, runner, budget, ledger, transcript_dir=tmp_path / "tx")
    compiler = PromptCompiler(
        ROOT / "skills", ROOT / "policies/skill_manifest.yaml", evrl_mode=mode
    )
    engine = ProceduralRetrospectiveEngine(compiler, ContextCompiler(), gateway, ledger)
    assert engine.sync_procedural_lessons("c1") == lesson_ids
    assert engine.sync_procedural_lessons("c1") == ()
    assert engine.should_trigger("c1")
    if mode == "FULL":
        engine.generate_skill_proposal("c1")
        assert gateway.executions == 1
        (prompt,) = runner.prompts
        _verify_shipped_layers(prompt)
        assert (
            len(ledger.query_events(table="skill_proposals", filters={"status": "PROPOSED"})) == 1
        )
    else:
        with pytest.raises(RetrospectiveGenerationError, match="Full EVRL PromptCompiler"):
            engine.generate_skill_proposal("c1")
        assert runner.prompts == []
        assert gateway.executions == 0
        assert ledger.query_events(table="skill_proposals") == []
    with closing(sqlite3.connect(budget_path)) as db:
        rows = db.execute(
            "SELECT reservation_id, event_type, status FROM budget_reservations ORDER BY seq_id"
        ).fetchall()
    if mode == "FULL":
        reserved, settled = rows
        assert reserved[0] == settled[0]
        assert reserved[1:] == ("RESERVE", "RESERVED")
        assert settled[2] == "SETTLED"
    else:
        assert rows == []


def test_sync_reuses_a_lesson_from_the_controller_autopsy(tmp_path: Path) -> None:
    h = Harness(tmp_path, defects=0)
    first, *remaining = _replay_defects(h.ledger)
    writer = replay._RunWriter(
        h.ledger, replay._load_policy().mandate.model_copy(update={"campaign_id": "c1"}), "cy1"
    )
    card = HypothesisCard.model_construct(
        card_id="card_a",
        root_id="card_a",
        version=1,
        campaign_id="c1",
        cycle_id="cy1",
        competing_explanations=[],
    )
    (verdict,) = replay._invalid(writer, card, "invalid input shape", "IMPL_DEFECT")
    autopsy = AutopsyAndLessonExtractor(
        h.engine._prompts, ContextCompiler(), h.gateway, ROOT / "skills"
    )
    lesson = autopsy.run_autopsy(
        card=card, verdict=verdict, trade_summary={}, bt_summary={}, campaign_id="c1"
    )
    h.ledger.insert_record(
        "lessons",
        {
            "lesson_id": lesson.lesson_id,
            "learning_kind": lesson.learning_kind,
            "lesson_type": lesson.type,
            "hypothesis_version": lesson.hypothesis_version,
            "scope_json": lesson.scope,
            "source_runs_json": lesson.source_runs,
            "failed_prediction": lesson.failed_prediction,
            "failure_tags_json": lesson.failure_tags,
            "claim_type": lesson.claim_type,
            "status": lesson.status,
            "payload_json": lesson.model_dump(mode="json"),
        },
        idempotency_key=lesson.lesson_id,
    )
    assert lesson.lesson_id == first
    assert h.engine.sync_procedural_lessons("c1") == tuple(remaining)
    assert h.engine.should_trigger("c1")
    assert h.gateway.executions == 0
