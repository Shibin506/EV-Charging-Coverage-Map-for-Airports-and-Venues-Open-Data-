"""Fixtures: a small PostGIS database with venues at known distances.

The API tests need PostgreSQL with PostGIS. Point TEST_DATABASE_URL at an
empty database (default postgresql:///evmap_test); the tests are skipped if
it cannot be reached. The schema is created fresh for each test session.
"""

from __future__ import annotations

import os

import psycopg
import pytest

from etl import load
from evmap.geo import METERS_PER_MILE

TEST_DB = os.environ.get("TEST_DATABASE_URL", "postgresql:///evmap_test")

# Dallas downtown, from evmap.cities.
DAL_LAT, DAL_LON = 32.7767, -96.7970
MILE_DEG = METERS_PER_MILE / 111_195  # one mile of latitude, approximately


def north(lat: float, lon: float, miles: float) -> tuple[float, float]:
    return round(lat + miles * MILE_DEG, 6), lon


def station(id_, lat, lon, *, fast=0, l2=0, name=None, network="TestNet"):
    return {
        "id": id_, "name": name or f"Station {id_}", "address": "1 Main St", "city": "Dallas",
        "state": "TX", "zip": "75201", "lat": lat, "lon": lon, "level1": 0, "level2": l2,
        "dc_fast": fast, "connectors": "J1772|CCS" if fast else "J1772", "network": network,
        "facility_type": "", "access_hours": "24 hours daily", "last_confirmed": "2026-11-01",
        "updated_at": "2026-11-02T00:00:00Z",
    }


def venue(id_, name, type_, lat, lon, city="dallas", ref=""):
    return {"id": id_, "name": name, "type": type_, "city": city, "lat": lat, "lon": lon,
            "source": "test", "ref": ref}


# Three Dallas venues, each with its nearest fast charger due north at a known distance.
AIRPORT = (DAL_LAT, DAL_LON)                 # covered: fast charger 0.5 mi away
STADIUM = (DAL_LAT, DAL_LON + 0.2)           # thin:    2 mi
HOTEL = (DAL_LAT, DAL_LON - 0.2)             # gap:     5 mi (a Level 2 station is closer)
PHOENIX_HOTEL = (33.4484, -112.0740)         # gap:     no station nearer than Dallas

STATIONS = [
    station(1, *north(*AIRPORT, 0.5), fast=8, name="Airport Fast"),
    station(2, *north(*AIRPORT, 0.9), fast=4),
    station(3, *north(*AIRPORT, 0.1), l2=6),                    # walkable Level 2 at the airport
    station(4, *north(*STADIUM, 2.0), fast=2, name="Stadium Fast"),
    station(5, *north(*HOTEL, 5.0), fast=1, name="Hotel Fast"),
    station(6, *north(*HOTEL, 0.3), l2=2, name="Hotel Level 2 only"),
    station(7, *north(*STADIUM, 2.5), fast=6),
    station(8, *north(*STADIUM, 2.8), fast=2),
    station(9, *north(*STADIUM, 2.9), fast=2),
]
VENUES = [
    venue("airport:KTST", "Test International Airport", "airport", *AIRPORT, ref="TST"),
    venue("osm:way/1", "Test Stadium", "stadium", *STADIUM, ref="Q1"),
    venue("osm:node/2", "=HYPERLINK(\"x\") 50% Hotel", "hotel", *HOTEL),
    venue("osm:node/3", "Desert Hotel", "hotel", *PHOENIX_HOTEL, city="phoenix"),
]


@pytest.fixture(scope="session")
def database_url() -> str:
    try:
        conn = psycopg.connect(TEST_DB, connect_timeout=3)
    except psycopg.OperationalError as e:
        pytest.skip(f"no test database at {TEST_DB}: {e}")
    with conn:
        conn.execute("DROP MATERIALIZED VIEW IF EXISTS venue_coverage")
        conn.execute("DROP TABLE IF EXISTS venues, stations, cities CASCADE")
        load.create_schema(conn)
        load.load_cities(conn)
        load.load_stations(conn, STATIONS)
        load.load_venues(conn, VENUES)
        load.refresh_coverage(conn)
    conn.close()
    return TEST_DB


@pytest.fixture(scope="session")
def app(database_url):
    from evmap import create_app

    app = create_app(database_url)
    app.config["TESTING"] = True
    yield app
    app.extensions["evmap_pool"].close()


@pytest.fixture()
def client(app):
    return app.test_client()
