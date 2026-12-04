params = {
    "target_cluster": {
        "type": "string",
        "default": "",
        "doc": "Optional cluster name for run records, such as waldorf. Bind the target's Crucible kubeconfig secret as target-kubeconfig. That kubeconfig determines where the workflow deploys.",
    },
    "target_namespace": {
        "type": "string",
        "required": True,
        "pattern": "^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$",
        "doc": "Existing namespace on the target cluster. It must match the namespace in the bound kubeconfig.",
    },
    "llm_d_version": {
        "type": "string",
        "default": "v1.0.0",
        "pattern": "^v[0-9]+[.][0-9]+[.][0-9]+$",
        "doc": "Upstream llm-d release tag. Defaults to v1.0.0. The workflow fetches the matching NVIDIA vLLM P/D guide and router chart.",
    },
    "model": {"type": "string", "default": "Qwen/Qwen3-0.6B", "doc": "Hugging Face model ID. Defaults to Qwen/Qwen3-0.6B. Bind a Crucible opaque secret containing a Hugging Face read token (HF_TOKEN) as hf-token."},
    "model_revision": {"type": "string", "default": "", "doc": "Optional Hugging Face branch, tag, or commit SHA. With no revision specified, Qwen/Qwen3-0.6B uses commit c1899de289a04d12100db370d81485cdf75e47ca. Other models use their default branch."},
    "vllm_image": {"type": "string", "default": "docker.io/vllm/vllm-openai:v0.30.0", "doc": "Container image for both vLLM worker roles. Include the registry and a tag or digest. Defaults to docker.io/vllm/vllm-openai:v0.30.0. For an authenticated registry, bind a Crucible registry_authfile secret with Docker registry credentials as registry-auth."},
    "prefill_replicas": {"type": "int", "min": 1, "default": 1, "doc": "Number of prefill workers to run. Defaults to 1."},
    "prefill_tp": {"type": "int", "min": 1, "default": 1, "doc": "GPUs per prefill worker for tensor parallelism. Defaults to 1 GPU (TP=1)."},
    "decode_replicas": {"type": "int", "min": 1, "default": 1, "doc": "Number of decode workers to run. Defaults to 1."},
    "decode_tp": {"type": "int", "min": 1, "default": 1, "doc": "GPUs per decode worker for tensor parallelism. Defaults to 1 GPU (TP=1)."},
    "transport": {"type": "string", "default": "rdma", "choices": ["rdma", "tcp"], "doc": "UCX transport for KV cache transfer. Defaults to RDMA with automatic device discovery. Select TCP for a target without RDMA."},
    "node_selector": {"type": "string", "default": "{}", "doc": "JSON object of required node labels for both worker roles. Defaults to {}, which adds no node label filters."},
    "separate_nodes": {"type": "bool", "default": True, "doc": "Require prefill and decode to run on different Kubernetes nodes for TCP or RDMA. On by default. Turn off to allow both roles on the same node during cluster contention."},
    "kueue_queue": {"type": "string", "default": "", "doc": "Optional name of an existing Kueue LocalQueue. By default, the deployment uses the target cluster's admission settings."},
    "ready_timeout_minutes": {"type": "int", "min": 1, "max": 300, "default": 30, "doc": "Minutes to wait for queue admission, scheduling, and worker startup. Defaults to 30 minutes."},
    "kv_transfer_env": {"type": "string", "default": "{}", "doc": "JSON object of UCX or NIXL environment overrides for KV cache transfer. Applies to both worker roles. Defaults to {}."},
    "workload_points": {
        "type": "list<string>",
        "default": ["256:128:1"],
        "doc": "Ordered workload points in ISL:OSL:MC format. For example, 256:128:1 and 1024:128:4 run two points. ISL and OSL are token counts. MC is the number of concurrent request streams.",
    },
    "seconds": {"type": "int", "min": 1, "default": 60, "doc": "GuideLLM measurement duration in seconds for each workload point."},
}

load("building-blocks/cross-cluster-llm-d-pd/deployment.star", "deployment_tasks")

pd = "building-blocks/cross-cluster-llm-d-pd/"
guide = "building-blocks/guidellm-benchmark/tasks/"
validate_workloads = command(
    name = "validate_workloads",
    run = "python3 " + guide + "sweep.py",
    timeout = "1m",
    emits_files = ["workloads.json"],
)

pd_tasks = deployment_tasks(param("ready_timeout_minutes"), prefix = pd, prerequisites = [validate_workloads])
deployment = pd_tasks[-1]

benches = []
for i in range(len(param("workload_points"))):
    benches.append(command(
        name = "bench" if i == 0 else "bench_" + str(i + 1),
        run = "python3 " + guide + "submit.py --deployment-from deploy_llm_d_pd --point " + str(i + 1),
        depends_on = [deployment] + benches[-1:],
        required = False,
        join = "settled",
        timeout = str(param("seconds") + 3300) + "s",
        emits_files = ["reports/benchmarks.csv", "reports/benchmarks.html", "reports/benchmarks.json", "reports/point.json"],
    ))

verify = evaluate(
    name = "verify",
    run = "python3 " + guide + "verify.py --workflow --export exports --allow-partial",
    depends_on = [deployment] + benches,
    join = "settled",
    emits = {"point_count": "integer", "failed_points": "integer",
             "successful": "integer", "errored": "integer", "incomplete": "integer"},
    emits_files = ["exports/sweep.json", "exports/sweep.zip", "exports/dashboard.json"],
)

check_results = evaluate(
    name = "check_benchmark_results",
    run = "python3 " + guide + "verify.py --check-result",
    depends_on = [verify],
)

cleanup = command(
    name = "tear_down_deployment",
    run = "python3 " + pd + "deploy.py --cleanup",
    stage = "epilogue",
    timeout = "5m",
    emits_files = ["cleanup.json"],
)

workflow(type = "playbook", tasks = [validate_workloads] + pd_tasks + benches + [verify, check_results, cleanup], result = verify)
