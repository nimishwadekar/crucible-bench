#!/usr/bin/env python3
"""Write /opt/pd-variant/BUILD_INFO.json: the variant's provenance record.

Runs inside the Docker build (see Dockerfile step 3). Reads the build args from
the environment and the resolved versions from the installed software.
"""

import json
import os
import subprocess
from pathlib import Path


def main() -> None:
    ucx_info = subprocess.run(
        ["/usr/local/bin/ucx_info", "-v"], capture_output=True, text=True, check=True
    ).stdout.strip()

    import nixl  # noqa: E402  (site-packages is configured by this point in the build)

    record = {
        "base_image": os.environ.get("BASE_IMAGE", "unknown"),
        "ucx_repo": os.environ.get("UCX_REPO", "unknown"),
        "ucx_ref_kind": os.environ.get("UCX_REF_KIND", "unknown"),
        "ucx_ref_name": os.environ.get("UCX_REF_NAME", "unknown"),
        "ucx_commit": os.environ.get("UCX_COMMIT", "unknown"),
        "ucx_info": ucx_info,
        "nixl_repo": os.environ.get("NIXL_REPO", "unknown"),
        "nixl_ref": os.environ.get("NIXL_REF", "unknown"),
        "nixl_commit": os.environ.get("NIXL_COMMIT", ""),
        "nixl_version": __import__("importlib.metadata", fromlist=["version"]).version("nixl-cu13"),
        "build_flags": {
            "ucx_configure": "contrib/configure-release-mt, no gdrcopy (controlled comparison)",
            "nixl": "source build, -Ducx_path=/usr/local, force-reinstalled over stock wheel",
        },
    }
    target = Path("/opt/pd-variant")
    target.mkdir(parents=True, exist_ok=True)
    (target / "BUILD_INFO.json").write_text(json.dumps(record, indent=2) + "\n")
    print(json.dumps(record))


if __name__ == "__main__":
    main()
