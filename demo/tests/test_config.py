import unittest

from helpers import DEMO  # noqa: F401  (sets sys.path)
from netscope_demo import config
from netscope_demo.config import ValidationError, validate_params


class Boundaries(unittest.TestCase):
    def test_every_boundary_accepted(self):
        for pick in ("minimum", "maximum", "default"):
            raw = {p.key: getattr(p, pick) for p in config.PARAMS}
            self.assertEqual(validate_params(raw), raw)

    def test_just_outside_each_boundary_rejected(self):
        base = config.defaults()
        for p in config.PARAMS:
            for bad in (p.minimum - 1, p.maximum + 1, 0, -5, 10**9):
                if p.minimum <= bad <= p.maximum:
                    continue
                with self.subTest(param=p.key, value=bad):
                    with self.assertRaises(ValidationError) as cm:
                        validate_params({**base, p.key: bad})
                    self.assertIn(p.key, cm.exception.errors)

    def test_documented_ranges(self):
        want = {"users": (1, 200, 50), "spawn_rate": (1, 20, 5), "duration": (30, 300, 120),
                "min_replicas": (1, 10, 1), "max_replicas": (1, 10, 5), "cpu_target": (20, 100, 50)}
        got = {p.key: (p.minimum, p.maximum, p.default) for p in config.PARAMS}
        self.assertEqual(got, want)

    def test_wrong_types_rejected(self):
        base = config.defaults()
        for bad in (True, False, 5.0, 5.5, "5", None, [5], {"a": 1}):
            with self.subTest(value=bad):
                with self.assertRaises(ValidationError):
                    validate_params({**base, "users": bad})

    def test_missing_unknown_and_non_object(self):
        base = config.defaults()
        for raw in ({k: v for k, v in base.items() if k != "users"}, {**base, "extra": 1}, None, [], "x", 5):
            with self.subTest(raw=raw):
                with self.assertRaises(ValidationError):
                    validate_params(raw)

    def test_presets_are_valid(self):
        for name, preset in config.PRESETS.items():
            with self.subTest(preset=name):
                self.assertEqual(validate_params(preset), preset)
        self.assertEqual(set(config.PRESETS), {"light", "normal", "heavy"})


if __name__ == "__main__":
    unittest.main()
