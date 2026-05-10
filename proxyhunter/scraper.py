"""Async proxy scraper.

Fetches plain-text proxy lists from many sources concurrently and parses out
``host:port`` candidates. Bad sources are tolerated — failures are logged at
DEBUG level and skipped.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Iterable, List, Optional, Set, Tuple

import aiohttp

from .models import Proxy, ProxyType
from .sources import SOURCES, all_sources


log = logging.getLogger(__name__)

# host:port — host can be IPv4 or hostname; port 1-65535
_PROXY_RE = re.compile(
    r"(?P<host>(?:\d{1,3}\.){3}\d{1,3}|[a-zA-Z0-9][a-zA-Z0-9\-\.]{0,253}[a-zA-Z0-9])"
    r"[:\s,;|]+"
    r"(?P<port>\d{2,5})"
)

# Sometimes lines come with scheme prefixes like "http://1.2.3.4:8080".
_SCHEME_RE = re.compile(r"^(?P<scheme>https?|socks4|socks5)://", re.IGNORECASE)


def _parse_lines(text: str, default_type: ProxyType) -> List[Proxy]:
    """Parse a blob of text into Proxy objects."""
    found: List[Proxy] = []
    seen: Set[Tuple[str, int, ProxyType]] = set()
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", "//")):
            continue

        ptype = default_type
        m_scheme = _SCHEME_RE.match(line)
        if m_scheme:
            ptype = ProxyType(m_scheme.group("scheme").lower())
            line = line[m_scheme.end():]

        m = _PROXY_RE.search(line)
        if not m:
            continue
        host = m.group("host")
        try:
            port = int(m.group("port"))
        except ValueError:
            continue
        if not (1 <= port <= 65535):
            continue

        key = (host, port, ptype)
        if key in seen:
            continue
        seen.add(key)
        found.append(Proxy(host=host, port=port, type=ptype))
    return found


class ProxyScraper:
    """Concurrent scraper that fetches proxies from many sources."""

    def __init__(
        self,
        timeout: float = 15.0,
        concurrency: int = 32,
        user_agent: str = "proxyhunter/0.1 (+https://github.com)",
    ) -> None:
        self.timeout = aiohttp.ClientTimeout(total=timeout)
        self.semaphore = asyncio.Semaphore(concurrency)
        self.headers = {"User-Agent": user_agent, "Accept": "text/plain, */*"}

    async def _fetch(
        self, session: aiohttp.ClientSession, url: str, ptype: ProxyType
    ) -> List[Proxy]:
        async with self.semaphore:
            try:
                async with session.get(url, headers=self.headers, timeout=self.timeout) as resp:
                    if resp.status != 200:
                        log.debug("source %s returned HTTP %s", url, resp.status)
                        return []
                    text = await resp.text(errors="ignore")
            except (aiohttp.ClientError, asyncio.TimeoutError, UnicodeDecodeError) as e:
                log.debug("source %s failed: %s", url, e)
                return []
        proxies = _parse_lines(text, ptype)
        log.debug("source %s yielded %d proxies", url, len(proxies))
        return proxies

    async def scrape(
        self,
        types: Optional[Iterable[ProxyType]] = None,
        extra_sources: Optional[Iterable[Tuple[ProxyType, str]]] = None,
    ) -> List[Proxy]:
        """Scrape proxies of the given types. Returns a deduplicated list."""
        sources: List[Tuple[ProxyType, str]] = []
        wanted = set(types) if types else None
        for ptype, url in all_sources():
            if wanted is None or ptype in wanted:
                sources.append((ptype, url))
        if extra_sources:
            sources.extend(extra_sources)

        async with aiohttp.ClientSession() as session:
            tasks = [self._fetch(session, url, ptype) for ptype, url in sources]
            results = await asyncio.gather(*tasks, return_exceptions=False)

        seen: Set[Tuple[str, int, ProxyType]] = set()
        out: List[Proxy] = []
        for batch in results:
            for p in batch:
                key = (p.host, p.port, p.type)
                if key in seen:
                    continue
                seen.add(key)
                out.append(p)
        return out


async def scrape_all(
    types: Optional[Iterable[ProxyType]] = None,
    timeout: float = 15.0,
    concurrency: int = 32,
) -> List[Proxy]:
    """Convenience wrapper around :class:`ProxyScraper`."""
    scraper = ProxyScraper(timeout=timeout, concurrency=concurrency)
    return await scraper.scrape(types=types)
