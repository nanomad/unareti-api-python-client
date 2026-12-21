"""Synchronous HTTP client for the Unareti PCF "misure" API.

Flow: requestToken -> requestExport (returns a ticket) -> requestResult (poll until
the zip file is ready).
"""

from __future__ import annotations

import io
import json
import os
import time
import zipfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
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
from unareti.errors import UnaretiTimeoutError

__all__ = ["DEFAULT_BASE_URL", "ExportResult", "Mode", "SupplyPoint", "UnaretiClient"]


@dataclass(frozen=True)
class ExportResult:
    ticket: str
    content: bytes | None
    """The zip archive, or None while the export is still being processed."""
    message: str = ""

    @property
    def ready(self) -> bool:
        return self.content is not None

    def _zip(self) -> zipfile.ZipFile:
        if self.content is None:
            raise ValueError(f"export {self.ticket} is not ready")
        return zipfile.ZipFile(io.BytesIO(self.content))

    def file_names(self) -> list[str]:
        with self._zip() as zf:
            return zf.namelist()

    def save(self, path: str | Path) -> Path:
        if self.content is None:
            raise ValueError(f"export {self.ticket} is not ready")
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(self.content)
        return path

    def extract(self, directory: str | Path) -> list[Path]:
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        with self._zip() as zf:
            zf.extractall(directory)
            return [directory / name for name in zf.namelist()]


class UnaretiClient:
    """Synchronous client. Use it as a context manager, or call close()."""

    def __init__(
        self,
        client_id: str,
        secret_id: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 60.0,
        transport: httpx.BaseTransport | None = None,
        token_cache: str | Path | None = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ):
        """token_cache: optional JSON file that keeps the token between processes,
        so that separate runs reuse a valid token instead of requesting a new one."""
        if not client_id or not secret_id:
            raise ValueError("client_id and secret_id are required")
        self._client_id = client_id
        self._secret_id = secret_id
        if not base_url.endswith("/"):
            base_url += "/"
        self._http = httpx.Client(
            base_url=base_url,
            timeout=timeout,
            transport=transport,
            headers=JSON_HEADERS,
        )
        self._clock = clock
        self._sleep = sleep
        self._token: str | None = None
        self._token_expires_at = 0.0
        self._token_cache = Path(token_cache) if token_cache else None
        self._load_cached_token()

    def _load_cached_token(self) -> None:
        if not self._token_cache or not self._token_cache.is_file():
            return
        try:
            entry = json.loads(self._token_cache.read_text()).get(self._client_id) or {}
        except (OSError, ValueError, AttributeError):
            return
        if entry.get("token") and float(entry.get("expires_at", 0)) > self._clock():
            self._token = entry["token"]
            self._token_expires_at = float(entry["expires_at"])

    def _store_cached_token(self) -> None:
        if not self._token_cache:
            return
        data: dict[str, Any]
        try:
            data = json.loads(self._token_cache.read_text())
            if not isinstance(data, dict):
                data = {}
        except (OSError, ValueError):
            data = {}
        if self._token:
            data[self._client_id] = {
                "token": self._token,
                "expires_at": self._token_expires_at,
            }
        else:
            data.pop(self._client_id, None)
        self._token_cache.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self._token_cache, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)

    def __enter__(self) -> UnaretiClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    # -- low level ---------------------------------------------------------

    def _post(
        self, endpoint: str, payload: dict[str, Any], token: str | None = None
    ) -> httpx.Response:
        headers = {"Authorization": token} if token else None
        return self._http.post(endpoint, json=payload, headers=headers)

    def _authorized_post(
        self, endpoint: str, payload: dict[str, Any]
    ) -> httpx.Response:
        """POST with the cached token. On 401, get a new token and retry once."""
        response = self._post(endpoint, payload, self.token())
        if response.status_code == httpx.codes.UNAUTHORIZED:
            self.invalidate_token()
            response = self._post(endpoint, payload, self.token())
        return response

    # -- API ---------------------------------------------------------------

    def request_token(self) -> str:
        """Call requestToken and return a new token (no caching)."""
        return token_from(
            self._post(
                "requestToken",
                {"clientId": self._client_id, "secretId": self._secret_id},
            )
        )

    def token(self) -> str:
        """Return a cached token, requesting a new one when it is about to expire."""
        if self._token is None or self._clock() >= self._token_expires_at:
            self._token = self.request_token()
            self._token_expires_at = self._clock() + TOKEN_TTL_SECONDS
            self._store_cached_token()
        return self._token

    def invalidate_token(self) -> None:
        self._token = None
        self._store_cached_token()

    def request_export(
        self,
        mode: Mode | str,
        date_from: date,
        date_to: date,
        supply_points: Iterable[SupplyPoint],
    ) -> str:
        """Book an export and return its ticket.

        If the same export is already being processed, the API answers 400 with
        the existing ticket; that ticket is returned.
        """
        payload = export_payload(mode, date_from, date_to, supply_points)
        return ticket_from(self._authorized_post("requestExport", payload))

    def request_result(self, ticket: str) -> ExportResult:
        """Check an export once. The result has content=None while it is pending."""
        raw = result_from(self._authorized_post("requestResult", {"ticket": ticket}))
        return ExportResult(ticket=ticket, content=raw.content, message=raw.message)

    def wait_for_result(
        self,
        ticket: str,
        *,
        poll_interval: float = 300.0,
        timeout: float = 60 * 60.0,
        on_poll: Callable[[ExportResult], None] | None = None,
    ) -> ExportResult:
        """Poll requestResult until the file is ready or the timeout passes."""
        deadline = self._clock() + timeout
        while True:
            result = self.request_result(ticket)
            if result.ready:
                return result
            if on_poll:
                on_poll(result)
            if self._clock() + poll_interval > deadline:
                raise UnaretiTimeoutError(
                    f"export {ticket} not ready after {timeout:.0f}s"
                    + (f": {result.message}" if result.message else "")
                )
            self._sleep(poll_interval)

    def export(
        self,
        mode: Mode | str,
        date_from: date,
        date_to: date,
        supply_points: Iterable[SupplyPoint],
        **wait_kwargs: Any,
    ) -> ExportResult:
        """Book an export and wait for it. wait_kwargs go to wait_for_result."""
        ticket = self.request_export(mode, date_from, date_to, supply_points)
        return self.wait_for_result(ticket, **wait_kwargs)
