import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.parse import quote
from uuid import uuid4

from deploy import (
    BENCH_RELEASE_PREFIX, DEFAULT_ENGINE_IMAGE, DEFAULT_MODEL, DEFAULT_MODEL_REVISION, MAX_MODEL_LEN, RDMA_EXTENDED_RESOURCE,
    check_target_apis, credentials, fetch, install_kubectl, kube_command, registry_entries, release_version, run,
    target_context,
)


GPU = "nvidia.com/gpu"
DNS_LABEL = r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?"
NAME = r"[A-Za-z0-9](?:[A-Za-z0-9_.-]{0,61}[A-Za-z0-9])?"
RESOURCE = rf"[a-z0-9][a-z0-9.-]*/{NAME}"
NETWORKS = {"tcp": {"tcp"}, "rdma": {"rc", "rc_mlx5", "rc_verbs", "dc", "dc_mlx5"}}
ENGINE_IMAGE = r"(?:[a-z0-9]+(?:[.-][a-z0-9]+)+|localhost)(?::[0-9]+)?/[a-z0-9_./-]+(?::[A-Za-z0-9_.-]+|@sha256:[a-f0-9]{64})"
DEFAULT_TRANSPORT = "rdma"
RDMA_BOOTSTRAP = {"ud", "ud_mlx5", "ud_verbs"}
CUDA_TRANSPORTS = {"cuda_copy", "gdr_copy"}


def string_map(value, name):
    try:
        mapping = json.loads(value)
    except json.JSONDecodeError:
        raise ValueError(f"{name} must be a JSON object of strings") from None
    if not isinstance(mapping, dict) or not all(isinstance(item, str) for item in mapping.values()):
        raise ValueError(f"{name} must be a JSON object of strings")
    return mapping


def placement(params):
    labels = string_map(params.get("node_selector", "{}"), "node_selector")
    if any(not re.fullmatch(rf"(?:[a-z0-9][a-z0-9.-]*/)?{NAME}", key)
           or value and not re.fullmatch(NAME, value) for key, value in labels.items()):
        raise ValueError("node_selector must contain valid Kubernetes labels")
    return labels


def worker_roles(params):
    roles = {role: {"tp": params.get(f"{role}_tp", 1), "replicas": params.get(f"{role}_replicas", 1)}
             for role in ("prefill", "decode")}
    if any(type(value) is not int or value < 1 for role in roles.values() for value in role.values()):
        raise ValueError("Replica counts and TP degrees must be positive integers")
    return roles


def inventory(params):
    namespace = params["target_namespace"]
    transport = params.get("transport", DEFAULT_TRANSPORT)
    labels = placement(params)
    if not re.fullmatch(DNS_LABEL, namespace):
        raise ValueError("Invalid target_namespace")
    if transport not in NETWORKS:
        raise ValueError("transport must be tcp or rdma")
    context, host = target_context(namespace)
    devices, policies, nodes, coreweave_ib = set(), set(), [], False
    needs_discovery = transport == "rdma"
    with tempfile.TemporaryDirectory(prefix="crucible-pd-inventory-") as temporary:
        directory = Path(temporary)
        kube = kube_command(install_kubectl(directory), directory, context, namespace)
        api_resources = check_target_apis(kube)
        if needs_discovery:
            devices, policies, nodes, coreweave_ib = discover_devices(kube, host, labels)
    candidates = {name: {"type": RDMA_EXTENDED_RESOURCE, "quantity": 1} for name in sorted(devices | policies)}
    report = {"target_cluster": params.get("target_cluster", "").strip() or host,
              "required_apis": api_resources, "nodes": nodes, "coreweave_ib": coreweave_ib,
              "rdma_candidates": candidates,
              "nic_policy_resources": sorted(policies), "node_selector": labels}
    Path("cluster-inventory.json").write_text(json.dumps(report, indent=2) + "\n")
    if needs_discovery and not candidates:
        raise ValueError("No RDMA device resource was found on the target nodes or in NicClusterPolicy. Check the target's RDMA device plugin and discovery permissions")
    return {"needs_discovery": needs_discovery and not coreweave_ib}


def discover_devices(kube, host, labels):
    result = run(kube + ["get", "nodes", "-o", "json"])
    nodes = json.loads(result.stdout)["items"] if result.returncode == 0 else []
    policies = set()
    result = run(kube + ["get", "nicclusterpolicies.mellanox.com", "-o", "json"])
    if result.returncode == 0:
        for policy in json.loads(result.stdout)["items"]:
            raw = policy.get("spec", {}).get("rdmaSharedDevicePlugin", {}).get("config") or "{}"
            for entry in json.loads(raw).get("configList", []):
                resource = f"{entry.get('resourcePrefix') or 'rdma'}/{entry.get('resourceName', '')}"
                if re.fullmatch(RESOURCE, resource) and resource != GPU:
                    policies.add(resource)

    candidates = set()
    evidence = []
    coreweave_ib = False
    for node in nodes:
        spec, status = node["spec"], node["status"]
        advertised = status.get("capacity", {}).keys() | status.get("allocatable", {}).keys()
        if GPU not in advertised:
            continue
        metadata = node["metadata"]
        node_labels = metadata.get("labels", {})
        is_coreweave = (host.endswith((".coreweave.com", ".coreweave.cloud"))
                        or spec.get("providerID", "").startswith("coreweave://")
                        or any(".coreweave.cloud/" in label for label in node_labels))
        devices = {key for key in advertised if re.fullmatch(RESOURCE, key)
                   and (key.startswith("rdma/") or key in policies)}
        coreweave_ib |= is_coreweave and "rdma/ib" in devices
        if devices:
            evidence.append({"name": metadata["name"], "rdma": sorted(devices),
                             "matches_node_selector": all(node_labels.get(k) == v for k, v in labels.items())})
        candidates.update(devices)
    return candidates, policies, evidence, coreweave_ib


