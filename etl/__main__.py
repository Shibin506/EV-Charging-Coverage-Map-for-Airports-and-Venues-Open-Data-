"""Command line for the data pipeline.

    python -m etl stations-fetch      AFDC API -> data/stations.csv.gz
    python -m etl venues-fetch        OurAirports + OpenStreetMap -> data/venues.csv
    python -m etl load                both files -> PostGIS, then compute coverage
"""

from __future__ import annotations

import argparse
import time

from etl import afdc, venues


def main() -> None:
    p = argparse.ArgumentParser(prog="python -m etl", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)

    sf = sub.add_parser("stations-fetch", help="download public EV stations from the AFDC API")
    sf.add_argument("--out", default="data/stations.csv.gz")
    sf.add_argument("--api-key", default=None, help="NLR developer key (default: $AFDC_API_KEY or DEMO_KEY)")

    vf = sub.add_parser("venues-fetch", help="download airports, stadiums and hotels")
    vf.add_argument("--out", default="data/venues.csv")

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
        osm, terminals = venues.fetch_osm()
        airports = venues.snap_airports_to_terminals(airports, terminals)
        snapped = sum(a["source"] != "ourairports" for a in airports)
        print(f"  {snapped} of {len(airports)} airports moved to their terminals")
        n = venues.write_csv(airports + osm, args.out)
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
