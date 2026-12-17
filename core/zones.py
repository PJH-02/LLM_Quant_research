"""Zone A/B/C path model and boundary enforcement (T0_05).

Pure path logic: nothing here creates directories, accounts or ACLs.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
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


def _is_within(child: str, parent: str) -> bool:
    try:
        return os.path.commonpath([child, parent]) == parent
    except ValueError:  # different drives
        return False


def _opt_path(value: Any, field: str, zone: str) -> Path | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise PolicyViolationError(f"{zone}.{field} must be a non-empty string or null")
    return Path(value)


def _require_str(entry: Mapping[str, Any], key: str, zone: str) -> str:
    value = entry.get(key)
    if not isinstance(value, str) or not value.strip():
        raise PolicyViolationError(f"{zone}.{key} is required")
    return value


def _remap(path: Path | None, old_root: Path, new_root: Path, fallback: str) -> Path | None:
    if path is None:
        return None
    try:
        return new_root / path.relative_to(old_root)
    except ValueError:
        return new_root / fallback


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

    result: dict[ZoneId, ZonePaths] = {}
    for zone in ZoneId:
        entry = zones_raw[zone.value]
        if not isinstance(entry, dict):
            raise PolicyViolationError(f"{zone.value} entry must be a mapping")
        if zone is ZoneId.ZONE_A and entry.get("secrets_dir") is not None:
            raise PolicyViolationError("ZONE_A.secrets_dir must be null")
        root = Path(_require_str(entry, "root", zone.value))
        ledger = Path(_require_str(entry, "ledger_db", zone.value))
        opt = {f: _opt_path(entry.get(f), f, zone.value) for f in _PATH_FIELDS}
        if override_root is not None:
            new_root = override_root / _OVERRIDE_DIRS[zone]
            ledger = new_root / ledger.name
            opt = {
                f: _remap(p, root, new_root, "sealed_vault" if f == "sealed_vault" else f)
                for f, p in opt.items()
            }
            root = new_root
        result[zone] = ZonePaths(
            zone=zone,
            os_account=_require_str(entry, "os_account", zone.value),
            root=root,
            ledger_db=ledger,
            **opt,
        )

    norm_roots = {z: _norm(p.root) for z, p in result.items()}
    norm_ledgers = {_norm(p.ledger_db) for p in result.values()}
    if len(norm_ledgers) != len(result):
        raise PolicyViolationError("zone ledger_db paths must be distinct")
    zones = list(ZoneId)
    for i, first in enumerate(zones):
        for second in zones[i + 1 :]:
            if _is_within(norm_roots[first], norm_roots[second]) or _is_within(
                norm_roots[second], norm_roots[first]
            ):
                raise PolicyViolationError(
                    f"zone roots must be distinct and non-nested: {first.value}, {second.value}"
                )
    accounts = {p.os_account.lower() for p in result.values()}
    if len(accounts) != len(result):
        raise PolicyViolationError("zone os_account values must be distinct")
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


_ASSIGN_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*[=:]\s*(.*?)\s*$")


def _scan_directory(scan_dir: Path) -> None:
    for item in scan_dir.rglob("*"):
        if not item.is_file():
            continue
        if item.name.upper() in FORBIDDEN_ORDER_KEYS or item.stem.upper() in FORBIDDEN_ORDER_KEYS:
            raise PolicyViolationError(f"live-trading order key file present: {item}")
        if item.name.lower().startswith(".env") or item.suffix.lower() in {".env", ".ini", ".cfg"}:
            for line in item.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.lstrip().startswith("#"):
                    continue
                match = _ASSIGN_RE.match(line)
                if match is None:
                    continue
                key, value = match.group(1).upper(), match.group(2).strip("'\" ")
                if key in FORBIDDEN_ORDER_KEYS and value:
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
