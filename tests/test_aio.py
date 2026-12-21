import base64
import json
from datetime import date

import httpx
import pytest

from unareti import (
    AsyncUnaretiClient,
    Mode,
    SupplyPoint,
    UnaretiAuthError,
    UnaretiFirewallError,
)

POINT = SupplyPoint("IT012E00000001", "RSSMRA80A01F205X")


def make_client(handler, clock=lambda: 0.0):
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return AsyncUnaretiClient(http, "id", "secret", clock=clock)


async def test_token_is_cached_and_sent():
    calls = []

    def handler(request: httpx.Request):
        calls.append(
            (request.url.path.rsplit("/", 1)[-1], request.headers.get("Authorization"))
        )
        if request.url.path.endswith("requestToken"):
            return httpx.Response(200, json={"esito": 0, "token": "T1"})
        return httpx.Response(200, json={"esito": 0, "ticket": "K1"})

    client = make_client(handler)
    assert (
        await client.request_export(
            Mode.CURVE, date(2026, 1, 1), date(2026, 1, 31), [POINT]
        )
        == "K1"
    )
    assert (
        await client.request_export(
            "curve", date(2026, 2, 1), date(2026, 2, 28), [POINT]
        )
        == "K1"
    )
    assert calls == [
        ("requestToken", None),
        ("requestExport", "T1"),
        ("requestExport", "T1"),
    ]


async def test_401_refreshes_token_once():
    tokens = iter(["T1", "T2"])
    seen = []

    def handler(request: httpx.Request):
        if request.url.path.endswith("requestToken"):
            return httpx.Response(200, json={"token": next(tokens)})
        seen.append(request.headers["Authorization"])
        if request.headers["Authorization"] == "T1":
            return httpx.Response(401, json={"message": "expired"})
        return httpx.Response(200, json={"File": base64.b64encode(b"zip").decode()})

    result = await make_client(handler).request_result("K1")
    assert result.ready
    assert result.content == b"zip"
    assert seen == ["T1", "T2"]


async def test_existing_ticket_is_reused():
    def handler(request: httpx.Request):
        if request.url.path.endswith("requestToken"):
            return httpx.Response(200, json={"token": "T"})
        return httpx.Response(400, json={"esito": 1, "ticket": "OLD"})

    ticket = await make_client(handler).request_export(
        Mode.LETTURE, date(2026, 1, 1), date(2026, 1, 2), [POINT]
    )
    assert ticket == "OLD"


async def test_pending_result():
    def handler(request: httpx.Request):
        if request.url.path.endswith("requestToken"):
            return httpx.Response(200, json={"token": "T"})
        assert json.loads(request.content) == {"ticket": "K"}
        return httpx.Response(200, json={"esito": 0, "message": "in lavorazione"})

    result = await make_client(handler).request_result("K")
    assert not result.ready
    assert result.message == "in lavorazione"


async def test_bad_credentials():
    def handler(request: httpx.Request):
        return httpx.Response(401, json={"esito": 1, "message": "credenziali errate"})

    with pytest.raises(UnaretiAuthError):
        await make_client(handler).request_token()


async def test_409_returns_existing_token():
    def handler(request: httpx.Request):
        return httpx.Response(409, json={"message": "EXISTING"})

    assert await make_client(handler).request_token() == "EXISTING"


async def test_firewall_page():
    def handler(request: httpx.Request):
        return httpx.Response(
            200,
            text="<html><body>Request Rejected. Your support ID is: 1234</body></html>",
        )

    with pytest.raises(UnaretiFirewallError, match="1234"):
        await make_client(handler).request_token()


async def test_range_limit_checked_before_sending():
    def handler(request):  # pragma: no cover - must not be called
        raise AssertionError

    with pytest.raises(ValueError, match="6 months"):
        await make_client(handler).request_export(
            Mode.CURVE, date(2026, 1, 1), date(2026, 7, 2), [POINT]
        )
