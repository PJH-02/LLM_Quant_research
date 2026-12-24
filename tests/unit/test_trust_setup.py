"""Trust anchor registration: isolated zones only, never the host's."""

from __future__ import annotations

from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization

from core.contracts import ZoneId
from core.zones import ZonePaths, load_zone_config
from evaluation import trust_setup
from evaluation.freeze_trust import TrustAnchorError, load_trust_anchors, public_key_b64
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
    assert len(pinned.zone_b_handoff_keys) == 1
    assert _leftovers(zones) == ["freeze_handoff_ed25519.pem"]
    # A second registration must neither replace the pins nor write another key.
    before = anchors.read_bytes()
    with pytest.raises(TrustSetupError, match="already pins"):
        _register(zones, anchors, tmp_path / "keys" / "other.pem")
    assert anchors.read_bytes() == before and not (tmp_path / "keys" / "other.pem").exists()


def test_failed_registration_rolls_back_and_can_be_repeated(
    zones: dict[ZoneId, ZonePaths], anchors: Path, tmp_path: Path
) -> None:
    key = tmp_path / "human.pem"
    with pytest.raises(TrustAnchorError):
        _register(zones, anchors, key, approver_id="not-a-human-id")
    assert anchors.read_text(encoding="utf-8") == EMPTY
    assert not key.exists() and _leftovers(zones) == []
    assert not anchors.with_name("trust_anchors.yaml.new").exists()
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
