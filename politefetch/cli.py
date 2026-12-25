"""Command line interface: politefetch extract | robots | verify."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .errors import PoliteFetchError
from .extract import parse_field
from .fetcher import DEFAULT_USER_AGENT, PoliteFetcher
from .provenance import ProvenanceLog


def _parse_fields(pairs: list[str]) -> dict[str, str]:
    fields: dict[str, str] = {}
    for item in pairs:
        if "=" not in item:
            raise ValueError(f"--field expects NAME=SELECTOR, got {item!r}")
        name, spec = item.split("=", 1)
        name, spec = name.strip(), spec.strip()
        if not name or not spec:
            raise ValueError(f"--field expects NAME=SELECTOR, got {item!r}")
        if name in fields:
            raise ValueError(f"duplicate field name: {name!r}")
        parse_field(spec)  # validate the shorthand early
        fields[name] = spec
    if not fields:
        raise ValueError("at least one --field NAME=SELECTOR is required")
    return fields


def _add_common_http_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--user-agent", default=DEFAULT_USER_AGENT, help="User-Agent header (put a real contact URL/email in yours)")
    parser.add_argument("--delay", type=float, default=1.0, help="minimum seconds between requests to the same host (default: 1.0)")
    parser.add_argument("--max-attempts", type=int, default=3, help="total tries per request, including the first (default: 3)")
    parser.add_argument("--timeout", type=float, default=20.0, help="per-request timeout in seconds (default: 20)")


def _build_extract_parser(subparsers) -> argparse.ArgumentParser:
    parser = subparsers.add_parser("extract", help="fetch a URL and extract rows with CSS selectors")
    parser.add_argument("url", help="http(s) URL to fetch")
    parser.add_argument("--row-selector", default=None, help="CSS selector for each row; omit to treat the page as one row")
    parser.add_argument("--field", action="append", default=[], metavar="NAME=SELECTOR", help="field to extract; selector may end with ::attr(name) (repeatable)")
    parser.add_argument("--out", default=None, help="write JSONL rows to this file instead of stdout")
    parser.add_argument("--cache-dir", default=".politefetch/cache", help="disk cache directory (default: .politefetch/cache)")
    parser.add_argument("--cache-ttl", type=float, default=3600.0, help="cache lifetime in seconds (default: 3600)")
    parser.add_argument("--no-cache", action="store_true", help="disable the disk cache")
    parser.add_argument("--no-robots", action="store_true", help="do not check robots.txt (only when you have permission)")
    parser.add_argument("--provenance", default=".politefetch/provenance.jsonl", help="provenance JSONL path (default: .politefetch/provenance.jsonl)")
    parser.add_argument("--no-provenance", action="store_true", help="do not write provenance records")
    _add_common_http_args(parser)
    return parser


def _build_robots_parser(subparsers) -> argparse.ArgumentParser:
    parser = subparsers.add_parser("robots", help="check whether robots.txt allows a URL")
    parser.add_argument("url", help="http(s) URL to check")
    _add_common_http_args(parser)
    return parser


def _build_verify_parser(subparsers) -> argparse.ArgumentParser:
    parser = subparsers.add_parser("verify", help="verify content hashes in a provenance log")
    parser.add_argument("path", help="provenance JSONL file")
    return parser


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="politefetch", description="A tiny, polite Python scraper kit.")
    parser.add_argument("--version", action="version", version=f"politefetch {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)
    _build_extract_parser(subparsers)
    _build_robots_parser(subparsers)
    _build_verify_parser(subparsers)
    return parser


def _cmd_extract(args: argparse.Namespace) -> int:
    try:
        fields = _parse_fields(args.field)
    except ValueError as exc:
        print(f"politefetch: {exc}", file=sys.stderr)
        return 2

    fetcher = PoliteFetcher(
        user_agent=args.user_agent,
        cache_dir=args.cache_dir,
        cache_ttl=args.cache_ttl,
        cache_enabled=not args.no_cache,
        default_delay=args.delay,
        respect_robots=not args.no_robots,
        max_attempts=args.max_attempts,
        timeout=args.timeout,
        provenance_path=None if args.no_provenance else args.provenance,
    )
    try:
        rows = fetcher.fetch_extract(args.url, args.row_selector, fields)
    except (PoliteFetchError, ImportError, ValueError) as exc:
        print(f"politefetch: {exc}", file=sys.stderr)
        return 1

    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with out_path.open("w", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(f"wrote {len(rows)} row(s) to {out_path}")
    else:
        for row in rows:
            print(json.dumps(row, ensure_ascii=False))

    if fetcher.provenance is not None and rows:
        print(
            f"provenance: {fetcher.provenance.path} ({len(rows)} row(s), run {fetcher.provenance.run_id})",
            file=sys.stderr,
        )
    return 0


def _cmd_robots(args: argparse.Namespace) -> int:
    fetcher = PoliteFetcher(
        user_agent=args.user_agent,
        cache_enabled=False,
        default_delay=args.delay,
        max_attempts=args.max_attempts,
        timeout=args.timeout,
        provenance_path=None,
    )
    try:
        decision = fetcher.robots_decision(args.url)
    except ValueError as exc:
        print(f"politefetch: {exc}", file=sys.stderr)
        return 1
    payload = {"url": args.url, "user_agent": args.user_agent, **decision.as_dict()}
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if decision.allowed else 2


def _cmd_verify(args: argparse.Namespace) -> int:
    result = ProvenanceLog(args.path).verify()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "extract":
        return _cmd_extract(args)
    if args.command == "robots":
        return _cmd_robots(args)
    if args.command == "verify":
        return _cmd_verify(args)
    parser.print_help()
    return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
