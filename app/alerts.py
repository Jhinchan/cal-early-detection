"""
Early Detection of the Central American Locust sighting alerts.

Watches iNaturalist for the Central American locust (Schistocerca piceifrons)
anywhere in the United States and in Mexico's six border states, and emails
everyone who signed up when a new report appears, with location, time, ID
status, photo and links. Unconfirmed reports are included, clearly labelled,
for subscribers who opt in; when one later reaches research grade a
"now confirmed" follow-up goes out.

Plugs into the existing Flask app with two lines in server.py:
    import alerts
    alerts.init_app(app)

Email settings, in .env (Gmail: create an App Password under Google Account >
Security > 2-Step Verification > App passwords):
    SMTP_HOST=smtp.gmail.com
    SMTP_PORT=587
    SMTP_USER=you@gmail.com
    SMTP_PASS=the-16-letter-app-password
    ALERT_FROM_NAME=Early Detection of the Central American Locust          (optional)
    PUBLIC_URL=https://your-site.ts.net    (optional; links in emails)
    ALERT_ADMIN_EMAIL=you@gmail.com        (optional; gets a copy of every alert)
    ALERT_POLL_MINUTES=15                  (optional)

Command line, from the app folder:
    .venv/bin/python alerts.py status          what it's watching, subscribers, email set-up
    .venv/bin/python alerts.py poll            check iNaturalist once now
    .venv/bin/python alerts.py test EMAIL      send a sample alert to EMAIL
    .venv/bin/python alerts.py subscribers     list subscribers
"""
import html
import json
import math
import os
import re
import secrets
import smtplib
import sqlite3
import ssl
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent


def _load_env():
    """Read .env next to this file without overriding real environment variables."""
    f = HERE / ".env"
    if not f.exists():
        return
    for line in f.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        os.environ.setdefault(k, v)


_load_env()
# reuse the review-email settings Early Detection of the Central American Locust already has
os.environ.setdefault("SMTP_PASS", os.getenv("SMTP_PASSWORD", ""))
os.environ.setdefault("ALERT_FROM", os.getenv("SMTP_FROM", ""))

STORE = Path(os.getenv("DATA_DIR") or HERE)
DB_PATH = STORE / "data" / "alerts.db"
OCCURRENCES = STORE / "data" / "occurrences.geojson"
ZONE_CACHE = STORE / "data" / "alert_zone.geojson"

TAXON_ID = 256419                     # Schistocerca piceifrons on iNaturalist
TAXON_NAME = "Schistocerca piceifrons"
COMMON_NAME = "Central American locust"
US_PLACE = 1
BORDER_STATES = {                     # iNaturalist place ids
    8501: "Baja California", 6794: "Sonora", 11165: "Chihuahua",
    6935: "Coahuila", 11169: "Nuevo León", 7443: "Tamaulipas",
}
ZONE = {US_PLACE: "United States", **BORDER_STATES}
NEW_AREA_KM = 50                      # farther than this from any earlier record = new area
POLL_MINUTES = float(os.getenv("ALERT_POLL_MINUTES", 15))
API = "https://api.inaturalist.org/v1"
UA = "LocustWatchAlerts/1.0 (+locust watch sighting alerts)"

_http = requests.Session()
_http.headers["User-Agent"] = UA
_started = False
_poll_lock = threading.Lock()
_signup_hits = {}                     # ip -> [timestamps]
log = print


# --------------------------------------------------------------------------- storage
def db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.executescript("""
        create table if not exists subscribers (
            email text primary key, token text unique not null,
            confirmed integer default 0, include_unconfirmed integer default 1,
            area text default 'all', created text, confirmed_at text);
        create table if not exists seen (
            obs_id integer primary key, status text, alerted_status text,
            lat real, lon real, observed_on text, place text, first_seen text);
        create table if not exists alerts (
            id integer primary key autoincrement, obs_id integer, kind text, status text,
            region text, created text, recipients integer, summary text);
        create table if not exists meta (key text primary key, value text);
    """)
    return con


def meta_get(key, default=None):
    with db() as con:
        row = con.execute("select value from meta where key=?", (key,)).fetchone()
    return row["value"] if row else default


