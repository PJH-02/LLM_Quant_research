"""Zone A/B/C isolation tests (T0_05). Never mutates host accounts or ACLs."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from core.contracts import ZoneId
from core.exceptions import PolicyViolationError, ZoneAccessDeniedError
from core.zones import (
    ZonePaths,
    assert_no_order_keys,
    assert_zone_boundary,
    load_zone_config,
    resolve_zone_paths,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG = REPO_ROOT / "policies" / "zones.yaml"
SCRIPTS = [
    REPO_ROOT / "scripts" / "bootstrap_zones_windows.ps1",
    REPO_ROOT / "scripts" / "verify_zone_acl.ps1",
]


@pytest.fixture
def zone_map(tmp_path: Path) -> dict[ZoneId, ZonePaths]:
    return load_zone_config(CONFIG, override_root=tmp_path)


def test_zone_config_loads_three_distinct_paths(
    zone_map: dict[ZoneId, ZonePaths], tmp_path: Path
) -> None:
    assert set(zone_map) == set(ZoneId)
    roots = {z.root for z in zone_map.values()}
    ledgers = {z.ledger_db for z in zone_map.values()}
    assert len(roots) == 3
    assert len(ledgers) == 3
    assert zone_map[ZoneId.ZONE_A].secrets_dir is None
    assert zone_map[ZoneId.ZONE_A].os_account == "quant_dev"
    assert zone_map[ZoneId.ZONE_B].os_account == "quant_eval"
    assert zone_map[ZoneId.ZONE_C].os_account == "wq_user"
    # override_root remaps everything, including out-of-root vaults.
    b = zone_map[ZoneId.ZONE_B]
    c = zone_map[ZoneId.ZONE_C]
    assert b.sealed_vault == tmp_path / "zone_b" / "sealed_vault"
    assert c.vault_dir is not None and c.sessions_dir is not None
    for p in (b.root, b.ledger_db, b.sealed_vault, b.secrets_dir, c.vault_dir, c.sessions_dir):
        assert p is not None and tmp_path in p.parents


def test_default_config_uses_real_paths_without_touching_disk() -> None:
    b = resolve_zone_paths(ZoneId.ZONE_B)
    assert b.sealed_vault == Path("G:/QuantResearch_ZoneB_Vault")
    assert resolve_zone_paths(ZoneId.ZONE_A).secrets_dir is None


def test_zone_a_secrets_dir_must_be_null(tmp_path: Path) -> None:
    text = CONFIG.read_text(encoding="utf-8").replace(
        "secrets_dir: null", 'secrets_dir: "C:/QuantResearchOS/zones/zone_a/secrets"'
    )
    bad = tmp_path / "bad.yaml"
    bad.write_text(text, encoding="utf-8")
    with pytest.raises(PolicyViolationError):
        load_zone_config(bad)


def test_overlapping_roots_rejected(tmp_path: Path) -> None:
    text = CONFIG.read_text(encoding="utf-8").replace(
        'root: "C:/QuantResearchOS/zones/zone_c"', 'root: "C:/QuantResearchOS/zones/zone_a"', 1
    )
    bad = tmp_path / "bad.yaml"
    bad.write_text(text, encoding="utf-8")
    with pytest.raises(PolicyViolationError):
        load_zone_config(bad)


def test_assert_zone_boundary_denies_cross_zone_access(
    zone_map: dict[ZoneId, ZonePaths],
) -> None:
    a, b, c = (zone_map[z] for z in (ZoneId.ZONE_A, ZoneId.ZONE_B, ZoneId.ZONE_C))
    assert b.sealed_vault is not None and b.secrets_dir is not None
    assert c.vault_dir is not None and c.sessions_dir is not None
    denied = [
        (ZoneId.ZONE_A, b.root / "x.txt"),
        (ZoneId.ZONE_A, b.ledger_db),
        (ZoneId.ZONE_A, b.sealed_vault / "data.parquet"),
        (ZoneId.ZONE_A, b.secrets_dir / "k"),
        (ZoneId.ZONE_A, c.root),
        (ZoneId.ZONE_A, c.vault_dir / "cred"),
        (ZoneId.ZONE_A, c.sessions_dir / "s"),
        (ZoneId.ZONE_C, a.root / "f"),
        (ZoneId.ZONE_C, a.cache_dir / "f" if a.cache_dir else a.root),
        (ZoneId.ZONE_C, b.root / "f"),
        (ZoneId.ZONE_C, b.sealed_vault),
        (ZoneId.ZONE_B, a.ledger_db),
        (ZoneId.ZONE_B, c.vault_dir),
    ]
    for actor, target in denied:
        with pytest.raises(ZoneAccessDeniedError):
            assert_zone_boundary(actor, target, zone_map)


def test_assert_zone_boundary_allows_own_and_blocks_traversal(
    zone_map: dict[ZoneId, ZonePaths], tmp_path: Path
) -> None:
    a, b = zone_map[ZoneId.ZONE_A], zone_map[ZoneId.ZONE_B]
    assert_zone_boundary(ZoneId.ZONE_A, a.root / "sub" / "f.txt", zone_map)
    assert_zone_boundary(ZoneId.ZONE_A, a.ledger_db, zone_map)
    assert b.sealed_vault is not None
    assert_zone_boundary(ZoneId.ZONE_B, b.sealed_vault / "v", zone_map)
    # '..' traversal out of own zone into another.
    with pytest.raises(ZoneAccessDeniedError):
        assert_zone_boundary(ZoneId.ZONE_A, a.root / ".." / "zone_b" / "f", zone_map)
    # Outside every zone is also denied.
    with pytest.raises(ZoneAccessDeniedError):
        assert_zone_boundary(ZoneId.ZONE_A, tmp_path / "elsewhere", zone_map)
    # Prefix-sibling must not count as containment.
    with pytest.raises(ZoneAccessDeniedError):
        assert_zone_boundary(ZoneId.ZONE_A, tmp_path / "zone_a_evil" / "f", zone_map)
    # Windows case-insensitivity.
    if os.name == "nt":
        with pytest.raises(ZoneAccessDeniedError):
            assert_zone_boundary(ZoneId.ZONE_A, Path(str(b.root).upper()) / "f", zone_map)


def test_assert_zone_boundary_blocks_symlink_escape(
    zone_map: dict[ZoneId, ZonePaths],
) -> None:
    a, b = zone_map[ZoneId.ZONE_A], zone_map[ZoneId.ZONE_B]
    a.root.mkdir(parents=True)
    b.root.mkdir(parents=True)
    link = a.root / "link"
    try:
        link.symlink_to(b.root, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation not permitted")
    with pytest.raises(ZoneAccessDeniedError):
        assert_zone_boundary(ZoneId.ZONE_A, link / "f", zone_map)


def test_assert_no_order_keys_detects_live_trading_env() -> None:
    assert_no_order_keys({"PATH": "x", "WQB_USER": "u"})
    with pytest.raises(PolicyViolationError):
        assert_no_order_keys({"BINANCE_SECRET": "abc"})
    with pytest.raises(PolicyViolationError):
        assert_no_order_keys({"kis_app_secret": "  "})
    with pytest.raises(PolicyViolationError):
        assert_no_order_keys({"LIVE_ORDER_KEY": ""})


def test_assert_no_order_keys_uses_os_environ_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("UPBIT_ACCESS_KEY", raising=False)
    assert_no_order_keys()
    monkeypatch.setenv("UPBIT_ACCESS_KEY", "k")
    with pytest.raises(PolicyViolationError):
        assert_no_order_keys()


def test_assert_no_order_keys_scans_directory(tmp_path: Path) -> None:
    (tmp_path / "ok.env").write_text("# BINANCE_API_KEY=commented\nFOO=1\n", encoding="utf-8")
    assert_no_order_keys({}, scan_dir=tmp_path)
    (tmp_path / ".env").write_text('export BINANCE_API_KEY="abc"\n', encoding="utf-8")
    with pytest.raises(PolicyViolationError):
        assert_no_order_keys({}, scan_dir=tmp_path)
    (tmp_path / ".env").unlink()
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "UPBIT_SECRET_KEY").write_text("x", encoding="utf-8")
    with pytest.raises(PolicyViolationError):
        assert_no_order_keys({}, scan_dir=tmp_path)


def _powershell() -> str | None:
    return shutil.which("powershell") or shutil.which("pwsh")


@pytest.mark.skipif(_powershell() is None, reason="PowerShell not available")
def test_powershell_scripts_syntax_and_no_heredoc() -> None:
    ps = _powershell()
    assert ps is not None
    snippet = (
        "$errs = $null; $tok = $null; "
        "[void][System.Management.Automation.Language.Parser]::ParseFile("
        "$env:ZONE_PS_FILE, [ref]$tok, [ref]$errs); "
        "if ($errs -and $errs.Count -gt 0) { $errs | ForEach-Object { $_.ToString() }; exit 3 }"
    )
    for script in SCRIPTS:
        assert script.is_file(), script
        text = script.read_text(encoding="utf-8")
        assert "<<" not in text
        assert "&&" not in text and "||" not in text
        env = {**os.environ, "ZONE_PS_FILE": str(script), "PYTHONUTF8": "1"}
        proc = subprocess.run(
            [ps, "-NoProfile", "-NonInteractive", "-Command", snippet],
            capture_output=True,
            text=True,
            env=env,
            timeout=120,
            check=False,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr


def test_scripts_contain_required_acl_controls() -> None:
    boot = SCRIPTS[0].read_text(encoding="utf-8")
    for needle in (
        "IsInRole",
        "exit 1",
        "/inheritance:r",
        "SYSTEM:(OI)(CI)F",
        "Administrators:(OI)(CI)F",
        "(OI)(CI)M",
        "ApplyDeny",
        "AsSecureString",
        "quant_dev",
        "quant_eval",
        "wq_user",
    ):
        assert needle in boot, needle
    verify = SCRIPTS[1].read_text(encoding="utf-8")
    assert "icacls" in verify and "QuantResearch_ZoneB_Vault" in verify


def test_loading_config_does_not_touch_host(tmp_path: Path) -> None:
    override = tmp_path / "root"
    zmap = load_zone_config(CONFIG, override_root=override)
    assert_zone_boundary(ZoneId.ZONE_A, zmap[ZoneId.ZONE_A].root, zmap)
    assert_no_order_keys({})
    assert not override.exists()
    assert list(tmp_path.iterdir()) == []
