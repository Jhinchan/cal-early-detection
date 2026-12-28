"""
Serves the dashboard, the merged occurrence data, and receives public photo
submissions. Each submission is saved to submissions/pending/<id>/ and emailed
to the review team.

Environment variables (put them in a .env file or export them):
    REVIEW_EMAILS         comma-separated team addresses, e.g. a@x.org,b@x.org
    SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD, SMTP_FROM
    REFRESH_HOURS         re-pull GBIF/iNaturalist when data is older (default 24)
    TEAM_TOKEN            code field staff enter to log catches from the dashboard
"""
import hmac
import json
import os
import smtplib
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path

from flask import Flask, jsonify, request, send_from_directory
from PIL import Image

try:
    from pillow_heif import register_heif_opener
    register_heif_opener()  # lets Pillow read iPhone HEIC photos
except ImportError:
    pass

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

ROOT = Path(__file__).parent
DATA = ROOT / "data" / "occurrences.geojson"
PENDING = ROOT / "submissions" / "pending"
PROGRESS = ROOT / "data" / "team_progress.json"
ALLOWED = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp", "HEIF": ".heic", "MPO": ".jpg"}
MAX_FILES = 5
MAX_BYTES = 15 * 1024 * 1024
REFRESH_HOURS = float(os.getenv("REFRESH_HOURS", 24))

app = Flask(__name__, static_folder="static")

import alerts  # sighting alerts
alerts.init_app(app)

app.config["MAX_CONTENT_LENGTH"] = MAX_FILES * MAX_BYTES + 1024 * 1024
_refreshing = threading.Lock()
_progress_lock = threading.Lock()


# ------------------------------------------------------------- pages / data
@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/api/occurrences")
def occurrences():
    stale = not DATA.exists() or time.time() - DATA.stat().st_mtime > REFRESH_HOURS * 3600
    if stale:
        threading.Thread(target=refresh_data, daemon=True).start()
    if not DATA.exists():
        return jsonify({"type": "FeatureCollection", "features": [],
                        "metadata": {"status": "first download in progress"}}), 202
    return send_from_directory(DATA.parent, DATA.name, mimetype="application/geo+json")


def refresh_data():
    if not _refreshing.acquire(blocking=False):
        return  # a refresh is already running
    try:
        subprocess.run([sys.executable, str(ROOT / "fetch_occurrences.py")], check=True)
    except subprocess.CalledProcessError as e:
        app.logger.error("Data refresh failed: %s", e)
    finally:
        _refreshing.release()


# --------------------------------------------------------- team progress
@app.get("/api/progress")
def progress():
    if not PROGRESS.exists():
        return jsonify({"areas": [], "catches": []})
    return send_from_directory(PROGRESS.parent, PROGRESS.name, mimetype="application/json")


@app.post("/api/progress/catches")
def add_catch():
    token = os.getenv("TEAM_TOKEN", "")
    given = request.headers.get("X-Team-Token", "")
    if not token or not hmac.compare_digest(token, given):
        return jsonify(error="That team code isn't right."), 401

    body = request.get_json(silent=True) or {}
    try:
        date = datetime.strptime(body.get("date", ""), "%Y-%m-%d").date().isoformat()
    except ValueError:
        return jsonify(error="Enter the catch date."), 400
    counts = {}
    for k in ("piceifrons", "other_identified", "unidentified"):
        try:
            counts[k] = int(body.get(k, 0))
        except (TypeError, ValueError):
            counts[k] = -1
        if counts[k] < 0:
            return jsonify(error="Counts must be whole numbers of 0 or more."), 400

    with _progress_lock:
        data = json.loads(PROGRESS.read_text()) if PROGRESS.exists() else {"areas": [], "catches": []}
        if body.get("area_id") not in {a["id"] for a in data["areas"]}:
            return jsonify(error="Choose a search area."), 400
        entry = {
            "id": uuid.uuid4().hex[:10],
            "date": date,
            "area_id": body["area_id"],
            **counts,
            "crew": str(body.get("crew", ""))[:120],
            "notes": str(body.get("notes", ""))[:1000],
            "logged": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        data["catches"].append(entry)
        tmp = PROGRESS.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2))
        tmp.replace(PROGRESS)  # atomic swap so a crash never leaves a half-written file
    return jsonify(entry), 201


