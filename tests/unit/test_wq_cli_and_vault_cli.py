"""Offline CLI coverage using external temporary Zone C state."""

from __future__ import annotations

import io
import json
import os
import re
import stat
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
import requests
import yaml

from adapters.genomic_wqb import vault
from adapters.genomic_wqb.module_guard import audit_wqb_no_submit_static
from adapters.genomic_wqb.nosubmit_client import SafeWqbSessionFacade, make_nosubmit_client_class
from core.budget import BudgetManager
from core.cli_adapters import SubprocessCliRunner
from core.clock import utc_now_iso
from core.contracts import ZoneId
from core.exceptions import BudgetExceededError
from core.paths import REPO_ROOT
from core.schemas import BudgetDelta, BudgetRequest
from core.zones import ZonePaths, load_zone_config
from registry.ledger import AppendOnlyLedger
from silos.worldquant import cli
from silos.worldquant.ledger_mirror import WQZoneCLedgerMirror
from tests.wq_official import evaluate_completed as evaluate_tier2_submission_checks

_ZONES = REPO_ROOT / "policies" / "zones.yaml"
_FIXTURES = REPO_ROOT / "tests" / "fixtures" / "wq"
_PASSWORD = "  synthetic-암호  "
_EMAIL = "sample@example.invalid"
_RC = "wq_rc_main"
_STD = "wq_std_worker_1"
_EXPRESSION = "rank(ts_delta(close, 5))"
_SETTINGS = {"region": "USA", "universe": "TOP3000", "delay": 1}
_CONTROL = "CONTROL_W05"
_TREATMENT = "TREATMENT_1_SEEDING"


@pytest.fixture
def zone_root(tmp_path: Path) -> Path:
    assert all(not (parent / ".git").exists() for parent in (tmp_path, *tmp_path.parents))
    return tmp_path / "zones"


@pytest.fixture
def zone_c(zone_root: Path) -> ZonePaths:
    return load_zone_config(_ZONES, override_root=zone_root)[ZoneId.ZONE_C]


@pytest.fixture(autouse=True)
def no_network_or_live_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("offline tests must not use HTTP or subscription CLIs")

    monkeypatch.setattr(requests.Session, "send", forbidden)
    monkeypatch.setattr(SubprocessCliRunner, "invoke", forbidden)


def _json_file(path: Path, data: Any) -> Path:
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def _junction(link: Path, target: Path) -> None:
    subprocess.run(
        ["cmd.exe", "/c", "mklink", "/J", str(link), str(target)],
        check=True,
        capture_output=True,
        env={**os.environ, "PYTHONUTF8": "1"},
    )


def _args(command: str, zone_root: Path, *options: str) -> list[str]:
    return [command, "--override-root", str(zone_root), *options]


