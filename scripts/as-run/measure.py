#!/usr/bin/env python3
"""Fan/thermal characterization for ThinkPad T14 Gen 2i (20W1) - runs as root.

Phases:
  A  fan RPM per EC level (idle, ascending, short)
  B  EC automatic curve baseline under sustained load
  C  fixed EC level under sustained load (thermal steady state per level)
  D  platform_profile comparison under load at fixed level

Safety: aborts a run above 97 C, always restores 'level auto' and restarts
fanthink in a finally block. Data: /tmp/opencode/fanlab/data/*.jsonl + summary.json
"""
import glob
import json
import os
import statistics
import subprocess
import sys
import time

FAN = "/proc/acpi/ibm/fan"
OUT = os.environ.get("FANLAB_OUT", "/tmp/opencode/fanlab/data")
MAX_TEMP = 97.0
C_LEVELS = [x for x in os.environ.get("FANLAB_C_LEVELS", "5,6,disengaged").split(",") if x]
os.makedirs(OUT, exist_ok=True)

SAMPLES = open(os.path.join(OUT, "samples.jsonl"),
               "a" if os.environ.get("FANLAB_APPEND") else "w")
SUMMARY = {}


def log(msg):
    print("[fanlab] " + msg, flush=True)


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


def ec_temp():
    for path in sorted(glob.glob("/sys/class/hwmon/hwmon*/name")):
        try:
            with open(path) as fh:
                if fh.read().strip() != "thinkpad":
                    continue
            with open(os.path.dirname(path) + "/temp1_input") as fh:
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
    return sum(freqs) / len(freqs) / 1000.0 if freqs else None


class PowerMeter:
    def __init__(self):
        self.last = rapl()
        self.at = time.time()

    def watts(self):
        (energy, wrap) = rapl()
        now = time.time()
        prev_energy, _ = self.last
        delta = energy - prev_energy
        if delta < 0:
            delta += wrap
        dt = now - self.at
        self.last = (energy, wrap)
        self.at = now
        return delta / 1e6 / dt if dt > 0 else 0.0


PM = PowerMeter()


def sample(phase, level, profile, tag=""):
    info = fan_info()
    row = {
        "phase": phase,
        "level": level,
        "profile": profile,
        "tag": tag,
        "ts": round(time.time(), 2),
        "temp": pkg_temp(),
        "ec_temp": ec_temp(),
        "rpm": int(info.get("speed", 0)),
        "ec_level": info.get("level"),
        "watts": round(PM.watts(), 2),
        "mhz": cpu_mhz(),
    }
    SAMPLES.write(json.dumps(row) + "\n")
    SAMPLES.flush()
    return row


