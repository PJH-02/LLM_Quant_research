"""Zone A/B/C path model and boundary enforcement (T0_05).

Pure path logic: nothing here creates directories, accounts or ACLs.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from core.contracts import ZoneId
from core.exceptions import PolicyViolationError, ZoneAccessDeniedError

__all__ = [
    "FORBIDDEN_ORDER_KEYS",
    "ZonePaths",
    "assert_no_order_keys",
    "assert_zone_boundary",
    "load_zone_config",
    "resolve_zone_paths",
]

FORBIDDEN_ORDER_KEYS: frozenset[str] = frozenset(
    {
        "BINANCE_API_KEY",
        "BINANCE_API_SECRET",
        "BINANCE_SECRET",
        "BINANCE_SECRET_KEY",
        "UPBIT_ACCESS_KEY",
        "UPBIT_SECRET_KEY",
        "UPBIT_API_KEY",
        "KIS_APP_KEY",
        "KIS_APP_SECRET",
        "LIVE_ORDER_KEY",
        "LIVE_ORDER_SECRET",
        "ORDER_API_KEY",
        "ORDER_API_SECRET",
    }
)

_PATH_FIELDS = ("cache_dir", "secrets_dir", "sealed_vault", "vault_dir", "sessions_dir")
_REPO_ROOT = Path(__file__).resolve().parents[1]
_DEFAULT_CONFIG = _REPO_ROOT / "policies" / "zones.yaml"
_OVERRIDE_DIRS = {
    ZoneId.ZONE_A: "zone_a",
    ZoneId.ZONE_B: "zone_b",
    ZoneId.ZONE_C: "zone_c",
}


@dataclass(frozen=True)
class ZonePaths:
    zone: ZoneId
    os_account: str
    root: Path
    ledger_db: Path
    cache_dir: Path | None
    secrets_dir: Path | None
    sealed_vault: Path | None = None
    vault_dir: Path | None = None
    sessions_dir: Path | None = None

    def all_paths(self) -> list[Path]:
        candidates = (
            self.root,
            self.ledger_db,
            self.cache_dir,
            self.secrets_dir,
            self.sealed_vault,
            self.vault_dir,
            self.sessions_dir,
        )
        return [p for p in candidates if p is not None]


def _norm(path: Path) -> str:
    """Absolute, symlink-resolved, case-normalised string form of a path."""
    return os.path.normcase(os.path.abspath(Path(os.path.abspath(path)).resolve(strict=False)))


def _lex(path: Path) -> str:
    """Absolute, purely lexical, case-normalised path (never touches the filesystem)."""
    return os.path.normcase(os.path.abspath(os.path.normpath(str(path))))


def _is_within(child: str, parent: str) -> bool:
    try:
        return os.path.commonpath([child, parent]) == parent
    except ValueError:  # different drives
        return False


def _opt_path(value: Any, field: str, zone: str) -> Path | None:
    if value is None:
        return None
    return _checked_path(value, field, zone)


def _checked_path(value: Any, field: str, zone: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise PolicyViolationError(f"{zone}.{field} must be a non-empty string or null")
    if ".." in re.split(r"[\\/]", value):
        raise PolicyViolationError(f"{zone}.{field} must not contain '..' segments: {value}")
    return Path(value)


def _require_str(entry: Mapping[str, Any], key: str, zone: str) -> str:
    value = entry.get(key)
    if not isinstance(value, str) or not value.strip():
        raise PolicyViolationError(f"{zone}.{key} is required")
    return value


def _remap(
    path: Path | None, old_root: Path, new_root: Path, zone: ZoneId, field: str
) -> Path | None:
    """Move a child path from ``old_root`` to ``new_root``; it can never leave ``new_root``."""
    if path is None:
        return None
    try:
        rel = Path(os.path.normpath(str(path))).relative_to(Path(os.path.normpath(str(old_root))))
    except ValueError:
        if zone is ZoneId.ZONE_B and field == "sealed_vault":
            return new_root / "sealed_vault"
        raise PolicyViolationError(f"{zone.value}.{field} escapes its zone root: {path}") from None
    return new_root / rel


_CHILD_FIELDS = ("ledger_db", *_PATH_FIELDS)


def _validate_zone_set(zmap: dict[ZoneId, ZonePaths], norm: Callable[[Path], str]) -> None:
    norm_ledgers = {norm(p.ledger_db) for p in zmap.values()}
    if len(norm_ledgers) != len(zmap):
        raise PolicyViolationError("zone ledger_db paths must be distinct")
    norm_roots = {z: norm(p.root) for z, p in zmap.items()}
    zones = list(ZoneId)
    for i, first in enumerate(zones):
        for second in zones[i + 1 :]:
            if _is_within(norm_roots[first], norm_roots[second]) or _is_within(
                norm_roots[second], norm_roots[first]
            ):
                raise PolicyViolationError(
                    f"zone roots must be distinct and non-nested: {first.value}, {second.value}"
                )
    accounts = {p.os_account.lower() for p in zmap.values()}
    if len(accounts) != len(zmap):
        raise PolicyViolationError("zone os_account values must be distinct")

    for zone, paths in zmap.items():
        for field in _CHILD_FIELDS:
            child = getattr(paths, field)
            if child is None:
                continue
            inside = _is_within(norm(child), norm_roots[zone])
            if inside:
                continue
            if zone is ZoneId.ZONE_B and field == "sealed_vault":
                _validate_external_vault(zmap, child, norm)
                continue
            raise PolicyViolationError(f"{zone.value}.{field} escapes its zone root: {child}")


def _validate_external_vault(
    zmap: dict[ZoneId, ZonePaths], vault: Path, norm: Callable[[Path], str]
) -> None:
    """The one external grant: Zone B's sealed vault may not overlap any other zone path."""
    if not vault.is_absolute():
        raise PolicyViolationError(f"ZONE_B.sealed_vault must be absolute: {vault}")
    vault_n = norm(vault)
    for zone, paths in zmap.items():
        for other in paths.all_paths():
            if other is vault:
                continue
            other_n = norm(other)
            if _is_within(vault_n, other_n) or _is_within(other_n, vault_n):
                raise PolicyViolationError(
                    f"ZONE_B.sealed_vault overlaps {zone.value} path: {other}"
                )


