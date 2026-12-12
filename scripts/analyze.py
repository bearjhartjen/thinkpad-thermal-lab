#!/usr/bin/env python3
"""Summarize ThinkPad fan/thermal measurements and recommend a fan curve.

Reads samples.jsonl produced by measure.py. Only runs that look trustworthy
are used for the recommendation; every excluded run is listed with the reason.

    python3 analyze.py data/samples.jsonl
    python3 analyze.py data/samples.jsonl --target 85 --ambient 23 --toml
    python3 analyze.py data/samples.jsonl --csv data/samples.csv

The recommendation uses a linear thermal model. At steady state the package
temperature above ambient is proportional to dissipated power, so each
measured (temperature, power) pair gives a thermal resistance

    R = (T - T_ambient) / P

and a fan level can hold T = T_ambient + R * P for a sustained power P.
Upshift thresholds are placed just below each level's measured capacity, then
clamped so the curve is always monotonic: a fan curve that steps to a slower
level at a higher temperature is worse than no curve at all.
"""
import argparse
import collections
import csv
import json
import statistics
import sys

# Fields of the flattened CSV written by --csv.
CSV_FIELDS = ["ts", "phase", "level", "profile", "temp_c", "ec_temp_c",
              "rpm", "ec_level", "watts", "mhz"]
CSV_RENAMES = {"temp": "temp_c", "ec_temp": "ec_temp_c"}


def level_key(level):
    """Sort EC levels numerically; named levels after the numbers."""
    level = str(level)
    if level.isdigit():
        return (0, int(level))
    if level == "disengaged":
        return (1, 0)
    return (2, level)


def is_normal_level(level):
    level = str(level)
    return level.isdigit() and level != "0"


def number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def median(values):
    values = [v for v in values if number(v)]
    return statistics.median(values) if values else None


def load_rows(paths):
    rows = []
    for path in paths:
        try:
            with open(path) as fh:
                for lineno, line in enumerate(fh, 1):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except ValueError as exc:
                        sys.exit("%s:%d: invalid JSON: %s" % (path, lineno, exc))
                    if not isinstance(row, dict):
                        continue
                    row.setdefault("phase", "?")
                    row.setdefault("level", "?")
                    row.setdefault("profile", "?")
                    row.setdefault("tag", "")
                    rows.append(row)
        except OSError as exc:
            sys.exit("cannot read %s: %s" % (path, exc))
    return rows


def tail_stats(rows, n=15):
    """Medians and drift over the last n samples of one run."""
    tail = rows[-n:] if len(rows) >= n else rows
    out = {"n_tail": len(tail)}
    for key in ("temp", "rpm", "watts", "mhz"):
        out[key] = median([r.get(key) for r in tail])
    temps = [r.get("temp") for r in rows if number(r.get("temp"))]
    out["max_temp"] = max(temps) if temps else None
    xs = [r.get("ts") for r in tail if number(r.get("ts"))]
    ys = [r.get("temp") for r in tail if number(r.get("ts")) and number(r.get("temp"))]
    if len(xs) >= 3:
        mx, my = statistics.mean(xs), statistics.mean(ys)
        den = sum((x - mx) ** 2 for x in xs)
        out["slope"] = (sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den * 60.0
                        if den else None)
    else:
        out["slope"] = None
    return out


def run_quality(stats, reference_power, args):
    reasons = []
    if stats["n_tail"] < args.min_samples:
        reasons.append("only %d tail samples" % stats["n_tail"])
    if stats["temp"] is None or stats["rpm"] is None or stats["watts"] is None:
        reasons.append("missing temperature, RPM or power")
    if stats["max_temp"] is not None and stats["max_temp"] >= args.guard_temp:
        reasons.append("hit the %.0f C guard" % args.guard_temp)
    if reference_power and stats["watts"]:
        deviation = abs(stats["watts"] - reference_power) / reference_power
        if deviation > args.max_power_dev:
            reasons.append("%.1f W vs %.1f W reference"
                           % (stats["watts"], reference_power))
    if stats["slope"] is not None and abs(stats["slope"]) > args.max_slope:
        reasons.append("tail drift %.1f C/min" % stats["slope"])
    return reasons


