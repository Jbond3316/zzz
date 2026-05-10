# proxyhunter

A fast async **proxy scraper + live/dead checker** for HTTP, HTTPS, SOCKS4 and
SOCKS5 proxies. Built on `asyncio` + `aiohttp` + `aiohttp_socks`, with a rich
terminal UI.

## Features

- Scrapes from **30+ public proxy lists** in parallel (TheSpeedX, monosans,
  proxifly, ShiftyTR, mmpx12, hookzof, ProxyScrape, proxy-list.download, …).
- Verifies each proxy with one of several **judge endpoints**
  (`api.ipify.org`, `ifconfig.co`, `ipinfo.io`, `ip-api.com`).
- Reports **latency**, **anonymity level** (`transparent` / `anonymous` /
  `elite`), **exit IP**, and **country**.
- Handles **HTTP, HTTPS, SOCKS4 and SOCKS5** in a single run.
- High concurrency (configurable) with a live `rich` progress bar.
- Exports results to **txt**, **json** and **csv** with filters
  (`--alive-only`, `--max-latency`, `--anonymity ...`).
- **Streaming output**: each alive proxy is appended to the output files
  the moment it's verified, so the files grow in real time. You can
  `tail -f alive.txt` while the job is running, and partial results
  survive `Ctrl-C` or a crash.
- Usable as a CLI (`proxyhunter`) **or** as a Python library.

## Install

```bash
git clone <this-repo>
cd <this-repo>
pip install -r requirements.txt
# or, install the package with the console script:
pip install -e .
```

Requires Python 3.9+.

## Quick start

Scrape and check every protocol, write the live ones to `alive.txt`:

```bash
python -m proxyhunter -o alive.txt
```

Only SOCKS5, with a tighter latency budget, exporting JSON + CSV:

```bash
python -m proxyhunter \
    --types socks5 \
    --timeout 6 \
    --concurrency 500 \
    --max-latency 1500 \
    --output-json socks5.json \
    --output-csv  socks5.csv
```

Check a local list of proxies (no scraping):

```bash
python -m proxyhunter --no-scrape -i my_proxies.txt -o working.txt
```

`my_proxies.txt` may use either of these formats per line:

```
1.2.3.4:8080
http://1.2.3.4:8080
socks5://5.6.7.8:1080
```

Limit to the first 200 candidates for a fast smoke test:

```bash
python -m proxyhunter --limit 200 --top 10
```

### CLI options (most useful)

| Flag | Description |
| --- | --- |
| `-t, --types`        | Comma-separated subset of `http,https,socks4,socks5`. |
| `-i, --input`        | Read proxies from a local file (in addition to scraped ones). |
| `--no-scrape`        | Skip bundled sources; check only `--input`. |
| `--no-check`         | Just scrape, don't verify. |
| `--timeout`          | Per-request timeout in seconds (default 10). |
| `--concurrency`      | Max concurrent checks (default 300). |
| `--limit N`          | Only check the first N candidates. |
| `--anonymity LEVEL`  | Filter exports by `transparent`/`anonymous`/`elite`. |
| `--max-latency MS`   | Drop slow proxies from the export. |
| `-o, --output-txt`   | Write `scheme://host:port` lines. |
| `--output-json`      | Write a JSON array of full results. |
| `--output-csv`       | Write a CSV with all columns. |
| `--top N`            | How many fastest proxies to print on screen. |
| `-v / -vv`           | Increase log verbosity. |

### Streaming output

When you pass `-o`, `--output-json`, or `--output-csv`, results are written
**incrementally** as each proxy is verified, not buffered until the end:

- `*.txt` — one `scheme://host:port` line appended per alive proxy.
- `*.csv` — header written immediately; one row appended per alive proxy.
- `*.json` — written as a JSON array opened on start; the closing `]` is
  written when the run finishes (or on `Ctrl-C` via the cleanup path).

So you can `tail -f alive.txt` (or watch the file size) during a long run
and start using the proxies the moment the first one comes back alive.

## Library usage

```python
import asyncio
from proxyhunter import ProxyScraper, ProxyChecker, ProxyType

async def main():
    scraper = ProxyScraper()
    proxies = await scraper.scrape(types=[ProxyType.HTTP, ProxyType.SOCKS5])

    checker = ProxyChecker(timeout=8, concurrency=400)
    await checker.discover_local_ip()
    results = await checker.check_many(proxies)

    alive = [r for r in results if r.alive]
    alive.sort(key=lambda r: r.latency_ms)
    for r in alive[:10]:
        print(r.proxy.url, r.latency_ms, "ms", r.anonymity.value, r.country)

asyncio.run(main())
```

## How anonymity is detected

Each judge endpoint returns the exit IP plus the request headers it saw. The
checker also queries the local public IP once at startup. Then:

- **transparent** — judge sees your real public IP.
- **anonymous**   — judge sees a different IP, but still receives proxy
  headers (`Via`, `X-Forwarded-For`, `Forwarded`, …).
- **elite**       — judge sees a different IP and no proxy-revealing headers.
- **unknown**     — judge response was malformed or local IP is unknown.

## Notes & caveats

- Free public proxies are **inherently unreliable**. Expect a small
  single-digit-percentage to be alive on any given run.
- Source URLs change over time. Bad sources are skipped silently; pass `-vv`
  to see which ones failed.
- Don't aim a few hundred concurrent requests at a single judge from your own
  IP — the defaults rotate across several judges to avoid this.
- This tool scrapes only **publicly listed** proxies. You're responsible for
  using them in compliance with applicable laws and the target sites' ToS.

## License

MIT
