#!/usr/bin/env python3
"""Fan step-response capture for ThinkPad EC fan levels.

For each (from, to) level transition: stabilize at `from`, then record fan
RPM, temperatures (package, cores, EC block, NVMe), package power and average
core clock once per second while the fan moves to `to`. This shows how fast
the fan actually responds - useful for choosing hysteresis and hold times.

Requires root and thinkpad_acpi with fan_control=1.

    sudo python3 dynamics.py --out data --transitions 1:6,6:1,6:disengaged

Output: <out>/dynamics.jsonl. Rows recorded after the temperature guard
tripped carry "aborted": true.
"""
import argparse
import glob
import json
import os
import signal
import subprocess
import sys
import time

FAN = "/proc/acpi/ibm/fan"
MODPARAM = "/sys/module/thinkpad_acpi/parameters/fan_control"
DEFAULT_WATCHDOG = 60
FAN_SERVICES = ("fanthink", "thinkfan")


def log(msg):
    print("[dynamics] " + msg, flush=True)


def safe_int(value, default=0):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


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
        break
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


def parse_level(value):
    value = str(value).strip()
    if value in ("auto", "disengaged", "full-speed"):
        return value
    if value.isdigit() and 0 <= int(value) <= 7:
        return value
    raise argparse.ArgumentTypeError("invalid fan level: %r" % value)


def parse_transitions(text):
    pairs = []
    for part in str(text).split(","):
        part = part.strip()
        if not part:
            continue
        if part.count(":") != 1:
            raise argparse.ArgumentTypeError("transition must be FROM:TO, got %r" % part)
        frm, to = part.split(":")
        pairs.append((parse_level(frm), parse_level(to)))
    if not pairs:
        raise argparse.ArgumentTypeError("at least one transition is required")
    return pairs


def positive_int(value):
    value = int(value)
    if value <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return value


def bounded(value, low=50.0, high=105.0):
    value = float(value)
    if not low <= value <= high:
        raise argparse.ArgumentTypeError("must be between %s and %s" % (low, high))
    return value


def preflight():
    problems = []
    if os.geteuid() != 0:
        problems.append("must run as root (writes %s)" % FAN)
    if not os.path.exists(FAN):
        problems.append("%s not found - is this a ThinkPad with thinkpad_acpi?" % FAN)
    try:
        with open(MODPARAM) as fh:
            if fh.read().strip() != "Y":
                problems.append("thinkpad_acpi fan_control is off; reload it with "
                                "'modprobe thinkpad_acpi fan_control=1'")
    except OSError:
        problems.append("cannot read %s" % MODPARAM)
    return problems


def resolve_service(name):
    if name in ("", "none"):
        return None
    if name != "auto":
        return name
    for candidate in FAN_SERVICES:
        try:
            result = subprocess.run(["systemctl", "is-active", "--quiet", candidate],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except FileNotFoundError:
            return None
        if result.returncode == 0:
            return candidate
    return None


def install_signal_handlers():
    def handler(signum, _frame):
        raise SystemExit(128 + signum)
    signal.signal(signal.SIGTERM, handler)
    signal.signal(signal.SIGHUP, handler)


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default="data", help="output directory")
    parser.add_argument("--transitions", type=parse_transitions,
                        default=parse_transitions("1:6,6:1,6:disengaged"),
                        help="comma-separated from:to level pairs")
    parser.add_argument("--settle", type=positive_int, default=30,
                        help="seconds at the start level")
    parser.add_argument("--record", type=positive_int, default=45,
                        help="seconds recorded per step")
    parser.add_argument("--cool-level", type=parse_level, default="6",
                        help="level used while cooling down")
    parser.add_argument("--max-temp", type=bounded, default=97.0,
                        help="abort threshold in C")
    parser.add_argument("--service", default="auto",
                        help="fan daemon to stop/restart (default: auto-detect fanthink or thinkfan)")
    parser.add_argument("--append", action="store_true",
                        help="append to an existing dynamics.jsonl instead of refusing")
    parser.add_argument("--force", action="store_true",
                        help="overwrite an existing dynamics.jsonl")
    args = parser.parse_args(argv)

    problems = preflight()
    if problems:
        for problem in problems:
            log(problem)
        return 3

    os.makedirs(args.out, exist_ok=True)
    path = os.path.join(args.out, "dynamics.jsonl")
    if os.path.exists(path) and os.path.getsize(path) and not args.append and not args.force:
        log("%s already exists; use --append, --force or --out DIR" % path)
        return 3
    out = open(path, "a" if args.append else "w")

    service = resolve_service(args.service)
    install_signal_handlers()
    if service:
        log("stopping %s" % service)
        subprocess.run(["systemctl", "stop", service], check=False)

    last_energy, last_at = rapl()
    last_at = time.time()
    aborted = False

    def sample(tag):
        nonlocal last_energy, last_at, aborted
        energy, wrap = rapl()
        now = time.time()
        watts = None
        if energy is not None and last_energy is not None:
            delta = energy - last_energy
            if delta < 0 and wrap:
                delta += wrap
            if now > last_at:
                watts = round(delta / 1e6 / (now - last_at), 2)
        if energy is not None:
            last_energy, last_at = energy, now
        info = fan_info()
        row = {
            "tag": tag,
            "t": round(now, 2),
            "rpm": safe_int(info.get("speed", 0)),
            "ec_level": info.get("level"),
            "temp": pkg_temp(),
            "coretemp": hwmon_values("coretemp"),
            "thinkpad": hwmon_values("thinkpad"),
            "nvme": hwmon_values("nvme"),
            "watts": watts,
            "mhz": cpu_mhz(),
            "ac": ac_online(),
        }
        if aborted:
            row["aborted"] = True
        out.write(json.dumps(row) + "\n")
        out.flush()
        return row

    try:
        write_fan("watchdog 0")
        for frm, to in args.transitions:
            write_fan("level " + args.cool_level)
            t0 = time.time()
            while time.time() - t0 < 120:
                temp = pkg_temp()
                if temp is not None and temp >= args.max_temp:
                    raise RuntimeError("still %.1f C while cooling" % temp)
                if temp is not None and temp <= 58:
                    break
                time.sleep(5)
            write_fan("level " + frm)
            settle_start = time.time()
            while time.time() - settle_start < args.settle:
                row = sample("settle:%s" % frm)
                if row["temp"] is not None and row["temp"] >= args.max_temp:
                    aborted = True
                    raise RuntimeError("temperature guard during settle")
                time.sleep(1)
            for _ in range(5):
                sample("baseline:%s" % frm)
                time.sleep(1)
            write_fan("level " + to)
            start = time.time()
            while time.time() - start < args.record:
                row = sample("step:%s->%s" % (frm, to))
                if row["temp"] is not None and row["temp"] >= args.max_temp:
                    aborted = True
                    log("temperature guard in %s -> %s" % (frm, to))
                    break
                time.sleep(1)
            log("%s -> %s done" % (frm, to))
    except RuntimeError as exc:
        log("aborted: %s" % exc)
        return 4
    finally:
        try:
            write_fan("level auto")
        except OSError:
            pass
        try:
            write_fan("watchdog %d" % DEFAULT_WATCHDOG)
        except OSError:
            pass
        if service:
            subprocess.run(["systemctl", "start", service], check=False)
        out.close()
        log("wrote %s" % path)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
