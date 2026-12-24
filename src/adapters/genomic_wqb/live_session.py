"""Live BRAIN transport and interactive login for the pinned, guarded client."""

from __future__ import annotations

import re
import sys
from typing import Any
from urllib.parse import urlsplit

import requests

from core.exceptions import PolicyViolationError
from silos.worldquant.judge import _is_summary_fallback_response


class BrainSession(requests.Session):
    """Preserve useful diagnostics when the pinned client returns None on HTTP errors."""

    def __init__(self, *, login: bool) -> None:
        super().__init__()
        self.login = login
        self.error: str | None = None
        self.status: int | None = None
        self.retry_after: str | None = None

    def explain(self, value: object) -> str:
        """The filtered message, or a note that the filter hid it. Never the hidden text."""
        shown = self.message(value)
        if shown or not isinstance(value, str) or not value.strip():
            return shown
        reason = "a link" if re.search(r"(?i)https?://", value) else "private session data"
        return f"message hidden: contained {reason}"

    def message(self, value: object) -> str:
        if not isinstance(value, str):
            return ""
        # Only show simulation diagnostics. Never log HTTP bodies, headers or URLs.
        if re.search(r"(?i)https?://|password|cookie|token\s*[:=]|authorization|inquiry|@", value):
            return ""
        if isinstance(self.auth, requests.auth.HTTPBasicAuth):
            for secret in (self.auth.username, self.auth.password):
                if secret and str(secret) in value:
                    return ""
        return " ".join(value.split())[:400]

    def send(self, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        target = urlsplit(request.url or "")
        if target.scheme != "https" or target.netloc != "api.worldquantbrain.com":
            raise PolicyViolationError("Refused non-BRAIN request")
        if request.method == "POST" and target.path == "/authentication" and not self.login:
            raise PolicyViolationError("Session expired. Run login first.")
        self.error = self.status = self.retry_after = None
        try:
            response = super().send(request, **kwargs)
        except requests.Timeout:
            self.error = "BRAIN request timed out"
            raise
        except requests.RequestException:
            self.error = "BRAIN connection failed"
            raise
        self.status = response.status_code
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
                if detail := self.message(body):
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
                    or _is_summary_fallback_response(data, False)
                    or str(data.get("status", "")).upper() in {"ERROR", "PENDING", "UNVERIFIED"}
                    or isinstance(data.get("max"), bool)
                ):
                    self.error = "Unverified BRAIN response"
        return response


def authenticate(client: Any, alias: str, *, login: bool) -> None:
    """Only an explicit login may mint or resolve a challenge. Never poll the link."""
    session: BrainSession = client.session
    hint = f"Run login --account {alias}"
    if not login and client.pending_persona(resolve=False):
        raise PolicyViolationError(f"Persona pending. {hint}")
    if not client.authenticate():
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