def meta_set(key, value):
    with db() as con:
        con.execute("insert or replace into meta values (?,?)", (key, str(value)))


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --------------------------------------------------------------------------- iNaturalist
def _get(path, params, retries=3):
    for i in range(retries):
        try:
            r = _http.get(f"{API}/{path}", params=params, timeout=60)
            if r.status_code == 429:
                time.sleep(30 * (i + 1))
                continue
            r.raise_for_status()
            return r.json()
        except requests.RequestException:
            if i == retries - 1:
                raise
            time.sleep(5 * (i + 1))


def fetch_watch(updated_since=None):
    """Every observation in the watch zone that anyone has identified as the target species."""
    params = {"ident_taxon_id": TAXON_ID, "place_id": ",".join(map(str, ZONE)),
              "per_page": 200, "order": "asc", "order_by": "id"}
    if updated_since:
        params["updated_since"] = updated_since
    out, id_above = [], 0
    while True:
        page = _get("observations", {**params, "id_above": id_above})
        res = page.get("results", [])
        out += res
        if len(res) < 200:
            return out
        id_above = res[-1]["id"]
        time.sleep(1.1)              # iNaturalist asks for about one request a second


def classify(obs):
    """(status, label) for the ID situation, or None if no current ID says it's the target."""
    taxon = obs.get("taxon") or {}
    current = [i for i in obs.get("identifications", [])
               if i.get("current") and (i.get("taxon") or {}).get("id") == TAXON_ID]
    is_target = taxon.get("id") == TAXON_ID
    if not is_target and not current:
        return None
    q = obs.get("quality_grade")
    if is_target and q == "research":
        return "confirmed", "Confirmed: iNaturalist research grade"
    if is_target and q == "needs_id":
        n = len(current)
        return "unconfirmed", (f"Unconfirmed: identified as {COMMON_NAME} by {n} "
                               f"{'person' if n == 1 else 'people'}, awaiting more opinions")
    if is_target:
        return "casual", "Unconfirmed: casual record (may be captive, or missing date, location or photo)"
    other = taxon.get("name") or "unknown"
    n = len(current)
    return "suggested", (f"Unconfirmed: {n} identifier{'s' if n != 1 else ''} suggest{'s' if n == 1 else ''} "
                         f"{COMMON_NAME}; the current community ID is {other}")


def region_of(obs):
    ids = set(obs.get("place_ids") or [])
    for pid, name in BORDER_STATES.items():
        if pid in ids:
            return name, "border"
    if US_PLACE in ids:
        guess = obs.get("place_guess") or ""
        m = re.search(r",\s*([A-Z]{2}),\s*US\b", guess)
        return (f"United States ({m.group(1)})" if m else "United States"), "us"
    return "Watch zone", "border"


def latlon(obs):
    c = (obs.get("geojson") or {}).get("coordinates")
    return (c[1], c[0]) if c else (None, None)


def haversine(a, b):
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def nearest_prior(obs):
    """Closest other known record (watch zone + the dashboard's occurrence file)."""
    lat, lon = latlon(obs)
    if lat is None:
        return None
    pts = []
    with db() as con:
        for r in con.execute("select obs_id, lat, lon, observed_on, place from seen where lat is not null"):
            if r["obs_id"] != obs["id"]:
                pts.append((r["lat"], r["lon"], r["observed_on"], r["place"]))
    try:
        for f in json.loads(OCCURRENCES.read_text()).get("features", []):
            p = f.get("properties", {})
            if p.get("id") == f"inat-{obs['id']}":
                continue
            x, y = f["geometry"]["coordinates"]
            pts.append((y, x, p.get("date"), p.get("place") or p.get("country")))
    except (OSError, ValueError, KeyError, TypeError):
        pass
    best = None
    for y, x, d, pl in pts:
        km = haversine((lat, lon), (y, x))
        if best is None or km < best["km"]:
            best = {"km": km, "date": d, "place": pl}
    return best


def photo_url(obs, size="medium"):
    ph = obs.get("photos") or []
    return ph[0]["url"].replace("square", size) if ph else None


def nice_time(obs):
    t = obs.get("time_observed_at")
    if t:
        try:
            dt = datetime.fromisoformat(t)
            off = dt.strftime("%z")
            return dt.strftime("%b %-d, %Y, %-I:%M %p") + (f" (UTC{off[:3]}:{off[3:]})" if off else "")
        except ValueError:
            pass
    return obs.get("observed_on") or "date not given"


