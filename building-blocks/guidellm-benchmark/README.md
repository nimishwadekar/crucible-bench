# GuideLLM on Waldorf

Crucible dispatches the workflow to Pirate. Its Buildit task publishes the GuideLLM image and passes the digest to a CPU Job in the Waldorf namespace where llm-d is serving. The Job requests two CPUs and 4 GiB of memory. The client calls the service's OpenAI-compatible chat endpoint from inside Waldorf.

The image includes the benchmark runner at `/opt/benchmark.py` and each Python module from `tasks/` at `/opt/tasks/`. To build directly with Podman from this pack directory, run `podman build -f image/Containerfile -t localhost/guidellm-benchmark:0.8.1 .`. [Containerfile](image/Containerfile)

## Wire the benchmark into the parent workflow

The root comparison workflow connects this runner to the llm-d deployment for each experiment, uses the official GuideLLM image directly, and plots the ordered ISL and MC sweeps. [Run a comparison](../../README.md#run-a-comparison) · [Plot the sweep in Crucible](../../README.md#plot-the-sweep-in-crucible)

Use the instructions below to embed the Buildit-backed benchmark in another playbook.

Use the same `target_namespace` parameter and `target-kubeconfig` secret binding as the llm-d deployment. Inject the benchmark's `image/` and `tasks/` directories into the parent workspace. Copy the benchmark parameters, `build`, `benchmark_tasks` and `verify` definitions from [workflow.star](workflow.star). Keep their task names because downstream tasks read the artifacts staged under those names.

The deployment's `deploy_llm_d_pd` task emits `service`, for example `http://<release>-epp.<namespace>.svc:80`. In the parent, replace the assignment to `benches` with the one below. Every point receives the deployment output. Keep `verify` after this assignment and include `[build, deployment] + benches + [verify]` in the parent graph. The parent can omit the standalone `endpoint` parameter when it uses this dependency.

```python
benches = benchmark_tasks(build, deployment, "--endpoint-from deploy_llm_d_pd service")
```

| Workflow input | Meaning |
| --- | --- |
| `target_namespace` | Existing Waldorf namespace, matching the current context in the bound kubeconfig. Supply it for every Waldorf run. |
| `endpoint` | Base URL reachable from the Waldorf pod when running against an existing deployment. |
| `isl`, `osl`, `mc`, `seconds` | Input tokens per prompt (256), output tokens requested per response (128), concurrent request streams (1), and benchmark duration in seconds (60). All accept positive integers. |
| `isl_values`, `osl_values`, `mc_values` | Optional ordered lists of positive decimal strings. A populated list overrides the corresponding scalar for this run. An empty list uses the scalar. |
| `image_pull_secret` | Optional name of an existing Kubernetes registry pull Secret in the target namespace. Omit it if the namespace's default service account or nodes can already pull the Buildit image. |
| `model`, `tokenizer` | Optional served model name and tokenizer ID or path accessible to the pod. |
| `csv_output`, `html_output` | Relative output paths, defaulting to `benchmarks.csv` and `benchmarks.html`. The parent can supply nested paths. |

The Waldorf identity needs to create, get, list, watch and delete Jobs, get and list pods, get pod logs, and access `pods/exec` (get/create). The runner contacts the Waldorf Kubernetes API using the mounted kubeconfig. It uses `kubectl` or `oc` from PATH when available and otherwise downloads the checksum-pinned Linux kubectl used by the deployment pack. The Waldorf pod needs access to the published image, the service and the tokenizer.

## Run a sweep

Supply any of the three list parameters directly to the workflow. One build serves every point. The workflow runs one CPU Job at a time so measurements against the same endpoint do not overlap. It visits every combination in the supplied order, with MC changing fastest, then OSL, then ISL. Repeated values produce separate indexed runs. `seconds` applies to each point, so budget time for all points plus build, scheduling and report transfer.

| Measurement | Workflow parameters | Points |
| --- | --- | ---: |
| Sweep ISL at fixed OSL and MC | `isl_values=["256","512","1024"]`, `osl=128`, `mc=4` | 3 |
| Sweep MC at fixed ISL and OSL | `isl=1024`, `osl=128`, `mc_values=["1","4","8"]` | 3 |
| Cross ISL and MC at fixed OSL | `isl_values=["256","1024"]`, `osl=128`, `mc_values=["1","4"]` | 4 |

For a standalone Waldorf draft, `crux` accepts comma-separated list values in its string-valued launch map. The following launch runs the four-point example. The parent workflow can forward the three `list<string>` parameters directly.

```sh
crux draft-launch "$BENCH_DRAFT" --dispatch-target pirate --max-cost 1 --max-time 2h \
  --params "$(jq -cn --arg ns "$TARGET_NAMESPACE" --arg endpoint "$VLLM_ENDPOINT" \
    '{target_namespace: $ns, endpoint: $endpoint, isl_values: "256,1024", osl: "128", mc_values: "1,4", seconds: "60"}')"
```

## Retrieve the results

Each point publishes its original `reports/benchmarks.csv`, `reports/benchmarks.html` and `reports/benchmarks.json` under its task name (`bench`, `bench_2`, …). The CSV retains all native columns. GuideLLM's JSON also retains the configuration and request-level measurements. [GuideLLM v0.8.1 output formats](https://github.com/vllm-project/guidellm/blob/v0.8.1/docs/en/guides/outputs.md#supported-file-formats)

`verify` checks every planned point against its recorded settings and requires at least one successful request at each point. The result reports `point_count` and summed request counts.

| Export | Contents |
| --- | --- |
| `exports/sweep.zip` | All original files, with a separate directory for each numbered point. Each point's `reports/` directory uses the requested CSV and HTML paths. Its full native JSON is `benchmarks.json`. |
| `exports/sweep.json` | The index also included inside the ZIP. Each entry records ISL, OSL, MC, seconds, endpoint, image digest, job, request counts, and paths inside the archive. |
| `exports/dashboard.json` | The Crucible Report pane reads this file for workload settings, request counts, native mean measurements and a bounded JSON preview per point. |
| `exports/benchmarks.csv` and `exports/benchmarks.html` | The first point's native reports, preserving existing single-run paths. |

A parent depending on `verify` can run `python3 tasks/report_files.py --task verify`. For a sweep it saves `sweep.zip` and `sweep.json`. For a scalar run it saves the CSV and HTML under the requested names. If a run fails before verification completes, individual completed point artifacts are available through `crux run-files "$RUN_ID"`.

## Open the dashboard

In Crucible Playbooks, enable **Settings → Views → Draw pack views**, open a run of this pack, and choose **Panes → Report**. Results appear when `verify` captures `exports/dashboard.json`. Runs made with earlier pack versions have their original reports in **Files**.

- **GuideLLM JSON** opens directly for a single point. For a sweep, open this tab and select a workload row. The pane shows the formatted native JSON, including request details when present. A **JSON preview (truncated)** label marks a partial document. Use **Full JSON** on a controller run to open the original, or extract `points/NNNN/benchmarks.json` from `exports/sweep.zip`.
- **Measurements** compares ISL, OSL and MC with mean output tokens per second and mean time to first token in milliseconds for successful requests. Each native benchmark has its own row. A dash means the metric was absent or its distribution contained zero observations. The request counts above the tabs cover all verified points. [GuideLLM metric definitions](https://github.com/vllm-project/guidellm/blob/v0.8.1/src/guidellm/benchmark/schemas/metrics.py)

For example, to save the second point's complete JSON from a standalone or embedded run:

```sh
crux run-file "$RUN_ID" bench_2/reports/benchmarks.json --out point-2.json
```

To show the dashboard on a parent run, copy the plugin into `ui/` at the parent pack root. If the parent already provides a view plugin, integrate the GuideLLM view into that module because Crucible selects one plugin per pack. For a separate child call, refresh the call lock to expose `exports/dashboard.json` and `exports/sweep.zip`. The parent's dashboard links to the child's exported ZIP. [View plugin](ui/guidellm.js)

## Run the building block on its own

From the `crucible-bench` repository root, push the pack to your benchmark draft. Set `BENCH_DRAFT` and `REVIEWED_VERSION` to the draft ID and the version you edited.

```sh
crux draft-push "$BENCH_DRAFT" building-blocks/guidellm-benchmark --base-version "$REVIEWED_VERSION"
```

For the first run, register the namespace-scoped kubeconfig and bind the returned secret ID to the benchmark draft. Use the same `TARGET_NAMESPACE` at registration and launch. `WALDORF_KUBECONFIG` is your local Waldorf kubeconfig.

```sh
python3 building-blocks/cross-cluster-pod-deploy/smoke.py \
  --export-kubeconfig "$WALDORF_KUBECONFIG" --namespace "$TARGET_NAMESPACE" | \
  crux secret-create "${BENCH_DRAFT}-kubeconfig" --kind kubeconfig
crux secret-bind "$KUBECONFIG_SECRET_ID" --playbook "$BENCH_DRAFT" \
  --declared-name target-kubeconfig --file /var/run/crucible-target/kubeconfig
```

Refresh an existing binding before launch with the repository's Waldorf helper.

```sh
python3 building-blocks/cross-cluster-llm-d-pd/refresh_waldorf_kubeconfig.py \
  --draft "$BENCH_DRAFT" --namespace "$TARGET_NAMESPACE" --kubeconfig "$WALDORF_KUBECONFIG"
```

For an existing, bound draft and a running service, set `BENCH_DRAFT`, `TARGET_NAMESPACE` and `VLLM_ENDPOINT` in your shell and launch one benchmark.

```sh
crux draft-launch "$BENCH_DRAFT" --dispatch-target pirate --max-cost 1 --max-time 2h \
  --params "$(jq -cn --arg ns "$TARGET_NAMESPACE" --arg endpoint "$VLLM_ENDPOINT" \
    '{target_namespace: $ns, endpoint: $endpoint, isl: "1024", osl: "256", mc: "4", seconds: "90"}')"
```

The pod keeps its reports available until the Pirate task streams and checksums each file. After acknowledgement the Job completes and the task deletes it. A Job deadline and TTL bound its lifetime if the runner is interrupted.

For a Pirate-only Kueue draft, stage [crucible-pirate.toml](crucible-pirate.toml) as `crucible.toml` in a copy of the pack and leave `target_namespace` empty. That manifest grants the Kueue workflow server and takes the usual `queue` parameter.
