"""WorldQuant BRAIN 2-tier account router (Tier-1 multi-account sim vs Tier-2 RC-only checks)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from core.budget import BudgetManager
from core.exceptions import BudgetExceededError, PolicyViolationError

__all__ = ["AccountRoleError", "WQAccountConfig", "WQAccountRouter"]

_ALLOWED_ROLES = frozenset({"standard", "research_consultant"})


class AccountRoleError(PermissionError):
    """Raised when an account role is not permitted for Tier-2 checks or is misconfigured."""


@dataclass(frozen=True)
class WQAccountConfig:
    alias: str
    role: str
    tier1_sim_enabled: bool
    tier2_check_enabled: bool
    regions: tuple[str, ...]
    default_universe: str
    default_delay: int
    daily_sim_quota: int
    max_concurrent_sims: int = 1


def _require_bool(entry: dict[str, Any], key: str, alias: str) -> bool:
    val = entry.get(key)
    if not isinstance(val, bool):
        raise PolicyViolationError(f"account {alias!r}.{key} must be a boolean")
    return val


def _require_nonneg_int(entry: dict[str, Any], key: str, alias: str) -> int:
    val = entry.get(key)
    if isinstance(val, bool) or not isinstance(val, int) or val < 0:
        raise PolicyViolationError(f"account {alias!r}.{key} must be a non-negative integer")
    return val


def _parse_accounts(accounts_yaml: Path) -> dict[str, WQAccountConfig]:
    raw = yaml.safe_load(accounts_yaml.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("accounts"), list):
        raise PolicyViolationError(f"invalid wq_accounts config: {accounts_yaml}")

    accounts: dict[str, WQAccountConfig] = {}
    for idx, entry in enumerate(raw["accounts"]):
        if not isinstance(entry, dict):
            raise PolicyViolationError(f"accounts[{idx}] must be a mapping")
        alias = entry.get("alias")
        if not isinstance(alias, str) or not alias.strip():
            raise PolicyViolationError(f"accounts[{idx}].alias must be a non-blank string")
        if alias in accounts:
            raise PolicyViolationError(f"duplicate account alias: {alias!r}")

        role = entry.get("role")
        if not isinstance(role, str) or role not in _ALLOWED_ROLES:
            raise AccountRoleError(
                f"account {alias!r} has invalid role {role!r}; expected {sorted(_ALLOWED_ROLES)}"
            )

        tier1_sim_enabled = _require_bool(entry, "tier1_sim_enabled", alias)
        tier2_check_enabled = _require_bool(entry, "tier2_check_enabled", alias)
        if role == "standard" and tier2_check_enabled:
            raise AccountRoleError(
                f"standard account {alias!r} cannot set tier2_check_enabled=True"
            )

        regions_raw = entry.get("regions")
        if (
            not isinstance(regions_raw, list)
            or not regions_raw
            or any(not isinstance(r, str) or not r.strip() for r in regions_raw)
        ):
            raise PolicyViolationError(f"account {alias!r}.regions must be a non-empty string list")

        default_universe = entry.get("default_universe", "TOP3000")
        if not isinstance(default_universe, str) or not default_universe.strip():
            raise PolicyViolationError(f"account {alias!r}.default_universe must be non-blank")

        default_delay = _require_nonneg_int(entry, "default_delay", alias)
        daily_sim_quota = _require_nonneg_int(entry, "daily_sim_quota", alias)

        concurrent = entry.get("max_concurrent_sims", 1)
        if type(concurrent) is not int or concurrent < 1:
            raise PolicyViolationError(
                f"account {alias!r}.max_concurrent_sims must be a positive integer"
            )

        accounts[alias] = WQAccountConfig(
            alias=alias,
            role=role,
            tier1_sim_enabled=tier1_sim_enabled,
            tier2_check_enabled=tier2_check_enabled,
            regions=tuple(regions_raw),
            default_universe=default_universe,
            default_delay=default_delay,
            daily_sim_quota=daily_sim_quota,
            max_concurrent_sims=concurrent,
        )
    if not accounts:
        raise PolicyViolationError(f"no accounts configured in {accounts_yaml}")
    return accounts


class WQAccountRouter:
    """Routes Tier-1 simulations across accounts and restricts Tier-2 checks to RC accounts."""

    def __init__(self, accounts_yaml: Path, budget_mgr: BudgetManager) -> None:
        self._accounts = _parse_accounts(accounts_yaml)
        self._budget_mgr = budget_mgr
        self._used_today: Callable[[str], int] | None = None

    def get_account(self, account_alias: str) -> WQAccountConfig:
        cfg = self._accounts.get(account_alias)
        if cfg is None:
            raise AccountRoleError(f"unknown WQ account alias: {account_alias!r}")
        return cfg

    def remaining_sim_quota(self, account_alias: str) -> int:
        cfg = self.get_account(account_alias)
        if self._used_today is None:
            raise PolicyViolationError("the router has no record of today's simulations")
        return max(0, cfg.daily_sim_quota - self._used_today(account_alias))

    def read_usage_from(self, used_today: Callable[[str], int]) -> None:
        """Count daily use from durable records, so a new process does not start at zero."""
        self._used_today = used_today

    def _assert_wq_sim_budget_available(self) -> None:
        for status in self._budget_mgr.get_throttle_status():
            if status.resource_kind == "WQ_SIM" and status.blocked_actions:
                raise BudgetExceededError(
                    f"WQ_SIM budget throttled ({status.level} at {status.usage_pct:.1f}%)"
                )

    def pick_tier1_sim_account(self, region: str, delay: int, *, account: str | None = None) -> str:
        """Pick an enabled Tier-1 sim account matching region & delay with largest remaining quota."""
        if not isinstance(region, str) or not region.strip():
            raise ValueError("region must be a non-blank string")
        if isinstance(delay, bool) or not isinstance(delay, int) or delay < 0:
            raise ValueError("delay must be a non-negative integer")

        self._assert_wq_sim_budget_available()

        matching = [
            cfg
            for cfg in self._accounts.values()
            if cfg.tier1_sim_enabled
            and region in cfg.regions
            and cfg.default_delay == delay
            and (account is None or cfg.alias == account)
        ]
        if not matching:
            raise PolicyViolationError(
                f"no Tier-1 sim account configured for region={region!r}, delay={delay}"
            )

        with_quota = [cfg for cfg in matching if self.remaining_sim_quota(cfg.alias) > 0]
        if not with_quota:
            raise BudgetExceededError(
                f"all Tier-1 sim accounts exhausted for region={region!r}, delay={delay}"
            )

        best = max(with_quota, key=lambda cfg: self.remaining_sim_quota(cfg.alias))
        return best.alias

    def pick_tier2_check_account(self, region: str) -> str:
        """Pick a research_consultant account with tier2_check_enabled for region."""
        if not isinstance(region, str) or not region.strip():
            raise ValueError("region must be a non-blank string")

        eligible = [
            cfg
            for cfg in self._accounts.values()
            if cfg.role == "research_consultant"
            and cfg.tier2_check_enabled
            and region in cfg.regions
        ]
        if not eligible:
            raise AccountRoleError(
                f"no research_consultant Tier-2 check account available for region={region!r}"
            )
        return eligible[0].alias

    def assert_tier2_allowed(self, account_alias: str) -> None:
        """Raise AccountRoleError unless account_alias is an enabled research_consultant account."""
        cfg = self.get_account(account_alias)
        if cfg.role != "research_consultant" or not cfg.tier2_check_enabled:
            raise AccountRoleError(
                f"account {account_alias!r} (role={cfg.role!r}) is forbidden from Tier-2 checks"
            )
