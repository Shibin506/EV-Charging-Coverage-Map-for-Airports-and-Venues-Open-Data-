"""Unit tests for the data pipeline (no network, no database)."""

import gzip

import pytest

from etl import afdc, venues
from evmap.cities import BY_SLUG, CITIES
from evmap.geo import METERS_PER_MILE, haversine_m, in_mexico, nearest_city


def test_haversine_known_distance():
    # LAX to JFK is about 3,983 km great-circle.
    d = haversine_m(33.9425, -118.4081, 40.6413, -73.7781)
    assert d == pytest.approx(3_983_000, rel=0.005)
    assert haversine_m(10, 10, 10, 10) == 0


def test_nearest_city_inside_and_outside():
    assert nearest_city(32.8968, -97.0380, CITIES).slug == "dallas"  # DFW
    assert nearest_city(39.7392, -104.9903, CITIES) is None  # Denver: not one of the ten


def test_city_bbox_contains_circle():
    c = BY_SLUG["chicago"]
    s, w, n, e = c.bbox()
    assert haversine_m(s, c.lon, c.lat, c.lon) == pytest.approx(c.radius_km * 1000, rel=0.01)
    assert w < c.lon < e and s < c.lat < n


AFDC_RECORD = {
    "id": 1234, "station_name": " Garage A ", "street_address": "1 World Way", "city": "Los Angeles",
    "state": "CA", "zip": "90045", "latitude": 33.9441234567, "longitude": -118.4012345678,
    "ev_level1_evse_num": None, "ev_level2_evse_num": 12, "ev_dc_fast_num": "4",
    "ev_connector_types": ["J1772", "J1772COMBO"], "ev_network": "ChargePoint Network",
    "facility_type": "PARKING_GARAGE", "access_days_time": "24 hours daily",
    "date_last_confirmed": "2026-10-01", "updated_at": "2026-10-02T12:00:00Z",
}


def test_afdc_to_row():
    r = afdc.to_row(AFDC_RECORD)
    assert r["name"] == "Garage A"
    assert (r["lat"], r["lon"]) == (33.944123, -118.401235)
    assert (r["level1"], r["level2"], r["dc_fast"]) == (0, 12, 4)
    assert r["connectors"] == "J1772|J1772COMBO"
    assert set(r) == set(afdc.COLUMNS)


@pytest.mark.parametrize("lat,lon", [(None, -118.0), (33.0, None), (95.0, 0.0), (0.0, 200.0)])
def test_afdc_rejects_bad_locations(lat, lon):
    assert afdc.to_row({**AFDC_RECORD, "latitude": lat, "longitude": lon}) is None


def test_snapshot_round_trip(tmp_path):
    payload = {"fuel_stations": [
        {**AFDC_RECORD, "id": 2},
        {**AFDC_RECORD, "id": 1, "latitude": None},
        {**AFDC_RECORD, "id": 3, "station_name": "Comma, \"quoted\" name"},
    ]}
    path = tmp_path / "s.csv.gz"
    assert afdc.write_snapshot(afdc.rows(payload), str(path)) == 2
    back = list(afdc.read_snapshot(str(path)))
    assert [r["id"] for r in back] == ["2", "3"]  # sorted by id, bad row dropped
    assert back[1]["name"] == 'Comma, "quoted" name'
    assert gzip.open(path, "rt").readline().strip() == ",".join(afdc.COLUMNS)


OURAIRPORTS = """\
id,ident,type,name,latitude_deg,longitude_deg,elevation_ft,continent,iso_country,iso_region,municipality,scheduled_service,icao_code,iata_code,gps_code,local_code,home_link,wikipedia_link,keywords
1,KDFW,large_airport,Dallas Fort Worth International Airport,32.896801,-97.038002,607,NA,US,US-TX,Dallas-Fort Worth,yes,KDFW,DFW,KDFW,DFW,,,
2,KADS,medium_airport,Addison Airport,32.9686,-96.8364,644,NA,US,US-TX,Dallas,yes,KADS,ADS,KADS,ADS,,,
6,KXXX,large_airport,Closed Field,32.85,-96.85,500,NA,US,US-TX,Dallas,no,KXXX,XXX,,,,,
3,KDEN,large_airport,Denver International Airport,39.8617,-104.6731,5431,NA,US,US-CO,Denver,yes,KDEN,DEN,KDEN,DEN,,,
4,CYYZ,large_airport,Toronto Pearson,43.6772,-79.6306,569,NA,CA,CA-ON,Toronto,yes,CYYZ,YYZ,CYYZ,,,,
5,XX01,small_airport,Little Field,32.8,-96.8,500,NA,US,US-TX,Dallas,yes,,,,,,,
"""


def test_airports_filtering():
    got = list(venues.airports_from_csv(OURAIRPORTS))
    assert [a["id"] for a in got] == ["airport:KDFW"]  # medium / not one of the cities / Canada / small / no service
    assert got[0] | {} == {
        "id": "airport:KDFW", "name": "Dallas Fort Worth International Airport", "type": "airport",
        "city": "dallas", "lat": 32.896801, "lon": -97.038002, "source": "ourairports", "ref": "DFW",
    }


