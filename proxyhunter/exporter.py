"""Export check results to txt / json / csv files.

Two flavours are provided:

- The free functions :func:`export_txt`, :func:`export_json`, :func:`export_csv`
  write a finished list of results in one shot.
- :class:`StreamingExporter` writes results **as they arrive**, flushing each
  line to disk so the output file grows in real time during a run. Use this
  for long jobs where you want partial results immediately and don't want to
  lose everything if the process is interrupted.
"""

from __future__ import annotations

import csv
import io
import json
import os
import threading
from typing import Iterable, List, Optional

from .models import Anonymity, CheckResult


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


_CSV_COLS = [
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


def _csv_row(r: CheckResult) -> list:
    return [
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


def export_csv(results: Iterable[CheckResult], path: str, alive_only: bool = True) -> int:
    """Write a CSV of results with the most useful columns."""
    n = 0
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(_CSV_COLS)
        for r in results:
            if alive_only and not r.alive:
                continue
            w.writerow(_csv_row(r))
            n += 1
    return n


# ---------------------------------------------------------------------------
# Streaming exporter — writes each result the moment it arrives.
# ---------------------------------------------------------------------------


def _passes_filters(
    r: CheckResult,
    *,
    alive_only: bool,
    anonymity: Optional[str],
    max_latency_ms: Optional[float],
) -> bool:
    if alive_only and not r.alive:
        return False
    if anonymity is not None and r.anonymity.value != anonymity:
        return False
    if max_latency_ms is not None and (
        r.latency_ms is None or r.latency_ms > max_latency_ms
    ):
        return False
    return True


class StreamingExporter:
    """Append results to txt/json/csv files as they arrive.

    Designed to be cheap to call from a (possibly threaded) progress
    callback: a single :class:`threading.Lock` serialises writes and every
    write is followed by ``flush()`` so partial output is durable.

    File formats:

    - **txt**  — one ``scheme://host:port`` line per accepted result.
    - **json** — a streaming JSON array. The opening ``[`` is written when
      the exporter is constructed; the closing ``]`` is written by
      :meth:`close`. Until then the file is *not* valid JSON, but each
      individual line *is* a valid JSON object you can parse.
    - **csv**  — header row first, then one row per accepted result.

    All three are optional; pass ``None`` for any path you don't want.
    """

    def __init__(
        self,
        txt_path: Optional[str] = None,
        json_path: Optional[str] = None,
        csv_path: Optional[str] = None,
        *,
        alive_only: bool = True,
        anonymity: Optional[str] = None,
        max_latency_ms: Optional[float] = None,
        scheme: bool = True,
    ) -> None:
        self._lock = threading.Lock()
        self._closed = False
        self.alive_only = alive_only
        self.anonymity = anonymity
        self.max_latency_ms = max_latency_ms
        self.scheme = scheme

        self.txt_path = txt_path
        self.json_path = json_path
        self.csv_path = csv_path

        self.txt_count = 0
        self.json_count = 0
        self.csv_count = 0

        self._txt_fp: Optional[io.TextIOBase] = None
        self._json_fp: Optional[io.TextIOBase] = None
        self._csv_fp: Optional[io.TextIOBase] = None
        self._csv_writer = None
        self._json_first = True

        if txt_path:
            os.makedirs(os.path.dirname(os.path.abspath(txt_path)) or ".", exist_ok=True)
            self._txt_fp = open(txt_path, "w", encoding="utf-8", buffering=1)

        if json_path:
            os.makedirs(os.path.dirname(os.path.abspath(json_path)) or ".", exist_ok=True)
            self._json_fp = open(json_path, "w", encoding="utf-8", buffering=1)
            self._json_fp.write("[\n")
            self._json_fp.flush()

        if csv_path:
            os.makedirs(os.path.dirname(os.path.abspath(csv_path)) or ".", exist_ok=True)
            self._csv_fp = open(csv_path, "w", encoding="utf-8", newline="", buffering=1)
            self._csv_writer = csv.writer(self._csv_fp)
            self._csv_writer.writerow(_CSV_COLS)
            self._csv_fp.flush()

    # ------------------------------------------------------------------
    @property
    def any_open(self) -> bool:
        return any((self._txt_fp, self._json_fp, self._csv_fp))

    def write(self, r: CheckResult) -> bool:
        """Write a result if it passes filters. Returns True if written."""
        if self._closed:
            raise RuntimeError("StreamingExporter is closed")
        if not _passes_filters(
            r,
            alive_only=self.alive_only,
            anonymity=self.anonymity,
            max_latency_ms=self.max_latency_ms,
        ):
            return False

        with self._lock:
            if self._txt_fp is not None:
                line = r.proxy.url if self.scheme else r.proxy.address
                self._txt_fp.write(line + "\n")
                self._txt_fp.flush()
                self.txt_count += 1

            if self._json_fp is not None:
                payload = json.dumps(r.to_dict(), ensure_ascii=False)
                if self._json_first:
                    self._json_fp.write("  " + payload)
                    self._json_first = False
                else:
                    self._json_fp.write(",\n  " + payload)
                self._json_fp.flush()
                self.json_count += 1

            if self._csv_writer is not None and self._csv_fp is not None:
                self._csv_writer.writerow(_csv_row(r))
                self._csv_fp.flush()
                self.csv_count += 1

        return True

    def close(self) -> None:
        if self._closed:
            return
        with self._lock:
            self._closed = True
            if self._txt_fp is not None:
                try:
                    self._txt_fp.flush()
                finally:
                    self._txt_fp.close()
                self._txt_fp = None
            if self._json_fp is not None:
                try:
                    if not self._json_first:
                        self._json_fp.write("\n")
                    self._json_fp.write("]\n")
                    self._json_fp.flush()
                finally:
                    self._json_fp.close()
                self._json_fp = None
            if self._csv_fp is not None:
                try:
                    self._csv_fp.flush()
                finally:
                    self._csv_fp.close()
                self._csv_fp = None
                self._csv_writer = None

    def __enter__(self) -> "StreamingExporter":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()
