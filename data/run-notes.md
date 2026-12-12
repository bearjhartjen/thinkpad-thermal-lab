# Run notes - what was running when the statistics were produced

- Fan control: `fanthink` daemon stopped for the duration; EC driven directly
  through `/proc/acpi/ibm/fan` (`level N`), EC watchdog disabled with
  `watchdog 0`, `thinkpad_acpi` loaded with `fan_control=1`.
- Load: `stress-ng --cpu 8 --metrics-brief --timeout N` (all 8 threads).
- CPU power management: intel_pstate in HWP mode, governor `powersave`,
  EPP `balance_performance`, ACPI platform profile `balanced` (Fedora `tuned` profile `balanced`).
- Sensors sampled every 2 s: coretemp `Package id 0`, thinkpad hwmon EC block,
  NVMe hwmon, Intel RAPL package energy, average `scaling_cur_freq`.
- Kernel `7.3.8-300.fc45.x86_64`, CPU: Intel Core i5-1145G7 (Tiger Lake, 4 cores / 8 threads).
- One root session was used; the scripts `scripts/as-run/` are the exact
  programs executed.
- Known bad runs, kept in the raw data on purpose: `C level 3` has 2 samples
  and hit 99 C; `C level 6` and `D level 6 balanced` ran at ~10 W because the
  CPU was sharing the machine; `D level 6 performance` ran at 26.4 W. Several
  tails were still drifting up to 5.4 C/min when the run ended. See `README.md`
  here and in the repository root.
