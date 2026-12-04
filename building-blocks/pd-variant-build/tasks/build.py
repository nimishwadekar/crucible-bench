#!/usr/bin/env python3
"""Build one UCX/NIXL variant image through the run's managed Buildit service and push it.

Runs once per config (over = each(plan.configs)). The item's config holds the UCX
ref and commit; the plan's base image and NIXL ref come from the params. The
Dockerfile compiles UCX from source, rebuilds NIXL against it, and force-reinstalls
the wheel over the stock one, so the variant image carries exactly one transfer
stack: ours.
"""

import json
import os
from pathlib import Path
import re
import subprocess
import sys


def buildit(*args: str) -> dict:
    proc = subprocess.run(["buildit", *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        reply = json.loads(proc.stdout)
    except ValueError:
        sys.exit(f"buildit {args[0]} returned invalid JSON (exit {proc.returncode}): {proc.stdout[-1500:]}")
    if proc.returncode or reply.get("timed_out") or reply.get("status") in ("failed", "cancelled"):
        detail = str(reply.get("log_tail") or reply or proc.stderr)[-6000:]
        sys.exit(f"buildit {args[0]} failed: {detail}")
    return reply


def main() -> None:
    if not os.environ.get("CRUCIBLE_BUILDIT_SOCKET"):
        sys.exit("The managed Buildit socket is missing. Launch the pack on Pirate.")

    inputs = json.loads(Path(os.environ["CRUCIBLE_INPUTS_FILE"]).read_text())
    params = inputs["params"]
    item = inputs["item"]
    plan = inputs["plan_configs"]
    config = plan["config_details"][item]

    # Instances share the workspace (buildit's context must live inside it),
    # so every write is namespaced under the config id.
    results = Path("results") / item
    results.mkdir(parents=True, exist_ok=True)

    build_args = {
        "BASE_IMAGE": plan["base_image"],
        "UCX_REPO": params["ucx_repo"],
        "UCX_REF_KIND": config["ucx_ref_kind"],
        "UCX_REF_NAME": config["ucx_ref_name"],
        "UCX_COMMIT": config["ucx_commit"],
        "NIXL_REPO": plan["nixl_repo"],
        "NIXL_REF": plan["nixl_ref"],
    }

    built = buildit("build", "-c", "image", "-f", "Dockerfile", "--timeout", "3600", "--ccache",
                    *sum((["--build-arg", f"{k}={v}"] for k, v in build_args.items()), []))
    if built.get("status") != "succeeded" or not built.get("build_id"):
        sys.exit(f"Buildit did not confirm a successful build: {built}")
    log_tail = str(built.get("log_tail") or "")
    (results / "buildit.log").write_text(log_tail + "\n")
    # The declared fixed path: instances share the workspace, so this is the
    # last writer's copy; the per-instance file above is the real evidence.
    Path("results/buildit.log").write_text(log_tail + "\n")

    published = buildit("push", built["build_id"])
    image = published.get("image", "")
    if not re.fullmatch(r"[^\s@]+@sha256:[a-f0-9]{64}", image):
        sys.exit(f"Buildit push returned an invalid image digest: {image!r}")

    record = {
        "config": config["config"],
        "ucx_ref": config["ucx_ref"],
        "ucx_commit": config["ucx_commit"],
        "nixl_ref": plan["nixl_ref"],
        "base_image": plan["base_image"],
        "build_id": built["build_id"],
        "image": image,
    }
    (results / "build.json").write_text(json.dumps(record, indent=2) + "\n")
    Path("results/build.json").write_text(json.dumps(record, indent=2) + "\n")
    print(json.dumps(record))


if __name__ == "__main__":
    try:
        main()
    except (KeyError, RuntimeError, ValueError) as error:
        sys.exit(str(error))
