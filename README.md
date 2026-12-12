# thinkpad-thermal-lab

ThinkPad fan and thermal measurements, plus the tools that produced them. It answers questions the EC's own fan curve hides: how fast does each fan level actually spin, how hot does the CPU get at a fixed level under load, what does the firmware curve do on its own, and what does each power profile change?

The included dataset comes from a **Lenovo ThinkPad T14 Gen 2i (type 20W1, Intel i5-1145G7, Tiger Lake)** on Fedora Linux, using the firmware's own EC fan levels through `thinkpad_acpi` - no EC flashing and no hardware modification.

**One machine, one dataset.** Treat these numbers as one data point, not a spec sheet. The tools are reusable on any ThinkPad; the numbers are not.

## Quick start (no root, no ThinkPad needed)

```sh
git clone https://github.com/bearjhartjen/thinkpad-thermal-lab
cd thinkpad-thermal-lab

# analyze the included dataset and print a recommended curve
python3 scripts/analyze.py data/samples.jsonl --target 85 --toml

# regenerate the charts
python3 scripts/plot.py

# run the tests
make test
```

Only `measure.py` and `dynamics.py` need root and real hardware.

## Requirements

| Task | Needs |
|---|---|
| analyze / plot / tests | Python 3.9+ (stdlib only; the TOML tests need 3.11+) |
| measure / dynamics | root, a ThinkPad with `thinkpad_acpi` loaded `fan_control=1`, `stress-ng`, Intel RAPL for power readings |

For fan control:

```sh
cat /sys/module/thinkpad_acpi/parameters/fan_control   # must print Y
sudo modprobe thinkpad_acpi fan_control=1              # if it prints N
```

## Contents

```
data/samples.jsonl      every raw sample from the load phases
data/samples.csv        the same, flattened (analyze.py --csv regenerates it)
data/summary.json       per-phase summary written by the measurement run
data/dynamics.jsonl     fan step-response samples (dynamics.py)
data/environment.json   reference machine: kernel, CPU, governor, versions
data/run-notes.md       what was running during collection, known bad runs
data/README.md          data schema and caveats
charts/                 generated SVG charts (scripts/plot.py)
scripts/measure.py      characterization: RPM table, load matrix, EC baseline, profiles
scripts/analyze.py      run-quality table, thermal resistance, recommended curve
scripts/dynamics.py     fan step-response timing
scripts/plot.py         regenerate the SVG charts
scripts/as-run/         the exact programs used to produce the shipped data
examples/thinkfan.yaml  the measured curve as a thinkfan config
examples/fancontrol.conf  best-effort fancontrol (lm-sensors) equivalent
fanthink.toml           the tuned curve installed on the reference machine
tests/                  stdlib unittest suite (no hardware, no root)
Makefile                test / analyze / charts / check
.github/workflows/ci.yml  CI on Python 3.11-3.13
```

`scripts/as-run/` is provenance: those versions have hardcoded paths and no
CLI. The top-level scripts are the cleaned-up, configurable versions and are
what you should run.

## How ThinkPad fan control works

The embedded controller exposes a single fan interface through `thinkpad_acpi` (module parameter `fan_control=1`):

- `level 0-7` - firmware fan levels. 0 stops the fan, 7 is the highest level, and adjacent levels often map to the same speed (6 and 7 here).
- `level auto` - the EC's own curve, tuned for acoustics.
- `level disengaged` - the EC's closed loop is bypassed and the fan runs at full speed. This is the only way past the level-7 ceiling.
- `watchdog N` - if userspace stops refreshing the level for N seconds, the EC returns to automatic control. This is what makes custom fan control safe: a crashed daemon cannot leave the fan stuck.

The interface is `/proc/acpi/ibm/fan`, mirrored by the `thinkpad` hwmon device (`fan1_input`, `pwm1`, `pwm1_enable`). On this machine the hwmon PWM maps onto the same EC levels, so it adds no resolution.

## Method

`scripts/measure.py` runs as root, stops a fan daemon if one is active, disables the EC watchdog, drives each fan level directly through `/proc/acpi/ibm/fan`, and samples every 2 s: CPU package temperature, per-core and EC sensor temperatures, NVMe temperature, fan RPM, the EC's reported level, package power (Intel RAPL) and average core clock.

The shipped dataset was produced by the `scripts/as-run/` versions, which log a smaller field set: package temperature, the EC CPU sensor, RPM, EC level, power and clock. The top-level scripts add the per-core, full EC block, NVMe and AC fields. The raw files are the record; they were not edited.

- **A** - fan levels at idle: drive each level and record RPM. Tests whether the levels actually differ and produces the level-to-RPM map.
- **B** - firmware baseline: hand control back to the EC under sustained CPU load and record what it does on its own.
- **C** - thermal capacity per level: fix a level under the same load and wait for steady state. How many watts can that level hold, at what temperature? That ratio is the level's thermal resistance.
- **D** - power-profile effect: same fan level, different ACPI `platform_profile`, which isolates the power-limit effect from the fan effect.

