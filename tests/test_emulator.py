"""Exercise the actual emulator HTTP calls using a local receiver and fake S3 PUT."""
import json
import os
from pathlib import Path
import struct
import sys
import threading
import time
import unittest
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "emulator"))
import emulator


class Receiver(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def reply(self, code, data=None):
        body = json.dumps(data).encode() if data is not None else b""
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.headers.get("x-api-key") != "local-test-key":
            return self.reply(401)
        if self.path == "/camera/upload-url":
            key = f"camera/{data['sensor_id']}/{uuid4().hex}.png"
            return self.reply(200, {"upload_url": self.server.base + "/upload/" + key, "object_key": key,
                "headers": {"Content-Type": "image/png", "Content-Length": str(data["size"]), "If-None-Match": "*"}})
        if self.path == "/measurements":
            with self.server.lock:
                self.server.events.append(data)
            return self.reply(202, {"message_id": uuid4().hex})
        return self.reply(404)

    def do_PUT(self):
        data = self.rfile.read(int(self.headers["Content-Length"]))
        if not self.path.startswith("/upload/") or self.headers.get("If-None-Match") != "*":
            return self.reply(400)
        key = self.path.removeprefix("/upload/")
        with self.server.lock:
            if key in self.server.images:
                return self.reply(412)
            self.server.images[key] = data
        return self.reply(200)


class EmulatorTest(unittest.TestCase):
    def test_png(self):
        data = emulator.make_png()
        self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
        self.assertLess(len(data), 1048576)
        pos, compressed = 8, b""
        while pos < len(data):
            size = struct.unpack(">I", data[pos:pos+4])[0]
            typ, payload = data[pos+4:pos+8], data[pos+8:pos+8+size]
            crc = struct.unpack(">I", data[pos+8+size:pos+12+size])[0]
            self.assertEqual(zlib.crc32(typ + payload) & 0xffffffff, crc)
            if typ == b"IDAT":
                compressed += payload
            pos += size + 12
        self.assertEqual(len(zlib.decompress(compressed)), 240 * (320 * 3 + 1))

    def test_independent_send_pacing(self):
        cfg = json.loads((Path(emulator.__file__).parent / "config.json").read_text(encoding="utf-8"))
        starts = {s["sensor_id"]: [] for s in cfg["sensors"]}
        def send(cfg, data):
            starts[data["sensor_id"]].append(time.monotonic())
            time.sleep(0.08)
            return "id"
        with patch.object(emulator, "send_measurement", side_effect=send), patch.object(emulator, "send_camera", return_value={}):
            counts = emulator.run(cfg, 0.5)
        for sensor in cfg["sensors"]:
            values = starts[sensor["sensor_id"]]
            self.assertGreater(len(values), 3)
            self.assertEqual(counts[sensor["sensor_id"]]["errors"], 0)
            for a, b in zip(values, values[1:]):
                self.assertGreaterEqual(b - a, sensor["interval_ms"] / 1000 - 0.003)

    def test_four_sensors_local_http(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
        server.events, server.images, server.lock = [], {}, threading.Lock()
        server.base = f"http://127.0.0.1:{server.server_port}"
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            cfg = json.loads((Path(emulator.__file__).parent / "config.json").read_text(encoding="utf-8"))
            cfg.update(base_url=server.base, api_key="local-test-key")
            counts = emulator.run(cfg, 1.2)
            for sensor in cfg["sensors"]:
                self.assertGreater(counts[sensor["sensor_id"]]["sent"], 3)
                self.assertEqual(counts[sensor["sensor_id"]]["errors"], 0)
            self.assertEqual(counts["camera-01"], {"sent": 1, "errors": 0})
            self.assertEqual(sum(x["sent"] for x in counts.values()), len(server.events))
            cam = next(x for x in server.events if x["sensor_type"] == "camera")
            self.assertEqual(cam["value"], len(server.images[cam["object_key"]]))
            self.assertTrue(server.images[cam["object_key"]].startswith(b"\x89PNG"))
            self.assertEqual({x["sensor_type"] for x in server.events}, {"temperature", "humidity", "light", "camera"})
        finally:
            server.shutdown()
            server.server_close()
            worker.join()


if __name__ == "__main__":
    unittest.main()
