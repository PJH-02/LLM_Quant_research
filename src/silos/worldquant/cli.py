"""Zone C WorldQuant status, research execution and comparison CLI."""

from __future__ import annotations

import argparse
import json
import logging
import sqlite3
import stat
import sys
from collections import Counter, deque
from collections.abc import Callable, Sequence
from copy import deepcopy
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any, Final

import requests
import yaml
from requests.adapters import BaseAdapter

from adapters.genomic_wqb import module_guard
from adapters.genomic_wqb.brain_reads import PoliteReader
from adapters.genomic_wqb.headless_runner import (
    HeadlessGenomicRunner,
    WQCandidateSpec,
    WQSimOutcome,
    each_outcome,
)
from adapters.genomic_wqb.live_session import BrainSession, authenticate
from adapters.genomic_wqb.nosubmit_client import SafeWqbSessionFacade, make_nosubmit_client_class
from adapters.genomic_wqb.vault import WqbCredentialVault, _git_work_tree, _is_reparse_point
from core.budget import BudgetManager, usable_sim_slots
from core.cli_adapters import CliInvocationResult, CliRunner, SubprocessCliRunner, sha256_hex
from core.contracts import CliProvider, JobStatus, SiloId, WQLifecycleState, ZoneId
from core.exceptions import (
    BudgetExceededError,
    CliQuotaExhaustedError,
    PolicyViolationError,
    QuantOSException,
    ZoneAccessDeniedError,
)
from core.file_lock import exclusive_file_lock
from core.model_gateway import ModelGateway
from core.paths import REPO_ROOT
from core.schemas import JobResult, PromptJob, WQCheckSnapshot
from core.zones import ZonePaths, assert_zone_boundary, load_zone_config
from registry.ledger import AppendOnlyLedger
from silos.worldquant.account_router import (
    AccountRoleError,
    WQAccountConfig,
    WQAccountRouter,
    _parse_accounts,
)
from silos.worldquant.catalog import WQCatalog, load_catalog
from silos.worldquant.catalog_collect import (
    add_settings,
    catalog_status,
    collect_catalog,
    partial_path,
)
from silos.worldquant.evolve import EvolveEngine
from silos.worldquant.evolve import report_lines as evolve_lines
from silos.worldquant.evolve_policy import load_policy, load_templates
from silos.worldquant.judge import WQEvaluationResult, load_required_checks
from silos.worldquant.ledger_mirror import WQZoneCLedgerMirror
from silos.worldquant.reports import RunMode, append_report, read_entries, report_path
from silos.worldquant.sim_settings import (
    GRID_NAMES,
    AllowedSettings,
    complete_settings,
    parse_setting,
    refusal,
    settings_key,
)
from silos.worldquant.w05_baseline import W05BaselineEngine
from silos.worldquant.w05_baseline import report_lines as w05_lines
from silos.worldquant.w1_seeder import (
    W1KnowledgeSeeder,
    ZoneIsolationFilterError,
    filter_public_atoms_for_wq,
    prompt_catalog,
)
from silos.worldquant.w2_benchmark import (
    EVIDENCE_LABEL,
    W2ArmConfig,
    W2ArmMetrics,
    W2BenchmarkRunner,
    parse_confounding_notes,
    validate_arm_metrics,
    validate_report_evidence,
)
from silos.worldquant.w2_report import render_w2_comparison_report

__all__ = ["build_parser", "main"]

_POLICIES = REPO_ROOT / "policies"
_PURE_MODULES = (
    "alpha_lint",
    "research_v2",
    "genome_models",
    "bandit",
    "directed_mutation",
    "wqb_api",
)


