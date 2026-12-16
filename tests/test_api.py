"""API tests against a small PostGIS database (see conftest.py)."""
# Distances are checked to 1%: PostGIS measures on the WGS84 spheroid, the fixture
# places stations with a spherical miles-to-degrees factor.

import csv
import io

import psycopg
import pytest

from evmap.geo import METERS_PER_MILE, haversine_m
from tests.conftest import STATIONS, VENUES


def test_index_and_static(client):
    r = client.get("/")
    assert r.status_code == 200 and b'id="map"' in r.data
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/vendor/leaflet/leaflet.js").status_code == 200


def test_health(client):
    assert client.get("/api/health").get_json() == {
        "status": "ok", "stations": len(STATIONS), "fast_stations": 7, "venues": len(VENUES)}


def test_coverage_ranks_biggest_gap_first(client):
    d = client.get("/api/coverage").get_json()
    assert d["total"] == 4
    assert d["tiers"] == {"gap": 2, "thin": 1, "covered": 1}
    ids = [v["id"] for v in d["items"]]
    assert ids == ["osm:node/3", "osm:node/2", "osm:way/1", "airport:KTST"]
    assert [v["rank"] for v in d["items"]] == [1, 2, 3, 4]
    dist = [v["nearest_fast_mi"] for v in d["items"]]
    assert dist == sorted(dist, reverse=True)


def test_distances_and_counts(client):
    items = {v["id"]: v for v in client.get("/api/coverage").get_json()["items"]}
    airport, stadium, hotel = items["airport:KTST"], items["osm:way/1"], items["osm:node/2"]
    assert airport["nearest_fast_mi"] == pytest.approx(0.5, rel=0.01)
    assert airport["nearest_fast"]["name"] == "Airport Fast"
    assert (airport["fast_stations_1mi"], airport["fast_ports_1mi"]) == (2, 12)
    assert airport["l2_ports_quarter_mi"] == 6
    assert airport["tier"] == "covered"
    assert stadium["nearest_fast_mi"] == pytest.approx(2.0, rel=0.01) and stadium["tier"] == "thin"
    assert stadium["fast_stations_1mi"] == 0
    # The hotel has a Level 2 station 0.3 mi away, but its nearest *fast* charger is 5 mi.
    assert hotel["nearest_fast_mi"] == pytest.approx(5.0, rel=0.01) and hotel["tier"] == "gap"
    assert hotel["l2_ports_quarter_mi"] == 0


def test_knn_matches_brute_force(database_url):
    """The GiST nearest-neighbour search agrees with an exhaustive haversine scan."""
    fast = [(float(s["lat"]), float(s["lon"])) for s in STATIONS if s["dc_fast"] > 0]
    with psycopg.connect(database_url) as conn:
        rows = conn.execute("SELECT id, lat, lon, nearest_fast_m FROM venue_coverage").fetchall()
    for vid, lat, lon, got in rows:
        want = min(haversine_m(lat, lon, a, b) for a, b in fast)
        assert got == pytest.approx(want, rel=0.005), vid  # spheroid vs sphere


@pytest.mark.parametrize("query,expected", [
    ("city=dallas", {"airport:KTST", "osm:way/1", "osm:node/2"}),
    ("city=phoenix", {"osm:node/3"}),
    ("city=dallas,phoenix&type=hotel", {"osm:node/2", "osm:node/3"}),
    ("type=airport,stadium", {"airport:KTST", "osm:way/1"}),
    ("tier=gap", {"osm:node/2", "osm:node/3"}),
    ("tier=thin,covered&type=stadium", {"osm:way/1"}),
    ("q=stadium", {"osm:way/1"}),
    ("q=50%25", {"osm:node/2"}),      # % is matched literally, not as a wildcard
    ("q=_", set()),
    ("city=all&type=all&tier=all", {v["id"] for v in VENUES}),
    ("city=san-jose", set()),
])
def test_coverage_filters(client, query, expected):
    d = client.get(f"/api/coverage?{query}").get_json()
    assert {v["id"] for v in d["items"]} == expected
    assert d["total"] == len(expected)


@pytest.mark.parametrize("query,message", [
    ("city=atlantis", "unknown city"),
    ("type=boat", "unknown type"),
    ("tier=great", "unknown tier"),
    ("sort=random", "unknown sort"),
    ("limit=0", "limit must be between"),
    ("limit=5000", "limit must be between"),
    ("offset=-1", "offset must be between"),
    ("limit=ten", "limit must be an integer"),
])
def test_coverage_rejects_bad_input(client, query, message):
    r = client.get(f"/api/coverage?{query}")
    assert r.status_code == 400
    assert message in r.get_json()["error"]


def test_coverage_paging_keeps_global_rank(client):
    page2 = client.get("/api/coverage?limit=2&offset=2").get_json()
    assert [v["rank"] for v in page2["items"]] == [3, 4]
    assert page2["total"] == 4


@pytest.mark.parametrize("sort,first", [
    ("distance_asc", "airport:KTST"),
    ("ports_asc", "osm:node/3"),
])
def test_coverage_sorts(client, sort, first):
    assert client.get(f"/api/coverage?sort={sort}").get_json()["items"][0]["id"] == first


