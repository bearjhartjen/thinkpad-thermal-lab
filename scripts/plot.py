#!/usr/bin/env python3
"""Regenerate the SVG charts in charts/ from the measured data.

    python3 scripts/plot.py                     # reads data/, writes charts/
    python3 scripts/plot.py --data data --out charts

Pure standard library: the SVGs are plain text, so no plotting dependency.
"""
import argparse
import html
import json
import math
import os

WIDTH, HEIGHT = 900, 380
MARGIN_L, MARGIN_R, MARGIN_T, MARGIN_B = 60, 20, 40, 40
BG = "#0d1117"
TEXT = "#e6edf3"
MUTED = "#8b949e"
GRID = "#30363d"
COLORS = ["#58a6ff", "#f85149", "#3fb950", "#d2a8ff", "#d29922",
          "#39c5cf", "#ff7b72", "#e3b341"]


def esc(value):
    return html.escape(str(value), quote=True)


def load_jsonl(path):
    rows = []
    with open(path) as fh:
        for line in fh:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def load_json(path):
    with open(path) as fh:
        return json.load(fh)


def map_range(value, src_lo, src_hi, dst_lo, dst_hi):
    if src_hi == src_lo:
        return (dst_lo + dst_hi) / 2.0
    return dst_lo + (value - src_lo) / (src_hi - src_lo) * (dst_hi - dst_lo)


def fmt(value):
    if value == int(value):
        return "%d" % value
    return "%.1f" % value


def nice_ticks(lo, hi, count=5):
    if hi <= lo:
        hi = lo + 1
    span = hi - lo
    raw = span / count
    magnitude = 10 ** math.floor(math.log10(raw))
    step = magnitude
    for multiple in (1, 2, 2.5, 5, 10):
        step = multiple * magnitude
        if span / step <= count * 1.5:
            break
    start = math.floor(lo / step) * step
    ticks = []
    value = start
    while value <= hi + step * 0.5:
        if value >= lo - step * 0.5:
            ticks.append(value)
        value += step
    return ticks


def line(x1, y1, x2, y2, color=GRID, width=1):
    return ('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" '
            'stroke-width="%d"/>' % (x1, y1, x2, y2, color, width))


def label(x, y, text, color=MUTED, size=11, anchor="start", rotate=None):
    extra = ' transform="rotate(%d %.1f %.1f)"' % (rotate, x, y) if rotate else ""
    return ('<text x="%.1f" y="%.1f" fill="%s" font-family="sans-serif" '
            'font-size="%d" text-anchor="%s"%s>%s</text>'
            % (x, y, color, size, anchor, extra, esc(text)))


def polyline(points, color, width=2):
    pts = " ".join("%.1f,%.1f" % (x, y) for x, y in points)
    return ('<polyline fill="none" stroke="%s" stroke-width="%d" points="%s"/>'
            % (color, width, pts))


def rect(x, y, w, h, color):
    return '<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="%s"/>' % (
        x, y, w, h, color)


def write_svg(path, title, elements):
    body = "\n".join(elements)
    content = ('<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" '
               'viewBox="0 0 %d %d">\n'
               '<rect width="100%%" height="100%%" fill="%s"/>\n'
               '%s\n%s\n</svg>\n'
               % (WIDTH, HEIGHT, WIDTH, HEIGHT, BG,
                  label(MARGIN_L, 24, title, TEXT, 16), body))
    with open(path, "w") as fh:
        fh.write(content)


def y_axis(elements, x0, x1, y0, y1, lo, hi, title, ticks=5):
    for tick in nice_ticks(lo, hi, ticks):
        y = map_range(tick, lo, hi, y1, y0)
        elements.append(line(x0, y, x1, y))
        elements.append(label(x0 - 8, y + 4, fmt(tick), anchor="end"))
    elements.append(label(x0 - 42, (y0 + y1) / 2, title, rotate=-90))


def x_axis(elements, x0, x1, y, lo, hi, title, ticks=6):
    for tick in nice_ticks(lo, hi, ticks):
        x = map_range(tick, lo, hi, x0, x1)
        elements.append(line(x, y, x, y + 5))
        elements.append(label(x, y + 18, fmt(tick), anchor="middle"))
    elements.append(label((x0 + x1) / 2, y + 34, title, anchor="middle"))


def legend(elements, items, y):
    x = MARGIN_L
    for name, color in items:
        elements.append(rect(x, y - 10, 12, 12, color))
        elements.append(label(x + 17, y, name, TEXT, 12))
        x += 24 + 7 * len(name)


def series_xy(rows, x_key, y_key, origin):
    points = []
    for row in rows:
        x, y = row.get(x_key), row.get(y_key)
        if isinstance(x, (int, float)) and isinstance(y, (int, float)):
            points.append((x - origin, y))
    return points


def draw_series(elements, series, x0, x1, y0, y1, xmax, ymin, ymax):
    for _name, color, points in series:
        mapped = [(map_range(x, 0, xmax, x0, x1), map_range(y, ymin, ymax, y1, y0))
                  for x, y in points]
        if len(mapped) >= 2:
            elements.append(polyline(mapped, color))


