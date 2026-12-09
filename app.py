import os
from datetime import datetime
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request
from peewee import (
    DateTimeField,
    DoubleField,
    Model,
    SqliteDatabase,
    TextField,
)

PARIS_TZ = ZoneInfo("Europe/Paris")
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

env_path = os.path.join(SCRIPT_DIR, ".env")
if os.path.isfile(env_path):
    load_dotenv(env_path, override=True)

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


# create_tables is idempotent: safe when the cron script already made the DB,
# and lets the viewer start on a fresh/empty my_app.db
sqlite_db.create_tables([TravelHist])


def parse_dt(value):
    """TomTom returns ISO strings with offset; peewee may hand back str or datetime."""
    if isinstance(value, datetime):
        dt = value
    else:
        dt = datetime.fromisoformat(str(value))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=PARIS_TZ)
    return dt.astimezone(PARIS_TZ)


def csv_param(name):
    # place names contain commas and may have leading/trailing spaces that are
    # part of the stored value, so values are sent as repeated params
    # (?origin=A&origin=B) and compared verbatim - no stripping
    values = {v for v in request.args.getlist(name) if v}
    return values or None


def filter_params():
    date_str = request.args.get("date") or None
    start = request.args.get("start") or None
    end = request.args.get("end") or None
    weekdays = None
    raw_weekdays = request.args.get("weekdays")
    if raw_weekdays:
        weekdays = {int(w) for w in raw_weekdays.split(",") if w.strip() != ""}
    period = request.args.get("period") or None  # "morning" (00:00-12:00) | "afternoon" (12:00-00:00)
    return date_str, start, end, weekdays, period, csv_param("origin"), csv_param("destination")


def apply_filters(rows, date_str, start, end, weekdays, period, origins, destinations):
    out = []
    for row in rows:
        dt = parse_dt(row.departureTime)
        day = dt.date().isoformat()
        if date_str and day != date_str:
            continue
        if start and day < start:
            continue
        if end and day > end:
            continue
        if weekdays and dt.weekday() not in weekdays:
            continue
        if period == "morning" and dt.hour >= 12:
            continue
        if period == "afternoon" and dt.hour < 12:
            continue
        if origins and row.origin not in origins:
            continue
        if destinations and row.destination not in destinations:
            continue
        out.append((dt, row))
    return out


def serialize(dt, row):
    return {
        "id": row.id,
        "origin": row.origin,
        "destination": row.destination,
        "departure": dt.isoformat(),
        "arrival": parse_dt(row.arrivalTime).isoformat(),
        "date": dt.date().isoformat(),
        "hour": dt.hour,
        "minute": dt.minute,
        "travelTimeMins": row.travelTimeMins,
        "delayTimeMins": row.delayTimeMins,
        "routeLengthKm": row.routeLengthKm,
    }


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/admin")
def admin():
    return render_template("admin.html")


@app.route("/api/meta")
def meta():
    rows = list(TravelHist.select())
    dates = sorted({parse_dt(r.departureTime).date().isoformat() for r in rows})
    return jsonify(
        origins=sorted({r.origin for r in rows}),
        destinations=sorted({r.destination for r in rows}),
        routes=sorted({(r.origin, r.destination) for r in rows}),
        minDate=dates[0] if dates else None,
        maxDate=dates[-1] if dates else None,
        totalSamples=len(rows),
    )


@app.route("/api/samples")
def samples():
    """Filtered samples for the dashboard histogram."""
    filtered = apply_filters(list(TravelHist.select()), *filter_params())
    filtered.sort(key=lambda item: item[0])
    return jsonify([serialize(dt, row) for dt, row in filtered])


@app.route("/api/admin/rows")
def admin_rows():
    rows = list(TravelHist.select().order_by(TravelHist.id.desc()))
    return jsonify([serialize(parse_dt(r.departureTime), r) for r in rows])


@app.route("/api/admin/rows/<int:row_id>", methods=["DELETE"])
def admin_delete_row(row_id):
    deleted = TravelHist.delete_by_id(row_id)
    return jsonify({"deleted": deleted})


@app.route("/api/admin/history", methods=["DELETE"])
def admin_delete_history():
    origin = request.args.get("origin")
    destination = request.args.get("destination")
    if not origin or not destination:
        return jsonify({"error": "origin and destination are required"}), 400
    deleted = TravelHist.delete().where(
        (TravelHist.origin == origin) & (TravelHist.destination == destination)
    ).execute()
    return jsonify({"deleted": deleted, "origin": origin, "destination": destination})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
