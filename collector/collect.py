#!/usr/bin/env python3
"""Poll MVG live departures for the Pasing <-> Arabellapark commute.

MVG only exposes realtime info for *upcoming* departures, so we poll every
POLL_SECONDS and keep the latest observation of each departure. Once a
departure has left (realtime time + grace) and drops off the board, its final
record is appended to data/YYYY/MM/YYYY-MM-DD.csv (Europe/Berlin date).

Stdlib only. Runs until --minutes elapse (GitHub Actions jobs max out at 6h).
"""
import argparse, csv, json, os, sys, time, urllib.request, urllib.error
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Berlin")
API = "https://www.mvg.de/api/bgw-pt/v3/departures"
UA = "commute-delay-collector/1.0 (personal research)"

# station globalId, name, transport types, optional line filter
BOARDS = [
    ("de:09162:10",  "Pasing",       "SBAHN,BAHN", None),
    ("de:09162:1",   "Karlsplatz",   "SBAHN",      None),
    ("de:09162:1",   "Karlsplatz",   "UBAHN",      {"U4", "U5"}),
    ("de:09162:100", "Hauptbahnhof", "BAHN",       None),  # DB station München Hbf
    ("de:09162:6",   "Hauptbahnhof", "UBAHN",      {"U4", "U5"}),
    ("de:09162:670", "Arabellapark", "UBAHN",      None),
    ("de:09162:680", "Richard-Strauss-Straße", "UBAHN", {"U4"}),  # Aidan's actual U4 stop
]

FIELDS = ["station_id", "station", "line", "line_id", "trip_code", "destination",
          "transport_type", "train_type", "platform", "platform_changed",
          "planned_ts", "realtime_ts", "delay_min", "realtime", "cancelled", "sev",
          "first_seen_ts", "last_seen_ts", "n_obs", "first_delay_min", "max_delay_min",
          "delay_10min_before", "infos"]

GRACE_S = 120  # keep a departure this long after it should have left


def fetch(station_id, types, limit=40):
    url = f"{API}?globalId={station_id}&limit={limit}&transportTypes={types}"
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.load(r)
        except (urllib.error.URLError, TimeoutError, OSError):
            if attempt == 2:
                raise
            time.sleep(2 + 3 * attempt)


def key(station_id, d):
    return (station_id, d.get("lineId") or d.get("label"), d.get("tripCode"), d["plannedDepartureTime"])


def out_path(root, planned_ms):
    dt = datetime.fromtimestamp(planned_ms / 1000, TZ)
    p = os.path.join(root, f"{dt:%Y}", f"{dt:%m}", f"{dt:%Y-%m-%d}.csv")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    return p


def write_rows(root, rows):
    by_file = {}
    for r in rows:
        by_file.setdefault(out_path(root, r["planned_ts"]), []).append(r)
    for path, rs in by_file.items():
        new = not os.path.exists(path)
        with open(path, "a", newline="") as f:
            w = csv.DictWriter(f, fieldnames=FIELDS)
            if new:
                w.writeheader()
            for r in sorted(rs, key=lambda r: r["planned_ts"]):
                w.writerow(r)


def update(state, station_id, station, d, now_ms):
    k = key(station_id, d)
    rt = d.get("realtimeDepartureTime") or d["plannedDepartureTime"]
    delay = d.get("delayInMinutes")
    rec = state.get(k)
    if rec is None:
        rec = state[k] = {
            "station_id": station_id, "station": station, "line": d.get("label"),
            "line_id": d.get("lineId"), "trip_code": d.get("tripCode"),
            "destination": d.get("destination"), "transport_type": d.get("transportType"),
            "train_type": d.get("trainType"), "planned_ts": d["plannedDepartureTime"],
            "first_seen_ts": now_ms, "n_obs": 0, "first_delay_min": delay,
            "max_delay_min": delay, "delay_10min_before": None,
        }
    rec.update({
        "platform": d.get("platform"), "platform_changed": d.get("platformChanged"),
        "realtime_ts": rt, "delay_min": delay, "realtime": d.get("realtime"),
        "cancelled": d.get("cancelled"), "sev": d.get("sev"), "last_seen_ts": now_ms,
        "infos": " | ".join(sorted({i.get("message", "") for i in d.get("infos") or []}))[:300],
    })
    rec["n_obs"] += 1
    if delay is not None:
        rec["max_delay_min"] = max(rec["max_delay_min"] or 0, delay)
        if rt - now_ms >= 10 * 60_000:  # still >=10 min before departure
            rec["delay_10min_before"] = delay


def flush(state, root, now_ms, force=False):
    done = [k for k, r in state.items()
            if force or (now_ms - r["last_seen_ts"] > 60_000 and now_ms > r["realtime_ts"] + GRACE_S * 1000)]
    rows = [state.pop(k) for k in done]
    if force:  # only keep departures that actually happened (or were cancelled)
        rows = [r for r in rows if r["realtime_ts"] <= now_ms or r["cancelled"]]
    if rows:
        write_rows(root, rows)
    return len(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=345)
    ap.add_argument("--interval", type=float, default=float(os.environ.get("POLL_SECONDS", 75)))
    ap.add_argument("--out", default=os.path.join(os.path.dirname(__file__), "..", "data"))
    ap.add_argument("--quiet-hours", default="1-4", help="local hours (inclusive) to sleep through")
    a = ap.parse_args()
    q0, q1 = map(int, a.quiet_hours.split("-"))
    end = time.time() + a.minutes * 60
    state, polls, errors, written = {}, 0, 0, 0
    while time.time() < end:
        t0 = time.time()
        hour = datetime.now(TZ).hour
        if q0 <= hour <= q1:
            time.sleep(min(300, max(0, end - time.time())))
            continue
        now_ms = int(t0 * 1000)
        for sid, name, types, lines in BOARDS:
            try:
                for d in fetch(sid, types):
                    if lines and d.get("label") not in lines:
                        continue
                    update(state, sid, name, d, now_ms)
            except (urllib.error.URLError, TimeoutError, ValueError, OSError) as e:
                errors += 1
                print(f"[{datetime.now(TZ):%H:%M:%S}] {name} {types}: {e}", file=sys.stderr)
            time.sleep(0.5)
        written += flush(state, a.out, now_ms)
        polls += 1
        if polls % 20 == 0:
            print(f"[{datetime.now(TZ):%H:%M:%S}] polls={polls} tracked={len(state)} written={written} errors={errors}", flush=True)
        time.sleep(max(0, a.interval - (time.time() - t0)))
    written += flush(state, a.out, int(time.time() * 1000), force=True)
    print(f"done: polls={polls} written={written} errors={errors}")


if __name__ == "__main__":
    main()
