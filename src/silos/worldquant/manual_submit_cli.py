"""CLI to record human-executed manual WorldQuant BRAIN submissions in Zone C ledger (UD-04)."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from core.contracts import ZoneId
from core.paths import REPO_ROOT
from core.zones import assert_zone_boundary, load_zone_config
from registry.ledger import AppendOnlyLedger
from silos.worldquant.ledger_mirror import WQZoneCLedgerMirror

__all__ = ["build_parser", "main"]

_DEFAULT_ZONES_CONFIG = REPO_ROOT / "policies" / "zones.yaml"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m silos.worldquant.manual_submit_cli",
        description="Record human-executed manual BRAIN submissions in Zone C ledger (UD-04).",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    rec = subparsers.add_parser("record", help="Append a manual submission record to Zone C.")
    rec.add_argument("--alpha-id", required=True, help="WorldQuant BRAIN alpha ID.")
    rec.add_argument("--account", required=True, help="Account alias used for manual submission.")
    rec.add_argument(
        "--platform-confirmed",
        action="store_true",
        help="Mark submission_verification as PLATFORM_CONFIRMED instead of USER_REPORTED.",
    )
    rec.add_argument("--note", default="", help="Optional human note for the audit event.")
    rec.add_argument(
        "--zones-config",
        type=Path,
        default=_DEFAULT_ZONES_CONFIG,
        help="Path to zones.yaml configuration.",
    )
    rec.add_argument(
        "--override-root",
        type=Path,
        default=None,
        help="Optional zone override root directory (for isolated/test runs).",
    )
    rec.add_argument(
        "--ledger-db",
        type=Path,
        default=None,
        help="Optional Zone C ledger SQLite path (defaults to configured ZONE_C ledger_db).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.command == "record":
        zone_map = load_zone_config(args.zones_config, override_root=args.override_root)
        ledger_db: Path = (
            args.ledger_db if args.ledger_db is not None else zone_map[ZoneId.ZONE_C].ledger_db
        )
        assert_zone_boundary(ZoneId.ZONE_C, ledger_db, zone_map)
        ledger_db.parent.mkdir(parents=True, exist_ok=True)
        ledger = AppendOnlyLedger(ledger_db, ZoneId.ZONE_C)
        ledger.initialize()
        mirror = WQZoneCLedgerMirror(ledger)
        submission_id = mirror.record_manual_submission(
            args.alpha_id,
            args.account,
            platform_confirmed=bool(args.platform_confirmed),
            note=str(args.note),
        )
        verification = "PLATFORM_CONFIRMED" if args.platform_confirmed else "USER_REPORTED"
        output = {
            "submission_id": submission_id,
            "alpha_id": args.alpha_id,
            "account": args.account,
            "submission_status": "SUBMITTED",
            "submission_method": "MANUAL",
            "recorded_by": "HUMAN",
            "submission_verification": verification,
            "ledger_db": str(ledger_db),
        }
        sys.stdout.buffer.write((json.dumps(output, ensure_ascii=False) + "\n").encode("utf-8"))
        sys.stdout.flush()
        return 0

    parser.error(f"unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