def load_zone_config(
    config_path: Path, override_root: Path | None = None
) -> dict[ZoneId, ZonePaths]:
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("zones"), dict):
        raise PolicyViolationError(f"invalid zone config: {config_path}")
    zones_raw: dict[str, Any] = raw["zones"]
    unknown = set(zones_raw) - {z.value for z in ZoneId}
    missing = {z.value for z in ZoneId} - set(zones_raw)
    if unknown or missing:
        raise PolicyViolationError(
            f"zone config must define exactly ZONE_A/B/C (unknown={sorted(unknown)}, "
            f"missing={sorted(missing)})"
        )

    original: dict[ZoneId, ZonePaths] = {}
    for zone in ZoneId:
        entry = zones_raw[zone.value]
        if not isinstance(entry, dict):
            raise PolicyViolationError(f"{zone.value} entry must be a mapping")
        if zone is ZoneId.ZONE_A and entry.get("secrets_dir") is not None:
            raise PolicyViolationError("ZONE_A.secrets_dir must be null")
        root = _checked_path(_require_str(entry, "root", zone.value), "root", zone.value)
        ledger = _checked_path(
            _require_str(entry, "ledger_db", zone.value), "ledger_db", zone.value
        )
        opt = {f: _opt_path(entry.get(f), f, zone.value) for f in _PATH_FIELDS}
        if override_root is None and not root.is_absolute():
            raise PolicyViolationError(f"{zone.value}.root must be absolute: {root}")
        original[zone] = ZonePaths(
            zone=zone,
            os_account=_require_str(entry, "os_account", zone.value),
            root=root,
            ledger_db=ledger,
            **opt,
        )

    if override_root is None:
        _validate_zone_set(original, _norm)
        return original

    # Validate the declared layout lexically (no host filesystem lookups), then remap.
    _validate_zone_set(original, _lex)
    result: dict[ZoneId, ZonePaths] = {}
    for zone, paths in original.items():
        new_root = override_root / _OVERRIDE_DIRS[zone]
        remapped = {
            f: _remap(getattr(paths, f), paths.root, new_root, zone, f) for f in _PATH_FIELDS
        }
        result[zone] = ZonePaths(
            zone=zone,
            os_account=paths.os_account,
            root=new_root,
            ledger_db=new_root / paths.ledger_db.name,
            **remapped,
        )
    _validate_zone_set(result, _norm)
    return result


