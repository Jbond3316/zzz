#!/usr/bin/env python3
"""
Proxy scraper + live/dead checker.

Scrapes public proxy-list endpoints, deduplicates proxies, and checks each one
concurrently against a target URL.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List, Sequence, Set


DEFAULT_SOURCES: Sequence[str] = (
    "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/http.txt",
    "https://raw.githubusercontent.com/ShiftyTR/Proxy-List/master/http.txt",
    "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/http.txt",
    "https://raw.githubusercontent.com/clarketm/proxy-list/master/proxy-list-raw.txt",
    "https://raw.githubusercontent.com/jetkai/proxy-list/main/online-proxies/txt/proxies-http.txt",
)

PROXY_PATTERN = re.compile(
    r"(?:(?P<scheme>https?|socks4|socks5)://)?(?P<ip>\d{1,3}(?:\.\d{1,3}){3}):(?P<port>\d{2,5})",
    re.IGNORECASE,
)


@dataclass(frozen=True, order=True)
class Proxy:
    host: str
    port: int

    def as_host_port(self) -> str:
        return f"{self.host}:{self.port}"


@dataclass
class CheckResult:
    proxy: Proxy
    live: bool
    status_code: int | None = None
    error: str | None = None
    elapsed_ms: int | None = None


def is_valid_ipv4(value: str) -> bool:
    parts = value.split(".")
    if len(parts) != 4:
        return False
    try:
        return all(0 <= int(p) <= 255 for p in parts)
    except ValueError:
        return False


def parse_proxies(blob: str) -> Set[Proxy]:
    found: Set[Proxy] = set()
    for match in PROXY_PATTERN.finditer(blob):
        host = match.group("ip")
        port_text = match.group("port")
        if not is_valid_ipv4(host):
            continue
        try:
            port = int(port_text)
        except ValueError:
            continue
        if not (1 <= port <= 65535):
            continue
        found.add(Proxy(host=host, port=port))
    return found


def read_sources_file(path: Path) -> List[str]:
    if not path.exists():
        raise FileNotFoundError(f"Sources file does not exist: {path}")
    sources: List[str] = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        sources.append(line)
    return sources


def fetch_url(url: str, timeout: float) -> str:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (ProxyScraperChecker/1.0)",
            "Accept": "text/plain,text/html;q=0.9,*/*;q=0.8",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = response.read()
    return data.decode("utf-8", errors="ignore")


def scrape_proxies(
    sources: Sequence[str],
    fetch_timeout: float,
    source_workers: int,
) -> List[Proxy]:
    unique: Set[Proxy] = set()
    print(f"[+] Scraping from {len(sources)} source(s)...")

    with concurrent.futures.ThreadPoolExecutor(max_workers=source_workers) as pool:
        future_to_source = {
            pool.submit(fetch_url, source, fetch_timeout): source for source in sources
        }
        for future in concurrent.futures.as_completed(future_to_source):
            source = future_to_source[future]
            try:
                text = future.result()
            except Exception as exc:  # noqa: BLE001
                print(f"[!] Source failed: {source} ({exc})")
                continue
            discovered = parse_proxies(text)
            unique.update(discovered)
            print(f"[+] {source} -> {len(discovered)} proxy candidate(s)")

    sorted_proxies = sorted(unique)
    print(f"[+] Total unique proxies scraped: {len(sorted_proxies)}")
    return sorted_proxies


def check_proxy(
    proxy: Proxy,
    test_url: str,
    timeout: float,
    proxy_protocol: str,
) -> CheckResult:
    started = time.perf_counter()
    proxy_url = f"{proxy_protocol}://{proxy.as_host_port()}"
    proxy_handler = urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
    opener = urllib.request.build_opener(proxy_handler)
    request = urllib.request.Request(
        test_url,
        headers={"User-Agent": "Mozilla/5.0 (ProxyScraperChecker/1.0)"},
    )

    try:
        with opener.open(request, timeout=timeout) as response:
            status = getattr(response, "status", None) or response.getcode()
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        return CheckResult(
            proxy=proxy,
            live=200 <= status < 400,
            status_code=status,
            elapsed_ms=elapsed_ms,
        )
    except urllib.error.HTTPError as exc:
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        return CheckResult(
            proxy=proxy,
            live=False,
            status_code=exc.code,
            error=f"HTTPError {exc.code}",
            elapsed_ms=elapsed_ms,
        )
    except Exception as exc:  # noqa: BLE001
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        return CheckResult(
            proxy=proxy,
            live=False,
            error=str(exc),
            elapsed_ms=elapsed_ms,
        )


def check_proxies(
    proxies: Sequence[Proxy],
    *,
    test_url: str,
    timeout: float,
    workers: int,
    proxy_protocol: str,
    progress_every: int,
) -> tuple[List[CheckResult], List[CheckResult]]:
    live_results: List[CheckResult] = []
    dead_results: List[CheckResult] = []
    total = len(proxies)

    if total == 0:
        return live_results, dead_results

    print(
        f"[+] Checking {total} proxies with {workers} workers "
        f"(timeout={timeout}s, protocol={proxy_protocol})..."
    )

    completed = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        future_to_proxy = {
            pool.submit(
                check_proxy,
                proxy,
                test_url,
                timeout,
                proxy_protocol,
            ): proxy
            for proxy in proxies
        }

        for future in concurrent.futures.as_completed(future_to_proxy):
            completed += 1
            result = future.result()
            if result.live:
                live_results.append(result)
            else:
                dead_results.append(result)

            if completed % progress_every == 0 or completed == total:
                print(
                    f"[>] Progress: {completed}/{total} | "
                    f"live={len(live_results)} dead={len(dead_results)}"
                )

    return live_results, dead_results


def write_lines(path: Path, values: Iterable[str]) -> None:
    path.write_text("\n".join(values) + "\n", encoding="utf-8")


def write_report(
    output_dir: Path,
    all_proxies: Sequence[Proxy],
    live_results: Sequence[CheckResult],
    dead_results: Sequence[CheckResult],
    elapsed_seconds: float,
) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)

    all_path = output_dir / "all_proxies.txt"
    live_path = output_dir / "live_proxies.txt"
    dead_path = output_dir / "dead_proxies.txt"
    dead_verbose_path = output_dir / "dead_proxies_verbose.txt"
    report_path = output_dir / "report.json"

    write_lines(all_path, (p.as_host_port() for p in all_proxies))
    write_lines(live_path, (entry.proxy.as_host_port() for entry in live_results))
    write_lines(dead_path, (entry.proxy.as_host_port() for entry in dead_results))
    write_lines(
        dead_verbose_path,
        (
            f"{entry.proxy.as_host_port()} | status={entry.status_code} | "
            f"error={entry.error or '-'} | elapsed_ms={entry.elapsed_ms or '-'}"
            for entry in dead_results
        ),
    )

    report_payload = {
        "total_scraped": len(all_proxies),
        "live_count": len(live_results),
        "dead_count": len(dead_results),
        "success_rate_percent": round(
            (len(live_results) / len(all_proxies) * 100) if all_proxies else 0.0,
            2,
        ),
        "elapsed_seconds": round(elapsed_seconds, 2),
        "generated_files": {
            "all_proxies": str(all_path),
            "live_proxies": str(live_path),
            "dead_proxies": str(dead_path),
            "dead_proxies_verbose": str(dead_verbose_path),
        },
    }
    report_path.write_text(json.dumps(report_payload, indent=2), encoding="utf-8")

    print(f"[+] Saved output files in: {output_dir}")
    print(f"[+] Live proxies: {live_path}")
    print(f"[+] Dead proxies: {dead_path}")
    print(f"[+] Report: {report_path}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Scrape proxy lists from public sources and check each proxy as "
            "live or dead."
        )
    )
    parser.add_argument(
        "--source",
        action="append",
        default=[],
        help="Extra proxy source URL (repeatable).",
    )
    parser.add_argument(
        "--sources-file",
        type=Path,
        help="Path to file containing proxy source URLs (one per line).",
    )
    parser.add_argument(
        "--fetch-timeout",
        type=float,
        default=15.0,
        help="Timeout in seconds for downloading source lists.",
    )
    parser.add_argument(
        "--source-workers",
        type=int,
        default=10,
        help="Concurrent workers for scraping source URLs.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=6.0,
        help="Timeout in seconds for checking each proxy.",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=250,
        help="Concurrent workers for checking proxies.",
    )
    parser.add_argument(
        "--proxy-protocol",
        choices=("http", "https"),
        default="http",
        help="Protocol used when connecting through candidate proxies.",
    )
    parser.add_argument(
        "--test-url",
        default="http://httpbin.org/ip",
        help="Target URL used to verify proxy liveness.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        help="Optional cap on number of scraped proxies to check.",
    )
    parser.add_argument(
        "--progress-every",
        type=int,
        default=100,
        help="Print progress after this many completed checks.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("proxy_results"),
        help="Directory where output files are written.",
    )
    parser.add_argument(
        "--fail-if-no-live",
        action="store_true",
        help="Exit with status 1 if zero live proxies are found.",
    )
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    if args.workers < 1:
        parser.error("--workers must be >= 1")
    if args.source_workers < 1:
        parser.error("--source-workers must be >= 1")
    if args.timeout <= 0:
        parser.error("--timeout must be > 0")
    if args.fetch_timeout <= 0:
        parser.error("--fetch-timeout must be > 0")
    if args.progress_every < 1:
        parser.error("--progress-every must be >= 1")

    sources = list(DEFAULT_SOURCES)
    sources.extend(args.source)
    if args.sources_file:
        sources.extend(read_sources_file(args.sources_file))

    # Preserve order while removing duplicate source URLs.
    sources = list(dict.fromkeys(sources))

    started = time.perf_counter()
    all_proxies = scrape_proxies(
        sources,
        fetch_timeout=args.fetch_timeout,
        source_workers=args.source_workers,
    )

    if args.limit is not None and args.limit > 0:
        all_proxies = all_proxies[: args.limit]
        print(f"[+] Limiting checks to first {len(all_proxies)} proxies.")

    live_results, dead_results = check_proxies(
        all_proxies,
        test_url=args.test_url,
        timeout=args.timeout,
        workers=args.workers,
        proxy_protocol=args.proxy_protocol,
        progress_every=args.progress_every,
    )

    elapsed = time.perf_counter() - started
    write_report(
        args.output_dir,
        all_proxies,
        live_results,
        dead_results,
        elapsed_seconds=elapsed,
    )

    success_rate = (len(live_results) / len(all_proxies) * 100) if all_proxies else 0.0
    print(
        "[+] Done: "
        f"total={len(all_proxies)} live={len(live_results)} dead={len(dead_results)} "
        f"success_rate={success_rate:.2f}% elapsed={elapsed:.2f}s"
    )

    if args.fail_if_no_live and len(live_results) == 0:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