def record_of(obs):
    """Everything an alert needs, as plain data."""
    status, label = classify(obs) or ("unknown", "")
    lat, lon = latlon(obs)
    region, kind = region_of(obs)
    near = nearest_prior(obs)
    acc = obs.get("positional_accuracy")
    loc_note = ("Exact spot hidden by iNaturalist (true location is within about 20 km)"
                if obs.get("obscured") else (f"Accurate to about {acc} m" if acc else "Accuracy not given"))
    return {
        "obs_id": obs["id"], "status": status, "label": label, "region": region, "region_kind": kind,
        "place": obs.get("place_guess") or region, "lat": lat, "lon": lon, "obscured": bool(obs.get("obscured")),
        "loc_note": loc_note, "observed": nice_time(obs), "observed_on": obs.get("observed_on"),
        "reported": (obs.get("created_at") or "")[:10], "observer": (obs.get("user") or {}).get("login"),
        "current_id": (obs.get("taxon") or {}).get("name"), "photo": photo_url(obs),
        "url": obs.get("uri") or f"https://www.inaturalist.org/observations/{obs['id']}",
        "description": (obs.get("description") or "").strip()[:400],
        "near_km": round(near["km"]) if near else None, "near_date": near and near["date"],
        "near_place": near and near["place"],
        "new_area": bool(near is None or near["km"] > NEW_AREA_KM),
    }


# --------------------------------------------------------------------------- email
def smtp_ready():
    return bool(os.getenv("SMTP_USER") and os.getenv("SMTP_PASS"))


def public_url():
    return (os.getenv("PUBLIC_URL") or meta_get("public_url") or "").rstrip("/")


def send_mail(to, subject, text, html_body, unsubscribe_url=None):
    if not smtp_ready():
        raise RuntimeError("Email isn't set up yet: add SMTP_USER and SMTP_PASS to .env")
    msg = EmailMessage()
    sender = os.getenv("ALERT_FROM") or os.getenv("SMTP_USER")
    msg["From"] = formataddr((os.getenv("ALERT_FROM_NAME", "Early Detection of the Central American Locust"), sender))
    msg["To"] = to
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain="locustwatch.local")
    if unsubscribe_url:
        msg["List-Unsubscribe"] = f"<{unsubscribe_url}>"
        msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    msg.set_content(text)
    msg.add_alternative(html_body, subtype="html")
    host, port = os.getenv("SMTP_HOST", "smtp.gmail.com"), int(os.getenv("SMTP_PORT", 587))
    ctx = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, context=ctx, timeout=30) as s:
            s.login(os.getenv("SMTP_USER"), os.getenv("SMTP_PASS"))
            s.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=30) as s:
            if os.getenv("SMTP_TLS", "1") != "0":
                s.starttls(context=ctx)
            s.login(os.getenv("SMTP_USER"), os.getenv("SMTP_PASS"))
            s.send_message(msg)


E = html.escape
BRAND = "#5A6B2A"      # olive
ALARM = "#B3261E"


def _shell(inner, footer=""):
    return f"""<!doctype html><html><body style="margin:0;background:#F4F1E8;font-family:Arial,Helvetica,sans-serif;color:#1F2418">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#F4F1E8;padding:20px 0">
<tr><td align="center"><table role="presentation" width="600" cellpadding="0" cellspacing="0" style="max-width:600px;width:100%;background:#fff;border-radius:6px;overflow:hidden">
<tr><td style="background:{BRAND};color:#fff;padding:14px 22px;font-size:15px;letter-spacing:.5px;text-transform:uppercase;font-weight:bold">Early Detection of the Central American Locust</td></tr>
{inner}
<tr><td style="padding:16px 22px;border-top:1px solid #E3DFD2;font-size:12px;color:#6B6F60;line-height:1.5">{footer}</td></tr>
</table></td></tr></table></body></html>"""


