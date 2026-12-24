#!/usr/bin/env python3
"""Collects the hardware measurements for Section 4 of the report while server.py is running with the real board.

    python3 measure.py 300                 measure for 300 s (weigh several pigs meanwhile)
    python3 measure.py 300 --host 127.0.0.1:8080

Steps: resets the counters on the Pi and on the ESP32, waits, reads /api/tasks, then prints Markdown tables:
    - ESP32-S3 tasks: runs, mean and worst execution time C, period T, utilisation U = C/T, free stack
    - system values: command round trip, commands sent/resent/lost, inference time, minimum free heap
    - schedulability per core: Liu & Layland bound n(2^(1/n) - 1), then exact response-time analysis
    - core assignment with First, Best and Worst Fit
The same text is saved to measure_<date>_<time>.md.

Event-driven tasks have no fixed period; T is the average interval between their runs during the test.
"""
import json
import math
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent


def call(host, path, body=None):
    req = urllib.request.Request("http://%s%s" % (host, path), data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"} if body is not None else {})
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read().decode())


def bound(n):
    return n * (2 ** (1 / n) - 1) if n else 1.0


def response_times(tasks):
    """Exact RTA on one core (fixed priority, preemptive): R = C + sum over higher/equal priority of ceil(R/Tj) Cj."""
    out = {}
    for t in tasks:
        hp = [o for o in tasks if o is not t and o["prio"] >= t["prio"]]
        r = t["C"]
        for _ in range(1000):
            nxt = t["C"] + sum(math.ceil(r / o["T"]) * o["C"] for o in hp)
            if nxt == r or nxt > t["T"]:
                r = nxt
                break
            r = nxt
        out[t["name"]] = r
    return out


def fit(tasks, how):
    """Bin packing of tasks onto 2 cores, largest utilisation first, each core limited by the RMS bound."""
    cores = [[], []]
    for t in sorted(tasks, key=lambda t: -t["U"]):
        room = []
        for i, c in enumerate(cores):
            left = bound(len(c) + 1) - sum(x["U"] for x in c) - t["U"]
            if left >= 0:
                room.append((left, i))
        if not room:
            return None
        i = room[0][1] if how == "first" else min(room)[1] if how == "best" else max(room)[1]
        cores[i].append(t)
    return cores


def table(head, rows):
    out = ["| " + " | ".join(head) + " |", "|" + "|".join("---" for _ in head) + "|"]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def main():
    argv, host = sys.argv[1:], "127.0.0.1:8080"
    if "--host" in argv:
        i = argv.index("--host")
        host, argv = argv[i + 1], argv[:i] + argv[i + 2:]
    secs = int(argv[0]) if argv else 300

    state = call(host, "/api/state")
    if state.get("demo"):
        sys.exit("server.py is running with --demo: hardware values must come from the real board.")
    call(host, "/api/cmd", {"stats_reset": 1})
    print("Counters reset. Measuring for %d s; weigh several pigs and use the devices meanwhile..." % secs, flush=True)
    t0 = time.time()
    while time.time() - t0 < secs:
        time.sleep(max(0.0, min(10.0, secs - (time.time() - t0))))
        print("  %3d / %d s" % (time.time() - t0, secs), flush=True)
    time.sleep(6)  # wait for the next stats message of the ESP32 (every 5 s)
    m = call(host, "/api/tasks")
    e = m.get("esp")
    if not e:
        sys.exit("No statistics from the ESP32. Is the new firmware uploaded and the board connected?")

    dur = max(1.0, time.time() - e["age_s"] - t0)  # from the reset to the stats snapshot
    tasks = []
    for t in e["tasks"]:
        T = t["period_ms"] * 1000 if t["period_ms"] else (dur * 1e6 / t["runs"] if t["runs"] else None)
        C = t["max_us"]
        tasks.append(dict(t, T=T, C=C, U=C / T if T else 0.0))

    lines = ["# Hardware measurements, %s (%d s)" % (time.strftime("%Y-%m-%d %H:%M"), secs), "",
             "## Tasks on the ESP32-S3", ""]
    lines.append(table(["Task", "Prio", "Core", "Runs", "Mean time (µs)", "Worst time C (µs)", "Period T", "U = C/T", "Free stack (bytes)"],
                       [[t["name"], t["prio"], t["core"], t["runs"], t["mean_us"], t["C"],
                         ("%d ms" % t["period_ms"]) if t["period_ms"] else ("%.0f ms (avg)" % (t["T"] / 1000) if t["T"] else "—"),
                         "%.5f" % t["U"], t["stack_free"]] for t in tasks]))

    l, ai = m["link"], m["ai"]
    lines += ["", "## System values", "", table(["Quantity", "Value"], [
        ["Command round trip, median / 95th percentile (ms)", "%s / %s (n = %d)" % (l["rtt_med_ms"], l["rtt_p95_ms"], l["rtt_n"])],
        ["Commands sent / resent / lost", "%d / %d / %d" % (l["sent"], l["resent"], l["lost"])],
        ["Bad frames detected by the Pi / by the ESP32", "%d / %d" % (l["bad_crc"] + l["bad_len"] + l["cut"], e["link"]["crc"] + e["link"]["len"] + e["link"]["cut"])],
        ["Inference time on the ESP32-S3, mean / max (µs)", "%s / %s (n = %d)" % (ai["mean_us"], ai["max_us"], ai["n"])],
        ["Free heap, minimum (bytes)", e["heap_min"]],
        ["Response time with the Pi disconnected (s)", "measure with a stopwatch or video (design value 5)"]])]

    lines += ["", "## Schedulability (rate-monotonic, Liu & Layland)", ""]
    rows = []
    for core in (0, 1):
        ts = [t for t in tasks if t["core"] == core and t["T"]]
        U = sum(t["U"] for t in ts)
        b = bound(len(ts))
        rows.append([core, ", ".join(t["name"] for t in ts), "%.4f" % U, "%.3f" % b, "schedulable" if U <= b else "check RTA"])
    lines.append(table(["Core", "Tasks", "U measured", "Bound", "Result"], rows))
    lines += ["", "Response-time analysis (R ≤ T means the deadline is met):", ""]
    rta_rows = []
    for core in (0, 1):
        ts = [t for t in tasks if t["core"] == core and t["T"]]
        r = response_times(ts)
        rta_rows += [[core, t["name"], t["C"], "%.0f" % r[t["name"]], "%.0f" % t["T"], "yes" if r[t["name"]] <= t["T"] else "NO"] for t in ts]
    lines.append(table(["Core", "Task", "C (µs)", "R (µs)", "T (µs)", "Deadline met"], rta_rows))

    lines += ["", "## Core assignment (A02)", ""]
    rows = []
    for how in ("first", "best", "worst"):
        c = fit([t for t in tasks if t["T"]], how)
        if c is None:
            rows.append([how.title() + " Fit", "does not fit", ""])
            continue
        rows.append([how.title() + " Fit"] + ["%s (U = %.4f)" % (", ".join(t["name"] for t in core) or "—", sum(t["U"] for t in core)) for core in c])
    rows.append(["Used in firmware"] + ["%s (U = %.4f)" % (", ".join(t["name"] for t in tasks if t["core"] == k), sum(t["U"] for t in tasks if t["core"] == k)) for k in (0, 1)])
    lines.append(table(["Heuristic", "Core 0", "Core 1"], rows))

    text = "\n".join(lines) + "\n"
    print("\n" + text)
    out = HERE / ("measure_%s.md" % time.strftime("%Y%m%d_%H%M"))
    out.write_text(text, "utf8")
    print("Saved", out.name)


if __name__ == "__main__":
    main()