def status_text(reasons, stats, args):
    if reasons:
        return "excluded: " + "; ".join(reasons)
    if stats["slope"] is not None and abs(stats["slope"]) > args.warn_slope:
        return "drifting (%.1f C/min)" % stats["slope"]
    return "ok"


def floater(value, fmt="%.1f"):
    return "n/a" if value is None else fmt % value


def thermal_capacity(runs, args):
    """Median thermal resistance per EC level from the usable phase C runs."""
    by_level = collections.defaultdict(list)
    for (phase, level, _profile, _tag), (stats, reasons) in runs.items():
        if phase != "C" or level == "auto" or reasons:
            continue
        if stats["temp"] is None or not stats["watts"]:
            continue
        resistance = (stats["temp"] - args.ambient) / stats["watts"]
        by_level[level].append((resistance, stats))

    capacity = {}
    for level, entries in by_level.items():
        entries.sort(key=lambda item: item[1]["n_tail"], reverse=True)
        resistance = statistics.median([r for r, _ in entries])
        stats = entries[0][1]
        capacity[level] = {
            "rpm": stats["rpm"],
            "temp": stats["temp"],
            "watts": stats["watts"],
            "resistance": resistance,
            "holds": args.ambient + resistance * args.reference_power,
            "n_runs": len(entries),
        }
    return capacity


def monotonic_capacity(capacity, args):
    """Drop levels that add no RPM and clamp non-monotonic capacities.

    A faster fan cannot hold a higher temperature, so as RPM increases the
    capacity must not increase. Measurement noise can violate that; clamp it
    and say so instead of emitting an inverted curve.
    """
    levels = sorted(capacity, key=lambda lvl: capacity[lvl]["rpm"])
    kept, warnings = [], []
    best_holds = None
    previous_rpm = None
    for level in levels:
        entry = dict(capacity[level])
        rpm = entry["rpm"]
        if previous_rpm and rpm > 0 and (rpm - previous_rpm) / previous_rpm < args.min_rpm_step:
            warnings.append("level %s dropped: %.0f RPM is within %.0f%% of level %s"
                            % (level, rpm, args.min_rpm_step * 100,
                               kept[-1]["level"] if kept else "?"))
            continue
        if best_holds is not None and entry["holds"] > best_holds:
            warnings.append("level %s capacity %.1f C clamped to %.1f C "
                            "(a faster fan cannot hold more heat)"
                            % (level, entry["holds"], best_holds))
            entry["holds"] = best_holds
        else:
            best_holds = entry["holds"]
        entry["level"] = level
        kept.append(entry)
        previous_rpm = rpm
    return kept, warnings


def build_curve(capacity, args):
    """Return (steps, boost, release, min_level, max_level, warnings)."""
    warnings = []
    normal = [c for c in capacity if is_normal_level(c["level"])]
    normal.sort(key=lambda c: c["rpm"])
    steps = []
    if not normal:
        return steps, None, None, 1, 7, ["no usable normal fan level"]

    min_level = normal[0]["level"]
    first_temp = max(35, round(args.ambient) + 10)
    steps.append((first_temp, min_level))
    previous = first_temp
    for i in range(len(normal) - 1):
        raw = normal[i]["holds"] - args.margin
        threshold = max(raw, previous + args.min_step)
        capped = min(threshold, args.target - 2)
        if capped <= previous:
            warnings.append("no room for level %s before the %.0f C target"
                            % (normal[i + 1]["level"], args.target))
            break
        steps.append((round(capped), normal[i + 1]["level"]))
        previous = capped

    boost = release = None
    if any(c["level"] == "disengaged" for c in capacity):
        boost = min(98, max(previous + 2, args.target - 1))
        release = boost - 4

    max_level = max(level_key(lvl)[1] for _, lvl in steps if lvl.isdigit())
    return steps, boost, release, min_level, max_level, warnings


