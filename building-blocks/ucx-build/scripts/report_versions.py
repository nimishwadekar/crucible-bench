#!/usr/bin/env python3
"""Run version checks inside the final combined image and report their output."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path


ROOT = Path.cwd()
RESULTS = ROOT / "results"

IMAGE_VERSION_SCRIPT = r'''set -eu
mkdir -p /out
python3 - <<'PY'
import importlib.metadata
import json
import re
import subprocess
import os
from pathlib import Path

cuda_version = os.environ.get("CUDA_VERSION")
if not cuda_version:
    raise SystemExit("CUDA_VERSION is not set in the built image")
nvcc_text = subprocess.check_output(["nvcc", "--version"], text=True)
cuda_match = re.search(r"release\s+([0-9]+\.[0-9]+)", nvcc_text)
if not cuda_match:
    raise SystemExit("nvcc --version did not report a CUDA toolkit version")

ucx_text = subprocess.check_output(["ucx_info", "-v"], text=True)
match = re.search(r"(?m)^# UCT version=([^\s]+)", ucx_text)
if not match:
    raise SystemExit("ucx_info -v did not report a UCT version")

def installed_version(names):
    for name in names:
        try:
            return importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            pass
    raise SystemExit(f"none of these distributions is installed: {names}")

versions = {
    "cuda_version": cuda_version,
    "cuda_toolkit_version": cuda_match.group(1),
    "ucx_version": match.group(1),
    "nixl_version": installed_version(["nixl", "nixl-cu12", "nixl-cu13"]),
    "vllm_version": installed_version(["vllm"]),
}
Path("/out/versions.json").write_text(json.dumps(versions) + "\n")
print(json.dumps(versions))
PY
'''


def main() -> None:
    RESULTS.mkdir(parents=True, exist_ok=True)
    versions_path = RESULTS / "versions.json"
    log_path = RESULTS / "version-check.log"
    versions_path.write_text("{}\n")
    log_path.write_text("")
    (ROOT / "VERSIONS.md").write_text("# Installed stack versions\n\nVersion check has not completed.\n")

    inputs = json.loads(Path(os.environ["CRUCIBLE_INPUTS_FILE"]).read_text())
    # Deliberately consume only the final image ID from the preceding build task.
    image_id = inputs["build_vllm"]["image_id"]
    test = subprocess.run(
        ["buildit", "run", image_id, "--fetch", "/out", "--", "sh", "-c", IMAGE_VERSION_SCRIPT],
        capture_output=True,
        text=True,
        check=False,
    )
    log_path.write_text(test.stdout + test.stderr)
    if test.returncode:
        print(test.stderr[-6000:] or "version test container failed", file=sys.stderr)
        raise SystemExit(test.returncode)

    fetched = ROOT / ".buildit" / image_id
    candidates = list(fetched.rglob("versions.json")) if fetched.exists() else []
    versions = json.loads(candidates[0].read_text()) if candidates else None
    if versions is None:
        for line in reversed(test.stdout.splitlines()):
            try:
                candidate = json.loads(line)
            except json.JSONDecodeError:
                continue
            if all(key in candidate for key in ("cuda_version", "cuda_toolkit_version", "ucx_version", "nixl_version", "vllm_version")):
                versions = candidate
                break
    if versions is None:
        raise SystemExit("test image did not return UCX, NIXL, and vLLM versions")

    versions_path.write_text(json.dumps(versions, indent=2) + "\n")
    report = "\n".join(
        [
            "# Installed stack versions",
            "",
            f"- CUDA image version: `{versions['cuda_version']}` (nvcc `{versions['cuda_toolkit_version']}`)",
            f"- UCX: `{versions['ucx_version']}`",
            f"- NIXL: `{versions['nixl_version']}`",
            f"- vLLM: `{versions['vllm_version']}`",
            f"- Tested image ID: `{image_id}`",
            "",
        ]
    )
    (ROOT / "VERSIONS.md").write_text(report)
    print(json.dumps(versions))


if __name__ == "__main__":
    main()
