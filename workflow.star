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
    "max_model_len": {"type": "int", "min": 1, "default": 4096, "doc": "vLLM context window in tokens for both roles. Leave room for chat formatting beyond the largest ISL plus OSL. The default is 4,096 tokens."},
    "model_server": {"type": "string", "default": "{}", "doc": "Optional shared model-server settings as a JSON object. Supports dtype, attention_backend, max_num_batched_tokens, gpu_memory_utilization, chunked_prefill, prefix_caching, enforce_eager, cpu_cores, memory_request_gib, memory_limit_gib, and shm_gib."},
    "vllm_base_image": {"type": "string", "default": "docker.io/vllm/vllm-openai:v0.31.0", "doc": "Shared public vLLM image by tag or digest. Bind registry-push for Buildit to publish variants and registry-auth for the target cluster to pull them. Both bindings are Crucible registry_authfile secrets."},
    "experiment_configs": {
        "type": "json",
        "required": True,
        "doc": "Ordered JSON array of 1 to 8 configurations. Enter [{\"name\":\"stock\"}] to benchmark the stock image. Each configuration has a unique name and can specify nixl_ref, ucx_ref, and a kv_transfer_env object. Omit both refs to use the stock image. A source rebuild uses NIXL v1.4.1 or UCX v1.22.0 for an omitted ref.",
    },
    "nixl_repo": {
        "type": "string",
        "default": "https://github.com/ai-dynamo/nixl.git",
        "pattern": "^https://github\\.com/[A-Za-z0-9_.-]+/nixl(\\.git)?$",
        "doc": "Public NIXL source repository shared by rebuilt images.",
    },
    "ucx_repo": {
        "type": "string",
        "default": "https://github.com/openucx/ucx.git",
        "pattern": "^https://github\\.com/[A-Za-z0-9_.-]+/ucx(\\.git)?$",
        "doc": "Public UCX source repository shared by rebuilt images.",
    },
    "prefill_replicas": {"type": "int", "min": 1, "default": 1, "doc": "Number of prefill workers to run. Defaults to 1."},
    "prefill_tp": {"type": "int", "min": 1, "default": 1, "doc": "GPUs per prefill worker for tensor parallelism. Defaults to 1 GPU (TP=1)."},
    "decode_replicas": {"type": "int", "min": 1, "default": 1, "doc": "Number of decode workers to run. Defaults to 1."},
    "decode_tp": {"type": "int", "min": 1, "default": 1, "doc": "GPUs per decode worker for tensor parallelism. Defaults to 1 GPU (TP=1)."},
    "transport": {"type": "string", "default": "rdma", "choices": ["rdma", "tcp"], "doc": "UCX transport for KV cache transfer. Defaults to RDMA with automatic device discovery. Select TCP for a target without RDMA."},
    "node_selector": {"type": "string", "default": "{}", "doc": "JSON object of required node labels for both worker roles. Defaults to {}, which adds no node label filters."},
    "separate_nodes": {"type": "bool", "default": True, "doc": "Require prefill and decode to run on different Kubernetes nodes for TCP or RDMA. On by default. Turn off to allow both roles on the same node during cluster contention."},
    "kueue_queue": {"type": "string", "default": "", "doc": "Optional name of an existing Kueue LocalQueue. By default, the deployment uses the target cluster's admission settings."},
    "ready_timeout_minutes": {"type": "int", "min": 1, "max": 300, "default": 30, "doc": "Minutes to wait for queue admission, scheduling, and worker startup. Defaults to 30 minutes."},
    "workload_points": {
        "type": "list<string>",
        "default": ["256:128:1"],
        "doc": "Ordered workload points in ISL:OSL:MC format. An optional fourth value overrides the duration in seconds for that point across all experiments, for example 32768:128:32:180. ISL and OSL are token counts. MC is the number of concurrent request streams.",
    },
    "seconds": {"type": "int", "min": 1, "default": 60, "doc": "GuideLLM measurement duration when the workload point does not specify its own duration."},
    "point_retries": {"type": "int", "min": 0, "max": 2, "default": 1, "doc": "Retries for a failed benchmark job or a measurement with zero completed requests. The workflow waits for the workers and router before retrying."},
    "recovery_seconds": {"type": "int", "min": 0, "default": 0, "doc": "Optional longer duration for retrying when all requests were incomplete at the cutoff. Zero keeps the original duration."},
    "recovery_memory_limit_gib": {"type": "int", "min": 0, "default": 0, "doc": "Optional host-memory limit for a single experiment redeployment after a confirmed model-server OOM kill. Zero disables redeployment. The limit must exceed the original worker memory limit."},
}