def test_osm_elements_to_venues():
    city = BY_SLUG["dallas"]
    els = [
        {"type": "way", "id": 1, "center": {"lat": 32.7473, "lon": -97.0945},
         "tags": {"leisure": "stadium", "name": "AT&T Stadium", "wikidata": "Q1"}},
        {"type": "relation", "id": 2, "center": {"lat": 32.7474, "lon": -97.0944},
         "tags": {"building": "stadium", "name": "AT&T Stadium", "wikidata": "Q1"}},  # same stadium again
        {"type": "node", "id": 3, "lat": 32.78, "lon": -96.80, "tags": {"tourism": "hotel", "name": "The Adolphus"}},
        {"type": "way", "id": 4, "tags": {"tourism": "hotel", "name": "No geometry"}},
        {"type": "way", "id": 5, "center": {"lat": 32.9, "lon": -97.04}, "tags": {"aeroway": "terminal"}},
        {"type": "node", "id": 6, "lat": 33.10, "lon": -96.42,  # bbox corner, ~49 km out
         "tags": {"tourism": "hotel", "name": "Outside the circle"}},
    ]
    got = list(venues.osm_elements_to_venues(els, city))
    assert [(v["id"], v["type"]) for v in got] == [("osm:way/1", "stadium"), ("osm:node/3", "hotel")]
    assert got[0]["ref"] == "Q1" and got[1]["ref"] == ""
    assert venues.terminals_from_elements(els) == [(32.9, -97.04)]


def test_overpass_queries_mention_every_feature():
    qs = venues.overpass_queries(BY_SLUG["houston"])
    assert set(qs) == {"stadiums+terminals", "hotels"}
    joined = "\n".join(qs.values())
    for needle in ('"leisure"="stadium"', '"building"="stadium"', '"tourism"="hotel"', '"aeroway"="terminal"'):
        assert joined.count(needle) == 1
    s, w, n, e = BY_SLUG["houston"].bbox()
    for q in qs.values():
        assert f"[bbox:{s:.5f},{w:.5f},{n:.5f},{e:.5f}]" in q and "out center tags" in q


def test_parse_overpass_rejects_partial_results():
    assert venues.parse_overpass(b'{"elements": [{"id": 1}]}') == [{"id": 1}]
    with pytest.raises(ValueError, match="remark"):
        venues.parse_overpass(b'{"remark": "runtime error: Query timed out in \\"query\\"", "elements": []}')
    with pytest.raises(ValueError, match="not JSON: 429 Too Many Requests"):
        venues.parse_overpass(b"<html>429 Too Many Requests</html>")
    page = b'<html><body><p><strong style="color:#FF0000">Error</strong>: runtime error: Query timed out</p></body></html>'
    with pytest.raises(ValueError, match="Error : runtime error: Query timed out"):
        venues.parse_overpass(page)


def test_city_osm_round_trip_and_build(tmp_path):
    result = {"city": "dallas",
              "venues": [{"id": "osm:node/3", "name": "H", "type": "hotel", "city": "dallas",
                          "lat": 32.78, "lon": -96.8, "source": "openstreetmap", "ref": ""}],
              "terminals": [(32.8990, -97.0400)]}
    path = str(tmp_path / "dallas.json")
    venues.write_city_osm(result, path)
    back = venues.read_city_osm(path)
    assert back == result
    airports = [{"id": "airport:KDFW", "name": "DFW", "type": "airport", "city": "dallas",
                 "lat": 32.896801, "lon": -97.038002, "source": "ourairports", "ref": "DFW"}]
    allv, moved = venues.build(airports, [back])
    assert moved == 1 and [v["id"] for v in allv] == ["airport:KDFW", "osm:node/3"]
    assert (allv[0]["lat"], allv[0]["lon"]) == (32.899, -97.04)


def test_snap_airports_to_terminals():
    a = [{"id": "airport:A", "lat": "32.0", "lon": "-97.0", "source": "ourairports"},
         {"id": "airport:B", "lat": "32.1", "lon": "-97.0", "source": "ourairports"},
         {"id": "airport:C", "lat": "33.0", "lon": "-97.0", "source": "ourairports"}]
    terminals = [(32.004, -97.0), (32.006, -97.002),  # A's
                 (32.095, -97.0),                     # B's (closer to B than to A)
                 (32.5, -97.0)]                       # 40+ km from every airport: ignored
    out = {x["id"]: x for x in venues.snap_airports_to_terminals(a, terminals)}
    assert (out["airport:A"]["lat"], out["airport:A"]["lon"]) == (32.005, -97.001)
    assert out["airport:A"]["source"] == "ourairports+osm-terminals(2)"
    assert out["airport:B"]["lat"] == 32.095
    assert out["airport:C"] == a[2]  # no terminal: unchanged