def model_metadata(model, revision, token):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*(?:/[A-Za-z0-9][A-Za-z0-9_.-]*)?", model):
        raise ValueError("model must be a Hugging Face model ID")
    endpoint = f"https://huggingface.co/api/models/{model}"
    if revision:
        endpoint += f"/revision/{quote(revision, safe='')}"
    try:
        info = json.loads(fetch(endpoint, token=token))
        resolved = info["sha"]
        if not re.fullmatch(r"[0-9a-f]{40}", resolved):
            raise ValueError("Hugging Face did not return a model commit SHA")
        if (info.get("gated") or info.get("private")) and not token:
            raise ValueError("Bind an hf-token with access to the selected model")
        config = json.loads(fetch(f"https://huggingface.co/{model}/resolve/{resolved}/config.json", token=token))
    except OSError as error:
        status = f" (HTTP {error.code})" if hasattr(error, "code") else ""
        requested = revision or "the default revision"
        raise RuntimeError(f"Could not read Hugging Face model {model} at {requested}{status}. Check the revision and secret access") from None
    return resolved, config.get("text_config") or config


def worker_environment(params, transport):
    env = string_map(params.get("kv_transfer_env", "{}"), "kv_transfer_env")
    if any(not re.fullmatch(r"(?:UCX_|NIXL_|VLLM_NIXL_)[A-Z0-9_]+", key) or "\x00" in value
           for key, value in env.items()):
        raise ValueError("kv_transfer_env accepts UCX, NIXL, and VLLM_NIXL tuning variables")
    reserved = {"UCX_LOG_LEVEL", "VLLM_NIXL_SIDE_CHANNEL_HOST", "VLLM_NIXL_SIDE_CHANNEL_PORT"}
    if reserved.intersection(env):
        raise ValueError("kv_transfer_env cannot override UCX verification logging or side-channel address settings")
    network = "tcp" if transport == "tcp" else "rc"
    tls = env.get("UCX_TLS", f"{network},cuda_copy")
    enabled = set(tls.split(","))
    allowed = NETWORKS[transport] | CUDA_TRANSPORTS | (RDMA_BOOTSTRAP if transport == "rdma" else set())
    if not enabled.intersection(NETWORKS[transport]) or "cuda_copy" not in enabled or enabled - allowed:
        raise ValueError(f"UCX_TLS must select {transport} and cuda_copy with no alternative transport")
    env.update(UCX_TLS=tls, UCX_LOG_LEVEL="info")
    return env


def model_server_settings(params):
    settings = json.loads(params.get("model_server", "{}"))
    validators = {
        "dtype": lambda value: isinstance(value, str) and value in ("auto", "bfloat16", "float16", "float32"),
        "attention_backend": lambda value: isinstance(value, str) and re.fullmatch(r"[A-Z][A-Z0-9_]*", value),
        "gpu_memory_utilization": lambda value: type(value) in (int, float) and 0 < value <= 1,
    }
    for key in ("max_num_batched_tokens", "cpu_cores", "memory_request_gib", "memory_limit_gib", "shm_gib"):
        validators[key] = lambda value: type(value) is int and value > 0
    for key in ("chunked_prefill", "prefix_caching", "enforce_eager"):
        validators[key] = lambda value: type(value) is bool
    if not isinstance(settings, dict):
        raise ValueError("model_server must be a JSON object")
    for key, value in settings.items():
        if key not in validators or not validators[key](value):
            raise ValueError(f"Invalid model_server setting: {key}")
    if settings.get("memory_request_gib", 8) > settings.get("memory_limit_gib", 12):
        raise ValueError("Model-server memory request must be at most its memory limit")
    return settings


def check_workload_context(workloads, max_model_len):
    for number, point in enumerate(workloads, 1):
        if point["isl"] + point["osl"] >= max_model_len:
            raise ValueError(f"Workload point {number}: ISL + OSL must be below the {max_model_len}-token "
                             "vLLM context limit to leave room for chat formatting")


