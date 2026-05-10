"""Export check results to txt / json / csv files."""

from __future__ import annotations

import csv
import json
import os
from typing import Iterable, List

from .models import CheckResult


def export_txt(results: Iterable[CheckResult], path: str, scheme: bool = True) -> int:
    """Write alive proxies as ``scheme://host:port`` (or ``host:port``) lines."""
    n = 0
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for r in results:
            if not r.alive:
                continue
            line = r.proxy.url if scheme else r.proxy.address
            f.write(line + "\n")
            n += 1
    return n


def export_json(results: Iterable[CheckResult], path: str, alive_only: bool = True) -> int:
    """Write a JSON array of result dicts."""
    items: List[dict] = []
    for r in results:
        if alive_only and not r.alive:
            continue
        items.append(r.to_dict())
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(items, f, indent=2)
    return len(items)


def export_csv(results: Iterable[CheckResult], path: str, alive_only: bool = True) -> int:
    """Write a CSV of results with the most useful columns."""
    cols = [
        "type",
        "host",
        "port",
        "alive",
        "latency_ms",
        "anonymity",
        "exit_ip",
        "country",
        "error",
        "checked_via",
    ]
    n = 0
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for r in results:
            if alive_only and not r.alive:
                continue
            w.writerow(
                [
                    r.proxy.type.value,
                    r.proxy.host,
                    r.proxy.port,
                    int(r.alive),
                    r.latency_ms if r.latency_ms is not None else "",
                    r.anonymity.value,
                    r.exit_ip or "",
                    r.country or "",
                    r.error or "",
                    r.checked_via or "",
                ]
            )
            n += 1
    return n
