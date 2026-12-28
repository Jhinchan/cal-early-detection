"""Baseline and retrospective evaluation for Early Detection of the Central American Locust.

Queries the iNaturalist API once for observations in the United States and the six
Mexican border states with any identification of Schistocerca piceifrons (taxon 256419),
then measures flag delay, lead time over a second identification, alert precision and
new-area flags. Writes CSVs and the evaluation figure to evaluation/results/.

    python evaluation/evaluate.py

Needs: requests, pandas, numpy, matplotlib. Results change as iNaturalist records change;
the files in results/ are from the query of 27 December 2026.
"""
import math
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import requests

OUT = Path(__file__).resolve().parent / "results"
OUT.mkdir(exist_ok=True)
API = "https://api.inaturalist.org/v1/observations"
T = 256419
ZONE = {1: "United States", 8501: "Baja California", 6794: "Sonora", 11165: "Chihuahua",
        6935: "Coahuila", 11169: "Nuevo León", 7443: "Tamaulipas"}
NEW_AREA_KM = 50


def ts(s):
    return pd.to_datetime(s, utc=True) if s else pd.NaT


def hav(a, b, c, e):
    p1, p2 = math.radians(a), math.radians(c)
    dp, dl = p2 - p1, math.radians(e - b)
    return 2 * 6371 * math.asin(math.sqrt(math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2))


def fetch():
    obs, id_above = [], 0
    while True:
        r = requests.get(API, timeout=60, headers={"User-Agent": "CAL-early-detection-eval"},
                         params={"ident_taxon_id": T, "place_id": ",".join(map(str, ZONE)),
                                 "per_page": 200, "order": "asc", "order_by": "id", "id_above": id_above})
        r.raise_for_status()
        page = r.json()["results"]
        if not page:
            return obs
        obs += page
        id_above = page[-1]["id"]


def table(obs):
    rows = []
    for o in obs:
        ids = sorted(o.get("identifications", []), key=lambda i: i["created_at"])
        pic = [i for i in ids if (i.get("taxon") or {}).get("id") == T]
        tx, q = o.get("taxon") or {}, o.get("quality_grade")
        status = ("confirmed" if tx.get("id") == T and q == "research" else
                  "unconfirmed" if tx.get("id") == T and q == "needs_id" else
                  "casual" if tx.get("id") == T else
                  "suggested" if pic else "no current target ID")
        pl = set(o.get("place_ids") or [])
        reg = next((ZONE[k] for k in ZONE if k != 1 and k in pl), "United States" if 1 in pl else "other")
        c = (o.get("geojson") or {}).get("coordinates") or [np.nan, np.nan]
        rows.append(dict(id=o["id"], region=reg, status=status, observed=o.get("observed_on"),
                         created=ts(o.get("created_at")),
                         first_pic_id=ts(pic[0]["created_at"]) if pic else pd.NaT,
                         second_pic_id=ts(pic[1]["created_at"]) if len(pic) > 1 else pd.NaT,
                         first_pic_by_observer=bool(pic) and pic[0]["user"]["id"] == o["user"]["id"],
                         lat=c[1], lon=c[0], obscured=o.get("obscured")))
    d = pd.DataFrame(rows)
    d["obs_to_upload_d"] = (d.created - pd.to_datetime(d.observed, utc=True)).dt.total_seconds() / 86400
    d["upload_to_flag_h"] = (d.first_pic_id - d.created).dt.total_seconds() / 3600
    return d


def replay(d):
    e = d.dropna(subset=["first_pic_id"]).sort_values("first_pic_id").reset_index(drop=True)
    known, flags = [], []
    for _, r in e.iterrows():
        if np.isnan(r.lat):
            flags.append(None)
            continue
        dist = min((hav(r.lat, r.lon, a, b) for a, b in known), default=np.inf)
        flags.append(dist > NEW_AREA_KM)
        known.append((r.lat, r.lon))
    e["new_area"] = flags
    e["flag_year"] = e.first_pic_id.dt.year
    e["ended_confirmed"] = e.status == "confirmed"
    e["grp"] = np.where(e.region == "United States", "United States", "Mexican border states")
    return e


