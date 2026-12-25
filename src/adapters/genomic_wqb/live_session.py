"""Live BRAIN transport and interactive login for the pinned, guarded client."""

from __future__ import annotations

import re
import sys
from typing import Any
from urllib.parse import urljoin, urlsplit

import requests
from urllib3.exceptions import NewConnectionError

from core.exceptions import PolicyViolationError
from silos.worldquant.check_response import has_fallback_marker


def safe_text(value: object, secrets: tuple[object, ...] = ()) -> str:
    """BRAIN text that may be shown, or a note that it was hidden. Never the hidden text."""
    if not isinstance(value, str):
        return "" if value is None else f"message hidden: it is a {type(value).__name__}"
    if re.search(r"(?i)https?://", value):
        return "message hidden: contained a link"
    if re.search(r"(?i)password|cookie|token\s*[:=]|authorization|inquiry|@", value) or any(
        secret and str(secret) in value for secret in secrets
    ):
        return "message hidden: contained private session data"
    return " ".join(value.split())[:400]


def _never_connected(exc: requests.RequestException) -> bool:
    """Whether the request cannot have left this computer."""
    if isinstance(exc, requests.ConnectTimeout):
        return True
    reason = getattr(exc.args[0], "reason", None) if exc.args else None
    return isinstance(reason, NewConnectionError)


def simulation_url(location: str | None) -> str | None:
    """The full address of a simulation, or None if the Location is not one on BRAIN."""
    url = urljoin("https://api.worldquantbrain.com/", location or "")
    target = urlsplit(url)
    known = (target.scheme, target.netloc) == ("https", "api.worldquantbrain.com")
    return url if known and target.path.startswith("/simulations/") else None


