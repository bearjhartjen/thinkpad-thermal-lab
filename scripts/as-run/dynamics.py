#!/usr/bin/env python3
"""Fan step-response and rich-sensor capture for ThinkPad EC fan levels.

Runs as root. For each (from, to) level transition: stabilize at `from`,
then record RPM, package/core/EC/NVMe temperatures, package power and
average MHz every second while the fan moves to `to`. Writes dynamics.jsonl.

Usage: sudo python3 dynamics.py
"""
import glob
import json
import os
import statistics
import subprocess
import time

FAN = "/proc/acpi/ibm/fan"
OUT = "/tmp/opencode/fanlab/data/dynamics.jsonl"
MAX_TEMP = 97.0
TRANSITIONS = [("1", "6"), ("6", "1"), ("6", "disengaged"),
               ("disengaged", "6"), ("1", "4")]
SETTLE = 30
RECORD = 45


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
    with open(base + "/energy_uj") as fh:
        energy = int(fh.read())
    with open(base + "/max_energy_range_uj") as fh:
        wrap = int(fh.read())
    return energy, wrap


def cpu_mhz():
    freqs = []
    for path in glob.glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq"):
        try:
            with open(path) as fh:
                freqs.append(int(fh.read()))
        except OSError:
            pass
    return round(sum(freqs) / len(freqs) / 1000.0, 1) if freqs else None


def ac_online():
    for path in glob.glob("/sys/class/power_supply/AC*/online"):
        try:
            with open(path) as fh:
                return int(fh.read())
        except OSError:
            pass
    return None


def main():
    last_energy, last_at = rapl()[0], time.time()
    out = open(OUT, "w")

    def sample(tag):
        nonlocal last_energy, last_at
        energy, wrap = rapl()
        now = time.time()
        delta = energy - last_energy
        if delta < 0:
            delta += wrap
        watts = delta / 1e6 / (now - last_at) if now > last_at else 0.0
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
            "watts": round(watts, 2),
            "mhz": cpu_mhz(),
            "ac": ac_online(),
        }
        out.write(json.dumps(row) + "\n")
        out.flush()
        return row

    subprocess.run(["systemctl", "stop", "fanthink"], check=False)
    try:
        write_fan("watchdog 0")
        for frm, to in TRANSITIONS:
            # cool first, then stabilize at `from`
            write_fan("level 6")
            t0 = time.time()
            while time.time() - t0 < 120:
                temp = pkg_temp()
                if temp is not None and temp <= 58:
                    break
                time.sleep(5)
            write_fan("level " + frm)
            time.sleep(SETTLE)
            for _ in range(5):
                sample("baseline:%s" % frm)
                time.sleep(1)
            write_fan("level " + to)
            start = time.time()
            while time.time() - start < RECORD:
                row = sample("step:%s->%s" % (frm, to))
                if row["temp"] is not None and row["temp"] >= MAX_TEMP:
                    break
                time.sleep(1)
            print("[dynamics] %s -> %s done" % (frm, to), flush=True)
    finally:
        write_fan("level auto")
        subprocess.run(["systemctl", "start", "fanthink"], check=False)
        out.close()


if __name__ == "__main__":
    main()