_CATALOGS = "catalogs"
_CATALOG_PAUSE_SEC = 1.5  # BRAIN answers 429 after about three pages without a pause
_CATALOG_WAIT_SEC = 900.0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m silos.worldquant.cli")
    config = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    config.add_argument("--zones-config", type=Path, default=_POLICIES / "zones.yaml")
    config.add_argument("--override-root", type=Path)
    config.add_argument("--accounts-config", type=Path, default=_POLICIES / "wq_accounts.yaml")
    config.add_argument("--budget-defaults", type=Path, default=_POLICIES / "budget_defaults.yaml")
    config.add_argument("--routing-config", type=Path, default=_POLICIES / "model_routing.yaml")
    config.add_argument("--wqb-root", type=Path)
    config.add_argument("--ledger-db", type=Path)
    config.add_argument("--budget-db", type=Path)
    subcommands = parser.add_subparsers(dest="command", required=True)

    subcommands.add_parser(
        "status", parents=[config], allow_abbrev=False, help="Inspect Zone C configuration."
    )
    login = subcommands.add_parser(
        "login",
        parents=[config],
        allow_abbrev=False,
        help="Log in interactively and complete Persona if required.",
    )
    login.add_argument("--account", required=True)
    check = subcommands.add_parser(
        "check",
        parents=[config],
        allow_abbrev=False,
        help="Simulate one expression and read official checks on a consultant account.",
    )
    check.add_argument("--live", action="store_true", required=True)
    check.add_argument("--account", required=True)
    check.add_argument("--expression", default="rank(-returns)")
    check.add_argument("--region", default="USA")
    check.add_argument("--universe", default="TOP3000")
    check.add_argument("--delay", type=int, default=1)
    check.add_argument(
        "--catalog-file",
        type=Path,
        help="Collected catalogue. Needed for another grid or setting than the default.",
    )
    check.add_argument(
        "--repeat-lost",
        action="store_true",
        help=(
            "Only for a person who has looked in BRAIN: send an expression again whose answer was "
            "lost. It may cost a second simulation."
        ),
    )
    check.add_argument(
        "--collect-evidence",
        action="store_true",
        help=(
            "Simulate on a grid that policies/wq_required_checks.yaml does not know, only to see "
            "its official checks. The result can never be SUBMITTABLE. Refused on a known grid."
        ),
    )
    correlation = subcommands.add_parser(
        "correlation",
        parents=[config],
        allow_abbrev=False,
        help="Judge an existing alpha without simulating it again.",
    )
    correlation.add_argument("--live", action="store_true", required=True)
    correlation.add_argument("--account", required=True)
    correlation.add_argument("--alpha-id", required=True)
    catalog = subcommands.add_parser(
        "catalog",
        parents=[config],
        allow_abbrev=False,
        help="Collect the operators and data fields that an account can use.",
    )
    catalog.add_argument("--live", action="store_true", required=True)
    catalog.add_argument("--account", required=True)
    catalog.add_argument("--datasets", help="Comma-separated dataset ids. Default: all.")
    catalog.add_argument("--out", type=Path)
    catalog.add_argument(
        "--add-settings-to",
        type=Path,
        metavar="CATALOG",
        help="Only read the allowed settings, and write a copy of this catalogue with them.",
    )
    for grid in (correlation, catalog):
        grid.add_argument("--region", default="USA")
        grid.add_argument("--universe", default="TOP3000")
        grid.add_argument("--delay", type=int, choices=(0, 1), default=1)
    w05 = subcommands.add_parser(
        "w05", parents=[config], allow_abbrev=False, help="Run baseline rounds."
    )
    w05_mode = w05.add_mutually_exclusive_group(required=True)
    w05_mode.add_argument("--offline-fixture", type=Path)
    w05_mode.add_argument("--live", action="store_true")
    w05.add_argument("--campaign-id", required=True)
    w05.add_argument("--rounds", type=int, default=1)
    w05.add_argument("--start-round", type=int, default=1)
    w05.add_argument("--seeds-file", type=Path)
    w05.add_argument(
        "--catalog-file",
        type=Path,
        help="Collected catalogue. Without it only the default settings are simulated.",
    )
    w05.add_argument("--reports-dir", type=Path)

    evolve = subcommands.add_parser(
        "evolve",
        parents=[config],
        allow_abbrev=False,
        help="Search diverse, hypothesis-bound alphas built from a collected catalogue.",
    )
    evolve_mode = evolve.add_mutually_exclusive_group(required=True)
    evolve_mode.add_argument("--offline-fixture", type=Path)
    evolve_mode.add_argument("--live", action="store_true")
    evolve.add_argument("--catalog-file", type=Path, required=True)
    evolve.add_argument("--campaign-id", required=True)
    evolve.add_argument("--account", required=True, help="Consultant account for all simulations.")
    evolve.add_argument("--sims", type=int, required=True, help="Most simulations to use.")
    evolve.add_argument("--seeds-file", type=Path, help="Candidates written by w1 --out.")
    evolve.add_argument("--seed", type=int, default=0, help="Random seed.")

    for parallel in (w05, evolve):
        parallel.add_argument(
            "--parallel",
            type=int,
            help=(
                "Most simulations at once for each account. It can only lower max_concurrent_sims "
                "of the policy."
            ),
        )

    recover = subcommands.add_parser(
        "recover",
        parents=[config],
        allow_abbrev=False,
        help="Read simulations that BRAIN accepted but whose result was never recorded.",
    )
    recover.add_argument("--live", action="store_true", required=True)
    recover.add_argument("--account", required=True, help="Consultant account that sent them.")

    w1 = subcommands.add_parser(
        "w1", parents=[config], allow_abbrev=False, help="Propose candidates from public atoms."
    )
    w1_mode = w1.add_mutually_exclusive_group(required=True)
    w1_mode.add_argument("--offline-response-file", type=Path)
    w1_mode.add_argument("--live", action="store_true")
    w1.add_argument("--campaign-id", required=True)
    w1.add_argument(
        "--atoms-file", type=Path, default=REPO_ROOT / "knowledge/atoms/pool_a_initial.yaml"
    )
    w1.add_argument("--catalog-file", type=Path, default=_POLICIES / "wq_starter_catalog.json")
    w1.add_argument(
        "--check-account", help="With --live, simulate and check the first valid proposal."
    )
    w1.add_argument("--region", default="USA")
    w1.add_argument("--universe", default="TOP3000")
    w1.add_argument("--delay", type=int, default=1)
    w1.add_argument("--recent-families", action="append", default=[])
    w1.add_argument("--out", type=Path)

    for varied in (check, evolve, w1):
        varied.add_argument(
            "--setting",
            action="append",
            default=[],
            metavar="NAME=VALUE",
            help="A simulation setting such as decay=4. Repeatable. evolve does not vary it then.",
        )

    w2 = subcommands.add_parser(
        "w2", parents=[config], allow_abbrev=False, help="Score a benchmark comparison."
    )
    w2.add_argument("--spec-file", type=Path, required=True)
    w2.add_argument("--out-report", type=Path, required=True)
    return parser


_OFFLINE: Final = "offline"


@dataclass(frozen=True)
class _ZoneC:
    zone_map: dict[ZoneId, ZonePaths]
    paths: ZonePaths
    ledger_db: Path
    budget_db: Path
    wqb_root: Path
    mode: RunMode
    home: Path  # holds the reports and, unless given, the databases of this mode

    def check_mode(self, *paths: Path) -> None:
        """Keep the invented results of a simulation fixture apart from everything real."""
        for path in map(Path.resolve, paths):
            if self.mode == "offline":
                allowed = path.is_relative_to(self.home.resolve())
            else:  # any directory of that name, or a nested root could reach offline files
                allowed = _OFFLINE not in (part.lower() for part in path.parts)
            if not allowed:
                raise PolicyViolationError(
                    f"{path} is not usable in {self.mode} mode: offline fixture runs use only the "
                    f"directory {_OFFLINE!r} of Zone C, and nothing else uses it"
                )

    def check(self, *paths: Path) -> None:
        for path in paths:
            assert_zone_boundary(ZoneId.ZONE_C, path, self.zone_map)
            repo = _git_work_tree(path)
            if repo is not None:
                raise PolicyViolationError(
                    f"Zone C path is inside the git work tree {repo}: {path}"
                )
            if path.resolve().is_relative_to(self.wqb_root):
                raise PolicyViolationError(
                    f"Zone C output is inside the GenomicWQB checkout: {path}"
                )

    def check_db_paths(self, *, budget: bool, outputs: Sequence[Path]) -> None:
        ledger = self.ledger_db.resolve()
        databases = [ledger, self.budget_db.resolve()] if budget else [ledger]
        generated = [
            Path(f"{db}{suffix}") for db in databases for suffix in ("", "-journal", "-wal", "-shm")
        ] + [ledger.with_suffix(".lock")]
        self.check(*generated, *outputs)
        destinations = [path.resolve() for path in (*generated, *outputs)]
        if len(set(destinations)) != len(destinations):
            raise PolicyViolationError(
                "Zone C database, auxiliary and output paths must be distinct"
            )
        for path in (*generated, *outputs):
            if path.exists() and not path.is_file():
                raise PolicyViolationError(f"Zone C output requires a regular file: {path}")


