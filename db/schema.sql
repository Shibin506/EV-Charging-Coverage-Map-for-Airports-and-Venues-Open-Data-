-- EV charging coverage: stations (AFDC), venues (airports, stadiums, hotels),
-- and the coverage of each venue, precomputed with PostGIS.

CREATE EXTENSION IF NOT EXISTS postgis;

CREATE TABLE IF NOT EXISTS cities (
    slug       text PRIMARY KEY,
    name       text NOT NULL,
    state      text NOT NULL,
    lat        double precision NOT NULL,
    lon        double precision NOT NULL,
    radius_km  double precision NOT NULL
);

CREATE TABLE IF NOT EXISTS stations (
    id              integer PRIMARY KEY,          -- AFDC station id
    name            text NOT NULL,
    address         text,
    city            text,
    state           text,
    zip             text,
    level1          integer NOT NULL DEFAULT 0,   -- ports, not stations
    level2          integer NOT NULL DEFAULT 0,
    dc_fast         integer NOT NULL DEFAULT 0,
    connectors      text[] NOT NULL DEFAULT '{}',
    network         text,
    facility_type   text,
    access_hours    text,
    last_confirmed  date,
    updated_at      timestamptz,
    geog            geography(Point, 4326) NOT NULL
);
CREATE INDEX IF NOT EXISTS stations_geog_idx ON stations USING gist (geog);
-- Most queries only want fast chargers: a partial index keeps those searches small.
CREATE INDEX IF NOT EXISTS stations_fast_geog_idx ON stations USING gist (geog) WHERE dc_fast > 0;

CREATE TABLE IF NOT EXISTS venues (
    id         text PRIMARY KEY,                  -- airport:<ident> or osm:<type>/<id>
    name       text NOT NULL,
    type       text NOT NULL CHECK (type IN ('airport', 'stadium', 'hotel')),
    city_slug  text NOT NULL REFERENCES cities (slug),
    source     text NOT NULL,
    ref        text,                              -- IATA code or Wikidata id
    geog       geography(Point, 4326) NOT NULL
);
CREATE INDEX IF NOT EXISTS venues_geog_idx ON venues USING gist (geog);
CREATE INDEX IF NOT EXISTS venues_city_type_idx ON venues (city_slug, type);

-- Coverage of every venue. Distances in meters.
--   nearest_fast_m   distance to the nearest station with DC fast charging
--   fast_*_1mi       DC fast stations / ports within 1 mile
--   l2_ports_quarter Level 2 ports within a quarter mile (walking distance)
DROP MATERIALIZED VIEW IF EXISTS venue_coverage;
CREATE MATERIALIZED VIEW venue_coverage AS
SELECT
    v.id,
    v.name,
    v.type,
    v.city_slug,
    v.ref,
    ST_Y(v.geog::geometry) AS lat,
    ST_X(v.geog::geometry) AS lon,
    nf.id                  AS nearest_fast_id,
    nf.name                AS nearest_fast_name,
    nf.network             AS nearest_fast_network,
    nf.dc_fast             AS nearest_fast_ports,
    ST_Y(nf.geog::geometry) AS nearest_fast_lat,
    ST_X(nf.geog::geometry) AS nearest_fast_lon,
    nf.dist_m              AS nearest_fast_m,
    COALESCE(near.fast_stations_1mi, 0) AS fast_stations_1mi,
    COALESCE(near.fast_ports_1mi, 0)    AS fast_ports_1mi,
    COALESCE(walk.l2_ports_quarter, 0)  AS l2_ports_quarter,
    CASE
        WHEN nf.dist_m IS NULL OR nf.dist_m > 3 * 1609.344 THEN 'gap'
        WHEN nf.dist_m > 1609.344 THEN 'thin'
        ELSE 'covered'
    END AS tier
FROM venues v
LEFT JOIN LATERAL (
    -- K-nearest-neighbour search on the partial GiST index.
    SELECT s.id, s.name, s.network, s.dc_fast, s.geog, ST_Distance(s.geog, v.geog) AS dist_m
    FROM stations s
    WHERE s.dc_fast > 0
    ORDER BY s.geog <-> v.geog
    LIMIT 1
) nf ON true
LEFT JOIN LATERAL (
    SELECT count(*) AS fast_stations_1mi, sum(s.dc_fast) AS fast_ports_1mi
    FROM stations s
    WHERE s.dc_fast > 0 AND ST_DWithin(s.geog, v.geog, 1609.344)
) near ON true
LEFT JOIN LATERAL (
    SELECT sum(s.level2) AS l2_ports_quarter
    FROM stations s
    WHERE ST_DWithin(s.geog, v.geog, 402.336)
) walk ON true;

CREATE UNIQUE INDEX IF NOT EXISTS venue_coverage_id_idx ON venue_coverage (id);
CREATE INDEX IF NOT EXISTS venue_coverage_city_idx ON venue_coverage (city_slug, type);
