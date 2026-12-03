# UCX → NIXL → vLLM build pack

This command-only Crucible playbook builds one cumulative runtime image on
`pirate`:

```text
CUDA base + UCX → NIXL built against UCX → vLLM built on NIXL + UCX
```

The final task depends only on the vLLM image ID. It starts a fresh test
container from that image, queries `ucx_info -v` and installed Python package
metadata, then writes `VERSIONS.md` and `results/versions.json`.

Launch parameters are declared at the top of `workflow.star`:

| Parameter | Default |
|---|---|
| `cuda_version` | `12.8.1` |
| `ucx_repo` / `ucx_ref` | `https://github.com/openucx/ucx.git` / `v1.22.0` |
| `nixl_repo` / `nixl_ref` | `https://github.com/ai-dynamo/nixl.git` / `v1.5.2` |
| `vllm_repo` / `vllm_ref` | `https://github.com/vllm-project/vllm.git` / `v0.34.0` |

Each ref can be a tag, branch, or full commit SHA. Qualify a tag or branch with
`refs/tags/` or `refs/heads/` if both have the same name. Repositories must be
the upstream or a public GitHub fork of that project.

CUDA uses a version-specific NVIDIA image tag, not a digest. Docker Hub
authentication or an approved mirror may be needed if the builder hits its
anonymous pull limit. Each image build has a 60-minute buildit timeout and a
75-minute task timeout; allow at least 4 hours for the sequential workflow.

Static pack checks:

```sh
crucible check --manifest building-blocks/ucx-build/crucible.toml
crucible plan compile-workflow \
  --file building-blocks/ucx-build/workflow.star \
  --manifest building-blocks/ucx-build/crucible.toml
```

## Status: what works and what does not

Last live attempt inspected: draft `nwadekar-crucible-bench`, version 3, on
2026-11-18. It used CUDA `13.0.3`, UCX `v1.21.0`, NIXL `v1.4.1`, and vLLM
`v0.31.0`.

### Works

- `crucible check` and `plan compile-workflow` pass on the current local pack.
- The UCX task built and pushed its image successfully in the live attempt. It
  resolved UCX to commit `b6a9d47fccce849c28111f05a7fa8f1c930ff17d` and produced
  image digest `sha256:e2d1f509a5e42636c7fd9f1fc635d59fe16156d0fba92be838175cb2f9c57e16`.
- The current local final task is set up to query CUDA image/toolkit, UCX, NIXL,
  and vLLM versions from the final image. That latest reporting change has only
  been statically checked, not live-run.

### Does not work yet

- The NIXL task failed before running its build script. Buildah could not pull
  the UCX base image from `quay.io/wseaton/crucible-smoke`; Quay returned
  `unauthorized: access to the requested resource is not authorized`. Therefore
  this attempt did **not** test NIXL compilation or UCX/NIXL compatibility.
- The vLLM build and installed-version report were blocked because NIXL failed.
- An earlier attempt also hit Docker Hub's unauthenticated pull limit while
  fetching the NVIDIA CUDA base image. That is separate from the Quay pull
  authorization failure.

The current Buildit push destination is configured by the cluster. Making the
intermediate image reusable requires pull authorization for the next Buildit
builder (for example, a suitable registry authfile); the existing successful
push only confirms that push access worked. No complete UCX→NIXL→vLLM run has
completed yet. Allow at least 4 hours for all three sequential image builds.
