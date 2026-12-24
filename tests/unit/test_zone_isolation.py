"""Zone A/B/C isolation tests (T0_05). Never mutates host accounts or ACLs."""

from __future__ import annotations

import errno
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from core.contracts import ZoneId
from core.exceptions import PolicyViolationError, ZoneAccessDeniedError
from core.zones import (
    ZonePaths,
    assert_no_order_keys,
    assert_zone_boundary,
    load_zone_config,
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
    b = zone_map[ZoneId.ZONE_B]
    c = zone_map[ZoneId.ZONE_C]
    assert b.sealed_vault == tmp_path / "zone_b" / "sealed_vault"
    assert c.vault_dir is not None and c.sessions_dir is not None
    for p in (b.root, b.ledger_db, b.sealed_vault, b.secrets_dir, c.vault_dir, c.sessions_dir):
        assert p is not None and tmp_path in p.parents


def test_default_config_literal_yaml_defaults() -> None:
    """Production defaults are checked as literal YAML: no Path.resolve on host paths."""
    raw = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    zones = raw["zones"]
    assert zones["ZONE_B"]["sealed_vault"] == "C:/QuantResearchOS/zones/zone_b/sealed_vault"
    assert zones["ZONE_A"]["secrets_dir"] is None
    assert zones["ZONE_A"]["cache_dir"] == "C:/QuantResearchOS/zones/zone_a/cache"
    assert zones["ZONE_C"]["sessions_dir"] == "C:/QuantResearchOS/zones/zone_c/wqb_sessions"
    assert {z: e["os_account"] for z, e in zones.items()} == {
        "ZONE_A": "quant_dev",
        "ZONE_B": "quant_eval",
        "ZONE_C": "wq_user",
    }


def _tmp_config(tmp_path: Path, **patch: dict[str, Any]) -> Path:
    """A config whose roots live under tmp_path (no real host paths are ever resolved)."""
    base = (tmp_path / "zones").as_posix()
    zones: dict[str, dict[str, Any]] = {
        "ZONE_A": {
            "os_account": "quant_dev",
            "root": f"{base}/zone_a",
            "ledger_db": f"{base}/zone_a/zone_a_ledger.sqlite",
            "cache_dir": f"{base}/zone_a/cache",
            "secrets_dir": None,
        },
        "ZONE_B": {
            "os_account": "quant_eval",
            "root": f"{base}/zone_b",
            "ledger_db": f"{base}/zone_b/zone_b_ledger.sqlite",
            "sealed_vault": f"{base}/zone_b/sealed_vault",
            "secrets_dir": f"{base}/zone_b/secrets",
        },
        "ZONE_C": {
            "os_account": "wq_user",
            "root": f"{base}/zone_c",
            "ledger_db": f"{base}/zone_c/zone_c_ledger.sqlite",
            "vault_dir": f"{base}/zone_c/vault",
            "sessions_dir": f"{base}/zone_c/wqb_sessions",
        },
    }
    for zone, changes in patch.items():
        zones[zone].update(changes)
    out = tmp_path / "cfg.yaml"
    out.write_text(yaml.safe_dump({"schema_version": "1.0", "zones": zones}), encoding="utf-8")
    return out


def _prod_config_with(tmp_path: Path, old: str, new: str) -> Path:
    text = CONFIG.read_text(encoding="utf-8")
    assert old in text
    out = tmp_path / "prod_patched.yaml"
    out.write_text(text.replace(old, new, 1), encoding="utf-8")
    return out


def test_tmp_config_baseline_loads(tmp_path: Path) -> None:
    zmap = load_zone_config(_tmp_config(tmp_path))
    assert zmap[ZoneId.ZONE_B].sealed_vault == tmp_path / "zones" / "zone_b" / "sealed_vault"


def test_zone_a_secrets_dir_must_be_null(tmp_path: Path) -> None:
    bad = _prod_config_with(
        tmp_path,
        "secrets_dir: null",
        'secrets_dir: "C:/QuantResearchOS/zones/zone_a/secrets"',
    )
    with pytest.raises(PolicyViolationError):
        load_zone_config(bad, override_root=tmp_path / "ov")


def test_overlapping_roots_rejected(tmp_path: Path) -> None:
    base = (tmp_path / "zones").as_posix()
    bad = _tmp_config(tmp_path, ZONE_C={"root": f"{base}/zone_a"})
    with pytest.raises(PolicyViolationError):
        load_zone_config(bad)


@pytest.mark.parametrize("use_override", [False, True])
def test_cache_dir_parent_traversal_rejected(tmp_path: Path, use_override: bool) -> None:
    override = tmp_path / "ov" if use_override else None
    if use_override:
        bad = _prod_config_with(
            tmp_path,
            'cache_dir: "C:/QuantResearchOS/zones/zone_a/cache"',
            'cache_dir: "C:/QuantResearchOS/zones/zone_a/../../outside"',
        )
    else:
        base = (tmp_path / "zones").as_posix()
        bad = _tmp_config(tmp_path, ZONE_A={"cache_dir": f"{base}/zone_a/../../outside"})
    with pytest.raises(PolicyViolationError):
        load_zone_config(bad, override_root=override)


@pytest.mark.parametrize("use_override", [False, True])
def test_sibling_cache_dir_rejected(tmp_path: Path, use_override: bool) -> None:
    override = tmp_path / "ov" if use_override else None
    if use_override:
        bad = _prod_config_with(
            tmp_path,
            'cache_dir: "C:/QuantResearchOS/zones/zone_a/cache"',
            'cache_dir: "C:/QuantResearchOS/zones/zone_a_cache"',
        )
    else:
        base = (tmp_path / "zones").as_posix()
        bad = _tmp_config(tmp_path, ZONE_A={"cache_dir": f"{base}/zone_a_cache"})
    with pytest.raises(PolicyViolationError):
        load_zone_config(bad, override_root=override)


@pytest.mark.parametrize("use_override", [False, True])
@pytest.mark.parametrize(
    "relative", ["outside", "zones/zone_a/vault", "zones/zone_b", "zones/zone_b/../other"]
)
def test_sealed_vault_must_be_a_zone_b_child(
    tmp_path: Path, use_override: bool, relative: str
) -> None:
    override = tmp_path / "ov" if use_override else None
    config = _tmp_config(tmp_path, ZONE_B={"sealed_vault": (tmp_path / relative).as_posix()})
    with pytest.raises(PolicyViolationError, match=r"ZONE_B\.sealed_vault"):
        load_zone_config(config, override_root=override)


def test_zone_a_cannot_grant_an_outside_path(tmp_path: Path) -> None:
    config = _tmp_config(tmp_path, ZONE_A={"sealed_vault": (tmp_path / "ext_a").as_posix()})
    with pytest.raises(PolicyViolationError):
        load_zone_config(config)


def test_vault_remapped_inside_zone_b_root_with_override(tmp_path: Path) -> None:
    zmap = load_zone_config(CONFIG, override_root=tmp_path)
    b = zmap[ZoneId.ZONE_B]
    assert b.sealed_vault == tmp_path / "zone_b" / "sealed_vault"
    for zone in ZoneId:
        for path in zmap[zone].all_paths():
            assert tmp_path in path.parents or path == tmp_path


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
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314 or exc.errno == errno.EPERM:
            pytest.skip("symlink creation requires a privilege this account lacks")
        raise
    with pytest.raises(ZoneAccessDeniedError):
        assert_zone_boundary(ZoneId.ZONE_A, link / "f", zone_map)


@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows directory junctions")
@pytest.mark.parametrize("relative_path", ["zone_b/sealed_vault", "zone_a/cache", "zone_a"])
def test_override_rejects_junction_outside_root(tmp_path: Path, relative_path: str) -> None:
    import _winapi

    override = tmp_path / "override"
    outside = tmp_path / "outside"
    outside.mkdir()
    junction = override / relative_path
    junction.parent.mkdir(parents=True)
    _winapi.CreateJunction(str(outside), str(junction))
    assert junction.resolve() == outside.resolve()
    with pytest.raises(PolicyViolationError):
        load_zone_config(_tmp_config(tmp_path), override_root=override)


@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows directory junctions")
@pytest.mark.parametrize("relative_path", ["zone_a/cache", "zone_a"])
def test_boundary_rejects_post_load_junction(tmp_path: Path, relative_path: str) -> None:
    import _winapi

    override = tmp_path / "override"
    zmap = load_zone_config(_tmp_config(tmp_path), override_root=override)
    outside = tmp_path / "outside"
    outside.mkdir()
    junction = override / relative_path
    junction.parent.mkdir(parents=True)
    _winapi.CreateJunction(str(outside), str(junction))
    assert junction.resolve() == outside.resolve()
    for target in (outside / "probe", junction / "probe"):
        with pytest.raises(ZoneAccessDeniedError):
            assert_zone_boundary(ZoneId.ZONE_A, target, zmap)


@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows directory junctions")
@pytest.mark.parametrize("relative_path", ["outside", "zones/zone_a", "zones/zone_c"])
def test_boundary_rejects_redirected_sealed_vault(tmp_path: Path, relative_path: str) -> None:
    import _winapi

    zmap = load_zone_config(_tmp_config(tmp_path))
    vault = zmap[ZoneId.ZONE_B].sealed_vault
    assert vault is not None
    assert_zone_boundary(ZoneId.ZONE_B, vault / "probe", zmap)
    destination = tmp_path / relative_path
    destination.mkdir(parents=True)
    vault.parent.mkdir(parents=True)
    _winapi.CreateJunction(str(destination), str(vault))
    with pytest.raises(ZoneAccessDeniedError):
        assert_zone_boundary(ZoneId.ZONE_B, vault / "probe", zmap)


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


@pytest.mark.parametrize(
    ("name", "content", "encoding"),
    [
        (".env", "binance_api_key=abc123\n", "utf-8"),
        (".env", "binance_api_key=abc123\n", "utf-8-sig"),
        (".env.local", "KIS_APP_SECRET='abc123'\n", "utf-8-sig"),
        ("keys.yaml", "binance_api_secret: abc123\n", "utf-8"),
        ("keys.yml", "upbit_secret_key: 'abc123'\n", "utf-8-sig"),
        ("keys.json", '{"LIVE_ORDER_KEY": "abc123"}\n', "utf-8-sig"),
        ("keys.json", '{\n  "order_api_secret": "abc123",\n  "a": 1\n}\n', "utf-8"),
        ("split.json", '[{"credentials": {"BINANCE_API_KEY":\n "fixture"}}]', "utf-8-sig"),
        ("split.yml", "credentials:\n  - KIS_APP_KEY:\n      fixture\n", "utf-8-sig"),
        ("wq.ini", "[live]\nkis_app_key = abc123\n", "utf-8"),
        ("wq.cfg", "[DEFAULT]\nUPBIT_ACCESS_KEY =\n    fixture%secret\n", "utf-8"),
        ("cfg.toml", 'ORDER_API_KEY = "abc123"\n', "utf-8-sig"),
        ("nested.toml", '[[accounts]]\nBINANCE_SECRET = """\nfixture"""\n', "utf-8"),
        ("run.ps1", '$env:BINANCE_API_KEY = "abc123"\n', "utf-8-sig"),
        ("run.sh", "export UPBIT_ACCESS_KEY=abc123\n", "utf-8"),
        ("cfg.py", 'kis_app_key = "#fixture" # comment\n', "utf-8"),
        ("notes.txt", "LIVE_ORDER_SECRET=abc123\n", "utf-8"),
        ("app.conf", "BINANCE_SECRET_KEY: abc123  # inline\n", "utf-8"),
    ],
)
def test_order_key_scan_rejects_credential_formats(
    tmp_path: Path, name: str, content: str, encoding: str
) -> None:
    (tmp_path / name).write_text(content, encoding=encoding)
    with pytest.raises(PolicyViolationError):
        assert_no_order_keys({}, scan_dir=tmp_path)


@pytest.mark.parametrize(
    ("name", "content", "encoding"),
    [
        (".env", "# BINANCE_API_KEY=abc\nFOO=1\n", "utf-8-sig"),
        (".env", "BINANCE_API_KEY=\n", "utf-8-sig"),
        (".env", "WQB_REGION=KR # BINANCE_API_KEY=example\n", "utf-8"),
        ("run.sh", 'WQB_REGION="A#B" # UPBIT_ACCESS_KEY=example\n', "utf-8"),
        ("run.ps1", '$env:WQB_REGION = "A#B" # KIS_APP_KEY=example\n', "utf-8"),
        ("cfg.py", 'WQB_REGION = "A#B" # KIS_APP_KEY=example\n', "utf-8"),
        ("keys.yaml", "binance_api_secret: null\n# kis_app_key: abc\n", "utf-8"),
        ("wq.yaml", "WQB_REGION: KR # BINANCE_API_KEY=example\n", "utf-8"),
        ("wq.ini", "; kis_app_key = abc\nWQB_USER = someone\nWQB_REGION = KR\n", "utf-8"),
        ("meta.json", '{"wq_user": "u", "region": "USA", "delay": 1}\n', "utf-8-sig"),
        ("meta.toml", '[wq]\nregion = "KR" # BINANCE_API_KEY=example\n', "utf-8"),
        ("notes.txt", "BINANCE_API_KEY_DOC=see wiki\nORDER_API_KEYS_COUNT=3\n", "utf-8"),
        ("data.csv", "BINANCE_API_KEY=abc\n", "utf-8"),
    ],
)
def test_order_key_scan_accepts_benign_files(
    tmp_path: Path, name: str, content: str, encoding: str
) -> None:
    (tmp_path / name).write_text(content, encoding=encoding)
    assert_no_order_keys({}, scan_dir=tmp_path)


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("broken.json", b'{"wq_user": '),
        ("broken.yaml", b"wq_user: ["),
        ("broken.toml", b'[wq]\nregion = "KR'),
        ("broken.ini", b"[wq\nregion = KR"),
        (".env", b"\xff"),
    ],
)
def test_order_key_scan_fails_closed_on_invalid_files(
    tmp_path: Path, name: str, content: bytes
) -> None:
    (tmp_path / name).write_bytes(content)
    with pytest.raises(PolicyViolationError):
        assert_no_order_keys({}, scan_dir=tmp_path)


