# data/ - what is here and how far to trust it

Collected in December 2026 on the reference machine: ThinkPad T14 Gen 2i
(20W1), i5-1145G7, Fedora Linux, kernel 7.3.8. The exact programs executed are
in `../scripts/as-run/`; the top-level scripts are the cleaned-up, configurable
versions.

## Files

| file | content |
|---|---|
| `samples.jsonl` | One JSON object per 2 s sample from the load phases. Fields: `phase`, `level`, `profile`, `tag`, `ts` (epoch seconds), `temp` (CPU package C), `ec_temp` (EC CPU sensor C), `rpm`, `ec_level`, `watts` (RAPL package), `mhz` (average core clock). |
| `samples.csv` | The same rows flattened: `temp` -> `temp_c`, `ec_temp` -> `ec_temp_c`. Regenerate with `python3 scripts/analyze.py data/samples.jsonl --csv data/samples.csv`. |
| `summary.json` | Per-phase medians written by the measurement run, plus `fan_table` (phase A RPM per level). |
| `dynamics.jsonl` | Fan step-response rows: `tag`, `t`, `rpm`, `ec_level`, `temp`, `coretemp`, `thinkpad`, `nvme`, `watts`, `mhz`, `ac`. |
| `environment.json` | Kernel, CPU, governor, EPP, platform profile, stress-ng and Python versions of the reference machine. Your machine will differ. |
| `run-notes.md` | What was running while the data was collected, and the known bad runs. |

## Phases

- **A** - fan RPM per EC level at (nominally) idle. Only the RPM table survives
  into `summary.json`; the machine was warm during this phase (75-83 C), so the
  temperature column is not an idle baseline. Level 0 is skipped on purpose:
  the EC overrides a stopped fan once the machine is warm.
- **B** - the EC's own automatic curve under sustained load.
- **C** - a fixed EC level under sustained load.
- **D** - platform profile comparison at a fixed level.

## Known caveats

Read `run-notes.md` as well. In short:

- `C level 3` recorded only 2 samples and hit 99 C; it is not a steady state.
- `C level 6`, `D level 6 balanced` ran at about 10 W (the CPU was sharing the
  machine), so they are not comparable with the ~20 W runs.
- `D level 6 performance` ran at 26.4 W, outside the reference band.
- Several tails were still drifting up to 5.4 C/min when the run ended, so
  their medians are approximations, not equilibrium values.

`scripts/analyze.py` excludes runs with too few samples, a guard hit or a power
far from the reference, and flags drifting ones. Do not edit the raw files:
they are the record. Put derived results in new files.
