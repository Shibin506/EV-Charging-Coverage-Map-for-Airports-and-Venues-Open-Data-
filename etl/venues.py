"""Venues around which coverage is measured: airports, stadiums and hotels.

* Airports: OurAirports (public domain), airports it classes as "large"
  that have scheduled passenger service: the commercial hubs (JFK, LAX,
  O'Hare, DFW, ...), not the general-aviation fields around them.
  https://ourairports.com/data/
  OurAirports places an airport at its airfield reference point, which can
  be a mile or more from where travelers park. Each airport is moved to the
  centroid of its OpenStreetMap passenger terminals (`aeroway=terminal`)
  when it has any, and keeps the reference point otherwise.
* Stadiums and hotels: OpenStreetMap via the Overpass API (ODbL).
  Stadiums are `leisure=stadium` or `building=stadium` features that have a
  Wikidata link (a simple notability filter: it keeps pro and college venues
  and drops most high-school fields); hotels are every named `tourism=hotel`.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import time
import urllib.parse
import urllib.request
from typing import Iterable, Iterator

from evmap.cities import CITIES, City
from evmap.geo import haversine_m, in_mexico, nearest_city

OURAIRPORTS_URL = "https://raw.githubusercontent.com/davidmegginson/ourairports-data/main/airports.csv"
# The main public Overpass server, then other public instances. They are
# busy and often answer 429/502/504, so requests rotate and back off.
OVERPASS_URLS = (
    "https://overpass-api.de/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
)
USER_AGENT = "ev-coverage-map/0.1 (open-data portfolio project)"

COLUMNS = ["id", "name", "type", "city", "lat", "lon", "source", "ref"]


def _get(url: str, data: bytes | None = None, timeout: int = 300) -> bytes:
    req = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


# --- airports ---------------------------------------------------------------

def airports_from_csv(text: str, cities: list[City] = CITIES) -> Iterator[dict]:
    """Large U.S. airports with scheduled service inside a city's circle."""
    for a in csv.DictReader(io.StringIO(text)):
        if a["iso_country"] != "US" or a["type"] != "large_airport":
            continue
        if a["scheduled_service"] != "yes":
            continue
        lat, lon = float(a["latitude_deg"]), float(a["longitude_deg"])
        city = nearest_city(lat, lon, cities)
        if city is None:
            continue
        code = a["iata_code"] or a["ident"]
        yield {
            "id": f"airport:{a['ident']}",
            "name": a["name"],
            "type": "airport",
            "city": city.slug,
            "lat": round(lat, 6),
            "lon": round(lon, 6),
            "source": "ourairports",
            "ref": code,
        }


def fetch_airports(cities: list[City] = CITIES) -> list[dict]:
    return list(airports_from_csv(_get(OURAIRPORTS_URL).decode("utf-8"), cities))


# --- stadiums and hotels (OpenStreetMap) -------------------------------------

def overpass_queries(city: City) -> dict[str, str]:
    """Two queries per city, hotels on their own: smaller queries time out less.

    The queries use the bounding box of the city's circle, which Overpass
    answers much faster than an `around:` filter; osm_elements_to_venues
    then keeps what lies inside the circle.
    """
    south, west, north, east = city.bbox()
    head = f"[out:json][timeout:240][bbox:{south:.5f},{west:.5f},{north:.5f},{east:.5f}];"
    return {
        "stadiums+terminals": f"""{head}
(
  nwr["leisure"="stadium"]["name"]["wikidata"];
  nwr["building"="stadium"]["name"]["wikidata"];
  nwr["aeroway"="terminal"];
);
out center tags;""",
        "hotels": f"""{head}
nwr["tourism"="hotel"]["name"];
out center tags;""",
    }