def test_order_key_scan_fails_closed_on_unreadable_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = tmp_path / ".env"
    item.write_text("WQB_REGION=KR\n", encoding="utf-8")
    read_text = Path.read_text

    def denied_read(path: Path, *args: Any, **kwargs: Any) -> str:
        if path == item:
            raise PermissionError(path)
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", denied_read)
    with pytest.raises(PolicyViolationError):
        assert_no_order_keys({}, scan_dir=tmp_path)


def test_order_key_scan_bom_first_line_is_detected(tmp_path: Path) -> None:
    (tmp_path / ".env").write_bytes(b"\xef\xbb\xbfBINANCE_API_KEY=abc123\nFOO=1\n")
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
    assert "icacls" in verify and "sealed_vault" in verify


def test_loading_config_does_not_touch_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    resolve = Path.resolve

    def reject_host_resolution(path: Path, strict: bool = False) -> Path:
        assert not path.as_posix().lower().startswith(("c:/quantresearchos/", "g:/"))
        return resolve(path, strict=strict)

    monkeypatch.setattr(Path, "resolve", reject_host_resolution)
    override = tmp_path / "root"
    zmap = load_zone_config(CONFIG, override_root=override)
    assert_zone_boundary(ZoneId.ZONE_A, zmap[ZoneId.ZONE_A].root, zmap)
    assert_no_order_keys({})
    assert not override.exists()
    assert list(tmp_path.iterdir()) == []


