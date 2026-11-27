"""Read Terraform outputs, save local emulator config, update the public URL in README."""
import json
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def outputs():
    result = subprocess.run(["terraform", "output", "-json"], cwd=ROOT / "terraform", check=True, capture_output=True, encoding="utf-8")
    return {key: value["value"] for key, value in json.loads(result.stdout).items()}


def main():
    values = outputs()
    cfg = json.loads((ROOT / "emulator" / "config.json").read_text(encoding="utf-8"))
    cfg.update(base_url=values["api_url"], api_key=values["api_key"])
    path = ROOT / "emulator" / "config.local.json"
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    path.chmod(0o600)
    readme = ROOT / "README.md"
    text = readme.read_text(encoding="utf-8")
    text = re.sub(r"<!-- API_URL_START -->.*?<!-- API_URL_END -->", f"<!-- API_URL_START -->\n`{values['ingest_url']}`\n<!-- API_URL_END -->", text, flags=re.S)
    readme.write_text(text, encoding="utf-8")
    print("Public ingest URL:", values["ingest_url"])
    print("Local configuration saved to emulator/config.local.json (ignored by Git).")


if __name__ == "__main__":
    main()
