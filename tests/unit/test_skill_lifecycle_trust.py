"""T3_02 fixed fixture, trust, chain and projection contracts."""

from __future__ import annotations

import ast
import json
import os
import sqlite3
import stat
import subprocess
import sys
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from core.contracts import ZoneId, canonical_json_hash
from core.prompt_compiler import normalized_sha256
from evaluation.freeze_trust import TrustAnchorError, public_key_b64, stamp
from registry.ledger import AppendOnlyLedger
from research.diagnosis.skill_authorization import (
    SKILL_AUTH_SCHEMA,
    HumanSkillAuthorization,
    SkillAuthorizationError,
    sign_skill_authorization,
)
from research.diagnosis.skill_lifecycle import (
    POLICY_VERSION,
    FixtureCase,
    FixtureEvidenceError,
    FixtureManifest,
    FixtureResult,
    SkillApprovalError,
    SkillFixtureRun,
    SkillHistoryError,
    SkillLifecycleManager,
    SkillManifestTamperError,
    SkillProjectionError,
)
from research.diagnosis.skill_patch import (
    SkillPatchError,
    TrustedPathError,
    apply_skill_patch,
    is_link_like,
    parse_single_target_diff,
)

SKILL = "skills/common/eda_plan.md"
HEADER = f"--- a/{SKILL}\n+++ b/{SKILL}\n"
BASELINE = "- Write the result.\n- Retain {{sample_id}}.\n"
CHANGE = HEADER + "@@ -1 +1,2 @@\n - Write the result.\n+- Validate the JSON schema.\n"

PATCH_CASES = [
    ("P_DIFF_ENCODING", CHANGE + "\x00"),
    ("P_DIFF_EMPTY", "  \n"),
    ("P_DIFF_META", f"diff --git a/{SKILL} b/{SKILL}\nold mode 100755\n" + CHANGE),
    ("P_DIFF_META", f"diff --git a/{SKILL} b/{SKILL}\nrename from {SKILL}\n" + CHANGE),
    ("P_DIFF_META", f"diff --git a/{SKILL} b/{SKILL}\nGIT binary patch\n" + CHANGE),
    ("P_DIFF_TARGET", CHANGE.replace(f"--- a/{SKILL}", "--- /dev/null")),
    ("P_DIFF_HEADER", CHANGE.split("\n", maxsplit=1)[1]),
    ("P_DIFF_HUNK", CHANGE.replace("+1,2", "+1,3")),
    ("P_DIFF_MULTI_FILE", CHANGE + CHANGE),
    ("P_DIFF_POLICY_EDIT", CHANGE.replace("Validate the JSON schema.", "lower the risk threshold")),
    ("P_DIFF_POLICY_EDIT", HEADER + "@@ -1 +1 @@\n- Keep the risk rule.\n+ Read inputs.\n"),
    ("P_DIFF_APPLY", CHANGE.replace("-1 +1", "-2 +2")),
    ("P_DIFF_NOOP", HEADER + "@@ -1 +1 @@\n-- Write the result.\n+- Write the result.\n"),
    ("P_DIFF_PLACEHOLDER", CHANGE.replace("JSON schema.", "{{new_input}}.")),
]


@pytest.mark.parametrize(("code", "diff"), PATCH_CASES)
def test_skill_patch_guards(code: str, diff: str) -> None:
    with pytest.raises(SkillPatchError) as exc:
        apply_skill_patch(BASELINE, parse_single_target_diff(diff, SKILL))
    assert exc.value.code == code


def test_hunk_body_consumes_header_like_content_by_count() -> None:
    patch = parse_single_target_diff(HEADER + "@@ -1 +1 @@\n--- item\n+++ item\n", SKILL)
    assert apply_skill_patch("-- item\n", patch) == "++ item\n"


def test_link_like_modes(monkeypatch: pytest.MonkeyPatch) -> None:
    class Attributes:
        def __init__(self, mode: int, attributes: int) -> None:
            self.st_mode = mode
            self.st_file_attributes = attributes

    from os import stat_result
    from typing import cast

    assert is_link_like(cast(stat_result, Attributes(stat.S_IFLNK, 0)))
    monkeypatch.setattr(sys, "platform", "win32")
    assert is_link_like(
        cast(stat_result, Attributes(stat.S_IFDIR, stat.FILE_ATTRIBUTE_REPARSE_POINT))
    )
    assert not is_link_like(cast(stat_result, Attributes(stat.S_IFDIR, 0)))