# --------------------------------------------------------------------------------------
# PowerShell behaviour tests: the real scripts run against an in-memory fake of icacls,
# Test-Path, New-Item and Get-ChildItem. Nothing touches host accounts, ACLs or disk.
# --------------------------------------------------------------------------------------

HARNESS_PS1 = r"""
# Test harness: runs the real zone scripts against an in-memory fake of icacls / Test-Path /
# Get-ChildItem / New-Item. It never touches the host filesystem, accounts or ACLs.
param([string]$Mode, [string]$Script, [string]$Scenario)
$ErrorActionPreference = "Stop"
$env:COMPUTERNAME = "HOST"
$sc = Get-Content -LiteralPath $Scenario -Raw -Encoding UTF8 | ConvertFrom-Json

$global:FxDirs = @{}
$global:FxFiles = @{}
$global:FxCalls = New-Object System.Collections.ArrayList
$global:FxBaseline = @($sc.baseline | Where-Object { $_ })
foreach ($p in $sc.dirs.PSObject.Properties) {
    $d = $p.Value
    $explicit = New-Object System.Collections.ArrayList
    foreach ($a in @($d.explicit)) { if ($a) { [void]$explicit.Add([string]$a) } }
    $raw = $null
    if ($null -ne $d.raw) { $raw = @($d.raw) }
    $global:FxDirs[$p.Name] = @{
        Parent = $d.parent; Protected = [bool]$d.protected; Explicit = $explicit
        Raw = $raw; Exit = [int]$d.exit; IsFile = [bool]$d.is_file
    }
}
foreach ($f in @($sc.files)) { if ($f) { $global:FxFiles[[string]$f] = $true } }

function Get-FxEffective {
    param([string]$Dir)
    $state = $global:FxDirs[$Dir]
    $out = New-Object System.Collections.ArrayList
    foreach ($a in $state.Explicit) { [void]$out.Add($a) }
    if (-not $state.Protected) {
        if ($state.Parent -and $global:FxDirs.ContainsKey($state.Parent)) {
            $parentAces = Get-FxEffective -Dir $state.Parent
        } else {
            $parentAces = $global:FxBaseline
        }
        foreach ($a in $parentAces) {
            $inherited = $a -replace ':(?:\(I\))?', ':(I)'
            if ($state.IsFile) { $inherited = $inherited -replace '\((?:OI|CI)\)', '' }
            [void]$out.Add($inherited)
        }
    }
    return ,$out
}

function Get-FxDescendants {
    param([string]$Dir)
    foreach ($k in @($global:FxDirs.Keys)) {
        if ($global:FxDirs[$k].Parent -ieq $Dir) {
            $k
            Get-FxDescendants -Dir $k
        }
    }
}

function Test-Path {
    param([string]$Path, [string]$LiteralPath, [string]$PathType)
    $p = $LiteralPath
    if (-not $p) { $p = $Path }
    if ($global:FxDirs.ContainsKey($p)) {
        return (-not $global:FxDirs[$p].IsFile -or $PathType -ne "Container")
    }
    if ($global:FxFiles.ContainsKey($p)) { return ($PathType -ne "Container") }
    if ($p -match '^[A-Za-z]:\\$') { return $true }
    return $false
}

function New-Item {
    param([string]$ItemType, [string]$Path, [switch]$Force)
    [void]$global:FxCalls.Add("New-Item $Path")
    $parent = Split-Path -Parent $Path
    $global:FxDirs[$Path] = @{
        Parent = $parent; Protected = $false
        Explicit = (New-Object System.Collections.ArrayList); Raw = $null; Exit = 0
    }
}

function Get-ChildItem {
    param([string]$LiteralPath, [switch]$Directory, [switch]$Recurse, [switch]$Force)
    foreach ($k in @(Get-FxDescendants -Dir $LiteralPath)) {
        $isFile = $global:FxDirs[$k].IsFile
        if (-not ($Directory -and $isFile)) {
            [pscustomobject]@{ FullName = $k; PSIsContainer = (-not $isFile) }
        }
    }
}

function ConvertTo-FxAce {
    param([string]$Spec, [bool]$Deny)
    if ($Spec -notmatch '^(?<id>.+?):(?<mods>(?:\(\w+\))*)(?<right>\w+)$') { throw "fake icacls: bad spec $Spec" }
    $id = $Matches['id']
    $mods = $Matches['mods']
    $right = $Matches['right']
    if ($id -ieq "SYSTEM") { $id = "NT AUTHORITY\SYSTEM" }
    elseif ($id -ieq "Administrators") { $id = "BUILTIN\Administrators" }
    elseif ($id -notmatch '\\') { $id = "HOST\" + $id }
    $tag = ""
    if ($Deny) { $tag = "(DENY)" }
    return ($id + ":" + $mods + $tag + "(" + $right + ")")
}

function icacls {
    $global:LASTEXITCODE = 0
    $dir = [string]$args[0]
    [void]$global:FxCalls.Add("icacls " + ($args -join " "))
    if (-not $global:FxDirs.ContainsKey($dir)) { $global:LASTEXITCODE = 2; return }
    $state = $global:FxDirs[$dir]
    if ($state.Exit -ne 0) { $global:LASTEXITCODE = $state.Exit; return }
    if ($args.Count -eq 1) {
        if ($null -ne $state.Raw) { return $state.Raw }
        $aces = Get-FxEffective -Dir $dir
        $first = $true
        foreach ($a in $aces) {
            if ($first) { "$dir $a"; $first = $false } else { "            $a" }
        }
        ""
        "Successfully processed 1 files; Failed processing 0 files"
        return
    }
    $op = [string]$args[1]
    if ($op -eq "/setowner") {
        return
    }
    if ($op -eq "/reset") {
        $targets = @($dir)
        if ($args -contains "/T") { $targets += @(Get-FxDescendants -Dir $dir) }
        foreach ($t in $targets) {
            $global:FxDirs[$t].Explicit.Clear()
            $global:FxDirs[$t].Protected = $false
        }
    } elseif ($op -eq "/inheritance:r") {
        $state.Protected = $true
    } elseif ($op -eq "/grant:r") {
        for ($i = 2; $i -lt $args.Count; $i++) {
            $ace = ConvertTo-FxAce -Spec ([string]$args[$i]) -Deny $false
            $id = $ace.Substring(0, $ace.IndexOf(":"))
            $keep = New-Object System.Collections.ArrayList
            foreach ($e in $state.Explicit) {
                if (-not ($e.StartsWith($id + ":", [System.StringComparison]::OrdinalIgnoreCase) -and $e -notmatch '\(DENY\)')) { [void]$keep.Add($e) }
            }
            [void]$keep.Add($ace)
            $state.Explicit = $keep
        }
    } elseif ($op -eq "/deny") {
        [void]$state.Explicit.Add((ConvertTo-FxAce -Spec ([string]$args[2]) -Deny $true))
    } else {
        $global:LASTEXITCODE = 87
    }
}

function Get-Acl {
    param([string]$LiteralPath)
    $owner = "BUILTIN\Administrators"
    if ($sc.owners -and $sc.owners.$LiteralPath) { $owner = $sc.owners.$LiteralPath }
    $access = @()
    if ($sc.base_access) { $access = @($sc.base_access) }
    [pscustomobject]@{ Owner = $owner; Access = $access }
}

function Write-FxState {
    foreach ($c in $global:FxCalls) { Write-Host "CALL|$c" }
    foreach ($k in @($global:FxDirs.Keys)) {
        foreach ($a in $global:FxDirs[$k].Explicit) { Write-Host "ACE|$k|$a" }
    }
}

$code = 0
if ($Mode -eq "verify") {
    $extra = @{ Recurse = [bool]$sc.recurse }
    if ($sc.computer_name) { $extra.ComputerName = $sc.computer_name }
    & $Script -BaseRoot $sc.base_root @extra
    $code = $LASTEXITCODE
} elseif ($Mode -eq "bootstrap") {
    $tok = $null; $err = $null
    $ast = [System.Management.Automation.Language.Parser]::ParseFile($Script, [ref]$tok, [ref]$err)
    $funcs = $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $true)
    foreach ($f in $funcs) { . ([scriptblock]::Create($f.Extent.Text)) }
    $ApplyDeny = [bool]$sc.apply_deny
    try {
        foreach ($act in @($sc.actions)) {
            if ($act.op -eq "set_acl") {
                Set-ZoneAcl -Dir $act.dir -Account $act.account -OtherAccounts @($act.others)
            } elseif ($act.op -eq "zone_dirs") {
                $BaseRoot = $sc.base_root
                $layout = $ast.Find({ param($n) $n -is [System.Management.Automation.Language.AssignmentStatementAst] -and $n.Left.Extent.Text -eq '$zones' }, $true)
                . ([scriptblock]::Create($layout.Extent.Text))
                $tree = $funcs | Where-Object { $_.Name -eq "Set-ZoneTree" }
                $loop = $tree.Find({ param($n) $n -is [System.Management.Automation.Language.ForEachStatementAst] }, $true)
                . ([scriptblock]::Create($loop.Extent.Text))
            }
        }
    } catch {
        Write-Host "ERROR|$($_.Exception.Message)"
        $code = 1
    }
    if ($code -eq 0 -and $sc.verify_after) {
        $verify = Join-Path (Split-Path -Parent $Script) "verify_zone_acl.ps1"
        & $verify -BaseRoot $sc.base_root -Recurse
        $code = $LASTEXITCODE
    }
}
Write-FxState
exit $code
"""

