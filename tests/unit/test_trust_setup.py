"""Trust anchor registration: isolated zones only, never the host's."""

from __future__ import annotations

import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import IO

import pytest
from cryptography.hazmat.primitives import serialization

from core.contracts import ZoneId
from core.zones import ZonePaths, load_zone_config
from evaluation import trust_setup
from evaluation.freeze_trust import (
    TrustAnchorError,
    handoff_key_id,
    load_trust_anchors,
    public_key_b64,
)
from evaluation.trust_setup import TrustSetupError, register_trust_anchors

REPO = Path(__file__).resolve().parents[2]
EMPTY = 'schema_version: "1.0"\nzone_b_handoff_keys: []\nhuman_approvers: []\n'


@pytest.fixture
def zones(tmp_path: Path) -> dict[ZoneId, ZonePaths]:
    zones = load_zone_config(REPO / "policies" / "zones.yaml", override_root=tmp_path / "zones")
    secrets = zones[ZoneId.ZONE_B].secrets_dir
    assert secrets is not None
    secrets.mkdir(parents=True)
    return zones


@pytest.fixture
def anchors(tmp_path: Path) -> Path:
    path = tmp_path / "trust_anchors.yaml"
    path.write_text(EMPTY, encoding="utf-8")
    return path


def _register(zones: dict[ZoneId, ZonePaths], anchors: Path, key: Path, **changes: object) -> None:
    arguments: dict[str, object] = {
        "approver_id": "human:tester",
        "display_name": "Tester",
        "password": b"secret",
        "verify_acls": lambda: None,
    }
    register_trust_anchors(
        zones=zones,
        anchors_path=anchors,
        key_out=key,
        **{**arguments, **changes},  # type: ignore[arg-type]
    )


def _leftovers(zones: dict[ZoneId, ZonePaths]) -> list[str]:
    secrets = zones[ZoneId.ZONE_B].secrets_dir
    assert secrets is not None
    return [path.name for path in secrets.glob("*.pem")]


def test_registration_pins_both_public_keys(
    zones: dict[ZoneId, ZonePaths], anchors: Path, tmp_path: Path
) -> None:
    key = tmp_path / "keys" / "human.pem"
    _register(zones, anchors, key)
    pinned = load_trust_anchors(anchors)
    raw = key.read_bytes()
    assert raw.startswith(b"-----BEGIN ENCRYPTED PRIVATE KEY-----")
    private = serialization.load_pem_private_key(raw, password=b"secret")
    assert public_key_b64(pinned.human_approvers["human:tester"]) == public_key_b64(
        private.public_key()  # type: ignore[arg-type]
    )
    assert _leftovers(zones) == ["freeze_handoff_ed25519.pem"]
    secrets = zones[ZoneId.ZONE_B].secrets_dir
    assert secrets is not None
    handoff = serialization.load_pem_private_key(
        (secrets / "freeze_handoff_ed25519.pem").read_bytes(), password=None
    ).public_key()
    assert {key: public_key_b64(value) for key, value in pinned.zone_b_handoff_keys.items()} == {
        handoff_key_id(handoff): public_key_b64(handoff)  # type: ignore[arg-type]
    }
    # A second registration must neither replace the pins nor write another key.
    before = anchors.read_bytes()
    with pytest.raises(TrustSetupError, match="already pins"):
        _register(zones, anchors, tmp_path / "keys" / "other.pem")
    assert anchors.read_bytes() == before and not (tmp_path / "keys" / "other.pem").exists()


def test_failed_registration_rolls_back_and_can_be_repeated(
    zones: dict[ZoneId, ZonePaths], anchors: Path, tmp_path: Path
) -> None:
    key = tmp_path / "human.pem"
    foreign = anchors.with_name("trust_anchors.yaml.new")
    foreign.write_text("someone else's draft", encoding="utf-8")
    with pytest.raises(TrustAnchorError):
        _register(zones, anchors, key, approver_id="not-a-human-id")
    assert anchors.read_text(encoding="utf-8") == EMPTY
    assert not key.exists() and _leftovers(zones) == []
    assert foreign.read_text(encoding="utf-8") == "someone else's draft"
    assert list(anchors.parent.glob("trust_anchors.yaml.*")) == [foreign]
    _register(zones, anchors, key)


def test_preconditions_are_checked_before_any_write(
    zones: dict[ZoneId, ZonePaths], anchors: Path, tmp_path: Path
) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    existing = tmp_path / "existing.pem"
    existing.write_text("keep", encoding="utf-8")
    for key, message in (
        (repo / "human.pem", "outside"),
        (zones[ZoneId.ZONE_A].root / "human.pem", "outside"),
        (existing, "overwrite"),
    ):
        with pytest.raises(TrustSetupError, match=message):
            _register(zones, anchors, key)
    with pytest.raises(TrustSetupError, match="empty"):
        _register(zones, anchors, tmp_path / "human.pem", password=b"")
    assert existing.read_text(encoding="utf-8") == "keep" and _leftovers(zones) == []
    secrets = zones[ZoneId.ZONE_B].secrets_dir
    assert secrets is not None
    secrets.rmdir()
    with pytest.raises(TrustSetupError, match="elevated"):
        _register(zones, anchors, tmp_path / "human.pem")


