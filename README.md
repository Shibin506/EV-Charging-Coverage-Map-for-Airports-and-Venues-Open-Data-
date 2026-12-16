# EV Charging Coverage Map for Airports and Venues (Open Data)

**Where do travelers and event crowds land far from a fast charger?** This project loads every public EV charging station in the U.S. from the Department of Energy's open data into PostgreSQL + PostGIS. It then measures how well the airports, stadiums and hotels of the 10 largest U.S. cities are served. A Flask API and a plain-JavaScript Leaflet map rank the venues by **distance to the nearest public DC fast charger**. You can filter them by city, venue type and coverage tier, and export the ranking to CSV for planning notes.

![Map of Dallas venues colored by coverage, with the ranked gap list](docs/screenshot-dallas.jpg)

## Results

These results come from the 2026-12-16 snapshot: 84,929 public stations, with 1,988 fast-charging stations inside the ten city circles. The cities hold 4,961 venues: 17 airports, 155 stadiums and 4,789 hotels.

| | Venues | Gap (> 3 mi) | Thin (1–3 mi) | Covered (≤ 1 mi) | Median distance to nearest fast charger |
|---|---:|---:|---:|---:|---:|
| Airports | 17 | 1 | 8 | 8 (47%) | 1.20 mi |
| Stadiums | 155 | 7 | 73 | 75 (48%) | 1.06 mi |
| Hotels | 4,789 | 125 | 1,345 | 3,319 (69%) | 0.64 mi |
| **All** | **4,961** | **133** | **1,426** | **3,402 (69%)** | **0.65 mi** |

- **Phoenix Sky Harbor is the one airport in a coverage gap.** Its nearest public DC fast charger is 3.6 mi from the terminals. Eight more major hubs are "thin", with no fast charger within a mile of the terminals: PHL (2.7 mi), IAH (2.6), LAX (2.1), DFW (2.0), ORD (1.7), SAT (1.5), LGB (1.2) and JFK (1.2). EWR (0.2 mi) and LGA (0.4 mi) are the best served.
- **Stadiums are about as underserved as airports.** Fewer than half have a fast charger within a mile. Phoenix Raceway (5.7 mi), Hohokam Stadium (4.1 mi) and Villanova Stadium (4.0 mi) top the gap list.
- **Coverage tracks the city.** San Jose (84% of venues covered), Los Angeles (82%) and New York (80%) lead. Phoenix (48%), Dallas and San Antonio (55% each) trail, and Houston has the most gaps (47 venues).

| City | Venues | Gaps | Thin | Covered | Median |
|---|---:|---:|---:|---:|---:|
| Phoenix | 447 | 27 | 205 | 48% | 1.04 mi |
| Dallas | 621 | 22 | 260 | 55% | 0.94 mi |
| San Antonio | 303 | 6 | 130 | 55% | 0.86 mi |
| Philadelphia | 319 | 10 | 123 | 58% | 0.74 mi |
| Houston | 544 | 47 | 168 | 60% | 0.76 mi |
| San Diego | 311 | 1 | 80 | 74% | 0.54 mi |
| Chicago | 454 | 6 | 109 | 75% | 0.53 mi |
| New York | 966 | 12 | 180 | 80% | 0.56 mi |
| Los Angeles | 700 | 0 | 126 | 82% | 0.51 mi |
| San Jose | 296 | 2 | 45 | 84% | 0.45 mi |

![Phoenix Sky Harbor selected: its five nearest fast chargers are 3.6 to 4.8 miles away, outside the 1- and 3-mile rings](docs/screenshot-phoenix-airport.jpg)

## What it does

