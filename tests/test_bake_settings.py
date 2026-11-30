"""Humanoid bake panel settings (no Maya):  python -I tests/test_bake_settings.py -v"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flowhmr_bridge"))
import bake_settings  # noqa: E402  (imported directly, like mapping: the module needs no Maya)

LIMBS = ("arm_L", "arm_R", "leg_L", "leg_R")


class Defaults(unittest.TestCase):
    def test_empty_settings_are_all_fk(self):
        result = bake_settings.normalized_settings()
        self.assertEqual(result["modes"], dict.fromkeys(bake_settings.MODE_LABELS, "fk"))
        self.assertEqual(result["globals"], dict.fromkeys(bake_settings.GLOBAL_CONTROLS))
        self.assertEqual(result["z_only"], dict.fromkeys(LIMBS, False))

    def test_old_flags_fill_both_sides(self):
        elbows = bake_settings.normalized_settings(z_only=True)["z_only"]
        self.assertEqual(elbows, {"arm_L": True, "arm_R": True, "leg_L": False, "leg_R": False})
        knees = bake_settings.normalized_settings(z_only_knees=True)["z_only"]
        self.assertEqual(knees, {"arm_L": False, "arm_R": False, "leg_L": True, "leg_R": True})

    def test_input_is_not_changed(self):
        saved = {"modes": {"arm_L": "ik"}}
        bake_settings.normalized_settings(saved)
        self.assertEqual(saved, {"modes": {"arm_L": "ik"}})


class Merge(unittest.TestCase):
    def test_saved_values_override_old_flags(self):
        saved = {"z_only": {"arm_L": False, "leg_R": True}}
        result = bake_settings.normalized_settings(saved, z_only=True)
        self.assertEqual(result["z_only"], {"arm_L": False, "arm_R": True, "leg_L": False, "leg_R": True})

    def test_partial_settings_keep_defaults(self):
        result = bake_settings.normalized_settings({"modes": {"spine": "ik"}, "globals": {"head": 10}})
        self.assertEqual(result["modes"]["spine"], "ik")
        self.assertEqual(result["modes"]["arm_L"], "fk")
        self.assertEqual(result["globals"]["head"], 10)
        self.assertIsNone(result["globals"]["neck"])

    def test_unknown_keys_are_ignored(self):
        result = bake_settings.normalized_settings({"modes": {"tail": "ik"}, "extra": {"x": 1}})
        self.assertNotIn("tail", result["modes"])
        self.assertNotIn("extra", result)

    def test_json_round_trip(self):
        # The panel stores its settings as JSON in a Maya optionVar.
        saved = {"modes": {"leg_R": "ik"}, "globals": {"shoulder_L": 2.5, "hip_R": 0}, "z_only": {"arm_R": True}}
        once = bake_settings.normalized_settings(saved)
        self.assertEqual(bake_settings.normalized_settings(json.loads(json.dumps(once))), once)

    def test_global_range_ends_are_allowed(self):
        result = bake_settings.normalized_settings({"globals": {"neck": 0, "head": 10.0}})
        self.assertEqual((result["globals"]["neck"], result["globals"]["head"]), (0, 10.0))


class Invalid(unittest.TestCase):
    def check(self, settings):
        with self.assertRaises(ValueError):
            bake_settings.normalized_settings(settings)

    def test_not_a_dict(self):
        self.check(["fk"])

    def test_group_not_a_dict(self):
        self.check({"modes": "ik"})

    def test_unknown_mode(self):
        self.check({"modes": {"arm_L": "blend"}})

    def test_global_out_of_range(self):
        self.check({"globals": {"head": 10.5}})
        self.check({"globals": {"hip_L": -1}})

    def test_global_not_a_number(self):
        self.check({"globals": {"head": "10"}})

    def test_z_only_not_a_bool(self):
        self.check({"z_only": {"leg_L": 1}})


if __name__ == "__main__":
    unittest.main()
