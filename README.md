# Proxy Scraper + Live/Dead Checker

`proxy_scraper.py` is a high-concurrency CLI tool that:

1. Scrapes proxy candidates from multiple public lists
2. Deduplicates and validates `ip:port` entries
3. Checks each proxy concurrently
4. Saves separate live/dead output files + JSON report

## Quick start

```bash
python3 proxy_scraper.py
```

This writes results into `proxy_results/`:

- `all_proxies.txt`
- `live_proxies.txt`
- `dead_proxies.txt`
- `dead_proxies_verbose.txt`
- `report.json`

## Useful examples

Check fewer proxies while testing:

```bash
python3 proxy_scraper.py --limit 200 --workers 100
```

Use a different target URL + tighter timeout:

```bash
python3 proxy_scraper.py \
  --test-url "http://example.com" \
  --timeout 4 \
  --progress-every 50
```

Add extra source URLs:

```bash
python3 proxy_scraper.py \
  --source "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/http.txt" \
  --source "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/http.txt"
```

Use a file with source URLs (one URL per line):

```bash
python3 proxy_scraper.py --sources-file sources.txt
```

Fail the process if no live proxies are found (CI friendly):

```bash
python3 proxy_scraper.py --fail-if-no-live
```

## Full CLI options

```bash
python3 proxy_scraper.py --help
```