load("building-blocks/cross-cluster-llm-d-pd/deployment.star", "deployment_preflight_tasks")

pd = "building-blocks/cross-cluster-llm-d-pd/"
guide = "building-blocks/guidellm-benchmark/tasks/"
builder = "building-blocks/pd-variant-build/tasks/"
comparison = "PYTHONPATH=" + pd + ":" + guide + ":" + builder + " python3 comparison/"
validate_workloads = command(
    name = "validate_workloads",
    run = "python3 " + guide + "sweep.py",
    timeout = "1m",
    emits_files = ["workloads.json"],
)

plan = command(
    name = "plan_configs",
    run = comparison + "plan_experiments.py",
    depends_on = [validate_workloads],
    timeout = "15m",
    emits = {"build_ids": "list", "base_image": "string", "experiment_ids": "list"},
    emits_files = ["experiment-plan.json"],
)

cache = command(
    name = "lookup_variant_cache",
    run = comparison + "variant_cache.py",
    depends_on = [plan],
    timeout = "10m",
    emits = {"hits": "object", "missing_build_ids": "list"},
    emits_files = ["cache-lookup.json"],
)

build = command(
    name = "build_variant",
    run = "python3 " + builder + "build.py --comparison",
    depends_on = [plan],
    over = each(cache.missing_build_ids, max = 8),
    required = False,
    timeout = "75m",
    emits = {"config": "string", "image": "string", "base_image": "string", "build_id": "string",
             "nixl_ref": "string", "nixl_commit": "string", "ucx_ref": "string", "ucx_commit": "string"},
)

verify_images = command(
    name = "verify_variant",
    run = "PYTHONPATH=comparison python3 " + builder + "verify.py --comparison",
    depends_on = [build],
    over = each(cache.missing_build_ids, max = 8),
    join = "settled",
    required = False,
    timeout = "20m",
    emits = {"config": "string", "image": "string", "base_image": "string", "build_id": "string",
             "nixl_ref": "string", "nixl_commit": "string", "ucx_ref": "string", "ucx_commit": "string",
             "ucx_version": "string", "nixl_version": "string", "ucx_info": "string", "ucx_load_path": "string",
             "cache": "string", "cache_tag": "string"},
)

pd_tasks = deployment_preflight_tasks(prefix = pd, prerequisites = [validate_workloads, verify_images])
experiments = command(
    name = "run_experiment",
    run = comparison + "run_experiments.py",
    depends_on = [plan, cache, pd_tasks[-1], verify_images],
    over = each(plan.experiment_ids, max = 8),
    # Crucible runs shared-workspace map instances in list order, one at a time.
    isolated = False,
    join = "settled",
    required = False,
    emits = {"experiment": "string"},
)

verify = evaluate(
    name = "verify",
    run = comparison + "report_experiments.py",
    depends_on = [plan, experiments],
    join = "settled",
    emits = {"point_count": "integer", "failed_points": "integer", "failed_experiments": "integer",
             "successful": "integer", "errored": "integer", "incomplete": "integer"},
    emits_files = ["exports/sweep.json", "exports/sweep.zip", "exports/dashboard.json"],
)

check_results = evaluate(
    name = "check_benchmark_results",
    run = comparison + "report_experiments.py --check-result",
    depends_on = [verify],
)

cleanup = command(
    name = "tear_down_deployment",
    run = comparison + "run_experiments.py --cleanup",
    stage = "epilogue",
    timeout = "5m",
    emits_files = ["cleanup.json"],
)

workflow(type = "playbook", tasks = [validate_workloads, plan, cache, build, verify_images] + pd_tasks +
         [experiments, verify, check_results, cleanup], result = verify)