| | |
|---|---|
| **Stations** | 84,929 open, public EV charging stations (16,242 with DC fast charging, 82,111 fast ports) from the DOE [Alternative Fuels Data Center](https://afdc.energy.gov/stations) API, snapshot of 2026-12-16 |
| **Venues** | Commercial airports ([OurAirports](https://ourairports.com/data/)), stadiums and hotels ([OpenStreetMap](https://www.openstreetmap.org/)) within 40 km of downtown in New York, Los Angeles, Chicago, Houston, Phoenix, Philadelphia, San Antonio, San Diego, Dallas and San Jose |
| **Coverage** | For every venue: the nearest DC fast charger and its distance, fast stations and ports within 1 mile, and Level 2 ports within ¼ mile (walking distance) |
| **Tiers** | **covered** ≤ 1 mi · **thin** 1–3 mi · **gap** > 3 mi to the nearest fast charger |
| **Map** | Venues colored by tier, fast chargers drawn when zoomed in, and for a selected venue its five nearest fast chargers, a line to the closest, and 1- and 3-mile rings |
| **Export** | `Export CSV` writes the current ranking and filters, with a blank `notes` column for planners |

## Architecture

```mermaid
flowchart LR
    subgraph sources[Open data]
        AFDC[DOE AFDC API<br/>EV stations]
        OA[OurAirports<br/>airports.csv]
        OSM[OpenStreetMap<br/>Overpass API]
    end
    subgraph etl[etl/ — Python, standard library]
        SF[stations-fetch] --> SS[(data/stations.csv.gz)]
        OF[osm-fetch per city<br/>GitHub Actions matrix] --> OJ[(data/osm/*.json)] --> VB[venues-build<br/>airports → terminals]
        VB --> VS[(data/venues.csv)]
        LD[load]
    end
    AFDC --> SF
    OA --> VB
    OSM --> OF
    SS --> LD
    VS --> LD
    subgraph pg[PostgreSQL 16 + PostGIS 3]
        ST[stations<br/>geography + GiST]
        VN[venues]
        VC[[venue_coverage<br/>materialized view]]
        ST --> VC
        VN --> VC
    end
    LD --> ST
    LD --> VN
    VC --> API[Flask API<br/>/api/coverage, .csv, /venues, /stations]
    ST --> API
    API --> UI[Leaflet map +<br/>ranked table<br/>plain JS]
```

The data pipeline writes snapshot files that are committed to the repository: `data/stations.csv.gz` (3.5 MB), `data/osm/<city>.json` (what OpenStreetMap returned for each city) and `data/venues.csv`. A fresh clone can therefore build the database without network access or API keys. `python -m etl load` takes about 2 seconds.

### How coverage is computed

Everything is precomputed once, in SQL, into the `venue_coverage` materialized view ([`db/schema.sql`](db/schema.sql)):

```sql
LEFT JOIN LATERAL (
    -- K-nearest-neighbour search on a partial GiST index (dc_fast > 0)
    SELECT s.id, s.name, s.network, s.dc_fast, s.geog,
           ST_Distance(s.geog, v.geog) AS dist_m
    FROM stations s
    WHERE s.dc_fast > 0
    ORDER BY s.geog <-> v.geog
    LIMIT 1
) nf ON true
```

- **Geodesic distances.** Stations and venues are stored as `geography(Point, 4326)`, so `ST_Distance` and `ST_DWithin` measure meters on the WGS 84 spheroid. Nothing is computed in projected degrees.
- **Fast nearest-neighbour search.** The `<->` operator walks a **partial GiST index** that holds only the 16 k fast-charging stations. Each venue's nearest fast charger is one index probe, not a scan of 85 k rows. A test checks the KNN answer against a brute-force haversine scan.
- **Radius counts.** Fast ports within 1 mile and Level 2 ports within ¼ mile use `ST_DWithin`, which also uses the index.
- **Precomputed.** The view is refreshed after each load, so API requests are plain indexed lookups and sorts.

### Venue data

- **Airports.** These are OurAirports' `large_airport` entries with scheduled service, i.e. the commercial hubs. OurAirports places an airport at its airfield reference point, often a mile or more from the curb. So each airport is moved to the **centroid of its OpenStreetMap passenger terminals** (`aeroway=terminal` within 5 km). Without this, LAX measures 1.9 mi from the middle of its runways instead of from the terminals.
- **Stadiums.** These are `leisure=stadium` / `building=stadium` features that have a Wikidata link. That works as a simple notability filter: it keeps pro and college venues and drops most high-school fields. A stadium mapped twice (site and building) is kept once.
- **Hotels.** Every named `tourism=hotel`.

The public Overpass servers are busy and often answer 502/504. The [refresh workflow](.github/workflows/refresh-data.yml) is started by hand from the Actions tab, and handles this in five ways:

- It fetches each city in its own matrix job.
- It queries hotels separately from stadiums and terminals, using a bounding box rather than the slower `around:` filter.
- It rotates over four public Overpass instances with backoff, and treats Overpass's "runtime error" remarks as failures rather than partial answers.
- It commits each city's result to `data/osm/<city>.json`, so a city that fails keeps its last good file. A manual run can fetch only the missing cities.
- It records the age of the OpenStreetMap data behind each answer (`osm3s.timestamp_osm_base`), and `osm-merge` never replaces a city's file with older data. Mirrors can lag by days: one refresh got a Dallas answer that was missing 14 recently added hotels.
- A final job joins the cities with OurAirports and commits `data/venues.csv`.

## API

| Endpoint | Description |
|---|---|
| `GET /api/coverage` | Ranked venues. Filters: `city`, `type`, `tier` (comma lists), `q` (name). `sort` = `distance_desc` (biggest gaps first, default), `distance_asc`, `ports_asc`, `name`. `limit` ≤ 1000, `offset`. Returns tier counts and the median distance too. |
| `GET /api/coverage.csv` | The same ranking as CSV (same filters), with a blank `notes` column. Text cells are guarded against spreadsheet formula injection. |
| `GET /api/coverage/points` | Every filtered venue as compact rows, for drawing the map. |
| `GET /api/venues/<id>` | One venue and its five nearest DC fast chargers (network, ports, connectors, hours, last confirmed). |
| `GET /api/stations?bbox=w,s,e,n&kind=fast\|all` | Stations in a bounding box as GeoJSON, most fast ports first, capped at 3000 (`truncated` says if more exist). |
| `GET /api/cities` | The ten cities with venue, tier and fast-station counts. |
| `GET /api/health` | Row counts. |

```bash
curl "localhost:8000/api/coverage?city=phoenix,dallas&type=hotel&tier=gap&limit=5"
curl -OJ "localhost:8000/api/coverage.csv?type=stadium"
```

Unknown cities, types, tiers or sorts, and out-of-range limits or bounding boxes, return `400` with a JSON message.

## Run it

### Docker (recommended)

```bash
docker compose up --build
```

Then open <http://localhost:8000>. Compose starts three services:

- `postgis/postgis:16-3.4`
- a one-shot **loader** that loads the committed snapshots and computes coverage
- the **web** app under gunicorn, which starts once the loader has finished

### Without Docker

You need PostgreSQL with PostGIS 3:

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
createdb evmap
DATABASE_URL=postgresql:///evmap python -m etl load
DATABASE_URL=postgresql:///evmap flask --app evmap.wsgi run
```

### Refreshing the data

```bash
python -m etl stations-fetch            # AFDC API -> data/stations.csv.gz (uses $AFDC_API_KEY or DEMO_KEY)
python -m etl osm-fetch chicago         # OpenStreetMap for one city -> data/osm/chicago.json
python -m etl osm-merge fresh/          # fresh/*.json -> data/osm, never replacing newer data
python -m etl venues-build              # OurAirports + data/osm/*.json -> data/venues.csv
python -m etl venues-fetch              # or: all venues in one go
```

A free key for the AFDC API is available at <https://developer.nlr.gov/signup/>. The NREL developer network moved from `developer.nrel.gov` to `developer.nlr.gov`. One `limit=all` request returns every station, so `DEMO_KEY` is enough for an occasional refresh.

## Tests

```bash
createdb evmap_test
TEST_DATABASE_URL=postgresql:///evmap_test python -m pytest -v
```

There are 78 tests:

- **ETL parsers.** These cover AFDC records with missing or invalid coordinates, OurAirports filtering, OSM stadium de-duplication, terminal snapping, the U.S.–Mexico border filter, Overpass retry and error handling, the stale-mirror guard, and snapshot round-trips.
- **API against a PostGIS fixture.** The fixture places venues at known distances from fast chargers (0.5, 2 and 5 miles), so tiers, counts, ranking, filters, paging, CSV output, the five-nearest list and bounding-box queries can be checked exactly. The nearest-charger search is also checked against a brute-force haversine scan.

[CI](.github/workflows/ci.yml) runs the suite against a `postgis/postgis` service container. It also loads the full snapshot and checks that every venue has a nearest charger, smoke-tests the app under gunicorn, and builds and runs the `docker compose` stack.

## Project layout

```
etl/            afdc.py (stations), venues.py (airports, OSM), load.py (PostGIS), __main__.py (CLI)
db/schema.sql   tables, GiST indexes, venue_coverage materialized view
evmap/          Flask app: api.py, db.py (psycopg pool), cities.py, geo.py, static/ (HTML, CSS, JS, Leaflet)
data/           stations.csv.gz, osm/<city>.json and venues.csv snapshots
tests/          pytest: ETL unit tests, API tests on a PostGIS fixture
```

## Limitations

- **Straight-line distance.** Distances are straight-line from one point per venue. Driving distance can be longer, especially across rivers and freeways.
- **No live availability.** AFDC lists stations, not whether chargers are working or free at a given moment.
- **"Public" means listed as public.** Some hotel chargers are for guests only in practice.
- **OpenStreetMap completeness varies.** Hotels are the noisiest category: some are missing, and some are mapped as both a building and a point.
- **City boundaries are circles.** Each city is a 40 km circle around downtown, not its legal boundary or metro area.
- **U.S. only.** AFDC lists U.S. stations only, so venues across the border are dropped. San Diego's circle reaches into Tijuana.

## Data licenses

- **Station data:** the U.S. Department of Energy AFDC (public domain).
- **Airports:** [OurAirports](https://ourairports.com/data/) (public domain).
- **Stadiums, hotels and terminals:** © OpenStreetMap contributors, available under the [Open Database License](https://www.openstreetmap.org/copyright).
- **Map tiles:** © OpenStreetMap contributors.
- **Leaflet:** BSD-2-Clause (vendored in `evmap/static/vendor/leaflet`).
