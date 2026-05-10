"""Command-line interface for proxyhunter."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from collections import Counter
from pathlib import Path
from typing import List, Optional, Sequence

from rich.console import Console
from rich.logging import RichHandler
from rich.progress import (
    BarColumn,
    MofNCompleteColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TimeElapsedColumn,
    TimeRemainingColumn,
)
from rich.table import Table

from .checker import DEFAULT_JUDGES, ProxyChecker
from .exporter import StreamingExporter
from .models import Anonymity, CheckResult, Proxy, ProxyType
from .scraper import ProxyScraper, _parse_lines


console = Console()


# ---------------------------------------------------------------- argparse

def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="proxyhunter",
        description=(
            "Scrape free public proxies and check them for live/dead status. "
            "Supports HTTP, HTTPS, SOCKS4 and SOCKS5."
        ),
    )

    src = p.add_argument_group("sources")
    src.add_argument(
        "-t",
        "--types",
        default="http,https,socks4,socks5",
        help="Comma-separated proxy types to scrape (default: %(default)s).",
    )
    src.add_argument(
        "-i",
        "--input",
        type=Path,
        default=None,
        help=(
            "Read proxies from a local file instead of (or in addition to) "
            "the bundled sources. Lines like 'host:port' or "
            "'scheme://host:port' are accepted."
        ),
    )
    src.add_argument(
        "--input-type",
        default="http",
        choices=[t.value for t in ProxyType],
        help="Proxy type to assume for --input lines that don't include a scheme.",
    )
    src.add_argument(
        "--no-scrape",
        action="store_true",
        help="Skip scraping bundled sources (useful with --input).",
    )

    chk = p.add_argument_group("checking")
    chk.add_argument(
        "-c",
        "--check",
        dest="do_check",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Check proxies for live/dead (default: enabled).",
    )
    chk.add_argument(
        "--timeout",
        type=float,
        default=10.0,
        help="Per-request timeout in seconds (default: %(default)s).",
    )
    chk.add_argument(
        "--concurrency",
        type=int,
        default=300,
        help="Maximum concurrent checks (default: %(default)s).",
    )
    chk.add_argument(
        "--scrape-timeout",
        type=float,
        default=20.0,
        help="Per-source timeout when scraping (default: %(default)s).",
    )
    chk.add_argument(
        "--scrape-concurrency",
        type=int,
        default=32,
        help="Concurrent source fetches (default: %(default)s).",
    )
    chk.add_argument(
        "--judge",
        action="append",
        default=None,
        help=(
            "Judge URL to verify proxies (repeatable). "
            "Defaults to a small built-in list."
        ),
    )
    chk.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Only check the first N candidates (after dedup). Useful for quick tests.",
    )

    flt = p.add_argument_group("filters / output")
    flt.add_argument(
        "--alive-only",
        action="store_true",
        default=True,
        help="Only export proxies that responded successfully (default).",
    )
    flt.add_argument(
        "--include-dead",
        dest="alive_only",
        action="store_false",
        help="Include dead proxies in the exports.",
    )
    flt.add_argument(
        "--anonymity",
        default=None,
        choices=[a.value for a in Anonymity],
        help="Keep only proxies of this anonymity level when exporting.",
    )
    flt.add_argument(
        "--max-latency",
        type=float,
        default=None,
        help="Drop proxies whose latency exceeds this many milliseconds.",
    )
    flt.add_argument("-o", "--output-txt", type=Path, default=None, help="Write txt output here.")
    flt.add_argument("--output-json", type=Path, default=None, help="Write JSON output here.")
    flt.add_argument("--output-csv", type=Path, default=None, help="Write CSV output here.")
    flt.add_argument(
        "--top",
        type=int,
        default=20,
        help="How many of the fastest proxies to print on screen (default: %(default)s).",
    )

    p.add_argument("-v", "--verbose", action="count", default=0, help="-v debug, -vv noisy.")
    return p


# ---------------------------------------------------------------- helpers

def _parse_types(s: str) -> List[ProxyType]:
    out: List[ProxyType] = []
    for tok in s.split(","):
        tok = tok.strip().lower()
        if not tok:
            continue
        try:
            out.append(ProxyType(tok))
        except ValueError as e:
            raise SystemExit(f"Unknown proxy type: {tok!r}") from e
    return out or [ProxyType.HTTP]


def _print_summary(results: Sequence[CheckResult], top_n: int) -> None:
    alive = [r for r in results if r.alive]
    dead = [r for r in results if not r.alive]

    by_type: Counter = Counter(r.proxy.type.value for r in alive)
    by_anon: Counter = Counter(r.anonymity.value for r in alive)

    summary = Table(title="Summary", show_header=False, header_style="bold")
    summary.add_column("k", style="bold cyan")
    summary.add_column("v")
    summary.add_row("Checked", str(len(results)))
    summary.add_row("Alive", f"[green]{len(alive)}[/green]")
    summary.add_row("Dead", f"[red]{len(dead)}[/red]")
    if alive:
        summary.add_row("By type", ", ".join(f"{k}={v}" for k, v in by_type.most_common()))
        summary.add_row("By anonymity", ", ".join(f"{k}={v}" for k, v in by_anon.most_common()))
        latencies = [r.latency_ms for r in alive if r.latency_ms is not None]
        if latencies:
            latencies.sort()
            summary.add_row("Latency min/median/max (ms)",
                            f"{latencies[0]:.0f} / {latencies[len(latencies)//2]:.0f} / {latencies[-1]:.0f}")
    console.print(summary)

    if not alive:
        return

    top = sorted(alive, key=lambda r: r.latency_ms or float("inf"))[:top_n]
    table = Table(title=f"Top {len(top)} fastest alive proxies", header_style="bold magenta")
    table.add_column("Type", style="cyan")
    table.add_column("Proxy")
    table.add_column("Latency (ms)", justify="right")
    table.add_column("Anonymity")
    table.add_column("Exit IP")
    table.add_column("Country")
    for r in top:
        table.add_row(
            r.proxy.type.value,
            r.proxy.address,
            f"{r.latency_ms:.0f}" if r.latency_ms is not None else "-",
            r.anonymity.value,
            r.exit_ip or "-",
            r.country or "-",
        )
    console.print(table)


# ---------------------------------------------------------------- pipeline

async def _run(args) -> int:
    types = _parse_types(args.types)

    candidates: List[Proxy] = []

    if not args.no_scrape:
        scraper = ProxyScraper(
            timeout=args.scrape_timeout,
            concurrency=args.scrape_concurrency,
        )
        with console.status("[bold]Scraping proxy sources...[/bold]"):
            scraped = await scraper.scrape(types=types)
        console.print(f"Scraped [bold]{len(scraped)}[/bold] unique proxies from public sources.")
        candidates.extend(scraped)

    if args.input:
        try:
            text = args.input.read_text(encoding="utf-8", errors="ignore")
        except OSError as e:
            console.print(f"[red]Failed to read {args.input}: {e}[/red]")
            return 2
        from_file = _parse_lines(text, ProxyType(args.input_type))
        console.print(f"Loaded [bold]{len(from_file)}[/bold] proxies from {args.input}.")
        candidates.extend(from_file)

    seen = set()
    deduped: List[Proxy] = []
    for p in candidates:
        key = (p.host, p.port, p.type)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(p)
    console.print(f"Total unique candidates: [bold]{len(deduped)}[/bold]")

    if args.limit is not None:
        deduped = deduped[: args.limit]
        console.print(f"Limiting to first [bold]{len(deduped)}[/bold] candidates.")

    if not args.do_check:
        console.print("[yellow]--no-check set; skipping liveness checks.[/yellow]")
        if args.output_txt:
            n = 0
            args.output_txt.parent.mkdir(parents=True, exist_ok=True)
            with args.output_txt.open("w", encoding="utf-8") as f:
                for p in deduped:
                    f.write(p.url + "\n")
                    n += 1
            console.print(f"Wrote {n} candidates to [bold]{args.output_txt}[/bold]")
        return 0

    if not deduped:
        console.print("[red]No proxies to check.[/red]")
        return 1

    judges = list(args.judge) if args.judge else list(DEFAULT_JUDGES)
    checker = ProxyChecker(
        timeout=args.timeout,
        concurrency=args.concurrency,
        judges=judges,
    )

    with console.status("[bold]Discovering local public IP for anonymity detection...[/bold]"):
        local_ip = await checker.discover_local_ip()
    if local_ip:
        console.print(f"Local public IP: [bold]{local_ip}[/bold]")
    else:
        console.print("[yellow]Could not determine local IP — anonymity may be inaccurate.[/yellow]")

    exporter = StreamingExporter(
        txt_path=str(args.output_txt) if args.output_txt else None,
        json_path=str(args.output_json) if args.output_json else None,
        csv_path=str(args.output_csv) if args.output_csv else None,
        alive_only=args.alive_only,
        anonymity=args.anonymity,
        max_latency_ms=args.max_latency,
    )
    if exporter.any_open:
        targets = ", ".join(
            str(p)
            for p in (args.output_txt, args.output_json, args.output_csv)
            if p is not None
        )
        console.print(f"Streaming alive proxies to: [bold]{targets}[/bold]")

    results: List[CheckResult] = []
    alive_count = 0
    written_count = 0

    progress = Progress(
        SpinnerColumn(),
        TextColumn("[bold blue]Checking proxies"),
        BarColumn(),
        MofNCompleteColumn(),
        TextColumn("alive=[green]{task.fields[alive]}[/green]"),
        TextColumn("saved=[cyan]{task.fields[saved]}[/cyan]"),
        TextColumn("•"),
        TimeElapsedColumn(),
        TextColumn("•"),
        TimeRemainingColumn(),
        console=console,
        transient=False,
    )

    try:
        with progress:
            task = progress.add_task("checking", total=len(deduped), alive=0, saved=0)

            def cb(r: CheckResult) -> None:
                nonlocal alive_count, written_count
                if r.alive:
                    alive_count += 1
                if exporter.any_open:
                    try:
                        if exporter.write(r):
                            written_count += 1
                    except Exception:
                        log.exception("streaming export failed for %s", r.proxy)
                progress.update(task, advance=1, alive=alive_count, saved=written_count)

            results = await checker.check_many(deduped, progress_cb=cb)
    finally:
        exporter.close()

    _print_summary(results, args.top)

    if args.output_txt:
        console.print(
            f"Wrote [bold]{exporter.txt_count}[/bold] proxies to [bold]{args.output_txt}[/bold]"
        )
    if args.output_json:
        console.print(
            f"Wrote [bold]{exporter.json_count}[/bold] entries to [bold]{args.output_json}[/bold]"
        )
    if args.output_csv:
        console.print(
            f"Wrote [bold]{exporter.csv_count}[/bold] rows to [bold]{args.output_csv}[/bold]"
        )

    return 0 if any(r.alive for r in results) else 1


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    level = logging.WARNING
    if args.verbose == 1:
        level = logging.INFO
    elif args.verbose >= 2:
        level = logging.DEBUG
    logging.basicConfig(
        level=level,
        format="%(message)s",
        datefmt="[%X]",
        handlers=[RichHandler(console=console, rich_tracebacks=True, show_path=False)],
    )

    try:
        return asyncio.run(_run(args))
    except KeyboardInterrupt:
        console.print("[yellow]Interrupted.[/yellow]")
        return 130


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
