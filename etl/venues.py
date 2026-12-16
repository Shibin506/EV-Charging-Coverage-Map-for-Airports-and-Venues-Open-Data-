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
import time
import urllib.parse
import urllib.request
from typing import Iterable, Iterator

from evmap.cities import CITIES, City
from evmap.geo import haversine_m, nearest_city

OURAIRPORTS_URL = "https://raw.githubusercontent.com/davidmegginson/ourairports-data/main/airports.csv"
# The main public Overpass server, then two public mirrors. The servers are
# busy and often answer 429/502/504, so requests rotate and back off.
OVERPASS_URLS = (
    "https://overpass-api.de/api/interpreter",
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

def overpass_query(city: City) -> str:
    around = f"around:{int(city.radius_km * 1000)},{city.lat},{city.lon}"
    return f"""[out:json][timeout:180];
(
  nwr["leisure"="stadium"]["name"]["wikidata"]({around});
  nwr["building"="stadium"]["name"]["wikidata"]({around});
  nwr["tourism"="hotel"]["name"]({around});
  nwr["aeroway"="terminal"]({around});
);
out center tags;"""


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


def overpass(query: str, attempts: int = 6, backoff_s: float = 20.0) -> list[dict]:
    """Run an Overpass query, rotating servers and backing off on failure."""
    body = urllib.parse.urlencode({"data": query}).encode()
    last: Exception | None = None
    for i in range(attempts):
        url = OVERPASS_URLS[i % len(OVERPASS_URLS)]
        try:
            return json.loads(_get(url, data=body))["elements"]
        except (OSError, ValueError, KeyError) as e:  # URLError/HTTPError are OSErrors
            last = e
            wait = backoff_s * (i + 1)
            print(f"    {url} failed ({e}); retrying in {wait:.0f}s", flush=True)
            time.sleep(wait)
    raise RuntimeError(f"Overpass failed after {attempts} attempts") from last


def fetch_osm(cities: list[City] = CITIES, pause_s: float = 5.0) -> tuple[list[dict], list[tuple[float, float]]]:
    """Stadiums and hotels, and airport terminal locations, for every city."""
    venues: list[dict] = []
    terminals: list[tuple[float, float]] = []
    for i, city in enumerate(cities):
        if i:
            time.sleep(pause_s)  # be polite to the public Overpass server
        elements = overpass(overpass_query(city))
        found = list(osm_elements_to_venues(elements, city))
        terms = terminals_from_elements(elements)
        print(f"  {city.name}: {len(found)} stadiums and hotels, {len(terms)} terminals", flush=True)
        venues.extend(found)
        terminals.extend(terms)
    return venues, terminals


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
