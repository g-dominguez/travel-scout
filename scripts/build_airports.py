"""Build src/travel_scout/data/airports.csv from OurAirports' airports.csv.

OurAirports data is public domain: https://ourairports.com/data/

    curl -sSfLo /tmp/ourairports.csv https://davidmegginson.github.io/ourairports-data/airports.csv
    uv run python scripts/build_airports.py /tmp/ourairports.csv

Keeps airports with an IATA code and scheduled service. Each gets a city:
the multi-airport city below when it is one of them (OurAirports names MXP's
town "Ferno" and EWR's "Newark"), otherwise OurAirports' municipality cut at
the first comma or bracket ("Nice, Alpes-Maritimes" is "Nice"). Airports
with the same name within 100 km of each other are one city (SEA and BFI are
Seattle). A name found in places farther apart, or the name of one of the
cities below elsewhere, gets the code of its main airport, so unrelated
airports don't join one hub: "London (YXU)" is London, Ontario, and Portland,
Maine is "Portland (PWM)". The one place with a large airport keeps the plain
name (Sydney is SYD and WSI; Sydney, Nova Scotia is "Sydney (YQY)").
"""

import csv
import math
import re
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "src" / "travel_scout" / "data" / "airports.csv"

# Cities served by more than one airport, after IATA's metropolitan area codes.
CITIES = {
    "London": "LHR LGW STN LTN LCY SEN",
    "Paris": "CDG ORY BVA",
    "Milan": "MXP LIN BGY",
    "Rome": "FCO CIA",
    "Stockholm": "ARN BMA NYO",
    "Oslo": "OSL TRF",
    "Moscow": "SVO DME VKO",
    "Istanbul": "IST SAW",
    "Berlin": "BER",
    "Brussels": "BRU CRL",
    "Belfast": "BFS BHD",
    "Venice": "VCE TSF",
    "New York": "JFK EWR LGA",
    "Washington": "IAD DCA BWI",
    "Chicago": "ORD MDW",
    "Houston": "IAH HOU",
    "Dallas": "DFW DAL",
    "Detroit": "DTW",
    "Toronto": "YYZ YTZ",
    "Montreal": "YUL",
    "Sao Paulo": "GRU CGH VCP",
    "Rio de Janeiro": "GIG SDU",
    "Buenos Aires": "EZE AEP",
    "Tokyo": "HND NRT",
    "Osaka": "KIX ITM",
    "Seoul": "ICN GMP",
    "Taipei": "TPE TSA",
    "Shanghai": "PVG SHA",
    "Beijing": "PEK PKX",
    "Bangkok": "BKK DMK",
    "Jakarta": "CGK HLP",
    "Kuala Lumpur": "KUL SZB",
    "Dubai": "DXB DWC",
    "Tehran": "IKA THR",
}
CITY_OF = {code: city for city, codes in CITIES.items() for code in codes.split()}
RANK = {"large_airport": 0, "medium_airport": 1, "small_airport": 2}
SAME_CITY_KM = 100


def km(a: dict, b: dict) -> float:
    lat1, lon1, lat2, lon2 = map(
        math.radians,
        map(float, (a["latitude_deg"], a["longitude_deg"], b["latitude_deg"], b["longitude_deg"])),
    )
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(h))


def places(codes: list[str], best: dict[str, dict]) -> list[list[str]]:
    """Airports of one name, split into places: each airport is within
    SAME_CITY_KM of another in its place."""
    groups: list[list[str]] = []
    for code in codes:
        near = [g for g in groups if any(km(best[code], best[o]) <= SAME_CITY_KM for o in g)]
        merged = [code, *(c for g in near for c in g)]
        groups = [g for g in groups if g not in near] + [merged]
    return groups


def city(row: dict) -> str:
    code = row["iata_code"]
    if code in CITY_OF:
        return CITY_OF[code]
    name = re.split(r"[,(]", row["municipality"])[0].strip()
    return name or code


def main(source: str) -> None:
    best: dict[str, dict] = {}
    with open(source, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            code = row["iata_code"].strip()
            if not re.fullmatch(r"[A-Z]{3}", code) or row["scheduled_service"] != "yes":
                continue
            if row["type"] not in RANK:
                continue
            kept = best.get(code)
            if kept is None or RANK[row["type"]] < RANK[kept["type"]]:
                best[code] = row
    cities = {code: city(row) for code, row in best.items()}
    by_name: dict[str, list[str]] = {}
    for code, c in cities.items():
        if code not in CITY_OF:
            by_name.setdefault(c, []).append(code)
    for name, codes in by_name.items():
        found = places(sorted(codes), best)
        if len(found) == 1 and name not in CITIES:
            continue
        mains = [min(place, key=lambda c: (RANK[best[c]["type"]], c)) for place in found]
        large = [m for m in mains if best[m]["type"] == "large_airport"]
        for place, main in zip(found, mains):
            if name not in CITIES and large == [main]:
                continue
            for code in place:
                cities[code] = f"{name} ({main})"
    OUT.parent.mkdir(exist_ok=True)
    with open(OUT, "w", encoding="utf-8", newline="") as f:
        out = csv.writer(f)
        out.writerow(["iata", "city", "lat", "lon"])
        for code in sorted(best):
            row = best[code]
            lat = round(float(row["latitude_deg"]), 4)
            lon = round(float(row["longitude_deg"]), 4)
            out.writerow([code, cities[code], lat, lon])
    print(f"{len(best)} airports written to {OUT}")


if __name__ == "__main__":
    main(sys.argv[1])
