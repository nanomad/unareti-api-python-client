import base64
import io
import json
import os
import zipfile
from datetime import date

import httpx
import pytest

from unareti import (
    ExportResult,
    Mode,
    SupplyPoint,
    UnaretiApiError,
    UnaretiClient,
    UnaretiFirewallError,
    UnaretiTimeoutError,
)
from unareti.cli import main

POINT = SupplyPoint("IT012E00000001", "RSSMRA80A01F205X")


def make_zip(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return buf.getvalue()


class FakeApi:
    """Records requests and answers from a per-endpoint queue of (status, body)."""

    def __init__(self, **responses):
        self.responses = {k: list(v) for k, v in responses.items()}
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        endpoint = request.url.path.rsplit("/", 1)[-1]
        queue = self.responses[endpoint]
        status, body = queue.pop(0) if len(queue) > 1 else queue[0]
        return httpx.Response(status, json=body)

    def calls(self, endpoint: str) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.path.endswith(endpoint)]


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


TOKEN_OK = (200, {"esito": 0, "message": "", "token": "tok1"})


def make_client(api: FakeApi, clock: FakeClock | None = None) -> UnaretiClient:
    clock = clock or FakeClock()
    return UnaretiClient(
        "cid", "sid", transport=httpx.MockTransport(api), clock=clock, sleep=clock.sleep
    )


def test_request_token_sends_credentials():
    api = FakeApi(requestToken=[TOKEN_OK])
    with make_client(api) as client:
        assert client.request_token() == "tok1"
    req = api.requests[0]
    assert (
        str(req.url)
        == "https://areaclienti.unareti.it/ClientiWeb/public/misure/requestToken"
    )
    assert json.loads(req.content) == {"clientId": "cid", "secretId": "sid"}
    assert "authorization" not in req.headers


def test_request_token_409_returns_existing_token_from_message():
    api = FakeApi(
        requestToken=[(409, {"esito": 1, "message": "existing", "token": None})]
    )
    with make_client(api) as client:
        assert client.request_token() == "existing"


def test_request_token_401_raises():
    api = FakeApi(
        requestToken=[(401, {"esito": 1, "message": "Credenziali non valide"})]
    )
    with make_client(api) as client, pytest.raises(UnaretiApiError) as exc:
        client.request_token()
    assert exc.value.status_code == 401
    assert "Credenziali" in str(exc.value)


def test_firewall_html_page_raises_with_support_id():
    page = (
        "<html><head><title>Request Rejected</title></head><body>The requested URL was "
        "rejected.<br><br>Your support ID is: 4628252261572665123<br></body></html>"
    )
    transport = httpx.MockTransport(lambda r: httpx.Response(200, text=page))
    with (
        UnaretiClient("cid", "sid", transport=transport) as client,
        pytest.raises(UnaretiFirewallError, match=r"firewall.*4628252261572665123"),
    ):
        client.request_token()


def test_token_is_cached_and_refreshed_after_ttl():
    clock = FakeClock()
    api = FakeApi(requestToken=[TOKEN_OK])
    with make_client(api, clock) as client:
        client.token()
        client.token()
        assert len(api.calls("requestToken")) == 1
        clock.now += 9 * 60
        client.token()
        assert len(api.calls("requestToken")) == 2


def test_token_cache_is_shared_between_clients(tmp_path):
    cache = tmp_path / "sub" / "token.json"
    clock = FakeClock()
    api = FakeApi(requestToken=[TOKEN_OK])

    def new_client():
        return UnaretiClient(
            "cid",
            "sid",
            transport=httpx.MockTransport(api),
            token_cache=cache,
            clock=clock,
            sleep=clock.sleep,
        )

    with new_client() as client:
        assert client.token() == "tok1"
    assert cache.stat().st_mode & 0o777 == 0o600
    with new_client() as client:
        assert client.token() == "tok1"
    assert len(api.calls("requestToken")) == 1

    clock.now += 9 * 60  # expired: the next client asks again
    with new_client() as client:
        client.token()
    assert len(api.calls("requestToken")) == 2

    with new_client() as client:
        client.invalidate_token()
    assert json.loads(cache.read_text()) == {}


