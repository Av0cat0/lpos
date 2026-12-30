import math
import re
from datetime import datetime, timezone
from pathlib import Path

import requests
from flask import Flask, Response, g, jsonify, render_template, request

import cv
from db import connect

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024  # CV uploads

HEADERS = {"User-Agent": "JobRadar/1.0 (hitech company finder)"}
NOMINATIM = "https://nominatim.openstreetmap.org/search"
MAX_RADIUS_KM = 50
STATUSES = {"new", "checked", "not_relevant", "no_details", "no_jobs", "special"}


def db():
    """One SQLite connection per request (cheap; WAL lets the updater write meanwhile)."""
    if "db" not in g:
        g.db = connect()
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    con = g.pop("db", None)
    if con is not None:
        con.close()


def geocode(query):
    r = requests.get(
        NOMINATIM,
        params={"q": query, "format": "json", "countrycodes": "il", "limit": 1, "addressdetails": 1},
        headers=HEADERS,
        timeout=15,
    )
    r.raise_for_status()
    data = r.json()
    if not data:
        return None
    a = data[0].get("address", {})
    city = next((a[k] for k in ("city", "town", "village", "municipality", "hamlet") if a.get(k)), None)
    return float(data[0]["lat"]), float(data[0]["lon"]), data[0]["display_name"], city


def haversine_km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(a))


def find_companies(lat, lon, radius_km):
    # Cheap bounding box on the (lat, lon) index first, exact distance second.
    dlat = radius_km / 111.0
    dlon = radius_km / (111.0 * max(math.cos(math.radians(lat)), 0.01))
    found = []
    for r in db().execute(
        "SELECT * FROM v_company_location_flat WHERE lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?",
        (lat - dlat, lat + dlat, lon - dlon, lon + dlon),
    ):
        d = haversine_km(lat, lon, r["lat"], r["lon"])
        if d <= radius_km:
            c = dict(r)
            c["multinational"] = bool(c["multinational"])
            found.append({**c, "distance_km": round(d, 2)})
    found.sort(key=lambda c: c["distance_km"])
    return found


def norm_city(name):
    """Hyphen/maqaf/dash/space variants of a city name compare equal (תל־אביב–יפו == תל אביב-יפו)."""
    return re.sub(r"[\s\-־–—]+", " ", name or "").strip()


def source_counts():
    """{normalised city: number of distinct active sources covering it}, plus the wildcard-only count.

    A source row with city '*' covers every city; any other row covers just that city.
    Returns (counts, base, names) where base is what a city with no rows of its own gets.
    """
    rows = db().execute("SELECT source_name, city FROM dim_source WHERE is_active = 1").fetchall()
    base = {r["source_name"] for r in rows if r["city"] == "*"}
    names = {r["city_name"] for r in db().execute(
        "SELECT city_name FROM dim_city WHERE city_id IN (SELECT city_id FROM dim_company_location WHERE is_active = 1)")}
    names |= {r["city"] for r in rows if r["city"] != "*"}
    counts = {}
    for n in names:
        covering = base | {r["source_name"] for r in rows if norm_city(r["city"]) == norm_city(n)}
        counts[norm_city(n)] = (n, len(covering))
    return counts, len(base)


def supported_cities():
    """Cities that no other city beats on number of sources."""
    counts, base = source_counts()
    best = max([c for _, c in counts.values()] + [base])
    return sorted(n for n, c in counts.values() if c == best)


def city_supported(city):
    """True/False for a city name, None when the geocoder gave no city."""
    if not city:
        return None
    counts, base = source_counts()
    best = max([c for _, c in counts.values()] + [base])
    return counts.get(norm_city(city), (city, base))[1] >= best


@app.route("/api/cities")
def cities():
    return jsonify(cities=supported_cities())


@app.route("/")
def index():
    total = db().execute("SELECT COUNT(*) FROM v_company_location_flat WHERE is_address_ok = 1").fetchone()[0]
    return render_template("index.html", max_radius=MAX_RADIUS_KM, total=total)