def alert_email(rec, kind, sub_token=None):
    """(subject, text, html) for one alert. kind is 'new', 'confirmed' or 'test'."""
    base = public_url()
    is_us = rec["region_kind"] == "us"
    unconfirmed = rec["status"] != "confirmed"
    if kind == "confirmed":
        head = "Earlier sighting now confirmed"
    elif is_us:
        head = "Sighting in the United States"
    else:
        head = "Early warning: sighting near the US border"
    subject = (f"{'[TEST] ' if kind == 'test' else ''}{'CONFIRMED: ' if kind == 'confirmed' else ''}"
               f"{COMMON_NAME} reported in {rec['region']}"
               f"{' (unconfirmed)' if unconfirmed and kind != 'confirmed' else ''}"
               f"{' - new area' if rec['new_area'] and kind != 'confirmed' else ''}")
    map_link = f"{base}/?alert={rec['obs_id']}" if base else None
    gmaps = f"https://www.google.com/maps?q={rec['lat']},{rec['lon']}" if rec["lat"] is not None else None
    if rec["near_km"] is None:
        near = "No earlier record of this species on file nearby."
    else:
        near = (f"{rec['near_km']:,} km from the nearest earlier record"
                f"{' (' + E(str(rec['near_place'])) + ')' if rec['near_place'] else ''}"
                f"{', ' + E(str(rec['near_date'])) if rec['near_date'] else ''}.")
    rows = [("Status", rec["label"]), ("Where", rec["place"]),
            ("Coordinates", f"{rec['lat']:.4f}, {rec['lon']:.4f} · {rec['loc_note']}" if rec["lat"] is not None else "Not given"),
            ("Seen", rec["observed"]), ("Reported to iNaturalist", rec["reported"]),
            ("Observer", rec["observer"] or "unknown"), ("Distance", near)]
    if rec["description"]:
        rows.append(("Observer's notes", rec["description"]))
    color = ALARM if (is_us or kind == "confirmed") else "#9A6A00"
    badge = ""
    if rec["new_area"] and kind != "confirmed":
        badge = (f'<span style="display:inline-block;background:{ALARM};color:#fff;font-size:12px;'
                 f'font-weight:bold;padding:3px 8px;border-radius:3px;margin-left:6px">NEW AREA</span>')
    photo = (f'<tr><td><a href="{E(rec["url"])}"><img src="{E(rec["photo"])}" width="600" '
             f'style="display:block;width:100%;max-height:420px;object-fit:cover" alt="Photo from the observation"></a></td></tr>'
             if rec["photo"] else "")
    table = "".join(
        f'<tr><td style="padding:7px 0;color:#6B6F60;font-size:13px;width:150px;vertical-align:top">{E(k)}</td>'
        f'<td style="padding:7px 0;font-size:14px;vertical-align:top">{v if k == "Distance" else E(str(v))}</td></tr>'
        for k, v in rows)
    btn = lambda href, label, bg: (f'<a href="{E(href)}" style="display:inline-block;background:{bg};color:#fff;'
                                   f'text-decoration:none;padding:10px 16px;border-radius:4px;font-size:14px;'
                                   f'font-weight:bold;margin:0 8px 8px 0">{label}</a>')
    buttons = btn(rec["url"], "Open on iNaturalist", BRAND)
    if map_link:
        buttons += btn(map_link, "See it on the map", "#2F3A1A")
    if gmaps:
        buttons += btn(gmaps, "Google Maps", "#6B6F60")
    caution = ("<p style='font-size:13px;color:#6B6F60;margin:12px 0 0'>Unconfirmed reports can be misidentified. "
               "Treat this as a heads-up, not a confirmed detection, until it reaches research grade.</p>"
               if unconfirmed else "")
    inner = f"""
<tr><td style="padding:20px 22px 8px"><div style="font-size:13px;font-weight:bold;color:{color};text-transform:uppercase;letter-spacing:.6px">{head}{badge}</div>
<div style="font-size:22px;font-weight:bold;margin-top:6px">{E(COMMON_NAME)} <span style="font-weight:normal;font-style:italic;color:#6B6F60;font-size:16px">{E(TAXON_NAME)}</span></div>
<div style="font-size:15px;margin-top:4px">{E(rec['region'])}</div></td></tr>
{photo}
<tr><td style="padding:12px 22px"><table role="presentation" width="100%" cellpadding="0" cellspacing="0">{table}</table>{caution}</td></tr>
<tr><td style="padding:4px 22px 16px">{buttons}</td></tr>"""
    unsub = f"{base}/alerts/manage?t={sub_token}" if base and sub_token else None
    footer = ("You get this because you signed up for Early Detection of the Central American Locust sighting alerts (US and Mexican border states). "
              "Data from iNaturalist observers." + (f' <a href="{E(unsub)}" style="color:#6B6F60">Change settings or unsubscribe</a>.' if unsub else ""))
    text = "\n".join([f"{head.upper()}", f"{COMMON_NAME} ({TAXON_NAME}) - {rec['region']}",
                      *(f"{k}: {re.sub('<[^>]+>', '', str(v))}" for k, v in rows), "",
                      f"iNaturalist: {rec['url']}", *( [f"Map: {map_link}"] if map_link else []),
                      *([f"Google Maps: {gmaps}"] if gmaps else []), "",
                      *(["Unconfirmed reports can be misidentified."] if unconfirmed else []),
                      *([f"Change settings or unsubscribe: {unsub}"] if unsub else [])])
    return subject, text, _shell(inner, footer)


