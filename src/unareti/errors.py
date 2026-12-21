from typing import Any


class UnaretiError(Exception):
    """Base error for this package."""


class UnaretiApiError(UnaretiError):
    """The API answered with an HTTP error or with esito = 1."""

    def __init__(
        self, status_code: int, message: str, body: dict[str, Any] | None = None
    ):
        super().__init__(f"HTTP {status_code}: {message or 'no message'}")
        self.status_code = status_code
        self.message = message
        self.body = body or {}


class UnaretiAuthError(UnaretiApiError):
    """requestToken rejected the client ID or secret."""


class UnaretiFirewallError(UnaretiApiError):
    """The site's firewall rejected the request, usually for polling too fast."""


class UnaretiTimeoutError(UnaretiError):
    """The export was not ready before the wait timeout."""
