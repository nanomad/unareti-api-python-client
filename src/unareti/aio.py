"""Async client for the Unareti PCF "misure" API.

The httpx.AsyncClient is passed in and owned by the caller, so an application
(e.g. Home Assistant) can share its own HTTP client. No polling loop is built in:
call request_result on your own schedule. The site's firewall bans clients that
poll too often; every 5 minutes is safe.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from datetime import date
from typing import Any

import httpx

from unareti._protocol import (
    DEFAULT_BASE_URL,
    JSON_HEADERS,
    TOKEN_TTL_SECONDS,
    Mode,
    SupplyPoint,
    export_payload,
    result_from,
    ticket_from,
    token_from,
)
from unareti.client import ExportResult

__all__ = ["AsyncUnaretiClient"]


class AsyncUnaretiClient:
    def __init__(
        self,
        http: httpx.AsyncClient,
        client_id: str,
        secret_id: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        if not client_id or not secret_id:
            raise ValueError("client_id and secret_id are required")
        self._http = http
        self._client_id = client_id
        self._secret_id = secret_id
        self._base_url = base_url if base_url.endswith("/") else base_url + "/"
        self._timeout = timeout
        self._clock = clock
        self._token: str | None = None
        self._token_expires_at = 0.0

    async def _post(
        self, endpoint: str, payload: dict[str, Any], token: str | None = None
    ) -> httpx.Response:
        headers = dict(JSON_HEADERS)
        if token:
            headers["Authorization"] = token
        return await self._http.post(
            self._base_url + endpoint,
            json=payload,
            headers=headers,
            timeout=self._timeout,
        )

    async def _authorized_post(
        self, endpoint: str, payload: dict[str, Any]
    ) -> httpx.Response:
        """POST with the cached token. On 401, get a new token and retry once."""
        response = await self._post(endpoint, payload, await self.token())
        if response.status_code == httpx.codes.UNAUTHORIZED:
            self.invalidate_token()
            response = await self._post(endpoint, payload, await self.token())
        return response

    async def request_token(self) -> str:
        """Call requestToken and return a new token (no caching).

        Raises UnaretiAuthError when the credentials are rejected.
        """
        return token_from(
            await self._post(
                "requestToken",
                {"clientId": self._client_id, "secretId": self._secret_id},
            )
        )

    async def token(self) -> str:
        """Return a cached token, requesting a new one when it is about to expire."""
        if self._token is None or self._clock() >= self._token_expires_at:
            self._token = await self.request_token()
            self._token_expires_at = self._clock() + TOKEN_TTL_SECONDS
        return self._token

    def invalidate_token(self) -> None:
        self._token = None

    async def request_export(
        self,
        mode: Mode | str,
        date_from: date,
        date_to: date,
        supply_points: Iterable[SupplyPoint],
    ) -> str:
        """Book an export and return its ticket (an existing one if the same
        export is already being processed)."""
        payload = export_payload(mode, date_from, date_to, supply_points)
        return ticket_from(await self._authorized_post("requestExport", payload))

    async def request_result(self, ticket: str) -> ExportResult:
        """Check an export once. The result has content=None while it is pending."""
        raw = result_from(
            await self._authorized_post("requestResult", {"ticket": ticket})
        )
        return ExportResult(ticket=ticket, content=raw.content, message=raw.message)
