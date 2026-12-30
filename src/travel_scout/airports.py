"""Where airports are and which city each serves, from the bundled table
data/airports.csv (built by scripts/build_airports.py from OurAirports'
public-domain data). Used to group airports into hub cities and to order
hubs by distance from the Brief's origin."""

import csv
from dataclasses import dataclass
from functools import cache
from math import asin, cos, radians, sin, sqrt
from pathlib import Path

TABLE = Path(__file__).resolve().parent / "data" / "airports.csv"
EARTH_RADIUS_KM = 6371.0


@dataclass(frozen=True)
class Airport:
    city: str
    lat: float
    lon: float


@cache
def _airports() -> dict[str, Airport]:
    with open(TABLE, encoding="utf-8") as f:
        return {
            row["iata"]: Airport(row["city"], float(row["lat"]), float(row["lon"]))
            for row in csv.DictReader(f)
        }


def city_of(airport: str) -> str:
    """The city an airport serves, e.g. "London" for LGW. An airport the
    table doesn't know is its own city."""
    found = _airports().get(airport)
    return found.city if found else airport


def km_between(a: str, b: str) -> float | None:
    """Great-circle distance, or None when the table doesn't know either."""
    table = _airports()
    if a not in table or b not in table:
        return None
    p, q = table[a], table[b]
    dlat, dlon = radians(q.lat - p.lat), radians(q.lon - p.lon)
    h = sin(dlat / 2) ** 2 + cos(radians(p.lat)) * cos(radians(q.lat)) * sin(dlon / 2) ** 2
    return 2 * EARTH_RADIUS_KM * asin(sqrt(h))
