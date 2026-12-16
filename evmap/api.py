"""JSON and CSV API over the precomputed `venue_coverage` view."""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass

from flask import Blueprint, Response, abort, jsonify, request

from evmap import db
from evmap.cities import BY_SLUG, VENUE_TYPES
from evmap.geo import METERS_PER_MILE

bp = Blueprint("api", __name__, url_prefix="/api")

TIERS = ("gap", "thin", "covered")
SORTS = {
    # The default puts the worst-served venues first: that is the gap ranking.
    "distance_desc": "nearest_fast_m DESC NULLS FIRST, name",
    "distance_asc": "nearest_fast_m ASC NULLS LAST, name",
    "ports_asc": "fast_ports_1mi ASC, nearest_fast_m DESC NULLS FIRST, name",
    "name": "name, id",
}
MAX_PAGE = 1000
MAX_CSV = 20000
MAX_STATIONS = 3000


@bp.errorhandler(400)
@bp.errorhandler(404)
def _json_error(err):
    return jsonify(error=err.description), err.code


# ---------------------------------------------------------------- filters


@dataclass
class Filters:
    cities: list[str]
    types: list[str]
    tiers: list[str]
    q: str

    def where(self) -> tuple[str, dict]:
        clauses, params = [], {}
        if self.cities:
            clauses.append("city_slug = ANY(%(cities)s)")
            params["cities"] = self.cities
        if self.types:
            clauses.append("type = ANY(%(types)s)")
            params["types"] = self.types
        if self.tiers:
            clauses.append("tier = ANY(%(tiers)s)")
            params["tiers"] = self.tiers
        if self.q:
            clauses.append("name ILIKE %(q)s")
            params["q"] = "%" + self.q.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_") + "%"
        return ("WHERE " + " AND ".join(clauses)) if clauses else "", params

    def slug(self) -> str:
        parts = (self.cities or ["all-cities"]) + (self.types or []) + (self.tiers or [])
        return "-".join(parts)


def _list_arg(name: str, allowed) -> list[str]:
    raw = request.args.get(name, "").strip()
    if raw in ("", "all"):
        return []
    values = [v.strip() for v in raw.split(",") if v.strip()]
    bad = [v for v in values if v not in allowed]
    if bad:
        abort(400, f"unknown {name}: {', '.join(bad)} (expected one of: {', '.join(allowed)})")
    return sorted(set(values), key=list(allowed).index)


def _int_arg(name: str, default: int, lo: int, hi: int) -> int:
    raw = request.args.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        abort(400, f"{name} must be an integer")
    if not lo <= value <= hi:
        abort(400, f"{name} must be between {lo} and {hi}")
    return value


def _filters() -> Filters:
    return Filters(
        cities=_list_arg("city", list(BY_SLUG)),
        types=_list_arg("type", VENUE_TYPES),
        tiers=_list_arg("tier", TIERS),
        q=request.args.get("q", "").strip()[:100],
    )


def _sort() -> tuple[str, str]:
    key = request.args.get("sort", "distance_desc")
    if key not in SORTS:
        abort(400, f"unknown sort: {key} (expected one of: {', '.join(SORTS)})")
    return key, SORTS[key]


def _miles(meters) -> float | None:
    return None if meters is None else round(meters / METERS_PER_MILE, 2)


def _venue_json(row: dict) -> dict:
    city = BY_SLUG[row["city_slug"]]
    out = {
        "id": row["id"],
        "name": row["name"],
        "type": row["type"],
        "city": city.slug,
        "city_name": city.name,
        "state": city.state,
        "ref": row["ref"],
        "lat": row["lat"],
        "lon": row["lon"],
        "tier": row["tier"],
        "nearest_fast_mi": _miles(row["nearest_fast_m"]),
        "nearest_fast": None,
        "fast_stations_1mi": row["fast_stations_1mi"],
        "fast_ports_1mi": row["fast_ports_1mi"],
        "l2_ports_quarter_mi": row["l2_ports_quarter"],
    }
    if row["nearest_fast_id"] is not None:
        out["nearest_fast"] = {
            "id": row["nearest_fast_id"],
            "name": row["nearest_fast_name"],
            "network": row["nearest_fast_network"],
            "ports": row["nearest_fast_ports"],
            "lat": row["nearest_fast_lat"],
            "lon": row["nearest_fast_lon"],
        }
    if "rank" in row:
        out = {"rank": row["rank"], **out}
    return out


