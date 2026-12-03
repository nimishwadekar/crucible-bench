params = {
    "cuda_version": {
        "type": "string",
        "default": "12.8.1",
        "pattern": "^[0-9]+\\.[0-9]+\\.[0-9]+$",
        "doc": "NVIDIA CUDA toolkit image version (uses the devel Ubuntu 24.04 image)",
    },
    "ucx_repo": {
        "type": "string",
        "default": "https://github.com/openucx/ucx.git",
        "pattern": "^https://github\\.com/[A-Za-z0-9_.-]+/ucx(\\.git)?$",
        "doc": "UCX upstream repository or a GitHub fork named ucx",
    },
    "ucx_ref": {
        "type": "string",
        "default": "v1.22.0",
        "pattern": "^(refs/(heads|tags)/)?[A-Za-z0-9][A-Za-z0-9._/-]*$",
        "doc": "UCX tag, branch, or full 40-character commit SHA; qualify refs/tags/... or refs/heads/... if needed",
    },
    "nixl_repo": {
        "type": "string",
        "default": "https://github.com/ai-dynamo/nixl.git",
        "pattern": "^https://github\\.com/[A-Za-z0-9_.-]+/nixl(\\.git)?$",
        "doc": "NIXL upstream repository or a GitHub fork named nixl",
    },
    "nixl_ref": {
        "type": "string",
        "default": "v1.5.2",
        "pattern": "^(refs/(heads|tags)/)?[A-Za-z0-9][A-Za-z0-9._/-]*$",
        "doc": "NIXL tag, branch, or full 40-character commit SHA",
    },
    "vllm_repo": {
        "type": "string",
        "default": "https://github.com/vllm-project/vllm.git",
        "pattern": "^https://github\\.com/[A-Za-z0-9_.-]+/vllm(\\.git)?$",
        "doc": "vLLM upstream repository or a GitHub fork named vllm",
    },
    "vllm_ref": {
        "type": "string",
        "default": "v0.34.0",
        "pattern": "^(refs/(heads|tags)/)?[A-Za-z0-9][A-Za-z0-9._/-]*$",
        "doc": "vLLM tag, branch, or full 40-character commit SHA",
    },
}

build_ucx = command(
    name = "build_ucx",
    run = "python3 scripts/build_ucx.py",
    timeout = "75m",
    emits = {
        "cuda_version": "string",
        "ucx_repo": "string",
        "ucx_ref": "string",
        "ucx_ref_kind": "string",
        "commit": "string",
        "build_id": "string",
        "image": "string",
    },
    emits_files = [
        "results/ucx/source.json",
        "results/ucx/status.json",
        "results/ucx/build.json",
        "results/ucx/buildit.log",
    ],
)

nixl = command(
    name = "build_nixl",
    run = "python3 scripts/build_nixl.py",
    depends_on = [build_ucx],
    timeout = "75m",
    emits = {
        "nixl_repo": "string",
        "nixl_ref": "string",
        "nixl_ref_kind": "string",
        "commit": "string",
        "build_id": "string",
        "image": "string",
    },
    emits_files = [
        "results/nixl/source.json",
        "results/nixl/status.json",
        "results/nixl/build.json",
        "results/nixl/buildit.log",
    ],
)

vllm = command(
    name = "build_vllm",
    run = "python3 scripts/build_vllm.py",
    depends_on = [nixl],
    timeout = "75m",
    emits = {"image_id": "string"},
    emits_files = [
        "results/vllm/source.json",
        "results/vllm/status.json",
        "results/vllm/build.json",
        "results/vllm/buildit.log",
    ],
)

versions = command(
    name = "installed_versions",
    run = "python3 scripts/report_versions.py",
    depends_on = [vllm],
    timeout = "10m",
    emits = {
        "cuda_version": "string",
        "cuda_toolkit_version": "string",
        "ucx_version": "string",
        "nixl_version": "string",
        "vllm_version": "string",
    },
    emits_files = ["results/versions.json", "results/version-check.log", "VERSIONS.md"],
)

workflow(type = "playbook", tasks = [build_ucx, nixl, vllm, versions], result = versions)