Load is `stress-ng --cpu N --metrics-brief`. A temperature guard aborts any run at 97 C, and automatic fan control is always restored afterwards. Level 0 is deliberately not tested: the EC overrides a stopped fan once the machine is warm, so it is not a usable "silent" state.

## Data quality: what to trust

The data is shipped unedited, warts included. `scripts/analyze.py` reads it with explicit quality gates instead of pretending every run is equal:

| run | problem | what analyze.py does |
|---|---|---|
| C level 3 | 2 samples, hit the 97 C guard at 99 C | excluded (too few samples, guard, power) |
| C level 6 | ~10 W instead of ~20 W (CPU shared with interactive use) | excluded (power far from reference) |
| D level 6 balanced | ~10 W, same reason | excluded |
| D level 6 performance | 26.4 W, outside the reference band | excluded |
| C level 4 / 5 / disengaged | tail still drifting up to 5.4 C/min | used, flagged `drifting` |

Excluded runs are printed with the reason. You can loosen the gates with
`--min-samples`, `--max-power-dev`, `--max-slope` and `--power`; the defaults
are what produced the results below. See `data/README.md` for the full caveat list.

## Results

### Fan RPM per EC level (phase A)

| EC level | measured RPM |
|---|---|
| 1 | 2329 |
| 2 | 2874 |
| 3 | 3134 |
| 4 | 3404 |
| 5 | 4076 |
| 6 | 4480 |
| 7 | 4476 |
| disengaged | 6198 |

On this chassis level 7 is the same speed as level 6 within noise, and `disengaged` is the only stage that goes significantly faster. Adjacent levels are not evenly spaced, which is exactly why a curve should be built from measurements instead of assumptions.

![Fan RPM per EC level](charts/fan-levels.svg)

### Under sustained load

Medians of the last ~30 s of each run (CPU package):

| phase | level | profile | temp C | RPM | watts | MHz |
|---|---|---|---|---|---|---|
| B | auto | balanced | 74.0 | 4082 | 19.9 | 3000 |
| C | 2 | balanced | 82.0 | 2877 | 19.9 | 3000 |
| C | 3 | balanced | 86.0 | 4026 | 29.1 | 4000 | *
| C | 4 | balanced | 78.0 | 3474 | 19.9 | 2900 |
| C | 5 | balanced | 72.0 | 4075 | 19.9 | 2900 |
| C | 6 | balanced | 49.0 | 4477 | 10.0 | 1700 | †
| C | disengaged | balanced | 64.0 | 6122 | 19.9 | 3000 |
| D | 6 | balanced | 51.0 | 4462 | 9.9 | 1700 | †
| D | 6 | performance | 87.0 | 4475 | 26.4 | 3400 |

`*` run was cut short by the 97 C temperature guard; treat it as an upper bound, not a steady state.

`†` the CPU was sharing the machine with interactive use, so it pulled well under its power limit; thermal resistance still applies but the power is not representative.

![Package temperature and fan RPM during the load phases](charts/load-timeline.svg)

### Thermal capacity and a generated curve

Using only the runs that pass the quality gates, normalized to the 19.9 W reference power and 23 C ambient:

| level | RPM | steady temp C | R C/W | holds at 19.9 W |
|---|---|---|---|---|
| 2 | 2877 | 82.0 | 2.96 | 82.0 |
| 4 | 3474 | 78.0 | 2.76 | 78.0 |
| 5 | 4075 | 72.0 | 2.46 | 72.0 |
| disengaged | 6122 | 64.0 | 2.06 | 64.0 |

The upshift thresholds are placed just below each level's capacity and clamped so the curve is always monotonic. `python3 scripts/analyze.py data/samples.jsonl --target 85 --toml` currently prints:

```
   35 C -> level 2
   80 C -> level 4
   82 C -> level 5
   84 C -> disengaged (release 80 C)

config check: PASS
```

This is what the data supports today - a conservative starting point, not a
tuned curve. The curve actually installed on the reference machine is
`fanthink.toml` (steps at 42/48/54/60/68/78 C, boost at 88 C), hand-tuned from
the same measurements with hysteresis and hold times in mind.

### Fan step response

![Fan RPM during level transitions](charts/fan-step-response.svg)

The fan takes several seconds to settle, which is why hysteresis and hold times matter more than a perfectly precise temperature sensor.

## Applying a curve

Only one program may control the EC fan level at a time. Stop `fanthink`,
`thinkfan` and `thermald` before switching between them.

- **fanthink** (the daemon used on the reference machine): `fanthink.toml` is its curve. fanthink itself is a separate MIT-licensed daemon and is not included in this repo; the config format is documented in `/usr/share/doc/fanthink/README.md` when it is installed.
- **thinkfan** (packaged everywhere): `examples/thinkfan.yaml` maps the same curve onto thinkfan's level syntax. It cannot express fanthink's smoothing, down-hold or minimum boost hold.
- **fancontrol** (lm-sensors): `examples/fancontrol.conf` is a best-effort linear ramp. It cannot express discrete EC levels, hysteresis or the `disengaged` boost stage, so prefer thinkfan on ThinkPads.

## Designing a curve from these numbers

