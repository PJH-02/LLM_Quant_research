"""W0 no-submit client: BRAIN alpha submission is blocked at the method and HTTP layers.

UD-04 / D-16 / R-28: no LLM, scheduler, adapter or worker may submit an alpha. The client
class returned by :func:`make_nosubmit_client_class` overrides the GenomicWQB submission
method with an unconditional :class:`SubmitForbiddenError` and hooks every HTTP path of its
``requests`` session (``request``, ``send``, the verb helpers and each mounted transport
adapter) so that any request aimed at the alpha submission endpoint is refused before a byte
is sent. :class:`SafeWqbSessionFacade` exposes only an explicit allowlist of research calls.
"""

from __future__ import annotations

import functools
import json
import os
import re
import threading
import unicodedata
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any, NoReturn, cast
from urllib.parse import unquote, urlsplit

from adapters.genomic_wqb.live_session import BrainSession, safe_text, simulation_url
from core.exceptions import PolicyViolationError, SubmitForbiddenError

__all__ = [
    "SAFE_FACADE_METHODS",
    "SUBMIT_URL_PATTERN",
    "SafeWqbSessionFacade",
    "assert_not_submit_url",
    "install_http_submit_guard",
    "is_submit_url",
    "make_nosubmit_client_class",
]

# Any path segment under an ``alphas`` collection that starts with the submit verb. The
# character class keeps the policy literal out of the source so the dev-gate AST audit stays
# meaningful; matching is applied to the decoded, normalised target (see ``is_submit_url``).
SUBMIT_URL_PATTERN = re.compile(r"(?:^|/)alphas(?:;[^/]*)?/+(?:[^/]*/+)*[s]ubmit", re.IGNORECASE)

SAFE_FACADE_METHODS: tuple[str, ...] = (
    "authenticate",
    "refresh_token",
    "seconds_to_expiry",
    "sim_quota",
    "accessible_operators",
    "accessible_datasets",
    "submit_simulation",
    "poll",
    "poll_once",
    "reload_session",
    "cancel",
    "harvest_alpha",
    "simulation_options",
    "check_alpha",
    "read_self_correlation",
    "read_prod_correlation",
    "get_json",
)
ACCOUNT_ROLES: frozenset[str] = frozenset({"research_consultant", "standard"})

_ENDED = (
    "COMPLETE",
    "WARNING",
    "ERROR",
    "FAIL",
)  # statuses after which a simulation stays as it is

_MAX_UNQUOTE_ROUNDS = 8
_GUARD_MARK = "_w0_nosubmit_guarded"
_VERBS = ("get", "post", "put", "patch", "delete", "head", "options")
_GUARD_LOCK = threading.RLock()


def _normalise_target(url: object) -> str | None:
    """Decode a request target the way a lenient server might; ``None`` if it never settles."""
    if isinstance(url, (bytes, bytearray)):
        text = bytes(url).decode("latin-1")
    else:
        text = str(url)
    for _ in range(_MAX_UNQUOTE_ROUNDS):
        decoded = unquote(text)
        if decoded == text:
            break
        text = decoded
    else:
        return None
    text = unicodedata.normalize("NFKC", text).replace("\\", "/")
    return "".join(ch for ch in text if not ch.isspace() and unicodedata.category(ch)[0] != "C")


def is_submit_url(url: object) -> bool:
    """True when ``url`` (absolute, relative, encoded or not) targets alpha submission."""
    normalised = _normalise_target(url)
    if normalised is None:  # pathological nesting of escapes: fail closed
        return True
    return SUBMIT_URL_PATTERN.search(normalised) is not None


def assert_not_submit_url(url: object) -> None:
    if is_submit_url(url):
        raise SubmitForbiddenError(f"blocked BRAIN alpha submission request (UD-04/D-16): {url!r}")


def _target_of(value: object) -> object:
    """The URL carried by a ``requests`` Request/PreparedRequest, or the value itself."""
    return getattr(value, "url", value)


def _argument(args: tuple[Any, ...], kwargs: dict[str, Any], index: int, name: str) -> object:
    if len(args) > index:
        return args[index]
    if name in kwargs:
        return kwargs[name]
    raise SubmitForbiddenError(f"cannot verify HTTP target ({name} missing); request refused")


def _guarded(
    func: Callable[..., Any], extract: Callable[[tuple[Any, ...], dict[str, Any]], object]
) -> Callable[..., Any]:
    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        assert_not_submit_url(_target_of(extract(args, kwargs)))
        return func(*args, **kwargs)

    setattr(wrapper, _GUARD_MARK, True)
    return wrapper


