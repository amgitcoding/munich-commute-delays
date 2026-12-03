#!/usr/bin/env python3
"""Turn collected departures into commute statistics (docs/stats.json).

Door to door:
Morning:  home --5'--> Pasing --S-Bahn--> Karlsplatz --U4--> Richard-Strauss-Str. --5'--> work
          home --5'--> Pasing --RB/RE---> Hauptbahnhof --walk--> U4 --> Richard-Strauss-Str. --5'--> work
Evening:  the reverse (U4 to Karlsplatz/Hbf, then S-Bahn or RB/RE to Pasing)

Departure boards give each train's (planned, realtime) time at a station. The
same trip is linked across stations by (line_id, trip_code). Arrival at a
station is approximated by the departure there (dwell <1 min); for RB/RE that
terminate at Hbf we use the Pasing departure plus scheduled run time.
"""
import csv, glob, json, os, statistics
from collections import defaultdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Berlin")
ROOT = os.path.join(os.path.dirname(__file__), "..")
MIN = 60_000

WALK = {"Karlsplatz": 3, "Hauptbahnhof": 8}          # min transfer time (min)
U4_RUN = {"Karlsplatz": 9, "Hauptbahnhof": 10}        # U4 to Richard-Strauss-Str. (min)
U4_RUN_BACK = {"Karlsplatz": 8, "Hauptbahnhof": 10}   # U4 from Richard-Strauss-Str. (min)
HOME_WALK = 5                                         # home <-> Pasing platform (min)
WORK_WALK = 5                                         # Richard-Strauss-Str. <-> work (min)
U4_STOP = "Richard-Strauss-Straße"
RB_RUN_TO_HBF = 7                                     # Pasing -> Hbf (min)
SLOT = 10                                             # minutes per time slot
WINDOWS = {"am": (4, 12), "pm": (13, 23)}             # local hours analysed per direction


def load():
    rows = {}
    for path in sorted(glob.glob(os.path.join(ROOT, "data", "*", "*", "*.csv"))):
        with open(path, newline="") as f:
            for r in csv.DictReader(f):
                for k in ("planned_ts", "realtime_ts", "first_seen_ts", "last_seen_ts", "n_obs"):
                    r[k] = int(float(r[k])) if r[k] else 0
                r["cancelled"] = r["cancelled"] == "True"
                r["delay_min"] = float(r["delay_min"]) if r["delay_min"] else 0.0
                k = (r["station_id"], r["line_id"], r["trip_code"], r["planned_ts"])
                if k not in rows or r["last_seen_ts"] > rows[k]["last_seen_ts"]:
                    rows[k] = r
    return list(rows.values())


def local(ms):
    return datetime.fromtimestamp(ms / 1000, TZ)


def board(rows, station, ttype, line=None, dest=None):
    out = [r for r in rows if r["station"] == station and r["transport_type"] == ttype
           and (line is None or r["line"] == line) and (dest is None or r["destination"] == dest)]
    return sorted(out, key=lambda r: r["planned_ts"])


def by_trip(rows):
    idx = defaultdict(list)
    for r in rows:
        idx[(r["line_id"], r["trip_code"])].append(r)
    return idx


def match(idx, r, lo, hi):
    """Same trip seen later at another station, lo..hi minutes after r."""
    for o in idx.get((r["line_id"], r["trip_code"]), []):
        dt = (o["planned_ts"] - r["planned_ts"]) / MIN
        if lo <= dt <= hi:
            return o
    return None


def next_dep(deps, t_planned, t_actual):
    """Planned connection = first departure planned after t_planned;
    actual connection = first non-cancelled departure actually leaving after t_actual."""
    plan = next((d for d in deps if d["planned_ts"] >= t_planned), None)
    act = next((d for d in deps if not d["cancelled"] and d["realtime_ts"] >= t_actual), None)
    return plan, act


