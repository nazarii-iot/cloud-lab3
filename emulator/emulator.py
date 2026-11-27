"""Four simulated sensors, configurable independent intervals, bounded HTTP work."""
import argparse
import json
import logging
import os
from pathlib import Path
import random
import signal
import struct
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import requests

ROOT = Path(__file__).resolve().parent
LOG = logging.getLogger("emulator")
LOCAL = threading.local()


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def session():
    if not hasattr(LOCAL, "session"):
        LOCAL.session = requests.Session()
    return LOCAL.session


def load_config(path=None):
    path = Path(path) if path else (ROOT / "config.local.json" if (ROOT / "config.local.json").exists() else ROOT / "config.json")
    with path.open(encoding="utf-8-sig") as f:
        cfg = json.load(f)
    cfg["base_url"] = os.getenv("API_BASE_URL", cfg.get("base_url", "")).rstrip("/")
    cfg["api_key"] = os.getenv("API_KEY", cfg.get("api_key", ""))
    if not cfg["base_url"].startswith(("http://", "https://")) or not cfg["api_key"]:
        raise ValueError("Set API_BASE_URL and API_KEY or run scripts/configure.py after Terraform apply")
    if not 10 <= cfg["camera"]["interval_seconds"] <= 30:
        raise ValueError("Camera interval must be 10-30 seconds")
    types = [s["sensor_type"] for s in cfg["sensors"]]
    if sorted(types) != ["humidity", "light", "temperature"]:
        raise ValueError("Configure exactly one temperature, humidity and light sensor")
    ids = [s["sensor_id"] for s in cfg["sensors"]] + [cfg["camera"]["sensor_id"]]
    if len(set(ids)) != len(ids):
        raise ValueError("Sensor identifiers must be unique")
    for sensor in cfg["sensors"]:
        if not 20 <= sensor["interval_ms"] <= 100:
            raise ValueError("Sensor interval must be 20-100 ms")
    return cfg


def measurement(sensor):
    kind = sensor["sensor_type"]
    if kind == "temperature":
        value, unit = round(random.uniform(60, 90), 2), "F"
    elif kind == "humidity":
        value, unit = round(random.uniform(30, 90), 2), "%"
    elif kind == "light":
        value, unit = round(random.uniform(0, 25000), 2), "lux"
    else:
        raise ValueError(f"Unknown sensor {kind}")
    return {"sensor_id": sensor["sensor_id"], "sensor_type": kind, "value": value, "unit": unit,
            "location": sensor["location"], "measured_at": now()}