def _url_arg(args: tuple[Any, ...], kwargs: dict[str, Any]) -> object:
    return _argument(args, kwargs, 0, "url")


def _request_url_arg(args: tuple[Any, ...], kwargs: dict[str, Any]) -> object:
    return _argument(args, kwargs, 1, "url")


def _send_arg(args: tuple[Any, ...], kwargs: dict[str, Any]) -> object:
    return _argument(args, kwargs, 0, "request")


def _hook(obj: object, name: str, extract: Callable[..., object], *, required: bool) -> None:
    current = getattr(obj, name, None)
    if current is None:
        if required:
            raise SubmitForbiddenError(
                f"cannot install no-submit HTTP guard: {type(obj).__name__}.{name} missing"
            )
        return
    if getattr(current, _GUARD_MARK, False):
        return
    if not callable(current):
        raise SubmitForbiddenError(f"cannot install no-submit HTTP guard on {name}")
    try:
        setattr(obj, name, _guarded(current, extract))
    except (AttributeError, TypeError) as exc:
        raise SubmitForbiddenError(
            f"cannot install no-submit HTTP guard on {type(obj).__name__}.{name}"
        ) from exc


def _guard_adapter(adapter: object) -> None:
    _hook(adapter, "send", _send_arg, required=True)


def install_http_submit_guard(session: Any) -> Any:
    """Hook ``session`` in place so no request to the submission endpoint can be sent.

    Covers ``request``/``send``, the verb helpers, every mounted transport adapter and any
    adapter mounted later. Raises :class:`SubmitForbiddenError` if a hook cannot be placed.
    """
    with _GUARD_LOCK:
        _hook(session, "request", _request_url_arg, required=True)
        _hook(session, "send", _send_arg, required=True)
        for verb in _VERBS:
            _hook(session, verb, _url_arg, required=False)
        # Session.send resolves its transport through get_adapter(url=...): hook it as well so
        # an adapter placed straight into ``session.adapters`` is still behind the guard.
        _hook(session, "get_adapter", _url_arg, required=False)
        adapters = getattr(session, "adapters", None)
        if adapters is not None:
            for adapter in list(adapters.values()):
                _guard_adapter(adapter)
        mount = getattr(session, "mount", None)
        if mount is not None and not getattr(mount, _GUARD_MARK, False):
            original_mount = mount

            @functools.wraps(original_mount)
            def guarded_mount(prefix: str, adapter: Any) -> Any:
                _guard_adapter(adapter)
                return original_mount(prefix, adapter)

            setattr(guarded_mount, _GUARD_MARK, True)
            try:
                session.mount = guarded_mount
            except (AttributeError, TypeError) as exc:
                raise SubmitForbiddenError("cannot install no-submit guard on mount") from exc
        try:
            setattr(session, _GUARD_MARK, True)
        except (AttributeError, TypeError) as exc:
            raise SubmitForbiddenError("cannot mark session as no-submit guarded") from exc
    return session


def _within(child: Path, parent: Path) -> bool:
    try:
        child_n = os.path.normcase(str(child.resolve(strict=False)))
        parent_n = os.path.normcase(str(parent.resolve(strict=False)))
        return os.path.commonpath([child_n, parent_n]) == parent_n
    except ValueError:  # different drives
        return False


