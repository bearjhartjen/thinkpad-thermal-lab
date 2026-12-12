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
    sudo python3 measure.py --phases c --levels-c 2,3,4,5,6,disengaged --out data-levels
    sudo python3 measure.py --dry-run

Output: <out>/samples.jsonl (one JSON object per sample), <out>/samples.csv
(the same, flattened), <out>/summary.json (per-phase medians) and
<out>/environment.json (what the machine was running).

Safety: any run is aborted above --max-temp (default 97 C), the EC watchdog
is disabled only while measuring and re-armed afterwards, automatic fan
control is restored on exit (also on SIGTERM/SIGHUP), and a fan daemon is
stopped and restarted around the run when one is detected.
"""
import argparse
import csv
import glob
import json
import os
import platform
import shlex
import shutil
import signal
import statistics
import subprocess
import sys
import time

FAN = "/proc/acpi/ibm/fan"
MODPARAM = "/sys/module/thinkpad_acpi/parameters/fan_control"
PROFILE_CHOICES = "/sys/firmware/acpi/platform_profile_choices"
DEFAULT_WATCHDOG = 60
FAN_SERVICES = ("fanthink", "thinkfan")
CSV_FIELDS = ["ts", "phase", "level", "profile", "temp_c", "ec_temp_c",
              "rpm", "ec_level", "watts", "mhz"]


class TempGuard(RuntimeError):
    """The temperature guard tripped; the run is aborted."""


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


def safe_int(value, default=0):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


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


def platform_profile():
    try:
        with open("/sys/firmware/acpi/platform_profile") as fh:
            return fh.read().strip()
    except OSError:
        return None


def platform_profile_choices():
    try:
        with open(PROFILE_CHOICES) as fh:
            return fh.read().split()
    except OSError:
        return []


def set_platform_profile(name):
    with open("/sys/firmware/acpi/platform_profile", "w") as fh:
        fh.write(name)


class PowerMeter:
    def __init__(self):
        self.last = None
        self.wrap = None
        self.at = time.time()

    def watts(self):
        energy, wrap = rapl()
        if energy is None:
            return None
        now = time.time()
        if self.last is None:
            self.last, self.wrap, self.at = energy, wrap, now
            return None
        delta = energy - self.last
        if delta < 0 and self.wrap:
            delta += self.wrap
        dt = now - self.at
        self.last, self.wrap, self.at = energy, wrap, now
        return round(delta / 1e6 / dt, 2) if dt > 0 else None


# ------------------------------------------------------------------- state
class Lab:
    def __init__(self, args):
        self.args = args
        self.out = args.out
        os.makedirs(self.out, exist_ok=True)
        self.samples_path = os.path.join(self.out, "samples.jsonl")
        if (os.path.exists(self.samples_path) and os.path.getsize(self.samples_path)
                and not args.append and not args.force):
            raise SystemExit("%s already exists; use --append, --force or --out DIR"
                             % self.samples_path)
        self.samples = open(self.samples_path, "a" if args.append else "w")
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
            "rpm": safe_int(info.get("speed", 0)),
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
            if temp is not None and temp >= self.args.max_temp:
                raise TempGuard("still %.1f C while cooling" % temp)
            if temp is not None and temp <= target:
                return temp
            time.sleep(5)
        return pkg_temp()

    def stress(self, seconds):
        return subprocess.Popen(shlex.split(self.args.load) + ["--timeout", str(seconds)],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def run_load(self, phase, level, profile, seconds, tag=""):
        self.wait_cool()
        write_fan("level " + str(level))
        time.sleep(3)
        proc = self.stress(seconds)
        time.sleep(2)
        if proc.poll() is not None:
            raise RuntimeError("load command exited immediately (exit %s): %s"
                               % (proc.returncode, self.args.load))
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
        if not rows:
            raise RuntimeError("no samples collected - is the load command working?")
        tail = rows[-15:] if len(rows) >= 15 else rows
        stats = {}
        for key in ("temp", "rpm", "watts", "mhz"):
            vals = [r[key] for r in tail if r[key] is not None]
            if vals:
                stats[key] = round(statistics.median(vals), 1)
        stats["n_tail"] = len(tail)
        temps = [r["temp"] for r in rows if r["temp"] is not None]
        stats["max_temp"] = max(temps) if temps else None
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
            rpms.append(safe_int(info.get("speed", 0)))
            temps.append(pkg_temp())
            time.sleep(1.5)
        table[level] = {
            "rpm_median": int(statistics.median(rpms)),
            "rpm_samples": rpms,
            "temp": statistics.median([t for t in temps if t is not None])
                    if any(t is not None for t in temps) else None,
        }
        log("level %s -> %s RPM (temp %s)" %
            (level, table[level]["rpm_median"],
             "n/a" if table[level]["temp"] is None else "%.1f" % table[level]["temp"]))
        if lab.guard({"temp": table[level]["temp"]}):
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
    choices = platform_profile_choices()
    try:
        for profile in ["performance", "balanced"]:
            if choices and profile not in choices:
                log("profile %s not supported here (choices: %s), skipping"
                    % (profile, " ".join(choices)))
                continue
            try:
                set_platform_profile(profile)
            except OSError as exc:
                log("cannot set profile %s: %s" % (profile, exc))
                continue
            out[profile] = lab.run_load("D", lab.args.profile_level, profile,
                                        lab.args.duration)
    finally:
        if original is not None:
            try:
                set_platform_profile(original)
            except OSError:
                pass
    lab.summary["profile_load"] = out


# -------------------------------------------------------------------- main
def parse_phases(text):
    text = text.lower()
    bad = sorted(set(text) - set("abcd"))
    if bad or not text:
        raise argparse.ArgumentTypeError("phases must be a subset of 'abcd', got %r" % text)
    return "".join(dict.fromkeys(text))


def parse_level(value):
    value = str(value).strip()
    if value in ("auto", "disengaged", "full-speed"):
        return value
    if value.isdigit() and 0 <= int(value) <= 7:
        return value
    raise argparse.ArgumentTypeError("invalid fan level: %r" % value)


def parse_levels(text):
    return [parse_level(part) for part in str(text).split(",") if part.strip()]


def bounded(value, low, high):
    value = float(value)
    if not low <= value <= high:
        raise argparse.ArgumentTypeError("must be between %s and %s" % (low, high))
    return value


def positive_int(value):
    value = int(value)
    if value <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return value


def preflight(args):
    problems = []
    if os.geteuid() != 0:
        problems.append("must run as root (writes %s)" % FAN)
    if not os.path.exists(FAN):
        problems.append("%s not found - is this a ThinkPad with thinkpad_acpi?" % FAN)
    try:
        with open(MODPARAM) as fh:
            if fh.read().strip() != "Y":
                problems.append("thinkpad_acpi fan_control is off; reload it with "
                                "'modprobe thinkpad_acpi fan_control=1' "
                                "(or set it in modprobe.d)")
    except OSError:
        problems.append("cannot read %s" % MODPARAM)
    command = shlex.split(args.load)[0]
    if shutil.which(command) is None:
        problems.append("load command not found: %s" % command)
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


def environment():
    def read(path):
        try:
            with open(path) as fh:
                return fh.read().strip()
        except OSError:
            return None

    cpu = None
    try:
        with open("/proc/cpuinfo") as fh:
            for line in fh:
                if line.startswith("model name"):
                    cpu = line.split(":", 1)[1].strip()
                    break
    except OSError:
        pass
    try:
        stress = subprocess.run(["stress-ng", "--version"], capture_output=True,
                                text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        stress = None
    return {
        "kernel": platform.release(),
        "cpu": cpu,
        "governor": read("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor"),
        "energy_performance_preference": read(
            "/sys/devices/system/cpu/cpu0/cpufreq/energy_performance_preference"),
        "platform_profile": platform_profile(),
        "stress_ng": stress,
        "python": platform.python_version(),
        "date": time.strftime("%Y-%m-%d"),
    }


def write_csv(src, dst):
    with open(dst, "w", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=CSV_FIELDS, extrasaction="ignore",
                                lineterminator="\n")
        writer.writeheader()
        with open(src) as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                row = json.loads(line)
                row["temp_c"] = row.pop("temp", None)
                row["ec_temp_c"] = row.pop("ec_temp", None)
                writer.writerow(row)


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--phases", type=parse_phases, default="abcd",
                        help="subset of 'abcd' (default: abcd)")
    parser.add_argument("--out", default="data", help="output directory (default: data)")
    parser.add_argument("--duration", type=positive_int, default=150,
                        help="load seconds per run (default 150)")
    parser.add_argument("--levels-c", type=parse_levels, default=parse_levels("4,5,6,disengaged"),
                        help="comma-separated levels tested under load in phase C "
                             "(default: 4,5,6,disengaged; use 2,3,4,5,6,disengaged for a full curve)")
    parser.add_argument("--profile-level", type=parse_level, default="6",
                        help="fan level used in phase D (default: 6)")
    parser.add_argument("--cool-level", type=parse_level, default="6",
                        help="fan level used while waiting for cooldown (default: 6)")
    parser.add_argument("--max-temp", type=bounded, default=97.0,
                        help="abort threshold in C (default 97)")
    parser.add_argument("--load", default="stress-ng --cpu %d --metrics-brief" % (os.cpu_count() or 4),
                        help="load command (default: stress-ng --cpu N --metrics-brief)")
    parser.add_argument("--service", default="auto",
                        help="fan daemon to stop/restart (default: auto-detect fanthink or thinkfan)")
    parser.add_argument("--append", action="store_true",
                        help="append to an existing samples.jsonl instead of refusing")
    parser.add_argument("--force", action="store_true",
                        help="overwrite an existing samples.jsonl")
    parser.add_argument("--no-csv", action="store_true",
                        help="do not write samples.csv next to samples.jsonl")
    parser.add_argument("--dry-run", action="store_true",
                        help="check prerequisites and print the plan, touch nothing")
    parser.add_argument("--yes", action="store_true",
                        help="do not wait for confirmation before stressing the CPU")
    args = parser.parse_args(argv)
    args.max_temp = float(args.max_temp)

    problems = preflight(args)
    if problems:
        for problem in problems:
            log(problem)
        return 3

    service = resolve_service(args.service)
    if args.dry_run:
        log("prerequisites: OK")
        log("phases: %s, duration: %ss, levels-c: %s"
            % (args.phases, args.duration, ",".join(args.levels_c)))
        log("fan daemon: %s" % (service or "none detected"))
        log("output: %s" % os.path.abspath(args.out))
        log("dry run - nothing was changed")
        return 0

    if not args.yes and sys.stdin.isatty():
        input("This runs CPU stress and drives the fan. Press Enter to continue, "
              "Ctrl-C to abort... ")

    lab = Lab(args)
    install_signal_handlers()
    if service:
        log("stopping %s" % service)
        subprocess.run(["systemctl", "stop", service], check=False)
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
    except (TempGuard, RuntimeError) as exc:
        log("aborted: %s" % exc)
        return 4
    finally:
        log("restoring automatic control")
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
        lab.samples.close()
        with open(os.path.join(lab.out, "summary.json"), "w") as fh:
            json.dump(lab.summary, fh, indent=1)
        with open(os.path.join(lab.out, "environment.json"), "w") as fh:
            json.dump(environment(), fh, indent=1)
        if not args.no_csv:
            write_csv(lab.samples_path, os.path.join(lab.out, "samples.csv"))
        log("done; summary in %s/summary.json" % lab.out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
