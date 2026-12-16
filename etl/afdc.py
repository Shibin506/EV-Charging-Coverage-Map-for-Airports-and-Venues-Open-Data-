"""Fetch EV charging stations from the U.S. Department of Energy's Alternative
Fuels Data Center (AFDC) API and turn them into compact rows.

API docs: https://developer.nlr.gov/docs/transportation/alt-fuel-stations-v1/
(the NREL developer network moved from developer.nrel.gov to developer.nlr.gov
when the lab became the National Laboratory of the Rockies). Get a free key at
https://developer.nlr.gov/signup/ ; DEMO_KEY works for a one-off download.
"""

from __future__ import annotations

import csv
import gzip
import json
import os
import urllib.parse
import urllib.request
from typing import Iterable, Iterator

API_BASE = os.environ.get("AFDC_API_BASE", "https://developer.nlr.gov/api/alt-fuel-stations/v1.json")

# Columns of the compact snapshot (data/stations.csv.gz) and the stations table.
COLUMNS = [
    "id", "name", "address", "city", "state", "zip", "lat", "lon",
    "level1", "level2", "dc_fast", "connectors", "network",
    "facility_type", "access_hours", "last_confirmed", "updated_at",
]


def fetch(api_key: str | None = None, timeout: int = 600) -> dict:
    """Download every public, open EV station in the U.S. in one request."""
    params = {
        "fuel_type": "ELEC",
        "access": "public",
        "status": "E",  # open (not planned or temporarily unavailable)
        "country": "US",
        "limit": "all",
        "api_key": api_key or os.environ.get("AFDC_API_KEY", "DEMO_KEY"),
    }
    req = urllib.request.Request(
        f"{API_BASE}?{urllib.parse.urlencode(params)}",
        headers={"User-Agent": "ev-coverage-map/0.1", "Accept-Encoding": "gzip"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
    return json.loads(body)


def _int(v) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def to_row(s: dict) -> dict | None:
    """One AFDC station record as a compact row; None if it has no usable location."""
    lat, lon = s.get("latitude"), s.get("longitude")
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return {
        "id": s["id"],
        "name": (s.get("station_name") or "").strip(),
        "address": (s.get("street_address") or "").strip(),
        "city": (s.get("city") or "").strip(),
        "state": s.get("state") or "",
        "zip": s.get("zip") or "",
        "lat": round(float(lat), 6),
        "lon": round(float(lon), 6),
        "level1": _int(s.get("ev_level1_evse_num")),
        "level2": _int(s.get("ev_level2_evse_num")),
        "dc_fast": _int(s.get("ev_dc_fast_num")),
        "connectors": "|".join(s.get("ev_connector_types") or []),
        "network": s.get("ev_network") or "",
        "facility_type": s.get("facility_type") or "",
        "access_hours": (s.get("access_days_time") or "").strip(),
        "last_confirmed": s.get("date_last_confirmed") or "",
        "updated_at": s.get("updated_at") or "",
    }


def rows(payload: dict) -> Iterator[dict]:
    for s in payload.get("fuel_stations", []):
        r = to_row(s)
        if r is not None:
            yield r


def write_snapshot(rows_: Iterable[dict], path: str) -> int:
    """Write rows to a gzipped CSV. Returns the number written."""
    n = 0
    with gzip.open(path, "wt", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        for r in sorted(rows_, key=lambda r: r["id"]):
            w.writerow(r)
            n += 1
    return n


def read_snapshot(path: str) -> Iterator[dict]:
    with gzip.open(path, "rt", newline="", encoding="utf-8") as f:
        yield from csv.DictReader(f)
