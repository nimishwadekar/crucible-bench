"""Run inside the GuideLLM pod and keep completed reports available for collection."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time


def digest(path):
    checksum = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            checksum.update(block)
    return checksum.hexdigest()


def main():
    ready, received = map(Path, sys.argv[1:3])
    paths = json.loads(sys.argv[3])
    status = subprocess.run(sys.argv[4:]).returncode
    if status:
        sys.exit(status if status > 0 else 128 - status)
    checksums = {}
    for kind, name in paths.items():
        path = Path(name)
        if not path.is_file() or not path.stat().st_size:
            sys.exit(f"GuideLLM produced no {kind} report at {path}")
        checksums[kind] = digest(path)
    pending = ready.with_suffix(".tmp")
    pending.write_text(json.dumps(checksums))
    pending.replace(ready)
    # The Job's active deadline also covers an interrupted collector.
    while not received.exists():
        time.sleep(1)


if __name__ == "__main__":
    main()
