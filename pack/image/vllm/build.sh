#!/usr/bin/env bash
set -euo pipefail

case "${VLLM_REF_KIND}" in
  branch) fetch_ref="refs/heads/${VLLM_REF_NAME}" ;;
  tag) fetch_ref="refs/tags/${VLLM_REF_NAME}" ;;
  commit) fetch_ref="${VLLM_COMMIT}" ;;
  *) echo "unsupported vLLM ref kind: ${VLLM_REF_KIND}" >&2; exit 1 ;;
esac

mkdir -p /opt/vllm
git init /opt/vllm/source
git -C /opt/vllm/source remote add origin "${VLLM_REPO}"
git -C /opt/vllm/source fetch --depth=1 origin "${fetch_ref}"
git -C /opt/vllm/source checkout --detach "${VLLM_COMMIT}"
actual_commit="$(git -C /opt/vllm/source rev-parse HEAD)"
test "${actual_commit}" = "${VLLM_COMMIT}"

export CUDA_HOME=/usr/local/cuda
export VLLM_TARGET_DEVICE=cuda
export MAX_JOBS=4
export CMAKE_BUILD_PARALLEL_LEVEL=4
export NVCC_THREADS=2
export TORCH_CUDA_ARCH_LIST="8.0;8.9;9.0;10.0;12.0"
export LD_LIBRARY_PATH="/opt/nixl/lib:/opt/nixl/lib/ucx:/opt/ucx/lib:/opt/ucx/lib/ucx:/usr/local/cuda/lib64:${LD_LIBRARY_PATH:-}"

cd /opt/vllm/source
uv pip install --python /opt/build-tools/bin/python -e . --torch-backend=auto

# Reinstall source-built NIXL after vLLM dependencies so the runtime uses the
# NIXL build compiled against the UCX image above.
shopt -s nullglob
nixl_wheels=(/opt/nixl/wheels/nixl*.whl)
if ((${#nixl_wheels[@]})); then
  uv pip install --python /opt/build-tools/bin/python --no-deps --reinstall "${nixl_wheels[@]}"
fi

/opt/build-tools/bin/python - <<'PY'
import importlib.metadata
import json
import os
from pathlib import Path

Path("/opt/vllm/BUILD_INFO.json").write_text(json.dumps({
    "repo": os.environ["VLLM_REPO"],
    "ref": os.environ["VLLM_REF_NAME"],
    "ref_kind": os.environ["VLLM_REF_KIND"],
    "commit": os.environ["VLLM_COMMIT"],
    "cuda_version": os.environ["CUDA_VERSION"],
    "installed_version": importlib.metadata.version("vllm"),
}) + "\n")
PY
