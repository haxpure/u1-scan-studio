"""Offline regression tests: no connection to a printer is made."""
import copy
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import u1io
import u1paths

STATUS = dict(
    toolhead=dict(position=[10, 10, 56, 0], homed_axes="xyz",
                  axis_minimum=[0, 0, -6, 0], axis_maximum=[271, 335, 275, 0]),
    gcode_move=dict(position=[10, 10, 56, 0], gcode_position=[10, 10, 55, 0],
                    absolute_coordinates=True),
    bed_mesh=dict(mesh_matrix=[[0, 0], [0, 0]]),
    print_stats=dict(state="standby"),
)

class TestZSafety(unittest.TestCase):
    def setUp(self):
        self.st = copy.deepcopy(STATUS)
        self.guard = patch.multiple(u1io, Z_LIMIT=195, Z_MAX=195)
        self.guard.start(); self.addCleanup(self.guard.stop)
        self.read = patch.object(u1io, "query", side_effect=lambda *a, **k: {"status": self.st})
        self.read.start(); self.addCleanup(self.read.stop)
        self.post = patch.object(u1io.urllib.request, "build_opener")
        self.opener = self.post.start(); self.addCleanup(self.post.stop)
        self.opener.return_value.open.return_value.read.return_value = b'{"result":"ok"}'

    def blocked(self, code):
        with self.assertRaises(u1io.MotionSafetyError):
            u1io.gcode(code)
        self.opener.assert_not_called()

    def test_allowed_absolute(self):
        u1io.gcode("G90\nG0 Z195 F900\nM400")
        self.opener.return_value.open.assert_called_once()

    def test_user_limit(self):
        self.blocked("G90\nG0 Z255 F900")

    def test_unconfirmed(self):
        u1io.Z_LIMIT = None
        self.blocked("G0 Z55")

    def test_unhomed(self):
        self.st["toolhead"]["homed_axes"] = ""
        self.blocked("G0 Z55")

    def test_relative_cumulative(self):
        self.blocked("G91\nG1 Z100\nG1 Z50\nG90")

    def test_relative_safe(self):
        u1io.gcode("G91\nG1 Z10\nG90")
        self.opener.return_value.open.assert_called_once()

    def test_relative_unexpected(self):
        self.st["gcode_move"]["absolute_coordinates"] = False
        self.blocked("G0 Z100")

    def test_absolute_after_relative(self):
        self.st["gcode_move"]["absolute_coordinates"] = False
        u1io.gcode("G90\nG0 Z195")
        self.opener.return_value.open.assert_called_once()

    def test_firmware_limit_with_offset_and_mesh(self):
        u1io.Z_LIMIT = u1io.Z_MAX = 255
        self.st["gcode_move"]["position"][2] = 60
        self.st["bed_mesh"]["mesh_matrix"] = [[12]]
        self.blocked("G90\nG0 Z255")

    def test_mixed_origin_change(self):
        self.blocked("G92 Z0\nG0 Z195")

    def test_unavailable_state(self):
        del self.st["bed_mesh"]
        self.blocked("G0 Z55")

    def test_printing(self):
        self.st["print_stats"]["state"] = "printing"
        self.blocked("G0 Z55")

    def test_current_exceeds_limit(self):
        self.st["gcode_move"]["gcode_position"][2] = 205
        self.blocked("G90\nG0 Z100")

    def test_post_move_mismatch(self):
        with self.assertRaises(u1io.MotionSafetyError):
            u1io.verify_z(80)

    def test_post_move_success(self):
        u1io.verify_z(55)

    def test_stop_marker_between_sweep_moves(self):
        with tempfile.TemporaryDirectory() as d:
            station = Path(d) / "ref" / "r0"
            station.mkdir(parents=True)
            u1io.check_sweep_stop(str(station))
            (Path(d) / "STOP").touch()
            with self.assertRaises(u1io.MotionSafetyError):
                u1io.check_sweep_stop(str(station))

    def test_settings_isolated_per_printer(self):
        with tempfile.TemporaryDirectory() as d, patch.multiple(u1paths, DATA=d, SETTINGS=os.path.join(d, "settings.json")):
            self.assertIsNone(u1paths.z_limit("http://printer-a"))
            u1paths.save_z_limit("http://printer-a", 195)
            self.assertEqual(u1paths.z_limit("http://printer-a"), 195)
            self.assertIsNone(u1paths.z_limit("http://printer-b"))
            for bad in (None, True, 275, 0, 195.5, float("nan"), float("inf")):
                with self.assertRaises(ValueError):
                    u1paths.save_z_limit("http://printer-b", bad)

if __name__ == "__main__":
    unittest.main()