class _NoSubmitClientMixin:
    """Placed first in the MRO of the GenomicWQB client; see ``make_nosubmit_client_class``."""

    _w0_wqb_root: Path | None = None

    def __init__(
        self,
        email: str,
        password: str,
        session: Any = None,
        session_file: str | os.PathLike[str] | bool | None = None,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        # The upstream default persists cookies inside the GenomicWQB checkout: never allowed.
        if session_file is None or session_file is False:
            resolved: str | bool = False
        elif isinstance(session_file, bool):
            raise PolicyViolationError("session_file=True is not a path")
        else:
            target = Path(session_file)
            root = type(self)._w0_wqb_root
            if root is not None and _within(target, root):
                raise PolicyViolationError(
                    f"WQB session file may not live inside the GenomicWQB checkout: {target}"
                )
            resolved = str(target)
        cast(Any, super()).__init__(email, password, session, resolved, *args, **kwargs)

    @property
    def session(self) -> Any:
        current = self.__dict__.get("_w0_session")
        if current is None:
            raise AttributeError("session")
        if not getattr(current, _GUARD_MARK, False):
            install_http_submit_guard(current)
        return current

    @session.setter
    def session(self, value: Any) -> None:
        self.__dict__["_w0_session"] = install_http_submit_guard(value)

    def submit_alpha(self, *args: Any, **kwargs: Any) -> NoReturn:
        """BRAIN submit_alpha is permanently disabled for every automated actor (UD-04)."""
        raise SubmitForbiddenError("submit_alpha is forbidden: submit manually in BRAIN (UD-04)")

    def get_json(self, path: str, *args: Any, **kwargs: Any) -> Any:
        assert_not_submit_url(path)
        return cast(Any, super()).get_json(path, *args, **kwargs)


_CLASS_CACHE: dict[int, tuple[type, type]] = {}


def make_nosubmit_client_class(wqb_api_mod: ModuleType) -> type:
    """Subclass ``wqb_api_mod.WqbApiClient`` with method- and transport-level submit blocks."""
    base = getattr(wqb_api_mod, "WqbApiClient", None)
    if not isinstance(base, type):
        raise TypeError(f"{getattr(wqb_api_mod, '__name__', wqb_api_mod)!r} has no WqbApiClient")
    with _GUARD_LOCK:
        cached = _CLASS_CACHE.get(id(base))
        if cached is not None and cached[0] is base:
            return cached[1]
        module_file = getattr(wqb_api_mod, "__file__", None)
        wqb_root = Path(module_file).resolve().parents[1] if module_file else None
        cls = type(
            "NoSubmitWqbClient",
            (_NoSubmitClientMixin, base),
            {"__module__": __name__, "_w0_wqb_root": wqb_root},
        )
        _CLASS_CACHE[id(base)] = (base, cls)
        return cls


def _is_hardened_client(client: object) -> bool:
    """Genuine MRO hardening: an instance of exactly a class built by the factory.

    A marker attribute could be copied onto any class; subclasses of a hardened class could
    re-open the submission method. Only the factory's own classes are accepted.
    """
    if not isinstance(client, _NoSubmitClientMixin):
        return False
    with _GUARD_LOCK:
        hardened = [cls for _, cls in _CLASS_CACHE.values()]
    return any(type(client) is cls for cls in hardened)


class SafeWqbSessionFacade:
    """Allowlisted research surface over a hardened client; nothing else is reachable."""

    __slots__ = ("_account_alias", "_account_role", "_client")

    def __init__(self, client: Any, account_alias: str, account_role: str) -> None:
        if not _is_hardened_client(client):
            raise TypeError("SafeWqbSessionFacade requires a make_nosubmit_client_class client")
        if not isinstance(account_alias, str) or not account_alias.strip():
            raise ValueError("account_alias must be a non-empty string")
        if account_role not in ACCOUNT_ROLES:
            raise ValueError(f"unknown WQ account role {account_role!r}")
        self._client = client
        self._account_alias = account_alias
        self._account_role = account_role

    @property
    def account_alias(self) -> str:
        return self._account_alias

    @property
    def account_role(self) -> str:
        return self._account_role

    @property
    def request_error(self) -> str | None:
        session = self._client.session
        return session.error if isinstance(session, BrainSession) else None

    @property
    def http_status(self) -> int | None:
        session = self._client.session
        return session.status if isinstance(session, BrainSession) else None

    @property
    def retry_after(self) -> str | None:
        session = self._client.session
        return session.retry_after if isinstance(session, BrainSession) else None

    @property
    def answer_lost(self) -> bool:
        """The last simulation was sent and BRAIN may have taken it, but its answer is missing."""
        session = self._client.session
        return isinstance(session, BrainSession) and session.unanswered_post

    @property
    def accepted_location(self) -> str | None:
        """Address of the last simulation if BRAIN accepted it, also when its call was cut short."""
        session = self._client.session
        return session.accepted_location if isinstance(session, BrainSession) else None

    def explain(self, value: object) -> str:
        """BRAIN text through the secret filter. The only way it may reach a message."""
        session = self._client.session
        return session.explain(value) if isinstance(session, BrainSession) else safe_text(value)

    def authenticate(self, *args: Any, **kwargs: Any) -> Any:
        return self._client.authenticate(*args, **kwargs)

    def refresh_token(self, *args: Any, **kwargs: Any) -> Any:
        return self._client.refresh_token(*args, **kwargs)

    def seconds_to_expiry(self, *args: Any, **kwargs: Any) -> Any:
        return self._client.seconds_to_expiry(*args, **kwargs)

    def sim_quota(self, *args: Any, **kwargs: Any) -> Any:
        return self._client.sim_quota(*args, **kwargs)

    def accessible_operators(self, *args: Any, **kwargs: Any) -> Any:
        return self._client.accessible_operators(*args, **kwargs)

    def accessible_datasets(self, *args: Any, **kwargs: Any) -> Any:
        return self._client.accessible_datasets(*args, **kwargs)

    def submit_simulation(self, *args: Any, **kwargs: Any) -> Any:
        if not isinstance(self._client.session, BrainSession):
            return self._client.submit_simulation(*args, **kwargs)
        # The pinned client must never send a POST again by itself: after a 401 it would forget
        # that a timeout may hide an accepted job. Only a certain 401 or 403 is repeated, here.
        session = self._client.session
        session.status = session.accepted_location = None
        session.unanswered_post = False
        once = {"_retry_auth": True, "_retry_net": True}
        location = self._client.submit_simulation(*args, **kwargs, **once)
        if location is None and session.status in (401, 403) and self.reload_session():
            location = self._client.submit_simulation(*args, **kwargs, **once)
        if not location or location == "RATE_LIMITED":
            return location
        url = simulation_url(location)
        if url is None:  # it exists, but nobody can read it, so it counts as unanswered
            raise PolicyViolationError("Invalid BRAIN simulation Location")
        assert_not_submit_url(url)
        return url

    def poll(self, *args: Any, **kwargs: Any) -> Any:
        result = self._client.poll(*args, **kwargs)
        if isinstance(self._client.session, BrainSession) and isinstance(result, dict):
            result["message"] = self._client.session.explain(result.get("message"))
        return result

    def poll_once(self, progress_url: str) -> tuple[Any, bool]:
        """One read of a simulation and whether it has ended. Never waits and never cancels."""
        if not isinstance(self._client.session, BrainSession):
            return self.poll(progress_url), True
        target = urlsplit(progress_url)
        body = self.get_json(target.path + (f"?{target.query}" if target.query else ""), 0)
        if not isinstance(body, dict):
            return None, False
        message = self._client.session.explain(body.get("message"))
        return {**body, "message": message}, body.get("status") in _ENDED

    def reload_session(self) -> bool:
        """Read the session file again, in case another process has just logged in."""
        return bool(self._client._load_session())

    def simulation_details(self, progress_url: str) -> str:
        """Why a finished simulation failed, from one more read of its own progress URL."""
        session = self._client.session
        if not isinstance(session, BrainSession):
            return ""
        body = self.get_json(urlsplit(progress_url).path, 0)
        if not isinstance(body, dict):
            return f"reason could not be read: {session.error or 'no JSON object'}"
        found = []
        for key in ("message", "detail", "error", "errors", "reason", "location"):
            value = body.get(key)
            if value not in (None, "", [], {}):
                text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
                found.append(f"{key}: {session.explain(text)}")
        # Field names only: they show where BRAIN put a reason that is not read here yet.
        names = session.explain(", ".join(sorted(map(str, body))))
        return "; ".join(found) or f"BRAIN gave no reason (response fields: {names})"

    def cancel(self, *args: Any, **kwargs: Any) -> Any:
        return self._client.cancel(*args, **kwargs)

    def harvest_alpha(self, *args: Any, **kwargs: Any) -> Any:
        return self._client.harvest_alpha(*args, **kwargs)

    @property
    def described_alpha(self) -> dict[str, Any] | None:
        """The alpha as BRAIN described it to the last request, which the pinned parser drops.

        Empty if that request described none. None for an offline fixture, which has no BRAIN.
        """
        session = self._client.session
        return session.alpha if isinstance(session, BrainSession) else None

    def simulation_options(self) -> Any:
        """OPTIONS /simulations: what this account may simulate. None without a JSON answer."""
        response = self._client.session.options(
            "https://api.worldquantbrain.com/simulations", timeout=45
        )
        try:
            return response.json() if response.ok else None
        except ValueError:
            return None

    def check_alpha(self, *args: Any, **kwargs: Any) -> Any:
        return self._client.check_alpha(*args, **kwargs)

    def read_self_correlation(self, *args: Any, **kwargs: Any) -> Any:
        return self._client.read_self_correlation(*args, **kwargs)

    def read_prod_correlation(self, *args: Any, **kwargs: Any) -> Any:
        return self._client.read_prod_correlation(*args, **kwargs)

    def get_json(self, path: str, *args: Any, **kwargs: Any) -> Any:
        assert_not_submit_url(path)
        return self._client.get_json(path, *args, **kwargs)

    def submit_alpha(self, *args: Any, **kwargs: Any) -> NoReturn:
        """submit_alpha is never exposed: the user submits manually in BRAIN (UD-04, R-28)."""
        raise SubmitForbiddenError("submit_alpha is forbidden on SafeWqbSessionFacade (UD-04)")
