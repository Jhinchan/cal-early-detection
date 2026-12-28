# Early Detection of the Central American Locust

An open, low-cost alert system for the Central American locust (*Schistocerca piceifrons*) at the United States–Mexico border.

Every 15 minutes the system asks iNaturalist for any observation in the United States or the six Mexican border states (Baja California, Sonora, Chihuahua, Coahuila, Nuevo León, Tamaulipas) that **anyone** has identified as *S. piceifrons*. It then:

1. classifies each record as **confirmed**, **unconfirmed**, **suggested** or **casual**;
2. flags records more than **50 km** from all earlier records as a possible new area;
3. emails double-opt-in subscribers the photo, coordinates and accuracy, date and time, observer and a link, and sends a follow-up if the record is later confirmed;
4. shows all iNaturalist and GBIF records on a public map.

Reading iNaturalist and GBIF needs no API key. The whole system runs on one computer.

## Repository layout

| Path | What it is |
|---|---|
| `app/server.py` | Flask web server: map, occurrence data, photo uploads for team review |
| `app/alerts.py`, `app/alerts.js` | Alert engine, email subscriptions and the alerts panel |
| `app/fetch_occurrences.py` | Pulls GBIF and iNaturalist occurrences for the map |
| `app/static/index.html` | The map page |
| `app/.env.example` | Every setting, with placeholders |
| `evaluation/evaluate.py` | Baseline and retrospective evaluation (paper results) |
| `evaluation/results/` | Data and figure from the 27 December 2026 query |

## Run it

```bash
cd app
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env      # then edit .env
bash start.sh             # serves on http://localhost:8000
```

The first poll records existing records as a baseline and sends no email. To change the target, edit the taxon id (256419) and place ids in `alerts.py`.

**Keep `.env` private.** It holds your email password and team code, and `.gitignore` keeps it out of the repository.

## Reproduce the evaluation

```bash
pip install requests pandas numpy matplotlib
python evaluation/evaluate.py
```

The numbers will change as iNaturalist records change. The files in `evaluation/results/` are from the 27 December 2026 query: 40 records, 38 replayed alerts, 21 flagged within 1 hour of upload, a median lead of 0.5 days over a second identification, and a precision of 14/38 (14/24 in Mexico, 0/14 in the US).

## Cite

See `CITATION.cff`. The archived release DOI is on the Zenodo badge once it has been minted.

## Licence

MIT. Occurrence data belong to iNaturalist and GBIF contributors under their own licences.