def _ranked(f: Filters, order: str, limit: int, offset: int) -> list[dict]:
    where, params = f.where()
    params |= {"limit": limit, "offset": offset}
    return db.query(
        f"""SELECT row_number() OVER (ORDER BY {order}) AS rank, *
            FROM venue_coverage {where}
            ORDER BY {order}
            LIMIT %(limit)s OFFSET %(offset)s""",
        params,
    )


# ---------------------------------------------------------------- endpoints


@bp.get("/health")
def health():
    row = db.query_one(
        """SELECT (SELECT count(*) FROM stations) AS stations,
                  (SELECT count(*) FROM stations WHERE dc_fast > 0) AS fast_stations,
                  (SELECT count(*) FROM venue_coverage) AS venues"""
    )
    return jsonify(status="ok", **row)


@bp.get("/cities")
def cities():
    rows = db.query(
        """SELECT c.slug,
                  count(vc.id) AS venues,
                  count(*) FILTER (WHERE vc.tier = 'gap') AS gap,
                  count(*) FILTER (WHERE vc.tier = 'thin') AS thin,
                  count(*) FILTER (WHERE vc.tier = 'covered') AS covered,
                  (SELECT count(*) FROM stations s
                    WHERE s.dc_fast > 0
                      AND ST_DWithin(s.geog, ST_MakePoint(c.lon, c.lat)::geography, c.radius_km * 1000)
                  ) AS fast_stations
           FROM cities c
           LEFT JOIN venue_coverage vc ON vc.city_slug = c.slug
           GROUP BY c.slug"""
    )
    by_slug = {r["slug"]: r for r in rows}
    out = []
    for slug, city in BY_SLUG.items():
        r = by_slug.get(slug, {})
        out.append({
            "slug": slug, "name": city.name, "state": city.state,
            "lat": city.lat, "lon": city.lon, "radius_km": city.radius_km,
            "bbox": city.bbox(),
            "venues": r.get("venues", 0), "fast_stations": r.get("fast_stations", 0),
            "tiers": {t: r.get(t, 0) for t in TIERS},
        })
    return jsonify(cities=out, venue_types=list(VENUE_TYPES), tiers=list(TIERS))


@bp.get("/coverage")
def coverage():
    f = _filters()
    sort_key, order = _sort()
    limit = _int_arg("limit", 100, 1, MAX_PAGE)
    offset = _int_arg("offset", 0, 0, 10_000_000)
    where, params = f.where()
    summary = db.query_one(
        f"""SELECT count(*) AS total,
                   count(*) FILTER (WHERE tier = 'gap') AS gap,
                   count(*) FILTER (WHERE tier = 'thin') AS thin,
                   count(*) FILTER (WHERE tier = 'covered') AS covered,
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY nearest_fast_m) AS median_m
            FROM venue_coverage {where}""",
        params,
    )
    rows = _ranked(f, order, limit, offset)
    return jsonify(
        total=summary["total"],
        tiers={t: summary[t] for t in TIERS},
        median_nearest_fast_mi=_miles(summary["median_m"]),
        sort=sort_key, limit=limit, offset=offset,
        items=[_venue_json(r) for r in rows],
    )


CSV_COLUMNS = [
    "rank", "venue", "type", "city", "state", "ref", "lat", "lon", "tier",
    "nearest_fast_mi", "nearest_fast_station", "nearest_fast_network", "nearest_fast_ports",
    "fast_stations_within_1mi", "fast_ports_within_1mi", "l2_ports_within_quarter_mi",
    "venue_id", "notes",
]


def _cell(value: str) -> str:
    """Keep spreadsheet apps from treating a text field as a formula (CSV injection)."""
    if value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


@bp.get("/coverage.csv")
def coverage_csv():
    f = _filters()
    _, order = _sort()
    rows = _ranked(f, order, MAX_CSV, 0)
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(CSV_COLUMNS)
    for r in rows:
        v = _venue_json(r)
        nf = v["nearest_fast"] or {}
        w.writerow([
            v["rank"], _cell(v["name"]), v["type"], v["city_name"], v["state"], _cell(v["ref"] or ""),
            round(v["lat"], 6), round(v["lon"], 6), v["tier"],
            "" if v["nearest_fast_mi"] is None else f"{v['nearest_fast_mi']:.2f}",
            _cell(nf.get("name", "")), _cell(nf.get("network") or ""), nf.get("ports", ""),
            v["fast_stations_1mi"], v["fast_ports_1mi"], v["l2_ports_quarter_mi"],
            _cell(v["id"]), "",  # notes: left blank for planners to fill in
        ])
    return Response(
        buf.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f'attachment; filename="ev-coverage-{f.slug()}.csv"'},
    )


