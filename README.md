# Crucible Bench

Crucible Bench deploys and benchmarks disaggregated prefill and decode (P/D) serving on a target Kubernetes cluster. The root pack runs GuideLLM sweeps against one supplied vLLM image, displays the plots in Crucible Playbooks, and exports the raw benchmark data. The planned comparison workflow will repeat the same workloads across KV transfer configurations. [Upstream Crucible repository](https://github.com/neuralmagic/crucible)

## Deploy and benchmark one vLLM image

The root [Crucible pack](crucible.toml) runs on Pirate. It deploys one llm-d P/D release on the target cluster and verifies it with a chat completion and remote KV transfer probe. It then passes the verified router endpoint and served model to sequential GuideLLM CPU Jobs on that cluster. The Jobs run the official GuideLLM v0.8.1 image pinned by digest and load the tokenizer at the deployed model revision. [Workflow](workflow.star)

Workers resolve tagged vLLM images against the registry at startup. Use the same image digest across runs that need identical vLLM builds. The deployment evidence records the image ID reported by each worker.

The launch form uses the P/D deployment settings and secret bindings from the [deployment building block](building-blocks/cross-cluster-llm-d-pd/README.md). Bind `target-kubeconfig`, `registry-auth` for the serving image, and `hf-token` to the combined pack in Crucible. The namespace must match the kubeconfig. The target identity also needs `get` and `create` on `pods/exec` to retrieve reports, and target nodes need access to pull the GuideLLM image from GHCR.

| Benchmark input | Meaning |
| --- | --- |
| `workload_points` | An ordered list of `ISL:OSL:MC` strings. Each entry runs once, including repeated entries. ISL and OSL are token counts. MC is the number of concurrent request streams. The default is `256:128:1`. |
| `seconds` | GuideLLM measurement duration per point. The default is 60 seconds. |

For a bound draft containing the root pack, set `BENCH_DRAFT` and `TARGET_NAMESPACE` in your shell. This example runs an ISL sweep at MC 1 and an MC sweep at ISL 1024. Both use OSL 64, with one point shared by the sweeps. The CLI takes the ordered points as a comma-separated string.

```sh
crux draft-launch "$BENCH_DRAFT" --dispatch-target pirate --max-cost 1 --max-time 57m \
  --params "$(jq -cn --arg ns "$TARGET_NAMESPACE" \
    '{target_namespace: $ns, workload_points: "256:64:1,1024:64:1,2048:64:1,1024:64:4,1024:64:8", seconds: "20"}')"
```

The workflow checks that ISL + OSL is below the pack's 4096-token context limit before starting workers. It assigns a unique Helm release and tears it down after collection. Later points still run after a point fails. The final run records the failure and retains the reports it collected. A retry needs a new deployment, so launch a fresh run or use `--rerun-of` with `--from check_deployment_config`. Keep the target credential valid through teardown. If the runner is interrupted and cleanup cannot finish, use the run's release name with the [Helm uninstall command](building-blocks/cross-cluster-llm-d-pd/README.md#use-or-remove-the-retained-deployment).

| Run artifact | Contents |
| --- | --- |
| `verify/exports/sweep.zip` | Original GuideLLM CSV, HTML, and full JSON in numbered point directories, plus deployment evidence and the P/D probe log. |
| `verify/exports/sweep.json` | Ordered workload, report paths, request counts, and point failures. |
| `verify/exports/dashboard.json` | Measurements and JSON previews for collected points. Feeds the Crucible desktop Report pane. |
| `tear_down_deployment/cleanup.json` | Helm release cleanup status. |

Find the artifacts in the run's **Files** pane or download the complete bundle with `crux run-file "$RUN_ID" verify/exports/sweep.zip --out sweep.zip`.

### Plot the sweep in Crucible

In Crucible Playbooks, enable **Settings → Views → Draw pack views** and open **Panes → Report** on a run launched from a pack version that includes [the view plugin](ui/guidellm.js). The report populates when Crucible captures the results. Earlier launches retain their original pack version and expose their artifacts in **Files**.

The chart defaults to total tokens per second versus MC when the run includes an MC sweep. Use **X axis** to switch between MC and ISL and **Y axis** to choose total token throughput, output token throughput, request throughput, mean time to first token, or mean request latency. Total token throughput includes input and output tokens from successful requests. Each series holds the other workload settings fixed. The table below the plot links to each point's native GuideLLM JSON.

### Waldorf validation

The integration passed the five-point ISL and MC sweeps with llm-d v1.0.0, `Qwen/Qwen3-0.6B`, and RDMA using `rdma/ib`. The worker configurations were one prefill and one decode at TP=1, two prefills and one decode at TP=2, and two prefills and two decodes at TP=1. The runs captured deployment evidence and full GuideLLM reports, then removed their Helm releases. The five-point chart was verified in Crucible Playbooks.

## Planned comparison workflow

| Input | What it specifies |
| --- | --- |
| vLLM base image | The starting image for the benchmark. |
| Baseline and test configurations | The reference configuration and variants to compare. Each can specify the NIXL version, the NIXL backend and its version (for example, UCX), and environment variables that affect P/D transfers. |
| Model and P/D deployment | The model to serve and the prefill and decode replica counts and parallelism settings. |
| Target cluster | The Kubernetes cluster and namespace where serving and benchmarking will run. Supply the kubeconfig through a Crucible secret binding. The workflow itself runs on `pirate`, the default Crucible cluster. |
| Benchmark suite | Sweep points for input sequence length (ISL), output sequence length (OSL), and maximum concurrency (MC). |

For each configuration, the workflow will prepare the serving image and settings, deploy the P/D stack on the target cluster, and run the benchmark suite against the llm-d router. GuideLLM will generate the workloads. The workflow will keep the model, P/D deployment config, and workload settings consistent across comparisons. [GuideLLM repository](https://github.com/vllm-project/guidellm)

Each run will retain the full GuideLLM output for every configuration and sweep point, including all available aggregate and per-request statistics. The workflow will also generate comparison plots for metrics such as throughput, end-to-end latency, time to first token, and time per output token. The raw data will include enough configuration metadata to reproduce the comparison. [GuideLLM output documentation](https://vllm-project.github.io/guidellm/stable/guides/outputs/)

## Current state

The root pack benchmarks one supplied image and P/D deployment. The variant-image building block provides digest-pinned vLLM images with rebuilt KV transfer stacks. Running the benchmark across those images and plotting cross-configuration comparisons are the next integration steps.

| Building block | Status |
| --- | --- |
| [Cross-cluster pod deploy](building-blocks/cross-cluster-pod-deploy/README.md) | Runs a CPU-only pod on a target cluster, checks its logs, and verifies cleanup. |
| [Cross-cluster llm-d P/D](building-blocks/cross-cluster-llm-d-pd/README.md) | Fetches the selected llm-d release, deploys configurable prefill and decode workers, and returns the verified HTTP endpoint and model. TCP and RDMA runs passed on Waldorf with two TP=1 prefill workers and one TP=2 decode worker. The pack includes a local Waldorf kubeconfig refresh script. |
| [GuideLLM benchmark](building-blocks/guidellm-benchmark/README.md) | Builds once on Pirate, sweeps ISL, OSL and MC sequentially on Waldorf or Pirate, and exports each point's raw CSV, HTML and full JSON. Its [Crucible dashboard](building-blocks/guidellm-benchmark/README.md#open-the-dashboard) displays native JSON and compares throughput and time to first token. |
| [P/D variant build](building-blocks/pd-variant-build/README.md) | Defines vLLM image builds that rebuild NIXL against each selected UCX version, check the loaded UCX version, and report image digests for benchmarking. |
| [UCX build](building-blocks/ucx-build/README.md) | Defines a sequential UCX, NIXL, and vLLM build from a CUDA base. The UCX image built and pushed successfully. The NIXL step failed when Buildah lacked authorization to pull that image. |
| [Hello](building-blocks/hello/workflow.star) | A small example showing how one Crucible task passes an artifact to another. |

For local setup, draft creation, and launch instructions, see the [Crucible setup and workflow guide](crucible-docs/Crucible_%20from%20zero%20to%20workflow.md).