def osm_elements_to_venues(elements: Iterable[dict], city: City) -> Iterator[dict]:
    """Overpass elements (nodes, or ways/relations with a center) to venue rows."""
    seen_wikidata: set[str] = set()
    for el in elements:
        tags = el.get("tags", {})
        if "lat" in el:
            lat, lon = el["lat"], el["lon"]
        elif "center" in el:
            lat, lon = el["center"]["lat"], el["center"]["lon"]
        else:
            continue
        if haversine_m(lat, lon, city.lat, city.lon) > city.radius_km * 1000:
            continue  # in the bounding box's corners, outside the circle
        if tags.get("tourism") == "hotel":
            kind = "hotel"
        elif tags.get("leisure") == "stadium" or tags.get("building") == "stadium":
            kind = "stadium"
        else:
            continue
        wikidata = tags.get("wikidata", "")
        if kind == "stadium":
            # A stadium is often mapped twice (outline and site): keep one.
            if wikidata in seen_wikidata:
                continue
            seen_wikidata.add(wikidata)
        yield {
            "id": f"osm:{el['type']}/{el['id']}",
            "name": tags["name"],
            "type": kind,
            "city": city.slug,
            "lat": round(lat, 6),
            "lon": round(lon, 6),
            "source": "openstreetmap",
            "ref": wikidata,
        }


def terminals_from_elements(elements: Iterable[dict]) -> list[tuple[float, float]]:
    """(lat, lon) of every `aeroway=terminal` element."""
    out = []
    for el in elements:
        if el.get("tags", {}).get("aeroway") != "terminal":
            continue
        point = (el["lat"], el["lon"]) if "lat" in el else (
            (el["center"]["lat"], el["center"]["lon"]) if "center" in el else None)
        if point:
            out.append(point)
    return out


def snap_airports_to_terminals(
    airports: list[dict], terminals: list[tuple[float, float]], max_m: float = 5000.0
) -> list[dict]:
    """Move each airport to the centroid of the terminals nearest to it.

    A terminal belongs to the closest airport within `max_m` of the airport's
    reference point. Airports with no terminal keep the reference point.
    """
    owned: dict[str, list[tuple[float, float]]] = {a["id"]: [] for a in airports}
    for lat, lon in terminals:
        best = min(
            ((haversine_m(lat, lon, float(a["lat"]), float(a["lon"])), a["id"]) for a in airports),
            default=None,
        )
        if best and best[0] <= max_m:
            owned[best[1]].append((lat, lon))
    out = []
    for a in airports:
        pts = owned[a["id"]]
        if pts:
            a = {**a,
                 "lat": round(sum(p[0] for p in pts) / len(pts), 6),
                 "lon": round(sum(p[1] for p in pts) / len(pts), 6),
                 "source": f"ourairports+osm-terminals({len(pts)})"}
        out.append(a)
    return out


def parse_overpass(body: bytes) -> list[dict]:
    """Elements of an Overpass JSON answer."""
    return parse_overpass_answer(body)[0]


def parse_overpass_answer(body: bytes) -> tuple[list[dict], str]:
    """Elements of an Overpass JSON answer and the age of its data.

    The second value is `osm3s.timestamp_osm_base`, the time of the
    OpenStreetMap data the server answered from (ISO 8601, UTC). Mirrors can
    lag the main server by days.

    Overpass reports a query that ran out of time or memory with HTTP 200
    and a `remark` next to whatever partial result it had: that is an error.
    """
    try:
        doc = json.loads(body)
    except ValueError:
        # Overpass explains errors in an HTML page; keep the explanation.
        text = re.sub(r"<[^>]+>", " ", body.decode("utf-8", "replace"))
        found = re.search(r"(Error\s*:.*?)(?:\n|$)", text)
        raise ValueError(f"not JSON: {(found.group(1) if found else text)[:200].strip()}") from None
    remark = doc.get("remark", "")
    if "error" in remark.lower():
        raise ValueError(f"Overpass remark: {remark[:200]}")
    return doc["elements"], doc.get("osm3s", {}).get("timestamp_osm_base", "")


def overpass(query: str, attempts: int = 8, backoff_s: float = 15.0) -> list[dict]:
    """Run an Overpass query, rotating servers and backing off on failure."""
    return overpass_answer(query, attempts, backoff_s)[0]