@bp.get("/venues/<path:venue_id>")
def venue(venue_id: str):
    row = db.query_one("SELECT * FROM venue_coverage WHERE id = %s", (venue_id,))
    if row is None:
        abort(404, f"no venue {venue_id}")
    nearby = db.query(
        """SELECT s.id, s.name, s.address, s.city, s.network, s.dc_fast, s.level2, s.connectors,
                  s.access_hours, s.last_confirmed,
                  ST_Y(s.geog::geometry) AS lat, ST_X(s.geog::geometry) AS lon,
                  ST_Distance(s.geog, v.geog) AS dist_m
           FROM venues v
           CROSS JOIN LATERAL (
               SELECT * FROM stations s WHERE s.dc_fast > 0 ORDER BY s.geog <-> v.geog LIMIT 5
           ) s
           WHERE v.id = %s
           ORDER BY dist_m""",
        (venue_id,),
    )
    return jsonify(
        venue=_venue_json(row),
        nearest_fast=[
            {
                "id": s["id"], "name": s["name"], "address": s["address"], "city": s["city"],
                "network": s["network"], "dc_fast_ports": s["dc_fast"], "level2_ports": s["level2"],
                "connectors": s["connectors"], "access_hours": s["access_hours"],
                "last_confirmed": s["last_confirmed"].isoformat() if s["last_confirmed"] else None,
                "lat": s["lat"], "lon": s["lon"], "distance_mi": _miles(s["dist_m"]),
            }
            for s in nearby
        ],
    )


@bp.get("/stations")
def stations():
    """Stations inside a bounding box as GeoJSON, fast chargers first."""
    raw = request.args.get("bbox", "")
    try:
        west, south, east, north = (float(x) for x in raw.split(","))
    except ValueError:
        abort(400, "bbox must be west,south,east,north in degrees")
    if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
        abort(400, "bbox is out of range or inverted")
    kind = request.args.get("kind", "fast")
    if kind not in ("fast", "all"):
        abort(400, "kind must be fast or all")
    limit = _int_arg("limit", MAX_STATIONS, 1, MAX_STATIONS)
    rows = db.query(
        f"""SELECT s.id, s.name, s.network, s.dc_fast, s.level2,
                   ST_Y(s.geog::geometry) AS lat, ST_X(s.geog::geometry) AS lon
            FROM stations s
            WHERE s.geog && ST_MakeEnvelope(%(w)s, %(s)s, %(e)s, %(n)s, 4326)::geography
              {"AND s.dc_fast > 0" if kind == "fast" else ""}
            ORDER BY s.dc_fast DESC, s.level2 DESC, s.id
            LIMIT %(limit)s""",
        {"w": west, "s": south, "e": east, "n": north, "limit": limit + 1},
    )
    truncated = len(rows) > limit
    return jsonify(
        type="FeatureCollection",
        truncated=truncated,
        features=[
            {
                "type": "Feature",
                "id": r["id"],
                "geometry": {"type": "Point", "coordinates": [r["lon"], r["lat"]]},
                "properties": {"name": r["name"], "network": r["network"],
                               "dc_fast": r["dc_fast"], "level2": r["level2"]},
            }
            for r in rows[:limit]
        ],
    )


@bp.get("/coverage/points")
def coverage_points():
    """Every filtered venue as a compact row, for drawing the map.

    Columns: id, name, type, tier, lat, lon, nearest_fast_mi.
    """
    f = _filters()
    where, params = f.where()
    rows = db.query(
        f"""SELECT id, name, type, tier, lat, lon, nearest_fast_m
            FROM venue_coverage {where}
            ORDER BY nearest_fast_m ASC NULLS LAST
            LIMIT {MAX_CSV}""",
        params,
    )
    return jsonify(
        columns=["id", "name", "type", "tier", "lat", "lon", "nearest_fast_mi"],
        rows=[[r["id"], r["name"], r["type"], r["tier"], r["lat"], r["lon"], _miles(r["nearest_fast_m"])]
              for r in rows],
    )
