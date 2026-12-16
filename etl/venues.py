"""Venues around which coverage is measured: airports, stadiums and hotels.

* Airports: OurAirports (public domain), large and medium airports with
  scheduled passenger service. https://ourairports.com/data/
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
from evmap.geo import nearest_city

OURAIRPORTS_URL = "https://raw.githubusercontent.com/davidmegginson/ourairports-data/main/airports.csv"
OVERPASS_URL = "https://overpass-api.de/api/interpreter"
USER_AGENT = "ev-coverage-map/0.1 (open-data portfolio project)"

COLUMNS = ["id", "name", "type", "city", "lat", "lon", "source", "ref"]


def _get(url: str, data: bytes | None = None, timeout: int = 300) -> bytes:
    req = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


# --- airports ---------------------------------------------------------------

def airports_from_csv(text: str, cities: list[City] = CITIES) -> Iterator[dict]:
    """Large/medium U.S. airports with scheduled service inside a city's circle."""
    for a in csv.DictReader(io.StringIO(text)):
        if a["iso_country"] != "US" or a["type"] not in ("large_airport", "medium_airport"):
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


def fetch_osm_venues(cities: list[City] = CITIES, pause_s: float = 5.0) -> list[dict]:
    out: list[dict] = []
    for i, city in enumerate(cities):
        if i:
            time.sleep(pause_s)  # be polite to the public Overpass server
        body = urllib.parse.urlencode({"data": overpass_query(city)}).encode()
        elements = json.loads(_get(OVERPASS_URL, data=body))["elements"]
        venues = list(osm_elements_to_venues(elements, city))
        print(f"  {city.name}: {len(venues)} stadiums and hotels", flush=True)
        out.extend(venues)
    return out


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