def stress(seconds):
    return subprocess.Popen(
        ["stress-ng", "--cpu", "8", "--metrics-brief", "--timeout", str(seconds)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def guard(temp):
    if temp is not None and temp >= MAX_TEMP:
        log("TEMP GUARD %.1f C - aborting run" % temp)
        return True
    return False


def set_profile(name):
    with open("/sys/firmware/acpi/platform_profile", "w") as fh:
        fh.write(name)


def get_profile():
    with open("/sys/firmware/acpi/platform_profile") as fh:
        return fh.read().strip()


def wait_cool(target=55.0, max_wait=180):
    """Hold level 6 until the package is below target (or max_wait)."""
    write_fan("level 6")
    t0 = time.time()
    while time.time() - t0 < max_wait:
        temp = pkg_temp()
        if temp is not None and temp <= target:
            return temp
        time.sleep(5)
    return pkg_temp()


def run_load(phase, level, profile, seconds, tag=""):
    """Fix a level (or 'auto'), run load, sample, return last-30s stats."""
    wait_cool()
    write_fan("level " + str(level))
    time.sleep(3)
    proc = stress(seconds)
    rows = []
    t0 = time.time()
    while proc.poll() is None:
        if time.time() - t0 > seconds + 15:
            proc.kill()
            break
        row = sample(phase, level, profile, tag)
        rows.append(row)
        if guard(row["temp"]):
            proc.kill()
            break
        time.sleep(2)
    proc.wait()
    tail = rows[-15:] if len(rows) >= 15 else rows
    stats = {}
    for key in ("temp", "rpm", "watts", "mhz"):
        vals = [r[key] for r in tail if r[key] is not None]
        if vals:
            stats[key] = round(statistics.median(vals), 1)
    stats["n_tail"] = len(tail)
    stats["max_temp"] = max((r["temp"] or 0) for r in rows) if rows else None
    log("%s level=%s profile=%s -> %s" % (phase, level, profile, stats))
    time.sleep(10)  # cooldown gap
    return stats


def phase_a():
    log("A: fan RPM per EC level (level 0 skipped: EC overrides it when hot)")
    write_fan("watchdog 0")
    wait_cool(target=50.0)
    table = {}
    for level in ["1", "2", "3", "4", "5", "6", "7", "disengaged"]:
        write_fan("level " + level)
        time.sleep(20)
        rpms, temps = [], []
        for _ in range(6):
            info = fan_info()
            rpms.append(int(info.get("speed", 0)))
            temps.append(pkg_temp())
            time.sleep(1.5)
        table[level] = {
            "rpm_median": int(statistics.median(rpms)),
            "rpm_samples": rpms,
            "temp": temps[-1],
        }
        log("level %s -> %s RPM (temp %.1f)" % (level, table[level]["rpm_median"], temps[-1] or 0))
        if guard(temps[-1]):
            break
    SUMMARY["fan_table"] = table
    write_fan("level auto")
    time.sleep(15)


def phase_b():
    log("B: EC auto curve baseline under load")
    write_fan("level auto")
    stats = run_load("B", "auto", get_profile(), 180)
    SUMMARY["ec_auto_load"] = stats
    time.sleep(20)


def phase_c():
    log("C: fixed level under load")
    out = {}
    for level in C_LEVELS:
        out[level] = run_load("C", level, get_profile(), 150)
        if out[level].get("max_temp") and out[level]["max_temp"] >= MAX_TEMP:
            log("stopping phase C after guard")
            break
    SUMMARY["fixed_level_load"] = out
    write_fan("level auto")
    time.sleep(20)


def phase_d():
    log("D: platform profile comparison at level 6")
    out = {}
    original = get_profile()
    try:
        for profile in ["performance", "balanced"]:
            try:
                set_profile(profile)
            except OSError as exc:
                log("cannot set profile %s: %s" % (profile, exc))
                continue
            out[profile] = run_load("D", "6", profile, 150)
    finally:
        try:
            set_profile(original)
        except OSError:
            pass
    SUMMARY["profile_load"] = out


def main():
    only = sys.argv[1] if len(sys.argv) > 1 else "abcd"
    log("stopping fanthink")
    subprocess.run(["systemctl", "stop", "fanthink"], check=False)
    try:
        write_fan("watchdog 0")
        if "a" in only:
            phase_a()
        if "b" in only:
            phase_b()
        if "c" in only:
            phase_c()
        if "d" in only:
            phase_d()
    finally:
        log("restoring automatic control and restarting fanthink")
        try:
            write_fan("level auto")
        except OSError:
            pass
        subprocess.run(["systemctl", "start", "fanthink"], check=False)
        SAMPLES.close()
        path = os.path.join(OUT, "summary.json")
        existing = {}
        if os.environ.get("FANLAB_APPEND") and os.path.exists(path):
            try:
                with open(path) as fh:
                    existing = json.load(fh)
            except ValueError:
                existing = {}
        for key, value in SUMMARY.items():
            if isinstance(value, dict) and isinstance(existing.get(key), dict):
                existing[key].update(value)
            else:
                existing[key] = value
        with open(path, "w") as fh:
            json.dump(existing, fh, indent=1)
        log("done; summary in %s/summary.json" % OUT)


if __name__ == "__main__":
    main()