def validate_curve(steps, boost, release, min_level, max_level):
    errors = []
    temps = [temp for temp, _ in steps]
    levels = [int(level) for _, level in steps]
    if temps != sorted(temps):
        errors.append("step temperatures are not ascending")
    if any(b < a for a, b in zip(levels, levels[1:])):
        errors.append("step levels decrease with temperature")
    if steps and levels[0] != int(min_level):
        errors.append("first step level %s is not min_level %s" % (levels[0], min_level))
    if max_level is not None and levels and max(levels) > int(max_level):
        errors.append("a step uses a level above max_level")
    if boost is not None:
        if steps and boost <= temps[-1]:
            errors.append("boost temperature is not above the last step")
        if release is not None and release >= boost:
            errors.append("boost release is not below boost temperature")
    return errors


def toml_text(steps, boost, release, min_level, max_level, target):
    lines = ["[general]",
             "poll_interval = 2",
             "watchdog = 60",
             "smoothing = 15",
             "hysteresis = 6",
             "down_hold = 30",
             "emergency_temp = %d" % min(99, round(target) + 10),
             "enforce = true",
             "min_level = %s" % min_level,
             "max_level = %s" % max_level]
    if boost is not None:
        lines += ["", "boost_temp = %d" % boost,
                  "boost_release = %d" % release,
                  "boost_hold = 60"]
    for temp, level in steps:
        lines += ["", "[[step]]", "temp = %d" % temp, "level = %s" % level]
    return "\n".join(lines)


def write_csv(path, rows):
    with open(path, "w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_FIELDS, extrasaction="ignore",
                                lineterminator="\n")
        writer.writeheader()
        for row in rows:
            flat = {}
            for key, value in row.items():
                if isinstance(value, dict):
                    continue
                flat[CSV_RENAMES.get(key, key)] = value
            writer.writerow(flat)


