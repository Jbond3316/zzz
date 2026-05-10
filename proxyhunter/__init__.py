"""proxyhunter — async proxy scraper and live/dead checker."""

from .models import Proxy, CheckResult, ProxyType, Anonymity
from .scraper import ProxyScraper, scrape_all
from .checker import ProxyChecker, check_many
from .exporter import (
    StreamingExporter,
    export_csv,
    export_json,
    export_txt,
)

__all__ = [
    "Proxy",
    "CheckResult",
    "ProxyType",
    "Anonymity",
    "ProxyScraper",
    "scrape_all",
    "ProxyChecker",
    "check_many",
    "StreamingExporter",
    "export_txt",
    "export_json",
    "export_csv",
]

__version__ = "0.1.0"