class BrainSession(requests.Session):
    """Preserve useful diagnostics when the pinned client returns None on HTTP errors."""

    def __init__(self, *, login: bool) -> None:
        super().__init__()
        self.login = login
        self.error: str | None = None
        self.status: int | None = None
        self.retry_after: str | None = None
        self.alpha_settings: object = None  # of the alpha that the last request read
        # A simulation was sent, and nothing proves that BRAIN refused it.
        self.unanswered_post = False
        # Of the last simulation, if BRAIN accepted it. Kept until the next one is sent, so that
        # an interrupt on the way to the ledger cannot lose it.
        self.accepted_location: str | None = None

    def explain(self, value: object) -> str:
        auth = self.auth
        if isinstance(auth, requests.auth.HTTPBasicAuth):
            return safe_text(value, (auth.username, auth.password))
        return safe_text(value)

    def send(self, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        target = urlsplit(request.url or "")
        if target.scheme != "https" or target.netloc != "api.worldquantbrain.com":
            raise PolicyViolationError("Refused non-BRAIN request")
        if request.method == "POST" and target.path == "/authentication" and not self.login:
            raise PolicyViolationError("Session expired. Run login first.")
        self.error = self.status = self.retry_after = self.alpha_settings = None
        simulation = request.method == "POST" and target.path == "/simulations"
        if simulation:
            self.accepted_location = None
        self.unanswered_post = simulation
        try:
            response = super().send(request, **kwargs)
        except requests.RequestException as exc:
            timeout = isinstance(exc, requests.Timeout)
            self.error = "BRAIN request timed out" if timeout else "BRAIN connection failed"
            if _never_connected(exc):
                self.unanswered_post = False
            raise
        self.status = response.status_code
        # An error of the server or of a gateway says nothing about the job behind it.
        taken = simulation and response.ok and simulation_url(response.headers.get("Location"))
        if taken:
            self.accepted_location = taken  # before the next line, so that one of them always holds
        self.unanswered_post = simulation and not taken and not 300 <= self.status < 500
        self.retry_after = response.headers.get("Retry-After")
        if response.status_code == 429:
            self.error = "BRAIN concurrency or rate limit (HTTP 429). Retry later."
        elif response.status_code in (401, 403):
            self.error = f"BRAIN HTTP {response.status_code}. Check permissions or run login again."
        elif not response.ok:
            self.error = f"BRAIN HTTP {response.status_code}"
            if target.path == "/simulations" and request.method == "POST":
                try:
                    body = response.json()
                except ValueError:
                    body = response.text
                if isinstance(body, dict):
                    body = body.get("message") or body.get("detail") or body.get("regular")
                if isinstance(body, list) and body:
                    body = body[0]
                if detail := self.explain(body):
                    self.error += f": {detail}"
        elif response.headers.get("Retry-After"):
            self.error = "BRAIN calculation pending (Retry-After)"
        elif target.path.startswith("/alphas/") and not target.path.endswith("/check"):
            # Harvest and correlation parsers discard the surrounding status and source.
            try:
                data = response.json()
            except ValueError:
                self.error = "Invalid BRAIN response"
            else:
                if (
                    not isinstance(data, dict)
                    or has_fallback_marker(data)
                    or str(data.get("status", "")).upper() in {"ERROR", "PENDING", "UNVERIFIED"}
                    or isinstance(data.get("max"), bool)
                ):
                    self.error = "Unverified BRAIN response"
                elif target.path.count("/") == 2:
                    self.alpha_settings = data.get("settings")
        return response


def _finished_before(client: Any) -> bool:
    """Complete a face check whose login ended before the user could say so. No new link."""
    pending = client.pending_persona(resolve=False) or {}
    # A marker of the silent refresh was never shown as a link, so nobody can have finished it.
    if not pending.get("inquiry") or pending.get("source") == "refresh":
        return False
    return bool(client.complete_persona(inquiry=pending["inquiry"]))


def authenticate(client: Any, alias: str, *, login: bool) -> None:
    """Only an explicit login may mint or resolve a challenge. Never poll the link."""
    session: BrainSession = client.session
    hint = f"Run login --account {alias}"
    if not login and client.pending_persona(resolve=False):
        raise PolicyViolationError(f"Persona pending. {hint}")
    if not (login and _finished_before(client)) and not client.authenticate():
        if not login:
            raise PolicyViolationError(f"Not logged in or session expired. {hint}")
        if not client.persona_required:
            raise PolicyViolationError(session.error or "BRAIN login failed. Check credentials.")
        if not sys.stdin.isatty() or not sys.stderr.isatty():
            raise PolicyViolationError(f"Persona pending. {hint} in a private terminal")
        pending = client.pending_persona(resolve=False)
        refresh = pending and pending.get("source") == "refresh"
        if not (refresh and client.mint_challenge()):
            target = urlsplit(client.persona_url or "")
            if (
                target.scheme != "https"
                or target.netloc != "api.worldquantbrain.com"
                or target.path != "/authentication/persona"
            ):
                raise PolicyViolationError("Invalid BRAIN Persona challenge")
            link = client.pending_persona(resolve=True)
            url = (link or {}).get("persona_url") or ""
            parsed = urlsplit(url)
            host = parsed.hostname or ""
            if (
                parsed.scheme != "https"
                or not (host == "withpersona.com" or host.endswith(".withpersona.com"))
                or any(ord(c) < 33 for c in url)
            ):
                raise PolicyViolationError(f"Persona link unavailable or expired. {hint} again")
            print("Open privately in your browser:", url, file=sys.stderr, flush=True)
            while True:
                print("After the face check, press Enter (q to stop).", file=sys.stderr, flush=True)
                answer = sys.stdin.readline()
                if not answer or answer.strip().lower() == "q":
                    raise PolicyViolationError(f"Persona pending. {hint} to resume")
                if client.complete_persona(inquiry=link["inquiry"]):
                    break
                if not client.pending_persona(resolve=False):
                    raise PolicyViolationError(f"Persona expired. {hint} again")
                if session.error and "HTTP 403" not in session.error:
                    raise PolicyViolationError(f"{session.error} Persona pending. {hint} to resume")
                print(
                    "Persona still pending. Finish the browser step before retrying.",
                    file=sys.stderr,
                )
    if login and not client._save_session():
        raise PolicyViolationError("BRAIN session could not be saved in Zone C")