def make_png(width=320, height=240):
    """A real synthetic RGB PNG frame (gradient + a moving bright rectangle)."""
    offset = int(time.time() * 30) % width
    rows = []
    for y in range(height):
        row = bytearray([0])  # PNG filter: None
        for x in range(width):
            if (x - offset) % width < 40 and 80 <= y < 150:
                row.extend((245, 225, 95))
            else:
                row.extend(((x * 255 // width), (y * 255 // height), (x + y) % 256))
        rows.append(bytes(row))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(b"".join(rows), 6)) + chunk(b"IEND", b"")


def send_measurement(cfg, data):
    response = session().post(cfg["base_url"] + "/measurements", json=data, headers={"x-api-key": cfg["api_key"]}, timeout=(3, 10))
    if response.status_code != 202:
        raise RuntimeError(f"POST /measurements returned HTTP {response.status_code}: {response.text[:160]}")
    return response.json()["message_id"]


def send_camera(cfg, camera=None):
    camera = camera or cfg["camera"]
    captured_at = now()
    frame = make_png()
    if not 1 <= len(frame) <= 1024 * 1024:
        raise RuntimeError("Image too large")
    headers = {"x-api-key": cfg["api_key"]}
    response = session().post(cfg["base_url"] + "/camera/upload-url", json={"sensor_id": camera["sensor_id"], "size": len(frame), "content_type": "image/png"}, headers=headers, timeout=(3, 10))
    response.raise_for_status()
    ticket = response.json()
    put = session().put(ticket["upload_url"], data=frame, headers=ticket["headers"], timeout=(3, 15))
    if put.status_code != 200:
        raise RuntimeError(f"S3 PUT failed: HTTP {put.status_code}")  # Do not log signed URL.
    data = {"sensor_id": camera["sensor_id"], "sensor_type": "camera", "value": len(frame), "unit": "bytes",
            "location": camera["location"], "measured_at": captured_at, "object_key": ticket["object_key"]}
    send_measurement(cfg, data)
    return data


class Counters:
    def __init__(self, ids):
        self.lock = threading.Lock()
        self.counts = {sid: {"sent": 0, "errors": 0} for sid in ids}

    def add(self, sid, key):
        with self.lock:
            self.counts[sid][key] += 1
            return self.counts[sid][key]

    def snapshot(self):
        with self.lock:
            return {sid: dict(c) for sid, c in self.counts.items()}


def run(cfg, duration):
    stop = threading.Event()
    counters = Counters([s["sensor_id"] for s in cfg["sensors"]] + [cfg["camera"]["sensor_id"]])
    # Do not build a backlog of scalar requests during a network slowdown.
    slots = threading.BoundedSemaphore(32)
    pacing = {s["sensor_id"]: threading.Lock() for s in cfg["sensors"]}
    last_start = {s["sensor_id"]: 0.0 for s in cfg["sensors"]}
    deadline = time.monotonic() + duration

    def on_signal(signum, frame):
        stop.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, on_signal)

    def report_error(sid, exc):
        count = counters.add(sid, "errors")
        if count <= 3 or count % 100 == 0:
            # Exceptions from requests can contain URLs; don't log them.
            LOG.warning("%s: %s (error %d)", sid, type(exc).__name__, count)

    def deliver(sensor, data):
        sid = sensor["sensor_id"]
        try:
            # A delayed worker must not start requests for this sensor in a burst.
            with pacing[sid]:
                delay = last_start[sid] + sensor["interval_ms"] / 1000 - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                last_start[sid] = time.monotonic()
            send_measurement(cfg, data)
            counters.add(sid, "sent")
        except Exception as exc:
            report_error(sid, exc)
        finally:
            slots.release()

    def scheduled(interval, job):
        tick = time.monotonic()
        while not stop.is_set() and tick < deadline:
            if stop.wait(max(0, tick - time.monotonic())) or time.monotonic() >= deadline:
                break
            job()
            tick += interval
            # Never send catch-up bursts after system sleep or a slow camera request.
            if tick < time.monotonic():
                tick = time.monotonic() + interval

    with ThreadPoolExecutor(max_workers=32) as pool:
        def scalar(sensor):
            def enqueue():
                if slots.acquire(blocking=False):
                    pool.submit(deliver, sensor, measurement(sensor))
                else:
                    counters.add(sensor["sensor_id"], "errors")
            scheduled(sensor["interval_ms"] / 1000, enqueue)

        def camera():
            def shoot():
                sid = cfg["camera"]["sensor_id"]
                try:
                    send_camera(cfg)
                    counters.add(sid, "sent")
                except Exception as exc:
                    report_error(sid, exc)
            scheduled(cfg["camera"]["interval_seconds"], shoot)

        threads = [threading.Thread(target=scalar, args=(sensor,)) for sensor in cfg["sensors"]]
        threads.append(threading.Thread(target=camera))
        for thread in threads:
            thread.start()
        while not stop.wait(min(5, max(0, deadline - time.monotonic()))):
            LOG.info("Counters: %s", json.dumps(counters.snapshot()))
            if time.monotonic() >= deadline:
                break
        stop.set()
        for thread in threads:
            thread.join()
    result = counters.snapshot()
    LOG.info("FINAL %s", json.dumps(result))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", help="Path to JSON config; defaults to config.local.json, then config.json")
    parser.add_argument("--duration", type=int, default=300, help="Duration in seconds (300-600 for lab; short runs for tests)")
    args = parser.parse_args()
    if not 1 <= args.duration <= 600:
        parser.error("duration must be 1-600 seconds")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = load_config(args.config)
    result = run(cfg, args.duration)
    if not all(c["sent"] for c in result.values()):
        raise SystemExit("At least one sensor sent no successful measurements; check configuration and cloud logs")


if __name__ == "__main__":
    main()