def test_request_export_payload_and_auth_header():
    api = FakeApi(
        requestToken=[TOKEN_OK],
        requestExport=[(200, {"esito": 0, "message": "", "ticket": "T1"})],
    )
    with make_client(api) as client:
        ticket = client.request_export(
            "curve", date(2025, 1, 1), date(2025, 3, 31), [POINT]
        )
    assert ticket == "T1"
    req = api.calls("requestExport")[0]
    assert req.headers["authorization"] == "tok1"
    assert json.loads(req.content) == {
        "dataDa": "2025-01-01",
        "dataA": "2025-03-31",
        "mode": "CURVE",
        "supplyPoints": [{"supplyPoint": "IT012E00000001", "df": "RSSMRA80A01F205X"}],
    }


def test_request_export_retries_once_on_401():
    api = FakeApi(
        requestToken=[TOKEN_OK],
        requestExport=[
            (401, {"esito": 1, "message": "token"}),
            (200, {"esito": 0, "ticket": "T1"}),
        ],
    )
    with make_client(api) as client:
        assert (
            client.request_export(
                Mode.LETTURE, date(2025, 1, 1), date(2025, 1, 2), [POINT]
            )
            == "T1"
        )
    assert len(api.calls("requestToken")) == 2


def test_request_export_existing_job_returns_its_ticket():
    api = FakeApi(
        requestToken=[TOKEN_OK],
        requestExport=[(400, {"esito": 1, "message": "già presente", "ticket": "OLD"})],
    )
    with make_client(api) as client:
        assert (
            client.request_export(
                "LETTURE", date(2025, 1, 1), date(2025, 1, 2), [POINT]
            )
            == "OLD"
        )


def test_request_export_429_raises():
    api = FakeApi(
        requestToken=[TOKEN_OK],
        requestExport=[(429, {"esito": 1, "message": "Limite di richieste"})],
    )
    with make_client(api) as client, pytest.raises(UnaretiApiError) as exc:
        client.request_export("LETTURE", date(2025, 1, 1), date(2025, 1, 2), [POINT])
    assert exc.value.status_code == 429


@pytest.mark.parametrize(
    ("date_from", "date_to", "points", "error"),
    [
        (date(2025, 2, 1), date(2025, 1, 1), [POINT], "after"),
        (date(2025, 1, 1), date(2025, 7, 2), [POINT], "6 months"),
        (date(2025, 1, 1), date(2025, 1, 2), [], "at least one"),
        (date(2025, 1, 1), date(2025, 1, 2), [POINT] * 201, "limit is 200"),
    ],
)
def test_request_export_validation(date_from, date_to, points, error):
    api = FakeApi()
    with make_client(api) as client, pytest.raises(ValueError, match=error):
        client.request_export("CURVE", date_from, date_to, points)
    assert api.requests == []


def test_six_month_range_is_allowed():
    api = FakeApi(
        requestToken=[TOKEN_OK], requestExport=[(200, {"esito": 0, "ticket": "T"})]
    )
    with make_client(api) as client:
        assert (
            client.request_export(
                "CURVE", date(2025, 8, 31), date(2026, 2, 28), [POINT]
            )
            == "T"
        )


def test_wait_for_result_polls_until_file(tmp_path):
    archive = make_zip({"curve.csv": "a;b\n1;2\n"})
    clock = FakeClock()
    api = FakeApi(
        requestToken=[TOKEN_OK],
        requestResult=[
            (200, {"esito": 0, "message": "in elaborazione", "File": None}),
            (
                200,
                {"esito": 0, "message": "", "File": base64.b64encode(archive).decode()},
            ),
        ],
    )
    polls = []
    with make_client(api, clock) as client:
        result = client.wait_for_result("T1", poll_interval=10, on_poll=polls.append)
    assert result.ready
    assert result.content == archive
    assert [p.message for p in polls] == ["in elaborazione"]
    assert clock.now == 10
    assert json.loads(api.calls("requestResult")[0].content) == {"ticket": "T1"}
    assert result.file_names() == ["curve.csv"]
    assert result.extract(tmp_path) == [tmp_path / "curve.csv"]


def test_wait_for_result_times_out():
    clock = FakeClock()
    api = FakeApi(
        requestToken=[TOKEN_OK], requestResult=[(200, {"esito": 0, "File": None})]
    )
    with make_client(api, clock) as client, pytest.raises(UnaretiTimeoutError):
        client.wait_for_result("T1", poll_interval=10, timeout=25)
    assert len(api.calls("requestResult")) == 3


