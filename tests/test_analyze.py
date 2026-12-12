import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "analyze.py"
SAMPLES = ROOT / "data" / "samples.jsonl"
SAMPLES_CSV = ROOT / "data" / "samples.csv"

try:
    import tomllib
except ModuleNotFoundError:
    tomllib = None


class TestAnalyze(unittest.TestCase):
    def _run(self, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            capture_output=True, text=True, cwd=str(ROOT),
        )

    def test_recommended_curve(self):
        result = self._run(str(SAMPLES), "--target", "85", "--toml")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("config check: PASS", result.stdout)

        self.assertTrue(
            any(re.match(r"\s*C\s+3\b", line) and "excluded" in line
                for line in result.stdout.splitlines()),
            "level-3 run not identified as excluded",
        )
        self.assertTrue(
            any(re.match(r"\s*C\s+6\b", line) and "excluded" in line
                for line in result.stdout.splitlines()),
            "level-6 run not identified as excluded",
        )

        if tomllib is None:
            self.skipTest("tomllib unavailable (Python < 3.11)")
        marker = "[fanthink.toml]"
        self.assertIn(marker, result.stdout)
        toml_text = result.stdout.split(marker, 1)[1].strip()
        data = tomllib.loads(toml_text)

        general = data["general"]
        steps = data["step"]
        temps = [step["temp"] for step in steps]
        levels = [step["level"] for step in steps]
        min_level = general["min_level"]
        max_level = general["max_level"]
        boost = general.get("boost_temp")
        release = general.get("boost_release")

        self.assertEqual(temps, sorted(temps))
        self.assertTrue(all(b > a for a, b in zip(temps, temps[1:])),
                        "step temps must be strictly ascending")
        self.assertTrue(all(b >= a for a, b in zip(levels, levels[1:])),
                        "step levels must be non-decreasing")
        self.assertEqual(levels[0], min_level)
        self.assertLessEqual(max(levels), max_level)
        if boost is not None:
            self.assertGreater(boost, temps[-1])
            self.assertLess(release, boost)

    def test_csv_output(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            csv_path = Path(tmpdir) / "out.csv"
            result = self._run(str(SAMPLES), "--csv", str(csv_path))
            self.assertEqual(result.returncode, 0, result.stderr)
            shipped_header = SAMPLES_CSV.read_text().splitlines()[0]
            written_header = csv_path.read_text().splitlines()[0]
            self.assertEqual(written_header, shipped_header)
            jsonl_rows = sum(1 for line in SAMPLES.read_text().splitlines()
                             if line.strip())
            written_rows = len(csv_path.read_text().splitlines()) - 1
            self.assertEqual(written_rows, jsonl_rows)

    def test_blank_lines_and_missing_rpm(self):
        content = (
            '{"phase":"C","level":"2","profile":"balanced","tag":"","ts":1.0,'
            '"temp":70.0,"watts":20.0}\n'
            "\n"
            '{"phase":"C","level":"2","profile":"balanced","tag":"","ts":2.0,'
            '"temp":71.0}\n'
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "samples.jsonl"
            path.write_text(content)
            result = self._run(str(path))
        combined = result.stdout + result.stderr
        self.assertNotIn("Traceback", combined)
        self.assertIn(result.returncode, (0, 1))

    def test_empty_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "empty.jsonl"
            path.write_text("")
            result = self._run(str(path))
        self.assertNotEqual(result.returncode, 0)
        combined = result.stdout + result.stderr
        self.assertNotIn("Traceback", combined)
        self.assertTrue(
            "no samples found" in combined.lower(),
            "expected a 'no samples found' message",
        )


if __name__ == "__main__":
    unittest.main()