"""Small geometry helpers used outside the database (ETL and tests)."""

from math import asin, cos, radians, sin, sqrt

EARTH_RADIUS_M = 6_371_008.8
METERS_PER_MILE = 1609.344


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in meters."""
    p1, p2 = radians(lat1), radians(lat2)
    dp, dl = p2 - p1, radians(lon2 - lon1)
    a = sin(dp / 2) ** 2 + cos(p1) * cos(p2) * sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_M * asin(sqrt(a))


def nearest_city(lat: float, lon: float, cities):
    """The city whose circle contains the point (closest center wins), or None."""
    best, best_d = None, None
    for c in cities:
        d = haversine_m(lat, lon, c.lat, c.lon)
        if d <= c.radius_km * 1000 and (best_d is None or d < best_d):
            best, best_d = c, d
    return best


# The California segment of the U.S.-Mexico border runs almost straight from
# the Pacific (Monument 258) to the Colorado River. Only San Diego's circle
# crosses an international border, so this line is all that is needed.
_BORDER_WEST = (32.5343, -117.1236)
_BORDER_EAST = (32.7183, -114.7196)


def in_mexico(lat: float, lon: float) -> bool:
    """True for points south of the California-Baja California border.

    Station data (AFDC) covers the U.S. only, so venues across the border
    would all look like coverage gaps.
    """
    (lat0, lon0), (lat1, lon1) = _BORDER_WEST, _BORDER_EAST
    if lon > lon1:
        return False  # east of the Colorado River: not this segment
    if lon <= lon0:
        border = lat0  # the Pacific coast south of the border is Mexico
    else:
        border = lat0 + (lat1 - lat0) * (lon - lon0) / (lon1 - lon0)
    return lat < border
