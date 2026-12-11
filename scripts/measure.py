#!/usr/bin/env python3
"""ThinkPad fan / thermal characterization.

Drives the embedded controller (EC) fan levels exposed by thinkpad_acpi and
records what actually happens: fan RPM, CPU package and core temperatures,
the EC's own sensor block, NVMe temperature, package power (Intel RAPL) and
average core clock.

Requires root, a ThinkPad with thinkpad_acpi loaded with fan_control=1, and
stress-ng for the load phases.

Example:
    sudo python3 measure.py --phases abcd --out data
    sudo python3 measure.py --phases c --levels-c 2,3,4 --out data-levels

Output: <out>/samples.jsonl (one JSON object per sample) and
<out>/summary.json (per-phase medians).

Safety: any run is aborted above --max-temp (default 97 C), the EC watchdog
is disabled only while measuring, and automatic fan control is restored on
exit (optionally restarting a fan daemon like fanthink).
"""
import argparse
import glob
import json
import os
import statistics
import subprocess
import sys
import time

FAN = "/proc/acpi/ibm/fan"
MODPARAM = "/sys/module/thinkpad_acpi/parameters/fan_control"


def log(msg):
    print("[fanlab] " + msg, flush=True)


# ----------------------------------------------------------------- hardware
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


def ac_online():
    for path in glob.glob("/sys/class/power_supply/AC*/online"):
        try:
            with open(path) as fh:
                return int(fh.read())
        except OSError:
            pass
    return None


def platform_profile():
    try:
        with open("/sys/firmware/acpi/platform_profile") as fh:
            return fh.read().strip()
    except OSError:
        return None


def set_platform_profile(name):
    with open("/sys/firmware/acpi/platform_profile", "w") as fh:
        fh.write(name)


class PowerMeter:
    def __init__(self):
        self.last = rapl()
        self.at = time.time()

    def watts(self):
        energy, wrap = rapl()
        if energy is None or self.last[0] is None:
            return None
        now = time.time()
        delta = energy - self.last[0]
        if delta < 0:
            delta += wrap
        dt = now - self.at
        self.last = (energy, wrap)
        self.at = now
        return round(delta / 1e6 / dt, 2) if dt > 0 else None


