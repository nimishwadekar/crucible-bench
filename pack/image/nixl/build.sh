#!/usr/bin/env bash
set -euo pipefail

case "${NIXL_REF_KIND}" in
  branch) fetch_ref="refs/heads/${NIXL_REF_NAME}" ;;
  tag) fetch_ref="refs/tags/${NIXL_REF_NAME}" ;;
  commit) fetch_ref="${NIXL_COMMIT}" ;;
  *) echo "unsupported NIXL ref kind: ${NIXL_REF_KIND}" >&2; exit 1 ;;
esac

git init /tmp/nixl-source
git -C /tmp/nixl-source remote add origin "${NIXL_REPO}"
git -C /tmp/nixl-source fetch --depth=1 origin "${fetch_ref}"
git -C /tmp/nixl-source checkout --detach "${NIXL_COMMIT}"
actual_commit="$(git -C /tmp/nixl-source rev-parse HEAD)"
test "${actual_commit}" = "${NIXL_COMMIT}"

export NIXL_NO_STUBS_FALLBACK=1
export PKG_CONFIG_PATH="/opt/ucx/lib/pkgconfig:/opt/ucx/lib/ucx/pkgconfig:${PKG_CONFIG_PATH:-}"
export LD_LIBRARY_PATH="/opt/ucx/lib:/opt/ucx/lib/ucx:${LD_LIBRARY_PATH:-}"

cd /tmp/nixl-source
uv pip install --python /opt/build-tools/bin/python --torch-backend=auto torch
uv pip install --python /opt/build-tools/bin/python .
meson setup build \
  --prefix=/opt/nixl \
  -Ducx_path=/opt/ucx \
  -Dinstall_headers=true \
  -Ddisable_gds_backend=true
ninja -C build -j4
ninja -C build install

mkdir -p /opt/nixl/wheels
shopt -s nullglob
nixl_wheels=(build/src/bindings/python/nixl-meta/nixl-*.whl)
if ((${#nixl_wheels[@]} == 0)); then
  echo "NIXL source build produced no Python wheel" >&2
  exit 1
fi
cp "${nixl_wheels[@]}" /opt/nixl/wheels/
python - <<'PY'
import importlib.metadata
import json
import os
from pathlib import Path

version = None
for name in ("nixl", "nixl-cu12", "nixl-cu13"):
    try:
        version = importlib.metadata.version(name)
        break
    except importlib.metadata.PackageNotFoundError:
        pass
if version is None:
    raise SystemExit("source build did not install a NIXL Python distribution")
Path("/opt/nixl/BUILD_INFO.json").write_text(json.dumps({
    "repo": os.environ["NIXL_REPO"],
    "ref": os.environ["NIXL_REF_NAME"],
    "ref_kind": os.environ["NIXL_REF_KIND"],
    "commit": os.environ["NIXL_COMMIT"],
    "python_package_version": version,
}) + "\n")
PY
rm -rf /tmp/nixl-source