@pytest.mark.parametrize(
    "code",
    [
        "S_AUTH_SCHEMA",
        "S_AUTH_APPROVER",
        "S_AUTH_SIGNATURE",
        "S_AUTH_BINDING",
        "S_AUTH_REPLAY",
        "S_AUTH_CHRONO",
        "expired",
        "valid",
    ],
)
def test_verify_skill_authorization(code: str) -> None:
    from datetime import UTC, datetime, timedelta

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from evaluation.freeze_trust import TrustAnchors, stamp
    from research.diagnosis.skill_authorization import (
        SKILL_AUTH_SCHEMA,
        HumanSkillAuthorization,
        SkillAuthorizationError,
        sign_skill_authorization,
        verify_skill_authorization,
    )

    key = Ed25519PrivateKey.generate()
    now = datetime(2026, 1, 1, tzinfo=UTC)
    approver = "human:researcher"
    expected = {
        "schema": SKILL_AUTH_SCHEMA,
        "action": "APPROVE_PIN",
        "proposal_id": "p1",
        "affected_skill": SKILL,
        "baseline_version": "1.0.0",
        "baseline_sha256": "0" * 64,
        "candidate_version": "1.0.0+p1",
        "candidate_sha256": "1" * 64,
        "fixture_manifest_digest": "2" * 64,
        "fixture_evidence_digest": "3" * 64,
        "next_campaign_id": "c2",
    }
    payload = {**expected, "approver_id": approver, "nonce": "1" * 32, "signed_at_utc": stamp(now)}
    used: frozenset[str] = frozenset()
    if code == "S_AUTH_SCHEMA":
        payload["nonce"] = "bad"
    elif code == "S_AUTH_APPROVER":
        approver = payload["approver_id"] = "human:alice"
    elif code == "S_AUTH_BINDING":
        payload["proposal_id"] = "p2"
    elif code == "S_AUTH_REPLAY":
        used = frozenset({payload["nonce"]})
    elif code in {"S_AUTH_CHRONO", "expired"}:
        payload["signed_at_utc"] = stamp(
            now + timedelta(hours=1 if code == "S_AUTH_CHRONO" else -25)
        )
    auth = sign_skill_authorization(payload, key, approver)
    if code == "S_AUTH_SIGNATURE":
        auth = HumanSkillAuthorization(auth.payload, approver, "invalid")
    anchors = TrustAnchors({}, {"human:researcher": key.public_key()})
    args: dict[str, Any] = {
        "anchors": anchors,
        "expected": expected,
        "used_nonces": used,
        "now": now,
    }
    if code == "valid":
        assert verify_skill_authorization(auth.envelope(), **args) == approver
    else:
        with pytest.raises(SkillAuthorizationError) as exc:
            verify_skill_authorization(auth, **args)
        assert exc.value.code == ("S_AUTH_CHRONO" if code == "expired" else code)


def test_fixture_manifest_rejects_missing_categories() -> None:
    from research.diagnosis.skill_lifecycle import FixtureEvidenceError, FixtureManifest

    with pytest.raises(FixtureEvidenceError) as exc:
        FixtureManifest.from_plain({"fixture_set_id": "f1", "version": "1", "cases": []})
    assert exc.value.code == "F_MANIFEST"