1. **Measure RPM per level.** EC levels are not linear and adjacent levels can be identical (level 6 and 7 here). Only use levels that actually change speed.
2. **Compute each level's capacity.** Thermal resistance is `R = (T - T_ambient) / P` at steady state, so a level can hold `T = T_ambient + R * P` for a sustained power `P`. The level you need at a given temperature is the cheapest one whose capacity is below it.
3. **Place upshift steps just below capacity.** If level N holds 72 C at your sustained power, step up at ~70 C, not at 80 C.
4. **Hysteresis ~ 5-8 C, down-hold 30-60 s.** The fan and the heatsink both lag; without a deadband the fan hunts and the noise is worse than a steady higher speed.
5. **Smooth the sensor, not the fan.** A 10-15 s EMA ignores bursts that the heatsink absorbs anyway, while an emergency cutoff handles real spikes.
6. **Reserve full speed for sustained heat.** `disengaged` bypasses the EC loop; engage it only when the highest normal level cannot hold the load, and release it with hysteresis plus a minimum hold.
7. **Never use level 0 when warm.** The EC overrides a stopped fan once the machine is hot, so level 0 only causes surprise behavior.
8. **Keep airflow at idle.** Min level 1 avoids stop/start cycling, which is worse for acoustics and the fan bearing than a slow spin.

## What does not help on this platform

- **Forcing a low level on a hot CPU.** At level 3 under load the package hit 99 C and the EC itself raised the fan to ~4k RPM - the firmware protects the machine even when a manual level asks for less. That is also why level 0 is not a silent mode.
- **Undervolting.** On Tiger Lake, Intel's microcode disables voltage-offset undervolting as the mitigation for Plundervolt, so `intel-undervolt` and similar tools have nothing to write. Don't chase it; spend the effort on the fan curve and physical cooling instead.
- **Level 7.** It is the same RPM as level 6 on this chassis.
- **Level 0 as "silent".** The EC re-engages the fan when the machine is warm.
- **`thermald`.** It does not run on this platform and conflicts with any custom fan daemon; leave it disabled.
- **`min_perf_pct=100`.** Pinning the CPU's minimum performance to 100 % (a side effect of `throughput-performance`) kept this machine at 3.6 GHz and 63-72 C while idle. The balanced profile lets it idle at a few hundred MHz and still boosts instantly under load.

## Using it on another ThinkPad

```sh
# 1. check prerequisites without touching the fan
sudo python3 scripts/measure.py --dry-run

# 2. measure into a NEW directory (never overwrite the shipped data)
sudo python3 scripts/measure.py --phases abcd \
    --levels-c 2,3,4,5,6,disengaged --out data-$(hostname)

# 3. turn the samples into a curve
python3 scripts/analyze.py data-$(hostname)/samples.jsonl --target 85 --toml

# 4. optional: fan step response and charts
sudo python3 scripts/dynamics.py --out data-$(hostname)
python3 scripts/plot.py --data data-$(hostname) --out charts-$(hostname)
```

Every ThinkPad has a different RPM table and EC sensor block, so run the measurements on your own machine before trusting any curve. `analyze.py` normalizes to a reference power and prints the thermal resistance of each level, so the recommended curve adapts to your numbers.

## Tests and CI

```sh
make test     # unittest suite: analyze, plot, config validation
make check    # compileall + tests
make analyze  # regenerate the curve from the shipped data
make charts   # regenerate the SVGs
```

The same checks run in GitHub Actions on Python 3.11, 3.12 and 3.13
(`.github/workflows/ci.yml`). No hardware, root or third-party packages are
needed for the tests.

## Safety

- Fan control requires `thinkpad_acpi` loaded with `fan_control=1`.
- The EC's hardware watchdog returns the fan to automatic control if the controlling process dies; the scripts keep it disabled only while measuring and re-arm it afterwards. A `SIGKILL` cannot be caught: if a run is hard-killed, restore the fan with `echo level auto | sudo tee /proc/acpi/ibm/fan`.
- `disengaged` bypasses the EC's closed-loop fan control. Use it as a short boost stage, never as a steady state.
- Sustained load at high temperature is exactly what a stress test is for, but do not run it on battery or in a hot room.

## AI involvement

This project was made by AI agents (SubQ Savant 1.4 running in OpenCode) working on the reference machine. The agents wrote the measurement and analysis code, ran the tests as root, collected the samples, and generated the tables and charts from the raw data.

The tests the agents designed and ran are the phases described above: A checks that each EC fan level really changes speed; B records the firmware's own policy as a baseline; C measures the thermal resistance of each level under sustained load; D isolates the effect of the ACPI platform profile; and `dynamics.py` steps the fan between levels to measure its response time. The numbers in this README come from `data/samples.jsonl`, `data/dynamics.jsonl` and `data/summary.json`, the unedited output of those runs.

## License

Code and data: CC0 1.0 (public domain dedication) - use it for anything, no attribution required. Measured on a single machine - treat the numbers as one data point, not a spec sheet.

`fanthink.toml` is a configuration for the separate MIT-licensed fanthink daemon; the thinkfan example is configuration text for thinkfan, which is GPL-licensed. No code from either project is included here.
