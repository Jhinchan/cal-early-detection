"""
Pull occurrence records for the Central American locust (Schistocerca piceifrons)
from GBIF and iNaturalist, merge them, and write data/occurrences.geojson.

Usage:
    python fetch_occurrences.py                 # defaults below
    python fetch_occurrences.py --max 5000      # cap records per source
    python fetch_occurrences.py --species "Schistocerca piceifrons"
"""
import argparse
import json
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

SPECIES = "Schistocerca piceifrons"
# Mexico through Panama. Format: (south, west, north, east)
BBOX = (5.0, -118.0, 33.0, -77.0)
OUT = Path(__file__).parent / "data" / "occurrences.geojson"

# GBIF republishes iNaturalist research-grade records under this dataset.
# We pull iNaturalist directly, so we drop these to avoid duplicates.
INAT_DATASET_ON_GBIF = "50c9509d-22c7-4a22-a47d-8c48425ef4a7"

session = requests.Session()
session.headers["User-Agent"] = "LocustWatchDashboard/1.0 (contact: your-team@example.org)"


def get_json(url, params, retries=3):
    for attempt in range(retries):
        r = session.get(url, params=params, timeout=60)
        if r.status_code == 429:  # rate limited
            time.sleep(5 * (attempt + 1))
            continue
        r.raise_for_status()
        return r.json()
    r.raise_for_status()


# ---------------------------------------------------------------- GBIF
def fetch_gbif(species, bbox, max_records):
    match = get_json("https://api.gbif.org/v1/species/match", {"name": species})
    key = match.get("usageKey")
    if not key:
        raise SystemExit(f"GBIF could not match '{species}'")
    print(f"GBIF taxonKey {key} ({match.get('scientificName')})")

    s, w, n, e = bbox
    features, offset, limit = [], 0, 300
    while len(features) < max_records:
        page = get_json(
            "https://api.gbif.org/v1/occurrence/search",
            {
                "taxonKey": key,
                "hasCoordinate": "true",
                "hasGeospatialIssue": "false",
                "decimalLatitude": f"{s},{n}",
                "decimalLongitude": f"{w},{e}",
                "limit": limit,
                "offset": offset,
            },
        )
        for rec in page["results"]:
            if rec.get("datasetKey") == INAT_DATASET_ON_GBIF:
                continue
            media = rec.get("media") or []
            features.append(feature(
                lon=rec["decimalLongitude"],
                lat=rec["decimalLatitude"],
                source="GBIF",
                id=f"gbif-{rec['key']}",
                date=(rec.get("eventDate") or "")[:10],
                year=rec.get("year"),
                observer=rec.get("recordedBy") or rec.get("institutionCode"),
                basis=rec.get("basisOfRecord"),
                country=rec.get("countryCode"),
                photo=media[0].get("identifier") if media else None,
                url=f"https://www.gbif.org/occurrence/{rec['key']}",
            ))
        offset += limit
        print(f"  GBIF: {len(features)} kept / {page['count']} total")
        if page["endOfRecords"] or offset >= 100_000:
            break
        time.sleep(0.3)
    return features[:max_records]


# ---------------------------------------------------------- iNaturalist
def fetch_inat(species, bbox, max_records):
    taxa = get_json("https://api.inaturalist.org/v1/taxa",
                    {"q": species, "rank": "species", "per_page": 5})
    taxon = next((t for t in taxa["results"]
                  if t["name"].lower() == species.lower()), None)
    if not taxon:
        raise SystemExit(f"iNaturalist could not match '{species}'")
    print(f"iNaturalist taxon_id {taxon['id']} ({taxon['name']})")

    s, w, n, e = bbox
    features, id_above = [], 0
    while len(features) < max_records:
        page = get_json(
            "https://api.inaturalist.org/v1/observations",
            {
                "taxon_id": taxon["id"],
                "geo": "true",
                "swlat": s, "swlng": w, "nelat": n, "nelng": e,
                "per_page": 200,
                "order_by": "id", "order": "asc",
                "id_above": id_above,  # cursor paging, avoids the 10k page cap
            },
        )
        results = page["results"]
        if not results:
            break
        for obs in results:
            coords = (obs.get("geojson") or {}).get("coordinates")
            if not coords:
                continue
            photos = obs.get("photos") or []
            features.append(feature(
                lon=coords[0],
                lat=coords[1],
                source="iNaturalist",
                id=f"inat-{obs['id']}",
                date=obs.get("observed_on") or "",
                year=int(obs["observed_on"][:4]) if obs.get("observed_on") else None,
                observer=(obs.get("user") or {}).get("login"),
                basis=obs.get("quality_grade"),
                country=None,
                place=obs.get("place_guess"),
                photo=photos[0]["url"].replace("square", "small") if photos else None,
                url=obs.get("uri"),
            ))
        id_above = results[-1]["id"]
        print(f"  iNaturalist: {len(features)} / {page['total_results']} total")
        time.sleep(1.0)  # iNaturalist asks for ~1 request per second
    return features[:max_records]


def feature(lon, lat, **props):
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [lon, lat]},
        "properties": props,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--species", default=SPECIES)
    ap.add_argument("--max", type=int, default=20_000, help="max records per source")
    ap.add_argument("--out", default=str(OUT))
    args = ap.parse_args()

    gbif = fetch_gbif(args.species, BBOX, args.max)
    inat = fetch_inat(args.species, BBOX, args.max)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({
        "type": "FeatureCollection",
        "metadata": {
            "species": args.species,
            "bbox": BBOX,
            "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "counts": {"GBIF": len(gbif), "iNaturalist": len(inat)},
        },
        "features": gbif + inat,
    }))
    print(f"Wrote {len(gbif) + len(inat)} records to {out}")


if __name__ == "__main__":
    main()
