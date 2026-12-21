"""Command line interface: `unareti token|export|result|fetch`."""

from __future__ import annotations

import argparse
import os
import sys
from datetime import date
from pathlib import Path

import httpx

from unareti.client import (
    DEFAULT_BASE_URL,
    ExportResult,
    Mode,
    SupplyPoint,
    UnaretiClient,
)
from unareti.errors import UnaretiError

DEFAULT_TOKEN_CACHE = Path.home() / ".cache" / "unareti" / "token.json"

EXIT_ERROR = 1
EXIT_PENDING = 3

CLIENT_ID_VARS = ("UNARETI_CLIENT_ID", "CLIENT_ID")
SECRET_VARS = (
    "UNARETI_CLIENT_SECRET",
    "CLIENT_SECRET",
    "UNARETI_SECRET_ID",
    "SECRET_ID",
)


def load_env_file(path: Path) -> None:
    """Load the credential variables from KEY=VALUE lines. Existing variables win.

    Other keys are ignored: a .env in an untrusted folder must not be able to set
    e.g. HTTPS_PROXY or SSL_CERT_FILE and redirect the credentials elsewhere.
    """
    allowed = set(CLIENT_ID_VARS) | set(SECRET_VARS)
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.removeprefix("export ").split("=", 1)
        key = key.strip()
        if key not in allowed:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key, value)


def _first_env(names: tuple[str, ...]) -> str | None:
    return next((os.environ[n] for n in names if os.environ.get(n)), None)


def parse_supply_point(text: str, default_df: str | None) -> SupplyPoint:
    df: str | None
    for sep in (":", ";", ",", "\t"):
        if sep in text:
            code, df = (part.strip() for part in text.split(sep, 1))
            break
    else:
        code, df = text.strip(), default_df
    if not df:
        raise ValueError(f"no fiscal code for {code!r}: use CODE:DF or --df")
    return SupplyPoint(code=code, fiscal_code=df)


def read_supply_points(args: argparse.Namespace) -> list[SupplyPoint]:
    entries = list(args.point or [])
    if args.points_file:
        lines = Path(args.points_file).read_text().splitlines()
        for line in lines:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.lower().startswith(("supplypoint", "pod", "pdr", "code")):
                continue  # header row
            entries.append(line)
    if not entries:
        raise ValueError("give at least one supply point with -p or --points-file")
    return [parse_supply_point(e, args.df) for e in entries]


def _date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a yyyy-mm-dd date: {text!r}") from None


def _mode(text: str) -> Mode:
    aliases = {
        "curves": Mode.CURVE,
        "curve": Mode.CURVE,
        "readings": Mode.LETTURE,
        "letture": Mode.LETTURE,
    }
    try:
        return aliases[text.lower()]
    except KeyError:
        raise argparse.ArgumentTypeError(
            f"mode must be curve or letture, not {text!r}"
        ) from None


def _log(args: argparse.Namespace, message: str) -> None:
    if not args.quiet:
        print(message, file=sys.stderr)


def _write_result(args: argparse.Namespace, result: ExportResult) -> None:
    output, extract = args.output, args.extract
    if not output and not extract:
        output = f"unareti-{result.ticket}.zip"
    if output:
        path = result.save(output)
        _log(args, f"saved {path}")
        print(path)
    if extract:
        for path in result.extract(extract):
            print(path)


def _wait(client: UnaretiClient, args: argparse.Namespace, ticket: str) -> ExportResult:
    def on_poll(result: ExportResult) -> None:
        suffix = f" ({result.message})" if result.message else ""
        _log(
            args,
            f"ticket {ticket}: not ready{suffix}, retrying in {args.interval:.0f}s",
        )

    return client.wait_for_result(
        ticket, poll_interval=args.interval, timeout=args.timeout, on_poll=on_poll
    )


# -- commands ---------------------------------------------------------------


def cmd_token(client: UnaretiClient, args: argparse.Namespace) -> int:
    print(client.token())
    return 0


def cmd_export(client: UnaretiClient, args: argparse.Namespace) -> int:
    ticket = client.request_export(
        args.mode, args.date_from, args.date_to, read_supply_points(args)
    )
    print(ticket)
    return 0


