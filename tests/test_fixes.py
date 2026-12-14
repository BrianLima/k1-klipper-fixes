import os
import re
import shutil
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


class ConfigTest(unittest.TestCase):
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


class FixesTest(ConfigTest):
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


class UninstallTest(ConfigTest):
    def setUp(self):
        super().setUp()
        self.helper = os.path.join(self.dir.name, "helper-files")
        os.mkdir(self.helper)
        patch = mock.patch.object(apply_fixes, "HELPER", self.helper)
        patch.start()
        self.addCleanup(patch.stop)

    def install(self, stamp="20260101-000000"):
        shutil.copyfile(self.fans, self.fans + ".bak-" + stamp)
        self.apply()

    def uninstall(self):
        changes, backups = apply_fixes.plan_uninstall(self.dir.name)
        for path, (_, new, link) in changes.items():
            apply_fixes.put_back(path, new, link)
        return changes, backups

    def test_restores_the_exact_original(self):
        self.install()
        _, backups = self.uninstall()
        self.assertEqual(apply_fixes.read(self.fans), FANS)
        self.assertEqual(apply_fixes.read(self.printer), PRINTER)
        self.assertEqual(backups, [self.fans + ".bak-20260101-000000"])

    def test_restores_printer_without_saved_config(self):
        text = PRINTER.split("\n#*#")[0]
        self.write(self.printer, text)
        self.install()
        self.uninstall()
        self.assertEqual(apply_fixes.read(self.printer), text)

    def test_keeps_later_edits(self):
        self.install()
        fans = apply_fixes.read(self.fans)
        self.write(self.fans, fans.replace("PIN=fan0 VALUE=1",
                                           "PIN=fan0 VALUE=9"))
        self.write(self.printer, apply_fixes.read(self.printer).replace(
            "sensor_pin: PC5", "sensor_pin: PC9"))
        self.uninstall()
        self.assertEqual(apply_fixes.read(self.fans), FANS.replace(
            "PIN=fan0 VALUE=1", "PIN=fan0 VALUE=9"))
        self.assertEqual(apply_fixes.read(self.printer), PRINTER.replace(
            "sensor_pin: PC5", "sensor_pin: PC9"))

    def test_keeps_a_customized_macro(self):
        self.install()
        own = "[gcode_macro T0]\ngcode:\n  M117 hi\n\n"
        self.write(self.printer, re.sub(
            r"\[gcode_macro T0\].*?gcode:\n\n", own,
            apply_fixes.read(self.printer), flags=re.S))
        self.uninstall()
        text = apply_fixes.read(self.printer)
        self.assertIn(own, text)
        self.assertNotIn("BOX_", text)

    def test_stops_if_a_fixed_section_was_edited(self):
        self.install()
        self.write(self.fans, apply_fixes.read(self.fans).replace(
            "variable_target: 35.0", "variable_target: 50.0"))
        with self.assertRaises(SystemExit):
            apply_fixes.plan_uninstall(self.dir.name)

    def test_stops_without_a_backup(self):
        self.apply()
        with self.assertRaises(SystemExit):
            apply_fixes.plan_uninstall(self.dir.name)

    def test_restores_the_helper_script_link(self):
        target = os.path.join(self.helper, "fans-control.cfg")
        self.write(target, FANS)
        self.install()
        self.uninstall()
        self.assertTrue(os.path.islink(self.fans))
        self.assertEqual(apply_fixes.read(self.fans), FANS)

    def test_uses_the_oldest_backup_after_two_runs(self):
        shutil.copyfile(self.fans, self.fans + ".bak-20260101-000000")
        self.write(self.fans, apply_fixes.disable_soc_fan(FANS))
        self.install("20260102-000000")
        _, backups = self.uninstall()
        self.assertEqual(apply_fixes.read(self.fans), FANS)
        self.assertEqual(len(backups), 2)

    def test_undoes_the_first_version(self):
        self.install()
        fans = apply_fixes.read(self.fans)
        self.write(self.fans, fans.replace("#tachometer_pin:PC6\n\n",
                                           "#tachometer_pin:PC6\n#\n"))
        self.uninstall()
        self.assertEqual(apply_fixes.read(self.fans), FANS)

    def test_nothing_to_undo(self):
        self.assertEqual(self.uninstall(), ({}, []))


if __name__ == "__main__":
    unittest.main()
