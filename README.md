# unareti-api-client

[![CI](https://github.com/nanomad/unareti-api-python-client/actions/workflows/ci.yml/badge.svg)](https://github.com/nanomad/unareti-api-python-client/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/unareti-api-client)](https://pypi.org/project/unareti-api-client/)

Python client (sync and async) and CLI for the Unareti PCF API: export of load
curves (`CURVE`) and meter readings (`LETTURE`). The API is documented in Unareti's
"Manuale d'uso – API per Estrazione Curve e Letture", available from the Portale
Clienti Finali.

## Install

```sh
pip install unareti-api-client
```

## CLI

```sh
# Book, wait and download in one go (polls every 5 min, up to 1 h)
uv run unareti fetch curve --from 2025-01-01 --to 2025-06-30 \
    -p IT012E00000001:RSSMRA80A01F205X -o curves.zip -x curves/

# Or step by step
uv run unareti export letture --from 2025-01-01 --to 2025-01-31 -f points.csv   # prints ticket
uv run unareti result TICKET            # exit 3 if not ready yet
uv run unareti result TICKET --wait -x readings/

uv run unareti token                    # print a token (debugging)
```

- Supply points: `-p CODE:DF` (repeatable), or `-f FILE` with one `CODE,DF` or
  `CODE;DF` per line. `--df` sets the fiscal code for points given without one.
- Default output: `unareti-TICKET.zip`.

## Library

```python
from datetime import date
from unareti import SupplyPoint, UnaretiClient

with UnaretiClient(client_id, secret_id) as client:
    result = client.export(
        "CURVE",
        date(2025, 1, 1),
        date(2025, 6, 30),
        [SupplyPoint("IT012E00000001", "RSSMRA80A01F205X")],
        poll_interval=30,
    )
    result.extract("curves/")
```

The client caches the token (valid 10 minutes), gets a new one on 401, and reuses
the existing ticket when the API says the same export is already running.

### Async

`AsyncUnaretiClient` takes an `httpx.AsyncClient` that you own. It has no polling
loop: call `request_result` on your own schedule.

```python
import httpx
from unareti import AsyncUnaretiClient, Mode, parse_curve_zip

async with httpx.AsyncClient() as http:
    client = AsyncUnaretiClient(http, client_id, secret_id)
    ticket = await client.request_export(Mode.CURVE, date_from, date_to, points)
    result = await client.request_result(ticket)  # content is None while pending
    if result.ready:
        hourly = parse_curve_zip(result.content)  # {pod: [HourlyEnergy, ...]}
```

`parse_curve_zip` sums the 15-minute CURVE values into hourly kWh (UTC hour
starts) for energy taken from (`consumed`) and fed into (`returned`) the grid.

## API limits

- At most 200 POD/PDR per request; at most 6 months per request (both checked
  before sending).
- At most 5 concurrent requests (the API answers 429).
- The site's firewall bans clients that poll too often. Poll a ticket no more
  than every 5 minutes.
- `CURVE`: electric POD only, last 5 years up to the end of last month.
- `LETTURE`: POD and PDR, up to yesterday.

## Development

```sh
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run mypy
```

Credentials for the CLI come from `--client-id`/`--client-secret`, or from the
environment (`CLIENT_ID`/`CLIENT_SECRET`, or `UNARETI_CLIENT_ID`/`UNARETI_CLIENT_SECRET`).
A `./.env` file is loaded if present (`--env-file` to pick another).

## Releasing

1. Bump `version` in `pyproject.toml` (`uv version --bump minor`), commit, push.
2. Create a GitHub release with tag `v<version>`.
3. The `Publish` workflow builds, tests and uploads to PyPI with trusted
   publishing (no API token).
