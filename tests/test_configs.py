import os
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

try:
    import tomllib
except ModuleNotFoundError:
    tomllib = None

FANTHINK = ROOT / "fanthink.toml"


@unittest.skipUnless(tomllib is not None, "tomllib unavailable (Python < 3.11)")
class TestFanthinkConfig(unittest.TestCase):
    def test_fanthink_rules(self):
        with FANTHINK.open("rb") as fh:
            data = tomllib.load(fh)
        general = data["general"]
        steps = data["step"]
        temps = [step["temp"] for step in steps]
        levels = [step["level"] for step in steps]
        self.assertEqual(temps, sorted(temps))
        self.assertTrue(all(b >= a for a, b in zip(levels, levels[1:])))
        self.assertEqual(levels[0], general["min_level"])
        self.assertGreater(general["boost_temp"], temps[-1])
        self.assertLess(general["boost_release"], general["boost_temp"])


class TestExamples(unittest.TestCase):
    @unittest.skipUnless((ROOT / "examples" / "thinkfan.yaml").exists(),
                         "examples/thinkfan.yaml not present")
    def test_thinkfan_yaml(self):
        path = ROOT / "examples" / "thinkfan.yaml"
        self.assertGreater(path.stat().st_size, 0)

    @unittest.skipUnless((ROOT / "examples" / "fancontrol.conf").exists(),
                         "examples/fancontrol.conf not present")
    def test_fancontrol_conf(self):
        path = ROOT / "examples" / "fancontrol.conf"
        self.assertGreater(path.stat().st_size, 0)


if __name__ == "__main__":
    unittest.main()