#!/usr/bin/env python3
"""Build and publish the benchmark client through the run's managed Buildit service."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys


def buildit(*args):
    proc = subprocess.run(["buildit", *args], stdout=subprocess.PIPE, text=True)
    try:
        reply = json.loads(proc.stdout)
    except ValueError:
        sys.exit(f"buildit {args[0]} returned invalid JSON (exit {proc.returncode}): {proc.stdout[-1500:]}")
    if proc.returncode or reply.get("timed_out") or reply.get("status") in ("failed", "cancelled"):
        sys.exit(f"buildit {args[0]} failed: {str(reply.get('log_tail') or reply)[-1500:]}")
    return reply


def main():
    if not os.environ.get("CRUCIBLE_BUILDIT_SOCKET"):
        sys.exit("The managed Buildit socket is missing. Launch the pack on Pirate.")
    built = buildit("build", "-c", "image", "-f", "Containerfile", "--timeout", "2100")
    if built.get("status") != "succeeded" or not built.get("build_id"):
        sys.exit(f"Buildit did not confirm a successful build: {built}")
    published = buildit("push", built["build_id"])
    image = published.get("image", "")
    if not re.fullmatch(r"[^\s@]+@sha256:[a-f0-9]{64}", image):
        sys.exit(f"Buildit push returned an invalid image digest: {image!r}")
    record = json.dumps({"image": image, "build_id": built["build_id"]})
    Path("results").mkdir(exist_ok=True)
    Path("results/build.json").write_text(record + "\n")
    print(record)


if __name__ == "__main__":
    main()
