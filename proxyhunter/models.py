"""Data models for proxyhunter."""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from enum import Enum
from typing import Optional


class ProxyType(str, Enum):
    HTTP = "http"
    HTTPS = "https"
    SOCKS4 = "socks4"
    SOCKS5 = "socks5"


class Anonymity(str, Enum):
    UNKNOWN = "unknown"
    TRANSPARENT = "transparent"
    ANONYMOUS = "anonymous"
    ELITE = "elite"


@dataclass(frozen=True)
class Proxy:
    """A proxy candidate (host:port + protocol type)."""

    host: str
    port: int
    type: ProxyType = ProxyType.HTTP

    @property
    def address(self) -> str:
        return f"{self.host}:{self.port}"

    @property
    def url(self) -> str:
        return f"{self.type.value}://{self.host}:{self.port}"

    def __str__(self) -> str:
        return self.url


@dataclass
class CheckResult:
    """Result of checking a single proxy."""

    proxy: Proxy
    alive: bool
    latency_ms: Optional[float] = None
    anonymity: Anonymity = Anonymity.UNKNOWN
    exit_ip: Optional[str] = None
    country: Optional[str] = None
    error: Optional[str] = None
    checked_via: Optional[str] = None

    def to_dict(self) -> dict:
        d = asdict(self)
        d["proxy"] = {
            "host": self.proxy.host,
            "port": self.proxy.port,
            "type": self.proxy.type.value,
            "url": self.proxy.url,
        }
        d["anonymity"] = self.anonymity.value
        return d