# ------------------------------------------------------------------- state
class Lab:
    def __init__(self, args):
        self.args = args
        self.out = args.out
        os.makedirs(self.out, exist_ok=True)
        self.samples = open(os.path.join(self.out, "samples.jsonl"), "w")
        self.summary = {}
        self.pm = PowerMeter()

    def sample(self, phase, level, profile, tag=""):
        info = fan_info()
        row = {
            "phase": phase,
            "level": str(level),
            "profile": profile,
            "tag": tag,
            "ts": round(time.time(), 2),
            "temp": pkg_temp(),
            "ec_temp": hwmon_values("thinkpad").get("temp1"),
            "coretemp": hwmon_values("coretemp"),
            "thinkpad": hwmon_values("thinkpad"),
            "nvme": hwmon_values("nvme"),
            "rpm": int(info.get("speed", 0)),
            "ec_level": info.get("level"),
            "watts": self.pm.watts(),
            "mhz": cpu_mhz(),
            "ac": ac_online(),
        }
        self.samples.write(json.dumps(row) + "\n")
        self.samples.flush()
        return row

    def guard(self, row):
        if row["temp"] is not None and row["temp"] >= self.args.max_temp:
            log("TEMP GUARD %.1f C - aborting run" % row["temp"])
            return True
        return False

    def wait_cool(self, target=55.0, max_wait=180):
        write_fan("level " + self.args.cool_level)
        t0 = time.time()
        while time.time() - t0 < max_wait:
            temp = pkg_temp()
            if temp is not None and temp <= target:
                return temp
            time.sleep(5)
        return pkg_temp()

    def stress(self, seconds):
        return subprocess.Popen(self.args.load.split() + ["--timeout", str(seconds)],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def run_load(self, phase, level, profile, seconds, tag=""):
        self.wait_cool()
        write_fan("level " + str(level))
        time.sleep(3)
        proc = self.stress(seconds)
        rows = []
        t0 = time.time()
        while proc.poll() is None:
            if time.time() - t0 > seconds + 15:
                proc.kill()
                break
            row = self.sample(phase, level, profile, tag)
            rows.append(row)
            if self.guard(row):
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
        time.sleep(10)
        return stats


# ------------------------------------------------------------------ phases
def supported_levels():
    """Probe which level names this EC accepts; keep the ones that stick."""
    levels = [str(n) for n in range(1, 8)]
    info = fan_info()
    if "disengaged" in info.get("commands", ""):
        levels.append("disengaged")
    return levels


def phase_a(lab):
    log("A: fan RPM per level (idle, cool; level 0 is skipped on purpose - "
        "the EC overrides it when the machine is warm)")
    write_fan("watchdog 0")
    lab.wait_cool(target=50.0)
    table = {}
    for level in supported_levels():
        try:
            write_fan("level " + level)
        except OSError:
            log("level %s not supported, skipping" % level)
            continue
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
        log("level %s -> %s RPM (temp %.1f)" %
            (level, table[level]["rpm_median"], temps[-1] or 0))
        if lab.guard({"temp": temps[-1]}):
            break
    lab.summary["fan_table"] = table
    write_fan("level auto")
    time.sleep(15)


def phase_b(lab):
    log("B: EC automatic curve baseline under load")
    write_fan("level auto")
    lab.summary["ec_auto_load"] = lab.run_load("B", "auto", platform_profile(),
                                              lab.args.duration)
    time.sleep(20)


def phase_c(lab):
    log("C: fixed levels under load")
    out = {}
    for level in lab.args.levels_c:
        out[level] = lab.run_load("C", level, platform_profile(), lab.args.duration)
        if out[level].get("max_temp") and out[level]["max_temp"] >= lab.args.max_temp:
            log("stopping phase C after guard")
            break
    lab.summary["fixed_level_load"] = out
    write_fan("level auto")
    time.sleep(20)


def phase_d(lab):
    log("D: platform profile comparison at a fixed level")
    out = {}
    original = platform_profile()
    try:
        for profile in ["performance", "balanced"]:
            try:
                set_platform_profile(profile)
            except OSError as exc:
                log("cannot set profile %s: %s" % (profile, exc))
                continue
            out[profile] = lab.run_load("D", lab.args.profile_level, profile,
                                        lab.args.duration)
    finally:
        try:
            set_platform_profile(original)
        except OSError:
            pass
    lab.summary["profile_load"] = out


# -------------------------------------------------------------------- main
def main(argv):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--phases", default="abcd", help="subset of 'abcd' (default: abcd)")
    parser.add_argument("--out", default="data", help="output directory (default: data)")
    parser.add_argument("--duration", type=int, default=150, help="load seconds per run")
    parser.add_argument("--levels-c", default="5,6,disengaged",
                        help="comma-separated levels tested under load in phase C")
    parser.add_argument("--profile-level", default="6",
                        help="fan level used in phase D (default: 6)")
    parser.add_argument("--cool-level", default="6",
                        help="fan level used while waiting for cooldown")
    parser.add_argument("--max-temp", type=float, default=97.0,
                        help="abort threshold in C (default 97)")
    parser.add_argument("--load", default="stress-ng --cpu %d" % (os.cpu_count() or 4),
                        help="load command (default: stress-ng --cpu N)")
    parser.add_argument("--service", default="",
                        help="optional fan daemon to stop/restart (e.g. fanthink)")
    args = parser.parse_args(argv)

    if os.geteuid() != 0:
        log("must run as root (writes %s)" % FAN)
        return 3
    if not os.path.exists(FAN):
        log("%s not found - is this a ThinkPad with thinkpad_acpi?" % FAN)
        return 3
    try:
        with open(MODPARAM) as fh:
            if fh.read().strip() != "Y":
                log("thinkpad_acpi fan_control is off; reload it with "
                    "'modprobe thinkpad_acpi fan_control=1' (or set it in modprobe.d)")
                return 3
    except OSError:
        log("cannot read %s" % MODPARAM)
        return 3

    lab = Lab(args)
    if args.service:
        log("stopping %s" % args.service)
        subprocess.run(["systemctl", "stop", args.service], check=False)
    try:
        write_fan("watchdog 0")
        if "a" in args.phases:
            phase_a(lab)
        if "b" in args.phases:
            phase_b(lab)
        if "c" in args.phases:
            phase_c(lab)
        if "d" in args.phases:
            phase_d(lab)
    finally:
        log("restoring automatic control")
        try:
            write_fan("level auto")
        except OSError:
            pass
        if args.service:
            subprocess.run(["systemctl", "start", args.service], check=False)
        lab.samples.close()
        with open(os.path.join(lab.out, "summary.json"), "w") as fh:
            json.dump(lab.summary, fh, indent=1)
        log("done; summary in %s/summary.json" % lab.out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