FX_BASE = "C:\\FxZones"
FX_VAULT = f"{FX_BASE}\\zone_b\\sealed_vault"
SYSTEM_ACE = "NT AUTHORITY\\SYSTEM:(OI)(CI)(F)"
ADMIN_ACE = "BUILTIN\\Administrators:(OI)(CI)(F)"
ZONE_OWNERS = {"zone_a": "quant_dev", "zone_b": "quant_eval", "zone_c": "wq_user"}
TRAILER = ["", "Successfully processed 1 files; Failed processing 0 files"]


def _owner_ace(owner: str) -> str:
    return f"HOST\\{owner}:(OI)(CI)(M)"


def _fx_dirs() -> dict[str, str]:
    return {
        "zone_a": f"{FX_BASE}\\zone_a",
        "zone_b": f"{FX_BASE}\\zone_b",
        "zone_c": f"{FX_BASE}\\zone_c",
        "vault": FX_VAULT,
    }


def _good_raw(path: str, owner: str, replace: list[str] | None = None) -> list[str]:
    aces = replace if replace is not None else [SYSTEM_ACE, ADMIN_ACE, _owner_ace(owner)]
    lines = [f"{path} {aces[0]}"] + [f"            {a}" for a in aces[1:]]
    return lines + TRAILER


def _verify_scenario(overrides: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    dirs: dict[str, dict[str, Any]] = {}
    owners = {**ZONE_OWNERS, "vault": "quant_eval"}
    for key, path in _fx_dirs().items():
        dirs[path] = {"raw": _good_raw(path, owners[key]), "exit": 0}
    dirs[FX_VAULT]["parent"] = _fx_dirs()["zone_b"]
    for path, change in (overrides or {}).items():
        dirs.setdefault(path, {"exit": 0}).update(change)
    return {
        "dirs": dirs,
        "files": [],
        "baseline": [],
        "base_root": FX_BASE,
        "recurse": False,
    }


def _run_ps(
    tmp_path: Path, mode: str, script: Path, scenario: dict[str, Any]
) -> tuple[int, list[str]]:
    ps = _powershell()
    assert ps is not None
    harness = tmp_path / "harness.ps1"
    harness.write_text(HARNESS_PS1, encoding="utf-8-sig")
    scen = tmp_path / "scenario.json"
    scen.write_text(json.dumps(scenario), encoding="utf-8")
    proc = subprocess.run(
        [
            ps,
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(harness),
            "-Mode",
            mode,
            "-Script",
            str(script),
            "-Scenario",
            str(scen),
        ],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        env={**os.environ, "PYTHONUTF8": "1"},
        timeout=180,
        check=False,
    )
    out = (proc.stdout + proc.stderr).splitlines()
    return proc.returncode, out


needs_ps = pytest.mark.skipif(_powershell() is None, reason="PowerShell not available")
VERIFY = SCRIPTS[1]
BOOTSTRAP = SCRIPTS[0]


@needs_ps
def test_verify_baseline_passes(tmp_path: Path) -> None:
    code, out = _run_ps(tmp_path, "verify", VERIFY, _verify_scenario())
    assert code == 0, out


@needs_ps
@pytest.mark.parametrize(
    ("summary", "accepted"),
    [
        ("1 파일을 처리했으며 0 파일은 처리하지 못했습니다.", True),
        ("1 \ufffd\ufffd\ufffd ó\ufffd\ufffd 0 \ufffd\ufffd.", False),
        ("??? 1 ??? 0", False),
        ("1 0", False),
        ("", False),
        ("1 파일을 처리했으며 1 파일은 처리하지 못했습니다.", False),
        ("0 파일을 처리했으며 1 파일은 처리하지 못했습니다.", False),
        ("HOST\\intruder1:(OI)(CI)(RX) 0", False),
    ],
)
def test_verify_accepts_only_a_clean_summary_in_any_language(
    tmp_path: Path, summary: str, accepted: bool
) -> None:
    scenario = _verify_scenario()
    for item in scenario["dirs"].values():
        item["raw"] = [*item["raw"][:-1], summary]
    code, out = _run_ps(tmp_path, "verify", VERIFY, scenario)
    assert (code == 0) is accepted, out


@needs_ps
@pytest.mark.parametrize(
    "lines",
    [
        ["??? 1 ??? 0", *TRAILER],  # An unreadable extra line is not a second summary.
        [*TRAILER, *TRAILER],
        [TRAILER[-1]],  # No blank line before it.
    ],
)
def test_verify_accepts_one_summary_at_the_end_only(tmp_path: Path, lines: list[str]) -> None:
    scenario = _verify_scenario()
    zone_a = scenario["dirs"][_fx_dirs()["zone_a"]]
    zone_a["raw"] = [*zone_a["raw"][: -len(TRAILER)], *lines]
    code, out = _run_ps(tmp_path, "verify", VERIFY, scenario)
    assert code == 1, out


@needs_ps
def test_verify_reads_the_real_icacls_summary_of_this_windows(tmp_path: Path) -> None:
    base = tmp_path / "base"
    for name in ("zone_a", "zone_b", "zone_c", "zone_b/sealed_vault"):
        (base / name).mkdir(parents=True)
    ps = _powershell()
    assert ps is not None
    proc = subprocess.run(
        [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(VERIFY)]
        + ["-BaseRoot", str(base)],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
        check=False,
    )
    # An ordinary directory must fail, but only because of its entries, which contain ":(".
    assert proc.returncode == 1
    assert "no verifiable icacls summary" not in proc.stdout
    unreadable = [x for x in proc.stdout.splitlines() if "unverifiable icacls output" in x]
    assert all(":(" in x for x in unreadable), unreadable


@needs_ps
def test_verify_uses_explicit_computer_name(tmp_path: Path) -> None:
    scenario = _verify_scenario()
    for item in scenario["dirs"].values():
        item["raw"] = [line.replace("HOST\\", "RESEARCHPC\\") for line in item["raw"]]
    scenario["computer_name"] = "RESEARCHPC"
    code, out = _run_ps(tmp_path, "verify", VERIFY, scenario)
    assert code == 0, out


@needs_ps
@pytest.mark.parametrize(
    ("case", "target", "change"),
    [
        ("unexpected_output", "zone_a", {"raw": ["unexpected output"]}),
        ("empty_output", "zone_a", {"raw": []}),
        ("icacls_failure", "zone_b", {"exit": 5}),
        (
            "foreignOnly",
            "zone_a",
            {"aces": [SYSTEM_ACE, ADMIN_ACE, r"OTHERDOMAIN\quant_dev:(OI)(CI)(M)"]},
        ),
        (
            "foreignExtra",
            "zone_a",
            {
                "aces": [
                    SYSTEM_ACE,
                    ADMIN_ACE,
                    _owner_ace("quant_dev"),
                    r"OTHERDOMAIN\quant_dev:(OI)(CI)(M)",
                ]
            },
        ),
        (
            "malformed",
            "zone_a",
            {"aces": [SYSTEM_ACE, ADMIN_ACE, _owner_ace("quant_dev"), "Everyone:(DENY)(junk)"]},
        ),
        (
            "malformed2",
            "zone_a",
            {"aces": [SYSTEM_ACE, ADMIN_ACE, r"HOST\quant_dev:(CI,M,OI)"]},
        ),
        (
            "denyEveryone",
            "zone_a",
            {"aces": [SYSTEM_ACE, ADMIN_ACE, _owner_ace("quant_dev"), "Everyone:(DENY)(F)"]},
        ),
        (
            "denyUsers",
            "zone_a",
            {
                "aces": [
                    SYSTEM_ACE,
                    ADMIN_ACE,
                    _owner_ace("quant_dev"),
                    r"BUILTIN\Users:(DENY)(M)",
                ]
            },
        ),
        (
            "denyForeign",
            "zone_a",
            {
                "aces": [
                    SYSTEM_ACE,
                    ADMIN_ACE,
                    _owner_ace("quant_dev"),
                    r"OTHERDOMAIN\quant_eval:(N)",
                ]
            },
        ),
        (
            "denyMissingRight",
            "zone_a",
            {
                "aces": [
                    SYSTEM_ACE,
                    ADMIN_ACE,
                    _owner_ace("quant_dev"),
                    r"HOST\quant_eval:(DENY)",
                ]
            },
        ),
        (
            "everyone_allow_on_a",
            "zone_a",
            {"aces": [SYSTEM_ACE, ADMIN_ACE, _owner_ace("quant_dev"), "Everyone:(OI)(CI)(M)"]},
        ),
        (
            "quant_eval_allow_on_c",
            "zone_c",
            {
                "aces": [
                    SYSTEM_ACE,
                    ADMIN_ACE,
                    _owner_ace("wq_user"),
                    "HOST\\quant_eval:(OI)(CI)(M)",
                ]
            },
        ),
        (
            "inherited_on_root",
            "zone_a",
            {
                "aces": [
                    SYSTEM_ACE,
                    ADMIN_ACE,
                    _owner_ace("quant_dev"),
                    "BUILTIN\\Users:(I)(OI)(CI)(RX)",
                ]
            },
        ),
        ("missing_owner_grant", "zone_b", {"aces": [SYSTEM_ACE, ADMIN_ACE]}),
        (
            "owner_wrong_rights",
            "zone_c",
            {"aces": [SYSTEM_ACE, ADMIN_ACE, "HOST\\wq_user:(OI)(CI)(F)"]},
        ),
        (
            "owner_missing_propagation",
            "zone_c",
            {"aces": [SYSTEM_ACE, ADMIN_ACE, "HOST\\wq_user:(M)"]},
        ),
        (
            "deny_on_owner",
            "zone_a",
            {
                "aces": [
                    SYSTEM_ACE,
                    ADMIN_ACE,
                    _owner_ace("quant_dev"),
                    "HOST\\quant_dev:(OI)(CI)(DENY)(F)",
                ]
            },
        ),
        (
            "vault_grants_quant_dev",
            "vault",
            {
                "aces": [
                    SYSTEM_ACE,
                    ADMIN_ACE,
                    _owner_ace("quant_eval"),
                    "HOST\\quant_dev:(OI)(CI)(M)",
                ]
            },
        ),
    ],
)
def test_verify_fails_closed(
    tmp_path: Path, case: str, target: str, change: dict[str, Any]
) -> None:
    path = _fx_dirs()[target]
    owner = {**ZONE_OWNERS, "vault": "quant_eval"}[target]
    entry = dict(change)
    if "aces" in entry:
        entry["raw"] = _good_raw(path, owner, entry.pop("aces"))
    scenario = _verify_scenario({path: entry})
    code, out = _run_ps(tmp_path, "verify", VERIFY, scenario)
    assert code == 1, (case, out)
    assert any(line.startswith("FAIL:") for line in out), (case, out)


@needs_ps
@pytest.mark.parametrize(
    "deny_ace", ["HOST\\quant_eval:(OI)(CI)(DENY)(F)", "HOST\\wq_user:(OI)(CI)(N)"]
)
def test_verify_accepts_explicit_cross_zone_deny(tmp_path: Path, deny_ace: str) -> None:
    path = _fx_dirs()["zone_a"]
    aces = [SYSTEM_ACE, ADMIN_ACE, _owner_ace("quant_dev"), deny_ace]
    scenario = _verify_scenario({path: {"raw": _good_raw(path, "quant_dev", aces)}})
    code, out = _run_ps(tmp_path, "verify", VERIFY, scenario)
    assert code == 0, out


@needs_ps
@pytest.mark.parametrize("recurse", [False, True])
@pytest.mark.parametrize("inheritable", [False, True])
def test_sealed_directory_must_pass_on_inherited_grants(
    tmp_path: Path, recurse: bool, inheritable: bool
) -> None:
    owner = r"HOST\quant_eval:(I)(OI)(CI)(M)" if inheritable else r"HOST\quant_eval:(I)(M)"
    raw = _good_raw(FX_VAULT, "quant_eval", [SYSTEM_ACE, ADMIN_ACE, owner])
    scenario = _verify_scenario({FX_VAULT: {"raw": raw}})
    scenario["recurse"] = recurse
    code, out = _run_ps(tmp_path, "verify", VERIFY, scenario)
    assert code == (0 if inheritable else 1), out
    assert out.count(f"CALL|icacls {FX_VAULT}") == 1


@needs_ps
def test_verify_requires_sealed_vault_and_directories(tmp_path: Path) -> None:
    # Missing vault must fail (never warn and exit 0).
    scenario = _verify_scenario()
    del scenario["dirs"][FX_VAULT]
    code, out = _run_ps(tmp_path, "verify", VERIFY, scenario)
    assert code == 1 and any("missing or not a directory" in line for line in out), out
    # Vault present only as a file.
    scenario = _verify_scenario()
    del scenario["dirs"][FX_VAULT]
    scenario["files"] = [FX_VAULT]
    code, out = _run_ps(tmp_path, "verify", VERIFY, scenario)
    assert code == 1, out
    # A zone directory that is a file.
    scenario = _verify_scenario()
    del scenario["dirs"][f"{FX_BASE}\\zone_b"]
    scenario["files"] = [f"{FX_BASE}\\zone_b"]
    code, out = _run_ps(tmp_path, "verify", VERIFY, scenario)
    assert code == 1, out


@needs_ps
def test_verify_recurse_rejects_unexpected_child_grant(tmp_path: Path) -> None:
    child = f"{FX_BASE}\\zone_a\\cache"
    scenario = _verify_scenario(
        {
            child: {
                "parent": f"{FX_BASE}\\zone_a",
                "raw": [f"{child} Everyone:(OI)(CI)(M)", *TRAILER],
            }
        }
    )
    scenario["recurse"] = True
    code, out = _run_ps(tmp_path, "verify", VERIFY, scenario)
    assert code == 1, out
    # The same scenario without -Recurse only inspects the roots.
    scenario["recurse"] = False
    code, out = _run_ps(tmp_path, "verify", VERIFY, scenario)
    assert code == 0, out


@needs_ps
@pytest.mark.parametrize("case", ["control", "childFull", "childOnlySys", "fileAllow"])
def test_verify_recurse_checks_complete_acls_for_dirs_and_files(tmp_path: Path, case: str) -> None:
    root = _fx_dirs()["zone_a"]
    child = f"{root}\\cache"
    ledger = f"{root}\\zone_a_ledger.sqlite"
    dir_aces = [
        r"NT AUTHORITY\SYSTEM:(I)(OI)(CI)(F)",
        r"BUILTIN\Administrators:(I)(OI)(CI)(F)",
        r"HOST\quant_dev:(I)(OI)(CI)(M)",
        r"HOST\quant_eval:(I)(OI)(CI)(DENY)(F)",
    ]
    file_aces = [r"SYSTEM:(I)(F)", r"Administrators:(I)(F)", r"HOST\quant_dev:(I)(M)"]
    if case == "childFull":
        dir_aces[2] = r"HOST\quant_dev:(I)(OI)(CI)(F)"
    elif case == "childOnlySys":
        dir_aces = dir_aces[:1]
    elif case == "fileAllow":
        file_aces.append("Everyone:(M)")
    scenario = _verify_scenario(
        {
            child: {"parent": root, "raw": _good_raw(child, "quant_dev", dir_aces)},
            ledger: {
                "parent": root,
                "is_file": True,
                "raw": _good_raw(ledger, "quant_dev", file_aces),
            },
        }
    )
    scenario["recurse"] = True
    code, out = _run_ps(tmp_path, "verify", VERIFY, scenario)
    assert code == (0 if case == "control" else 1), out
    if case == "control":
        assert f"CALL|icacls {child}" in out
        assert f"CALL|icacls {ledger}" in out


@needs_ps
@pytest.mark.parametrize(
    ("key", "owner", "accepted"),
    [
        ("zone_b", r"HOST\quant_eval", True),
        ("zone_b", r"NT AUTHORITY\SYSTEM", True),
        ("zone_b", r"HOST\quant_dev", False),
        ("zone_b", "O:S-1-5-21-1-2-3-1001", False),
        ("base", r"HOST\quant_dev", False),
    ],
)
def test_verify_rejects_foreign_owners(
    tmp_path: Path, key: str, owner: str, accepted: bool
) -> None:
    """An owner can rewrite the ACL, whatever the ACL currently says."""
    scenario = _verify_scenario()
    scenario["owners"] = {{**_fx_dirs(), "base": FX_BASE}[key]: owner}
    code, out = _run_ps(tmp_path, "verify", VERIFY, scenario)
    assert code == (0 if accepted else 1), out
    assert accepted or any("unexpected owner" in line for line in out), out


@needs_ps
@pytest.mark.parametrize(
    ("identity", "rights", "propagation", "accepted"),
    [
        (r"BUILTIN\Users", 0x1200A9, 0, True),
        (r"NT AUTHORITY\Authenticated Users", 0x1301BF, 0, False),
        (r"NT AUTHORITY\Authenticated Users", 0x10000000, 2, True),
        (r"BUILTIN\Administrators", 0x1F01FF, 0, True),
    ],
)
def test_verify_rejects_a_replaceable_zone_parent(
    tmp_path: Path, identity: str, rights: int, propagation: int, accepted: bool
) -> None:
    scenario = _verify_scenario()
    scenario["base_access"] = [
        {
            "IdentityReference": identity,
            "FileSystemRights": rights,
            "PropagationFlags": propagation,
            "AccessControlType": "Allow",
        }
    ]
    code, out = _run_ps(tmp_path, "verify", VERIFY, scenario)
    assert code == (0 if accepted else 1), out


def _bootstrap_state() -> dict[str, Any]:
    a = f"{FX_BASE}\\zone_a"
    child = f"{a}\\cache"
    grand = f"{child}\\nested"
    return {
        "dirs": {
            FX_BASE: {"parent": None, "protected": False, "explicit": []},
            # Existing zone dir with a stale explicit Everyone grant.
            a: {
                "parent": FX_BASE,
                "protected": True,
                "explicit": ["Everyone:(OI)(CI)(M)", "HOST\\quant_dev:(OI)(CI)(M)"],
            },
            # Existing child directory with its own protected ACL and an Everyone grant.
            child: {"parent": a, "protected": True, "explicit": ["Everyone:(OI)(CI)(M)"]},
            grand: {"parent": child, "protected": True, "explicit": ["BUILTIN\\Users:(OI)(CI)(M)"]},
        },
        "files": [],
        "baseline": ["BUILTIN\\Users:(OI)(CI)(RX)"],
        "base_root": FX_BASE,
        "apply_deny": False,
        "verify_after": False,
        "actions": [
            {"op": "set_acl", "dir": a, "account": "quant_dev", "others": ["quant_eval", "wq_user"]}
        ],
    }


def _acl_lines(out: list[str]) -> list[str]:
    return [line for line in out if line.startswith("ACE|")]


@needs_ps
def test_bootstrap_rerun_strips_stale_grants_and_protected_children(tmp_path: Path) -> None:
    state = _bootstrap_state()
    # Sanity: the pre-existing state really is rejected by the verifier.
    pre = _bootstrap_state()
    for other in ("zone_b", "zone_c"):
        path = f"{FX_BASE}\\{other}"
        pre["dirs"][path] = {
            "parent": FX_BASE,
            "protected": True,
            "explicit": [SYSTEM_ACE, ADMIN_ACE, _owner_ace(ZONE_OWNERS[other])],
        }
    pre["dirs"][FX_VAULT] = {"parent": _fx_dirs()["zone_b"], "protected": False}
    pre["actions"] = []
    pre["verify_after"] = True
    code, out = _run_ps(tmp_path, "bootstrap", BOOTSTRAP, pre)
    assert code == 1, out

    pre["actions"] = state["actions"]
    code, out = _run_ps(tmp_path, "bootstrap", BOOTSTRAP, pre)
    assert code == 0, out
    aces = _acl_lines(out)
    assert not any("Everyone" in line or "Users" in line for line in aces), aces
    calls = [line for line in out if line.startswith("CALL|")]
    assert any("/reset" in c and "/T" in c and "/L" in c for c in calls), calls
    assert "/setowner" in calls[0] and "/T" in calls[0], calls
    assert any("/inheritance:r" in c for c in calls), calls
    assert any("/grant:r" in c and "quant_dev:(OI)(CI)M" in c for c in calls), calls


@needs_ps
def test_bootstrap_apply_deny_writes_explicit_cross_zone_denies(tmp_path: Path) -> None:
    state = _bootstrap_state()
    state["apply_deny"] = True
    code, out = _run_ps(tmp_path, "bootstrap", BOOTSTRAP, state)
    assert code == 0, out
    denies = [line for line in out if line.startswith("ACE|") and "(DENY)" in line]
    assert len(denies) == 2, denies


@needs_ps
def test_bootstrap_requires_vault_and_directories(tmp_path: Path) -> None:
    state = _bootstrap_state()
    state["files"] = [FX_VAULT]
    state["actions"] = [{"op": "zone_dirs"}]
    code, out = _run_ps(tmp_path, "bootstrap", BOOTSTRAP, state)
    assert code == 1 and any("not a directory" in line for line in out), out
    # Zone path that is a file is never ACL'd.
    state = _bootstrap_state()
    zone_file = f"{FX_BASE}\\zone_b"
    state["files"] = [zone_file]
    state["actions"] = [{"op": "set_acl", "dir": zone_file, "account": "quant_eval", "others": []}]
    code, out = _run_ps(tmp_path, "bootstrap", BOOTSTRAP, state)
    assert code == 1, out
    assert not any(line.startswith("CALL|icacls") for line in out), out


@needs_ps
def test_bootstrap_adds_sealed_directory_once_to_existing_zones(tmp_path: Path) -> None:
    state = _bootstrap_state()
    zone_b = _fx_dirs()["zone_b"]
    state["dirs"][zone_b] = {"parent": FX_BASE, "protected": True}
    state["dirs"][f"{zone_b}\\secrets"] = {"parent": zone_b}
    state["dirs"][_fx_dirs()["zone_c"]] = {"parent": FX_BASE, "protected": True}
    state["actions"] = [{"op": "zone_dirs"}, {"op": "zone_dirs"}]
    state["verify_after"] = True
    code, out = _run_ps(tmp_path, "bootstrap", BOOTSTRAP, state)
    assert code == 0, out
    assert out.count(f"CALL|New-Item {FX_VAULT}") == 1
    assert out.count(f"CALL|icacls {FX_VAULT}") == 1
    assert f"CALL|New-Item {zone_b}\\secrets" not in out


@needs_ps
@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (None, ""),
        ("zones/zone_a/cache", ""),
        ("zones/zone_b/sealed_vault", ""),
        ("link:zones/zone_b/sealed_vault", "junction"),
        ("notes.txt", "unexpected content"),
        ("zones/zone_d", "unexpected content"),
        ("link:zones", "junction"),
        ("link:zones/zone_b", "junction"),
        ("link:zones/zone_a/cache/deep", "junction"),
        ("hard:zones/zone_a/cache/file", "hard-linked"),
    ],
)
def test_bootstrap_touches_only_dedicated_directories(
    tmp_path: Path, extra: str | None, message: str
) -> None:
    base = tmp_path / "QuantResearchOS"
    if extra and extra.startswith("link:"):
        link, target = base / extra[5:], tmp_path / "shared"
        target.mkdir()
        link.parent.mkdir(parents=True)
        subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(link), str(target)], check=True)
    elif extra and extra.startswith("hard:"):
        outside, inside = tmp_path / "outside", base / extra[5:]
        outside.write_text("x", encoding="utf-8")
        inside.parent.mkdir(parents=True)
        inside.hardlink_to(outside)
    elif extra:
        (base / extra).mkdir(parents=True)
    ps = _powershell()
    assert ps is not None
    command = (
        "$ErrorActionPreference = 'Stop'; $t = $null; $e = $null; "
        "$ast = [System.Management.Automation.Language.Parser]::ParseFile("
        f"'{BOOTSTRAP}', [ref]$t, [ref]$e); "
        "$ast.FindAll({ $args[0] -is [System.Management.Automation.Language.FunctionDefinitionAst] "
        "-and $args[0].Name -eq 'Assert-DedicatedTree' }, $false) "
        "| ForEach-Object { Invoke-Expression $_.Extent.Text }; "
        f"$BaseRoot = '{base}\\zones'; "
        "$zones = @(@{ Name = 'zone_a' }, @{ Name = 'zone_b' }, @{ Name = 'zone_c' }); "
        "try { Assert-DedicatedTree; 'accepted' } "
        "catch { ($_.Exception.Message -split ':')[0] }"
    )
    proc = subprocess.run(
        [ps, "-NoProfile", "-Command", command],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert (message or "accepted") in proc.stdout, proc.stdout + proc.stderr


def test_bootstrap_checks_everything_before_changing_anything() -> None:
    boot = BOOTSTRAP.read_text(encoding="utf-8")
    assert "[string]$BaseRoot" not in boot
    flow = boot[boot.index("function Invoke-ZoneBootstrap") :]
    steps = [
        "Ensure-ZoneAccount",
        "Disable-LocalUser",
        "Assert-NoZoneProcess",
        "Set-ZoneTree",
        "finally",
        "Enable-LocalUser",
        "Assert-DedicatedTree",
        "Protect-ZoneBase",
        "Set-ZoneAcl",
    ]
    # Accounts the operator had disabled stay disabled.
    assert "Where-Object { $_.Enabled }" in flow and "Enable-LocalUser -SID $user.SID" in flow
    assert [flow.index(s) for s in steps] == sorted(flow.index(s) for s in steps)


def test_scripts_make_vault_required_and_reset_children() -> None:
    boot = BOOTSTRAP.read_text(encoding="utf-8")
    flow = boot[boot.index("function Invoke-ZoneBootstrap") :]
    assert flow.index("Protect-ZoneBase") < flow.index("Set-ZoneAcl")
    assert "/reset" in boot and "-PathType Container" in boot
    assert "Write-Warning" not in boot
    verify = VERIFY.read_text(encoding="utf-8")
    assert "Write-Warning" not in verify and "optional" not in verify.lower()
    assert "-PathType Container" in verify