def test_coverage_sort_by_name(client):
    # Where "=HYPERLINK..." lands depends on the database collation; the rest does not.
    names = [v["name"] for v in client.get("/api/coverage?sort=name").get_json()["items"]]
    rest = [n for n in names if not n.startswith("=")]
    assert rest == ["Desert Hotel", "Test International Airport", "Test Stadium"]


def test_csv_export(client):
    r = client.get("/api/coverage.csv?city=dallas&tier=gap,thin")
    assert r.status_code == 200 and r.mimetype == "text/csv"
    assert r.headers["Content-Disposition"] == 'attachment; filename="ev-coverage-dallas-gap-thin.csv"'
    rows = list(csv.DictReader(io.StringIO(r.get_data(as_text=True))))
    assert [x["venue_id"] for x in rows] == ["osm:node/2", "osm:way/1"]
    hotel = rows[0]
    assert hotel["venue"].startswith("'=HYPERLINK")  # neutralised for spreadsheets
    assert hotel["rank"] == "1" and hotel["tier"] == "gap" and hotel["notes"] == ""
    assert float(hotel["nearest_fast_mi"]) == pytest.approx(5.0, abs=0.02)
    assert float(hotel["lon"]) < 0  # numbers are not prefixed
    assert hotel["nearest_fast_station"] == "Hotel Fast"


def test_csv_export_all(client):
    r = client.get("/api/coverage.csv")
    assert 'filename="ev-coverage-all-cities.csv"' in r.headers["Content-Disposition"]
    assert len(r.get_data(as_text=True).strip().splitlines()) == 1 + len(VENUES)


def test_points(client):
    d = client.get("/api/coverage/points?city=dallas").get_json()
    assert d["columns"][:4] == ["id", "name", "type", "tier"]
    assert {row[0] for row in d["rows"]} == {"airport:KTST", "osm:way/1", "osm:node/2"}


def test_venue_detail(client):
    d = client.get("/api/venues/osm:way/1").get_json()
    assert d["venue"]["name"] == "Test Stadium"
    near = d["nearest_fast"]
    assert len(near) == 5
    assert near[0]["name"] == "Stadium Fast"
    assert [s["distance_mi"] for s in near] == sorted(s["distance_mi"] for s in near)
    assert all(s["dc_fast_ports"] > 0 for s in near)
    assert near[0]["connectors"] == ["J1772", "CCS"]
    assert near[0]["last_confirmed"] == "2026-11-01"


def test_venue_not_found(client):
    r = client.get("/api/venues/airport:NOPE")
    assert r.status_code == 404 and "no venue" in r.get_json()["error"]


def test_cities(client):
    d = client.get("/api/cities").get_json()
    assert len(d["cities"]) == 10
    dallas = next(c for c in d["cities"] if c["slug"] == "dallas")
    assert dallas["venues"] == 3
    assert dallas["tiers"] == {"gap": 1, "thin": 1, "covered": 1}
    assert dallas["fast_stations"] == 7
    assert d["venue_types"] == ["airport", "stadium", "hotel"]


def test_stations_bbox(client):
    lat, lon = 32.7767, -96.7970
    bbox = f"{lon - 0.01},{lat - 0.01},{lon + 0.01},{lat + 0.03}"
    fast = client.get(f"/api/stations?bbox={bbox}").get_json()
    assert {f["id"] for f in fast["features"]} == {1, 2}
    assert fast["features"][0]["properties"]["dc_fast"] == 8  # most ports first
    assert fast["truncated"] is False
    every = client.get(f"/api/stations?bbox={bbox}&kind=all").get_json()
    assert {f["id"] for f in every["features"]} == {1, 2, 3}
    one = client.get(f"/api/stations?bbox={bbox}&limit=1").get_json()
    assert len(one["features"]) == 1 and one["truncated"] is True
    assert one["features"][0]["geometry"]["coordinates"][0] == pytest.approx(lon)


@pytest.mark.parametrize("query", [
    "", "bbox=1,2,3", "bbox=a,b,c,d", "bbox=10,0,5,1", "bbox=-200,0,0,1", "bbox=0,0,1,1&kind=slow",
])
def test_stations_rejects_bad_input(client, query):
    assert client.get(f"/api/stations?{query}").status_code == 400


def test_mile_tiers_boundaries(database_url):
    """Tier edges: exactly 1 mile is covered, exactly 3 miles is thin."""
    with psycopg.connect(database_url) as conn:
        tiers = conn.execute(
            """SELECT d, CASE WHEN d > 3 * %(m)s THEN 'gap' WHEN d > %(m)s THEN 'thin' ELSE 'covered' END
               FROM unnest(ARRAY[%(m)s, %(m)s * 1.0001, 3 * %(m)s, 3 * %(m)s * 1.0001]) AS d""",
            {"m": METERS_PER_MILE},
        ).fetchall()
    assert [t for _, t in tiers] == ["covered", "thin", "thin", "gap"]