def fan_levels_chart(data_dir, out_dir):
    summary = load_json(os.path.join(data_dir, "summary.json"))
    table = summary.get("fan_table", {})
    entries = sorted(table.items(), key=lambda kv: (kv[0] == "disengaged",
                                                    int(kv[0]) if kv[0].isdigit() else 99))
    if not entries:
        return None
    values = [entry["rpm_median"] for _, entry in entries]
    ymax = max(values) * 1.15 or 1
    x0, x1, y0, y1 = MARGIN_L, WIDTH - MARGIN_R, 70, HEIGHT - MARGIN_B - 20
    elements = []
    y_axis(elements, x0, x1, y0, y1, 0, ymax, "RPM")
    slot = (x1 - x0) / len(entries)
    for index, (name, entry) in enumerate(entries):
        rpm = entry["rpm_median"]
        bx = x0 + index * slot + slot * 0.2
        by = map_range(rpm, 0, ymax, y1, y0)
        elements.append(rect(bx, by, slot * 0.6, y1 - by, COLORS[index % len(COLORS)]))
        elements.append(label(bx + slot * 0.3, by - 6, "%d" % rpm,
                              anchor="middle", size=10))
        elements.append(label(bx + slot * 0.3, y1 + 18, name,
                              anchor="middle"))
    elements.append(line(x0, y1, x1, y1))
    path = os.path.join(out_dir, "fan-levels.svg")
    write_svg(path, "Fan RPM per EC level (idle, cool)", elements)
    return path


def timeline_chart(data_dir, out_dir):
    rows = load_jsonl(os.path.join(data_dir, "samples.jsonl"))
    runs = {}
    for row in rows:
        if row.get("phase") == "A":
            continue
        key = (row.get("phase"), row.get("level"), row.get("profile"), row.get("tag", ""))
        runs.setdefault(key, []).append(row)
    if not runs:
        return None
    origin = min(row["ts"] for row in rows if isinstance(row.get("ts"), (int, float)))
    xmax = max(row["ts"] for row in rows if isinstance(row.get("ts"), (int, float))) - origin
    xmax = max(xmax, 1)

    temp_series, rpm_series, names = [], [], []
    for index, (key, run) in enumerate(sorted(runs.items(), key=lambda kv: kv[1][0]["ts"])):
        name = "%s %s" % (key[0], key[1])
        color = COLORS[index % len(COLORS)]
        names.append((name, color))
        temp_series.append((name, color, series_xy(run, "ts", "temp", origin)))
        rpm_series.append((name, color, series_xy(run, "ts", "rpm", origin)))

    x0, x1 = MARGIN_L, WIDTH - MARGIN_R
    top0, top1 = 48, 168
    bot0, bot1 = 204, 324
    elements = []
    y_axis(elements, x0, x1, top0, top1, 20, 100, "package C")
    y_axis(elements, x0, x1, bot0, bot1, 0, 7000, "RPM")
    draw_series(elements, temp_series, x0, x1, top0, top1, xmax, 20, 100)
    draw_series(elements, rpm_series, x0, x1, bot0, bot1, xmax, 0, 7000)
    x_axis(elements, x0, x1, bot1, 0, xmax, "seconds since the first sample")
    legend(elements, names, HEIGHT - 8)
    path = os.path.join(out_dir, "load-timeline.svg")
    write_svg(path, "Package temperature and fan RPM during the load phases", elements)
    return path


def step_response_chart(data_dir, out_dir):
    rows = load_jsonl(os.path.join(data_dir, "dynamics.jsonl"))
    transitions = {}
    for row in rows:
        tag = str(row.get("tag", ""))
        if tag.startswith("step:"):
            transitions.setdefault(tag, []).append(row)
    if not transitions:
        return None
    offset = 0
    series, names = [], []
    for index, (name, run) in enumerate(sorted(transitions.items())):
        color = COLORS[index % len(COLORS)]
        start = run[0]["t"]
        points = [(row["t"] - start + offset, row["rpm"]) for row in run
                  if isinstance(row.get("rpm"), (int, float))]
        if points:
            series.append((name, color, points))
            names.append((name.replace("step:", ""), color))
            offset = points[-1][0] + 10
    if not series:
        return None
    xmax = max(max(x for x, _ in points) for _, _, points in series)
    max_rpm = max(max(y for _, y in points) for _, _, points in series)
    x0, x1, y0, y1 = MARGIN_L, WIDTH - MARGIN_R, 60, 320
    elements = []
    y_axis(elements, x0, x1, y0, y1, 0, max_rpm * 1.1, "RPM")
    draw_series(elements, series, x0, x1, y0, y1, xmax, 0, max_rpm * 1.1)
    x_axis(elements, x0, x1, y1, 0, xmax, "seconds (transitions concatenated)")
    legend(elements, names, HEIGHT - 8)
    path = os.path.join(out_dir, "fan-step-response.svg")
    write_svg(path, "Fan RPM during level transitions", elements)
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data", default="data", help="data directory (default data)")
    parser.add_argument("--out", default="charts", help="chart directory (default charts)")
    args = parser.parse_args()
    os.makedirs(args.out, exist_ok=True)
    written = []
    for chart in (fan_levels_chart, timeline_chart, step_response_chart):
        path = chart(args.data, args.out)
        if path:
            written.append(path)
    for path in written:
        print("wrote %s" % path)
    return 0 if written else 1


if __name__ == "__main__":
    raise SystemExit(main())