def morning(rows):
    pas_s, pas_b = board(rows, "Pasing", "SBAHN"), board(rows, "Pasing", "BAHN")
    kp_s = by_trip(board(rows, "Karlsplatz", "SBAHN"))
    u4 = {st: board(rows, st, "UBAHN", "U4", "Arabellapark") for st in WALK}
    journeys = []
    legs = []
    for r in pas_s:
        k = match(kp_s, r, 6, 25)
        if k:
            legs.append((r, "Karlsplatz", k["planned_ts"], k["realtime_ts"], k["cancelled"]))
    for r in pas_b:
        if r["destination"] == "München Hbf":
            legs.append((r, "Hauptbahnhof", r["planned_ts"] + RB_RUN_TO_HBF * MIN,
                         r["realtime_ts"] + RB_RUN_TO_HBF * MIN, r["cancelled"]))
    for r, via, arr_p, arr_a, canc in legs:
        if not u4[via]:
            continue
        w = WALK[via] * MIN
        plan, act = next_dep(u4[via], arr_p + w, arr_a + w)
        if not plan or not act or plan["planned_ts"] - arr_p > 30 * MIN:
            continue
        run = U4_RUN[via] * MIN
        journeys.append(dict(dir="am", line=r["line"], via=via, dep_p=r["planned_ts"], dep_a=r["realtime_ts"],
                             start_delay=r["delay_min"], cancelled=canc,
                             arr_p=plan["planned_ts"] + run, arr_a=act["realtime_ts"] + run,
                             transfer_ok=(not canc and act["planned_ts"] <= plan["planned_ts"]), wait=(act["realtime_ts"] - arr_a) / MIN))
    return journeys


def evening(rows):
    ara = [r for r in board(rows, U4_STOP, "UBAHN", "U4") if r["destination"] != "Arabellapark"]
    have = {local(r["planned_ts"]).date() for r in ara}
    for r in board(rows, "Arabellapark", "UBAHN", "U4"):  # before the U4_STOP board existed
        if local(r["planned_ts"]).date() not in have:
            ara.append(dict(r, planned_ts=r["planned_ts"] + 2 * MIN, realtime_ts=r["realtime_ts"] + 2 * MIN))
    u4_at = {st: by_trip(board(rows, st, "UBAHN", "U4")) for st in WALK}
    pas = by_trip(board(rows, "Pasing", "SBAHN") + board(rows, "Pasing", "BAHN"))
    onward = {
        "Karlsplatz": [r for r in board(rows, "Karlsplatz", "SBAHN") if match(pas, r, 6, 22)],
        "Hauptbahnhof": [r for r in board(rows, "Hauptbahnhof", "BAHN") if match(pas, r, 4, 14)],
    }
    journeys = []
    for a in ara:
        for via in WALK:
            m = match(u4_at[via], a, U4_RUN_BACK[via] - 3, U4_RUN_BACK[via] + 3)
            if not m or not onward[via]:
                continue
            w = WALK[via] * MIN
            plan, act = next_dep(onward[via], m["planned_ts"] + w, m["realtime_ts"] + w)
            if not plan or not act or plan["planned_ts"] - m["planned_ts"] > 30 * MIN:
                continue
            pp, pa = match(pas, plan, 4, 22), match(pas, act, 4, 22)
            if not pp or not pa:
                continue
            journeys.append(dict(dir="pm", line=plan["line"], via=via, dep_p=a["planned_ts"], dep_a=a["realtime_ts"],
                                 start_delay=a["delay_min"], cancelled=a["cancelled"],
                                 arr_p=pp["planned_ts"], arr_a=pa["realtime_ts"],
                                 transfer_ok=(act["planned_ts"] <= plan["planned_ts"]), wait=(act["realtime_ts"] - m["realtime_ts"] - w) / MIN))
    return journeys


def pct(xs, p):
    xs = sorted(xs)
    if not xs:
        return None
    i = (len(xs) - 1) * p
    lo, hi = int(i), min(int(i) + 1, len(xs) - 1)
    return round(xs[lo] + (xs[hi] - xs[lo]) * (i - lo), 1)


def summarize(js):
    late = [(j["arr_a"] - j["arr_p"]) / MIN for j in js]
    return dict(n=len(js),
                transfer_ok=round(sum(j["transfer_ok"] for j in js) / len(js), 3) if js else None,
                late_p50=pct(late, .5), late_p90=pct(late, .9),
                on_time=round(sum(l <= 2 for l in late) / len(late), 3) if late else None,
                start_delay_mean=round(statistics.mean(j["start_delay"] for j in js), 1) if js else None)