def figure(e):
    lab = ["< 1 h", "1–24 h", "1–30 d", "> 30 d"]
    e["lagbin"] = pd.cut(e.upload_to_flag_h, [-1, 1, 24, 24 * 30, 1e9], labels=lab)
    lagtab = pd.crosstab(e.lagbin, e.grp).reindex(lab).fillna(0).astype(int)
    yt = e.groupby(["flag_year", "grp", "ended_confirmed"]).size().unstack([1, 2]).fillna(0).astype(int)
    get = lambda k: yt[k].values if k in yt.columns else np.zeros(len(yt), int)
    MX, US = "#1f5fa8", "#d9822b"
    plt.rcParams.update({"font.size": 9, "axes.spines.top": False, "axes.spines.right": False})
    fig, (a, b) = plt.subplots(1, 2, figsize=(7.2, 2.7), layout="constrained")
    x, w = np.arange(4), 0.38
    for i, (g, c, h) in enumerate([("Mexican border states", MX, None), ("United States", US, "///")]):
        v = lagtab[g].values if g in lagtab else np.zeros(4, int)
        a.bar(x + (i - 0.5) * w, v, w, color=c if h is None else "white", edgecolor=c, hatch=h, label=g)
        for xi, vi in zip(x + (i - 0.5) * w, v):
            a.text(xi, vi + 0.3, str(vi), ha="center", va="bottom", fontsize=7)
    a.set_xticks(x, lab)
    a.set_xlabel(r"Upload to first $\it{S. piceifrons}$ identification")
    a.set_ylabel("Records")
    a.legend(loc="upper right", fontsize=8, frameon=False)
    yrs = yt.index.values
    mc, mn, un = get(("Mexican border states", True)), get(("Mexican border states", False)), get(("United States", False))
    b.bar(yrs - 0.2, mc, 0.38, color=MX, edgecolor=MX, label="Mexico: now research grade")
    b.bar(yrs - 0.2, mn, 0.38, bottom=mc, color="white", edgecolor=MX, label="Mexico: not confirmed")
    b.bar(yrs + 0.2, un, 0.38, color="white", edgecolor=US, hatch="///", label="US: not confirmed")
    b.set_xticks(yrs, [str(y) for y in yrs])
    b.set_ylabel("Alerts in replay")
    b.set_xlabel("Year of first target identification")
    b.legend(loc="upper left", fontsize=7, frameon=False)
    for ax, l in ((a, "a"), (b, "b")):
        ax.text(-0.18, 1.02, l, transform=ax.transAxes, fontweight="bold", fontsize=10)
    fig.savefig(OUT / "evaluation_figure.png", dpi=400, bbox_inches="tight")


def main():
    d = table(fetch())
    d.drop(columns=["second_pic_id"]).to_csv(OUT / "watch_zone_records.csv", index=False)
    pd.crosstab(d.region, d.status, margins=True).to_csv(OUT / "watch_zone_region_status.csv")
    d.to_csv(OUT / "evaluation_records.csv", index=False)
    e = replay(d)
    e.to_csv(OUT / "replay_alerts.csv", index=False)
    c = e[e.status == "confirmed"]
    lead = (c.second_pic_id - c.first_pic_id).dt.total_seconds() / 86400
    na = e[e.new_area == True]
    print(f"records {len(d)}; replayed alerts {len(e)}")
    print(f"flagged within 1 h {(e.upload_to_flag_h <= 1).sum()}, within 24 h {(e.upload_to_flag_h <= 24).sum()}")
    print(f"lead time over 2nd ID (days): median {lead.median():.1f}, IQR {lead.quantile(.25):.1f}-{lead.quantile(.75):.1f}")
    print(f"precision {e.ended_confirmed.mean():.2f}; new-area flags {len(na)}, confirmed {na.ended_confirmed.sum()}")
    figure(e)


if __name__ == "__main__":
    main()