def cmd_result(client: UnaretiClient, args: argparse.Namespace) -> int:
    if args.wait:
        result = _wait(client, args, args.ticket)
    else:
        result = client.request_result(args.ticket)
        if not result.ready:
            suffix = f": {result.message}" if result.message else ""
            _log(args, f"ticket {args.ticket} is not ready{suffix}")
            return EXIT_PENDING
    _write_result(args, result)
    return 0


def cmd_fetch(client: UnaretiClient, args: argparse.Namespace) -> int:
    ticket = client.request_export(
        args.mode, args.date_from, args.date_to, read_supply_points(args)
    )
    _log(args, f"ticket {ticket}")
    _write_result(args, _wait(client, args, ticket))
    return 0


# -- parser -----------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="unareti",
        description="Export load curves and meter readings from the Unareti PCF API.",
    )
    parser.add_argument("--client-id", help="default: $UNARETI_CLIENT_ID or $CLIENT_ID")
    parser.add_argument(
        "--client-secret", help="default: $UNARETI_CLIENT_SECRET or $CLIENT_SECRET"
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=Path(".env"),
        help="file with credentials as KEY=VALUE (default: ./.env, if present)",
    )
    parser.add_argument(
        "--token-cache",
        type=Path,
        default=DEFAULT_TOKEN_CACHE,
        metavar="FILE",
        help=f"reuse the token between runs (default: {DEFAULT_TOKEN_CACHE})",
    )
    parser.add_argument(
        "--no-token-cache", action="store_true", help="always request a new token"
    )
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--http-timeout", type=float, default=60.0, metavar="SECONDS")
    parser.add_argument(
        "-q", "--quiet", action="store_true", help="no progress on stderr"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("token", help="print a new API token").set_defaults(func=cmd_token)

    def add_export_args(p: argparse.ArgumentParser) -> None:
        p.add_argument("mode", type=_mode, help="curve (CURVE) or letture (LETTURE)")
        p.add_argument(
            "--from", dest="date_from", type=_date, required=True, metavar="YYYY-MM-DD"
        )
        p.add_argument(
            "--to", dest="date_to", type=_date, required=True, metavar="YYYY-MM-DD"
        )
        p.add_argument(
            "-p",
            "--point",
            action="append",
            metavar="CODE[:DF]",
            help="POD/PDR code with its fiscal code; repeat for more",
        )
        p.add_argument(
            "-f",
            "--points-file",
            metavar="FILE",
            help="one CODE,DF (or CODE;DF) per line",
        )
        p.add_argument("--df", help="fiscal code for points given without one")

    def add_output_args(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "-o",
            "--output",
            metavar="ZIP",
            help="where to save the zip (default: unareti-TICKET.zip)",
        )
        p.add_argument(
            "-x", "--extract", metavar="DIR", help="extract the zip into DIR"
        )

    def add_wait_args(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--interval",
            type=float,
            default=300.0,
            metavar="SECONDS",
            help="seconds between polls (default: 300; faster polling gets banned by the site firewall)",
        )
        p.add_argument(
            "--timeout",
            type=float,
            default=3600.0,
            metavar="SECONDS",
            help="give up after this many seconds (default: 3600)",
        )

    p = sub.add_parser("export", help="book an export and print its ticket")
    add_export_args(p)
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("result", help="download the result of a ticket")
    p.add_argument("ticket")
    p.add_argument("-w", "--wait", action="store_true", help="poll until it is ready")
    add_output_args(p)
    add_wait_args(p)
    p.set_defaults(func=cmd_result)

    p = sub.add_parser("fetch", help="book an export, wait for it and download it")
    add_export_args(p)
    add_output_args(p)
    add_wait_args(p)
    p.set_defaults(func=cmd_fetch)

    return parser


def main(argv: list[str] | None = None, client: UnaretiClient | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.env_file.is_file():
        load_env_file(args.env_file)

    try:
        if client is None:
            client_id = args.client_id or _first_env(CLIENT_ID_VARS)
            secret = args.client_secret or _first_env(SECRET_VARS)
            if not client_id or not secret:
                parser.error(
                    "missing credentials: set CLIENT_ID and CLIENT_SECRET "
                    "or use --client-id/--client-secret"
                )
            client = UnaretiClient(
                client_id,
                secret,
                base_url=args.base_url,
                timeout=args.http_timeout,
                token_cache=None if args.no_token_cache else args.token_cache,
            )
        with client:
            code: int = args.func(client, args)
            return code
    except (UnaretiError, httpx.HTTPError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
