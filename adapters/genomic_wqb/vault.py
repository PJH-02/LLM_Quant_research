"""Zone C credential vault for WorldQuant BRAIN accounts (06 §8.7, 03 §7).

Credentials are Fernet-encrypted ``{"alias", "email", "password"}`` JSON documents stored in
the Zone C ``vault_dir`` from ``policies/zones.yaml``. Only a Zone C actor may open the vault;
every path is checked with :func:`core.zones.assert_zone_boundary` before it is touched and is
never allowed inside a git work tree (so no key or ciphertext can land in this repository or
in the GenomicWQB checkout). Missing keys and undecryptable data fail closed.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from core.contracts import ZoneId
from core.exceptions import PolicyViolationError, QuantOSException, ZoneAccessDeniedError
from core.zones import ZonePaths, assert_zone_boundary, load_zone_config

__all__ = [
    "VaultCorruptedError",
    "VaultCredentialMissingError",
    "VaultError",
    "VaultKeyMissingError",
    "WqbCredentialVault",
    "WqbCredentials",
]

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_ZONE_CONFIG = _REPO_ROOT / "policies" / "zones.yaml"
_KEY_FILENAME = "wq_vault.fernet.key"
_CREDENTIAL_SUFFIX = ".wqcred"
_ALIAS_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}")
_SECRET_MODE = 0o600


class VaultError(QuantOSException):
    """Base class for credential vault failures."""


class VaultKeyMissingError(VaultError):
    """The Fernet master key has not been initialised."""


class VaultCredentialMissingError(VaultError):
    """No credentials are stored for the requested alias."""


class VaultCorruptedError(VaultError):
    """The key or a stored credential cannot be decoded; nothing is returned."""


@dataclass(frozen=True)
class WqbCredentials:
    alias: str
    email: str
    password: str = field(repr=False)


def _validate_alias(alias: str) -> str:
    if (
        not isinstance(alias, str)
        or not _ALIAS_RE.fullmatch(alias)
        or alias.endswith(".")
        or ".." in alias
    ):
        raise ValueError(f"invalid WQ account alias: {alias!r}")
    return alias


def _git_work_tree(path: Path) -> Path | None:
    resolved = path.resolve(strict=False)
    for candidate in (resolved, *resolved.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def _write_secret(path: Path, payload: bytes, *, exclusive: bool) -> None:
    """Write ``payload`` with owner-only permissions (POSIX) via an atomic replace."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    if exclusive:
        fd = os.open(path, flags, _SECRET_MODE)
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        return
    # pid + random token: concurrent writers in one process (threads) never share a name.
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(6)}.tmp")
    fd = os.open(tmp, flags, _SECRET_MODE)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    if sys.platform != "win32":
        os.chmod(path, _SECRET_MODE)


class WqbCredentialVault:
    """Fernet-encrypted per-alias credential store bounded to Zone C."""

    def __init__(
        self,
        actor_zone: ZoneId,
        *,
        zone_map: Mapping[ZoneId, ZonePaths] | None = None,
        config_path: Path | None = None,
        override_root: Path | None = None,
    ) -> None:
        if zone_map is None:
            zone_map = load_zone_config(config_path or _DEFAULT_ZONE_CONFIG, override_root)
        self._zone_map: dict[ZoneId, ZonePaths] = dict(zone_map)
        if actor_zone is not ZoneId.ZONE_C:
            raise ZoneAccessDeniedError(
                f"{getattr(actor_zone, 'value', actor_zone)} may not open the WQ credential vault"
            )
        zone_c = self._zone_map.get(ZoneId.ZONE_C)
        if zone_c is None or zone_c.vault_dir is None:
            raise PolicyViolationError("ZONE_C.vault_dir is not configured")
        self._actor = actor_zone
        self._vault_dir = zone_c.vault_dir
        self._key_path = self._vault_dir / _KEY_FILENAME
        self._check_path(self._vault_dir)
        self._check_path(self._key_path)

    @property
    def vault_dir(self) -> Path:
        return self._vault_dir

    @property
    def key_path(self) -> Path:
        return self._key_path

    def _check_path(self, path: Path) -> None:
        assert_zone_boundary(self._actor, path, self._zone_map)
        assert_zone_boundary(ZoneId.ZONE_C, path, self._zone_map)
        repo = _git_work_tree(path)
        if repo is not None:
            raise PolicyViolationError(
                f"WQ vault path lies inside the git work tree {repo}; refusing: {path}"
            )

    def credential_path(self, alias: str) -> Path:
        path = self._vault_dir / f"{_validate_alias(alias)}{_CREDENTIAL_SUFFIX}"
        self._check_path(path)
        return path

    def _ensure_dir(self) -> None:
        self._check_path(self._vault_dir)
        self._vault_dir.mkdir(parents=True, exist_ok=True)
        if sys.platform != "win32":
            os.chmod(self._vault_dir, 0o700)
        self._check_path(self._vault_dir)

    def init_key(self) -> Path:
        """Create the master key once; an existing key is validated, never overwritten."""
        self._ensure_dir()
        self._check_path(self._key_path)
        if self._key_path.exists():
            self._fernet()
            return self._key_path
        try:
            _write_secret(self._key_path, Fernet.generate_key(), exclusive=True)
        except FileExistsError:
            pass  # created concurrently: validated below
        self._fernet()
        return self._key_path

    def _fernet(self) -> Fernet:
        self._check_path(self._key_path)
        try:
            key = self._key_path.read_bytes().strip()
        except FileNotFoundError:
            raise VaultKeyMissingError(
                f"WQ vault key not initialised: {self._key_path} (call init_key)"
            ) from None
        try:
            return Fernet(key)
        except (ValueError, TypeError):
            raise VaultCorruptedError(
                f"WQ vault key is not a valid Fernet key: {self._key_path}"
            ) from None

    def store_credentials(self, alias: str, email: str, password: str) -> Path:
        path = self.credential_path(alias)
        if not isinstance(email, str) or not email.strip():
            raise ValueError("email must be a non-empty string")
        if not isinstance(password, str) or not password:
            raise ValueError("password must be a non-empty string")
        fernet = self._fernet()
        self._ensure_dir()
        document = json.dumps(
            {"alias": alias, "email": email, "password": password}, ensure_ascii=False
        )
        _write_secret(path, fernet.encrypt(document.encode("utf-8")), exclusive=False)
        return path

    def load_credentials(self, alias: str) -> WqbCredentials:
        path = self.credential_path(alias)
        fernet = self._fernet()
        try:
            token = path.read_bytes()
        except FileNotFoundError:
            raise VaultCredentialMissingError(f"no WQ credentials stored for {alias!r}") from None
        try:
            document = json.loads(fernet.decrypt(token).decode("utf-8"))
        except (InvalidToken, UnicodeDecodeError, ValueError):
            raise VaultCorruptedError(
                f"stored WQ credentials for {alias!r} are unreadable"
            ) from None
        if (
            not isinstance(document, dict)
            or document.get("alias") != alias
            or not isinstance(document.get("email"), str)
            or not isinstance(document.get("password"), str)
        ):
            raise VaultCorruptedError(f"stored WQ credentials for {alias!r} are malformed")
        return WqbCredentials(alias=alias, email=document["email"], password=document["password"])
