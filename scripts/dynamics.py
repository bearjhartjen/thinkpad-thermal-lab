#!/usr/bin/env python3
"""Fan step-response capture for ThinkPad EC fan levels.

For each (from, to) level transition: stabilize at `from`, then record fan
RPM, temperatures (package, cores, EC block, NVMe), package power and average
core clock once per second while the fan moves to `to`. This shows how fast
the fan actually responds - useful for choosing hysteresis and hold times.

Requires root and thinkpad_acpi with fan_control=1.

    sudo python3 dynamics.py --out data --transitions 1:6,6:1,6:disengaged

Output: <out>/dynamics.jsonl
"""
import argparse
import glob
import json
import os
import subprocess
import time

FAN = "/proc/acpi/ibm/fan"


def fan_info():
    info = {}
    with open(FAN) as fh:
        for line in fh:
            key, sep, value = line.partition(":")
            if sep:
                info[key.strip()] = value.strip()
    return info


def write_fan(cmd):
    fd = os.open(FAN, os.O_WRONLY)
    try:
        os.write(fd, (cmd + "\n").encode())
    finally:
        os.close(fd)


def hwmon_values(name):
    out = {}
    for base in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
        try:
            with open(base + "/name") as fh:
                if fh.read().strip() != name:
                    continue
        except OSError:
            continue
        for path in sorted(glob.glob(base + "/temp*_input")):
            try:
                with open(path) as fh:
                    out[os.path.basename(path).replace("_input", "")] = int(fh.read()) / 1000.0
            except OSError:
                pass
    return out


def pkg_temp():
    for path in sorted(glob.glob("/sys/class/hwmon/hwmon*/temp*_label")):
        try:
            with open(path) as fh:
                if not fh.read().strip().startswith("Package id 0"):
                    continue
            with open(path.replace("_label", "_input")) as fh:
                return int(fh.read()) / 1000.0
        except OSError:
            continue
    return None


def rapl():
    base = "/sys/class/powercap/intel-rapl:0"
    try:
        with open(base + "/energy_uj") as fh:
            energy = int(fh.read())
        with open(base + "/max_energy_range_uj") as fh:
            wrap = int(fh.read())
        return energy, wrap
    except OSError:
        return None, None


def cpu_mhz():
    freqs = []
    for path in glob.glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq"):
        try:
            with open(path) as fh:
                freqs.append(int(fh.read()))
        except OSError:
            pass
    return round(sum(freqs) / len(freqs) / 1000.0, 1) if freqs else None


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default="data", help="output directory")
    parser.add_argument("--transitions", default="1:6,6:1,6:disengaged",
                        help="comma-separated from:to level pairs")
    parser.add_argument("--settle", type=int, default=30, help="seconds at the start level")
    parser.add_argument("--record", type=int, default=45, help="seconds recorded per step")
    parser.add_argument("--cool-level", default="6", help="level used while cooling down")
    parser.add_argument("--max-temp", type=float, default=97.0, help="abort threshold in C")
    parser.add_argument("--service", default="", help="optional fan daemon to stop/restart")
    args = parser.parse_args()

    os.makedirs(args.out, exist_ok=True)
    path = os.path.join(args.out, "dynamics.jsonl")
    out = open(path, "w")
    last_energy, last_at = rapl()
    last_at = time.time()

    def sample(tag):
        nonlocal last_energy, last_at
        energy, wrap = rapl()
        now = time.time()
        watts = None
        if energy is not None and last_energy is not None:
            delta = energy - last_energy
            if delta < 0:
                delta += wrap
            if now > last_at:
                watts = round(delta / 1e6 / (now - last_at), 2)
        last_energy, last_at = energy, now
        info = fan_info()
        row = {
            "tag": tag,
            "t": round(now, 2),
            "rpm": int(info.get("speed", 0)),
            "ec_level": info.get("level"),
            "temp": pkg_temp(),
            "coretemp": hwmon_values("coretemp"),
            "thinkpad": hwmon_values("thinkpad"),
            "nvme": hwmon_values("nvme"),
            "watts": watts,
            "mhz": cpu_mhz(),
        }
        out.write(json.dumps(row) + "\n")
        out.flush()
        return row

    if args.service:
        subprocess.run(["systemctl", "stop", args.service], check=False)
    try:
        write_fan("watchdog 0")
        for pair in args.transitions.split(","):
            frm, to = pair.split(":")
            write_fan("level " + args.cool_level)
            t0 = time.time()
            while time.time() - t0 < 120:
                temp = pkg_temp()
                if temp is not None and temp <= 58:
                    break
                time.sleep(5)
            write_fan("level " + frm)
            time.sleep(args.settle)
            for _ in range(5):
                sample("baseline:%s" % frm)
                time.sleep(1)
            write_fan("level " + to)
            start = time.time()
            while time.time() - start < args.record:
                row = sample("step:%s->%s" % (frm, to))
                if row["temp"] is not None and row["temp"] >= args.max_temp:
                    break
                time.sleep(1)
            print("[dynamics] %s -> %s done" % (frm, to), flush=True)
    finally:
        write_fan("level auto")
        if args.service:
            subprocess.run(["systemctl", "start", args.service], check=False)
        out.close()
        print("[dynamics] wrote %s" % path, flush=True)


if __name__ == "__main__":
    main()
