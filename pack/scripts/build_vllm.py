#!/usr/bin/env python3
"""Build the selected vLLM source on top of the NIXL+UCX image."""

import json

from common import build_and_push, prepare_build_files, read_inputs, resolve_repo_ref


def main() -> None:
    inputs = read_inputs()
    params = inputs.get("params", {})
    repo = params.get("vllm_repo", "https://github.com/vllm-project/vllm.git")
    ref = params.get("vllm_ref", "v0.34.0")
    cuda_version = params.get("cuda_version", "12.8.1")
    directory = prepare_build_files("vllm")
    try:
        kind, ref_name, commit = resolve_repo_ref(repo, ref, "vllm")
    except Exception as error:
        (directory / "source.json").write_text(json.dumps({"status": "resolution_failed", "detail": str(error)}) + "\n")
        raise SystemExit(str(error)) from error
    base_image = inputs["build_nixl"]["image"]
    source = {
        "vllm_repo": repo,
        "vllm_ref": ref,
        "vllm_ref_kind": kind,
        "commit": commit,
        "cuda_version": cuda_version,
    }
    (directory / "source.json").write_text(json.dumps(source) + "\n")

    build_id, image = build_and_push(
        component="vllm",
        context="image/vllm",
        build_args={
            "BASE_IMAGE": base_image,
            "VLLM_REPO": repo,
            "VLLM_REF_KIND": kind,
            "VLLM_REF_NAME": ref_name,
            "VLLM_COMMIT": commit,
            "CUDA_VERSION": cuda_version,
        },
    )
    (directory / "build.json").write_text(
        json.dumps({"build_id": build_id, "image": image}) + "\n"
    )
    # The final versions task receives only this Buildit image ID.
    print(json.dumps({"image_id": build_id}))


if __name__ == "__main__":
    main()