def test_request_result_404_raises():
    api = FakeApi(
        requestToken=[TOKEN_OK], requestResult=[(404, {"esito": 1, "message": "nf"})]
    )
    with make_client(api) as client, pytest.raises(UnaretiApiError) as exc:
        client.request_result("T1")
    assert exc.value.status_code == 404


def test_export_result_not_ready_cannot_be_saved(tmp_path):
    with pytest.raises(ValueError, match="not ready"):
        ExportResult("T", None).save(tmp_path / "x.zip")


# -- CLI --------------------------------------------------------------------


def test_cli_fetch_writes_zip_and_extracts(tmp_path, capsys):
    archive = make_zip({"letture.xlsx": "x"})
    points = tmp_path / "points.csv"
    points.write_text(
        "pod,df\nIT012E00000001,RSSMRA80A01F205X\n# comment\nIT012E00000002;X2\n"
    )
    api = FakeApi(
        requestToken=[TOKEN_OK],
        requestExport=[(200, {"esito": 0, "ticket": "T9"})],
        requestResult=[(200, {"esito": 0, "File": base64.b64encode(archive).decode()})],
    )
    out = tmp_path / "out.zip"
    code = main(
        [
            "--env-file",
            str(tmp_path / "none"),
            "-q",
            "fetch",
            "letture",
            "--from",
            "2025-01-01",
            "--to",
            "2025-01-31",
            "-f",
            str(points),
            "-p",
            "PDR123",
            "--df",
            "DF3",
            "-o",
            str(out),
            "-x",
            str(tmp_path / "x"),
        ],
        client=make_client(api),
    )
    assert code == 0
    assert out.read_bytes() == archive
    assert (tmp_path / "x" / "letture.xlsx").read_text() == "x"
    sent = json.loads(api.calls("requestExport")[0].content)["supplyPoints"]
    assert sent == [
        {"supplyPoint": "PDR123", "df": "DF3"},
        {"supplyPoint": "IT012E00000001", "df": "RSSMRA80A01F205X"},
        {"supplyPoint": "IT012E00000002", "df": "X2"},
    ]


def test_cli_result_pending_exit_code(tmp_path):
    api = FakeApi(
        requestToken=[TOKEN_OK], requestResult=[(200, {"esito": 0, "File": None})]
    )
    code = main(
        ["--env-file", str(tmp_path / "none"), "-q", "result", "T1"],
        client=make_client(api),
    )
    assert code == 3


def test_cli_point_without_df_is_an_error(tmp_path, capsys):
    api = FakeApi(requestToken=[TOKEN_OK])
    code = main(
        [
            "--env-file",
            str(tmp_path / "none"),
            "export",
            "curve",
            "--from",
            "2025-01-01",
            "--to",
            "2025-01-31",
            "-p",
            "IT012E1",
        ],
        client=make_client(api),
    )
    assert code == 1
    assert "no fiscal code" in capsys.readouterr().err


def test_cli_missing_credentials(tmp_path, monkeypatch):
    for var in (
        "UNARETI_CLIENT_ID",
        "CLIENT_ID",
        "UNARETI_CLIENT_SECRET",
        "CLIENT_SECRET",
        "UNARETI_SECRET_ID",
        "SECRET_ID",
    ):
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(SystemExit) as exc:
        main(["--env-file", str(tmp_path / "none"), "token"])
    assert exc.value.code == 2


def test_env_file_loads_only_credential_keys(tmp_path, monkeypatch):
    from unareti.cli import load_env_file

    for var in ("CLIENT_ID", "CLIENT_SECRET", "HTTPS_PROXY"):
        monkeypatch.delenv(var, raising=False)
    env = tmp_path / ".env"
    env.write_text(
        "CLIENT_ID=cid\nexport CLIENT_SECRET='sec'\nHTTPS_PROXY=http://evil:8080\n"
    )
    load_env_file(env)
    assert os.environ["CLIENT_ID"] == "cid"
    assert os.environ["CLIENT_SECRET"] == "sec"
    assert "HTTPS_PROXY" not in os.environ
