"""Camera-path tests with a real local HTTP server; no printer, movement, or GPU required."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from PIL import Image

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import u1io
import u1paths


def jpeg(size, color):
    f = io.BytesIO()
    Image.new("RGB", size, color).save(f, format="JPEG", quality=90)
    return f.getvalue()


FULL = jpeg((1920, 1080), "blue")
STOCK = jpeg((1920, 1080), "red")
LOW = jpeg((640, 480), "green")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_): pass

    def do_GET(self):
        self.server.requests.append(self.path)
        if self.path == "/custom/snapshot?action=snapshot": data = FULL
        elif self.path == "/low.jpg": data = LOW
        elif self.path.startswith("/server/files/camera/monitor.jpg"): data = STOCK
        elif self.path == "/webcam/snapshot.jpg" and self.server.fast: data = FULL
        elif self.path == "/stream":
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.end_headers()
            return
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class CameraConnectionTest(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.requests = []
        self.server.fast = False
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.host = "http://127.0.0.1:" + str(self.server.server_address[1])
        self.env = patch.dict(os.environ, {"U1_HOST": self.host}, clear=False)
        self.env.start()
        self.previous_host, self.previous_prefs = u1io.HOST, dict(u1io.CAMERA_PREFS)
        u1io.HOST = self.host
        self.configure()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        u1io.HOST = self.previous_host
        u1io.configure_camera(self.previous_prefs)
        self.env.stop()

    def configure(self, mode="auto", path="/webcam/snapshot.jpg", rtc="/webcam/webrtc"):
        u1io.configure_camera(dict(preference=mode, snapshot_path=path, webrtc_path=rtc))

    def test_extended_uses_custom_path_even_when_auto_detection_is_bypassed(self):
        self.configure("extended", "/custom/snapshot?action=snapshot", "/custom/webrtc")
        with patch.object(u1io, "detect_camera", side_effect=AssertionError("automatic detection")), \
             patch.object(u1io, "stock_wake", side_effect=AssertionError("stock fallback")):
            self.assertEqual(u1io.camera_mode(), "extended")
            self.assertEqual(u1io.snapshot(), FULL)
        self.assertEqual(set(self.server.requests), {"/custom/snapshot?action=snapshot"})
        self.assertEqual(u1io.webrtc_url(), self.host + "/custom/webrtc")

    def test_extended_failure_never_falls_back_to_stock(self):
        self.configure("extended", "/missing")
        with patch.object(u1io, "stock_wake", side_effect=AssertionError("stock fallback")):
            with self.assertRaisesRegex(RuntimeError, "Forced extended camera"):
                u1io.snapshot()
        self.assertEqual(u1io.camera_mode(), "extended")
        self.assertEqual(self.server.requests, ["/missing"])

    def test_low_resolution_is_reported_and_rejected(self):
        self.configure("extended", "/low.jpg")
        result = u1io.snapshot_probe()
        self.assertEqual((result["ok"], result["width"], result["height"]), (False, 640, 480))
        with self.assertRaisesRegex(RuntimeError, r"640 x 480"):
            u1io.snapshot()

    def test_absolute_url_and_multipart_detection(self):
        self.configure("extended", self.host + "/custom/snapshot?action=snapshot")
        self.assertEqual(u1io.snapshot(), FULL)
        self.configure("extended", "/stream")
        self.assertIn("MJPEG stream URL", u1io.snapshot_probe()["error"])

    def test_stock_mode_never_tries_fast_camera(self):
        self.server.fast = True
        self.configure("stock")
        with patch.object(u1io, "stock_wake", return_value=True), \
             patch.object(u1io, "fast_ok", side_effect=AssertionError("automatic upgrade")):
            self.assertEqual(u1io.snapshot(), STOCK)
        self.assertTrue(all(p.startswith("/server/files/camera/monitor.jpg") for p in self.server.requests))
        self.assertEqual(u1io.camera_mode(), "stock")

    def test_auto_still_falls_back_and_can_recover(self):
        self.configure("auto")
        with patch.object(u1io, "stock_wake", return_value=True):
            self.assertEqual(u1io.snapshot(), STOCK)
            self.assertEqual(u1io.camera_mode(), "stock")
            self.server.fast = True
            u1io._fast_try[0] = time.time() - u1io.FAST_RETRY - 1
            self.assertEqual(u1io.snapshot(), FULL)
            self.assertEqual(u1io.camera_mode(), "extended")

    def test_settings_and_subprocess_inheritance(self):
        self.configure("extended", "/custom/snapshot?action=snapshot", self.host + "/custom/webrtc")
        with tempfile.TemporaryDirectory() as d:
            env = dict(os.environ, U1_DATA=d, PYTHONPATH=str(TOOLS))
            config = dict(preference="extended", snapshot_path="/custom/snapshot?action=snapshot", webrtc_path=self.host + "/custom/webrtc")
            Path(d, "settings.json").write_text(json.dumps({"camera_" + k: v for k, v in config.items()}))
            child = "import json,u1io; print(json.dumps(u1io.CAMERA_PREFS)); assert u1io.camera_mode()=='extended'; assert u1io.snapshot_probe()['ok']"
            self.assertEqual(json.loads(subprocess.check_output([sys.executable, "-c", child], env=env, text=True)), config)
            # Restart without inherited camera environment: the preferences come back from settings.json.
            for key in (*u1paths.CAMERA_ENV.values(), "U1_CAMERA_MODE"):
                env.pop(key, None)
            self.assertEqual(json.loads(subprocess.check_output([sys.executable, "-c", child], env=env, text=True)), config)

    def test_path_validation(self):
        default = "/webcam/snapshot.jpg"
        self.assertEqual(u1io.validate_camera_path("", default), default)
        self.assertEqual(u1io.validate_camera_path("/webcam/?action=snapshot", default), "/webcam/?action=snapshot")
        for invalid in ("file:///etc/passwd", "//somehost/path", "http://user:pass@host/path", "/bad path", "/#fragment", "http://host:99999"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                u1io.validate_camera_path(invalid, default)


if __name__ == "__main__":
    unittest.main()
