"""Async live/dead checker for HTTP, HTTPS, SOCKS4 and SOCKS5 proxies.

Each proxy is exercised against a small set of "judge" endpoints that echo
the request back as JSON, which lets us measure latency, detect anonymity
level, and learn the exit IP. SOCKS proxies are supported via
``aiohttp_socks.ProxyConnector``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Iterable, List, Optional, Sequence

import aiohttp

try:
    from aiohttp_socks import ProxyConnector
    _HAS_SOCKS = True
except Exception:  # pragma: no cover
    _HAS_SOCKS = False

from .models import Anonymity, CheckResult, Proxy, ProxyType


log = logging.getLogger(__name__)


# Judges should return JSON-ish content that tells us at least the client IP
# and the headers the server saw. They are tried in order until one succeeds.
DEFAULT_JUDGES: Sequence[str] = (
    "https://api.ipify.org?format=json",
    "https://ifconfig.co/json",
    "https://ipinfo.io/json",
    "http://ip-api.com/json/",
)


_PROXY_HEADER_HINTS = (
    "via",
    "x-forwarded-for",
    "forwarded",
    "x-real-ip",
    "client-ip",
    "proxy-connection",
    "x-proxy-id",
    "x-forwarded",
    "x-forwarded-host",
    "x-forwarded-proto",
)


def _parse_judge_payload(text: str) -> dict:
    """Extract a JSON dict from a judge response, tolerating noise."""
    try:
        return json.loads(text)
    except Exception:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            try:
                return json.loads(text[start : end + 1])
            except Exception:
                pass
    return {}


def _detect_anonymity(
    payload: dict, headers_seen: dict, local_ip: Optional[str]
) -> tuple[Anonymity, Optional[str]]:
    """Classify anonymity based on what the judge reported back."""
    exit_ip: Optional[str] = None
    for k in ("ip", "origin", "query", "ipAddress", "client_ip"):
        v = payload.get(k)
        if isinstance(v, str) and v:
            exit_ip = v.split(",")[0].strip()
            break

    proxy_headers_present = any(
        h.lower() in _PROXY_HEADER_HINTS for h in headers_seen.keys()
    )

    if local_ip and exit_ip and local_ip in (exit_ip or ""):
        anon = Anonymity.TRANSPARENT
    elif proxy_headers_present:
        anon = Anonymity.ANONYMOUS
    elif exit_ip:
        anon = Anonymity.ELITE
    else:
        anon = Anonymity.UNKNOWN
    return anon, exit_ip


class ProxyChecker:
    """Concurrent proxy checker with latency + anonymity detection."""

    def __init__(
        self,
        timeout: float = 10.0,
        concurrency: int = 200,
        judges: Sequence[str] = DEFAULT_JUDGES,
        local_ip: Optional[str] = None,
        user_agent: str = "proxyhunter/0.1 (+https://github.com)",
    ) -> None:
        self.timeout = timeout
        self.semaphore = asyncio.Semaphore(concurrency)
        self.judges = list(judges)
        self.local_ip = local_ip
        self.headers = {
            "User-Agent": user_agent,
            "Accept": "application/json, text/plain, */*",
            "Cache-Control": "no-cache",
        }

    # ------------------------------------------------------------------ utils
    async def discover_local_ip(self) -> Optional[str]:
        """Best-effort lookup of the machine's public IP for anonymity calc."""
        if self.local_ip:
            return self.local_ip
        client_timeout = aiohttp.ClientTimeout(total=self.timeout)
        try:
            async with aiohttp.ClientSession(timeout=client_timeout) as s:
                for url in self.judges:
                    try:
                        async with s.get(url, headers=self.headers) as r:
                            if r.status != 200:
                                continue
                            data = _parse_judge_payload(await r.text(errors="ignore"))
                            for k in ("ip", "origin", "query", "ipAddress"):
                                v = data.get(k)
                                if isinstance(v, str) and v:
                                    self.local_ip = v.split(",")[0].strip()
                                    return self.local_ip
                    except Exception:
                        continue
        except Exception:
            pass
        return None

    # ---------------------------------------------------------------- checking
    def _make_session(self, proxy: Proxy) -> tuple[aiohttp.ClientSession, Optional[str]]:
        """Build a session configured to use ``proxy``.

        Returns ``(session, http_proxy_url_or_None)``. For HTTP/HTTPS proxies
        we pass the URL through the per-request ``proxy=`` argument; for SOCKS
        we install a connector instead.
        """
        timeout = aiohttp.ClientTimeout(total=self.timeout)
        if proxy.type in (ProxyType.SOCKS4, ProxyType.SOCKS5):
            if not _HAS_SOCKS:
                raise RuntimeError(
                    "aiohttp_socks is required for SOCKS proxies. "
                    "Install with: pip install aiohttp-socks"
                )
            connector = ProxyConnector.from_url(proxy.url)
            session = aiohttp.ClientSession(connector=connector, timeout=timeout)
            return session, None
        # HTTP / HTTPS proxy — same scheme, attached per-request.
        session = aiohttp.ClientSession(timeout=timeout)
        return session, f"http://{proxy.host}:{proxy.port}"

    async def check(self, proxy: Proxy) -> CheckResult:
        """Check a single proxy against the configured judges."""
        async with self.semaphore:
            try:
                session, http_proxy = self._make_session(proxy)
            except Exception as e:
                return CheckResult(proxy=proxy, alive=False, error=str(e))

            try:
                last_error: Optional[str] = None
                for judge in self.judges:
                    started = time.perf_counter()
                    try:
                        async with session.get(
                            judge,
                            headers=self.headers,
                            proxy=http_proxy,
                            allow_redirects=True,
                        ) as resp:
                            if resp.status >= 400:
                                last_error = f"HTTP {resp.status} via {judge}"
                                continue
                            text = await resp.text(errors="ignore")
                    except asyncio.TimeoutError:
                        last_error = f"timeout via {judge}"
                        continue
                    except aiohttp.ClientError as e:
                        last_error = f"{type(e).__name__}: {e}"
                        continue
                    except Exception as e:
                        last_error = f"{type(e).__name__}: {e}"
                        continue

                    latency_ms = (time.perf_counter() - started) * 1000.0
                    payload = _parse_judge_payload(text)
                    anon, exit_ip = _detect_anonymity(payload, {}, self.local_ip)
                    country = None
                    for k in ("country", "country_code", "countryCode"):
                        v = payload.get(k)
                        if isinstance(v, str) and v:
                            country = v
                            break
                    return CheckResult(
                        proxy=proxy,
                        alive=True,
                        latency_ms=round(latency_ms, 1),
                        anonymity=anon,
                        exit_ip=exit_ip,
                        country=country,
                        checked_via=judge,
                    )
                return CheckResult(proxy=proxy, alive=False, error=last_error or "no judge succeeded")
            finally:
                await session.close()

    async def check_many(
        self,
        proxies: Iterable[Proxy],
        progress_cb=None,
    ) -> List[CheckResult]:
        """Check many proxies concurrently. ``progress_cb(result)`` is called
        each time a proxy finishes (alive or dead)."""
        proxies = list(proxies)

        async def _wrap(p: Proxy) -> CheckResult:
            r = await self.check(p)
            if progress_cb is not None:
                try:
                    progress_cb(r)
                except Exception:
                    log.exception("progress callback raised")
            return r

        tasks = [asyncio.create_task(_wrap(p)) for p in proxies]
        results: List[CheckResult] = []
        for fut in asyncio.as_completed(tasks):
            results.append(await fut)
        return results


async def check_many(
    proxies: Iterable[Proxy],
    timeout: float = 10.0,
    concurrency: int = 200,
    judges: Sequence[str] = DEFAULT_JUDGES,
    progress_cb=None,
) -> List[CheckResult]:
    """Convenience wrapper around :class:`ProxyChecker`."""
    checker = ProxyChecker(timeout=timeout, concurrency=concurrency, judges=judges)
    await checker.discover_local_ip()
    return await checker.check_many(proxies, progress_cb=progress_cb)
