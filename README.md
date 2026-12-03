# Crucible Bench

Crucible Bench is building a workflow to compare the end-to-end performance of disaggregated prefill and decode (P/D) serving across different KV transfer configurations. Crucible will run the same workloads against each configuration and produce comparison plots alongside the raw benchmark data. [Upstream Crucible repository](https://github.com/neuralmagic/crucible)

## Planned benchmark workflow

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

The repository contains individual Crucible packs, including GuideLLM sweeps. The integrated comparison workflow and plotting are planned.

| Building block | Status |
| --- | --- |
| [Cross-cluster pod deploy](building-blocks/cross-cluster-pod-deploy/README.md) | Runs a CPU-only pod on a target cluster, checks its logs, and verifies cleanup. |
| [Cross-cluster llm-d P/D](building-blocks/cross-cluster-llm-d-pd/README.md) | Fetches the selected llm-d release, deploys configurable prefill and decode workers, and returns the verified HTTP endpoint and model. TCP and RDMA runs passed on Waldorf with two TP=1 prefill workers and one TP=2 decode worker. The pack includes a local Waldorf kubeconfig refresh script. |
| [GuideLLM benchmark](building-blocks/guidellm-benchmark/README.md) | Builds once on Pirate, sweeps ISL, OSL and MC sequentially on Waldorf or Pirate, and exports each point's raw CSV, HTML and full JSON. Its [Crucible dashboard](building-blocks/guidellm-benchmark/README.md#open-the-dashboard) displays native JSON and compares throughput and time to first token. |
| [UCX build](building-blocks/ucx-build/README.md) | Defines a sequential UCX, NIXL, and vLLM build from a CUDA base. The UCX image built and pushed successfully. The NIXL step failed when Buildah lacked authorization to pull that image. |
| [Hello](building-blocks/hello/workflow.star) | A small example showing how one Crucible task passes an artifact to another. |

For local setup, draft creation, and launch instructions, see the [Crucible setup and workflow guide](crucible-docs/Crucible_%20from%20zero%20to%20workflow.md).