def test_mismatched_passwords_are_refused() -> None:
    answers = iter(["one", "two"])
    with pytest.raises(TrustSetupError, match="do not match"):
        trust_setup._new_password(lambda _: next(answers))


def test_concurrent_anchor_edit_is_not_overwritten(
    zones: dict[ZoneId, ZonePaths],
    anchors: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provision = trust_setup.provision_handoff_key

    def edit_meanwhile(paths: ZonePaths) -> str:
        anchors.write_text(EMPTY + "# operator edit\n", encoding="utf-8")
        return provision(paths)

    monkeypatch.setattr(trust_setup, "provision_handoff_key", edit_meanwhile)
    with pytest.raises(TrustSetupError, match="changed during"):
        _register(zones, anchors, tmp_path / "human.pem")
    assert anchors.read_text(encoding="utf-8").endswith("# operator edit\n")
    assert not (tmp_path / "human.pem").exists() and _leftovers(zones) == []


def test_failed_draft_write_leaves_nothing(
    zones: dict[ZoneId, ZonePaths],
    anchors: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def disk_full(_document: object, stream: IO[str], **_: object) -> None:
        stream.write("schema_version")
        raise OSError("disk full")

    monkeypatch.setattr(trust_setup.yaml, "safe_dump", disk_full)
    with pytest.raises(OSError, match="disk full"):
        _register(zones, anchors, tmp_path / "human.pem")
    assert list(anchors.parent.glob("trust_anchors.yaml*")) == [anchors]
    assert not (tmp_path / "human.pem").exists() and _leftovers(zones) == []


def test_second_registration_during_the_first_changes_nothing(
    zones: dict[ZoneId, ZonePaths],
    anchors: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The exclusive handoff key file serialises registrations up to the final replacement."""
    commit = trust_setup.os.replace

    def second_at_commit(source: Path, target: Path) -> None:
        with pytest.raises(TrustSetupError, match="unpinned handoff key"):
            _register(zones, anchors, tmp_path / "second.pem", approver_id="human:second")
        commit(source, target)

    monkeypatch.setattr(trust_setup.os, "replace", second_at_commit)
    _register(zones, anchors, tmp_path / "human.pem")
    assert list(load_trust_anchors(anchors).human_approvers) == ["human:tester"]
    assert not (tmp_path / "second.pem").exists()


@pytest.mark.parametrize("failing_call", [1, 2])
def test_unverified_acls_leave_nothing_behind(
    zones: dict[ZoneId, ZonePaths], anchors: Path, tmp_path: Path, failing_call: int
) -> None:
    """Checked before any write, and again on the key file that was really created."""
    keys_seen: list[list[str]] = []

    def verify() -> None:
        keys_seen.append(_leftovers(zones))
        if len(keys_seen) == failing_call:
            raise TrustSetupError("broad grant")

    with pytest.raises(TrustSetupError, match="broad grant"):
        _register(zones, anchors, tmp_path / "human.pem", verify_acls=verify)
    assert keys_seen == [[], ["freeze_handoff_ed25519.pem"]][:failing_call]
    assert anchors.read_text(encoding="utf-8") == EMPTY
    assert not (tmp_path / "human.pem").exists() and _leftovers(zones) == []


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are a Windows feature")
def test_redirected_secrets_directory_is_refused(
    zones: dict[ZoneId, ZonePaths], anchors: Path, tmp_path: Path
) -> None:
    secrets = zones[ZoneId.ZONE_B].secrets_dir
    assert secrets is not None
    secrets.rmdir()
    target = tmp_path / "elsewhere"
    target.mkdir()
    subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(secrets), str(target)], check=True)
    with pytest.raises(TrustSetupError, match="redirected"):
        _register(zones, anchors, tmp_path / "human.pem")
    assert list(target.iterdir()) == []


def test_verified_directory_must_be_the_one_that_gets_the_key(
    zones: dict[ZoneId, ZonePaths], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(trust_setup.subprocess, "run", lambda *_, **__: pytest.fail("not reached"))
    zone_b = zones[ZoneId.ZONE_B]
    renamed = zone_b.root.with_name("eval_zone")
    for changes in (
        {"root": renamed, "secrets_dir": renamed / "secrets"},
        {"secrets_dir": zone_b.root / "other"},
    ):
        with pytest.raises(TrustSetupError, match="unsupported Zone B layout"):
            trust_setup._verify_zone_acls(replace(zone_b, **changes))


def test_unverified_zone_acls_stop_the_command(
    zones: dict[ZoneId, ZonePaths], monkeypatch: pytest.MonkeyPatch
) -> None:
    commands: list[list[str]] = []

    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        return subprocess.CompletedProcess(command, 1, "FAIL: broad grant", "")

    monkeypatch.setattr(trust_setup.subprocess, "run", run)
    zone_b = zones[ZoneId.ZONE_B]
    with pytest.raises(TrustSetupError, match="broad grant"):
        trust_setup._verify_zone_acls(zone_b)
    # The configured directories are checked, not the script's defaults.
    assert commands[0][-5:] == [
        "-BaseRoot",
        str(zone_b.root.parent),
        "-VaultRoot",
        str(zone_b.sealed_vault),
        "-Recurse",
    ]