def check(params, cluster, rdma):
    release_version(params)
    max_model_len = params.get("max_model_len", MAX_MODEL_LEN)
    model_server = model_server_settings(params)
    managed = "workload_points" in params
    ownership = {}
    if managed:
        workloads = json.loads(Path("inputs/validate_workloads/workloads.json").read_text())
        check_workload_context(workloads, max_model_len)
        attempt = uuid4().hex[:12]
        ownership = {"release": BENCH_RELEASE_PREFIX + attempt, "attempt": attempt}
    release = ownership.get("release") or params["release_name"]
    if not re.fullmatch(r"[a-z]([a-z0-9-]{0,38}[a-z0-9])?", release):
        raise ValueError("Invalid release_name")
    roles = worker_roles(params)
    transport = params.get("transport", DEFAULT_TRANSPORT)
    if transport not in NETWORKS:
        raise ValueError("transport must be tcp or rdma")
    resource = ""
    request = {}
    if transport == "rdma":
        resource = "rdma/ib" if cluster["coreweave_ib"] else rdma.get("resource", "")
        candidates = cluster["rdma_candidates"]
        if resource not in candidates:
            raise ValueError("RDMA discovery did not select a device resource for this target. Check the discovery task's evidence")
        # Earlier inventory artifacts listed only the advertised names.
        request = candidates[resource] if isinstance(candidates, dict) else {
            "type": RDMA_EXTENDED_RESOURCE, "quantity": 1,
        }
    separate_nodes = params.get("separate_nodes", True)
    queue = params.get("kueue_queue", "")
    if queue and not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]{0,61}[a-z0-9])?", queue):
        raise ValueError("kueue_queue must be a valid Kubernetes label value for a LocalQueue name")
    env = worker_environment(params, transport)

    token, auths = credentials()
    comparison = "vllm_base_image" in params
    image = params.get("vllm_base_image") or params.get("vllm_image") or DEFAULT_ENGINE_IMAGE
    if not re.fullmatch(ENGINE_IMAGE, image):
        raise ValueError("vllm_image must be registry-qualified and include a tag or SHA-256 digest")
    if not comparison and auths and not registry_entries(auths, image):
        raise ValueError("Bind the Crucible registry authfile for the vLLM image registry as registry-auth")

    model = params.get("model") or DEFAULT_MODEL
    revision = params.get("model_revision") or (DEFAULT_MODEL_REVISION if model == DEFAULT_MODEL else "")
    revision, model_config = model_metadata(model, revision, token)
    heads = model_config.get("num_attention_heads")
    if isinstance(heads, int) and any(heads % role["tp"] for role in roles.values()):
        raise ValueError("Each role's TP degree must divide the model's attention head count")
    status = "pack-default" if (
        model == DEFAULT_MODEL and revision == DEFAULT_MODEL_REVISION and image == DEFAULT_ENGINE_IMAGE
        and all(role["tp"] == 1 for role in roles.values())
    ) else "unverified"
    result = {
        **ownership,
        "model": model, "modelRevision": revision, "servedModelName": model, "engineImage": image,
        "maxModelLen": max_model_len, "modelServer": model_server,
        "roles": roles, "nodeSelector": cluster["node_selector"], "separateNodes": separate_nodes, "kueueQueue": queue,
        "targetCluster": params.get("target_cluster", "").strip() or cluster.get("target_cluster", ""),
        "rdmaResource": resource, "rdmaResourceType": request.get("type"), "rdmaResourceQuantity": request.get("quantity"),
        "transport": transport, "workerEnv": env,
        "hfSecret": f"{release}-hf" if token else "",
        "pullSecret": f"{release}-registry" if auths else "",
        "managedPullSecret": bool(auths), "compatibility": status,
    }
    Path("deployment-config.json").write_text(json.dumps(result, indent=2) + "\n")
    print(f"Image and TP compatibility: {status}. Runtime verification will check P/D and {transport}.", file=sys.stderr)
    return {}


def experiment_config(shared, image, environment):
    if not re.fullmatch(ENGINE_IMAGE, image):
        raise ValueError("Experiment image must be registry-qualified and include a tag or SHA-256 digest")
    token, auths = credentials()
    attempt = uuid4().hex[:12]
    release = BENCH_RELEASE_PREFIX + attempt
    pull_secret = bool(registry_entries(auths, image))
    return {
        **shared,
        "release": release,
        "attempt": attempt,
        "engineImage": image,
        "workerEnv": environment,
        "hfSecret": f"{release}-hf" if token else "",
        "pullSecret": f"{release}-registry" if pull_secret else "",
        "managedPullSecret": pull_secret,
        "compatibility": "unverified",
    }


def main():
    data = json.loads(Path(os.environ["CRUCIBLE_INPUTS_FILE"]).read_text())
    params = data["params"]
    mode, = sys.argv[1:]
    if mode == "inventory":
        result = inventory(params)
    elif mode == "check":
        cluster = json.loads(Path("inputs/gather_cluster_info/cluster-inventory.json").read_text())
        result = check(params, cluster, data.get("discover_rdma_resource") or {})
    else:
        raise ValueError("Use preflight.py inventory or preflight.py check")
    print(json.dumps(result))


if __name__ == "__main__":
    try:
        main()
    except (KeyError, OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
        sys.exit(str(error))