def _output(capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    out, err = capsys.readouterr()
    assert not err
    assert len(out.splitlines()) == 1
    assert _PASSWORD not in out
    return json.loads(out)


def _error(capsys: pytest.CaptureFixture[str], match: str) -> str:
    out, err = capsys.readouterr()
    assert not out
    assert _PASSWORD not in err
    assert match in err
    return err


def _add(zone_root: Path, alias: str, *options: str) -> list[str]:
    return _args("add-account", zone_root, "--alias", alias, "--email", _EMAIL, *options)


def _seed() -> dict[str, Any]:
    return {"expression": _EXPRESSION, "settings": _SETTINGS, "family": "liquidity"}


def _read_ledger(zone_c: ZonePaths) -> AppendOnlyLedger:
    assert zone_c.ledger_db.is_file()
    ledger = AppendOnlyLedger(zone_c.ledger_db, ZoneId.ZONE_C)
    ledger.initialize()
    return ledger


def test_vault_init_is_idempotent(zone_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    args = _args("init-key", zone_root)
    assert vault.main(args) == 0
    first = _output(capsys)
    key = Path(first["key_path"])
    assert key.is_file() and key.parent == Path(first["vault_dir"])
    initial = key.read_bytes()
    assert vault.main(args) == 0
    assert _output(capsys) == first
    assert key.read_bytes() == initial


def test_vault_denies_zone_a_and_git_root(
    zone_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(PermissionError):
        vault.WqbCredentialVault(ZoneId.ZONE_A, config_path=_ZONES, override_root=zone_root)
    bad_config = yaml.safe_load(_ZONES.read_text(encoding="utf-8"))
    bad_config["zones"]["ZONE_C"]["vault_dir"] = bad_config["zones"]["ZONE_A"]["root"] + "/vault"
    config = tmp_path / "zones.yaml"
    config.write_text(yaml.safe_dump(bad_config), encoding="utf-8")
    assert vault.main(_args("init-key", zone_root, "--zones-config", str(config))) == 1
    _error(capsys, "escapes its zone root")
    assert not zone_root.exists()
    (tmp_path / ".git").mkdir()
    assert vault.main(_args("init-key", zone_root)) == 1
    _error(capsys, "inside the git work tree")
    assert not zone_root.exists()


def test_vault_add_list_and_verify(
    zone_root: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert vault.main(_args("init-key", zone_root)) == 0
    key = Path(_output(capsys)["key_path"])
    for alias in ("zebra", "ant"):
        monkeypatch.setattr("sys.stdin", io.StringIO(_PASSWORD + "\r\n"))
        assert vault.main(_add(zone_root, alias, "--password-stdin")) == 0
        added = _output(capsys)
        assert added["alias"] == alias and added["email"] == _EMAIL
        assert added.keys() == {"status", "alias", "email", "credential_path"}
        assert _PASSWORD.encode("utf-8") not in Path(added["credential_path"]).read_bytes()
    (key.parent / ".unfinished.wqcred").touch()
    (key.parent / "other.txt").touch()
    assert vault.main(_args("list-accounts", zone_root)) == 0
    assert _output(capsys) == {
        "vault_dir": str(key.parent),
        "key_initialized": True,
        "aliases": ["ant", "zebra"],
    }
    assert vault.main(_args("verify", zone_root, "--alias", "ant")) == 0
    assert _output(capsys) == {"status": "OK", "alias": "ant", "email": _EMAIL}
    store = vault.WqbCredentialVault(ZoneId.ZONE_C, override_root=zone_root)
    assert store.load_credentials("ant").password == _PASSWORD


def test_vault_add_requires_key_and_safe_password_input(
    zone_root: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(_PASSWORD))
    assert vault.main(_add(zone_root, "demo", "--password-stdin")) == 1
    _error(capsys, "VaultKeyMissingError")
    assert not zone_root.exists()

    assert vault.main(_args("init-key", zone_root)) == 0
    _output(capsys)
    monkeypatch.setattr("sys.stdin", io.StringIO("\r\n"))
    assert vault.main(_add(zone_root, "demo", "--password-stdin")) == 1
    _error(capsys, "password must be a non-empty string")
    assert vault.main(_add(zone_root, "demo")) == 2
    _error(capsys, "Use --password-stdin")
    with pytest.raises(SystemExit) as exit_info:
        vault.main(_add(zone_root, "demo", "--password", _PASSWORD))
    assert exit_info.value.code == 2
    _error(capsys, "Invalid vault arguments")


@pytest.mark.parametrize(
    ("alias", "email", "with_key", "message"),
    [
        ("invalid/alias", _EMAIL, True, "invalid WQ account alias"),
        ("demo", "   ", True, "email must be a non-empty string"),
        ("demo", _EMAIL, False, "VaultKeyMissingError"),
    ],
)
def test_vault_validates_account_before_reading_password(
    alias: str,
    email: str,
    with_key: bool,
    message: str,
    zone_root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class UnreadableStdin(io.StringIO):
        def read(self, size: int = -1) -> str:
            pytest.fail("vault must validate account details before reading stdin")

    if with_key:
        vault.WqbCredentialVault(ZoneId.ZONE_C, override_root=zone_root).init_key()
    monkeypatch.setattr("sys.stdin", UnreadableStdin())
    args = _args("add-account", zone_root, "--alias", alias, "--email", email, "--password-stdin")
    assert vault.main(args) == 1
    _error(capsys, message)


def test_vault_verify_missing_and_corrupt(
    zone_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert vault.main(_args("init-key", zone_root)) == 0
    _output(capsys)
    argv = _args("verify", zone_root, "--alias", "demo")
    assert vault.main(argv) == 1
    _error(capsys, "VaultCredentialMissingError")
    store = vault.WqbCredentialVault(ZoneId.ZONE_C, override_root=zone_root)
    path = store.store_credentials("demo", _EMAIL, _PASSWORD)
    path.write_text("invalid ciphertext", encoding="utf-8")
    assert vault.main(argv) == 1
    _error(capsys, "VaultCorruptedError")


def test_vault_lists_missing_directory_and_rejects_directory_entry(
    zone_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = vault.WqbCredentialVault(ZoneId.ZONE_C, override_root=zone_root)
    assert store.list_aliases() == []
    assert vault.main(_args("list-accounts", zone_root)) == 0
    assert _output(capsys)["key_initialized"] is False
    assert not zone_root.exists()
    (store.vault_dir / "demo.wqcred").mkdir(parents=True)
    assert vault.main(_args("list-accounts", zone_root)) == 1
    _error(capsys, "irregular credential file")


def test_vault_list_rejects_linked_entry(zone_root: Path, tmp_path: Path) -> None:
    store = vault.WqbCredentialVault(ZoneId.ZONE_C, override_root=zone_root)
    store.init_key()
    target = tmp_path / "target"
    target.touch()
    try:
        store.credential_path("linked").symlink_to(target)
    except OSError as exc:
        pytest.skip(f"file symlinks unavailable: {exc}")
    with pytest.raises(vault.VaultCorruptedError, match="irregular credential file"):
        store.list_aliases()


@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows directory junctions")
def test_vault_list_rejects_credential_junction(zone_root: Path, zone_c: ZonePaths) -> None:
    store = vault.WqbCredentialVault(ZoneId.ZONE_C, override_root=zone_root)
    store.init_key()
    target = zone_c.root / "target"
    target.mkdir()
    link = store.credential_path("linked")
    _junction(link, target)
    try:
        with pytest.raises(vault.VaultCorruptedError, match="irregular credential file"):
            store.list_aliases()
    finally:
        link.rmdir()
    assert target.is_dir()


def test_list_and_status_treat_reparse_key_as_uninitialized(
    zone_root: Path,
    wqb_root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = vault.WqbCredentialVault(ZoneId.ZONE_C, override_root=zone_root).init_key()
    real_lstat = Path.lstat

    def reparse_key(path: Path) -> Any:
        if path == key:
            return SimpleNamespace(
                st_mode=stat.S_IFREG, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT
            )
        return real_lstat(path)

    monkeypatch.setattr(Path, "lstat", reparse_key)
    assert vault.main(_args("list-accounts", zone_root)) == 0
    assert _output(capsys)["key_initialized"] is False
    assert cli.main(_args("status", zone_root, "--wqb-root", str(wqb_root))) == 0
    assert _output(capsys)["vault"]["key_initialized"] is False


@pytest.fixture
def wqb_root(tmp_path: Path) -> Path:
    root = tmp_path / "fixture_wqb"
    modules = {
        "alpha_lint": "def validate_alpha(expression):\n    return []\n",
        "research_v2": "def canonicalize(expression, settings, delay):\n"
        "    return {'canonical_key': repr((expression, sorted(settings.items()), delay))}\n",
        "genome_models": "def generate_population(**kwargs):\n    return []\n",
        "bandit": "def select_slots(*args, **kwargs): return []\n"
        "def decay_to_bucket(value): return str(value)\n"
        "def arm_keys_for_assignment(value): return ['fixture-arm']\n",
        "directed_mutation": "def route(*args, **kwargs): return {'strategy': 'fixture'}\n",
        "wqb_api": "raise AssertionError('the offline path must not import this module')\n",
    }
    directory = root / "server"
    directory.mkdir(parents=True)
    for name, source in modules.items():
        (directory / f"{name}.py").write_text(source, encoding="utf-8")
    return root


def test_status_counts_simulations_by_both_limits(
    zone_root: Path, zone_c: ZonePaths, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(_args("status", zone_root)) == 0
    today = _output(capsys)["simulations_today"]
    assert today[_RC] == {"limit": 380, "used": 0, "left": 380}  # the budget stops at 95 %
    assert today[_STD] == {"limit": 200, "used": 0, "left": 200}

    zone_c.root.mkdir(parents=True)
    ledger = AppendOnlyLedger(zone_c.ledger_db, ZoneId.ZONE_C)
    ledger.initialize()
    mirror = WQZoneCLedgerMirror(ledger)
    budget = BudgetManager(
        zone_c.root / "zone_c_budget.sqlite", REPO_ROOT / "policies/budget_defaults.yaml"
    )
    # Another account's use takes from the common budget. A lost answer counts like the others.
    for alias, count, lost in ((_RC, 2, False), (_RC, 1, True), (_STD, 199, False)):
        for number in range(count):
            mirror.record_simulation(
                alias,
                f"/simulations/{alias}{lost}{number}",
                accepted_at_utc=utc_now_iso(),
                reservation_id=f"{alias}{lost}{number}",
                campaign_id="c",
                expression="rank(close)",
                settings={},
                answer_lost=lost,
            )
        held = budget.reserve(BudgetRequest(request_id=f"{alias}{lost}", wq_sim_slots=count))
        budget.settle(held.reservation_id, BudgetDelta(wq_sim_slots=count))
    assert cli.main(_args("status", zone_root)) == 0
    today = _output(capsys)["simulations_today"]
    assert today[_RC] == {"limit": 380, "used": 3, "left": 178}  # 380 - 3 - 199
    assert today[_STD] == {"limit": 200, "used": 199, "left": 1}


def test_status_is_read_only_before_and_after_vault_setup(
    zone_root: Path,
    wqb_root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    missing = wqb_root.with_name("missing_wqb")
    assert cli.main(_args("status", zone_root, "--wqb-root", str(missing))) == 0
    before = _output(capsys)
    assert before["vault"] == {
        "vault_dir_exists": False,
        "key_initialized": False,
        "stored_aliases": [],
    }
    assert before["tier1_aliases"] == [_RC, _STD]
    assert before["tier2_rc_aliases"] == [_RC]
    assert before["budget_defaults_ok"] and before["routing_config_ok"]
    assert not before["wqb_server_exists"] and not any(before["pure_modules"].values())
    assert not before["ledger_exists"]
    assert not zone_root.exists() and not missing.exists()

    assert vault.main(_args("init-key", zone_root)) == 0
    _output(capsys)
    monkeypatch.setattr("sys.stdin", io.StringIO(_PASSWORD))
    assert vault.main(_add(zone_root, "demo", "--password-stdin")) == 0
    _output(capsys)
    paths = {p: p.stat().st_mtime_ns for p in zone_root.rglob("*")}
    assert cli.main(_args("status", zone_root, "--wqb-root", str(wqb_root))) == 0
    after = _output(capsys)
    assert after["vault"] == {
        "vault_dir_exists": True,
        "key_initialized": True,
        "stored_aliases": ["demo"],
    }
    assert after["wqb_server_exists"] and all(after["pure_modules"].values())
    assert {p: p.stat().st_mtime_ns for p in zone_root.rglob("*")} == paths


@pytest.mark.parametrize(
    ("command", "required"),
    [("w05", []), ("w1", ["--atoms-file", "atoms", "--catalog-file", "catalog"])],
)
def test_research_commands_require_explicit_mode(
    command: str, required: list[str], zone_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as error:
        cli.main(_args(command, zone_root, "--campaign-id", "offline", *required))
    assert error.value.code == 2
    _error(capsys, "--live")
    assert not zone_root.exists()


@pytest.fixture
def baseline_args(tmp_path: Path, wqb_root: Path) -> list[str]:
    responses = json.loads((_FIXTURES / "mock_wqb_responses.json").read_text(encoding="utf-8"))
    fixture = _json_file(
        tmp_path / "responses.json",
        {
            "simulations": [{"progress_url": "progress:std"}, {"progress_url": "progress:rc"}],
            "polls": {
                "progress:std": {"status": "COMPLETE", "alpha": {"id": "alphastd"}},
                "progress:rc": {"status": "COMPLETE", "alpha": {"id": "alpharc"}},
            },
            "harvests": dict.fromkeys(
                ("alphastd", "alpharc"), responses["tier1_passing"]["harvest"]
            ),
            "checks": {"alpharc": responses["submittable"]},
            "self_correlations": {"alpharc": 0.24},
            "prod_correlations": {"alpharc": 0.35},
        },
    )
    account_path = tmp_path / "accounts.yaml"
    account_config = yaml.safe_load(
        (REPO_ROOT / "policies" / "wq_accounts.yaml").read_text(encoding="utf-8")
    )
    for account in account_config["accounts"]:
        if account["alias"] == _RC:
            account["tier1_sim_enabled"] = False
    account_path.write_text(yaml.safe_dump(account_config), encoding="utf-8")
    seeds = _json_file(tmp_path / "seeds.json", [_seed()])
    return [
        "--campaign-id",
        "offline-가",
        "--rounds",
        "2",
        "--start-round",
        "3",
        "--wqb-root",
        str(wqb_root),
        "--accounts-config",
        str(account_path),
        "--offline-fixture",
        str(fixture),
        "--seeds-file",
        str(seeds),
    ]


def test_w05_offline_full_rounds(
    baseline_args: list[str],
    zone_root: Path,
    zone_c: ZonePaths,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory = cli.SafeWqbSessionFacade
    # Capture which router roles actually reached the fixture-backed façade.
    clients: list[tuple[str, str]] = []

    def observed(client: Any, alias: str, role: str) -> Any:
        clients.append((alias, role))
        return factory(client, alias, role)

    monkeypatch.setattr(cli, "SafeWqbSessionFacade", observed)
    assert cli.main(_args("w05", zone_root, *baseline_args)) == 0
    result = _output(capsys)
    assert result["mode"] == "offline" and result["campaign_id"] == "offline-가"
    assert result["total_candidates"] == 1 and result["total_sim_slots"] == 2
    assert [r["round_num"] for r in result["rounds"]] == [3, 4]
    assert [r["candidates"] for r in result["rounds"]] == [1, 0]
    assert result["state_counts"] == {"SUBMITTABLE": 1}
    assert clients == [(_STD, "standard"), (_RC, "research_consultant")]
    (report_path,) = map(Path, result["submittable_reports"])
    assert report_path.is_relative_to(zone_c.root)
    text = report_path.read_text(encoding="utf-8")
    assert "OFFLINE TEST" in text and not re.search("submit(?!table)", text, re.IGNORECASE)
    report = json.loads(report_path.with_suffix(".json").read_text(encoding="utf-8"))
    assert [(x["account_alias"], x["alpha_id"]) for x in report["submittable"]] == [
        (_RC, "alpharc")
    ]

    # Nothing of an offline run reaches the files that a live run reads.
    assert result["ledger_db"] == str(zone_c.root / "offline" / zone_c.ledger_db.name)
    assert {path.name for path in zone_c.root.iterdir()} == {"offline"}
    ledger = AppendOnlyLedger(Path(result["ledger_db"]), ZoneId.ZONE_C)
    ledger.initialize()
    (row,) = ledger.query_events(table="wq_checks")
    assert (row["account"], row["alpha_id"], row["status"], row["source"]) == (
        _RC,
        "alpharc",
        "SUBMITTABLE",
        "OFFICIAL",
    )
    assert len(ledger.query_events(filters={"event_type": "WQ_EVALUATION"})) == 1
    assert ledger.query_events(table="wq_submission_history") == []


@pytest.mark.parametrize("option", ["--ledger-db", "--reports-dir", "--budget-db"])
def test_w05_offline_refuses_live_files(
    option: str,
    baseline_args: list[str],
    zone_root: Path,
    zone_c: ZonePaths,
    capsys: pytest.CaptureFixture[str],
) -> None:
    target = zone_c.root / "zone_c_ledger.sqlite"
    assert cli.main(_args("w05", zone_root, *baseline_args, option, str(target))) == 1
    _error(capsys, "is not usable in offline mode")
    assert not zone_root.exists()


def test_w05_stops_spending_when_its_report_cannot_be_saved(
    baseline_args: list[str],
    zone_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def no_disk(*_: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("silos.worldquant.reports._replace", no_disk)
    assert cli.main(_args("w05", zone_root, *baseline_args, "--rounds", "2")) == 1
    captured = capsys.readouterr()
    (only,) = json.loads(captured.out)["rounds"]
    assert only["submittable"][0]["alpha_id"] == "alpharc" and "disk full" in captured.err


def test_w05_prints_earlier_rounds_when_a_later_one_fails(
    baseline_args: list[str],
    zone_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    real = cli.W05BaselineEngine.run_round

    def run_round(self: Any, *, round_num: int, **kwargs: Any) -> Any:
        if round_num == 4:
            raise BudgetExceededError("daily limit")
        return real(self, round_num=round_num, **kwargs)

    monkeypatch.setattr(cli.W05BaselineEngine, "run_round", run_round)
    assert cli.main(_args("w05", zone_root, *baseline_args)) == 1
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert result["rounds"][0]["submittable"][0]["alpha_id"] == "alpharc"
    assert "daily limit" in result["run_error"] and "daily limit" in captured.err


def test_live_never_opens_an_offline_directory(
    zone_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for root in (zone_root / "zone_c" / "offline", zone_root / "Offline" / "nested"):
        assert cli.main(_args("status", root)) == 1
        _error(capsys, "is not usable in live mode")


@pytest.mark.parametrize("option", ["--ledger-db", "--reports-dir", "--budget-db"])
def test_w05_rejects_out_of_zone_paths_before_writing(
    option: str, baseline_args: list[str], zone_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = zone_root / "zone_a" / "redirect.sqlite"
    assert cli.main(_args("w05", zone_root, *baseline_args, option, str(target))) == 1
    _error(capsys, "ZoneAccessDeniedError")
    assert not zone_root.exists()


def test_wq_cli_rejects_zone_c_paths_under_git_parent(
    tmp_path: Path, zone_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / ".git").mkdir()
    assert cli.main(_args("status", zone_root)) == 1
    _error(capsys, "inside the git work tree")
    assert not zone_root.exists()


def test_w05_live_factory_builds_guarded_client_in_zone_c(
    zone_root: Path,
    zone_c: ZonePaths,
    wqb_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = vault.WqbCredentialVault(ZoneId.ZONE_C, override_root=zone_root)
    store.init_key()
    store.store_credentials(_RC, _EMAIL, _PASSWORD)
    authenticated: list[Any] = []

    class PinnedClient:
        def __init__(
            self,
            email: str,
            password: str,
            session: Any,
            session_file: str,
        ) -> None:
            assert email == _EMAIL and password == _PASSWORD
            self.session = session
            self.session_path = Path(session_file)

        def pending_persona(self, *, resolve: bool) -> None:
            assert not resolve

        def authenticate(self) -> bool:
            authenticated.append(self)
            return True

    module = ModuleType("fixture_wqb_api")
    module.__file__ = str(wqb_root / "server" / "wqb_api.py")
    module.WqbApiClient = PinnedClient

    def load(name: str, *, wqb_root: Path | None = None) -> ModuleType:
        assert name == "wqb_api"
        assert wqb_root == Path(module.__file__).parents[1]
        return module

    monkeypatch.setattr(cli.module_guard, "load_pure_module", load)
    args = cli.build_parser().parse_args(
        _args("w05", zone_root, "--live", "--campaign-id", "fixture", "--wqb-root", str(wqb_root))
    )
    connect = cli._live_client_factory(args, cli._zone_context(args))
    client = connect(_RC)
    assert type(client) is make_nosubmit_client_class(module)
    facade = SafeWqbSessionFacade(client, _RC, "research_consultant")
    assert facade.account_alias == _RC and facade.account_role == "research_consultant"
    assert authenticated == [client]
    sessions = zone_c.sessions_dir
    assert sessions is not None and sessions.is_dir()
    assert client.session_path == sessions / f"{_RC}.pkl"
    assert not client.session_path.is_relative_to(wqb_root)
    assert all(not (parent / ".git").exists() for parent in client.session_path.parents)


@pytest.mark.parametrize("protected_root", ["git", "wqb"])
def test_w05_live_refuses_sessions_inside_checkout(
    protected_root: str,
    zone_root: Path,
    zone_c: ZonePaths,
    wqb_root: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    sessions = zone_c.sessions_dir
    assert sessions is not None
    if protected_root == "git":
        (sessions / ".git").mkdir(parents=True)
        message = "inside the git work tree"
    else:
        wqb_root = sessions
        message = "inside the GenomicWQB checkout"
    assert (
        cli.main(
            _args(
                "w05", zone_root, "--live", "--campaign-id", "fixture", "--wqb-root", str(wqb_root)
            )
        )
        == 1
    )
    _error(capsys, message)
    assert not zone_c.ledger_db.exists()
    assert not list(sessions.glob("*.pkl"))


@pytest.fixture
def seeder_args(tmp_path: Path) -> list[str]:
    atoms = yaml.safe_load((_FIXTURES / "public_pool_a_sample.yaml").read_text(encoding="utf-8"))
    safe_atoms = [
        {key: val for key, val in atom.items() if key != "raw_payload"}
        for atom in atoms["atoms"][:3]
    ]
    atoms_path = tmp_path / "atoms.yaml"
    atoms_path.write_text(yaml.safe_dump({"atoms": safe_atoms}), encoding="utf-8")
    catalog = _json_file(
        tmp_path / "catalog.json",
        {
            "allowed_fields": ["close"],
            "allowed_ops": ["rank", "ts_delta"],
            "field_categories": {"close": "price"},
        },
    )
    response = _json_file(
        tmp_path / "response.json",
        {
            "status": "OK",
            "artifact": {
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
            },
        },
    )
    return [
        "--campaign-id",
        "offline-w1",
        "--atoms-file",
        str(atoms_path),
        "--catalog-file",
        str(catalog),
        "--offline-response-file",
        str(response),
    ]


def test_w1_offline_gateway_and_provenance(
    seeder_args: list[str], zone_root: Path, zone_c: ZonePaths, capsys: pytest.CaptureFixture[str]
) -> None:
    out = zone_c.root / "exports" / "candidates.json"
    assert cli.main(_args("w1", zone_root, *seeder_args, "--out", str(out))) == 0
    result = _output(capsys)
    assert result["mode"] == "offline" and result["candidate_count"] == 1
    assert result["skill_status"] == "OK"
    assert result["out_path"] == str(out)
    assert json.loads(out.read_text(encoding="utf-8")) == result["candidates"]
    (candidate,) = result["candidates"]
    assert candidate["expression"] == _EXPRESSION and candidate["source_tag"] == "w1_knowledge"
    (transcript,) = (zone_c.root / "transcripts").glob("*.json")
    assert "PUB-A-001" in transcript.read_text(encoding="utf-8")
    ledger = _read_ledger(zone_c)
    (provenance,) = ledger.query_events(filters={"event_type": "WQ_SKILL_PROVENANCE"})
    payload = json.loads(provenance["payload_json"])
    assert payload["source_atom_ids"] == ["PUB-A-001"] and payload["candidate_count"] == 1


@pytest.mark.parametrize(
    ("response", "message"),
    [("not json", "TECHNICAL_FAILURE"), ("quota exceeded", "quota exhausted")],
)
def test_w1_fails_without_exporting_when_the_skill_fails(
    response: str,
    message: str,
    seeder_args: list[str],
    zone_root: Path,
    zone_c: ZonePaths,
    capsys: pytest.CaptureFixture[str],
) -> None:
    Path(seeder_args[-1]).write_text(response, encoding="utf-8")
    out = zone_c.root / "exports" / "candidates.json"
    assert cli.main(_args("w1", zone_root, *seeder_args, "--out", str(out))) == 1
    assert message in _error(capsys, "WQ_TEMPLATE skill failed:")
    assert not out.parent.exists()


def test_w1_live_selects_subscription_runner(
    seeder_args: list[str],
    zone_root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = []

    def subscription_runner() -> cli._FixtureCliRunner:
        started.append(True)
        return cli._FixtureCliRunner(Path(seeder_args[-1]).read_text(encoding="utf-8"))

    monkeypatch.setattr(cli, "SubprocessCliRunner", subscription_runner)
    assert cli.main(_args("w1", zone_root, *seeder_args[:-2], "--live")) == 0
    result = _output(capsys)
    assert started == [True]
    assert result["mode"] == "live" and result["skill_status"] == "OK"
    assert result["candidate_count"] == 1


def test_w1_rejects_no_usable_atoms_before_creating_state(
    seeder_args: list[str],
    zone_root: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = Path(seeder_args[seeder_args.index("--atoms-file") + 1])
    path.write_text("atoms:\n  - pool: A\n    name: Missing public provenance\n", encoding="utf-8")
    assert cli.main(_args("w1", zone_root, *seeder_args)) == 1
    _error(capsys, "no usable Pool A public literature atoms with atom_id found")
    assert not zone_root.exists()


def test_w1_rejects_own_atoms_without_using_gateway(
    seeder_args: list[str], zone_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    atoms = _FIXTURES / "public_pool_a_sample.yaml"
    assert cli.main(_args("w1", zone_root, *seeder_args, "--atoms-file", str(atoms))) == 1
    _error(capsys, "ZoneIsolationFilterError")
    assert not zone_root.exists()


def test_w1_rejects_outside_export_before_writing(
    seeder_args: list[str], zone_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = zone_root / "zone_a" / "candidates.json"
    assert cli.main(_args("w1", zone_root, *seeder_args, "--out", str(out))) == 1
    _error(capsys, "ZoneAccessDeniedError")
    assert not zone_root.exists()


def _benchmark_spec() -> dict[str, Any]:
    same_block = {
        "account_alias": _RC,
        **_SETTINGS,
        "sim_quota_budget": 10,
        "cli_call_budget": 5,
        "time_block_id": "TB1",
    }
    eval_result = evaluate_tier2_submission_checks(
        "alpharc",
        _RC,
        "research_consultant",
        {
            "checks": [{"name": "IS_SHARPE", "result": "PASS"}],
            "required_checks": ["IS_SHARPE"],
        },
    )
    return {
        "arms": [{"arm_name": name, **same_block} for name in (_CONTROL, _TREATMENT)],
        "outcomes_by_arm": {
            name: [
                {
                    "candidate": _seed(),
                    "tier1_account": _STD,
                    "tier1_alpha_id": "alphastd",
                    "tier1_state": "METRIC_CHECKED",
                    "tier1_metrics": {"Sharpe": 1.8},
                    "tier2_result": {
                        **asdict(eval_result),
                        "check_snapshot": eval_result.check_snapshot.model_dump(mode="json"),
                    },
                    "cache_hit": False,
                    "sim_slots_consumed": 2,
                }
            ]
            for name in (_CONTROL, _TREATMENT)
        },
        "manual_submit_phases": {name: "BEFORE_MANUAL_SUBMIT" for name in (_CONTROL, _TREATMENT)},
        "cli_calls_used_by_arm": {_TREATMENT: 1},
    }


def test_w2_offline_fair_block_and_unrealized_roi(
    tmp_path: Path, zone_root: Path, zone_c: ZonePaths, capsys: pytest.CaptureFixture[str]
) -> None:
    spec = _json_file(tmp_path / "w2.json", _benchmark_spec())
    out = zone_c.root / "reports" / "w2.md"
    assert cli.main(_args("w2", zone_root, "--spec-file", str(spec), "--out-report", str(out))) == 0
    result = _output(capsys)
    assert result["evidence_label"] == "WQ_COMMERCIAL_ONLY_NOT_OWN_OOS"
    assert result["arms"] == [_CONTROL, _TREATMENT]
    report = out.read_text(encoding="utf-8")
    assert result["evidence_label"] in report
    assert "| N/A | N/A (실수령 전 ROI 주장 금지) |" in report
    ledger = _read_ledger(zone_c)
    rows = ledger.query_events(filters={"event_type": "W2_ARM_METRICS"})
    assert [row["event_id"] for row in rows] == result["recorded_event_ids"]
    payloads = [json.loads(row["payload_json"]) for row in rows]
    assert [p["submittable_count"] for p in payloads] == [1, 1]
    assert all(p["roi_reported"] is None for p in payloads)


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        ("unfair", "unfair W2 block"),
        ("late_outcome", "cache_hit must be boolean"),
        ("invalid_phase", "manual_submit_phase must be"),
        ("outside", "ZoneAccessDeniedError"),
    ],
)
def test_w2_checks_entire_spec_and_report_path_before_recording(
    failure: str,
    message: str,
    tmp_path: Path,
    zone_root: Path,
    zone_c: ZonePaths,
    capsys: pytest.CaptureFixture[str],
) -> None:
    spec = _benchmark_spec()
    out = zone_c.root / "reports" / "w2.md"
    if failure == "unfair":
        spec["arms"][1]["time_block_id"] = "TB2"
    elif failure == "late_outcome":
        spec["outcomes_by_arm"][_TREATMENT][0]["cache_hit"] = "false"
    elif failure == "invalid_phase":
        spec["manual_submit_phases"][_TREATMENT] = "UNKNOWN"
    else:
        out = zone_root / "zone_a" / "w2.md"
    path = _json_file(tmp_path / "w2.json", spec)
    assert cli.main(_args("w2", zone_root, "--spec-file", str(path), "--out-report", str(out))) == 1
    _error(capsys, message)
    assert not zone_root.exists()


def test_w2_blocked_report_parent_leaves_ledger_untouched(
    tmp_path: Path,
    zone_root: Path,
    zone_c: ZonePaths,
    capsys: pytest.CaptureFixture[str],
) -> None:
    zone_c.root.mkdir(parents=True)
    initial = AppendOnlyLedger(zone_c.ledger_db, ZoneId.ZONE_C)
    initial.initialize()
    reports = zone_c.root / "reports"
    reports.write_text("report directory is blocked", encoding="utf-8")
    out = reports / "nested" / "w2.md"
    spec = _json_file(tmp_path / "w2.json", _benchmark_spec())
    assert cli.main(_args("w2", zone_root, "--spec-file", str(spec), "--out-report", str(out))) == 1
    _error(capsys, "W2 report ancestor must be a directory")
    assert initial.query_events(filters={"event_type": "W2_ARM_METRICS"}) == []
    assert reports.read_text(encoding="utf-8") == "report directory is blocked"


@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows directory junctions")
def test_w2_refuses_an_in_zone_report_junction_before_recording(
    tmp_path: Path,
    zone_root: Path,
    zone_c: ZonePaths,
    capsys: pytest.CaptureFixture[str],
) -> None:
    target = zone_c.root / "target"
    target.mkdir(parents=True)
    reports = zone_c.root / "reports"
    _junction(reports, target)
    try:
        spec = _json_file(tmp_path / "w2.json", _benchmark_spec())
        out = reports / "w2.md"
        assert (
            cli.main(_args("w2", zone_root, "--spec-file", str(spec), "--out-report", str(out)))
            == 1
        )
        _error(capsys, "W2 report path cannot use a link or reparse point")
        assert not zone_c.ledger_db.exists()
        assert not list(target.iterdir())
    finally:
        reports.rmdir()


def test_static_no_submit_audit() -> None:
    assert audit_wqb_no_submit_static(REPO_ROOT / "src") == []