def deliver(rec, kind):
    """Email every confirmed subscriber who wants this alert. Returns how many were sent."""
    with db() as con:
        subs = con.execute("select * from subscribers where confirmed=1").fetchall()
    sent = 0
    for s in subs:
        if rec["status"] != "confirmed" and not s["include_unconfirmed"]:
            continue
        if s["area"] == "us" and rec["region_kind"] != "us":
            continue
        # someone on "confirmed only" who never got the first alert gets the confirmation as a new alert
        k = kind
        if kind == "confirmed" and not s["include_unconfirmed"]:
            k = "new"
        subject, text, body = alert_email(rec, k, s["token"])
        base = public_url()
        try:
            send_mail(s["email"], subject, text, body,
                      f"{base}/alerts/unsubscribe?t={s['token']}" if base else None)
            sent += 1
        except Exception as e:                                    # keep going for the others
            log(f"[alerts] email to {s['email']} failed: {e}")
        time.sleep(0.5)
    admin = os.getenv("ALERT_ADMIN_EMAIL")
    if admin and smtp_ready():
        subject, text, body = alert_email(rec, kind)
        try:
            send_mail(admin, "[admin copy] " + subject, text, body)
        except Exception as e:
            log(f"[alerts] admin copy failed: {e}")
    return sent


# --------------------------------------------------------------------------- polling
def _remember(con, obs, status, alerted_status):
    lat, lon = latlon(obs)
    con.execute("""insert into seen (obs_id, status, alerted_status, lat, lon, observed_on, place, first_seen)
                   values (?,?,?,?,?,?,?,?)
                   on conflict(obs_id) do update set status=excluded.status,
                   alerted_status=coalesce(excluded.alerted_status, seen.alerted_status),
                   lat=excluded.lat, lon=excluded.lon""",
                (obs["id"], status, alerted_status, lat, lon, obs.get("observed_on"),
                 obs.get("place_guess"), now_iso()))


def poll_once():
    """Check iNaturalist and send alerts. The first run only records what already exists."""
    if not _poll_lock.acquire(blocking=False):
        return {"skipped": "a check is already running"}
    try:
        started = datetime.now(timezone.utc)
        baseline = meta_get("baseline_done") != "1"
        last = meta_get("last_poll")
        since = None
        if not baseline and last:
            since = (datetime.fromisoformat(last) - timedelta(hours=2)).isoformat(timespec="seconds")
        results = fetch_watch(since)
        new, upgraded = [], []
        for obs in results:
            c = classify(obs)
            with db() as con:
                prev = con.execute("select * from seen where obs_id=?", (obs["id"],)).fetchone()
            if c is None:
                if prev:
                    with db() as con:
                        con.execute("update seen set status='withdrawn' where obs_id=?", (obs["id"],))
                continue
            status = c[0]
            if baseline:
                with db() as con:
                    _remember(con, obs, status, status)
                continue
            if prev is None or prev["alerted_status"] in (None, "withdrawn"):
                rec = record_of(obs)                      # before remembering, so distance ignores itself
                with db() as con:
                    _remember(con, obs, status, status)
                new.append(rec)
            elif status == "confirmed" and prev["alerted_status"] != "confirmed":
                rec = record_of(obs)
                with db() as con:
                    _remember(con, obs, status, "confirmed")
                upgraded.append(rec)
            else:
                with db() as con:
                    _remember(con, obs, status, None)
        for rec, kind in [(r, "new") for r in new] + [(r, "confirmed") for r in upgraded]:
            n = deliver(rec, kind) if smtp_ready() else 0
            with db() as con:
                con.execute("insert into alerts (obs_id, kind, status, region, created, recipients, summary) values (?,?,?,?,?,?,?)",
                            (rec["obs_id"], kind, rec["status"], rec["region"], now_iso(), n, json.dumps(rec)))
            log(f"[alerts] {kind} alert for observation {rec['obs_id']} in {rec['region']}: {n} emails")
        meta_set("last_poll", started.isoformat(timespec="seconds"))
        if baseline:
            meta_set("baseline_done", "1")
            log(f"[alerts] baseline recorded: {len(results)} existing observations, no emails sent")
        return {"checked": len(results), "new": len(new), "confirmed": len(upgraded), "baseline": baseline}
    finally:
        _poll_lock.release()