def overpass_answer(query: str, attempts: int = 8, backoff_s: float = 15.0) -> tuple[list[dict], str]:
    """Like overpass(), also returning the answer's OSM data timestamp."""
    body = urllib.parse.urlencode({"data": query}).encode()
    last: Exception | None = None
    for i in range(attempts):
        url = OVERPASS_URLS[i % len(OVERPASS_URLS)]
        try:
            return parse_overpass_answer(_get(url, data=body))
        except (OSError, ValueError, KeyError) as e:  # URLError/HTTPError are OSErrors
            last = e
            if i + 1 == attempts:
                break
            wait = backoff_s * (i + 1)
            print(f"    {url} failed ({e}); retrying in {wait:.0f}s", flush=True)
            time.sleep(wait)
    raise RuntimeError(f"Overpass failed after {attempts} attempts") from last


def fetch_city_osm(city: City, pause_s: float = 5.0) -> dict:
    """Stadiums, hotels and airport terminals around one city.

    `osm_base` is the age of the oldest answer: the two queries may be
    answered by different servers.
    """
    elements: list[dict] = []
    stamps: list[str] = []
    for i, (part, query) in enumerate(overpass_queries(city).items()):
        if i:
            time.sleep(pause_s)  # be polite to the public Overpass servers
        got, stamp = overpass_answer(query)
        print(f"  {city.name} {part}: {len(got)} elements (OSM data of {stamp or 'unknown date'})", flush=True)
        elements.extend(got)
        stamps.append(stamp)
    return {
        "city": city.slug,
        "osm_base": min(stamps) if all(stamps) else "",
        "venues": list(osm_elements_to_venues(elements, city)),
        "terminals": terminals_from_elements(elements),
    }


def is_newer_or_same(fresh: dict, current: dict | None) -> bool:
    """Whether a freshly fetched city may replace the current one.

    A lagging mirror can answer with older OpenStreetMap data than the file
    already committed; that answer must not undo newer edits. Files without
    a timestamp (older format, or a server that sent none) always lose.
    """
    if current is None or not current.get("osm_base"):
        return True
    return bool(fresh.get("osm_base")) and fresh["osm_base"] >= current["osm_base"]


def merge_city_files(fresh_dir: str, into_dir: str) -> list[tuple[str, str]]:
    """Copy fresh city files over the committed ones unless they are older.

    Returns (city, decision) pairs.
    """
    decisions = []
    os.makedirs(into_dir, exist_ok=True)
    for name in sorted(os.listdir(fresh_dir)):
        if not name.endswith(".json"):
            continue
        fresh = read_city_osm(os.path.join(fresh_dir, name))
        target = os.path.join(into_dir, name)
        current = read_city_osm(target) if os.path.exists(target) else None
        if is_newer_or_same(fresh, current):
            write_city_osm(fresh, target)
            decisions.append((fresh["city"], f"updated (OSM data of {fresh.get('osm_base') or 'unknown date'})"))
        else:
            decisions.append((fresh["city"], f"kept: fresh data of {fresh.get('osm_base') or 'unknown date'} "
                                             f"is older than the committed {current['osm_base']}"))
    return decisions


def write_city_osm(result: dict, path: str) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=0)


def read_city_osm(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        result = json.load(f)
    result["terminals"] = [tuple(t) for t in result["terminals"]]
    return result


def build(airports: list[dict], city_results: Iterable[dict]) -> tuple[list[dict], int]:
    """All venues: airports moved to their terminals, then stadiums and hotels
    (dropping any that lie in Mexico).

    Returns the venues and how many airports were moved.
    """
    osm: list[dict] = []
    terminals: list[tuple[float, float]] = []
    for r in city_results:
        # San Diego's circle takes in Tijuana; AFDC has no stations there.
        osm.extend(v for v in r["venues"] if not in_mexico(float(v["lat"]), float(v["lon"])))
        terminals.extend(r["terminals"])
    snapped = snap_airports_to_terminals(airports, terminals)
    moved = sum(a["source"] != "ourairports" for a in snapped)
    return snapped + osm, moved


def dedupe(venues: Iterable[dict]) -> list[dict]:
    """Drop repeated ids (a venue near two cities' circles keeps its first city)."""
    seen: set[str] = set()
    out = []
    for v in venues:
        if v["id"] not in seen:
            seen.add(v["id"])
            out.append(v)
    return out


def write_csv(venues: Iterable[dict], path: str) -> int:
    rows = sorted(dedupe(venues), key=lambda v: (v["city"], v["type"], v["name"], v["id"]))
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(rows)
    return len(rows)


def read_csv(path: str) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))
