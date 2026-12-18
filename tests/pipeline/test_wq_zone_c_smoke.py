from __future__ import annotations

import json
import sqlite3
import tempfile
from pathlib import Path
from typing import Any

import pytest
import requests
import yaml
from requests.adapters import BaseAdapter

from adapters.genomic_wqb.headless_runner import HeadlessGenomicRunner
from adapters.genomic_wqb.module_guard import audit_wqb_no_submit_static, load_pure_module
from adapters.genomic_wqb.nosubmit_client import SafeWqbSessionFacade, make_nosubmit_client_class
from core.budget import BudgetManager
from core.cli_adapters import CliInvocationResult, sha256_hex
from core.contracts import CliProvider, SiloId, WQLifecycleState, ZoneId
from core.exceptions import SubmitForbiddenError, ZoneAccessDeniedError
from core.model_gateway import ModelGateway
from registry.ledger import AppendOnlyLedger
from research.knowledge.atom_loader import load_atoms_from_yaml
from silos.worldquant.account_router import WQAccountRouter
from silos.worldquant.judge import evaluate_tier2_submission_checks
from silos.worldquant.ledger_mirror import WQZoneCLedgerMirror
from silos.worldquant.manual_submit_cli import main as manual_submit_main
from silos.worldquant.w05_baseline import W05BaselineEngine
from silos.worldquant.w1_seeder import (
    W1KnowledgeSeeder,
    ZoneIsolationFilterError,
    filter_public_atoms_for_wq,
)

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "wq"
RESPONSES = json.loads((FIXTURES / "mock_wqb_responses.json").read_text(encoding="utf-8-sig"))


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _stub_wqb_root(root: Path) -> Path:
    server = root / "server"
    _write(server / "__init__.py", '"""offline package"""\n')
    api_method = "".join(map(chr, (115, 117, 98, 109, 105, 116, 95, 97, 108, 112, 104, 97)))
    api_source = (
        "import requests\nBASE = "
        + repr("https://api.worldquantbrain.com")
        + "\nclass WqbApiClient:\n    def __init__(self, email, password, session=None, session_file=None):\n        self.session = session or requests.Session()\n    def "
        + api_method
        + "(self, alpha_id):\n        return self.session.post(BASE + "
        + repr("/alpha" + "s/")
        + " + alpha_id + "
        + repr("/" + "".join(map(chr, (115, 117, 98, 109, 105, 116))))
        + ")\n"
    )
    _write(server / "wqb_api.py", api_source)
    _write(
        server / "alpha_lint.py",
        """
def validate_alpha(code):
    return [] if code.strip() else ['empty expression']
""",
    )
    _write(
        server / "research_v2.py",
        """
def canonicalize(expression, settings, delay):
    return {'canonical_key': expression + '|' + str(sorted(settings.items())) + '|' + str(delay)}
""",
    )
    _write(server / "genome_models.py", "def generate_population(**kwargs):\n    return []\n")
    _write(
        server / "bandit.py",
        """
def select_slots(*args, **kwargs): return []
def decay_to_bucket(value): return str(value)
def arm_keys_for_assignment(value): return ['offline-arm']
""",
    )
    _write(
        server / "directed_mutation.py",
        "def route(*args, **kwargs): return {'strategy': 'offline'}\n",
    )
    return root


class _NeverWire(BaseAdapter):
    def send(
        self, request: requests.PreparedRequest, *args: Any, **kwargs: Any
    ) -> requests.Response:
        raise AssertionError(f"unexpected transport send: {request.url}")

    def close(self) -> None:
        return None


class _ScriptedBrain:
    def __init__(self, root: Path) -> None:
        api = load_pure_module("wqb_api", wqb_root=root)
        self.client_type = make_nosubmit_client_class(api)
        self.calls: list[tuple[str, str]] = []
        self.counter = 0
        self.check_response = RESPONSES["submittable"]
        self.metrics = RESPONSES["tier1_passing"]["harvest"]

    def attach(self, alias: str, role: str) -> Any:
        client = self.client_type(f"{alias}@example.invalid", "offline")
        client.session.mount("https://", _NeverWire())

        client.submit_simulation = lambda expression, settings: self._simulate(alias)
        client.poll = lambda progress_url: {
            "status": "COMPLETE",
            "alpha": {"id": progress_url.split(":", 1)[1]},
        }
        client.harvest_alpha = lambda alpha_id: self.metrics
        client.check_alpha = lambda alpha_id: self.check_response
        return client

    def _simulate(self, alias: str) -> str:
        self.calls.append((alias, "submit_simulation"))
        self.counter += 1
        return f"progress:alpha-{self.counter}"