def _loop():
    time.sleep(20)
    while True:
        try:
            poll_once()
        except Exception as e:
            log(f"[alerts] check failed: {e}")
            meta_set("last_error", f"{now_iso()} {e}")
        time.sleep(POLL_MINUTES * 60)


# --------------------------------------------------------------------------- subscriptions
EMAIL_RE = re.compile(r"^[^@\s<>\"',;]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,}$")


def subscribe(email, include_unconfirmed=True, area="all", ip="?", base=None):
    email = (email or "").strip().lower()
    if not EMAIL_RE.match(email) or len(email) > 254:
        return 400, "That doesn't look like an email address."
    hits = [t for t in _signup_hits.get(ip, []) if t > time.time() - 3600]
    if len(hits) >= 5:
        return 429, "Too many sign-ups from this connection. Try again in an hour."
    _signup_hits[ip] = hits + [time.time()]
    if base and not os.getenv("PUBLIC_URL"):
        meta_set("public_url", base.rstrip("/"))
    if not smtp_ready():
        return 503, "Email alerts aren't switched on yet. Please try again later."
    area = "us" if area == "us" else "all"
    with db() as con:
        row = con.execute("select * from subscribers where email=?", (email,)).fetchone()
        if row and row["confirmed"]:
            token = row["token"]
        else:
            token = row["token"] if row else secrets.token_urlsafe(24)
            con.execute("""insert into subscribers (email, token, confirmed, include_unconfirmed, area, created)
                           values (?,?,0,?,?,?) on conflict(email) do update set
                           include_unconfirmed=excluded.include_unconfirmed, area=excluded.area""",
                        (email, token, int(bool(include_unconfirmed)), area, now_iso()))
    b = public_url()
    if row and row["confirmed"]:
        subject = "You're already signed up for Early Detection of the Central American Locust alerts"
        link = f"{b}/alerts/manage?t={token}"
        line = "This address already gets Early Detection of the Central American Locust sighting alerts. To change what you get, or to stop them:"
        button = "Manage my alerts"
    else:
        subject = "Confirm your Early Detection of the Central American Locust sighting alerts"
        link = f"{b}/alerts/confirm?t={token}"
        line = ("Please confirm you want an email whenever the Central American locust is reported in the "
                "United States" + ("" if area == "us" else " or in Mexico's border states") + ".")
        button = "Confirm my sign-up"
    inner = f"""<tr><td style="padding:22px"><p style="font-size:16px;margin:0 0 16px">{E(line)}</p>
<a href="{E(link)}" style="display:inline-block;background:{BRAND};color:#fff;text-decoration:none;padding:12px 18px;border-radius:4px;font-weight:bold">{button}</a>
<p style="font-size:13px;color:#6B6F60;margin:18px 0 0">If you didn't ask for this, ignore this email and nothing will be sent.</p></td></tr>"""
    try:
        send_mail(email, subject, f"{line}\n\n{link}\n\nIf you didn't ask for this, ignore this email.",
                  _shell(inner, "Early Detection of the Central American Locust sighting alerts"))
    except Exception as e:
        log(f"[alerts] confirmation email to {email} failed: {e}")
        return 502, "We couldn't send the confirmation email. Please try again later."
    return 200, "Check your inbox for a confirmation link."


def _sub_by_token(token):
    if not token:
        return None
    with db() as con:
        return con.execute("select * from subscribers where token=?", (token,)).fetchone()


def status():
    with db() as con:
        subs = con.execute("select count(*) n, sum(confirmed) c from subscribers").fetchone()
        watched = con.execute("select count(*) n from seen where status!='withdrawn'").fetchone()["n"]
        last_alert = con.execute("select created from alerts order by id desc limit 1").fetchone()
    return {"watching": "United States + " + ", ".join(BORDER_STATES.values()),
            "records_in_zone": watched, "last_check": meta_get("last_poll"),
            "check_every_minutes": POLL_MINUTES, "email_ready": smtp_ready(),
            "subscribers": subs["c"] or 0, "pending": (subs["n"] or 0) - (subs["c"] or 0),
            "last_alert": last_alert["created"] if last_alert else None,
            "last_error": meta_get("last_error")}


