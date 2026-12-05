# P/D transfer-stack variant images

Crucible runs this playbook on `pirate`. For each requested UCX version it builds one vLLM serving image variant and pushes it to a private Quay repository. The variant replaces the stock NIXL wheel — which bundles its own private UCX under hashed sonames — with NIXL rebuilt from source against a UCX compiled from the requested ref. Each variant image carries exactly one transfer stack, and a verification task proves which UCX the NIXL plugin actually loads before the run reports the image.

The output is `IMAGES.md`: one row per variant with the image digest, the UCX ref and commit, the loaded UCX version, and the NIXL version. Downstream blocks (P/D deploy, GuideLLM benchmark) consume the digest-pinned image references.

## Why NIXL is rebuilt

The upstream `vllm/vllm-openai` image ships NIXL as a pip package whose wheel vendors a private UCX (`libucp-<hash>.so` and friends under `nixl_*.libs/`). The NIXL UCX plugin is compiled and linked against those hashed sonames, so installing a system UCX beside it changes nothing at runtime. Varying UCX therefore requires rebuilding NIXL against the new UCX; this pack does both in one Docker build and force-reinstalls the resulting wheel over the stock package, which also removes the stock bundled UCX.

## Inputs

| Input | Value |
| --- | --- |
| `vllm_base_image` | Upstream vLLM OpenAI server image to build on. Default `docker.io/vllm/vllm-openai:v0.31.0` (CUDA 13.0.2, Ubuntu 24.04, system Python 3.12). |
| `nixl_repo` / `nixl_ref` | NIXL source. Defaults `https://github.com/ai-dynamo/nixl.git` / `v1.4.1` — the version vLLM 0.31.0 pins, fixed across variants. |
| `ucx_repo` / `ucx_refs` | UCX source and the comma-separated list of refs to sweep. Defaults `https://github.com/openucx/ucx.git` / `v1.21.0,v1.22.0`. Up to 8 variants. |
| `registry-push` | Crucible secret of kind `registry_authfile` with push credentials for the Quay repository below. |

Each UCX ref may be a tag, branch, or full 40-character commit SHA. Refs are resolved to commits with `git ls-remote` before any build starts, and the Docker build verifies the checkout matches the resolved commit.

## What each variant build does

1. Installs the build toolchain and CUDA dev headers matching the base image's CUDA version.
2. Compiles UCX from the config's ref into `/usr/local`, using NIXL CI's own configure flags (`contrib/configure-release-mt`, `--with-cuda`, `--with-verbs`, no gdrcopy) so the only variable between variants is the UCX version.
3. Rebuilds NIXL from source against `/usr/local` and force-reinstalls the wheel over the stock package, removing the stock bundled UCX with it.
4. Bakes `/opt/pd-variant/BUILD_INFO.json` (base image, refs, commits, versions, build flags) into the image.

The verification task then runs a container of the pushed image and checks that the `libucp` mapped into a live Python process after `import nixl` comes from our build — either `/usr/local/lib` or the rebuilt wheel's vendored directory — and that its version matches the config's ref. A variant whose plugin still loads the stock UCX fails verification.

## Push destination

Builds push to `quay.io/deepakku/pd-image` through the pack's `[buildit]` section, using the `registry-push` secret bound to the draft. Tags are buildit's (`<sandbox>-<build_id>`); the reported reference is the immutable digest. Because every variant builds `FROM` the public upstream image in a single Docker build, no intermediate private images are pulled (the failure mode that blocks the chained ucx-build block).

## Create and launch a draft

From the repository root:

```sh
export PDV_DRAFT="yourname-pd-variant-build"
set -o pipefail

crux draft-create "$PDV_DRAFT" --description "P/D transfer-stack variant image builder"
crux draft-push "$PDV_DRAFT" building-blocks/pd-variant-build --base-version 1
crux draft-preview "$PDV_DRAFT"
```

Register the Quay push credential once (the robot account for `quay.io/deepakku/pd-image`), and bind it to the draft:

```sh
printf '{"auths":{"quay.io":{"auth":"%s"}}}' \
  "$(printf '%s:%s' "$QUAY_ROBOT_USER" "$QUAY_ROBOT_TOKEN" | base64 -w0)" \
  | crux secret-create pd-image-registry --kind registry-authfile

crux secret-bind pd-image-registry --playbook "$PDV_DRAFT" \
  --declared-name registry-push --file /var/run/crucible/registry-auth.json
```

Launch with the default two-variant sweep:

```sh
crux draft-launch "$PDV_DRAFT" --max-cost 1 --max-time 4h
```

Or with explicit variants (three UCX refs, a different base image):

```sh
crux draft-launch "$PDV_DRAFT" --max-cost 1 --max-time 4h \
  --params "$(jq -cn '{ucx_refs: "v1.21.0,v1.22.0,v1.23.2", vllm_base_image: "docker.io/vllm/vllm-openai:v0.31.0"}')"
```

The shared-workspace map runs builds one at a time. Each build is capped at one hour by Buildit and 75 minutes by the task. Allow roughly 45–60 minutes per variant on the first run.

The [root comparison workflow](../../README.md#run-a-comparison) uses the same builder with NIXL and UCX refs resolved per experiment. It reuses an image for experiments with the same resolved source commits and applies each experiment's transfer environment during deployment.

## Static checks

```sh
crucible check --manifest building-blocks/pd-variant-build/crucible.toml
crucible plan compile-workflow \
  --file building-blocks/pd-variant-build/workflow.star \
  --manifest building-blocks/pd-variant-build/crucible.toml
```

## Status

- Designed; not yet live-run. The first launch should confirm that the CUDA dev apt packages resolve against the base image's NVIDIA repo (the one build detail not verifiable without running it).
- The `v1.22.0` variant is the baseline: it matches the UCX line NIXL 1.4.1's own wheels are built against, so it isolates the source-build path from the version change. Benchmarking the unmodified upstream image alongside the variants (as "config 0") gives the full comparison at zero build cost.