def resolve_zone_paths(
    zone: ZoneId, config_path: Path | None = None, override_root: Path | None = None
) -> ZonePaths:
    path = config_path if config_path is not None else _DEFAULT_CONFIG
    return load_zone_config(path, override_root)[zone]


def assert_zone_boundary(
    actor_zone: ZoneId, target_path: Path, zone_map: dict[ZoneId, ZonePaths]
) -> None:
    target = _norm(Path(target_path))
    for zone, paths in zone_map.items():
        if zone is actor_zone:
            continue
        for protected in paths.all_paths():
            if _is_within(target, _norm(protected)):
                raise ZoneAccessDeniedError(
                    f"{actor_zone.value} may not access {zone.value} path: {target_path}"
                )
    own = zone_map.get(actor_zone)
    if own is None:
        raise ZoneAccessDeniedError(f"unknown actor zone: {actor_zone}")
    if not any(_is_within(target, _norm(p)) for p in own.all_paths()):
        raise ZoneAccessDeniedError(
            f"{actor_zone.value} may not access path outside its zone: {target_path}"
        )


_SCAN_SUFFIXES = frozenset(
    {
        ".env",
        ".txt",
        ".yaml",
        ".yml",
        ".json",
        ".toml",
        ".ini",
        ".cfg",
        ".conf",
        ".properties",
        ".ps1",
        ".py",
        ".sh",
        ".bat",
        ".cmd",
    }
)
# KEY=val, KEY: val, "key": "val", export KEY=val, $env:KEY = "val", set KEY=val (any case).
_ASSIGN_RE = re.compile(
    r"(?<![A-Za-z0-9_])([A-Za-z_][A-Za-z0-9_]*)[\"']?"
    r"(?=\s*[=:]\s*(\"[^\"]*\"|'[^']*'|[^\s,;}#]*))"
)
_EMPTY_VALUES = frozenset({"", "null", "~", "none"})
_COMMENT_PREFIXES = ("#", ";", "//", "rem ", "::")


def _is_scanned(item: Path) -> bool:
    name = item.name.lower()
    return name.startswith(".env") or item.suffix.lower() in _SCAN_SUFFIXES


def _scan_directory(scan_dir: Path) -> None:
    for item in scan_dir.rglob("*"):
        if not item.is_file():
            continue
        if item.name.upper() in FORBIDDEN_ORDER_KEYS or item.stem.upper() in FORBIDDEN_ORDER_KEYS:
            raise PolicyViolationError(f"live-trading order key file present: {item}")
        if not _is_scanned(item):
            continue
        # utf-8-sig strips a leading U+FEFF so a first-line assignment is never missed.
        text = item.read_text(encoding="utf-8-sig", errors="replace")
        for line in text.splitlines():
            if line.lstrip().lower().startswith(_COMMENT_PREFIXES):
                continue
            for match in _ASSIGN_RE.finditer(line):
                key = match.group(1).upper()
                value = match.group(2).strip().strip("'\"").strip()
                if key in FORBIDDEN_ORDER_KEYS and value.lower() not in _EMPTY_VALUES:
                    raise PolicyViolationError(f"live-trading order key {key} assigned in {item}")


def assert_no_order_keys(
    env: Mapping[str, str] | None = None, scan_dir: Path | None = None
) -> None:
    source: Mapping[str, str] = os.environ if env is None else env
    present = sorted({k.upper() for k in source} & FORBIDDEN_ORDER_KEYS)
    if present:
        raise PolicyViolationError(f"live-trading order keys present in environment: {present}")
    if scan_dir is not None:
        _scan_directory(scan_dir)