@app.route("/api/status", methods=["POST"])
def set_status():
    body = request.get_json(silent=True) or {}
    cid, value = body.get("id"), body.get("status")
    loc = db().execute("SELECT location_id FROM dim_company_location WHERE location_key = ? AND is_active = 1",
                       (cid,)).fetchone() if isinstance(cid, str) else None
    if value not in STATUSES or loc is None:
        return jsonify(error="Unknown company or status."), 400
    at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with db():  # append to the history; nothing is overwritten
        db().execute("""INSERT INTO fact_status_event (location_id, status, status_at) VALUES (?, ?, ?)
                        ON CONFLICT (location_id, status_at) DO UPDATE SET status = excluded.status""",
                     (loc["location_id"], value, at))
    return jsonify(status=value, status_at=at)


@app.route("/api/search")
def search():
    location = request.args.get("location", "").strip()
    try:
        radius = float(request.args.get("radius", ""))
    except ValueError:
        return jsonify(error="Radius must be a number (km)."), 400
    if not location or not 0 < radius <= MAX_RADIUS_KM:
        return jsonify(error=f"Enter a location and a radius between 0 and {MAX_RADIUS_KM} km."), 400
    try:
        geo = geocode(location)
    except requests.RequestException as e:
        return jsonify(error=f"Geocoding failed: {e}"), 502
    if not geo:
        return jsonify(error=f"Couldn't find '{location}' in Israel."), 404
    lat, lon, label, city = geo
    return jsonify(center={"lat": lat, "lon": lon, "label": label, "city": city, "supported": city_supported(city)}, companies=find_companies(lat, lon, radius))


@app.route("/cv")
def cv_page():
    return render_template("cv.html")


@app.route("/api/cv/tailor", methods=["POST"])
def cv_tailor():
    """Reorder an uploaded CV for a job (link or pasted text). Nothing is stored or sent anywhere else."""
    f = request.files.get("cv")
    if not f or not f.filename:
        return jsonify(error="Upload your CV (.docx, .pdf or .txt)."), 400
    job_url = request.form.get("job_url", "").strip()
    job_text = request.form.get("job_text", "").strip()
    title = ""
    try:
        cv_text = cv.extract_text(f.filename, f.read())
        if not cv_text.strip():
            return jsonify(error="No text found in that file (a scanned PDF? try a .docx)."), 422
        if len(job_text) < 200:
            if not job_url:
                return jsonify(error="Add a link to the position, or paste the job description."), 400
            title, job_text = cv.fetch_job(job_url)
            if len(job_text) < 300:
                return jsonify(error="Couldn't read that job page (it may need a login). Paste the job description instead."), 422
        result = cv.tailor(cv_text, job_text, title, keep_role_order=request.form.get("keep_order", "1") == "1")
    except ValueError as e:
        return jsonify(error=str(e)), 422
    except requests.RequestException as e:
        return jsonify(error=f"Couldn't open the job link ({e.__class__.__name__}). Paste the job description instead."), 502
    except Exception:  # corrupt/odd files from docx/pdf parsers
        app.logger.exception("CV parse failed")
        return jsonify(error="Couldn't read that file. Try saving it again as .docx or .pdf."), 422
    result["job_title"] = title
    result["reworded"] = 0
    if request.form.get("mode") == "reword":
        # Opt-in: rewording calls the local `claude` CLI, which sends the summary/experience/project lines and the job to Anthropic.
        try:
            result["sections"], result["ai_summary"], result["reworded"] = cv.reword(result["sections"], job_text, title, result["keywords"])
            result["score_before"] = result["score"]
            result.update(cv.coverage(result["weights"], result["sections"]))
        except cv.AIUnavailable as e:
            result["ai_error"] = str(e)
        except ValueError as e:
            result["ai_error"] = str(e)
        except Exception:
            app.logger.exception("CV reword failed")
            result["ai_error"] = "AI rewording failed unexpectedly. Your CV was still rearranged."
    return jsonify(result)


@app.route("/api/cv/docx", methods=["POST"])
def cv_docx():
    sections = (request.get_json(silent=True) or {}).get("sections")
    if not isinstance(sections, list) or not sections:
        return jsonify(error="Nothing to export."), 400
    return Response(cv.to_docx(sections), mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={"Content-Disposition": 'attachment; filename="cv-tailored.docx"'})


if __name__ == "__main__":
    if db_empty := not connect().execute("SELECT 1 FROM dim_company_location LIMIT 1").fetchone():
        raise SystemExit("The database is empty - run `python build_data.py` first.")
    app.run(debug=True)