def recent(limit=30):
    """Recent alert records plus every current record in the zone, for the map."""
    with db() as con:
        rows = con.execute("select kind, created, summary from alerts order by id desc limit ?", (limit,)).fetchall()
        seen = con.execute("select obs_id, status, lat, lon, observed_on, place from seen "
                           "where status!='withdrawn' and lat is not null").fetchall()
    alerts = []
    for r in rows:
        s = json.loads(r["summary"])
        s.update(kind=r["kind"], alerted=r["created"])
        alerts.append(s)
    return {"alerts": alerts, "zone_records": [dict(x) for x in seen]}


def zone_geojson():
    """Outlines of the six border states (cached from iNaturalist)."""
    if ZONE_CACHE.exists():
        return json.loads(ZONE_CACHE.read_text())
    data = _get("places/" + ",".join(map(str, BORDER_STATES)), {})
    fc = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"name": p["name"]}, "geometry": p["geometry_geojson"]}
        for p in data.get("results", []) if p.get("geometry_geojson")]}
    ZONE_CACHE.parent.mkdir(parents=True, exist_ok=True)
    ZONE_CACHE.write_text(json.dumps(fc))
    return fc


# --------------------------------------------------------------------------- web
def _page(title, body):
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{E(title)} · Early Detection of the Central American Locust</title>
<style>body{{margin:0;font-family:"Public Sans",Arial,sans-serif;background:#F4F1E8;color:#1F2418}}
main{{max-width:520px;margin:8vh auto;background:#fff;border-radius:8px;padding:28px 26px;box-shadow:0 2px 14px rgba(0,0,0,.06)}}
h1{{font-family:"Barlow Condensed",Arial,sans-serif;font-size:30px;margin:0 0 10px}} p{{line-height:1.5}}
label{{display:block;margin:10px 0}} button,.btn{{font:inherit;background:{BRAND};color:#fff;border:0;border-radius:4px;padding:10px 16px;cursor:pointer;text-decoration:none;display:inline-block}}
button.ghost{{background:none;color:{ALARM};text-decoration:underline;padding:10px 0}} small{{color:#6B6F60}}</style></head>
<body><main>{body}</main></body></html>"""


def init_app(app):
    """Add the alert routes to the Flask app and start the background checker."""
    global _started, log
    from flask import Blueprint, jsonify, request, Response, send_file

    log = lambda m: app.logger.warning(m)        # noqa: E731
    bp = Blueprint("locust_alerts", __name__)

    def client_ip():
        return (request.headers.get("X-Forwarded-For") or request.remote_addr or "?").split(",")[0].strip()

    def site_base():
        host = request.headers.get("X-Forwarded-Host") or request.host
        proto = "https" if host.endswith(".ts.net") else request.headers.get("X-Forwarded-Proto", request.scheme)
        return f"{proto}://{host}"

    @bp.post("/api/alerts/subscribe")
    def api_subscribe():
        d = request.get_json(silent=True) or request.form
        code, msg = subscribe(d.get("email"), str(d.get("unconfirmed", "true")).lower() in ("1", "true", "on", "yes"),
                              d.get("area", "all"), client_ip(), site_base())
        return jsonify(ok=code == 200, message=msg), code

    @bp.get("/alerts/confirm")
    def confirm():
        s = _sub_by_token(request.args.get("t"))
        if not s:
            return Response(_page("Link expired", "<h1>That link didn't work</h1><p>Sign up again from the map.</p>"), 404)
        with db() as con:
            con.execute("update subscribers set confirmed=1, confirmed_at=? where token=?", (now_iso(), s["token"]))
        where = "the United States" + ("" if s["area"] == "us" else " or Mexico's border states")
        what = "all reports, including unconfirmed ones" if s["include_unconfirmed"] else "confirmed reports only"
        return Response(_page("You're signed up", f"""<h1>You're signed up</h1>
<p>You'll get an email whenever the Central American locust is reported in {where}: {what}.</p>
<p><a class="btn" href="/">Back to the map</a></p>
<p><small><a href="/alerts/manage?t={E(s['token'])}">Change settings or unsubscribe</a></small></p>"""))

    @bp.route("/alerts/manage", methods=["GET", "POST"])
    def manage():
        s = _sub_by_token(request.values.get("t"))
        if not s:
            return Response(_page("Not found", "<h1>That link didn't work</h1><p>You may have already unsubscribed.</p>"), 404)
        note = ""
        if request.method == "POST":
            if request.form.get("action") == "unsubscribe":
                with db() as con:
                    con.execute("delete from subscribers where token=?", (s["token"],))
                return Response(_page("Unsubscribed", "<h1>You're unsubscribed</h1><p>No more alerts will be sent to "
                                      f"{E(s['email'])}.</p><p><a class='btn' href='/'>Back to the map</a></p>"))
            with db() as con:
                con.execute("update subscribers set include_unconfirmed=?, area=?, confirmed=1 where token=?",
                            (int(request.form.get("unconfirmed") == "on"),
                             "us" if request.form.get("area") == "us" else "all", s["token"]))
            s, note = _sub_by_token(s["token"]), "<p><strong>Saved.</strong></p>"
        chk = lambda c: "checked" if c else ""      # noqa: E731
        return Response(_page("Your alerts", f"""<h1>Your alerts</h1><p>{E(s['email'])}</p>{note}
<form method="post"><input type="hidden" name="t" value="{E(s['token'])}">
<label><input type="radio" name="area" value="all" {chk(s['area'] != 'us')}> United States and Mexico's border states</label>
<label><input type="radio" name="area" value="us" {chk(s['area'] == 'us')}> United States only</label>
<label><input type="checkbox" name="unconfirmed" {chk(s['include_unconfirmed'])}> Include unconfirmed reports (earlier warning, some will be misidentified)</label>
<p><button name="action" value="save">Save</button> &nbsp; <button class="ghost" name="action" value="unsubscribe">Unsubscribe</button></p></form>"""))

    @bp.route("/alerts/unsubscribe", methods=["GET", "POST"])
    def unsubscribe():
        s = _sub_by_token(request.values.get("t"))
        if request.method == "POST" and s:             # one-click unsubscribe from the mail app
            with db() as con:
                con.execute("delete from subscribers where token=?", (s["token"],))
            return Response("unsubscribed", 200)
        if not s:
            return Response(_page("Not found", "<h1>You're not subscribed</h1>"), 404)
        return manage()

    @bp.get("/api/alerts/status")
    def api_status():
        return jsonify(status())

    @bp.get("/api/alerts/recent")
    def api_recent():
        return jsonify(recent())

    @bp.get("/api/alerts/zone")
    def api_zone():
        try:
            return jsonify(zone_geojson())
        except Exception as e:
            return jsonify(error=str(e)), 502

    @bp.get("/alerts/alerts.js")
    def alerts_js():
        return send_file(HERE / "alerts.js", mimetype="application/javascript", max_age=300)

    app.register_blueprint(bp)
    if not _started and os.environ.get("WERKZEUG_RUN_MAIN") != "false":
        _started = True
        threading.Thread(target=_loop, daemon=True, name="locust-alerts").start()


# --------------------------------------------------------------------------- command line
def _sample_obs():
    res = _get("observations", {"taxon_id": TAXON_ID, "place_id": ",".join(map(str, ZONE)),
                                "photos": "true", "per_page": 1, "order_by": "observed_on"})["results"]
    if not res:
        res = _get("observations", {"taxon_id": TAXON_ID, "photos": "true", "per_page": 1})["results"]
    return res[0]


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "status":
        print(json.dumps(status(), indent=2))
    elif cmd == "poll":
        print(json.dumps(poll_once(), indent=2))
    elif cmd == "subscribers":
        with db() as c:
            for r in c.execute("select email, confirmed, include_unconfirmed, area, created from subscribers"):
                print(dict(r))
    elif cmd == "test" and len(sys.argv) > 2:
        rec = record_of(_sample_obs())
        subject, text, body = alert_email(rec, "test")
        send_mail(sys.argv[2], subject, text, body)
        print("Sent:", subject)
    elif cmd == "preview":                    # write a sample alert to alert_preview.html
        rec = record_of(_sample_obs())
        out = Path(sys.argv[2] if len(sys.argv) > 2 else "alert_preview.html")
        out.write_text(alert_email(rec, "new", "TOKEN")[2])
        print("Wrote", out)
    else:
        print(__doc__)
