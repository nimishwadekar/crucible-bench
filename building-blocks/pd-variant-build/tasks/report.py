#!/usr/bin/env python3
"""Fold every passing variant into IMAGES.md: config -> image digest + versions."""

import json
import os
from pathlib import Path
import sys


def main() -> None:
    inputs = json.loads(Path(os.environ["CRUCIBLE_INPUTS_FILE"]).read_text())
    plan = inputs.get("plan_configs", {})
    build = inputs.get("build_variant", {}).get("outputs", {})
    verify = inputs.get("verify_variant", {}).get("outputs", {})
    if not plan:
        sys.exit("plan_configs did not pass; nothing to report")

    rows = []
    failed = 0
    for config in plan.get("configs", []):
        key = config["config"]
        built = build.get(key)
        checked = verify.get(key)
        if not built or not checked:
            failed += 1
            continue
        rows.append(
            {
                "config": key,
                "ucx_ref": built["ucx_ref"],
                "ucx_commit": built["ucx_commit"][:12],
                "ucx_version": checked.get("ucx_version", "?"),
                "nixl_ref": built["nixl_ref"],
                "nixl_version": checked.get("nixl_version", "?"),
                "image": built["image"],
            }
        )

    lines = [
        "# P/D transfer-stack variant images",
        "",
        f"Base image: `{plan.get('base_image', '?')}`",
        "",
        "| Config | UCX ref | UCX commit | UCX loaded | NIXL ref | NIXL | Image |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in rows:
        lines.append(
            f"| `{row['config']}` | `{row['ucx_ref']}` | `{row['ucx_commit']}` "
            f"| {row['ucx_version']} | `{row['nixl_ref']}` | {row['nixl_version']} "
            f"| `{row['image']}` |"
        )
    lines += ["", f"{len(rows)} variant(s) built and verified; {failed} failed or unverified.", ""]
    Path("IMAGES.md").write_text("\n".join(lines))
    print(json.dumps({"variants": len(rows), "failed": failed}))


if __name__ == "__main__":
    try:
        main()
    except (KeyError, ValueError) as error:
        sys.exit(str(error))