def test_write_csv_dedupes_and_sorts(tmp_path):
    rows = [
        {"id": "osm:node/2", "name": "B", "type": "hotel", "city": "dallas", "lat": 1, "lon": 2, "source": "s", "ref": ""},
        {"id": "osm:node/1", "name": "A", "type": "hotel", "city": "dallas", "lat": 1, "lon": 2, "source": "s", "ref": ""},
        {"id": "osm:node/2", "name": "B", "type": "hotel", "city": "houston", "lat": 1, "lon": 2, "source": "s", "ref": ""},
    ]
    path = str(tmp_path / "v.csv")
    assert venues.write_csv(rows, path) == 2
    assert [r["id"] for r in venues.read_csv(path)] == ["osm:node/1", "osm:node/2"]


def test_overpass_retries_then_succeeds(monkeypatch):
    calls = []

    def fake_get(url, data=None, timeout=300):
        calls.append(url)
        if len(calls) < len(venues.OVERPASS_URLS):
            raise OSError("502 Bad Gateway")
        return b'{"elements": [{"type": "node", "id": 1}]}'

    monkeypatch.setattr(venues, "_get", fake_get)
    monkeypatch.setattr(venues.time, "sleep", lambda s: None)
    assert venues.overpass("[out:json];") == [{"type": "node", "id": 1}]
    assert calls == list(venues.OVERPASS_URLS)  # rotated through every server


def test_overpass_gives_up(monkeypatch):
    monkeypatch.setattr(venues, "_get", lambda *a, **k: (_ for _ in ()).throw(OSError("down")))
    monkeypatch.setattr(venues.time, "sleep", lambda s: None)
    with pytest.raises(RuntimeError, match="after 2 attempts"):
        venues.overpass("[out:json];", attempts=2)


def test_miles_constant():
    assert METERS_PER_MILE == 1609.344


@pytest.mark.parametrize("lat,lon,mexico", [
    (32.5197, -117.0089, True),    # Estadio Caliente, Tijuana
    (32.5330, -117.1230, True),    # Plaza Monumental (Playas de Tijuana)
    (32.5420, -117.0300, False),   # San Ysidro, just north of the border
    (32.7157, -117.1611, False),   # downtown San Diego
    (32.4000, -117.2500, True),    # offshore, south of the border
    (32.6500, -115.4500, True),    # Mexicali
    (32.6790, -115.4989, False),   # Calexico
    (40.7580, -73.9855, False),    # New York
])
def test_in_mexico(lat, lon, mexico):
    assert in_mexico(lat, lon) is mexico


def test_build_drops_venues_in_mexico():
    tj = {"id": "osm:way/9", "name": "Estadio Caliente", "type": "stadium", "city": "san-diego",
          "lat": "32.5197", "lon": "-117.0089", "source": "openstreetmap", "ref": "Q1"}
    sd = {**tj, "id": "osm:way/10", "name": "Petco Park", "lat": "32.7073", "lon": "-117.1566"}
    allv, _ = venues.build([], [{"city": "san-diego", "venues": [tj, sd], "terminals": []}])
    assert [v["name"] for v in allv] == ["Petco Park"]


def test_parse_overpass_answer_timestamp():
    body = b'{"osm3s": {"timestamp_osm_base": "2026-12-16T06:00:00Z"}, "elements": []}'
    assert venues.parse_overpass_answer(body) == ([], "2026-12-16T06:00:00Z")
    assert venues.parse_overpass_answer(b'{"elements": []}') == ([], "")


@pytest.mark.parametrize("fresh,current,replace", [
    ("2026-12-16T06:00:00Z", None, True),                    # no file yet
    ("2026-12-16T06:00:00Z", "", True),                      # old file has no timestamp
    ("2026-12-16T06:00:00Z", "2026-12-16T06:00:00Z", True),  # same data
    ("2026-12-16T07:00:00Z", "2026-12-16T06:00:00Z", True),  # newer
    ("2026-12-10T06:00:00Z", "2026-12-16T06:00:00Z", False), # lagging mirror
    ("", "2026-12-16T06:00:00Z", False),                     # unknown age
])
def test_is_newer_or_same(fresh, current, replace):
    cur = None if current is None else {"osm_base": current}
    assert venues.is_newer_or_same({"osm_base": fresh}, cur) is replace


def test_merge_city_files(tmp_path):
    fresh, into = tmp_path / "fresh", tmp_path / "osm"
    fresh.mkdir(); into.mkdir()
    def city(slug, stamp, n):
        return {"city": slug, "osm_base": stamp, "terminals": [],
                "venues": [{"id": f"osm:node/{i}"} for i in range(n)]}
    venues.write_city_osm(city("dallas", "2026-12-10T00:00:00Z", 1), str(fresh / "dallas.json"))
    venues.write_city_osm(city("dallas", "2026-12-16T00:00:00Z", 2), str(into / "dallas.json"))
    venues.write_city_osm(city("houston", "2026-12-16T00:00:00Z", 3), str(fresh / "houston.json"))
    got = dict(venues.merge_city_files(str(fresh), str(into)))
    assert got["dallas"].startswith("kept") and got["houston"].startswith("updated")
    assert len(venues.read_city_osm(str(into / "dallas.json"))["venues"]) == 2
    assert len(venues.read_city_osm(str(into / "houston.json"))["venues"]) == 3
