import json
import os
from datetime import datetime
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request
from peewee import (
    DateTimeField,
    DoubleField,
    ForeignKeyField,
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


class Route(BaseModel):
    """A named route, made of legs (origin -> destination, optional period)."""
    name = TextField(unique=True)


class RouteLeg(BaseModel):
    route = ForeignKeyField(Route, backref="legs", on_delete="CASCADE")
    origin = TextField()
    destination = TextField()
    period = TextField(null=True)  # null | "morning" | "afternoon"


# create_tables is idempotent: safe when the cron script already made the DB,
# and lets the viewer start on a fresh/empty my_app.db
sqlite_db.create_tables([TravelHist, Route, RouteLeg])


def import_routes_json_once():
    """One-time migration: seed the Route table from routes.json if present."""
    if Route.select().count() > 0:
        return
    path = os.path.join(SCRIPT_DIR, "routes.json")
    if not os.path.isfile(path):
        return
    with open(path) as f:
        data = json.load(f)
    for r in data:
        route = Route.create(name=r["name"])
        for leg in r.get("legs", []):
            RouteLeg.create(route=route, origin=leg["origin"],
                            destination=leg["destination"], period=leg.get("period"))


import_routes_json_once()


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


def load_routes():
    """Route definitions from the DB (web-app only, never sent to TomTom)."""
    return [
        {
            "id": r.id,
            "name": r.name,
            "legs": [
                {"origin": l.origin, "destination": l.destination, "period": l.period}
                for l in r.legs.order_by(RouteLeg.id)
            ],
        }
        for r in Route.select().order_by(Route.id)
    ]


def leg_matches(leg, origin, destination, hour):
    # compare whitespace-insensitively: values collected before the fix may
    # carry a leading space from the ";"-separated .env list
    if leg.get("origin", "").strip() != origin.strip():
        return False
    if leg.get("destination", "").strip() != destination.strip():
        return False
    period = leg.get("period")
    if period == "morning" and hour >= 12:
        return False
    if period == "afternoon" and hour < 12:
        return False
    return True


def match_route(routes, origin, destination, hour):
    """Return the name of the first selected route containing a matching leg."""
    for route in routes:
        for leg in route.get("legs", []):
            if leg_matches(leg, origin, destination, hour):
                return route.get("name")
    return None


def filter_params():
    date_str = request.args.get("date") or None
    start = request.args.get("start") or None
    end = request.args.get("end") or None
    weekdays = None
    raw_weekdays = request.args.get("weekdays")
    if raw_weekdays:
        weekdays = {int(w) for w in raw_weekdays.split(",") if w.strip() != ""}
    period = request.args.get("period") or None  # "morning" (00:00-12:00) | "afternoon" (12:00-00:00)
    selected_routes = [r for r in request.args.getlist("routes") if r] or None
    return date_str, start, end, weekdays, period, selected_routes, csv_param("origin"), csv_param("destination")


def apply_filters(rows, date_str, start, end, weekdays, period, selected_routes, origins, destinations):
    routes_by_name = {r.get("name"): r for r in load_routes()}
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
        route_name = None
        if selected_routes is not None:
            active = [routes_by_name[n] for n in selected_routes if n in routes_by_name]
            route_name = match_route(active, row.origin, row.destination, dt.hour)
            if route_name is None:
                continue
        elif origins and row.origin not in origins:
            continue
        elif destinations and row.destination not in destinations:
            continue
        out.append((dt, row, route_name))
    return out


def serialize(dt, row, route_name=None):
    return {
        "id": row.id,
        "route": route_name,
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


@app.route("/routes")
def routes_page():
    return render_template("routes.html")


@app.route("/api/places")
def places():
    rows = list(TravelHist.select())
    return jsonify(
        origins=sorted({r.origin for r in rows}),
        destinations=sorted({r.destination for r in rows}),
    )


def validate_route_payload(payload):
    name = (payload.get("name") or "").strip()
    if not name:
        return None, "name is required"
    legs = payload.get("legs") or []
    if not legs:
        return None, "at least one leg is required"
    clean = []
    for leg in legs:
        origin = (leg.get("origin") or "").strip()
        destination = (leg.get("destination") or "").strip()
        period = leg.get("period") or None
        if not origin or not destination:
            return None, "each leg needs an origin and a destination"
        if period not in (None, "morning", "afternoon"):
            return None, "period must be empty, 'morning' or 'afternoon'"
        clean.append({"origin": origin, "destination": destination, "period": period})
    return {"name": name, "legs": clean}, None


@app.route("/api/routes", methods=["GET", "POST"])
def routes_api():
    if request.method == "GET":
        return jsonify(load_routes())
    payload, err = validate_route_payload(request.get_json(force=True))
    if err:
        return jsonify({"error": err}), 400
    if Route.select().where(Route.name == payload["name"]).exists():
        return jsonify({"error": "a route with this name already exists"}), 400
    route = Route.create(name=payload["name"])
    for leg in payload["legs"]:
        RouteLeg.create(route=route, **leg)
    return jsonify({"id": route.id, "name": route.name}), 201


@app.route("/api/routes/<int:route_id>", methods=["PUT", "DELETE"])
def route_item(route_id):
    route = Route.get_or_none(Route.id == route_id)
    if route is None:
        return jsonify({"error": "route not found"}), 404
    if request.method == "DELETE":
        route.delete_instance(recursive=True)
        return jsonify({"deleted": route_id})
    payload, err = validate_route_payload(request.get_json(force=True))
    if err:
        return jsonify({"error": err}), 400
    clash = Route.select().where((Route.name == payload["name"]) & (Route.id != route_id)).exists()
    if clash:
        return jsonify({"error": "a route with this name already exists"}), 400
    route.name = payload["name"]
    route.save()
    RouteLeg.delete().where(RouteLeg.route == route).execute()
    for leg in payload["legs"]:
        RouteLeg.create(route=route, **leg)
    return jsonify({"id": route.id, "name": route.name})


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
        routeDefs=load_routes(),
    )


@app.route("/api/samples")
def samples():
    """Filtered samples for the dashboard histogram."""
    filtered = apply_filters(list(TravelHist.select()), *filter_params())
    filtered.sort(key=lambda item: item[0])
    return jsonify([serialize(dt, row, route) for dt, row, route in filtered])


@app.route("/api/admin/rows")
def admin_rows():
    rows = list(TravelHist.select().order_by(TravelHist.id.desc()))
    return jsonify([serialize(parse_dt(r.departureTime), r) for r in rows])  # route=None in admin view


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