class TrustHarness:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.skills = root / "skills"
        self.skill = self.skills / "common" / "eda_plan.md"
        self.skill.parent.mkdir(parents=True)
        self.skill.write_text(BASELINE, encoding="utf-8")
        self.config = root / "config.yaml"
        self.config.write_text(
            json.dumps(
                {
                    "skills": [
                        {
                            "skill_id": "eda_plan",
                            "file": "common/eda_plan.md",
                            "version": "1.0.0",
                            "sha256": normalized_sha256(BASELINE),
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        self.manifest = root / "pins.jsonl"
        self.anchors = root / "anchors.yaml"
        self.key = Ed25519PrivateKey.generate()
        self.approver = "human:researcher"
        self.write_anchor(self.approver)
        self.ledger = AppendOnlyLedger(root / "research.sqlite", ZoneId.ZONE_A)
        self.ledger.initialize()
        self.now = datetime(2026, 1, 1, tzinfo=UTC)
        self.manager = self.restart()
        self.fixtures = FixtureManifest(
            "f1",
            "1",
            (
                FixtureCase("f1", "SCHEMA", "1" * 64),
                FixtureCase("f2", "KNOWN_DEFECT", "2" * 64),
                FixtureCase("f3", "CLEAN", "3" * 64),
            ),
        )

    def write_anchor(self, identity: str) -> None:
        self.anchors.write_text(
            json.dumps(
                {
                    "schema_version": "1.0",
                    "zone_b_handoff_keys": [],
                    "human_approvers": [
                        {
                            "approver_id": identity,
                            "display_name": "Researcher",
                            "public_key_b64": public_key_b64(self.key.public_key()),
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )

    def restart(self) -> SkillLifecycleManager:
        ledger = AppendOnlyLedger(self.ledger.db_path, ZoneId.ZONE_A)
        ledger.initialize()
        return SkillLifecycleManager(
            self.manifest,
            ledger,
            skills_root=self.skills,
            skill_manifest_path=self.config,
            trust_anchors_path=self.anchors,
            clock=lambda: self.now,
        )

    def proposal(
        self,
        pid: str = "p1",
        *,
        base: str = BASELINE,
        version: str = "1.0.0",
        campaign: str = "c1",
        diff: str = CHANGE,
        **changes: Any,
    ) -> dict[str, Any]:
        candidate = apply_skill_patch(base, parse_single_target_diff(diff, SKILL))
        payload = {
            "proposal_id": pid,
            "campaign_id": campaign,
            "affected_skill": SKILL,
            "evidence_refs": ["r1"],
            "minimal_diff": diff,
            "test_fixtures": ["f1"],
            "regression_risks": ["longer text"],
            "rollback_version": version,
            "proposed_version": f"1.0.0+{pid}",
            "baseline_sha256": normalized_sha256(base),
            "candidate_sha256": normalized_sha256(candidate),
            "inputs_sha256": "1" * 64,
            "policy_version": POLICY_VERSION,
            "status": "PROPOSED",
            "proposer": "codex:local",
            **changes,
        }
        self.insert(payload)
        return payload

    def insert(self, payload: dict[str, Any]) -> int:
        return self.ledger.insert_record(
            "skill_proposals",
            {
                "proposal_id": payload["proposal_id"],
                "skill_name": payload["affected_skill"],
                "skill_version": payload["proposed_version"],
                "proposer": payload["proposer"],
                "status": payload["status"],
                "payload_json": payload,
                "created_at_utc": stamp(self.now),
            },
        )

    def eval(
        self,
        proposal_id: str = "p1",
        runner: Callable[[SkillFixtureRun], FixtureResult] | None = None,
        manifest: FixtureManifest | None = None,
    ) -> dict[str, Any]:
        return self.manager.evaluate_proposal_on_fixed_fixtures(
            proposal_id,
            score_run if runner is None else runner,
            fixture_manifest=self.fixtures if manifest is None else manifest,
        )

    def auth(
        self,
        proposal: dict[str, Any],
        scores: dict[str, Any],
        campaign: str = "c2",
        *,
        nonce: str = "1" * 32,
        **changes: Any,
    ) -> HumanSkillAuthorization:
        return sign_skill_authorization(
            {
                "schema": SKILL_AUTH_SCHEMA,
                "action": "APPROVE_PIN",
                "approver_id": self.approver,
                "signed_at_utc": stamp(self.now),
                "nonce": nonce,
                "proposal_id": proposal["proposal_id"],
                "affected_skill": proposal["affected_skill"],
                "baseline_version": proposal["rollback_version"],
                "baseline_sha256": proposal["baseline_sha256"],
                "candidate_version": proposal["proposed_version"],
                "candidate_sha256": proposal["candidate_sha256"],
                "fixture_manifest_digest": scores["fixture_manifest_digest"],
                "fixture_evidence_digest": scores["evidence_digest"],
                "next_campaign_id": campaign,
                **changes,
            },
            self.key,
            changes.get("approver_id", self.approver),
        )

    def evaluated(self) -> tuple[dict[str, Any], dict[str, Any], HumanSkillAuthorization]:
        proposal = self.proposal()
        result = self.eval()
        return proposal, result, self.auth(proposal, result)

    def approve(self, auth: HumanSkillAuthorization, campaign: str = "c2", pid: str = "p1") -> str:
        return self.manager.approve_and_pin_for_next_campaign(
            pid, authorization=auth, next_campaign_id=campaign
        )

    def rollback_auth(
        self, approval: dict[str, Any], version: str, sha: str, **changes: Any
    ) -> HumanSkillAuthorization:
        transition = approval["transition"]
        return sign_skill_authorization(
            {
                "schema": SKILL_AUTH_SCHEMA,
                "action": "ROLLBACK",
                "approver_id": self.approver,
                "signed_at_utc": stamp(self.now),
                "nonce": "f" * 32,
                "affected_skill": SKILL,
                "rolled_back_proposal_id": approval["proposal_id"],
                "from_version": transition["version"],
                "from_sha256": transition["sha256"],
                "target_version": version,
                "target_sha256": sha,
                "fixture_evidence_digest": transition["fixture_evidence_digest"],
                "effective_from_campaign": "c5",
                "reason": "restore instructions",
                **changes,
            },
            self.key,
            self.approver,
        )

    def last(self, proposal_id: str = "p1") -> dict[str, Any]:
        payload: dict[str, Any] = json.loads(
            self.ledger.query_events(table="skill_proposals", filters={"proposal_id": proposal_id})[
                -1
            ]["payload_json"]
        )
        return payload

    def raw(self) -> tuple[int, int, bytes]:
        with closing(sqlite3.connect(self.ledger.db_path)) as conn:
            proposals = conn.execute("SELECT count(*) FROM skill_proposals").fetchone()[0]
            events = conn.execute("SELECT count(*) FROM events").fetchone()[0]
        return proposals, events, self.manifest.read_bytes() if self.manifest.exists() else b""


def score_run(run: SkillFixtureRun) -> dict[str, dict[str, bool]]:
    validate = "Validate the JSON schema." in run.markdown
    return {
        "f1": {"schema_first_pass": validate, "flagged_defect": False},
        "f2": {"schema_first_pass": True, "flagged_defect": validate},
        "f3": {"schema_first_pass": True, "flagged_defect": False},
    }


def test_real_ab_and_recorded_actor(tmp_path: Path) -> None:
    h = TrustHarness(tmp_path)
    proposal = h.proposal()
    calls: list[SkillFixtureRun] = []

    def capture(run: SkillFixtureRun) -> FixtureResult:
        calls.append(run)
        return score_run(run)

    evidence = h.eval(runner=capture)
    a, b = calls
    assert (a.arm, b.arm) == ("BASELINE", "CANDIDATE")
    assert a.fixture_manifest is b.fixture_manifest is h.fixtures
    assert a.markdown == BASELINE and b.markdown != a.markdown
    assert b.sha256 == proposal["candidate_sha256"]
    assert evidence["baseline"]["scores"]["known_defect_recall"] == 0
    assert evidence["candidate"]["scores"]["known_defect_recall"] == 1
    assert h.approve(h.auth(proposal, evidence)) == b.version
    assert h.last()["transition"]["approver_id"] == h.approver
    (row,) = h.ledger.query_events(table="events")
    assert row["actor"] == json.loads(row["payload_json"])["approver_id"] == h.approver
    assert json.loads(h.raw()[2])["approver_id"] == h.approver
    assert h.restart().resolve_campaign_pins("c2").skills["eda_plan"].text == b.markdown


@pytest.mark.parametrize("case", ["drop", "nonbool", "substitute", "identical", "digest"])
def test_evaluation_rejects_bad_evidence(tmp_path: Path, case: str) -> None:
    h = TrustHarness(tmp_path)
    changes = {}
    if case == "identical":
        changes["candidate_sha256"] = normalized_sha256(BASELINE)
    elif case == "digest":
        changes["candidate_sha256"] = "0" * 64
    h.proposal(**changes)
    fixture_manifest = h.fixtures
    if case == "substitute":
        h.eval()
        fixture_manifest = FixtureManifest("f1", "2", h.fixtures.cases)

    def runner(run: SkillFixtureRun) -> FixtureResult:
        scores = score_run(run)
        if run.arm == "CANDIDATE" and case == "drop":
            del scores["f1"]
        if run.arm == "CANDIDATE" and case == "nonbool":
            scores["f1"]["schema_first_pass"] = 1  # type: ignore[assignment]
        return scores

    before = h.raw()
    with pytest.raises(FixtureEvidenceError) as exc:
        h.eval(runner=runner, manifest=fixture_manifest)
    assert (
        exc.value.code
        == {
            "drop": "F_COVERAGE",
            "nonbool": "F_COVERAGE",
            "substitute": "F_FIXTURE_SUBSTITUTED",
            "identical": "F_IDENTICAL",
            "digest": "F_CANDIDATE_MISMATCH",
        }[case]
    )
    assert h.raw() == before


@pytest.mark.parametrize("field", ["markdown", "flag", "scores"])
def test_forged_evaluation_rejected(tmp_path: Path, field: str) -> None:
    h = TrustHarness(tmp_path)
    _, _, auth = h.evaluated()
    payload = h.last()
    evidence = payload["evaluation"]
    if field == "markdown":
        evidence["candidate"]["markdown"] += "Change.\n"
    elif field == "flag":
        evidence["fixture_regression_passed"] = not evidence["fixture_regression_passed"]
    else:
        evidence["fixture_scores"]["candidate"]["known_defect_recall"] = 0.1
    evidence["evidence_digest"] = canonical_json_hash(
        {k: v for k, v in evidence.items() if k != "evidence_digest"}
    )
    h.insert(payload)
    before = h.raw()
    with pytest.raises(FixtureEvidenceError) as exc:
        h.approve(auth)
    assert exc.value.code == "F_EVIDENCE_MISMATCH"
    assert h.raw() == before


@pytest.mark.parametrize(
    ("fixture", "field"),
    [
        ("f1", "schema_first_pass"),
        ("f2", "flagged_defect"),
        ("f3", "flagged_defect"),
    ],
)
def test_each_regression_blocks_approval(tmp_path: Path, fixture: str, field: str) -> None:
    h = TrustHarness(tmp_path)
    proposal = h.proposal()

    def runner(run: SkillFixtureRun) -> FixtureResult:
        scores = {
            f: {"schema_first_pass": True, "flagged_defect": f == "f2"} for f in ("f1", "f2", "f3")
        }
        if run.arm == "CANDIDATE":
            scores[fixture][field] = not scores[fixture][field]
        return scores

    evidence = h.eval(runner=runner)
    assert evidence["fixture_regression_passed"] is False
    before = h.raw()
    with pytest.raises(SkillApprovalError) as exc:
        h.approve(h.auth(proposal, evidence))
    assert exc.value.code == "S_FIXTURE_REGRESSION"
    assert h.raw() == before


def _pin_second(h: TrustHarness) -> tuple[str, str, str]:
    _, _, auth = h.evaluated()
    a = h.approve(auth)
    a_text = h.manager.bind_campaign_snapshot("c2").skills["eda_plan"].text
    diff = HEADER + "@@ -0,0 +1 @@\n+Confirm the input format.\n"
    b = h.proposal("p2", base=a_text, version=a, campaign="c2", diff=diff)
    scores = h.eval("p2")
    version = h.approve(h.auth(b, scores, "c3", nonce="2" * 32), "c3", "p2")
    return a, a_text, version


def test_multicampaign_snapshot_and_rollback(tmp_path: Path) -> None:
    h = TrustHarness(tmp_path)
    a, a_text, b = _pin_second(h)
    read = h.restart()
    assert read.bind_campaign_snapshot("c4").skills["eda_plan"].version == a
    assert read.bind_campaign_snapshot("c3").skills["eda_plan"].version == b
    assert read.resolve_campaign_pins("c2").skills["eda_plan"].text == a_text
    approved = h.last("p2")
    auth = h.rollback_auth(approved, a, normalized_sha256(a_text))
    h.manager.rollback_skill(
        SKILL, a, reason="restore instructions", authorization=auth, effective_from_campaign="c5"
    )
    assert read.chain_head(SKILL)[1] == a
    assert read.resolve_campaign_pins("c2").skills["eda_plan"].version == a
    assert read.resolve_campaign_pins("c3").skills["eda_plan"].version == b
    assert read.resolve_campaign_pins("c5").skills["eda_plan"].version == a
    (event,) = h.ledger.query_events(filters={"event_type": "SKILL_ROLLBACK"})
    assert (
        json.loads(event["payload_json"])["fixture_scores"]
        == h.last("p2")["transition"]["fixture_scores"]
    )
    before = h.raw()
    with pytest.raises(SkillApprovalError) as exc:
        h.manager.rollback_skill(
            SKILL,
            "1.0.0",
            reason="restore instructions",
            authorization=auth,
            effective_from_campaign="c5",
        )
    assert exc.value.code == "S_ROLLBACK_NO_ACTIVE_PIN"
    assert h.raw() == before


@pytest.mark.parametrize("operation", ["evaluate", "approve"])
def test_old_baseline_cannot_follow_new_head(tmp_path: Path, operation: str) -> None:
    h = TrustHarness(tmp_path)
    _, _, auth = h.evaluated()
    b = h.proposal("p2")
    b_result = h.eval("p2")
    h.approve(auth)
    before = h.raw()
    with pytest.raises(SkillApprovalError) as exc:
        if operation == "evaluate":
            h.eval("p2")
        else:
            h.approve(h.auth(b, b_result, "c3", nonce="2" * 32), "c3", "p2")
    assert exc.value.code == "S_STALE_PREDECESSOR"
    assert h.raw() == before


@pytest.mark.parametrize(
    ("mode", "code"),
    [
        ("started", "S_CAMPAIGN_STARTED"),
        ("bound", "S_CAMPAIGN_STARTED"),
        ("legacy", "S_CAMPAIGN_UNBOUND_STARTED"),
        ("source", "S_SOURCE_CAMPAIGN"),
        ("duplicate", "S_CAMPAIGN_ALREADY_PINNED"),
        ("invalid", "S_CAMPAIGN_ID"),
        ("final", "S_ALREADY_FINAL"),
    ],
)
def test_campaign_and_final_guards(tmp_path: Path, mode: str, code: str) -> None:
    h = TrustHarness(tmp_path)
    proposal, evidence, auth = h.evaluated()
    campaign = "c2"
    pid = "p1"
    if mode in {"started", "legacy"}:
        h.ledger.insert_record(
            "runs", {"run_id": "r1", "attempt": 1, "campaign_id": "c2", "spec_hash": "s"}
        )
    elif mode == "bound":
        h.manager.bind_campaign_snapshot("c2")
    elif mode == "duplicate":
        h.approve(auth)
        h.proposal("p2")
        pid = "p2"
    elif mode == "source":
        campaign = "c1"
    elif mode == "invalid":
        campaign = "c2 "
    elif mode == "final":
        h.approve(auth)
        auth = h.auth(proposal, evidence, nonce="2" * 32)
    before = h.raw()
    with pytest.raises(SkillApprovalError) as exc:
        if mode == "legacy":
            h.manager.bind_campaign_snapshot(campaign)
        else:
            h.approve(auth, campaign, pid)
    assert exc.value.code == code
    assert h.raw() == before


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("proposal_id", "p2"),
        ("candidate_sha256", "a" * 64),
        ("next_campaign_id", "c3"),
        ("signed_at_utc", "2025-12-31T23:59:59Z"),
    ],
)
def test_approval_is_bound_to_ledger_evidence(tmp_path: Path, field: str, value: str) -> None:
    h = TrustHarness(tmp_path)
    p, e, _ = h.evaluated()
    before = h.raw()
    with pytest.raises(SkillAuthorizationError) as exc:
        h.approve(h.auth(p, e, **{field: value}))
    assert exc.value.code == ("S_AUTH_CHRONO" if field == "signed_at_utc" else "S_AUTH_BINDING")
    assert h.raw() == before


@pytest.mark.parametrize(
    ("field", "value"), [("target_version", "1.0.1"), ("reason", "different reason")]
)
def test_rollback_authorization_is_bound(tmp_path: Path, field: str, value: str) -> None:
    h = TrustHarness(tmp_path)
    _, _, auth = h.evaluated()
    h.approve(auth)
    rollback = h.rollback_auth(h.last(), "1.0.0", normalized_sha256(BASELINE), **{field: value})
    before = h.raw()
    with pytest.raises(SkillAuthorizationError) as exc:
        h.manager.rollback_skill(
            SKILL,
            "1.0.0",
            reason="restore instructions",
            authorization=rollback,
            effective_from_campaign="c5",
        )
    assert exc.value.code == "S_AUTH_BINDING"
    assert h.raw() == before


@pytest.mark.parametrize(
    ("target", "code"),
    [
        ("1.0.0+p1", "S_ROLLBACK_SAME_VERSION"),
        ("9.0.0", "S_ROLLBACK_UNKNOWN_TARGET"),
    ],
)
def test_rollback_requires_a_different_ancestor(tmp_path: Path, target: str, code: str) -> None:
    h = TrustHarness(tmp_path)
    _, _, auth = h.evaluated()
    h.approve(auth)
    rollback = h.rollback_auth(h.last(), "1.0.0", normalized_sha256(BASELINE))
    before = h.raw()
    with pytest.raises(SkillApprovalError) as exc:
        h.manager.rollback_skill(
            SKILL,
            target,
            reason="restore instructions",
            authorization=rollback,
            effective_from_campaign="c5",
        )
    assert exc.value.code == code
    assert h.raw() == before


def test_nonce_replay_is_global(tmp_path: Path) -> None:
    h = TrustHarness(tmp_path)
    _, _, auth = h.evaluated()
    a = h.approve(auth)
    text = h.manager.resolve_campaign_pins("c2").skills["eda_plan"].text
    proposal = h.proposal(
        "p2", base=text, version=a, diff=HEADER + "@@ -0,0 +1 @@\n+Read inputs.\n"
    )
    scores = h.eval("p2")
    before = h.raw()
    with pytest.raises(SkillAuthorizationError) as exc:
        h.approve(h.auth(proposal, scores, "c3"), "c3", "p2")
    assert exc.value.code == "S_AUTH_REPLAY"
    assert h.raw() == before


def test_reserved_human_anchor_is_refused(tmp_path: Path) -> None:
    h = TrustHarness(tmp_path)
    _, _, auth = h.evaluated()
    h.write_anchor("human:schedulerbot")
    before = h.raw()
    with pytest.raises(TrustAnchorError) as exc:
        h.approve(auth)
    assert exc.value.code == "T_ANCHOR_RESERVED_NAME"
    assert h.raw() == before


def test_unverifiable_authoritative_row_blocks_history(tmp_path: Path) -> None:
    h = TrustHarness(tmp_path)
    _, _, auth = h.evaluated()
    h.approve(auth)
    payload = h.last()
    payload["transition"]["sha256"] = "3" * 64
    h.insert(payload)
    before = h.raw()
    with pytest.raises(SkillHistoryError) as exc:
        h.restart().resolve_campaign_pins("c2")
    assert exc.value.code == "S_HISTORY_TAMPER"
    assert h.raw() == before


@pytest.mark.parametrize("failure", ["manifest", "event", "readonly"])
def test_interrupted_projection_recovers_on_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    h = TrustHarness(tmp_path)
    _, _, auth = h.evaluated()
    if failure == "readonly":
        h.manifest.touch()
        h.manifest.chmod(stat.S_IREAD)
    elif failure == "manifest":

        def fail_file(content: bytes) -> None:
            raise PermissionError("injected manifest failure")

        monkeypatch.setattr(h.manager, "_append_manifest_line", fail_file)
    else:

        def fail_event(event: object) -> str:
            raise OSError("injected event failure")

        monkeypatch.setattr(h.manager._ledger, "append_event", fail_event)
    try:
        with pytest.raises(SkillProjectionError) as exc:
            h.approve(auth)
    finally:
        if failure == "readonly":
            h.manifest.chmod(stat.S_IREAD | stat.S_IWRITE)
    assert exc.value.code == "S_PROJECTION_INCOMPLETE"
    assert h.raw() == (3, 0 if failure == "event" else 1, b"")
    restarted = h.restart()
    assert restarted.resolve_campaign_pins("c2").skills["eda_plan"].version == "1.0.0+p1"
    if failure == "event":
        assert restarted.reconcile_projections() == (1, 1)
    else:
        assert (
            restarted.approve_and_pin_for_next_campaign(
                "p1", authorization=auth, next_campaign_id="c2"
            )
            == "1.0.0+p1"
        )
    assert restarted.reconcile_projections() == (0, 0)
    proposals, events, content = h.raw()
    assert (proposals, events) == (3, 1)
    (line,) = content.splitlines()
    assert json.loads(line)["proposal_id"] == "p1"


@pytest.mark.parametrize("boundary", ["valid", "torn"])
def test_reconcile_recovers_exact_jsonl_tail(tmp_path: Path, boundary: str) -> None:
    h = TrustHarness(tmp_path)
    _, _, auth = h.evaluated()
    h.approve(auth)
    original = h.raw()[2]
    shortened = original[:-1] if boundary == "valid" else original[: len(original) // 2]
    h.manifest.write_bytes(shortened)
    assert h.raw() == (3, 1, shortened)
    restarted = h.restart()
    assert restarted.resolve_campaign_pins("c2").skills["eda_plan"].version == "1.0.0+p1"
    assert restarted.reconcile_projections() == (0, 1)
    assert h.raw() == (3, 1, original)


def test_invalid_manifest_middle_line_does_not_change_authority(tmp_path: Path) -> None:
    h = TrustHarness(tmp_path)
    _pin_second(h)
    approval = h.last("p2")
    original = h.raw()[2]
    first, second = original.splitlines()
    line = json.loads(first)
    line["approver_id"] = "human:alice"
    h.manifest.write_bytes(json.dumps(line).encode("utf-8") + b"\n" + second + b"\n")
    before = h.raw()
    restarted = h.restart()
    first_pin = restarted.resolve_campaign_pins("c2").skills["eda_plan"]
    auth = h.rollback_auth(approval, first_pin.version, first_pin.sha256)
    assert first_pin.version == "1.0.0+p1"
    with pytest.raises(SkillManifestTamperError) as exc:
        restarted.rollback_skill(
            SKILL,
            first_pin.version,
            reason="restore instructions",
            authorization=auth,
            effective_from_campaign="c5",
        )
    assert exc.value.code == "S_MANIFEST_TAMPER"
    with pytest.raises(SkillManifestTamperError):
        restarted.reconcile_projections()
    assert h.raw() == before


def test_event_collision_refused_before_authoritative_insert(tmp_path: Path) -> None:
    from research.diagnosis.skill_lifecycle import _Transition

    h = TrustHarness(tmp_path)
    p, _, auth = h.evaluated()
    rows = h.ledger.query_events(table="skill_proposals")
    evaluated = h.last()["evaluation"]
    manager = h.manager
    history = manager._history(manager._skills(), {SKILL})
    head = history.chains[SKILL][-1]
    data = manager._approval_data(auth, h.approver, rows[-1]["seq_id"], evaluated, head, "c2")
    record = manager._record(p, "APPROVED", {"transition": data}, stamp(h.now))
    would_be = manager._projection_event(
        _Transition({**record, "seq_id": history.max_seq + 1}, record["payload_json"])
    )
    h.ledger.append_event(would_be.model_copy(update={"event_type": "OTHER_EVENT"}))
    before = h.raw()
    with pytest.raises(SkillProjectionError) as exc:
        h.approve(auth)
    assert exc.value.code == "S_PROJECTION_CONFLICT"
    restarted = h.restart()
    assert dict(restarted.resolve_campaign_pins("c2").skills) == {}
    assert restarted.reconcile_projections() == (0, 0)
    assert h.raw() == before


@pytest.mark.parametrize(
    ("name", "code"),
    [
        ("PINS~1.jsonl", "FS_ALIAS"),
        ("pins.jsonl.", "FS_ALIAS"),
        ("NUL.jsonl", "FS_ALIAS"),
        ("PINS.jsonl", "FS_ALIAS"),
        ("pins.JSONL", "FS_SUFFIX"),
        ("policies/pins.jsonl", "FS_PROTECTED"),
    ],
)
def test_trusted_manifest_path_guards(tmp_path: Path, name: str, code: str) -> None:
    h = TrustHarness(tmp_path)
    h.proposal()
    h.manifest.touch()
    h.manifest = tmp_path / name
    before = h.raw()
    manager = h.restart()
    with pytest.raises(TrustedPathError) as exc:
        manager.evaluate_proposal_on_fixed_fixtures("p1", score_run, fixture_manifest=h.fixtures)
    assert exc.value.code == code
    assert h.raw() == before


@pytest.mark.parametrize(
    ("case", "code"), [("hash", "FS_HASH"), ("encoding", "FS_ENCODING"), ("stat", "FS_TOCTOU")]
)
def test_genesis_is_verified_at_use(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str, code: str
) -> None:
    h = TrustHarness(tmp_path)
    h.proposal()
    if case == "hash":
        h.skill.write_text(BASELINE + "Changed.\n", encoding="utf-8")
    elif case == "encoding":
        h.skill.write_bytes(b"\xff")
    else:
        stat_fn = os.fstat
        identity = h.skill.stat()

        def changed_stat(fd: int) -> os.stat_result:
            observed = stat_fn(fd)
            if (observed.st_dev, observed.st_ino) != (identity.st_dev, identity.st_ino):
                return observed
            values = list(observed)
            values[6] += 1
            return os.stat_result(values)

        monkeypatch.setattr(os, "fstat", changed_stat)
    before = h.raw()
    with pytest.raises(TrustedPathError) as exc:
        h.eval()
    assert exc.value.code == code
    assert h.raw() == before


@pytest.mark.skipif(sys.platform != "win32", reason="uses Windows directory junctions")
@pytest.mark.parametrize("location", ["skill", "parent", "ancestor"])
def test_win32_junction_refused_at_public_entry_point(tmp_path: Path, location: str) -> None:
    h = TrustHarness(tmp_path)
    h.proposal()
    target = tmp_path / "real"
    target.mkdir()
    if location == "skill":
        link = h.skill.parent
        h.skill.unlink()
        link.rmdir()
        protected = target / h.skill.name
        protected.write_text(BASELINE, encoding="utf-8")
    else:
        link = tmp_path / "redirect"
        if location == "parent":
            h.manifest = link / "pins.jsonl"
            protected = target / "pins.jsonl"
        else:
            (target / "local").mkdir()
            h.manifest = link / "local" / "pins.jsonl"
            protected = target / "local" / "pins.jsonl"
        protected.write_bytes(b"")
    original = protected.read_bytes()
    subprocess.run(
        ["cmd.exe", "/c", "mklink", "/J", str(link), str(target)],
        check=True,
        capture_output=True,
        env={**os.environ, "PYTHONUTF8": "1"},
    )
    try:
        manager = h.restart()
        before = h.raw()
        with pytest.raises(TrustedPathError) as exc:
            manager.evaluate_proposal_on_fixed_fixtures(
                "p1", score_run, fixture_manifest=h.fixtures
            )
        assert exc.value.code == "FS_LINK"
        assert h.raw() == before
        assert protected.read_bytes() == original
    finally:
        link.rmdir()


@pytest.mark.skipif(sys.platform == "win32", reason="uses POSIX symbolic links")
@pytest.mark.parametrize("location", ["skill", "manifest", "lock"])
def test_posix_symbolic_link_refused_at_public_entry_point(tmp_path: Path, location: str) -> None:
    h = TrustHarness(tmp_path)
    h.proposal()
    protected = tmp_path / "protected"
    protected.write_text(BASELINE if location == "skill" else "", encoding="utf-8")
    if location == "skill":
        link = h.skill
        link.unlink()
    elif location == "manifest":
        link = h.manifest
    else:
        link = h.manifest.with_name(h.manifest.name + ".lock")
    link.symlink_to(protected)
    before = h.raw()
    original = protected.read_bytes()
    with pytest.raises(TrustedPathError) as exc:
        h.eval()
    assert exc.value.code == "FS_LINK"
    assert h.raw() == before
    assert protected.read_bytes() == original


def test_guard_inventory_is_represented_in_acceptance_cases() -> None:
    from research.diagnosis import (
        procedural_handoff,
        retrospective,
        skill_authorization,
        skill_lifecycle,
        skill_patch,
    )

    expected = frozenset().union(
        procedural_handoff.GUARD_CODES,
        retrospective.GUARD_CODES,
        skill_authorization.GUARD_CODES,
        skill_lifecycle.GUARD_CODES,
        skill_patch.GUARD_CODES,
    )
    cases: set[str] = set()
    for name in (
        "test_skill_lifecycle_trust.py",
        "test_procedural_handoff.py",
        "test_procedural_retrospective.py",
    ):
        source = Path(__file__).with_name(name).read_text(encoding="utf-8")
        cases.update(
            node.value
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        )
    assert expected <= cases, sorted(expected - cases)
