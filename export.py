#!/usr/bin/env python3
"""Export Traccar positions to per-year trip files for the web map.

Incremental by default; use --full to rebuild everything.
"""
import argparse
import configparser
import glob
import json
import math
import os
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pymysql
import pymysql.cursors

KNOTS_TO_KMH = 1.852
EPOCH = datetime(1970, 1, 1)


def to_epoch(dt):
    """Traccar stores naive UTC datetimes."""
    return int((dt - EPOCH).total_seconds())


def from_epoch(ts):
    return datetime.fromtimestamp(ts, timezone.utc).replace(tzinfo=None)


def haversine(a, b):
    """Distance in metres between two (lat, lon) points."""
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2)
    return 12742000 * math.asin(math.sqrt(h))


def simplify(points, tolerance):
    """Douglas-Peucker, iterative. points are (lat, lon), tolerance in metres."""
    if len(points) < 3:
        return points
    scale = math.cos(math.radians(points[0][0]))
    xy = [(lon * 111320 * scale, lat * 110540) for lat, lon in points]
    keep = [False] * len(points)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    while stack:
        first, last = stack.pop()
        ax, ay = xy[first]
        dx, dy = xy[last][0] - ax, xy[last][1] - ay
        length2 = dx * dx + dy * dy
        worst, index = 0.0, None
        for i in range(first + 1, last):
            px, py = xy[i][0] - ax, xy[i][1] - ay
            t = max(0.0, min(1.0, (px * dx + py * dy) / length2)) if length2 else 0.0
            d = math.hypot(px - t * dx, py - t * dy)
            if d > worst:
                worst, index = d, i
        if worst > tolerance:
            keep[index] = True
            stack.append((first, index))
            stack.append((index, last))
    return [p for p, k in zip(points, keep) if k]


def encode_polyline(points):
    """Google encoded polyline, 5 decimals."""
    out = []
    prev = (0, 0)
    for point in points:
        cur = (round(point[0] * 1e5), round(point[1] * 1e5))
        for value, old in zip(cur, prev):
            delta = value - old
            delta = ~(delta << 1) if delta < 0 else delta << 1
            while delta >= 0x20:
                out.append(chr((0x20 | (delta & 0x1f)) + 63))
                delta >>= 5
            out.append(chr(delta + 63))
        prev = cur
    return "".join(out)


def ignition_off(attributes):
    try:
        return json.loads(attributes or "{}").get("ignition") is False
    except ValueError:
        return False


def build_trips(rows, gap, min_distance, tolerance):
    """rows: (fixtime, lat, lon, speed, attributes) ordered by fixtime.

    A trip is a run of ignition-on fixes with no hole longer than `gap` seconds.
    Returns (trips, start time of the last run), the latter even if discarded.
    """
    trips = []
    points = []
    start = end = None
    distance = max_speed = 0.0
    previous_fix = None

    def close():
        if len(points) > 1 and distance >= min_distance:
            trips.append({
                "s": start, "e": end, "d": round(distance),
                "v": round(max_speed * KNOTS_TO_KMH),
                "p": encode_polyline(simplify(points, tolerance)),
            })

    for fixtime, lat, lon, speed, attributes in rows:
        if fixtime == previous_fix:  # TCP retransmission duplicate
            continue
        previous_fix = fixtime
        if ignition_off(attributes):
            continue
        t = to_epoch(fixtime)
        point = (float(lat), float(lon))
        if end is None or t - end > gap:
            close()
            points = []
            start = t
            distance = max_speed = 0.0
        else:
            distance += haversine(points[-1], point)
        points.append(point)
        max_speed = max(max_speed, float(speed or 0))
        end = t
    close()
    return trips, start


def read_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, separators=(",", ":"))
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default=os.path.join(here, "config.ini"))
    parser.add_argument("--full", action="store_true", help="rebuild all trips")
    args = parser.parse_args()

    config = configparser.ConfigParser(interpolation=None)
    with open(args.config) as f:
        config.read_file(f)
    db, app = config["database"], config["export"]
    device = app.getint("device_id")
    gap = app.getint("stop_minutes") * 60
    out = app["output_dir"]
    tz = ZoneInfo(app["timezone"])
    state_path = os.path.join(here, "state.json")

    connection = pymysql.connect(
        unix_socket=db["socket"], user=db["user"],
        password=db["password"], database=db["name"],
    )

    state = None if args.full else read_json(state_path, None)

    with connection.cursor() as cursor:
        cursor.execute("SELECT MAX(id) FROM tc_positions")
        max_id = cursor.fetchone()[0] or 0
        since = None
        if state:
            cursor.execute(
                "SELECT MIN(fixtime) FROM tc_positions "
                "WHERE id > %s AND id <= %s AND deviceid = %s AND valid = 1",
                (state["last_id"], max_id, device))
            new_from = cursor.fetchone()[0]
            if new_from is None:  # nothing new
                write_json(state_path, {**state, "last_id": max_id})
                return
            since = to_epoch(new_from)
            if state["tail_start"] is not None:
                since = min(since, state["tail_start"])

    trips = []
    if state:
        for path in glob.glob(os.path.join(out, "trips-*.json")):
            trips += read_json(path, [])
        trips.sort(key=lambda trip: trip["s"])
        # Rebuild every stored trip that the new data could extend or merge with.
        while trips and trips[-1]["e"] >= since - gap:
            since = min(since, trips.pop()["s"])

    query = ("SELECT fixtime, latitude, longitude, speed, attributes "
             "FROM tc_positions WHERE deviceid = %s AND valid = 1 AND id <= %s")
    params = [device, max_id]
    if since is not None:
        query += " AND fixtime >= %s"
        params.append(from_epoch(since))
    query += " ORDER BY fixtime"

    # Unbuffered cursor: rows are streamed, only the current trip stays in RAM.
    with connection.cursor(pymysql.cursors.SSCursor) as cursor:
        cursor.execute(query, params)
        new_trips, tail_start = build_trips(
            cursor, gap, app.getint("min_distance_m"), app.getfloat("tolerance_m"))
    connection.close()
    trips += new_trips

    years = {}
    for trip in trips:
        year = datetime.fromtimestamp(trip["s"], tz).year
        years.setdefault(year, []).append(trip)

    os.makedirs(out, exist_ok=True)
    for year, items in years.items():
        write_json(os.path.join(out, f"trips-{year}.json"), items)
    write_json(os.path.join(out, "index.json"), {"years": sorted(years)})
    for path in glob.glob(os.path.join(out, "trips-*.json")):
        if int(path.rsplit("-", 1)[1].split(".")[0]) not in years:
            os.remove(path)

    write_json(state_path, {"last_id": max_id, "tail_start": tail_start})
    print(f"{len(new_trips)} trips (re)built, {len(trips)} total")


if __name__ == "__main__":
    main()
