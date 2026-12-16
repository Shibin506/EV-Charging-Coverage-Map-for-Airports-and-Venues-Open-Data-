"""Command line for the data pipeline.

    python -m etl stations-fetch      AFDC API -> data/stations.csv.gz
    python -m etl venues-fetch        OurAirports + OpenStreetMap -> data/venues.csv
    python -m etl osm-fetch CITY      OpenStreetMap for one city -> data/osm/CITY.json
    python -m etl osm-merge DIR       DIR/*.json -> data/osm, unless older than what is there
    python -m etl venues-build        OurAirports + data/osm/*.json -> data/venues.csv
    python -m etl load                both files -> PostGIS, then compute coverage
"""

from __future__ import annotations

import argparse
import glob
import os
import time

from etl import afdc, venues
from evmap.cities import BY_SLUG, CITIES


def main() -> None:
    p = argparse.ArgumentParser(prog="python -m etl", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)

    sf = sub.add_parser("stations-fetch", help="download public EV stations from the AFDC API")
    sf.add_argument("--out", default="data/stations.csv.gz")
    sf.add_argument("--api-key", default=None, help="NLR developer key (default: $AFDC_API_KEY or DEMO_KEY)")

    vf = sub.add_parser("venues-fetch", help="download airports, stadiums and hotels")
    vf.add_argument("--out", default="data/venues.csv")

    of = sub.add_parser("osm-fetch", help="download stadiums, hotels and terminals for one city")
    of.add_argument("city", help="city slug, e.g. chicago")
    of.add_argument("--out-dir", default="data/osm")

    om = sub.add_parser("osm-merge", help="merge freshly fetched city files, never replacing newer data")
    om.add_argument("fresh_dir")
    om.add_argument("--into", default="data/osm")

    vb = sub.add_parser("venues-build", help="combine airports with per-city OpenStreetMap files")
    vb.add_argument("--osm-dir", default="data/osm")
    vb.add_argument("--out", default="data/venues.csv")

    ld = sub.add_parser("load", help="load stations and venues into PostGIS")
    ld.add_argument("--stations", default="data/stations.csv.gz")
    ld.add_argument("--venues", default="data/venues.csv")
    ld.add_argument("--database-url", default=None)

    args = p.parse_args()
    t0 = time.time()
    if args.cmd == "stations-fetch":
        payload = afdc.fetch(args.api_key)
        n = afdc.write_snapshot(afdc.rows(payload), args.out)
        print(f"{n} stations (AFDC reported {payload.get('total_results')}) -> {args.out}")
    elif args.cmd == "venues-fetch":
        airports = venues.fetch_airports()
        print(f"  {len(airports)} airports")
        results = [venues.fetch_city_osm(c) for c in CITIES]
        all_venues, moved = venues.build(airports, results)
        print(f"  {moved} of {len(airports)} airports moved to their terminals")
        n = venues.write_csv(all_venues, args.out)
        print(f"{n} venues -> {args.out}")
    elif args.cmd == "osm-fetch":
        if args.city not in BY_SLUG:
            p.error(f"unknown city {args.city!r}; one of: {', '.join(BY_SLUG)}")
        os.makedirs(args.out_dir, exist_ok=True)
        result = venues.fetch_city_osm(BY_SLUG[args.city])
        path = os.path.join(args.out_dir, f"{args.city}.json")
        venues.write_city_osm(result, path)
        print(f"{len(result['venues'])} stadiums and hotels, {len(result['terminals'])} terminals -> {path}")
    elif args.cmd == "osm-merge":
        for city, decision in venues.merge_city_files(args.fresh_dir, args.into):
            print(f"  {city}: {decision}")
    elif args.cmd == "venues-build":
        paths = sorted(glob.glob(os.path.join(args.osm_dir, "*.json")))
        results = [venues.read_city_osm(path) for path in paths]
        missing = sorted(set(BY_SLUG) - {r["city"] for r in results})
        if missing:
            p.error(f"no OpenStreetMap file for: {', '.join(missing)}")
        airports = venues.fetch_airports()
        all_venues, moved = venues.build(airports, results)
        print(f"  {len(airports)} airports, {moved} moved to their terminals")
        n = venues.write_csv(all_venues, args.out)
        print(f"{n} venues -> {args.out}")
    elif args.cmd == "load":
        from etl import load

        with load.connect(args.database_url) as conn:
            load.create_schema(conn)
            load.load_cities(conn)
            ns = load.load_stations(conn, afdc.read_snapshot(args.stations))
            nv = load.load_venues(conn, venues.read_csv(args.venues))
            load.refresh_coverage(conn)
        print(f"loaded {ns} stations and {nv} venues; coverage computed")
    print(f"done in {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