def leave_at(journeys, direction, start_h, end_h):
    """If you leave home (am) / work (pm) at time t, how long until you're at the door?
    Walk to the station, then per day take the earliest real arrival among trains
    actually leaving after you get there, plus the walk at the other end."""
    first, last = (HOME_WALK, WORK_WALK) if direction == "am" else (WORK_WALK, HOME_WALK)
    per_day = defaultdict(list)
    for j in journeys:
        if j["dir"] == direction and not j["cancelled"]:
            per_day[local(j["dep_p"]).date()].append(j)
    out = defaultdict(lambda: defaultdict(list))
    for day, js in per_day.items():
        wk = "weekend" if day.weekday() >= 5 else "weekday"
        base = datetime(day.year, day.month, day.day, tzinfo=TZ)
        for m in range(start_h * 60, end_h * 60, 5):
            t = int((base + timedelta(minutes=m)).timestamp() * 1000)
            at_station = t + first * MIN
            if not any(at_station <= j["dep_p"] <= at_station + 10 * MIN for j in js):
                continue  # no data around this time (collector gap)
            cands = [j["arr_a"] for j in js if j["dep_a"] >= at_station and j["dep_p"] - at_station < 40 * MIN]
            if cands:
                out[wk][f"{m // 60:02d}:{m % 60:02d}"].append((min(cands) + last * MIN - t) / MIN)
    return {wk: {slot: dict(n=len(v), p50=pct(v, .5), p90=pct(v, .9), best=round(min(v), 1))
                 for slot, v in sorted(slots.items())} for wk, slots in out.items()}


def main():
    rows = load()
    js = [j for j in morning(rows) + evening(rows)
          if WINDOWS[j["dir"]][0] <= local(j["dep_p"]).hour < WINDOWS[j["dir"]][1]]
    days = sorted({local(r["planned_ts"]).date().isoformat() for r in rows})
    grid = defaultdict(list)
    for j in js:
        d = local(j["dep_p"])
        slot = f"{d.hour:02d}:{d.minute // SLOT * SLOT:02d}"
        grid[(j["dir"], d.strftime("%a"), slot)].append(j)
    by_line = defaultdict(list)
    for j in js:
        by_line[(j["dir"], j["line"], j["via"])].append(j)
    # raw delay distribution per line at the start station
    line_delay = defaultdict(list)
    for r in rows:
        if r["station"] == "Pasing" and not r["cancelled"]:
            line_delay[r["line"]].append(r["delay_min"])
    cancels = defaultdict(lambda: [0, 0])
    for r in rows:
        if r["station"] == "Pasing":
            cancels[r["line"]][0] += r["cancelled"]
            cancels[r["line"]][1] += 1
    recent = [j for d in ("am", "pm") for j in sorted((j for j in js if j["dir"] == d), key=lambda j: j["dep_p"])[-30:]]
    stats = dict(
        generated=datetime.now(TZ).isoformat(timespec="minutes"),
        days=days, departures=len(rows), journeys=len(js),
        overall={d: summarize([j for j in js if j["dir"] == d]) for d in ("am", "pm")},
        grid=[dict(dir=k[0], dow=k[1], slot=k[2], **summarize(v)) for k, v in sorted(grid.items())],
        lines=[dict(dir=k[0], line=k[1], via=k[2], **summarize(v)) for k, v in sorted(by_line.items())],
        pasing_delay={l: dict(n=len(v), mean=round(statistics.mean(v), 2), p90=pct(v, .9),
                              cancel_rate=round(cancels[l][0] / cancels[l][1], 3))
                      for l, v in sorted(line_delay.items()) if len(v) >= 3},
        leave_at=dict(am=leave_at(js, "am", 5, 11), pm=leave_at(js, "pm", 14, 21)),
        recent=[dict(dir=j["dir"], line=j["line"], via=j["via"], dep=local(j["dep_p"]).strftime("%a %d.%m %H:%M"),
                     start_delay=j["start_delay"], late=round((j["arr_a"] - j["arr_p"]) / MIN, 1),
                     ok=j["transfer_ok"], cancelled=j["cancelled"]) for j in recent],
    )
    os.makedirs(os.path.join(ROOT, "docs"), exist_ok=True)
    with open(os.path.join(ROOT, "docs", "stats.json"), "w") as f:
        json.dump(stats, f, indent=1)
    print(f"{len(rows)} departures, {len(js)} journeys over {len(days)} day(s) -> docs/stats.json")


if __name__ == "__main__":
    main()
