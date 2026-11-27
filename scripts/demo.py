"""Run real AWS acceptance checks after deployment; --dlq demonstrates the redrive."""
import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "emulator"))
from emulator import load_config, make_png, now


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def event(sid, kind="temperature", value=68, unit="F", measured_at=None):
    return {"sensor_id": sid, "sensor_type": kind, "value": value, "unit": unit,
            "location": {"lat": 49.8397, "lon": 24.0297}, "measured_at": measured_at or now()}


class Demo:
    def __init__(self, cfg):
        self.cfg = cfg
        self.base = cfg["base_url"]
        self.headers = {"x-api-key": cfg["api_key"]}
        self.session = requests.Session()
        self.tag = uuid4().hex[:10]

    def post(self, data, status=202):
        r = self.session.post(self.base + "/measurements", json=data, headers=self.headers, timeout=15)
        require(r.status_code == status, f"Expected HTTP {status}, got {r.status_code}: {r.text[:500]}")
        return r.json()

    def history(self, sid, source="sql", **params):
        try:
            r = self.session.get(f"{self.base}/sensors/{sid}/history", params={"source": source, "limit": 20, **params}, headers=self.headers, timeout=32)
        except (requests.Timeout, requests.ConnectionError):
            return None
        if r.status_code in (429, 502, 503, 504):
            return None
        r.raise_for_status()
        return r.json()

    def wait_history(self, sid, source="sql", count=1):
        deadline = time.monotonic() + 150
        while time.monotonic() < deadline:
            rows = self.history(sid, source)
            if rows is not None and len(rows) >= count:
                return rows
            time.sleep(3)
        raise RuntimeError(f"No {source} history for {sid}; inspect processor logs and queue")

    def smoke(self):
        sid = "demo-temperature-" + self.tag
        a = event(sid, measured_at=(datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(timespec="microseconds").replace("+00:00", "Z"))
        b = event(sid, value=212)
        unauth = self.session.post(self.base + "/measurements", json=a, timeout=15)
        require(unauth.status_code == 401, "Missing API key should return 401")
        self.post({"sensor_id": sid}, 400)
        m1, m2 = self.post(a), self.post(a)
        require(m1["message_id"] != m2["message_id"], "Expected distinct SQS IDs for two POSTs")
        self.post(b)
        print("PASS: 401, 400, 202 and two deliveries of the same measurement")
        hum, light = "demo-humidity-" + self.tag, "demo-light-" + self.tag
        self.post(event(hum, "humidity", 115, "%"))
        self.post(event(light, "light", -4, "lux"))
        sql = self.wait_history(sid, count=2)
        raw = self.wait_history(sid, "nosql", count=2)
        require(len(sql) == len(raw) == 2, "Duplicate measurement appeared in storage")
        require(sql[0]["measured_at"] == b["measured_at"] and sql[1]["measured_at"] == a["measured_at"], "Wrong history order")
        require(abs(sql[1]["value"] - 20) < 0.001 and sql[1]["unit"] == "C", "F to C conversion failed")
        require(sql[0]["anomaly"] is True, "Temperature anomaly missing")
        require(raw[1] == a, "Raw data was changed")
        require(self.wait_history(hum)[0]["anomaly"] is True, "Humidity anomaly missing")
        require(self.wait_history(light)[0]["anomaly"] is True, "Light anomaly missing")
        for source in ("sql", "nosql"):
            filtered = self.history(sid, source, **{"from": a["measured_at"], "to": a["measured_at"], "limit": 1})
            require(filtered is not None and len(filtered) == 1 and filtered[0]["measured_at"] == a["measured_at"], f"{source} filter failed")
        print("PASS: all three handlers, raw/SQL history, time filter, idempotence and anomalies")
        print("SQL example:", json.dumps(sql, ensure_ascii=False))
        print("Raw example:", json.dumps(raw, ensure_ascii=False))
        self.camera()
        print("ALL SMOKE CHECKS PASSED")

    def camera(self):
        sid = "demo-camera-" + self.tag
        png = make_png()
        self_url = self.base + "/camera/upload-url"
        r = self.session.post(self_url, json={"sensor_id": sid, "size": 1048577, "content_type": "image/png"}, headers=self.headers, timeout=15)
        require(r.status_code == 400, "Oversize upload must be rejected")
        r = self.session.post(self_url, json={"sensor_id": sid, "size": len(png), "content_type": "image/png"}, headers=self.headers, timeout=15)
        r.raise_for_status()
        ticket = r.json()
        first = self.session.put(ticket["upload_url"], headers=ticket["headers"], data=png, timeout=20)
        require(first.status_code == 200, f"First PUT failed: HTTP {first.status_code} {first.text[:500]}")
        second = self.session.put(ticket["upload_url"], headers=ticket["headers"], data=png, timeout=20)
        require(second.status_code == 412, f"Second PUT must fail with 412; got {second.status_code}")
        data = event(sid, "camera", len(png), "bytes")
        data["object_key"] = ticket["object_key"]
        self.post(data)
        for source in ("sql", "nosql"):
            item = self.wait_history(sid, source)[0]
            require(item["object_key"] == ticket["object_key"], "Wrong image key")
            downloaded = self.session.get(item["download_url"], timeout=20)
            require(downloaded.status_code == 200 and downloaded.content == png, "Signed download failed")
        print("PASS: S3 camera, 1 MiB limit, non-overwriting upload, signed downloads from both histories")
        print("Image key:", ticket["object_key"])

    def dlq(self, profile):
        queue = subprocess.run(["terraform", "output", "-raw", "dlq_url"], cwd=ROOT / "terraform", check=True, capture_output=True, text=True).stdout.strip()
        sid = "demo-dlq-" + self.tag
        poison = event(sid, unit="bad-unit", measured_at=(datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(timespec="microseconds").replace("+00:00", "Z"))
        good = event(sid)
        bad_id = self.post(poison)["message_id"]
        self.post(good)
        print("Poison accepted by ingress, SQS message ID:", bad_id, flush=True)
        rows = self.wait_history(sid)
        require(any(x["measured_at"] == good["measured_at"] for x in rows), "Valid data did not reach Aurora")
        require(all(x["measured_at"] != poison["measured_at"] for x in rows), "Poison reached processed database")
        print("PASS: valid measurement processed; waiting for SQS to move the poison to DLQ (3 receives, visibility 181 s).", flush=True)
        deadline = time.monotonic() + 680
        command = ["aws", "sqs", "receive-message", "--queue-url", queue, "--region", "eu-north-1", "--max-number-of-messages", "10", "--wait-time-seconds", "20", "--visibility-timeout", "30", "--output", "json", "--no-cli-pager"]
        if profile:
            command += ["--profile", profile]
        while time.monotonic() < deadline:
            result = subprocess.run(command, check=True, capture_output=True, text=True)
            for message in json.loads(result.stdout or "{}").get("Messages", []):
                try:
                    data = json.loads(message["Body"])
                except ValueError:
                    continue
                if data == poison:
                    print("PASS: poison found in DLQ (not deleted):", json.dumps(data, ensure_ascii=False))
                    print("DLQ CHECK PASSED")
                    return
        raise RuntimeError("Poison not observed before timeout; check SQS DLQ and processor CloudWatch logs")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dlq", action="store_true", help="Run the DLQ demonstration instead of smoke checks")
    p.add_argument("--profile", default=os.environ.get("AWS_PROFILE", "lab1-admin"))
    p.add_argument("--config")
    args = p.parse_args()
    demo = Demo(load_config(args.config))
    if args.dlq:
        demo.dlq(args.profile)
    else:
        demo.smoke()


if __name__ == "__main__":
    main()
