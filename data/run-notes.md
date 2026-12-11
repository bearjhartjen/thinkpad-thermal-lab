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
