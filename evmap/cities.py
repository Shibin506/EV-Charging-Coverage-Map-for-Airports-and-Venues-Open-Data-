"""The ten cities the map covers.

Each city is a circle around its downtown: venues within `radius_km` belong
to it. The radius is large enough to take in each city's main airports
(e.g. JFK and Newark for New York, DFW for Dallas, O'Hare for Chicago).
"""

from dataclasses import dataclass
from math import cos, radians


@dataclass(frozen=True)
class City:
    slug: str
    name: str
    state: str
    lat: float
    lon: float
    radius_km: float = 40.0

    def bbox(self) -> tuple[float, float, float, float]:
        """(south, west, north, east) around the circle, for API queries."""
        dlat = self.radius_km / 111.0
        dlon = self.radius_km / (111.0 * cos(radians(self.lat)))
        return (self.lat - dlat, self.lon - dlon, self.lat + dlat, self.lon + dlon)


CITIES: list[City] = [
    City("new-york", "New York", "NY", 40.7580, -73.9855),
    City("los-angeles", "Los Angeles", "CA", 34.0522, -118.2437),
    City("chicago", "Chicago", "IL", 41.8781, -87.6298),
    City("houston", "Houston", "TX", 29.7604, -95.3698),
    City("phoenix", "Phoenix", "AZ", 33.4484, -112.0740),
    City("philadelphia", "Philadelphia", "PA", 39.9526, -75.1652),
    City("san-antonio", "San Antonio", "TX", 29.4241, -98.4936),
    City("san-diego", "San Diego", "CA", 32.7157, -117.1611),
    City("dallas", "Dallas", "TX", 32.7767, -96.7970),
    City("san-jose", "San Jose", "CA", 37.3382, -121.8863),
]

BY_SLUG = {c.slug: c for c in CITIES}

VENUE_TYPES = ("airport", "stadium", "hotel")
