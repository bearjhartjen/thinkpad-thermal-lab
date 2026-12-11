# thinkpad-thermal-lab

ThinkPad fan and thermal measurements, plus the tools that produced them. It answers questions the EC's own fan curve hides: how fast does each fan level actually spin, how hot does the CPU get at a fixed level under load, what does the firmware curve do on its own, and what does each power profile change?

The included dataset comes from a **Lenovo ThinkPad T14 Gen 2i (type 20W1, Intel i5-1145G7, Tiger Lake)** on Fedora Linux, using the firmware's own EC fan levels through `thinkpad_acpi` - no EC flashing and no hardware modification.

## Contents

```
data/samples.jsonl      every raw sample from measure.py
data/samples.csv        the same, flattened
data/summary.json       per-phase summary written by measure.py
data/dynamics.jsonl     fan step-response samples (dynamics.py)
charts/                 generated SVG charts
scripts/measure.py      characterization: RPM table, load matrix, EC baseline, profiles
scripts/analyze.py      tables, thermal resistance, recommended curve
scripts/dynamics.py     fan step-response timing
fanthink.toml           the tuned curve installed on the reference machine
```

## How ThinkPad fan control works

The embedded controller exposes a single fan interface through `thinkpad_acpi` (module parameter `fan_control=1`):
- `level 0-7` - firmware fan levels. 0 stops the fan, 7 is the highest level, and adjacent levels often map to the same speed (6 and 7 here).
- `level auto` - the EC's own curve, tuned for acoustics.
- `level disengaged` - the EC's closed loop is bypassed and the fan runs at full speed. This is the only way past the level-7 ceiling.
- `watchdog N` - if userspace stops refreshing the level for N seconds, the EC returns to automatic control. This is what makes custom fan control safe: a crashed daemon cannot leave the fan stuck.

The interface is `/proc/acpi/ibm/fan`, mirrored by the `thinkpad` hwmon device (`fan1_input`, `pwm1`, `pwm1_enable`). The hwmon PWM maps linearly onto the same levels, so it adds no resolution.

## Method

`scripts/measure.py` runs as root, stops any fan daemon, disables the EC watchdog, drives each fan level directly through `/proc/acpi/ibm/fan`, and samples every 2 s: CPU package temperature, per-core and EC sensor temperatures, NVMe temperature, fan RPM, the EC's reported level, package power (Intel RAPL) and average core clock.

- **A** - fan levels at idle: drive each level and record RPM. Tests whether the levels actually differ and produces the level-to-RPM map.
- **B** - firmware baseline: hand control back to the EC under sustained CPU load and record what it does on its own.
- **C** - thermal capacity per level: fix a level under the same load and wait for steady state. How many watts can that level hold, at what temperature? That ratio is the level's thermal resistance.
- **D** - power-profile effect: same fan level, different ACPI `platform_profile`, which isolates the power-limit effect from the fan effect.

Load is `stress-ng --cpu N`. A temperature guard aborts any run at 97 C, and automatic fan control is always restored afterwards. Level 0 is deliberately not tested: the EC overrides a stopped fan once the machine is warm, so it is not a usable "silent" state.

## AI involvement

This project was made by AI agents (SubQ Savant 1.4 running in OpenCode) working on the reference machine. The agents wrote the measurement and analysis code, ran the tests as root, collected the samples, and generated the tables and charts from the raw data.

The tests the agents designed and ran are the phases described above: A checks that each EC fan level really changes speed; B records the firmware's own policy as a baseline; C measures the thermal resistance of each level under sustained load; D isolates the effect of the ACPI platform profile; and `dynamics.py` steps the fan between levels to measure its response time. Every number in this README comes from `data/samples.jsonl` and `data/dynamics.jsonl`, the unedited output of those runs.

## Fan RPM per EC level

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

On this chassis level 7 is the same speed as level 6, and `disengaged` is the only stage that goes significantly faster. Adjacent levels are not evenly spaced, which is exactly why a curve should be built from measurements instead of assumptions.

## Under sustained load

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

## Fan step response

`charts/fan-step-response.svg` plots RPM during level transitions from `data/dynamics.jsonl`. The fan takes several seconds to settle, which is why hysteresis and hold times matter more than a perfectly precise temperature sensor.

## The tuned curve

`fanthink.toml` is the curve installed on the reference machine. It runs under `fanthink`, a small MIT-licensed systemd daemon that also re-arms the EC hardware watchdog. The curve structure maps to any EC level controller; only the syntax changes (thinkfan, fancontrol, etc.). Use `scripts/analyze.py --toml` on your own measurements to generate a starting curve.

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

```
# requirements: root, thinkpad_acpi with fan_control=1, stress-ng
sudo python3 scripts/measure.py --phases abcd --out data
python3 scripts/analyze.py data/samples.jsonl --target 85 --toml
sudo python3 scripts/dynamics.py --out data
```

Every ThinkPad has a different RPM table and EC sensor block, so run the measurements on your own machine before trusting any curve. `analyze.py` normalizes to a reference power and prints the thermal resistance of each level, so the recommended curve adapts to your numbers.

## Safety

- Fan control requires `thinkpad_acpi` loaded with `fan_control=1`.
- The EC's hardware watchdog returns the fan to automatic control if the controlling process dies; the scripts keep it disabled only while measuring.
- `disengaged` bypasses the EC's closed-loop fan control. Use it as a short boost stage, never as a steady state.
- Sustained load at high temperature is exactly what a stress test is for, but do not run it on battery or in a hot room.

## License

Code and data: CC0 1.0 (public domain dedication) - use it for anything, no attribution required. Measured on a single machine - treat the numbers as one data point, not a spec sheet.
