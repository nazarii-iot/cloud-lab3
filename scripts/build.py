"""Build a Linux-compatible Lambda source tree on Windows, macOS or Linux."""
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / ".build"


def main():
    BUILD.mkdir(exist_ok=True)
    pending = BUILD / "functions.tmp"
    target = BUILD / "functions"
    if pending.exists():
        shutil.rmtree(pending)
    pending.mkdir()
    try:
        subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                        "--only-binary=:all:", "--platform", "manylinux2014_x86_64",
                        "--implementation", "cp", "--python-version", "3.13", "--no-compile",
                        "--target", str(pending), "-r", str(ROOT / "functions" / "requirements.txt")], check=True)
        for source in (ROOT / "functions").glob("*.py"):
            shutil.copy2(source, pending / source.name)
        # Test the installed driver and certificate bundle before any AWS changes.
        subprocess.run([sys.executable, "-B", "-c",
                        "import sys; sys.path.insert(0,sys.argv[1]); import pg8000.dbapi, certifi, ssl, scramp; assert callable(scramp.make_channel_binding); ssl.create_default_context(cafile=certifi.where())",
                        str(pending)], check=True)
        # Lambda boto3/botocore are runtime-provided; the driver is bundled here.
        if target.exists():
            shutil.rmtree(target)
        pending.rename(target)
    finally:
        if pending.exists():
            shutil.rmtree(pending)
    print("Lambda package ready:", target)


if __name__ == "__main__":
    main()