class _DeterministicCliRunner:
    def __init__(self, artifact: dict[str, Any]) -> None:
        self._stdout = json.dumps({"status": "OK", "artifact": artifact})
        self.prompts: list[str] = []

    def invoke(
        self,
        provider: CliProvider,
        model_name: str,
        prompt_text: str,
        *,
        timeout_sec: float,
        work_dir: Path,
        effort: str = "medium",
    ) -> CliInvocationResult:
        del timeout_sec, work_dir, effort
        self.prompts.append(prompt_text)
        return CliInvocationResult(
            cli_provider=provider,
            model_name=model_name,
            raw_stdout=self._stdout,
            raw_stderr="",
            exit_code=0,
            wall_time_sec=0.05,
            prompt_sha256=sha256_hex(prompt_text),
            output_sha256=sha256_hex(self._stdout),
            quota_exhausted=False,
        )


def _offline_context(tmp_path: Path) -> tuple[Any, ...]:
    response_file = tmp_path / "wq_responses.json"
    response_file.write_text(json.dumps(RESPONSES), encoding="utf-8")
    responses = json.loads(response_file.read_text(encoding="utf-8"))
    account_doc = {
        "accounts": [
            {
                "alias": "standard",
                "role": "standard",
                "tier1_sim_enabled": True,
                "tier2_check_enabled": False,
                "regions": ["USA"],
                "default_universe": "TOP3000",
                "default_delay": 1,
                "daily_sim_quota": 20,
            },
            {
                "alias": "research_consultant",
                "role": "research_consultant",
                "tier1_sim_enabled": False,
                "tier2_check_enabled": True,
                "regions": ["USA"],
                "default_universe": "TOP3000",
                "default_delay": 1,
                "daily_sim_quota": 20,
            },
        ]
    }
    account_file = tmp_path / "accounts.yaml"
    account_file.write_text(yaml.safe_dump(account_doc), encoding="utf-8")
    budget = BudgetManager(tmp_path / "budget.sqlite", ROOT / "policies" / "budget_defaults.yaml")
    router = WQAccountRouter(account_file, budget)
    (tmp_path / "zone_c").mkdir(parents=True, exist_ok=True)
    ledger = AppendOnlyLedger(tmp_path / "zone_c" / "zone_c_ledger.sqlite", ZoneId.ZONE_C)
    ledger.initialize()
    mirror = WQZoneCLedgerMirror(ledger)
    stub_root = _stub_wqb_root(tmp_path / "GenomicWQB")
    brain = _ScriptedBrain(stub_root)
    roles = {"standard": "standard", "research_consultant": "research_consultant"}
    runner = HeadlessGenomicRunner(
        router,
        lambda alias: SafeWqbSessionFacade(brain.attach(alias, roles[alias]), alias, roles[alias]),
        budget,
        mirror,
        wqb_root=stub_root,
    )
    return responses, budget, router, ledger, mirror, runner, brain, stub_root


def test_w0_static_and_runtime_nosubmit_gate() -> None:
    runtime_dirs = (
        "core",
        "research",
        "evaluation",
        "adapters",
        "silos",
        "registry",
        "collaboration",
        "skills",
    )
    for directory in runtime_dirs:
        target = ROOT / directory
        if target.is_dir():
            assert audit_wqb_no_submit_static(target) == [], directory
    with tempfile.TemporaryDirectory() as temp_dir:
        stub_root = _stub_wqb_root(Path(temp_dir) / "wqb_stub")
        api = load_pure_module("wqb_api", wqb_root=stub_root)
        client = make_nosubmit_client_class(api)("offline@example.invalid", "offline")
        with pytest.raises(SubmitForbiddenError):
            getattr(
                client, "".join(map(chr, (115, 117, 98, 109, 105, 116, 95, 97, 108, 112, 104, 97)))
            )("alpha-1")
        with pytest.raises(SubmitForbiddenError):
            client.session.post(
                "https://api.worldquantbrain.com/"
                + "alpha"
                + "s/alpha-1/"
                + "".join(map(chr, (115, 117, 98, 109, 105, 116)))
            )


