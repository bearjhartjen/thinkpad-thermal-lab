import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "plot.py"


class TestPlot(unittest.TestCase):
    def test_plot_creates_three_svgs(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            result = subprocess.run(
                [sys.executable, str(SCRIPT), "--data", str(ROOT / "data"),
                 "--out", tmpdir],
                capture_output=True, text=True, cwd=str(ROOT),
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            svgs = sorted(Path(tmpdir).glob("*.svg"))
            self.assertEqual(len(svgs), 3, svgs)
            for path in svgs:
                root = ET.parse(path).getroot()
                self.assertTrue(root.tag.endswith("}svg") or root.tag == "svg",
                                "not an svg root: %s" % root.tag)


if __name__ == "__main__":
    unittest.main()