"""Request building and response parsing shared by the sync and async clients."""

from __future__ import annotations

import base64
import calendar
import enum
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from typing import Any

import httpx

from unareti.errors import UnaretiApiError, UnaretiAuthError, UnaretiFirewallError

DEFAULT_BASE_URL = "https://areaclienti.unareti.it/ClientiWeb/public/misure/"
JSON_HEADERS = {"Content-Type": "application/json", "Accept": "application/json"}

MAX_SUPPLY_POINTS = 200
MAX_RANGE_MONTHS = 6
# The API says a token lives 10 minutes. Refresh a bit earlier.
TOKEN_TTL_SECONDS = 9 * 60


class Mode(enum.StrEnum):
    CURVE = "CURVE"  # load curves, electric POD only, CSV files
    LETTURE = "LETTURE"  # meter readings, POD and PDR, XLSX files


@dataclass(frozen=True)
class SupplyPoint:
    code: str
    """POD or PDR code."""
    fiscal_code: str
    """Codice fiscale or partita IVA tied to the supply point (the API's "df")."""

    def to_json(self) -> dict[str, str]:
        return {"supplyPoint": self.code, "df": self.fiscal_code}


def add_months(d: date, months: int) -> date:
    """Same day `months` later (or earlier), clamped to the end of the month."""
    month_index = d.month - 1 + months
    year, month = d.year + month_index // 12, month_index % 12 + 1
    day = min(d.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def validate_export(
    date_from: date, date_to: date, supply_points: list[SupplyPoint]
) -> None:
    if date_from > date_to:
        raise ValueError(f"date_from {date_from} is after date_to {date_to}")
    if date_to > add_months(date_from, MAX_RANGE_MONTHS):
        raise ValueError(f"date range is longer than {MAX_RANGE_MONTHS} months")
    if not supply_points:
        raise ValueError("at least one supply point is required")
    if len(supply_points) > MAX_SUPPLY_POINTS:
        raise ValueError(
            f"{len(supply_points)} supply points given, the limit is {MAX_SUPPLY_POINTS}"
        )


def export_payload(
    mode: Mode | str,
    date_from: date,
    date_to: date,
    supply_points: Iterable[SupplyPoint],
) -> dict[str, Any]:
    mode = Mode(mode.upper() if isinstance(mode, str) else mode)
    points = list(supply_points)
    validate_export(date_from, date_to, points)
    return {
        "dataDa": date_from.isoformat(),
        "dataA": date_to.isoformat(),
        "mode": mode.value,
        "supplyPoints": [p.to_json() for p in points],
    }


def parse_body(response: httpx.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        # The site's firewall answers with an HTML page, often with status 200.
        text = " ".join(re.sub(r"<[^>]+>", " ", response.text).split())
        support_id = re.search(r"support ID is:\s*(\d+)", text)
        if support_id:
            raise UnaretiFirewallError(
                response.status_code,
                f"request rejected by the Unareti firewall "
                f"(support ID {support_id.group(1)})",
            ) from None
        raise UnaretiApiError(
            response.status_code, f"response is not JSON: {text[:200]}"
        ) from None
    return body if isinstance(body, dict) else {}


def raise_for_error(response: httpx.Response) -> dict[str, Any]:
    body = parse_body(response)
    if response.is_error or body.get("esito") == 1:
        message = body.get("message") or response.text[:500]
        raise UnaretiApiError(response.status_code, message, body)
    return body


def token_from(response: httpx.Response) -> str:
    """Read the requestToken answer."""
    body = parse_body(response)
    # 409: a token already exists for this user; it is returned in "message".
    if response.status_code == httpx.codes.CONFLICT and body.get("message"):
        return str(body.get("token") or body["message"])
    if response.status_code in (400, 401, 403) or body.get("esito") == 1:
        raise UnaretiAuthError(
            response.status_code, body.get("message") or "credentials rejected", body
        )
    body = raise_for_error(response)
    token = body.get("token")
    if not token:
        raise UnaretiApiError(response.status_code, "response has no token", body)
    return str(token)


def ticket_from(response: httpx.Response) -> str:
    """Read the requestExport answer.

    If the same export is already being processed, the API answers 400 with
    the existing ticket; that ticket is returned.
    """
    body = parse_body(response)
    if response.status_code == httpx.codes.BAD_REQUEST and body.get("ticket"):
        return str(body["ticket"])
    body = raise_for_error(response)
    ticket = body.get("ticket")
    if not ticket:
        raise UnaretiApiError(response.status_code, "response has no ticket", body)
    return str(ticket)


@dataclass(frozen=True)
class RawResult:
    content: bytes | None
    message: str


def result_from(response: httpx.Response) -> RawResult:
    """Read the requestResult answer. content is None while the export is pending."""
    body = parse_body(response)
    if response.is_error:
        raise_for_error(response)
    encoded = body.get("File") or body.get("file")
    message = body.get("message") or ""
    return RawResult(base64.b64decode(encoded) if encoded else None, message)