def _zone_context(args: argparse.Namespace) -> _ZoneC:
    zone_map = load_zone_config(args.zones_config, override_root=args.override_root)
    zone_c = zone_map[ZoneId.ZONE_C]
    wqb_root = (args.wqb_root or module_guard.default_wqb_root()).resolve()
    if wqb_root.exists() and not wqb_root.is_dir():
        raise PolicyViolationError(f"GenomicWQB root must be a directory: {wqb_root}")
    if not (wqb_root / "server").resolve().is_relative_to(wqb_root):
        raise PolicyViolationError("GenomicWQB server directory escapes its checkout")
    offline = getattr(args, "offline_fixture", None) is not None
    home = zone_c.root / _OFFLINE if offline else zone_c.root
    context = _ZoneC(
        zone_map,
        zone_c,
        args.ledger_db or (home / zone_c.ledger_db.name if offline else zone_c.ledger_db),
        args.budget_db or home / "zone_c_budget.sqlite",
        wqb_root,
        "offline" if offline else "live",
        home,
    )
    context.check(context.ledger_db, context.budget_db)
    context.check_mode(home, context.ledger_db, context.budget_db)
    return context


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _mapping(value: object, label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise ValueError(f"{label} must be a mapping with string keys")
    return value


def _list(value: object, label: str) -> list[Any]:
    if not isinstance(value, list):
        raise TypeError(f"{label} must be a list")
    return value


def _text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-blank string")
    return value


def _candidate(value: object) -> WQCandidateSpec:
    spec = _mapping(value, "candidate")
    extra = spec.keys() - {"expression", "settings", "genome", "family", "source_tag"}
    if extra:
        raise ValueError(f"unexpected candidate fields: {sorted(extra)}")
    genome = spec.get("genome")
    return WQCandidateSpec(
        expression=_text(spec["expression"], "expression"),
        settings=_mapping(spec["settings"], "settings"),
        genome=None if genome is None else _mapping(genome, "genome"),
        family=_text(spec.get("family", "unknown"), "family"),
        source_tag=_text(spec.get("source_tag", "w1_knowledge"), "source_tag"),
    )


def _simulations_today(
    args: argparse.Namespace, zone: _ZoneC, accounts: dict[str, WQAccountConfig]
) -> dict[str, dict[str, int]]:
    """What each account used and may still start, by the two rules that stop a run.

    A database that does not exist yet is not created.
    """
    usable = usable_sim_slots(yaml.safe_load(args.budget_defaults.read_text(encoding="utf-8")))
    together, mirror = usable, None
    if zone.budget_db.is_file():
        together = BudgetManager(zone.budget_db, args.budget_defaults).sims_left()
    if zone.ledger_db.is_file():
        ledger = AppendOnlyLedger(zone.ledger_db, ZoneId.ZONE_C)
        ledger.initialize()
        mirror = WQZoneCLedgerMirror(ledger)
    found = {}
    for alias, account in accounts.items():
        used = mirror.simulations_today(alias) if mirror else 0
        found[alias] = {
            "limit": min(account.daily_sim_quota, usable),
            "used": used,
            "left": min(max(0, account.daily_sim_quota - used), together),
        }
    return found


def _status(args: argparse.Namespace, zone: _ZoneC) -> dict[str, Any]:
    accounts = _parse_accounts(args.accounts_config)
    for path in (args.budget_defaults, args.routing_config):
        _mapping(yaml.safe_load(path.read_text(encoding="utf-8")), str(path))
    vault = WqbCredentialVault(ZoneId.ZONE_C, zone_map=zone.zone_map)
    aliases = vault.list_aliases()
    vault_exists = vault.vault_dir.is_dir()
    server_dir = zone.wqb_root / "server"
    return {
        "status": "OK",
        "zone_c_root": str(zone.paths.root),
        "ledger_db": str(zone.ledger_db),
        "ledger_exists": zone.ledger_db.is_file(),
        "wqb_root": str(zone.wqb_root),
        "wqb_server_exists": server_dir.is_dir(),
        "pure_modules": {name: (server_dir / f"{name}.py").is_file() for name in _PURE_MODULES},
        "accounts": [asdict(account) for account in accounts.values()],
        "tier1_aliases": sorted(a.alias for a in accounts.values() if a.tier1_sim_enabled),
        "tier2_rc_aliases": sorted(a.alias for a in accounts.values() if a.tier2_check_enabled),
        "vault": {
            "vault_dir_exists": vault_exists,
            "key_initialized": vault_exists and vault._key_initialized(),
            "stored_aliases": aliases,
        },
        "budget_defaults_ok": True,
        "routing_config_ok": True,
        "simulations_today": _simulations_today(args, zone, accounts),
        "catalogs": catalog_status(zone.paths.root / _CATALOGS),
    }


class _BlockedTransport(BaseAdapter):
    def send(
        self, request: requests.PreparedRequest, *args: Any, **kwargs: Any
    ) -> requests.Response:
        raise PolicyViolationError("HTTP is disabled in offline fixture mode")

    def close(self) -> None:
        pass


class _SimulationFixture:
    """JSON fixture shared by all routed accounts in invocation order.

    Each section is a mapping keyed by lookup key, with optional "default", or
    a list of response objects consumed in call order across accounts.
    "simulations" uses expressions and returns {"progress_url": "..."}.
    "polls" uses progress URLs and returns {"status": "COMPLETE", "alpha": {"id": "..."}}.
    "harvests" and "checks" use alpha IDs and return the respective API response
    objects. Optional "self_correlations", "prod_correlations" and "json" sections
    use alpha IDs or request paths. A requested missing response fails closed.
    """

    def __init__(self, path: Path) -> None:
        raw = _mapping(_read_json(path), "offline fixture")
        self._responses: dict[str, dict[str, Any] | deque[Any]] = {}
        for section, responses in raw.items():
            if isinstance(responses, list):
                self._responses[section] = deque(responses)
            else:
                self._responses[section] = _mapping(responses, section)

    def _lookup(self, section: str, key: str) -> Any:
        responses = self._responses.get(section)
        if isinstance(responses, dict):
            result = responses.get(key, responses.get("default"))
        else:
            result = responses.popleft() if responses else None
        if result is None and section not in ("self_correlations", "prod_correlations"):
            raise ValueError(f"offline fixture has no {section} response for {key!r}")
        return result

    def read(self, section: str, key: str) -> dict[str, Any]:
        return deepcopy(_mapping(self._lookup(section, key), section))

    def correlation(self, section: str, key: str) -> float | None:
        value = self._lookup(section, key)
        if value is not None and type(value) not in (float, int):
            raise ValueError(f"Expected numeric {section} value or null")
        return None if value is None else float(value)


def _offline_client_type(fixture: _SimulationFixture) -> type:
    class FixtureClient:
        def __init__(self, email: str, password: str, session: Any, session_file: bool) -> None:
            self.session = requests.Session()
            self.session.trust_env = False
            self.session.mount("http://", _BlockedTransport())
            self.session.mount("https://", _BlockedTransport())

        def authenticate(self) -> bool:
            return True

        def refresh_token(self) -> str:
            return "skipped"

        def seconds_to_expiry(self) -> None:
            return None

        def sim_quota(self) -> dict[str, Any]:
            return fixture.read("quota", "default")

        def accessible_operators(self) -> dict[str, Any]:
            return fixture.read("operators", "default")

        def accessible_datasets(self) -> dict[str, Any]:
            return fixture.read("datasets", "default")

        def submit_simulation(self, expression: str, settings: dict[str, Any]) -> str:
            response = fixture.read("simulations", expression)
            return _text(response["progress_url"], "progress_url")

        def poll(self, progress_url: str) -> dict[str, Any]:
            return fixture.read("polls", progress_url)

        def cancel(self, progress_url: str) -> dict[str, Any]:
            return fixture.read("cancellations", progress_url)

        def harvest_alpha(self, alpha_id: str) -> dict[str, Any]:
            return fixture.read("harvests", alpha_id)

        def check_alpha(self, alpha_id: str) -> dict[str, Any]:
            return fixture.read("checks", alpha_id)

        def read_self_correlation(self, alpha_id: str) -> float | None:
            return fixture.correlation("self_correlations", alpha_id)

        def read_prod_correlation(self, alpha_id: str) -> float | None:
            return fixture.correlation("prod_correlations", alpha_id)

        def get_json(self, path: str, deadline_s: float = 0) -> dict[str, Any] | None:
            if path.endswith("/check"):
                return fixture.read("checks", path.split("/")[2])
            alpha_id, _, kind = path.removeprefix("/alphas/").partition("/correlations/")
            if kind not in ("self", "prod"):
                return fixture.read("json", path)
            value = fixture.correlation(f"{kind}_correlations", alpha_id)
            if value is None:
                return None
            columns = [{"name": "id"}, {"name": "correlation"}]
            return {
                "schema": {"properties": columns},
                "records": [["offline-fixture-peer", value]],
                "max": value,
            }

    stub = ModuleType("offline_wqb_api")
    stub.WqbApiClient = FixtureClient  # type: ignore[attr-defined]
    return make_nosubmit_client_class(stub)


def _live_client_factory(args: argparse.Namespace, zone: _ZoneC) -> Callable[[str], Any]:
    sessions = zone.paths.sessions_dir
    if sessions is None:
        raise PolicyViolationError("ZONE_C.sessions_dir is not configured")
    vault = WqbCredentialVault(ZoneId.ZONE_C, zone_map=zone.zone_map)
    session_paths = {}
    for alias in _parse_accounts(args.accounts_config):
        # The vault validates the alias before it can become a filename.
        vault.credential_path(alias)
        session_paths[alias] = sessions / f"{alias}.pkl"
    zone.check(sessions)
    for session in session_paths.values():
        zone.check(
            *(
                Path(f"{session}{suffix}")
                for suffix in (
                    "",
                    ".tmp",
                    ".meta",
                    ".meta.tmp",
                    ".pending",
                    ".pending.tmp",
                    ".lock",
                )
            )
        )

    module = module_guard.load_pure_module("wqb_api", wqb_root=zone.wqb_root)
    client_type = make_nosubmit_client_class(module)

    def connect(alias: str) -> Any:
        if alias not in session_paths:
            raise AccountRoleError(f"Unknown WQ account {alias!r}")
        login = args.command == "login"
        credential = vault.load_credentials(alias)
        sessions.mkdir(parents=True, exist_ok=True)
        client = client_type(
            credential.email,
            credential.password,
            session=BrainSession(login=login),
            session_file=session_paths[alias],
        )
        with exclusive_file_lock(Path(f"{session_paths[alias]}.lock"), timeout_sec=0):
            authenticate(client, alias, login=login)
        return client

    return connect


def _login(args: argparse.Namespace, zone: _ZoneC) -> dict[str, Any]:
    _live_client_factory(args, zone)(args.account)
    return {"account": args.account, "status": "authenticated"}


def _ledger_and_budget(
    args: argparse.Namespace, zone: _ZoneC
) -> tuple[AppendOnlyLedger, BudgetManager]:
    ledger = AppendOnlyLedger(zone.ledger_db, ZoneId.ZONE_C)
    ledger.db_path.parent.mkdir(parents=True, exist_ok=True)
    zone.budget_db.parent.mkdir(parents=True, exist_ok=True)
    ledger.initialize()
    return ledger, BudgetManager(zone.budget_db, args.budget_defaults, ledger=ledger)


# Why complete settings must not be simulated, or None.
_Refusal = Callable[[dict[str, Any]], str | None]


def _no_simulation(settings: dict[str, Any]) -> str:
    return "This command sends no simulation"


def _unknown_grid(settings: dict[str, Any]) -> str | None:
    if load_required_checks(settings["region"], settings["delay"], universe=settings["universe"]):
        return None
    grid = {name: settings[name] for name in GRID_NAMES}
    return (
        f"No required checks are known for {grid}, so no alpha there could ever be "
        "SUBMITTABLE. policies/wq_required_checks.yaml says which evidence is missing"
    )


def _send_rule(catalog: WQCatalog | None, *, collect_evidence: bool = False) -> _Refusal:
    """The rule for every simulation: a value that BRAIN offers, on a grid with known checks."""
    allowed = catalog.allowed_settings if catalog else None
    grid = _catalog_grid(catalog) if catalog else None

    def refuse(settings: dict[str, Any]) -> str | None:
        problem = refusal(settings, allowed, grid=grid)
        return problem or (None if collect_evidence else _unknown_grid(settings))

    return refuse


def _runner(
    args: argparse.Namespace,
    zone: _ZoneC,
    refuse_settings: _Refusal,
    state: tuple[AppendOnlyLedger, BudgetManager] | None = None,
) -> HeadlessGenomicRunner:
    if args.live:
        connect = _live_client_factory(args, zone)
    else:
        client_type = _offline_client_type(_SimulationFixture(args.offline_fixture))

        def connect(alias: str) -> Any:
            return client_type(f"{alias}@example.invalid", "offline", session_file=False)

    ledger, budget = state or _ledger_and_budget(args, zone)
    router = WQAccountRouter(args.accounts_config, budget)

    def client_factory(alias: str) -> SafeWqbSessionFacade:
        return SafeWqbSessionFacade(connect(alias), alias, router.get_account(alias).role)

    return HeadlessGenomicRunner(
        router,
        client_factory,
        budget,
        WQZoneCLedgerMirror(ledger),
        refuse_settings=refuse_settings,
        wqb_root=zone.wqb_root,
        max_parallel=_parallel(args),
    )


def _parallel(args: argparse.Namespace) -> int | None:
    wanted: int | None = getattr(args, "parallel", None)
    if wanted is not None:
        highest = max(a.max_concurrent_sims for a in _parse_accounts(args.accounts_config).values())
        if not 1 <= wanted <= highest:
            raise ValueError(f"--parallel must be between 1 and {highest} (wq_accounts.yaml)")
    return wanted


def _check_one(
    runner: HeadlessGenomicRunner,
    candidate: WQCandidateSpec,
    campaign: str,
    account: str,
    *,
    repeat_lost: bool = False,
) -> dict[str, Any]:
    """Simulate and judge one candidate.

    An error after a simulation was sent is returned as ``run_error``, with what was used.
    """
    outcomes: list[WQSimOutcome] = []
    error: str | None = None
    batch = runner.iter_batch(
        [candidate], campaign_id=campaign, check_account=account, send_lost_again=repeat_lost
    )
    try:
        each_outcome(batch, outcomes.append)
    except (Exception, KeyboardInterrupt) as exc:
        if not outcomes or not outcomes[0].sim_slots_consumed:
            raise
        notes = " ".join(
            filter(None, [str(exc), *getattr(exc, "__notes__", [])])
        )  # they name the location
        error = f"{type(exc).__name__}: {notes}"
    (outcome,) = outcomes
    detail, result = outcome.tier1_metrics, outcome.tier2_result
    output: dict[str, Any] = {
        "expression": candidate.expression,
        "lifecycle_state": outcome.tier1_state.value,
    }
    try:
        if result is None:
            raise PolicyViolationError(str(detail.get("error") or detail.get("lint_issues")))
        output = _verdict_output(result, detail)
    except PolicyViolationError as exc:
        if not outcome.sim_slots_consumed:
            raise
        error = error or str(exc)
    output["sim_slots_consumed"] = outcome.sim_slots_consumed
    if "answer_lost" in detail:
        output["error_kind"] = "unknown"  # charged, but BRAIN may not have taken it
    output |= {key: detail[key] for key in ("locations", "unfinished") if key in detail}
    return output | ({"run_error": error} if error else {})


def _verdict_output(result: WQEvaluationResult, tier1: dict[str, Any]) -> dict[str, Any]:
    if not result.report_summary["check_details"]:
        errors = result.report_summary.get("verification_errors", [])
        raise PolicyViolationError(
            f"No official checks for {result.alpha_id}. Recorded as unverified. " + " ".join(errors)
        )
    return {
        **{k: v for k, v in result.report_summary.items() if k != "identity_check"},
        "check_details": [
            {"value": None, "limit": None, **detail}
            for detail in result.report_summary["check_details"]
        ],
        "metrics": tier1.get("metrics", {}),
        "settings": result.check_snapshot.settings,
    }


def _given_settings(args: argparse.Namespace) -> dict[str, Any]:
    """The --setting options."""
    found: dict[str, Any] = {}
    for text in args.setting:
        name, value = parse_setting(text)
        if name in GRID_NAMES or name in found:
            raise ValueError(f"--setting {name}: give it once, and the grid with its own options")
        found[name] = value
    return found


def _catalog_grid(catalog: WQCatalog) -> dict[str, Any]:
    return {name: getattr(catalog, name) for name in GRID_NAMES}


def _check(args: argparse.Namespace, zone: _ZoneC) -> dict[str, Any]:
    zone.check_db_paths(budget=True, outputs=[])
    grid = {"region": args.region, "universe": args.universe, "delay": args.delay}
    settings = complete_settings(grid | _given_settings(args))
    catalog = load_catalog(args.catalog_file) if args.catalog_file is not None else None
    refuse = _send_rule(catalog, collect_evidence=args.collect_evidence)
    if (problem := refuse(settings)) is not None:
        if problem == _unknown_grid(settings):
            problem += ". check --collect-evidence simulates there to see one"
        raise PolicyViolationError(problem)
    unknown = _unknown_grid(settings)
    if args.collect_evidence and unknown is None:
        raise PolicyViolationError(
            "--collect-evidence is only for a grid without known checks. This one has them, so "
            "leave the option out"
        )
    if unknown:
        print(f"Collecting evidence only. {unknown}", file=sys.stderr, flush=True)
    candidate = WQCandidateSpec(
        _text(args.expression, "expression"),
        settings,
        None,
        "smoke",
        "manual",
    )
    runner = _runner(args, zone, refuse)
    return {
        **_check_one(runner, candidate, "wq_smoke", args.account, repeat_lost=args.repeat_lost),
        "ledger_db": str(zone.ledger_db),
    }


def _correlation(args: argparse.Namespace, zone: _ZoneC) -> dict[str, Any]:
    zone.check_db_paths(budget=True, outputs=[])
    result, tier1 = _runner(args, zone, _no_simulation).check_existing(
        args.alpha_id,
        account=args.account,
        settings={"region": args.region, "universe": args.universe, "delay": args.delay},
        campaign_id="wq_smoke",
    )
    return {
        **_verdict_output(result, tier1),
        "sim_slots_consumed": 0,
        "ledger_db": str(zone.ledger_db),
    }


def _recover(args: argparse.Namespace, zone: _ZoneC) -> dict[str, Any]:
    zone.check_db_paths(budget=True, outputs=[])
    rows = _runner(args, zone, _no_simulation).recover(args.account)
    return {
        "account": args.account,
        "open_simulations": len(rows),
        "status_counts": dict(Counter(row["status"] for row in rows)),
        "simulations": rows,
        "sim_slots_consumed": 0,
        "ledger_db": str(zone.ledger_db),
    }


def _catalog(args: argparse.Namespace, zone: _ZoneC) -> dict[str, Any]:
    directory = zone.paths.root / _CATALOGS
    known = load_catalog(args.add_settings_to) if args.add_settings_to is not None else None
    if known is not None:
        if args.datasets is not None:
            raise ValueError("--add-settings-to reads no datasets")
        args.region, args.universe, args.delay = known.region, known.universe, known.delay
    partial = partial_path(directory, args.account, args.region, args.universe, args.delay)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    out = args.out or directory / f"{args.region}_{args.universe}_D{args.delay}_{stamp}.json"
    # The ending keeps the file apart from the partial result, the locks and temporary files.
    if out.suffix.lower() != ".json" or ":" in out.name:
        raise ValueError("--out must be a .json file")
    lock, out_lock = Path(f"{partial}.lock"), Path(f"{out}.lock")
    zone.check(partial, lock, out, out_lock)
    if out.exists():
        raise PolicyViolationError(f"Catalogue already exists: {out}")
    datasets = [name.strip() for name in (args.datasets or "").split(",") if name.strip()]
    if args.datasets is not None and not datasets:
        raise ValueError("--datasets names no dataset")
    role = _parse_accounts(args.accounts_config).get(args.account)
    if role is None:
        raise AccountRoleError(f"Unknown WQ account {args.account!r}")
    client = SafeWqbSessionFacade(
        _live_client_factory(args, zone)(args.account), args.account, role.role
    )
    directory.mkdir(parents=True, exist_ok=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_file_lock(lock, timeout_sec=0), exclusive_file_lock(out_lock, timeout_sec=0):
        reader = PoliteReader(client, wait_sec=_CATALOG_WAIT_SEC, interval_sec=_CATALOG_PAUSE_SEC)
        if known is not None:
            return add_settings(reader, known, out)
        return collect_catalog(
            reader,
            partial=partial,
            out=out,
            region=args.region,
            universe=args.universe,
            delay=args.delay,
            datasets=datasets,
        )


def _w05(args: argparse.Namespace, zone: _ZoneC) -> dict[str, Any]:
    campaign = _text(args.campaign_id, "campaign-id")
    if args.rounds < 1 or args.start_round < 1:
        raise ValueError("rounds and start-round must both be positive")
    reports = args.reports_dir or zone.home / "reports"
    zone.check(reports)
    zone.check_mode(reports)
    report = report_path(reports, "wq_submittable", campaign)
    zone.check_db_paths(budget=True, outputs=[report, report.with_suffix(".md")])
    read_entries(report, campaign, zone.mode, w05_lines)  # refuse a bad file before any spending
    seeds = (
        [_candidate(row) for row in _list(_read_json(args.seeds_file), "seeds")]
        if args.seeds_file is not None
        else None
    )
    refuse = _send_rule(load_catalog(args.catalog_file) if args.catalog_file else None)
    for seed in seeds or []:
        if problem := refuse(complete_settings(seed.settings)):
            raise PolicyViolationError(f"Seed {seed.expression}: {problem}")
    runner = _runner(args, zone, refuse)
    engine = W05BaselineEngine(runner, wqb_root=zone.wqb_root, reports_dir=reports, mode=zone.mode)
    rounds: list[dict[str, Any]] = []
    run_error: str | None = None
    for num in range(args.start_round, args.start_round + args.rounds):
        try:
            result = engine.run_round(
                campaign_id=campaign,
                round_num=num,
                extra_seeds=seeds if num == args.start_round else None,
            )
        except (Exception, KeyboardInterrupt) as exc:
            if not rounds:
                raise
            run_error = f"{type(exc).__name__}: {exc}"  # main still exits with 1
            break
        rounds.append(result)
        run_error = result["run_error"]
        if run_error or result["report_error"]:
            break  # spend nothing more while successes cannot be saved
    states: Counter[str] = Counter()
    for result in rounds:
        states.update(result["state_counts"])
    return {
        "mode": zone.mode,
        "campaign_id": campaign,
        "rounds": rounds,
        "total_candidates": sum(result["candidates"] for result in rounds),
        "total_sim_slots": sum(result["sim_slots_consumed"] for result in rounds),
        "state_counts": dict(states),
        "submittable_reports": list(
            dict.fromkeys(path for result in rounds for path in result["submittable_reports"])
        ),
        "report_error": rounds[-1]["report_error"],
        "run_error": run_error,
        "ledger_db": str(zone.ledger_db),
    }


def _tried_settings(ledger: AppendOnlyLedger, catalog: WQCatalog) -> dict[str, set[str]]:
    """The settings that earlier evolve runs searched with on this grid, by hypothesis.

    A row of an old version may lack a value. Then it counts for more, never for less: without
    settings as one more unknown set, without hypotheses (under "") for every one of them.
    What was sent counts even if its trial row is missing. The same settings count once.
    """
    limit = 100_000
    rows = ledger.query_events(filters={"event_type": "WQ_SEARCH_TRIAL"}, limit=limit)
    if len(rows) == limit:
        raise ValueError(f"more than {limit} recorded trials: the count would be incomplete")
    grid = _catalog_grid(catalog)
    found: dict[str, set[str]] = {}
    trials = [json.loads(row["payload_json"]) for row in rows]
    for trial in trials + WQZoneCLedgerMirror(ledger).searches():
        if trial.get("kind") == "robustness" or not trial.get("accepted", True):
            continue
        settings = trial.get("settings")
        if settings and not grid.items() <= settings.items():
            continue
        for name in trial.get("hypotheses") or [""]:
            found.setdefault(name, set()).add(settings_key(settings) if settings else "unknown")
    return found


def _tried_expressions(ledger: AppendOnlyLedger, catalog: WQCatalog) -> list[str]:
    """Every expression already sent or checked on this grid, by any command and campaign."""
    limit = 100_000
    grid = _catalog_grid(catalog)
    rows = ledger.query_events(table="wq_checks", filters=grid, limit=limit)
    if len(rows) == limit:
        raise ValueError(f"more than {limit} recorded checks: the tried list would be incomplete")
    summaries = [json.loads(row["payload_json"]).get("report_summary", {}) for row in rows]
    found = [s["expression"] for s in summaries if isinstance(s.get("expression"), str)]
    # Also those without a result yet, and those whose answer was lost: never sent again.
    found += [
        sim.expression
        for sim in WQZoneCLedgerMirror(ledger).simulations()
        if sim.expression and sim.settings and grid.items() <= sim.settings.items()
    ]
    return list(dict.fromkeys(found))


def _evolve(args: argparse.Namespace, zone: _ZoneC) -> dict[str, Any]:
    campaign = _text(args.campaign_id, "campaign-id")
    if args.sims < 1:
        raise ValueError("sims must be positive")
    report = report_path(zone.home / "reports", "wq_evolve", campaign)
    zone.check_db_paths(budget=True, outputs=[report, report.with_suffix(".md")])
    catalog = load_catalog(args.catalog_file)
    grid = _catalog_grid(catalog)
    if problem := _unknown_grid(grid):
        raise PolicyViolationError(problem)
    seeds = (
        [_candidate(row) for row in _list(_read_json(args.seeds_file), "seeds")]
        if args.seeds_file is not None
        else []
    )
    read_entries(report, campaign, zone.mode, evolve_lines)  # refuse a bad file before any spending
    policy, templates = load_policy(), load_templates()
    ledger, budget = _ledger_and_budget(args, zone)
    WQAccountRouter(args.accounts_config, budget).assert_tier2_allowed(args.account)
    mirror = WQZoneCLedgerMirror(ledger)
    engine = EvolveEngine(
        _runner(args, zone, _send_rule(catalog), (ledger, budget)),
        catalog,
        account=args.account,
        campaign_id=campaign,
        seed=args.seed,
        policy=policy,
        record=lambda trial: mirror.record_search_trial(trial, campaign_id=campaign),
        templates=templates,
        w1_seeds=seeds,
        prior_expressions=_tried_expressions(ledger, catalog),
        fixed_settings=_given_settings(args),
        prior_settings=_tried_settings(ledger, catalog),
    )
    output = {
        "mode": zone.mode,
        "campaign_id": campaign,
        "random_seed": args.seed,
        "submittable": engine.reports,
        "unconfirmed": engine.unconfirmed,  # shown here only, never saved as a list
        "report_path": None,
        "ledger_db": str(zone.ledger_db),
    }
    try:
        output |= engine.run(args.sims)
    except (Exception, KeyboardInterrupt) as exc:
        if not engine.reports and not engine.unconfirmed:
            raise
        output["run_error"] = f"{type(exc).__name__}: {exc}"  # main still exits with 1
    if engine.reports:
        output |= append_report(report, campaign, zone.mode, engine.reports, evolve_lines)
    return output


@dataclass(frozen=True)
class _FixtureCliRunner:
    stdout: str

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
        return CliInvocationResult(
            cli_provider=provider,
            model_name=model_name,
            raw_stdout=self.stdout,
            raw_stderr="",
            exit_code=0,
            wall_time_sec=0.0,
            prompt_sha256=sha256_hex(prompt_text),
            output_sha256=sha256_hex(self.stdout),
            quota_exhausted=False,
        )


class _ObservingModelGateway(ModelGateway):
    """Expose the single W1 skill's result to the CLI while the seeder handles deferral."""

    last_result: JobResult | None = None
    last_error: BudgetExceededError | CliQuotaExhaustedError | None = None

    def select_route(
        self, task_role: str, *, exclude_family: str | None = None, attempt: int = 1
    ) -> tuple[CliProvider, str, str]:
        try:
            return super().select_route(task_role, exclude_family=exclude_family, attempt=attempt)
        except (BudgetExceededError, CliQuotaExhaustedError) as exc:
            self.last_error = exc
            raise

    def execute_job(
        self,
        job: PromptJob,
        compiled_prompt: str,
        output_schema: dict[str, Any],
        *,
        work_dir: Path,
        exclude_family: str | None = None,
    ) -> JobResult:
        try:
            result = super().execute_job(
                job,
                compiled_prompt,
                output_schema,
                work_dir=work_dir,
                exclude_family=exclude_family,
            )
        except (BudgetExceededError, CliQuotaExhaustedError) as exc:
            self.last_error = exc
            raise
        self.last_result = result
        return result


def _w1(args: argparse.Namespace, zone: _ZoneC) -> dict[str, Any]:
    campaign = _text(args.campaign_id, "campaign-id")
    if args.check_account is not None and not args.live:
        raise ValueError("--check-account requires --live")
    if args.delay < 0:
        raise ValueError("delay must be non-negative")
    transcript_dir = zone.paths.root / "transcripts"
    zone.check(transcript_dir)
    out: Path | None = args.out
    zone.check_db_paths(budget=True, outputs=[] if out is None else [out])

    raw_atoms = yaml.safe_load(args.atoms_file.read_text(encoding="utf-8"))
    atoms = raw_atoms["atoms"] if isinstance(raw_atoms, dict) else raw_atoms
    public_atoms = [_mapping(atom, "atom") for atom in _list(atoms, "atoms")]
    usable = [atom for atom in filter_public_atoms_for_wq(public_atoms) if "atom_id" in atom]
    if not usable:
        raise ValueError("no usable Pool A public literature atoms with atom_id found")

    catalog = _mapping(_read_json(args.catalog_file), "catalog")
    allowed: AllowedSettings | None = None
    if "schema_version" in catalog:
        collected = WQCatalog.model_validate_json(args.catalog_file.read_text(encoding="utf-8"))
        grid = (collected.region, collected.universe, collected.delay)
        if grid != (args.region, args.universe, args.delay):
            raise ValueError(f"The catalogue is for {grid}, not for the requested grid")
        allowed = collected.allowed_settings
        catalog = {"schema_version": 1, **prompt_catalog(collected)}
    requested = {"region": args.region, "universe": args.universe, "delay": args.delay}
    fixed = _given_settings(args)
    # Without a collected catalogue nothing says that another grid exists, so none is simulated.
    grid_known = "schema_version" in catalog or args.check_account is None
    settings = complete_settings(requested | fixed)

    def refuse(settings: dict[str, Any]) -> str | None:
        problem = refusal(settings, allowed, grid=requested if grid_known else None)
        return problem or _unknown_grid(settings)

    if problem := refuse(settings):
        raise PolicyViolationError(problem)
    fields = {
        _text(field, "allowed field")
        for field in _list(catalog["allowed_fields"], "allowed_fields")
    }
    operators = {
        _text(op, "allowed operator") for op in _list(catalog["allowed_ops"], "allowed_ops")
    }
    categories = {
        field: _text(category, "field category")
        for field, category in _mapping(
            catalog.get("field_categories", {}), "field_categories"
        ).items()
    }
    runner: CliRunner
    if args.live:
        runner = SubprocessCliRunner()
    else:
        runner = _FixtureCliRunner(args.offline_response_file.read_text(encoding="utf-8"))
    ledger, budget = _ledger_and_budget(args, zone)
    if args.check_account is not None:
        WQAccountRouter(args.accounts_config, budget).assert_tier2_allowed(args.check_account)
    gateway = _ObservingModelGateway(
        args.routing_config, runner, budget, ledger, transcript_dir=transcript_dir, silo=SiloId.WQ
    )
    seeder = W1KnowledgeSeeder(gateway, WQZoneCLedgerMirror(ledger))
    candidates = seeder.propose_templates(
        region=_text(args.region, "region"),
        universe=_text(args.universe, "universe"),
        delay=args.delay,
        public_atoms=public_atoms,
        allowed_fields=fields,
        allowed_ops=operators,
        recent_families=[
            family.strip()
            for value in args.recent_families
            for family in value.split(",")
            if family.strip()
        ],
        campaign_id=campaign,
        field_categories=categories,
        allowed_settings=allowed,
        fixed_settings=fixed,
    )
    result = gateway.last_result
    if gateway.last_error is not None:
        raise PolicyViolationError(f"WQ_TEMPLATE skill failed: {gateway.last_error}")
    if result is None:
        raise PolicyViolationError("WQ_TEMPLATE skill failed: no result returned")
    if result.status is not JobStatus.OK:
        raise PolicyViolationError(f"WQ_TEMPLATE skill failed: {result.status.value}")

    records = [asdict(candidate) for candidate in candidates]
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(records, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    checked: dict[str, Any] = {}
    if args.check_account is not None:
        if not candidates:
            raise PolicyViolationError(
                "WQ_TEMPLATE returned no valid proposals. No simulation run."
            )
        checked["check"] = check = _check_one(
            _runner(args, zone, refuse, (ledger, budget)),
            candidates[0],
            campaign,
            args.check_account,
        )
        if "run_error" in check:
            checked["run_error"] = check["run_error"]
    return {
        **checked,
        "mode": "live" if args.live else "offline",
        "skill_status": result.status.value,
        "campaign_id": campaign,
        "candidate_count": len(candidates),
        "candidates": records,
        "out_path": str(out) if out is not None else None,
        "ledger_db": str(zone.ledger_db),
    }


def _outcome(value: object) -> WQSimOutcome:
    raw = _mapping(value, "outcome")
    snapshot = raw.get("tier2_result")
    tier2 = None
    if snapshot is not None:
        data = _mapping(snapshot, "tier2_result")
        tier2 = WQEvaluationResult(
            alpha_id=_text(data["alpha_id"], "alpha_id"),
            account_alias=_text(data["account_alias"], "account_alias"),
            account_role=_text(data["account_role"], "account_role"),
            lifecycle_state=WQLifecycleState(data["lifecycle_state"]),
            check_snapshot=WQCheckSnapshot.model_validate(data["check_snapshot"]),
            report_summary=_mapping(data["report_summary"], "report_summary"),
            checked_at_utc=_text(data["checked_at_utc"], "checked_at_utc"),
            corr_blocked_ids=tuple(
                _text(alpha, "corr_blocked_id")
                for alpha in _list(data.get("corr_blocked_ids", []), "corr_blocked_ids")
            ),
        )
    if type(raw["cache_hit"]) is not bool:
        raise ValueError("cache_hit must be boolean")
    alpha = raw["tier1_alpha_id"]
    return WQSimOutcome(
        candidate=_candidate(raw["candidate"]),
        tier1_account=_text(raw["tier1_account"], "tier1_account"),
        tier1_alpha_id=None if alpha is None else _text(alpha, "tier1_alpha_id"),
        tier1_state=WQLifecycleState(raw["tier1_state"]),
        tier1_metrics=_mapping(raw["tier1_metrics"], "tier1_metrics"),
        tier2_result=tier2,
        cache_hit=raw["cache_hit"],
        sim_slots_consumed=raw["sim_slots_consumed"],
    )


def _check_report_destination(out: Path, root: Path) -> None:
    target = out.absolute()
    root = root.absolute()
    if target == root or not target.is_relative_to(root) or ".." in target.relative_to(root).parts:
        raise PolicyViolationError("W2 report path must descend directly from the Zone C root")
    for path in (target, *target.parents):
        try:
            info = path.lstat()
        except (FileNotFoundError, NotADirectoryError):
            pass
        else:
            if _is_reparse_point(info):
                raise PolicyViolationError(
                    f"W2 report path cannot use a link or reparse point: {path}"
                )
            if path == target:
                raise PolicyViolationError(f"W2 report destination already exists: {path}")
            if not stat.S_ISDIR(info.st_mode):
                raise PolicyViolationError(f"W2 report ancestor must be a directory: {path}")
        if path == root:
            break


def _w2(args: argparse.Namespace, zone: _ZoneC) -> dict[str, Any]:
    """Score a JSON spec with arms, outcomes_by_arm and manual_submit_phases.

    "arms" is a list of W2ArmConfig objects. "outcomes_by_arm" maps each arm
    name to WQSimOutcome objects, including a candidate and optional
    tier2_result with WQCheckSnapshot in "check_snapshot". "manual_submit_phases"
    maps each arm to BEFORE_MANUAL_SUBMIT or AFTER_MANUAL_SUBMIT. Optional keys
    are "allow_cross_block" (boolean), "cli_calls_used_by_arm" (integer counts)
    and "realized_reward_usd_by_arm" (numbers or null).
    """
    out: Path = args.out_report
    zone.check_db_paths(budget=False, outputs=[out])
    raw = _mapping(_read_json(args.spec_file), "spec")
    arms = [W2ArmConfig(**_mapping(arm, "arm")) for arm in _list(raw["arms"], "arms")]
    names: list[str] = [arm.arm_name for arm in arms]
    names_set = set(names)
    if not arms or len(names_set) != len(arms):
        raise ValueError("arms must be non-empty and have distinct names")
    outcomes = _mapping(raw["outcomes_by_arm"], "outcomes_by_arm")
    if outcomes.keys() != names_set:
        raise ValueError("outcomes_by_arm must cover exactly the arms")
    phases = _mapping(raw["manual_submit_phases"], "manual_submit_phases")
    calls = _mapping(raw.get("cli_calls_used_by_arm", {}), "cli_calls_used_by_arm")
    rewards = _mapping(raw.get("realized_reward_usd_by_arm", {}), "realized_reward_usd_by_arm")
    if calls.keys() - names_set or rewards.keys() - names_set:
        raise ValueError("CLI calls and realized rewards must reference configured arms")
    cross_block = raw.get("allow_cross_block", False)
    if type(cross_block) is not bool:
        raise ValueError("allow_cross_block must be boolean")

    ledger = AppendOnlyLedger(zone.ledger_db, ZoneId.ZONE_C)
    runner = W2BenchmarkRunner(ledger)
    main_arms = [arm for arm in arms if arm.arm_name != "RANDOM_GRAMMAR_DIAG"]
    if not main_arms:
        raise ValueError("W2 comparison requires at least one non-diagnostic arm")
    for other in main_arms[1:]:
        runner.validate_fair_block(main_arms[0], other, allow_cross_block=cross_block)

    metrics: list[W2ArmMetrics] = []
    attempts: list[dict[str, dict[str, int]]] = []
    for arm in arms:
        rows = [_outcome(row) for row in _list(outcomes[arm.arm_name], arm.arm_name)]
        score = runner.compute_arm_metrics(
            arm,
            rows,
            cli_calls_used=calls.get(arm.arm_name, 0),
            realized_reward_usd=rewards.get(arm.arm_name),
        )
        validate_arm_metrics(score)
        metrics.append(score)
        attempts.append(runner.family_attempts(arm, rows))
    notes = runner.build_confounding_notes(arms, manual_submit_phases=phases)
    validate_report_evidence(metrics, parse_confounding_notes(notes, names))

    _check_report_destination(out, zone.paths.root)
    if ledger.db_path.is_relative_to(out.resolve()):
        raise PolicyViolationError("W2 report destination cannot also be a ledger directory")
    out.parent.mkdir(parents=True, exist_ok=True)
    ledger.db_path.parent.mkdir(parents=True, exist_ok=True)
    ledger.initialize()
    ids = [
        runner.record_arm_metrics(arm, score, family_attempts=families)
        for arm, score, families in zip(arms, metrics, attempts, strict=True)
    ]
    render_w2_comparison_report(metrics, confounding_notes=notes, out_path=out)
    return {
        "evidence_label": EVIDENCE_LABEL,
        "recorded_event_ids": ids,
        "report_path": str(out),
        "arms": names,
        "ledger_db": str(zone.ledger_db),
    }


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        module_guard.install_import_guard()
        zone = _zone_context(args)
        commands = {
            "status": _status,
            "login": _login,
            "check": _check,
            "correlation": _correlation,
            "recover": _recover,
            "catalog": _catalog,
            "w05": _w05,
            "evolve": _evolve,
            "w1": _w1,
            "w2": _w2,
        }
        # The pinned client logs private challenge URLs and HTTP bodies on failures.
        loggers = [
            logging.getLogger(name) for name in ("genomicwqb.wqb_api", "urllib3.connectionpool")
        ]
        previous = {logger: logger.disabled for logger in loggers}
        for logger in loggers:
            logger.disabled = True
        try:
            output = commands[args.command](args, zone)
        finally:
            for logger, disabled in previous.items():
                logger.disabled = disabled
        sys.stdout.buffer.write((json.dumps(output, ensure_ascii=False) + "\n").encode("utf-8"))
        sys.stdout.flush()
        errors = [output[key] for key in ("run_error", "report_error") if output.get(key)]
        if errors:
            raise QuantOSException("; ".join(errors))
        if args.command == "catalog" and output.get("failed_datasets"):
            return 1
    except (
        QuantOSException,
        ZoneAccessDeniedError,
        AccountRoleError,
        ZoneIsolationFilterError,
        ValueError,
        TypeError,
        KeyError,
        OSError,
        ImportError,
        sqlite3.Error,
        yaml.YAMLError,
    ) as exc:
        sys.stderr.buffer.write(
            f"{type(exc).__name__}: {exc}\n".encode("utf-8", errors="backslashreplace")
        )
        sys.stderr.flush()
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
