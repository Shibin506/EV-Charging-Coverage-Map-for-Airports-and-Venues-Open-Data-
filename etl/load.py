"""Load the station snapshot and venues into PostGIS and compute coverage."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Iterable

import psycopg

from evmap.cities import CITIES

SCHEMA = Path(__file__).resolve().parent.parent / "db" / "schema.sql"


def connect(url: str | None = None, wait_s: float = 30.0) -> psycopg.Connection:
    """Connect, retrying for up to `wait_s` seconds while the server starts."""
    url = url or os.environ.get("DATABASE_URL", "postgresql://localhost/evmap")
    deadline = time.monotonic() + wait_s
    while True:
        try:
            return psycopg.connect(url, connect_timeout=5)
        except psycopg.OperationalError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(1)


def create_schema(conn: psycopg.Connection) -> None:
    conn.execute(SCHEMA.read_text())


def load_cities(conn: psycopg.Connection) -> None:
    with conn.cursor() as cur:
        cur.executemany(
            """INSERT INTO cities (slug, name, state, lat, lon, radius_km)
               VALUES (%s, %s, %s, %s, %s, %s)
               ON CONFLICT (slug) DO UPDATE SET name = EXCLUDED.name, state = EXCLUDED.state,
                   lat = EXCLUDED.lat, lon = EXCLUDED.lon, radius_km = EXCLUDED.radius_km""",
            [(c.slug, c.name, c.state, c.lat, c.lon, c.radius_km) for c in CITIES],
        )


def load_stations(conn: psycopg.Connection, rows: Iterable[dict]) -> int:
    """Replace the stations table with `rows` (dicts with etl.afdc.COLUMNS)."""
    with conn.cursor() as cur:
        cur.execute("CREATE TEMP TABLE stage_stations (LIKE stations INCLUDING DEFAULTS) ON COMMIT DROP")
        cur.execute("ALTER TABLE stage_stations DROP COLUMN geog, ADD COLUMN lat float8, ADD COLUMN lon float8")
        cols = ("id", "name", "address", "city", "state", "zip", "level1", "level2", "dc_fast",
                "connectors", "network", "facility_type", "access_hours", "last_confirmed", "updated_at",
                "lat", "lon")
        n = 0
        with cur.copy(f"COPY stage_stations ({', '.join(cols)}) FROM STDIN") as copy:
            for r in rows:
                copy.write_row((
                    int(r["id"]), r["name"], r["address"] or None, r["city"] or None, r["state"] or None,
                    r["zip"] or None, int(r["level1"] or 0), int(r["level2"] or 0), int(r["dc_fast"] or 0),
                    [c for c in (r["connectors"] or "").split("|") if c], r["network"] or None,
                    r["facility_type"] or None, r["access_hours"] or None, r["last_confirmed"] or None,
                    r["updated_at"] or None, float(r["lat"]), float(r["lon"]),
                ))
                n += 1
        cur.execute("TRUNCATE stations")
        cur.execute(
            f"""INSERT INTO stations ({', '.join(cols[:-2])}, geog)
                SELECT {', '.join(cols[:-2])}, ST_SetSRID(ST_MakePoint(lon, lat), 4326)::geography
                FROM stage_stations"""
        )
    return n


def load_venues(conn: psycopg.Connection, venues: Iterable[dict]) -> int:
    rows = [
        (v["id"], v["name"], v["type"], v["city"], v["source"], v["ref"] or None, float(v["lon"]), float(v["lat"]))
        for v in venues
    ]
    with conn.cursor() as cur:
        cur.execute("TRUNCATE venues")
        cur.executemany(
            """INSERT INTO venues (id, name, type, city_slug, source, ref, geog)
               VALUES (%s, %s, %s, %s, %s, %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography)""",
            rows,
        )
    return len(rows)


def refresh_coverage(conn: psycopg.Connection) -> None:
    conn.execute("REFRESH MATERIALIZED VIEW venue_coverage")
    conn.execute("ANALYZE stations; ANALYZE venues; ANALYZE venue_coverage")