def positive(value):
    value = float(value)
    if value <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return value


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("samples", nargs="+", help="samples.jsonl file(s)")
    parser.add_argument("--ambient", type=float, default=23.0,
                        help="room temperature in C for the thermal model (default 23)")
    parser.add_argument("--target", type=float, default=85.0,
                        help="highest package temperature you accept under load")
    parser.add_argument("--power", type=float, default=None,
                        help="reference power in W (default: median of phase C runs)")
    parser.add_argument("--margin", type=float, default=2.0,
                        help="upshift this many degrees below a level's capacity (default 2)")
    parser.add_argument("--min-step", type=float, default=2.0,
                        help="minimum gap between upshift temperatures (default 2)")
    parser.add_argument("--min-samples", type=int, default=10,
                        help="minimum tail samples for a usable run (default 10)")
    parser.add_argument("--max-power-dev", type=float, default=0.30,
                        help="max power deviation from the reference run (default 0.30)")
    parser.add_argument("--max-slope", type=float, default=8.0,
                        help="exclude runs drifting more than this C/min (default 8)")
    parser.add_argument("--warn-slope", type=float, default=2.0,
                        help="flag runs drifting more than this C/min (default 2)")
    parser.add_argument("--guard-temp", type=float, default=97.0,
                        help="temperature guard used during measurement (default 97)")
    parser.add_argument("--min-rpm-step", type=float, default=0.03,
                        help="drop levels closer than this RPM fraction (default 0.03)")
    parser.add_argument("--toml", action="store_true",
                        help="print a fanthink-style TOML for the recommended curve")
    parser.add_argument("--csv", metavar="PATH",
                        help="write the samples flattened to CSV and exit")
    args = parser.parse_args(argv)

    if args.ambient >= args.target:
        parser.error("--ambient must be below --target")
    if args.power is not None and args.power <= 0:
        parser.error("--power must be greater than zero")

    rows = load_rows(args.samples)
    if not rows:
        sys.exit("no samples found in %s" % ", ".join(args.samples))
    if args.csv:
        write_csv(args.csv, rows)
        print("wrote %s (%d rows)" % (args.csv, len(rows)))
        return 0

    groups = collections.defaultdict(list)
    for row in rows:
        groups[(str(row["phase"]), str(row["level"]),
                str(row["profile"]), str(row.get("tag", "")))].append(row)

    stats_by_run = {key: tail_stats(run) for key, run in groups.items()}

    phase_c_power = [stats["watts"] for key, stats in stats_by_run.items()
                     if key[0] == "C" and stats["n_tail"] >= args.min_samples
                     and stats["watts"]]
    reference_power = args.power or median(phase_c_power) or median(
        [stats["watts"] for stats in stats_by_run.values() if stats["watts"]])
    args.reference_power = reference_power

    runs = {}
    print("== runs ==")
    print("%-3s %-10s %-12s %4s %6s %6s %6s %7s %6s %6s  %s"
          % ("ph", "level", "profile", "n", "dur", "temp", "rpm", "W",
             "MHz", "maxT", "status"))
    for key in sorted(groups, key=lambda k: (k[0], level_key(k[1]), k[2], k[3])):
        stats = stats_by_run[key]
        reasons = run_quality(stats, reference_power, args)
        runs[key] = (stats, reasons)
        run_rows = groups[key]
        duration = (run_rows[-1].get("ts", 0) or 0) - (run_rows[0].get("ts", 0) or 0)
        print("%-3s %-10s %-12s %4d %6.0f %6s %6s %6s %7s %6s  %s"
              % (key[0], key[1], key[2], stats["n_tail"], duration,
                 floater(stats["temp"]), floater(stats["rpm"], "%.0f"),
                 floater(stats["watts"]), floater(stats["mhz"], "%.0f"),
                 floater(stats["max_temp"]), status_text(reasons, stats, args)))

    print("\nreference power: %s W" % floater(reference_power))

    capacity = thermal_capacity(runs, args)
    if not capacity:
        print("\nno usable phase C runs - nothing to recommend.")
        print("Run measure.py with --phases c and a stable load first.")
        return 1

    kept, warnings = monotonic_capacity(capacity, args)
    print("\n== thermal capacity (normalized to %s W, ambient %.0f C) =="
          % (floater(reference_power), args.ambient))
    print("%-10s %6s %6s %6s %8s %8s  %s"
          % ("level", "rpm", "temp", "W", "R C/W", "holds C", "note"))
    for entry in kept:
        print("%-10s %6.0f %6.1f %6.1f %8.2f %8.1f  %s"
              % (entry["level"], entry["rpm"], entry["temp"], entry["watts"],
                 entry["resistance"], entry["holds"],
                 "median of %d runs" % entry["n_runs"] if entry["n_runs"] > 1 else ""))
    for warning in warnings:
        print("note: " + warning)

    steps, boost, release, min_level, max_level, curve_warnings = build_curve(kept, args)
    for warning in curve_warnings:
        print("note: " + warning)

    print("\n== recommended curve (target %.0f C) ==" % args.target)
    for temp, level in steps:
        print("  %3d C -> level %s" % (temp, level))
    if boost is not None:
        print("  %3d C -> disengaged (release %d C)" % (boost, release))
    over = [c for c in kept if c["holds"] > args.target]
    if over:
        print("note: these levels cannot hold %.0f C at %s W: %s"
              % (args.target, floater(reference_power),
                 ", ".join(c["level"] for c in over)))

    errors = validate_curve(steps, boost, release, min_level, max_level)
    if errors:
        print("\nconfig check: FAIL")
        for error in errors:
            print("  - " + error)
    else:
        print("\nconfig check: PASS")

    if args.toml:
        print("\n[fanthink.toml]")
        print(toml_text(steps, boost, release, min_level, max_level, args.target))

    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
