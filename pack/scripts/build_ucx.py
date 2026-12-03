#!/usr/bin/env python3
"""Build the CUDA/UCX base image and hand its image reference downstream."""

import json

from common import build_and_push, prepare_build_files, read_inputs, resolve_repo_ref


def main() -> None:
    params = read_inputs().get("params", {})
    cuda_version = params.get("cuda_version", "12.8.1")
    repo = params.get("ucx_repo", "https://github.com/openucx/ucx.git")
    ref = params.get("ucx_ref", "v1.22.0")
    directory = prepare_build_files("ucx")
    try:
        kind, ref_name, commit = resolve_repo_ref(repo, ref, "ucx")
    except Exception as error:
        (directory / "source.json").write_text(json.dumps({"status": "resolution_failed", "detail": str(error)}) + "\n")
        raise SystemExit(str(error)) from error
    source = {
        "cuda_version": cuda_version,
        "ucx_repo": repo,
        "ucx_ref": ref,
        "ucx_ref_kind": kind,
        "ucx_ref_name": ref_name,
        "commit": commit,
    }
    (directory / "source.json").write_text(json.dumps(source) + "\n")

    build_id, image = build_and_push(
        component="ucx",
        context="image/ucx",
        build_args={
            "CUDA_VERSION": cuda_version,
            "UCX_REPO": repo,
            "UCX_REF_KIND": kind,
            "UCX_REF_NAME": ref_name,
            "UCX_COMMIT": commit,
        },
    )
    print(
        json.dumps(
            {
                "cuda_version": cuda_version,
                "ucx_repo": repo,
                "ucx_ref": ref,
                "ucx_ref_kind": kind,
                "commit": commit,
                "build_id": build_id,
                "image": image,
            }
        )
    )


if __name__ == "__main__":
    main()
