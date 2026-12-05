import os
import urllib.parse as urlparse
from datetime import datetime
from zoneinfo import ZoneInfo

import requests
from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request
from peewee import (
    DateTimeField,
    DoubleField,
    FloatField,
    Model,
    SqliteDatabase,
    TextField,
)

PARIS_TZ = ZoneInfo("Europe/Paris")
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

env_path = os.path.join(SCRIPT_DIR, ".env")
if os.path.isfile(env_path):
    load_dotenv(env_path, override=True)

TOMTOM_KEY = os.getenv("TOMTOM_KEY")
COUNTRY = os.getenv("COUNTRY", "FR")

app = Flask(__name__)

# autoconnect (default) opens/closes the connection per query so the viewer
# always sees rows committed by the cron script from another process
sqlite_db = SqliteDatabase(os.path.join(SCRIPT_DIR, "my_app.db"))


class BaseModel(Model):
    class Meta:
        database = sqlite_db


class TravelHist(BaseModel):
    origin = TextField()
    destination = TextField()
    departureTime = DateTimeField()
    arrivalTime = DateTimeField()
    travelTimeMins = DoubleField()
    delayTimeMins = DoubleField()
    routeLengthKm = DoubleField()


class GeoCache(BaseModel):
    """Cached geocoding of place names so the map can draw them."""
    name = TextField(unique=True)
    lat = FloatField()
    lon = FloatField()


# create_tables is idempotent: safe when the cron script already made the DB,
# and lets the viewer start on a fresh/empty my_app.db
sqlite_db.create_tables([TravelHist, GeoCache])


def geocode(name):
    """Return (lat, lon) for a place name, using the cache first."""
    cached = GeoCache.get_or_none(GeoCache.name == name)
    if cached is not None:
        return (cached.lat, cached.lon)
    if not TOMTOM_KEY:
        return None
    baseUrl = "https://api.tomtom.com/search/2/geocode/"
    requestUrl = (
        baseUrl
        + urlparse.quote(name)
        + ".json?countrySet="
        + urlparse.quote(COUNTRY)
        + "&key="
        + TOMTOM_KEY
    )
    try:
        response = requests.get(requestUrl, timeout=10)
    except requests.RequestException:
        return None
    if response.status_code != 200:
        return None
    results = response.json().get("results", [])
    if not results:
        return None
    best = max(results, key=lambda res: res["matchConfidence"]["score"])
    lat = best["position"]["lat"]
    lon = best["position"]["lon"]
    GeoCache.insert(name=name, lat=lat, lon=lon).execute()
    return (lat, lon)


def parse_dt(value):
    """TomTom returns ISO strings with offset; peewee may hand back str or datetime."""
    if isinstance(value, datetime):
        dt = value
    else:
        dt = datetime.fromisoformat(str(value))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=PARIS_TZ)
    return dt.astimezone(PARIS_TZ)


def get_rows():
    return list(TravelHist.select())


def apply_filters(rows, date_str=None, weekdays=None, origin=None, destination=None):
    out = []
    for row in rows:
        dt = parse_dt(row.departureTime)
        if date_str and dt.date().isoformat() != date_str:
            continue
        if weekdays and dt.weekday() not in weekdays:
            continue
        if origin and row.origin != origin:
            continue
        if destination and row.destination != destination:
            continue
        out.append((dt, row))
    return out


def filter_params():
    date_str = request.args.get("date") or None
    weekdays = None
    raw_weekdays = request.args.get("weekdays")
    if raw_weekdays:
        weekdays = {int(w) for w in raw_weekdays.split(",") if w.strip() != ""}
    origin = request.args.get("origin") or None
    destination = request.args.get("destination") or None
    return date_str, weekdays, origin, destination


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/meta")
def meta():
    rows = get_rows()
    origins = sorted({r.origin for r in rows})
    destinations = sorted({r.destination for r in rows})
    dates = sorted({parse_dt(r.departureTime).date().isoformat() for r in rows})
    return jsonify(
        origins=origins,
        destinations=destinations,
        minDate=dates[0] if dates else None,
        maxDate=dates[-1] if dates else None,
        totalSamples=len(rows),
    )


@app.route("/api/summary")
def summary():
    """Per origin/destination aggregate used to color the map lines."""
    date_str, weekdays, origin, destination = filter_params()
    filtered = apply_filters(get_rows(), date_str, weekdays, origin, destination)
    groups = {}
    for dt, row in filtered:
        groups.setdefault((row.origin, row.destination), []).append(row.travelTimeMins)
    result = []
    for (org, dst), times in sorted(groups.items()):
        coords_org = geocode(org)
        coords_dst = geocode(dst)
        if not coords_org or not coords_dst:
            continue
        result.append(
            {
                "origin": org,
                "destination": dst,
                "count": len(times),
                "avgMins": round(sum(times) / len(times), 1),
                "minMins": round(min(times), 1),
                "maxMins": round(max(times), 1),
                "originCoords": coords_org,
                "destinationCoords": coords_dst,
            }
        )
    return jsonify(result)


@app.route("/api/samples")
def samples():
    """Individual samples for the time-series chart."""
    date_str, weekdays, origin, destination = filter_params()
    filtered = apply_filters(get_rows(), date_str, weekdays, origin, destination)
    filtered.sort(key=lambda item: item[0])
    return jsonify(
        [
            {
                "origin": row.origin,
                "destination": row.destination,
                "departure": dt.isoformat(),
                "arrival": parse_dt(row.arrivalTime).isoformat(),
                "travelTimeMins": row.travelTimeMins,
                "delayTimeMins": row.delayTimeMins,
                "routeLengthKm": row.routeLengthKm,
            }
            for dt, row in filtered
        ]
    )


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
