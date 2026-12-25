"""Domain failures shared by the research runtimes."""


class QuantOSException(Exception):
    """Base exception for Quant Research OS failures."""


class PolicyViolationError(QuantOSException):
    """An operation violates research policy."""


class ZoneAccessDeniedError(PermissionError):
    """The caller lacks permission to access a research zone."""


class LookaheadViolationError(QuantOSException):
    """Market data or an order violates causal time ordering."""


class BudgetExceededError(QuantOSException):
    """A request exceeds an available resource budget; ``provider`` is the CLI it concerns."""

    def __init__(self, message: str, provider: str | None = None) -> None:
        self.provider = provider
        super().__init__(message)


class HostStartFailedError(QuantOSException):
    """The host could not start a sandbox process, so the strategy never ran.

    Raised by the trusted parent only; nothing that a strategy does may lead to it.
    """


class CliQuotaExhaustedError(QuantOSException):
    """A subscription CLI has exhausted its quota."""

    def __init__(
        self, provider: str, cooldown_until_utc: str | None = None, detail: str = ""
    ) -> None:
        self.provider = provider
        self.cooldown_until_utc = cooldown_until_utc
        self.detail = detail

        message = f"{provider} CLI quota exhausted"
        if cooldown_until_utc is not None:
            message += f" until {cooldown_until_utc}"
        if detail:
            message += f": {detail}"
        super().__init__(message)


class SubmitForbiddenError(PolicyViolationError):
    """An automated actor attempted a manual-only submission operation."""


class SchemaValidationError(QuantOSException):
    """A payload failed validation against its domain schema."""


class AppendOnlyViolationError(PolicyViolationError):
    """An operation attempted to change or delete an existing ledger entry."""
