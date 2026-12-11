#!/usr/bin/env python3
"""Summarize ThinkPad fan/thermal measurements and recommend a fan curve.

Reads samples.jsonl produced by measure.py.

    python3 analyze.py data/samples.jsonl
    python3 analyze.py data/samples.jsonl --target 85 --ambient 23 --toml

The recommendation uses a linear thermal model: the steady-state temperature
at a given fan level scales with the dissipated power, so each level's
measured (temperature, power) pair is normalized to the reference power and
turned into a "this level can hold T C at P W" capacity. Steps are placed a
couple of degrees below each capacity so the fan moves up before the previous
level is overwhelmed.
"""
import argparse
import collections
import json
import statistics


def tail_medians(rows, n=15):
    tail = rows[-n:] if len(rows) >= n else rows
    out = {}
    for key in ("temp", "rpm", "watts", "mhz"):
        vals = [r[key] for r in tail if r.get(key) is not None]
        out[key] = statistics.median(vals) if vals else None
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("samples", nargs="+", help="samples.jsonl file(s)")
    parser.add_argument("--ambient", type=float, default=23.0,
                        help="room temperature in C for the thermal model (default 23)")
    parser.add_argument("--target", type=float, default=85.0,
                        help="highest package temperature you accept under sustained load")
    parser.add_argument("--power", type=float, default=None,
                        help="reference power in W (default: median of load runs)")
    parser.add_argument("--toml", action="store_true",
                        help="print a fanthink.toml for the recommended curve")
    args = parser.parse_args()

    rows = []
    for path in args.samples:
        rows += [json.loads(line) for line in open(path)]

    groups = collections.defaultdict(list)
    for r in rows:
        groups[(r["phase"], str(r["level"]), r["profile"])].append(r)

    print("== runs ==")
    print("%-3s %-10s %-12s %5s %6s %6s %6s %6s %6s" %
          ("ph", "level", "profile", "n", "temp", "rpm", "W", "MHz", "maxT"))
    for (phase, level, profile), rs in sorted(groups.items()):
        m = tail_medians(rs)
        print("%-3s %-10s %-12s %5d %6s %6s %6s %6s %6s" % (
            phase, level, profile, len(rs),
            "n/a" if m["temp"] is None else "%.1f" % m["temp"],
            "n/a" if m["rpm"] is None else "%.0f" % m["rpm"],
            "n/a" if m["watts"] is None else "%.1f" % m["watts"],
            "n/a" if m["mhz"] is None else "%.0f" % m["mhz"],
            "%.1f" % max((r["temp"] or 0) for r in rs)))

    # ---- thermal capacity per fixed level under load
    capacity = {}
    for (phase, level, profile), rs in groups.items():
        if phase != "C" or level == "auto":
            continue
        m = tail_medians(rs)
        if m["temp"] is not None and m["watts"]:
            capacity[level] = m
    if capacity:
        powers = [m["watts"] for m in capacity.values()]
        pref = args.power or statistics.median(powers)
        print("\n== thermal capacity (normalized to %.1f W, ambient %.0f C) ==" % (pref, args.ambient))
        print("%-10s %6s %6s %8s %8s" % ("level", "rpm", "temp", "R C/W", "holds C"))
        for level, m in sorted(capacity.items(), key=lambda kv: kv[1]["rpm"]):
            resistance = (m["temp"] - args.ambient) / m["watts"] if m["watts"] else None
            holds = args.ambient + resistance * pref if resistance else None
            print("%-10s %6.0f %6.1f %8.2f %8.1f" %
                  (level, m["rpm"], m["temp"], resistance or 0, holds or 0))

        # ---- recommended curve
        levels = sorted(capacity.items(), key=lambda kv: kv[1]["rpm"])
        steps = []
        for level, m in levels:
            resistance = (m["temp"] - args.ambient) / m["watts"] if m["watts"] else None
            if resistance is None:
                continue
            holds = args.ambient + resistance * pref
            steps.append((level, m["rpm"], holds))
        print("\n== recommended curve (target %.0f C) ==" % args.target)
        curve = []
        for i, (level, rpm, holds) in enumerate(steps):
            if i + 1 < len(steps):
                up = max(35, round(holds - 2))
                curve.append((up, steps[i + 1][0]))
        boost = max(60, round(steps[-1][2] - 2)) if steps else 86
        print("upshift points (temp C -> level):")
        for temp, level in curve:
            print("  %3d C -> level %s" % (temp, level))
        print("  %3d C -> disengaged (release %d C)" % (boost, boost - 4))
        over = [s for s in steps if s[2] > args.target]
        if over:
            print("note: these levels cannot hold %.0f C at %.0f W: %s" %
                  (args.target, pref, ", ".join(s[0] for s in over)))

        if args.toml:
            print("\n[fanthink.toml]")
            print("[general]")
            print("poll_interval = 2")
            print("watchdog = 60")
            print("smoothing = 15")
            print("hysteresis = 6")
            print("down_hold = 30")
            print("emergency_temp = %d" % min(99, round(boost + 11)))
            print("enforce = true")
            print("min_level = 1")
            print("max_level = 7")
            print("boost_temp = %d" % boost)
            print("boost_release = %d" % (boost - 4))
            print("boost_hold = 60")
            for temp, level in curve:
                print("\n[[step]]\ntemp = %d\nlevel = %s" % (temp, level))


if __name__ == "__main__":
    main()