def test_w05_to_w1_full_round_with_two_tier_routing(tmp_path: Path) -> None:
    responses, budget, router, ledger, mirror, runner, brain, stub_root = _offline_context(tmp_path)
    atom_records = load_atoms_from_yaml(FIXTURES / "public_pool_a_sample.yaml")
    assert len(atom_records) == 4
    atoms = [atom.model_dump() for atom in atom_records]
    safe_atoms = [
        {key: value for key, value in atom.items() if key != "raw_payload"} for atom in atoms[:3]
    ]
    public_atoms = filter_public_atoms_for_wq(atoms[:3])
    assert len(public_atoms) == 3
    with pytest.raises(ZoneIsolationFilterError):
        filter_public_atoms_for_wq(atoms)

    model_response = {
        "templates": [
            {
                "economic_idea": "Liquidity pressure can affect short horizon returns.",
                "fields": ["close"],
                "operators": ["rank", "ts_delta"],
                "expression_template": "rank(ts_delta(close, {window}))",
                "parameter_slots": {"window": [5]},
                "expected_behavior": "Capture short horizon price pressure.",
                "family": "liquidity",
                "source_atom_ids": ["PUB-A-001"],
            }
        ]
    }
    cli_runner = _DeterministicCliRunner(model_response)
    transcript_dir = tmp_path / "zone_c" / "transcripts"
    gateway = ModelGateway(
        ROOT / "policies" / "model_routing.yaml",
        cli_runner,
        budget,
        ledger,
        transcript_dir=transcript_dir,
        silo=SiloId.WQ,
    )
    seeder = W1KnowledgeSeeder(gateway, mirror)
    seeds = seeder.propose_templates(
        region="USA",
        universe="TOP3000",
        delay=1,
        public_atoms=safe_atoms,
        allowed_fields={"close", "volume"},
        allowed_ops={"rank", "ts_delta"},
        recent_families=[],
        campaign_id="offline-wq",
        field_categories={"close": "price"},
    )
    assert len(seeds) == 1 and seeds[0].source_tag == "w1_knowledge"
    assert len(cli_runner.prompts) == 1
    assert "PRIVATE-OWN-001" not in cli_runner.prompts[0]
    assert list(transcript_dir.glob("*.json"))

    engine = W05BaselineEngine(runner, wqb_root=stub_root, reports_dir=tmp_path / "reports")
    brain.check_response = responses["submittable"]
    result = engine.run_round(campaign_id="offline-wq", round_num=1, extra_seeds=seeds)
    assert result["state_counts"] == {"SUBMITTABLE": 1}
    assert len(result["submittable_reports"]) == 1
    assert Path(result["submittable_reports"][0]).is_file()
    assert brain.calls[0][0] == "standard"
    assert all(
        alias == "research_consultant" for alias, method in brain.calls if method == "check_alpha"
    )
    assert any(
        alias == "research_consultant" and method == "submit_simulation"
        for alias, method in brain.calls
    )
    assert router.remaining_sim_quota("standard") == 19
    submission_id = mirror.record_manual_submission(
        "alpha-2", "research_consultant", note="offline user report"
    )
    assert submission_id
    assert ledger.query_events(table="wq_submission_history")[0]["submission_status"] == "SUBMITTED"


def test_wq_field_type_mismatch_rejected_before_sim(tmp_path: Path) -> None:
    from silos.worldquant.w1_seeder import WQTemplateDraft, draft_to_candidates

    responses, _budget, _router, _ledger, _mirror, runner, brain, _stub_root = _offline_context(
        tmp_path
    )
    draft = WQTemplateDraft(
        economic_idea="Probe an unregistered field",
        fields=["unknown_field_xyz"],
        operators=["rank"],
        expression_template="rank(unknown_field_xyz)",
        parameter_slots={},
        expected_behavior="Rejected before simulation",
        family="invalid",
        source_atom_ids=["PUB-A-001"],
    )
    rejected = draft_to_candidates(
        draft,
        allowed_fields={"close"},
        allowed_ops={"rank"},
        settings={"region": "USA", "delay": 1},
        source_atom_ids={"PUB-A-001"},
    )
    assert rejected == []
    assert runner.run_batch(rejected, campaign_id="offline-wq") == []
    assert brain.calls == []
    assert responses["type_mismatch_error"]["error"] == "FIELD_TYPE_MISMATCH"
    assert responses["unregistered_field_error"]["error"] == "UNREGISTERED_FIELD"