# --------------------------------------------------------------- uploads
@app.post("/api/submissions")
def submit():
    files = [f for f in request.files.getlist("photos") if f.filename]
    if not files:
        return jsonify(error="Add at least one photo."), 400
    if len(files) > MAX_FILES:
        return jsonify(error=f"Send up to {MAX_FILES} photos at a time."), 400
    if request.form.get("consent") != "yes":
        return jsonify(error="Confirm you took these photos and agree to share them."), 400

    sub_id = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    folder = PENDING / sub_id
    folder.mkdir(parents=True)

    saved = []
    for i, f in enumerate(files, 1):
        blob = f.read()
        if len(blob) > MAX_BYTES:
            return reject(folder, f"{f.filename} is larger than 15 MB.")
        try:
            from io import BytesIO
            img = Image.open(BytesIO(blob))
            img.verify()  # confirms it is a real image, not a renamed file
            ext = ALLOWED.get(img.format)
        except Exception:
            ext = None
        if not ext:
            return reject(folder, f"{f.filename} isn't a JPEG, PNG, WebP or HEIC photo.")
        name = f"photo-{i}{ext}"
        (folder / name).write_bytes(blob)
        saved.append(name)

    meta = {
        "id": sub_id,
        "status": "pending",
        "received": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "name": request.form.get("name", "").strip()[:120],
        "email": request.form.get("email", "").strip()[:200],
        "observed_on": request.form.get("observed_on", ""),
        "lat": to_float(request.form.get("lat")),
        "lng": to_float(request.form.get("lng")),
        "stage": request.form.get("stage", ""),
        "count": request.form.get("count", ""),
        "notes": request.form.get("notes", "").strip()[:2000],
        "photos": saved,
        "ip": request.headers.get("X-Forwarded-For", request.remote_addr),
    }
    (folder / "submission.json").write_text(json.dumps(meta, indent=2))
    threading.Thread(target=notify_team, args=(folder, meta), daemon=True).start()
    return jsonify(id=sub_id, status="pending"), 201


def reject(folder, msg):
    for p in folder.iterdir():
        p.unlink()
    folder.rmdir()
    return jsonify(error=msg), 400


def to_float(v):
    try:
        return round(float(v), 6)
    except (TypeError, ValueError):
        return None


def notify_team(folder, meta):
    recipients = [e.strip() for e in os.getenv("REVIEW_EMAILS", "").split(",") if e.strip()]
    host = os.getenv("SMTP_HOST")
    if not recipients or not host:
        app.logger.warning("Email not configured; submission %s saved only to disk", meta["id"])
        return

    msg = EmailMessage()
    msg["Subject"] = f"New locust photo submission {meta['id']}"
    msg["From"] = os.getenv("SMTP_FROM", os.getenv("SMTP_USER", ""))
    msg["To"] = ", ".join(recipients)
    if meta["email"]:
        msg["Reply-To"] = meta["email"]
    where = (f"https://maps.google.com/?q={meta['lat']},{meta['lng']}"
             if meta["lat"] is not None else "not given")
    msg.set_content(
        f"Submission: {meta['id']}\n"
        f"From: {meta['name'] or 'anonymous'} <{meta['email'] or 'no email'}>\n"
        f"Observed on: {meta['observed_on'] or 'not given'}\n"
        f"Location: {where}\n"
        f"Life stage: {meta['stage'] or 'not given'}   Approx. count: {meta['count'] or 'not given'}\n\n"
        f"Notes:\n{meta['notes'] or '(none)'}\n\n"
        f"Files are stored on the server in {folder}\n"
    )
    for name in meta["photos"]:
        data = (folder / name).read_bytes()
        sub = "jpeg" if name.endswith(".jpg") else name.rsplit(".", 1)[1]
        msg.add_attachment(data, maintype="image", subtype=sub, filename=name)

    with smtplib.SMTP(host, int(os.getenv("SMTP_PORT", 587))) as s:
        s.starttls()
        if os.getenv("SMTP_USER"):
            s.login(os.getenv("SMTP_USER"), os.getenv("SMTP_PASSWORD", ""))
        s.send_message(msg)


@app.errorhandler(413)
def too_large(_):
    return jsonify(error="That upload is too large. Send up to 5 photos, 15 MB each."), 413


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", 8000)), debug=False)
