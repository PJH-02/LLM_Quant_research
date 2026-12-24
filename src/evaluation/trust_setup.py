"""One-time registration of the Zone B handoff key and the human approver key.

Run from an elevated shell after ``scripts/bootstrap_zones_windows.ps1``: the handoff key is
created inside the Zone B secrets directory, which ordinary accounts cannot write.

This command is the only supported writer of ``trust_anchors.yaml`` while it runs: do not edit
the file in another program until it has finished.
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import os
import subprocess
import sys
from collections.abc import Callable
from functools import partial
from getpass import getpass
from pathlib import Path
from uuid import uuid4

import yaml
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from core.contracts import ZoneId
from core.exceptions import PolicyViolationError
from core.paths import REPO_ROOT
from core.zones import ZonePaths, load_zone_config
from evaluation.freeze_trust import handoff_key_id, load_trust_anchors, public_key_b64
from evaluation.zone_b.freeze_handoff import provision_handoff_key

_HANDOFF_KEY = "freeze_handoff_ed25519.pem"


class TrustSetupError(PolicyViolationError):
    """A precondition failed; nothing was left behind."""


def _check_key_path(key_out: Path, zones: dict[ZoneId, ZonePaths], repo_root: Path) -> Path:
    path = key_out.resolve()
    protected = [repo_root.resolve(), *(zone.root.resolve() for zone in zones.values())]
    protected += [parent for parent in path.parents if (parent / ".git").exists()]
    if any(path.is_relative_to(root) for root in protected):
        raise TrustSetupError("the approver key must stay outside every repository and zone")
    if os.path.lexists(path):
        raise TrustSetupError(f"refusing to overwrite existing key {path}")
    return path


def _write_anchors(
    path: Path,
    expected: bytes,
    handoff_b64: str,
    human: Ed25519PublicKey,
    approver_id: str,
    display_name: str,
) -> None:
    key_id = handoff_key_id(Ed25519PublicKey.from_public_bytes(base64.b64decode(handoff_b64)))
    document = {
        "schema_version": "1.0",
        "zone_b_handoff_keys": [{"key_id": key_id, "public_key_b64": handoff_b64}],
        "human_approvers": [
            {
                "approver_id": approver_id,
                "display_name": display_name,
                "public_key_b64": public_key_b64(human),
            }
        ],
    }
    draft = path.with_name(f"{path.name}.{uuid4().hex}.new")
    stream = draft.open("x", encoding="utf-8", newline="\n")
    try:
        with stream:
            yaml.safe_dump(document, stream, sort_keys=False, allow_unicode=True)
        load_trust_anchors(draft)  # The production loader decides whether it is valid.
        # Two registrations cannot meet here: the handoff key file is created exclusively first
        # and exists until its owner has finished. This only detects an earlier manual edit;
        # editing the file during registration is not supported (see the module docstring).
        if path.read_bytes() != expected:
            raise TrustSetupError(f"{path} changed during registration; nothing was replaced")
        os.replace(draft, path)
    finally:
        draft.unlink(missing_ok=True)


def register_trust_anchors(
    *,
    zones: dict[ZoneId, ZonePaths],
    anchors_path: Path,
    key_out: Path,
    approver_id: str,
    display_name: str,
    password: bytes,
    verify_acls: Callable[[], None],
    repo_root: Path = REPO_ROOT,
) -> None:
    """Create both key pairs and pin their public halves, or leave nothing behind.

    ``verify_acls`` runs before any write and again on the finished handoff key.
    """
    if not password:
        raise TrustSetupError("the approver key password must not be empty")
    before = anchors_path.read_bytes()
    current = load_trust_anchors(anchors_path)
    if current.zone_b_handoff_keys or current.human_approvers:
        raise TrustSetupError(f"{anchors_path} already pins keys; rotation is not supported here")
    secrets = zones[ZoneId.ZONE_B].secrets_dir
    if secrets is None or not secrets.is_dir():
        raise TrustSetupError(
            "the Zone B secrets directory is missing or not accessible: run "
            "bootstrap_zones_windows.ps1 first and use an elevated shell"
        )
    if os.path.normcase(os.path.realpath(secrets)) != os.path.normcase(os.path.abspath(secrets)):
        raise TrustSetupError(f"the Zone B secrets directory is redirected: {secrets}")
    handoff_path = secrets / _HANDOFF_KEY
    if os.path.lexists(handoff_path):
        raise TrustSetupError(f"an unpinned handoff key already exists: {handoff_path}")
    key_path = _check_key_path(key_out, zones, repo_root)
    verify_acls()
    private = Ed25519PrivateKey.generate()
    encrypted = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.BestAvailableEncryption(password),
    )
    key_path.parent.mkdir(parents=True, exist_ok=True)
    created: list[Path] = []
    try:
        with key_path.open("xb") as stream:
            created.append(key_path)
            stream.write(encrypted)
        handoff_b64 = provision_handoff_key(zones[ZoneId.ZONE_B])
        created.append(handoff_path)
        verify_acls()  # The key is unencrypted: check the owner and ACL it really received.
        _write_anchors(
            anchors_path, before, handoff_b64, private.public_key(), approver_id, display_name
        )
    except BaseException:
        # Only files created by this call: a rerun must not trip over half a registration.
        for path in created:
            path.unlink(missing_ok=True)
        raise


def _console_encoding() -> str:
    """Code page in which a child PowerShell writes to a pipe (cp949 on Korean Windows)."""
    if sys.platform != "win32":
        return "utf-8"
    code_page = ctypes.windll.kernel32.GetConsoleOutputCP()
    return f"cp{code_page}" if code_page else "oem"


def _verify_zone_acls(zone_b: ZonePaths) -> None:
    """Refuse unless owners and ACLs of the configured zones are exactly right."""
    if zone_b.sealed_vault is None:
        raise TrustSetupError("Zone B has no sealed vault configured")
    # The script checks <base>/zone_b: it must be the very directory that receives the key.
    if (
        zone_b.root.name != "zone_b"
        or zone_b.secrets_dir != zone_b.root / "secrets"
        or zone_b.sealed_vault != zone_b.root / "sealed_vault"
    ):
        raise TrustSetupError(
            f"unsupported Zone B layout: {zone_b.root}, {zone_b.secrets_dir}, {zone_b.sealed_vault}"
        )
    script = REPO_ROOT / "scripts" / "verify_zone_acl.ps1"
    result = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script),
            "-BaseRoot",
            str(zone_b.root.parent),
            "-Recurse",
        ],
        capture_output=True,
        text=True,
        encoding=_console_encoding(),
        errors="replace",
        check=False,
    )
    if result.returncode != 0:
        raise TrustSetupError(
            "the zone ACLs do not verify; use an elevated shell after "
            f"bootstrap_zones_windows.ps1\n{result.stdout.strip()}"
        )


def _new_password(ask: Callable[[str], str]) -> bytes:
    first = ask("New approver key password: ")
    if first != ask("Repeat the password: "):
        raise TrustSetupError("the passwords do not match")
    return first.encode("utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--approver-id", required=True, help="for example human:alice")
    parser.add_argument("--display-name", required=True)
    parser.add_argument(
        "--key-out", type=Path, default=Path.home() / "QuantKeys" / "human_approver_ed25519.pem"
    )
    args = parser.parse_args(argv)
    if not sys.stdin.isatty():
        parser.exit(2, "an interactive terminal is required\n")
    anchors = REPO_ROOT / "policies" / "trust_anchors.yaml"
    print(f"Do not edit {anchors} until this command has finished.")
    try:
        zones = load_zone_config(REPO_ROOT / "policies" / "zones.yaml")
        verify = partial(_verify_zone_acls, zones[ZoneId.ZONE_B])
        verify()  # Before asking for a password.
        register_trust_anchors(
            zones=zones,
            anchors_path=anchors,
            key_out=args.key_out,
            approver_id=args.approver_id,
            display_name=args.display_name,
            password=_new_password(getpass),
            verify_acls=verify,
        )
    except (PolicyViolationError, OSError) as exc:
        parser.exit(1, f"FAIL: {exc}\n")
    print(f"registered: {anchors}\napprover key (back it up): {args.key_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
