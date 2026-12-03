#!/usr/bin/env python3
"""Build the selected NIXL source on top of the UCX image."""

import json

from common import build_and_push, prepare_build_files, read_inputs, resolve_repo_ref


def main() -> None:
    inputs = read_inputs()
    params = inputs.get("params", {})
    repo = params.get("nixl_repo", "https://github.com/ai-dynamo/nixl.git")
    ref = params.get("nixl_ref", "v1.5.2")
    directory = prepare_build_files("nixl")
    try:
        kind, ref_name, commit = resolve_repo_ref(repo, ref, "nixl")
    except Exception as error:
        (directory / "source.json").write_text(json.dumps({"status": "resolution_failed", "detail": str(error)}) + "\n")
        raise SystemExit(str(error)) from error
    base_image = inputs["build_ucx"]["image"]
    source = {"nixl_repo": repo, "nixl_ref": ref, "nixl_ref_kind": kind, "commit": commit}
    (directory / "source.json").write_text(json.dumps(source) + "\n")

    build_id, image = build_and_push(
        component="nixl",
        context="image/nixl",
        build_args={
            "BASE_IMAGE": base_image,
            "NIXL_REPO": repo,
            "NIXL_REF_KIND": kind,
            "NIXL_REF_NAME": ref_name,
            "NIXL_COMMIT": commit,
        },
    )
    print(json.dumps({**source, "build_id": build_id, "image": image}))


if __name__ == "__main__":
    main()
