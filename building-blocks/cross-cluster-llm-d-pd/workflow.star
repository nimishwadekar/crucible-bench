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
    "release_name": {
        "type": "string",
        "default": "crucible-pd-bench",
        "pattern": "^[a-z]([a-z0-9-]{0,38}[a-z0-9])?$",
        "doc": "Helm release name in the target namespace. Defaults to crucible-pd-bench. Choose a unique name for each active deployment.",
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
}

load("deployment.star", "deployment_tasks")

tasks = deployment_tasks(param("ready_timeout_minutes"))
workflow(type = "playbook", tasks = tasks, result = tasks[-1])
