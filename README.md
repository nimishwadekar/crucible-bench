# Crucible Bench

Crucible Bench compares KV transfer configurations for disaggregated prefill and decode (P/D) serving. The root pack starts from one vLLM base image, reuses verified variants from Quay, builds missing variants, and runs the same GuideLLM workloads for each configuration. It exports the original benchmark reports and plots the comparison in Crucible Playbooks. [Upstream Crucible repository](https://github.com/neuralmagic/crucible)

## Run a comparison

Use the repository root as the Crucible pack. The workflow runs on Pirate and deploys llm-d and GuideLLM Jobs into the namespace selected by the target kubeconfig. For cache misses, Buildit rebuilds NIXL against the requested UCX source, publishes the image to `quay.io/rajjoshi/crucible-pd-bench`, and probes which UCX the NIXL backend loads. A shared-workspace Crucible map runs one configuration at a time in launch order. Each instance deploys the verified image digest, probes P/D transfers, runs GuideLLM against the verified router, and removes the release before the next instance starts. The GuideLLM Jobs use the official v0.8.1 image and the same tokenizer revision as the deployment. Common reporting steps combine the results after the map settles. [Workflow](workflow.star)

### Launch inputs

| Shared input | Meaning |
| --- | --- |
| `vllm_base_image` | Common vLLM image, pinned once per run. The default is `docker.io/vllm/vllm-openai:v0.31.0`. Source rebuilds use a public base compatible with the builder's CUDA 13 toolchain. |
| `experiment_configs` | Required JSON array of one to eight named experiments, in execution order. |
| `nixl_repo`, `ucx_repo` | Public upstream repositories used to resolve and build the refs. |
| Target and P/D deployment config | Shared cluster and namespace, model and revision, llm-d version, replica counts and TP degrees, placement, queue, readiness timeout, and transport. [Deployment building block](building-blocks/cross-cluster-llm-d-pd/README.md) |
| `max_model_len` | Shared vLLM context window in tokens. The default is 4,096. Leave room for chat formatting beyond the largest ISL plus OSL. |
| `model_server` | Optional JSON object of engine and pod settings shared by every configuration. It can set model dtype, attention backend, batching, cache behavior, CPU and memory, and `/dev/shm` size. The launch form lists the supported keys. |
| `workload_points` | An ordered list of `ISL:OSL:MC` strings. Append seconds to give a point a longer measurement window across every experiment, such as `32768:128:32:180`. Each entry runs once, including repeated entries. The default is `256:128:1`. |
| `seconds` | GuideLLM measurement duration for points without an explicit duration. The default is 60 seconds. |
| `point_retries` | Number of retries after a failed GuideLLM job or a point with zero completed requests. The default is 1 and the maximum is 2. |
| `recovery_seconds` | Optional longer window for retrying a point whose requests were all incomplete at cutoff. A value of zero uses the original duration. |
| `recovery_memory_limit_gib` | Optional higher host-memory limit for one redeployment of a configuration after an observed model-server OOM kill. A value of zero disables this recovery. |

Each experiment requires a unique lowercase `name`. Omit both source refs to use the stock image. Specifying either ref selects a source-built transfer stack, using NIXL `v1.4.1` or UCX `v1.22.0` for an omitted ref. An optional `kv_transfer_env` object of string values applies to both worker roles. Experiments that resolve to the same source commits share an image. A stock-only run uses `[{"name":"stock"}]`.

### Variant image cache

Each distinct source build has a Quay tag of the form `pd-v1-base-<prefix>-nixl-<prefix>-ucx-<prefix>-<hash>`. The prefixes show the base image digest and source commits. The SHA-256 hash covers the full base image digest, source repositories and commits, build platform, and the contents of the variant image build context. Changing an experiment name, transfer environment, or workload can reuse the same cached image.

The lookup reads only the tagged OCI index and its image manifest. A hit supplies the immutable image digest and its verification metadata. A miss goes through Buildit and the NIXL runtime probe before the workflow publishes a cache tag. The lookup uses `registry-auth` for private repositories. Publishing uses `registry-push`. If publishing the cache tag fails, the current run can still benchmark the verified image and logs the cache write error.

### Secret bindings

| Crucible binding | Use |
| --- | --- |
| `registry-push` | `registry_authfile` with write access to `quay.io/rajjoshi/crucible-pd-bench`. Buildit uses it to publish variants. |
| `registry-auth` | `registry_authfile` with read access to the serving image repository. The workflow creates a pull secret in the target namespace with credentials for the selected image registry. |
| `target-kubeconfig` | Kubeconfig for the target namespace. The deployment identity also needs `get` and `create` on `pods/exec` to retrieve GuideLLM reports, and `deletecollection` on `jobs.batch` for ownership-checked cleanup after a failed point. |
| `hf-token` | Opaque Hugging Face read token for model and tokenizer access. |

For a stock-only run with public images, bind `{"auths":{}}` in both registry slots. Target nodes need access to pull the official GuideLLM image from GHCR. Keep the target kubeconfig valid through builds, benchmark runs, and cleanup. A cold source build can take about an hour, and the full UCX toggle comparison took about 97 minutes. For a run that exceeds the Waldorf OIDC token lifetime, bind a temporary namespace-scoped credential that covers the run cap and teardown, then revoke it after cleanup.

### Launch JSON

Use the JSON array directly in the Crucible launch form. The `crux` CLI takes form values as strings, so pass the same array as the string value of `experiment_configs`. This example uses the same ISL and MC points for the stock image, a rebuild, and an environment-only change to that rebuild.

```sh
experiments='[
  {"name":"stock"},
  {"name":"ucx-121","nixl_ref":"v1.4.1","ucx_ref":"v1.21.0"},
  {"name":"ucx-121-tuned","nixl_ref":"v1.4.1","ucx_ref":"v1.21.0",
   "kv_transfer_env":{"UCX_RNDV_THRESH":"8192"}}
]'

crux draft-launch "$BENCH_DRAFT" --dispatch-target pirate --max-cost 1 --max-time 4h \
  --params "$(jq -cn --arg ns "$TARGET_NAMESPACE" --arg configs "$experiments" \
    '{target_namespace: $ns, experiment_configs: $configs,
      workload_points: "256:64:1,1024:64:1,2048:64:1,1024:64:4,1024:64:8", seconds: "20"}')"
```

### Recovery and reports

The workflow checks that ISL + OSL stays below `max_model_len` before starting builds. On a failed point it captures diagnostics, confirms the old GuideLLM Job is gone, then waits for the workers and router before retrying. Later points can run after retries are exhausted if the deployment recovered. When the workflow observes a model-server OOM kill and a higher recovery limit is configured, it removes the old release, deploys a fresh release, verifies remote KV transfer, and repeats that configuration's sweep. Later experiments can run once cleanup succeeds, including after a deployment readiness timeout. If cleanup is uncertain, the workflow stops launching releases and the epilogue retries cleanup. Use the release names from the cleanup report if manual removal is needed. [Helm uninstall command](building-blocks/cross-cluster-llm-d-pd/README.md#use-or-remove-the-retained-deployment)

The report preserves the prior attempts and their settings. Final totals use the retained measurement for each point. A point passes when its reports are readable and include at least one successful request. Request errors from a completed measurement stay visible. When recovery changes the duration or the host-memory limit, use the reported settings when interpreting the comparison.

| Run artifact | Contents |
| --- | --- |
| `lookup_variant_cache/cache-lookup.json` | Cache hits, image digests, and IDs of variants that need a build. |
| `verify/exports/sweep.zip` | Original GuideLLM CSV, HTML, and full JSON under `experiments/<name>/points/`, plus image build evidence, deployment evidence, and P/D probe logs. |
| `verify/exports/sweep.json` | Experiment settings, image digests, cache status, resolved source refs, ordered workloads, request counts, report paths, and failures. |
| `verify/exports/dashboard.json` | Metrics and experiment statuses for the Crucible desktop Report pane. |
| `tear_down_deployment/cleanup.json` | Final cleanup status for each Helm release. |

Find the artifacts in the run's **Files** pane or download the complete bundle with `crux run-file "$RUN_ID" verify/exports/sweep.zip --out sweep.zip`. Crucible captures the result files separately from its replay bundle. The 60-point memory rerun published its report and raw archive even though the replay bundle exceeded the controller's 64 MiB limit.

### Plot the sweep in Crucible

In Crucible Playbooks, enable **Settings → Views → Draw pack views** and open **Panes → Report** on a run launched from a pack version that includes [the view plugin](ui/guidellm.js). The report populates when Crucible captures the results. Earlier launches retain their original pack version and expose their artifacts in **Files**.

The chart defaults to total tokens per second versus MC when the run includes an MC sweep. Use **X axis** to switch between MC and ISL and **Y axis** to choose total token throughput, output token throughput, request throughput, mean time to first token, or mean request latency. Use **Fixed workload** to choose between multiple slices for the same axis. Each experiment has its own series. The run artifact contains the original GuideLLM output for every collected point.

### Waldorf validation

#### UCX 1.22 pipeline on and off over TCP

This run used stock vLLM v0.31.0 with bundled NIXL v1.4.1 and UCX v1.22.0. Both cases used Llama 3.1 8B Instruct in BF16, llm-d v1.0.0, and one TP=1 worker per role on separate H200 nodes. Both deployments landed on the same node pair and passed the remote KV transfer probe over TCP. Each case measured every ISL × MC combination for 60 seconds at OSL 128. The workflow collected all 60 reports and removed both Helm releases.

The two entries in `experiment_configs` omit source refs, so the workflow uses the same stock image digest and skips Buildit. This launch pins the model revision and image digest used in the run.

```sh
params="$(jq -cn --arg ns "$TARGET_NAMESPACE" '{
  target_cluster: "waldorf", target_namespace: $ns, llm_d_version: "v1.0.0",
  model: "meta-llama/Meta-Llama-3.1-8B-Instruct",
  model_revision: "0e9e39f249a16976918f6564b8830bc894c89659",
  vllm_base_image: "docker.io/vllm/vllm-openai@sha256:c1c9f6fd5c109ba7f0546a59f5b2f15fb87f64c77782e90a27b648b42a8e67c3",
  transport: "tcp", separate_nodes: "true", max_model_len: "131072",
  prefill_replicas: "1", prefill_tp: "1", decode_replicas: "1", decode_tp: "1",
  node_selector: ({"node.kubernetes.io/instance-type": "gd-8xh200ib-i128"} | tojson),
  model_server: ({
    dtype: "bfloat16", attention_backend: "FLASH_ATTN",
    max_num_batched_tokens: 8192, gpu_memory_utilization: 0.92,
    chunked_prefill: true, prefix_caching: true, enforce_eager: false,
    cpu_cores: 8, memory_request_gib: 16, memory_limit_gib: 64, shm_gib: 64
  } | tojson),
  experiment_configs: ([
    {name: "ucx-122-pipeline-off", kv_transfer_env: {UCX_RMA_PPLN_ENABLE: "n"}},
    {name: "ucx-122-pipeline-on", kv_transfer_env: {UCX_RMA_PPLN_ENABLE: "y"}}
  ] | tojson),
  workload_points: ([[128, 512, 2048, 8192, 32768][] as $isl |
    [1, 2, 4, 8, 16, 32][] as $mc | "\($isl):128:\($mc)"] | join(",")),
  seconds: "60", ready_timeout_minutes: "25"
}')"
crux draft-launch "$BENCH_DRAFT" --dispatch-target pirate --max-cost 1 --max-time 3h --params "$params"
```

Pipeline on increased total token throughput at all 29 points with zero request errors. At ISL 8,192 and MC 4, throughput rose from 8,215 to 24,784 tokens/s. At ISL 32,768 and MC 32, pipeline on completed 23 requests and recorded 417 errors, mostly HTTP 502 and 503. Pipeline off completed 3 requests, with 32 incomplete and zero errors. The run artifacts include all per-request results. The run ID is `playbook_crucible-pd-bench_01a24330-2695-74d1-9ab7-b7edd6bda07f-1796423558`.

#### Cached UCX 1.21 and UCX 1.22 with the pipeline enabled

The follow-up Waldorf run used the same model, TCP transport, and 30-point grid. To reproduce it, use the preceding launch parameters with these changes.

| Input | Value |
| --- | --- |
| `experiment_configs` | `[{"name":"ucx-121","nixl_ref":"v1.4.1","ucx_ref":"v1.21.0"},{"name":"ucx-122-pipeline-on","nixl_ref":"v1.4.1","ucx_ref":"v1.22.0","kv_transfer_env":{"UCX_RMA_PPLN_ENABLE":"y"}}]` |
| `model_server` | Set `memory_limit_gib` to `320` for both cases. The decode worker was OOM-killed at 64 GiB and again at 192 GiB during isolated concurrency-32 checks. |
| `workload_points` | Replace the final entry with `32768:128:32:180`. The earlier 60-second UCX 1.21 run completed zero requests at this point. |

The workflow reused both verified images from Quay. All 60 points passed with 19,099 successful requests, 622 incomplete, and zero errors. At the heaviest point, UCX 1.21 completed one request and UCX 1.22 with the pipeline enabled completed 146. Both releases were removed and the Crucible Report data was published. The run ID is `playbook_crucible-pd-bench_01a24df4-2df5-748a-944c-42567a1a981e-1796604179`.

#### Three times the host memory and automatic recovery

The memory rerun used the same cached variants, TCP transport, workload durations, and H200 node placement for each worker role. To reproduce it, use the cached-variant settings above with `model_server.memory_request_gib` set to `48` and `model_server.memory_limit_gib` set to `960`. Keep `cpu_cores` at `8` and `shm_gib` at `64`. The run used `ready_timeout_minutes=45`, `point_retries=1`, and `recovery_memory_limit_gib=1280`. Both variants finished at 960 GiB. All 60 points passed with 19,418 successful requests, 614 incomplete, and zero request errors across the retained measurements. Both Helm releases were removed. The run ID is `playbook_crucible-pd-bench_01a24f3e-6f13-74be-b4ce-3aea4acdc2ad-1796625822`.

Across the six pipeline-on points with ISL at least 8,192 and MC at least 8, the median relative change was 2.1% higher total token throughput and 2.6% lower mean time to first token. At ISL 32,768 and MC 32, throughput rose from 26,710 to 27,442 tokens/s and mean time to first token fell from 34.18 to 33.47 seconds. Pipeline-on decode peaked at 66.7 GiB in the 960 GiB sweep and 64.4 GiB in the previous sweep. The earlier 320 GiB cap left substantial headroom during the sweep.

At ISL 512 and MC 16, GuideLLM hit a read timeout. The workflow confirmed Job cleanup, waited for the deployment, and passed the point on its second attempt. In a separate pipeline-on run of `32768:128:32:180`, a 64 GiB limit triggered a model-server OOM kill. The workflow removed the failed release, redeployed with a 960 GiB limit, and completed 117 requests with zero request errors. Both releases were removed. The recovery run ID is `playbook_crucible-pd-bench_01a24f9c-e7e8-70a0-85c5-87e4f9585314-1796632012`.

#### RDMA and image build trials

The comparison passed a live Waldorf trial with stock vLLM v0.31.0 and the same image rebuilt with NIXL v1.4.1 and UCX v1.22.0. Both used llm-d v1.0.0, `Qwen/Qwen3-0.6B`, one prefill and one decode at TP=1, and RDMA using `rdma/ib`. The run passed all six GuideLLM workload points across the two images, captured both ISL and MC comparison series, and removed both Helm releases.

A later trial reused the verified UCX v1.22.0 image from Quay and built only the missing UCX v1.21.0 variant. The two variants passed all six requested measurements and were available from the cache after the run.

Earlier single-image runs also passed five-point ISL and MC sweeps with two prefills and one decode at TP=2, and with two prefills and two decodes at TP=1.

## Standalone building blocks

| Building block | Status |
| --- | --- |
| [Cross-cluster pod deploy](building-blocks/cross-cluster-pod-deploy/README.md) | Runs a CPU-only pod on a target cluster, checks its logs, and verifies cleanup. |
| [Cross-cluster llm-d P/D](building-blocks/cross-cluster-llm-d-pd/README.md) | Fetches the selected llm-d release, deploys configurable prefill and decode workers, and returns the verified HTTP endpoint and model. TCP and RDMA runs passed on Waldorf with two TP=1 prefill workers and one TP=2 decode worker. The pack includes a local Waldorf kubeconfig refresh script. |
| [GuideLLM benchmark](building-blocks/guidellm-benchmark/README.md) | Builds once on Pirate, sweeps ISL, OSL and MC sequentially on Waldorf or Pirate, and exports each point's raw CSV, HTML and full JSON. Its [Crucible dashboard](building-blocks/guidellm-benchmark/README.md#open-the-dashboard) displays native JSON and compares throughput and time to first token. |
| [P/D variant build](building-blocks/pd-variant-build/README.md) | Defines vLLM image builds that rebuild NIXL against each selected UCX version, check the loaded UCX version, and report image digests for benchmarking. |
| [UCX build](building-blocks/ucx-build/README.md) | Defines a sequential UCX, NIXL, and vLLM build from a CUDA base. The UCX image built and pushed successfully. The NIXL step failed when Buildah lacked authorization to pull that image. |
| [Hello](building-blocks/hello/workflow.star) | A small example showing how one Crucible task passes an artifact to another. |

For local setup, draft creation, and launch instructions, see the [Crucible setup and workflow guide](crucible-docs/Crucible_%20from%20zero%20to%20workflow.md).