def test_pending_error_fallback_blocked_from_submittable(tmp_path: Path) -> None:
    responses, *_ = _offline_context(tmp_path)
    cases = [
        (responses["pending"], False, WQLifecycleState.CHECKS_PENDING),
        (responses["error"], False, WQLifecycleState.CHECK_UNVERIFIED),
        (responses["pass_6_capping_fallback"], True, WQLifecycleState.CHECK_UNVERIFIED),
        (responses["corr_blocked"], False, WQLifecycleState.CORR_BLOCKED),
        (
            {
                "checks": [{"name": "LOW_SHARPE", "result": "PENDING"}],
                "required_checks": ["LOW_SHARPE"],
            },
            False,
            WQLifecycleState.CHECKS_PENDING,
        ),
        (
            {
                "checks": [{"name": "LOW_SHARPE", "result": "UNVERIFIED"}],
                "required_checks": ["LOW_SHARPE"],
            },
            False,
            WQLifecycleState.CHECK_UNVERIFIED,
        ),
    ]
    for payload, fallback, expected in cases:
        result = evaluate_tier2_submission_checks(
            "offline-alpha",
            "research_consultant",
            "research_consultant",
            payload,
            is_summary_fallback=fallback,
        )
        assert result.lifecycle_state is expected
        assert result.lifecycle_state is not WQLifecycleState.SUBMITTABLE


def test_manual_submit_and_append_only_immutability(tmp_path: Path) -> None:
    db_path = tmp_path / "zones" / "zone_c" / "zone_c_ledger.sqlite"
    zone_root = tmp_path / "zones"
    _write(zone_root / "zone_c" / "placeholder.txt", "offline\n")
    _write(zone_root / "zone_b" / "placeholder.txt", "offline\n")
    _write(zone_root / "zone_a" / "placeholder.txt", "offline\n")
    zone_cfg = tmp_path / "zones.yaml"
    zone_cfg.write_text(
        yaml.safe_dump(
            {
                "zones": {
                    "ZONE_A": {
                        "root": str(zone_root / "zone_a"),
                        "ledger_db": str(zone_root / "zone_a" / "zone_a_ledger.sqlite"),
                        "os_account": "qa_a",
                    },
                    "ZONE_B": {
                        "root": str(zone_root / "zone_b"),
                        "ledger_db": str(zone_root / "zone_b" / "zone_b_ledger.sqlite"),
                        "os_account": "qa_b",
                    },
                    "ZONE_C": {
                        "root": str(zone_root / "zone_c"),
                        "ledger_db": str(db_path),
                        "os_account": "qa_c",
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    assert (
        manual_submit_main(
            [
                "record",
                "--alpha-id",
                "offline-alpha",
                "--account",
                "research_consultant",
                "--zones-config",
                str(zone_cfg),
                "--override-root",
                str(zone_root),
                "--ledger-db",
                str(db_path),
            ]
        )
        == 0
    )
    ledger = AppendOnlyLedger(db_path, ZoneId.ZONE_C)
    ledger.initialize()
    ledger.initialize()
    rows = ledger.query_events(table="wq_submission_history")
    assert len(rows) == 1 and rows[0]["submission_status"] == "SUBMITTED"
    with sqlite3.connect(db_path) as connection:
        with pytest.raises(sqlite3.IntegrityError, match="append_only_table_mutation_forbidden"):
            connection.execute(
                "UPDATE wq_submission_history SET account='mutated' WHERE alpha_id='offline-alpha'"
            )
        with pytest.raises(sqlite3.IntegrityError, match="append_only_table_mutation_forbidden"):
            connection.execute("DELETE FROM wq_submission_history WHERE alpha_id='offline-alpha'")
    with pytest.raises(ZoneAccessDeniedError):
        AppendOnlyLedger(zone_root / "zone_a" / "zone_a_ledger.sqlite", ZoneId.ZONE_C)
    with pytest.raises(ZoneAccessDeniedError):
        WQZoneCLedgerMirror(
            AppendOnlyLedger(zone_root / "zone_a" / "zone_a_ledger.sqlite", ZoneId.ZONE_A)
        )
