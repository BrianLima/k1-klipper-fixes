import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import apply_fixes

FANS = """[duplicate_pin_override]
pins: PC0, PC5, PB2, PC6

[temperature_fan chamber_fan]
pin: PC0

[temperature_fan soc_fan]
pin: PB2
tachometer_pin:PC6

[gcode_macro M141]
gcode:
  {% if printer["temperature_fan chamber_fan"].speed > 0.0 %}
  {% endif %}

[gcode_macro M191]
gcode:
  TEMPERATURE_WAIT SENSOR="temperature_fan chamber_fan" MINIMUM=40

[gcode_macro M106]
gcode:
  SET_PIN PIN=fan0 VALUE=1
"""

PRINTER = """[temperature_sensor chamber_temp]
sensor_pin: PC5

[output_pin fan1]
pin: PC0

#*# <---------------------- SAVE_CONFIG ---------------------->
#*# [input_shaper]
"""


class FixesTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.fans = os.path.join(self.dir.name, "Helper-Script",
                                 "fans-control.cfg")
        self.printer = os.path.join(self.dir.name, "printer.cfg")
        os.mkdir(os.path.dirname(self.fans))
        self.write(self.fans, FANS)
        self.write(self.printer, PRINTER)

    def write(self, path, text):
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def apply(self):
        changes = apply_fixes.plan(self.dir.name)
        for path, (_, new) in changes.items():
            apply_fixes.replace_file(path, new)
        return changes

    def test_conflicting_fans_are_disabled(self):
        self.apply()
        sections = apply_fixes.config_sections(self.dir.name)
        self.assertNotIn("temperature_fan soc_fan", sections)
        self.assertNotIn("temperature_fan chamber_fan", sections)
        self.assertIn("delayed_gcode chamber_fan_control", sections)
        live = [line for line in apply_fixes.read(self.fans).splitlines()
                if not line.startswith("#")]
        self.assertNotIn("temperature_fan chamber_fan", "\n".join(live))
        self.assertIn("  SET_PIN PIN=fan0 VALUE=1", live)

    def test_macros_go_above_save_config(self):
        self.apply()
        text = apply_fixes.read(self.printer)
        for name in ("T0", "BOX_SET_PRE_LOADING"):
            self.assertLess(text.index("[gcode_macro %s]" % name),
                            text.index("SAVE_CONFIG"))
        self.assertTrue(text.endswith(PRINTER[PRINTER.index("#*#"):]))

    def test_existing_macro_is_not_duplicated(self):
        self.write(self.printer, "[gcode_macro T0]\ngcode:\n\n" + PRINTER)
        self.apply()
        self.assertEqual(
            apply_fixes.read(self.printer).count("[gcode_macro T0]"), 1)

    def test_second_run_changes_nothing(self):
        self.assertEqual(len(self.apply()), 2)
        self.assertEqual(self.apply(), {})

    def test_symlink_target_is_untouched(self):
        target = os.path.join(self.dir.name, "original")
        os.rename(self.fans, target)
        os.symlink(target, self.fans)
        self.apply()
        self.assertFalse(os.path.islink(self.fans))
        self.assertEqual(apply_fixes.read(target), FANS)

    def test_chamber_fix_needs_its_sensor(self):
        self.write(self.printer, "[printer]\n")
        self.apply()
        sections = apply_fixes.config_sections(self.dir.name)
        self.assertIn("temperature_fan chamber_fan", sections)
        self.assertNotIn("temperature_fan soc_fan", sections)

    def test_only_mips_printers_run_by_default(self):
        with mock.patch("platform.machine", return_value="mips"):
            apply_fixes.check_model(force=False)
        with mock.patch("platform.machine", return_value="armv7l"):
            apply_fixes.check_model(force=True)
            with self.assertRaises(SystemExit):
                apply_fixes.check_model(force=False)


if __name__ == "__main__":
    unittest.main()
