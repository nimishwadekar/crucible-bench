import hashlib
import ipaddress
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen
from uuid import uuid4


PACK = Path(__file__).resolve().parent
KUBECONFIG = Path("/var/run/crucible-target/kubeconfig")
HF_TOKEN = KUBECONFIG.with_name("hf-token")
REGISTRY_AUTH = KUBECONFIG.with_name("registry-auth.json")
ROUTER_REPOSITORY = "llm-d/charts/llm-d-router-standalone"
ROUTER_CHART = "llm-d-router-standalone"
DEFAULT_LLM_D_VERSION = "v1.0.0"
DEFAULT_MODEL = "Qwen/Qwen3-0.6B"
DEFAULT_MODEL_REVISION = "c1899de289a04d12100db370d81485cdf75e47ca"
DEFAULT_ENGINE_IMAGE = "docker.io/vllm/vllm-openai:v0.30.0"
MAX_MODEL_LEN = 4096
PROBE_IMAGE = "docker.io/library/python:3.12.12-slim"
RDMA_EXTENDED_RESOURCE = "extended-resource"
WORKER_LABEL = "app.kubernetes.io/instance"
ROLE_LABEL = "llm-d.ai/role"
ATTEMPT_LABEL = "crucible-attempt"
BENCH_RELEASE_PREFIX = "crux-pd-bench-"
SET_RESOURCE = "disaggregatedsets.disaggregatedset.x-k8s.io"
POOL_RESOURCE = "inferencepools.inference.networking.k8s.io"
REQUIRED_TARGET_APIS = (
    (SET_RESOURCE, "v1", "DisaggregatedSet", "LeaderWorkerSet with DisaggregatedSet enabled"),
    (POOL_RESOURCE, "v1", "InferencePool", "Gateway API Inference Extension CRDs"),
)

HELM_SHA256 = {
    "amd64": "0165ee4a2db012cc657381001e593e981f42aa5707acdd50658326790c9d0dc3",
    "arm64": "56b9d1b0e0efbb739be6e68a37860ace8ec9c7d3e6424e3b55d4c459bc3a0401",
}
KUBECTL_SHA256 = {
    "amd64": "7721f265e18709862655affba5343e85e1980639395d5754473dafaadcaa69e3",
    "arm64": "420e6110e3ba7ee5a3927b5af868d18df17aae36b720529ffa4e9e945aa95450",
}
PERMISSIONS = {
    "secrets": "get list create update delete",
    "configmaps": "get create delete",
    "serviceaccounts": "get create delete",
    "services": "get create delete",
    "deployments.apps": "get list watch create delete",
    "replicasets.apps": "get list",
    "roles.rbac.authorization.k8s.io": "get create delete",
    "rolebindings.rbac.authorization.k8s.io": "get create delete",
    POOL_RESOURCE: "get list watch create delete",
    SET_RESOURCE: "get create delete",
    "jobs.batch": "get list watch create delete",
    "pods": "get list watch",
    "pods/log": "get",
}


def progress(message):
    print(message, file=sys.stderr, flush=True)


def run(args, *, timeout=20, data=None):
    return subprocess.run(args, input=data, capture_output=True, text=True, timeout=timeout)


def output(args, **kwargs):
    result = run(args, **kwargs)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip() or f"{Path(args[0]).name} failed")
    return result.stdout


class SameOriginAuthRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        token = req.get_header("Authorization")
        if redirected and token and urlsplit(req.full_url)[:2] == urlsplit(newurl)[:2]:
            redirected.add_unredirected_header("Authorization", token)
        return redirected


def fetch(url, *, accept=None, token=None):
    request = Request(url, headers={"Accept": accept} if accept else {})
    open_response = urlopen
    if token:
        request.add_unredirected_header("Authorization", f"Bearer {token}")
        open_response = build_opener(SameOriginAuthRedirect()).open
    with open_response(request, timeout=30) as response:
        return response.read()


def verify_content(content, checksum, name):
    if hashlib.sha256(content).hexdigest() != checksum:
        raise RuntimeError(f"SHA-256 mismatch for {name}")


def runner_arch():
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(platform.machine())
    if platform.system() != "Linux" or arch is None:
        raise RuntimeError("Deploy from a Linux amd64 or arm64 Crucible loop pod")
    return arch


def install_kubectl(directory):
    arch = runner_arch()
    kubectl = directory / "kubectl"
    binary = fetch(f"https://dl.k8s.io/release/v1.34.1/bin/linux/{arch}/kubectl")
    verify_content(binary, KUBECTL_SHA256[arch], "kubectl")
    kubectl.write_bytes(binary)
    kubectl.chmod(0o700)
    return str(kubectl)


def runner_tools(directory):
    arch = runner_arch()
    helm_archive = f"helm-v3.20.1-linux-{arch}.tar.gz"
    archive = fetch(f"https://get.helm.sh/{helm_archive}")
    verify_content(archive, HELM_SHA256[arch], helm_archive)
    archive_path = directory / helm_archive
    archive_path.write_bytes(archive)
    helm = directory / "helm"
    with tarfile.open(archive_path) as tar, helm.open("wb") as binary:
        shutil.copyfileobj(tar.extractfile(f"linux-{arch}/helm"), binary)
    helm.chmod(0o700)
    return str(helm), install_kubectl(directory)


def kube_command(binary, directory, context, namespace):
    return [binary, "--context", context, "--cache-dir", str(directory / "kube-cache"),
            "--request-timeout=12s", "--kubeconfig", str(KUBECONFIG), "--namespace", namespace]


def credentials():
    try:
        token = HF_TOKEN.read_text().strip()
        registry = json.loads(REGISTRY_AUTH.read_text())
    except FileNotFoundError:
        raise RuntimeError("Bind hf-token and registry-auth to the playbook") from None
    except (UnicodeError, json.JSONDecodeError):
        raise ValueError("Invalid hf-token or registry-auth secret encoding") from None
    if token and token != "disabled" and not re.fullmatch(r"hf_[A-Za-z0-9]+", token):
        raise ValueError("Bind a Hugging Face token or the public-model placeholder disabled")
    if not isinstance(registry, dict) or set(registry) != {"auths"} or not isinstance(registry["auths"], dict):
        raise ValueError('Bind an inline Docker authfile with an auths object or {"auths":{}} for public images')
    return (None if token in ("", "disabled") else token), registry["auths"]


def registry_entries(auths, image):
    host = image.split("/", 1)[0]
    docker_hosts = {"docker.io", "index.docker.io", "registry-1.docker.io"}
    registry_hosts = docker_hosts if host in docker_hosts else {host}
    return {key: entry for key, entry in auths.items()
            if urlsplit(key if "://" in key else "//" + key).netloc in registry_hosts}


def release_version(params):
    version = params.get("llm_d_version", DEFAULT_LLM_D_VERSION)
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("llm_d_version must be an upstream release tag such as v1.0.0")
    return version


def pull_router_chart(version):
    scope = urlencode({"service": "ghcr.io", "scope": f"repository:{ROUTER_REPOSITORY}:pull"}, safe=":/")
    try:
        token = json.loads(fetch(f"https://ghcr.io/token?{scope}"))["token"]
        registry = f"https://ghcr.io/v2/{ROUTER_REPOSITORY}"
        manifest = json.loads(fetch(
            f"{registry}/manifests/{version}", token=token,
            accept="application/vnd.oci.image.manifest.v1+json",
        ))
        digest, = [layer["digest"] for layer in manifest["layers"]
                   if layer["mediaType"] == "application/vnd.cncf.helm.chart.content.v1.tar+gzip"]
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            raise ValueError("Invalid chart layer digest in the upstream OCI manifest")
        archive = fetch(f"{registry}/blobs/{digest}", token=token)
    except (KeyError, OSError, ValueError) as error:
        raise RuntimeError(f"Cannot pull upstream router chart {version} from GHCR: {error}") from None
    verify_content(archive, digest.removeprefix("sha256:"), "router chart")
    return archive, digest


def load_upstream_guide(version, directory, helm_binary):
    guide = "guides/pd-disaggregation"
    base = f"{guide}/modelserver/gpu/vllm/base"
    paths = {
        "workers": f"{base}/disaggregatedset.yaml",
        "account": f"{base}/serviceaccount.yaml",
        "router_base": "guides/recipes/router/base.values.yaml",
        "router_pd": f"{guide}/router/pd-disaggregation.values.yaml",
        "sidecar": "guides/recipes/modelserver/components/images/routing-sidecar/release/kustomization.yaml",
        "env": "guides/env.sh",
    }
    downloaded = {}
    hashes = {}
    for name, path in paths.items():
        url = f"https://raw.githubusercontent.com/llm-d/llm-d/{version}/{path}"
        try:
            content = fetch(url)
        except OSError as error:
            raise RuntimeError(f"Cannot read llm-d {version} guide file {path}: {error}") from None
        downloaded[name] = content
        hashes[path] = hashlib.sha256(content).hexdigest()

    match = re.search(rb"^export ROUTER_CHART_VERSION=(v?[0-9]+\.[0-9]+\.[0-9]+)\s*$", downloaded.pop("env"), re.MULTILINE)
    if not match:
        raise ValueError(f"llm-d {version} does not declare a supported router chart version in guides/env.sh")

    # Helm already ships in the runner and can decode the upstream YAML without another dependency.
    reader = directory / "guide-reader"
    (reader / "templates").mkdir(parents=True)
    (reader / "Chart.yaml").write_text('{"apiVersion":"v2","name":"guide-reader","version":"0.1.0"}')
    for name, content in downloaded.items():
        (reader / f"{name}.yaml").write_bytes(content)
    (reader / "templates" / "read.yaml").write_text(
        '{{- $files := .Files -}}{{- $docs := dict -}}'
        '{{- range $path, $_ := .Files.Glob "*.yaml" -}}'
        '{{- if ne $path "Chart.yaml" -}}'
        '{{- $_ := set $docs (trimSuffix ".yaml" $path) ($files.Get $path | fromYaml) -}}'
        '{{- end -}}{{- end -}}{{ $docs | toJson }}\n'
    )
    # Root values.yaml is reserved by Helm. The guide reader uses named source files instead.
    rendered = output([helm_binary, "template", "guide", str(reader)], timeout=30)
    documents = json.loads(rendered.splitlines()[-1])
    if set(documents) != set(downloaded) or any(not doc or "Error" in doc for doc in documents.values()):
        raise ValueError(f"Cannot parse the llm-d {version} guide YAML")
    return documents, match[1].decode(), hashes


def patch_workers(workers, account, sidecar_image, release, config):
    if (workers.get("kind") != "DisaggregatedSet"
            or workers.get("apiVersion") != "disaggregatedset.x-k8s.io/v1"
            or account.get("kind") != "ServiceAccount"):
        raise ValueError("Upstream guide must provide a v1 DisaggregatedSet and its ServiceAccount")
    name = f"{release}-workers"
    for resource in (workers, account):
        resource["metadata"]["name"] = name
        resource["metadata"].setdefault("labels", {})[WORKER_LABEL] = release
    workers["metadata"]["labels"].pop("llm-d.ai/model", None)
    if queue := config.get("kueueQueue"):
        workers["metadata"]["labels"]["kueue.x-k8s.io/queue-name"] = queue
    spec = workers["spec"]
    roles = {role["name"]: role["spec"] for role in spec["roles"]}
    if set(roles) != set(config["roles"]) or spec.get("slices") != 1:
        raise ValueError("Upstream guide must define one slice with prefill and decode roles")
    worker_ports = {}
    for role, settings in config["roles"].items():
        role_spec = roles[role]
        role_spec["replicas"] = settings["replicas"]
        # A rollout must also fit on two-GPU verification clusters.
        role_spec["rolloutStrategy"]["rollingUpdateConfiguration"].update(maxSurge=0, maxUnavailable=1)
        template = role_spec["leaderWorkerTemplate"]
        if template["size"] != 1:
            raise ValueError("Upstream guide must use single-node model workers")
        pod = template["workerTemplate"]
        labels = pod["metadata"]["labels"]
        labels[WORKER_LABEL] = release
        labels[ROLE_LABEL] = role
        labels.pop("llm-d.ai/model", None)
        pod = pod["spec"]
        pod["serviceAccountName"] = name
        pod.setdefault("securityContext", {}).update(
            runAsNonRoot=True, runAsUser=1000, fsGroup=1000, seccompProfile={"type": "RuntimeDefault"},
        )
        if config["nodeSelector"]:
            pod.setdefault("nodeSelector", {}).update(config["nodeSelector"])
        if config["pullSecret"]:
            pod.setdefault("imagePullSecrets", []).append({"name": config["pullSecret"]})
        if config["separateNodes"]:
            opposite = "decode" if role == "prefill" else "prefill"
            rule = {"topologyKey": "kubernetes.io/hostname", "labelSelector": {
                "matchLabels": {WORKER_LABEL: release, ROLE_LABEL: opposite},
            }}
            anti = pod.setdefault("affinity", {}).setdefault("podAntiAffinity", {})
            anti.setdefault("requiredDuringSchedulingIgnoredDuringExecution", []).append(rule)
        server, = [item for item in pod["containers"] if item["name"] == "modelserver"]
        worker_ports[role], = [item["containerPort"] for item in server["ports"] if item["name"] == "modelserver"]
        patch_modelserver(server, settings["tp"], config)
        if shm_gib := config.get("modelServer", {}).get("shm_gib"):
            mount, = [item for item in server["volumeMounts"] if item["mountPath"] == "/dev/shm"]
            volume, = [item for item in pod["volumes"] if item["name"] == mount["name"]]
            volume["emptyDir"].update(medium="Memory", sizeLimit=f"{shm_gib}Gi")
        pod.setdefault("volumes", []).append({"name": "workspace", "emptyDir": {}})
        if role == "decode":
            sidecar, = [item for item in pod["initContainers"] if item["name"] == "routing-proxy"]
            sidecar["image"] = sidecar_image
            sidecar_port, = [item["containerPort"] for item in sidecar["ports"] if item["name"] == "sidecar"]
            sidecar.setdefault("readinessProbe", {"tcpSocket": {"port": "sidecar"}})
            sidecar.setdefault("securityContext", {}).update(
                allowPrivilegeEscalation=False, capabilities={"drop": ["ALL"]},
            )
    if worker_ports["prefill"] != sidecar_port:
        raise ValueError("The prefill server and decode routing sidecar must expose the same router port")
    return worker_ports


def patch_modelserver(server, tp, config):
    server["image"] = config["engineImage"]
    server["imagePullPolicy"] = "IfNotPresent" if "@sha256:" in server["image"] else "Always"
    upstream_model, *args = server["args"]
    if upstream_model.startswith("-") or "--kv-transfer-config" not in args:
        raise ValueError("Upstream guide must pass the model and NIXL config as vLLM arguments")
    replaced = ("--tensor-parallel-size=", "--revision=", "--served-model-name=", "--max-model-len=")
    if config["model"] != upstream_model:
        replaced += ("--tool-call-parser=", "--reasoning-parser=", "--enable-auto-tool-choice")
    args = [arg for arg in args if not arg.startswith(replaced) and arg != "--enforce-eager"]
    kv_index = args.index("--kv-transfer-config") + 1
    kv = json.loads(args[kv_index])
    if kv["kv_connector"] != "NixlConnector":
        raise ValueError("Upstream guide must use vLLM NixlConnector")
    kv["kv_load_failure_policy"] = "fail"
    args[kv_index] = json.dumps(kv, separators=(",", ":"))
    settings = config.get("modelServer", {})
    for key in ("dtype", "attention_backend", "max_num_batched_tokens", "gpu_memory_utilization"):
        if key in settings:
            args.append(f"--{key.replace('_', '-')}={settings[key]}")
    for key in ("chunked_prefill", "prefix_caching"):
        if key in settings:
            prefix = "--enable-" if settings[key] else "--no-enable-"
            args.append(prefix + key.replace("_", "-"))
    if settings.get("enforce_eager", True):
        args.append("--enforce-eager")
    server["args"] = [config["model"], *args, f"--tensor-parallel-size={tp}",
                      f"--revision={config['modelRevision']}", f"--served-model-name={config['servedModelName']}",
                      f"--max-model-len={config.get('maxModelLen', MAX_MODEL_LEN)}"]
    env = {entry["name"]: entry for entry in server.get("env", []) if entry["name"] != "HF_TOKEN"}
    nixl_port, = [item["containerPort"] for item in server["ports"] if item["name"] == "nixl"]
    values = {"HOME": "/workspace", "HF_HOME": "/workspace/huggingface",
              "VLLM_NIXL_SIDE_CHANNEL_PORT": str(nixl_port), "VLLM_HTTP_TIMEOUT_KEEP_ALIVE": "120",
              **config["workerEnv"]}
    env.update({key: {"name": key, "value": value} for key, value in values.items()})
    if config["hfSecret"]:
        env["HF_TOKEN"] = {"name": "HF_TOKEN", "valueFrom": {"secretKeyRef": {
            "name": config["hfSecret"], "key": "HF_TOKEN",
        }}}
    server["env"] = list(env.values())
    resources = server["resources"]
    resources["requests"].update({"cpu": str(settings.get("cpu_cores", 2)),
                                  "memory": f"{settings.get('memory_request_gib', 8)}Gi", "nvidia.com/gpu": str(tp)})
    resources["limits"].update({"memory": f"{settings.get('memory_limit_gib', 12)}Gi", "nvidia.com/gpu": str(tp)})
    if "cpu_cores" in settings:
        resources["limits"]["cpu"] = resources["requests"]["cpu"]
    else:
        resources["limits"].pop("cpu", None)
    security = server.setdefault("securityContext", {})
    security["allowPrivilegeEscalation"] = False
    security["capabilities"] = {"drop": ["ALL"]}
    if resource := config["rdmaResource"]:
        kind = config.get("rdmaResourceType", RDMA_EXTENDED_RESOURCE)
        quantity = config.get("rdmaResourceQuantity", 1)
        if kind != RDMA_EXTENDED_RESOURCE or type(quantity) is not int or quantity < 1:
            raise ValueError("RDMA requires a Kubernetes extended resource with a positive integer quantity")
        resources["requests"][resource] = resources["limits"][resource] = str(quantity)
        security["capabilities"]["add"] = ["IPC_LOCK"]
    server.setdefault("volumeMounts", []).append({"name": "workspace", "mountPath": "/workspace"})


def prepare_chart(directory, helm_binary, version, release, config):
    documents, router_version, hashes = load_upstream_guide(version, directory, helm_binary)
    image, = documents["sidecar"]["images"]
    if image["name"] != "REPLACE_ROUTING_SIDECAR_IMAGE":
        raise ValueError("Upstream guide does not identify the release's routing sidecar image")
    sidecar = f"{image['newName']}:{image['newTag']}"
    workers, account = documents["workers"], documents["account"]
    worker_ports = patch_workers(workers, account, sidecar, release, config)
    archive, digest = pull_router_chart(router_version)
    semver = router_version.removeprefix("v")
    chart = directory / "chart"
    (chart / "templates").mkdir(parents=True)
    (chart / "charts").mkdir()
    (chart / "charts" / f"{ROUTER_CHART}-{semver}.tgz").write_bytes(archive)
    (chart / "Chart.yaml").write_text(json.dumps({
        "apiVersion": "v2", "name": "crucible-llm-d-pd", "version": "0.1.0", "appVersion": version,
        "dependencies": [{"name": ROUTER_CHART, "version": semver, "repository": "oci://ghcr.io/llm-d/charts"}],
    }))
    (chart / "workers.json").write_text(json.dumps([account, workers]))
    (chart / "templates" / "workers.yaml").write_text(
        '{{- range (.Files.Get "workers.json" | fromJsonArray) }}\n---\n{{ toJson . }}\n{{- end }}\n'
    )
    overrides = {
        "modelServers": {"matchLabels": {WORKER_LABEL: release}, "type": "vllm",
                         "targetPorts": [{"number": worker_ports["prefill"]}]},
        "inferencePool": {"create": True, "failureMode": "FailClose"},
        "monitoring": {"prometheus": {"enabled": False, "auth": {"enabled": False}}},
        "epp": {"image": {"tag": router_version},
                "resources": {"requests": {"cpu": "1", "memory": "1Gi"}, "limits": {"memory": "2Gi"}}},
        "proxy": {"mode": "sidecar", "failOpen": False,
                  "presets": {"envoy": {"configMap": {"name": f"{release}-envoy"}}},
                  "resources": {"requests": {"cpu": "250m", "memory": "256Mi"}, "limits": {"memory": "1Gi"}}},
    }
    values = []
    for name, layer in (("router-base", documents["router_base"]), ("router-pd", documents["router_pd"]),
                        ("pack-overrides", {"router": overrides})):
        path = directory / f"{name}.json"
        path.write_text(json.dumps({ROUTER_CHART: layer}))
        values.extend(["--values", str(path)])
    provenance = {"tag": version, "guideFiles": hashes, "routerChartVersion": router_version,
                  "routerChartDigest": digest, "routingSidecarImage": sidecar}
    return chart, values, worker_ports, provenance


def target_context(namespace):
    if not KUBECONFIG.is_file():
        raise RuntimeError("Bind the target-kubeconfig secret to the Crucible draft")
    try:
        config = json.loads(KUBECONFIG.read_text())
        name = config["current-context"]
        context, = [entry["context"] for entry in config["contexts"] if entry["name"] == name]
        cluster, = [entry["cluster"] for entry in config["clusters"] if entry["name"] == context["cluster"]]
        user, = [entry["user"] for entry in config["users"] if entry["name"] == context["user"]]
        server = urlsplit(cluster["server"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("Use a self-contained JSON kubeconfig from the smoke exporter") from None
    if context.get("namespace") != namespace:
        raise ValueError("The mounted kubeconfig namespace must match target_namespace")
    if (server.scheme != "https" or not server.hostname or server.username is not None or server.query
            or server.fragment or set(cluster) - {"server", "certificate-authority-data"}):
        raise ValueError("Use a direct HTTPS kubeconfig with certificate verification and any CA data embedded")
    if not (set(user) == {"token"} and user["token"] or
            set(user) == {"client-certificate-data", "client-key-data"} and all(user.values())):
        raise ValueError("The mounted target kubeconfig needs an embedded bearer token or client certificate and key")
    return name, server.hostname


def check_target_apis(kube):
    available = []
    missing = []
    for resource, version, kind, dependency in REQUIRED_TARGET_APIS:
        name, group = resource.split(".", 1)
        group_version = f"{group}/{version}"
        api = f"{group_version} {kind}"
        result = run(kube + ["get", "--raw", f"/apis/{group_version}"])
        if result.returncode:
            detail = result.stderr.strip() or result.stdout.strip()
            if "unauthorized" in detail.lower():
                raise RuntimeError("The target API rejected the mounted kubeconfig. Refresh the bound target credential and retry")
            if "notfound" not in detail.lower():
                raise RuntimeError(f"Could not discover the required target API {api}. {detail}")
        else:
            discovery = json.loads(result.stdout)
            if discovery.get("groupVersion") == group_version and any(
                item["name"] == name and item.get("kind") == kind and item.get("namespaced") is True
                for item in discovery.get("resources", [])
            ):
                available.append(api)
                continue
        missing.append(f"{api} (requires {dependency})")
    if missing:
        raise RuntimeError("Missing required namespaced APIs on the target cluster. " + ". ".join(missing) + ".")
    progress(f"Target API check passed for {', '.join(available)}")
    return available


def preflight(kube, helm, install_args, release, *, benchmark=False):
    existing = output(kube + ["get", "secrets", "-l", f"owner=helm,name={release}", "-o", "name"])
    if existing.strip():
        raise RuntimeError(f"Helm release {release} already exists in the target namespace")
    permissions = {**PERMISSIONS, "pods/exec": "get create"} if benchmark else PERMISSIONS
    for resource, verbs in permissions.items():
        for verb in verbs.split():
            kind, _, subresource = resource.partition("/")
            args = ["auth", "can-i", verb, kind, "--quiet"]
            if subresource:
                args += ["--subresource", subresource]
            if run(kube + args).returncode:
                raise RuntimeError(f"Target identity needs permission to {verb} {resource} in the target namespace")

    output(helm + install_args + ["--dry-run=server", "--hide-secret"], timeout=60)


def readiness_resource(kube, args):
    try:
        return json.loads(output(kube + ["get", *args, "-o", "json"]))
    except subprocess.TimeoutExpired:
        return None
    except RuntimeError as error:
        transient = (
            "i/o timeout", "context deadline exceeded", "tls handshake timeout", "connection reset",
            "connection refused", "unexpected eof", "serviceunavailable", "service unavailable",
            "too many requests", "server timeout", "gateway timeout",
        )
        if any(reason in str(error).lower() for reason in transient):
            return None
        raise


def workers_ready(kube, selector, requested, timeout, *, router=None):
    deadline = time.monotonic() + timeout
    report_at = time.monotonic()
    summary = "waiting for target status"
    while time.monotonic() < deadline:
        pod_list = readiness_resource(kube, ["pods", "-l", selector])
        router_deployment = readiness_resource(kube, ["deployment", router]) if router else None
        router_ready = not router
        details = []
        if router_deployment:
            status = router_deployment.get("status", {})
            desired = router_deployment["spec"].get("replicas", 1)
            available = status.get("availableReplicas", 0)
            router_ready = (desired > 0 and available >= desired
                            and status.get("observedGeneration", 0) >= router_deployment["metadata"]["generation"])
            details.append(f"router {available}/{desired} available")
        roles = {}
        if pod_list:
            pods = [pod for pod in pod_list["items"] if not pod["metadata"].get("deletionTimestamp")]
            for role, settings in requested.items():
                candidates = [pod for pod in pods if pod["metadata"].get("labels", {}).get(ROLE_LABEL) == role]
                ready = [pod for pod in candidates if pod["status"].get("podIP") and any(
                    condition["type"] == "Ready" and condition["status"] == "True"
                    for condition in pod["status"].get("conditions", [])
                )]
                count = settings["replicas"]
                gated = sum(bool(pod["spec"].get("schedulingGates")) for pod in candidates)
                details.append(f"{role} {len(ready)}/{count} ready ({len(candidates)} created, {gated} gated)")
                if len(ready) == len(candidates) == count:
                    roles[role] = ready
        if len(roles) == len(requested) and router_ready:
            return roles
        if pod_list is None or (router and router_deployment is None):
            details.append("target API temporarily unavailable")
        summary = ", ".join(details)
        now = time.monotonic()
        if router and now >= report_at:
            progress(f"Waiting for deployment readiness ({summary})")
            report_at = now + 60
        time.sleep(max(0, min(5, deadline - now)))
    raise RuntimeError(f"Deployment readiness wait expired after {timeout // 60}m {timeout % 60}s ({summary})")


def pod_address(pod, port):
    address = ipaddress.ip_address(pod["status"]["podIP"])
    return f"[{address}]:{port}" if address.version == 6 else f"{address}:{port}"


def worker_identity(pod):
    status = pod["status"]
    containers = status.get("containerStatuses", []) + status.get("initContainerStatuses", [])
    return pod["metadata"]["uid"], {item["name"]: item["restartCount"] for item in containers}


def worker_identities(workers):
    return {pod["metadata"]["name"]: worker_identity(pod) for pods in workers.values() for pod in pods}


def create_worker_credentials(kube, release, attempt, config):
    token, auths = credentials()
    secrets = []
    if config["hfSecret"]:
        if not token:
            raise RuntimeError("The hf-token binding changed after the config check")
        secrets.append((config["hfSecret"], "Opaque", {"HF_TOKEN": token}))
    if config["managedPullSecret"]:
        entries = registry_entries(auths, config["engineImage"])
        if not entries:
            raise RuntimeError("The registry-auth binding changed after the config check")
        data = {".dockerconfigjson": json.dumps({"auths": entries})}
        secrets.append((config["pullSecret"], "kubernetes.io/dockerconfigjson", data))
    if not secrets:
        return
    owner = json.loads(output(kube + ["get", SET_RESOURCE, f"{release}-workers", "-o", "json"]))
    for name, kind, data in secrets:
        body = {
            "apiVersion": "v1", "kind": "Secret", "type": kind, "stringData": data,
            "metadata": {"name": name, "labels": {ATTEMPT_LABEL: attempt}, "ownerReferences": [{
                "apiVersion": owner["apiVersion"], "kind": owner["kind"],
                "name": owner["metadata"]["name"], "uid": owner["metadata"]["uid"],
            }]},
        }
        # Admission errors may include the request body. Keep secret bytes out of task logs.
        if run(kube + ["create", "-f", "-", "-o", "name"], data=json.dumps(body)).returncode:
            raise RuntimeError(f"Could not create worker credential Secret {name}")


def observed_rma_lane(kube, mode, decode_workers):
    expected = r"tcp" if mode == "tcp" else r"(?:rc|dc)(?:_mlx5|_verbs)?"
    pattern = re.compile(rf"\b{expected}/[^,\s)]+")
    for name in decode_workers:
        logs = output(kube + ["logs", name, "-c", "modelserver", "--tail=500"])
        # The NIXL control socket can use TCP independently of the KV payload.
        for line in reversed(logs.splitlines()):
            if "UCX" in line and ("ep_cfg[" in line or " cfg#" in line):
                for lanes in re.findall(r"\brma(?:_bw|_am)?\(([^)]*)\)", line):
                    if match := pattern.search(lanes):
                        return {"decoder": name, "ucx_lane": match.group()}
    return None


def probe_job(name, selector_labels, image, variables):
    container = {
        "name": "probe",
        "image": image,
        "command": ["python3", "-u", "-c", (PACK / "probe.py").read_text()],
        "env": [{"name": key, "value": value} for key, value in variables.items()],
        "resources": {"requests": {"cpu": "50m", "memory": "64Mi"}, "limits": {"memory": "128Mi"}},
        "securityContext": {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}},
    }
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {"name": name, "labels": selector_labels},
        "spec": {
            "backoffLimit": 0,
            "activeDeadlineSeconds": 180,
            "ttlSecondsAfterFinished": 300,
            "template": {
                "metadata": {"labels": selector_labels},
                "spec": {
                    "restartPolicy": "Never",
                    "automountServiceAccountToken": False,
                    "securityContext": {
                        "runAsNonRoot": True, "runAsUser": 1000, "seccompProfile": {"type": "RuntimeDefault"},
                    },
                    "containers": [container],
                },
            },
        },
    }


def wait_for_probe(kube, job):
    deadline = time.monotonic() + 200
    while time.monotonic() < deadline:
        status = json.loads(output(kube + ["get", "job", job, "-o", "json"])).get("status", {})
        conditions = {item["type"] for item in status.get("conditions", []) if item["status"] == "True"}
        if conditions & {"Complete", "Failed"}:
            return "Complete" in conditions
        time.sleep(3)
    raise RuntimeError(f"Timed out waiting for verification Job {job}")


def diagnostics(kube, release, selector):
    commands = [
        ["describe", SET_RESOURCE, f"{release}-workers"],
        ["describe", "pods", "-l", selector],
        ["logs", f"deployment/{release}-epp", "--all-containers=true", "--tail=40"],
        ["logs", "-l", f"{selector},{ROLE_LABEL}", "--all-containers=true", "--tail=25", "--prefix"],
    ]
    with Path("diagnostics.log").open("a") as artifact:
        for args in commands:
            try:
                result = run(kube + args, timeout=15)
                artifact.write(result.stdout + result.stderr)
            except (OSError, subprocess.TimeoutExpired) as error:
                artifact.write(f"Could not collect {' '.join(args[:2])}: {error}\n")


def rollback(kube, helm, release, marker, selector):
    owned = output(kube + ["get", "secrets", "-l", f"owner=helm,name={release},{marker}", "-o", "name"])
    if owned.strip():
        output(helm + ["uninstall", release, "--wait", "--cascade", "foreground", "--timeout", "120s"], timeout=135)
    leftover = output(kube + ["get", "pods", "-l", f"{selector},{ROLE_LABEL}", "-o", "name"])
    if leftover.strip():
        raise RuntimeError(f"Workers are still present for {release}")
    if owned.strip():
        progress(f"Removed Helm release {release}")
    return bool(owned.strip())


def cleanup(namespace, config_file):
    report = Path("cleanup.json")
    result = {"namespace": namespace, "status": "not_started"}
    if config_file.is_file():
        config = json.loads(config_file.read_text())
        release, attempt = config["release"], config["attempt"]
        if not re.fullmatch(r"[0-9a-f]{12}", attempt) or release != BENCH_RELEASE_PREFIX + attempt:
            raise ValueError("Invalid Helm release ownership record")
        result.update(release=release, status="unconfirmed")
        report.write_text(json.dumps(result, indent=2) + "\n")
        context, _ = target_context(namespace)
        with tempfile.TemporaryDirectory(prefix="crucible-llm-d-cleanup-") as temporary:
            directory = Path(temporary)
            helm_binary, kubectl_binary = runner_tools(directory)
            kube = kube_command(kubectl_binary, directory, context, namespace)
            helm = [helm_binary, "--kube-context", context, "--kubeconfig", str(KUBECONFIG), "--namespace", namespace]
            removed = rollback(kube, helm, release, f"{ATTEMPT_LABEL}={attempt}", f"{WORKER_LABEL}={release}")
        result["status"] = "removed" if removed else "already_absent"
    report.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result), flush=True)


def deploy(directory, version, namespace, release, config, ready_timeout):
    context, host = target_context(namespace)
    config["targetCluster"] = config.get("targetCluster") or host
    # Reused deployment-config artifacts may predate the input rename.
    config.setdefault("separateNodes", config.get("separateHosts", True))
    helm_binary, kubectl_binary = runner_tools(directory)
    target_flags = ["--kubeconfig", str(KUBECONFIG), "--namespace", namespace]
    kube = kube_command(kubectl_binary, directory, context, namespace)
    helm = [helm_binary, "--kube-context", context, *target_flags]
    progress(f"Fetching llm-d {version} deployment files and router chart")
    chart, values, worker_ports, provenance = prepare_chart(directory, helm_binary, version, release, config)
    selector = f"{WORKER_LABEL}={release}"
    attempt = config.get("attempt") or uuid4().hex[:12]
    marker = f"{ATTEMPT_LABEL}={attempt}"
    install = ["install", release, str(chart), *values, "--skip-crds", "--labels", marker]
    progress(f"Checking {host} namespace {namespace} for Helm release {release}")
    preflight(kube, helm, install, release, benchmark="attempt" in config)
    if config["pullSecret"] and not config["managedPullSecret"]:
        kind = output(kube + ["get", "secret", config["pullSecret"], "-o", "jsonpath={.type}"])
        if kind not in ("kubernetes.io/dockerconfigjson", "kubernetes.io/dockercfg"):
            raise ValueError("The saved deployment config refers to an invalid registry Secret in the target namespace")

    job = None
    probe_log = Path("probe.log")
    try:
        progress(f"Installing Helm release {release}")
        output(helm + install + ["--timeout", "5m"], timeout=315)
        create_worker_credentials(kube, release, attempt, config)
        model = config["servedModelName"]
        service = f"{release}-epp"
        workers = workers_ready(kube, selector, config["roles"], ready_timeout, router=service)
        if config["separateNodes"] and (
            {pod["spec"]["nodeName"] for pod in workers["prefill"]}
            & {pod["spec"]["nodeName"] for pod in workers["decode"]}
        ):
            raise RuntimeError("Prefill and decode workers scheduled on the same node")
        job = f"{release}-probe-{attempt}"
        body = probe_job(job, {ATTEMPT_LABEL: attempt}, PROBE_IMAGE, {
            "MODEL": model,
            "ROUTER_ADDRESS": f"{service}:80",
            "PREFILL_WORKERS": json.dumps({pod["metadata"]["name"]: pod_address(pod, worker_ports["prefill"])
                                           for pod in workers["prefill"]}),
            "DECODE_WORKERS": json.dumps({pod["metadata"]["name"]: pod_address(pod, worker_ports["decode"])
                                          for pod in workers["decode"]}),
        })
        progress(f"Verifying prefill, decode, and remote KV transfer with Job {job}")
        output(kube + ["create", "-f", "-"], data=json.dumps(body))
        succeeded = wait_for_probe(kube, job)
        probe_log.write_text(output(kube + ["logs", f"job/{job}", "--tail=80"]))
        if not succeeded:
            raise RuntimeError(f"P/D verification Job {job} failed. {probe_log.read_text().strip()}")
        current = workers_ready(kube, selector, config["roles"], 10)
        if worker_identities(workers) != worker_identities(current):
            raise RuntimeError("A model worker restarted during P/D verification")
        verification = json.loads(probe_log.read_text().splitlines()[-1])
        # UCX_TLS permits only the requested network plus device-memory copy transports.
        # Remote KV tokens on a live decoder establish that the configured path works.
        evidence = {"ucx_tls": config["workerEnv"]["UCX_TLS"], **verification}
        try:
            lane = observed_rma_lane(kube, config["transport"], verification["decode_workers_with_remote_kv"])
            if lane:
                evidence["observed_rma_lane"] = lane
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as error:
            progress(f"Optional UCX lane logs could not be read: {error}")
        Path("deployment.json").write_text(json.dumps({
            **config, "llmDSource": provenance, "transportEvidence": evidence,
            "workers": {role: [{
                "pod": pod["metadata"]["name"], "node": pod["spec"]["nodeName"],
                "imageID": next(item["imageID"] for item in pod["status"]["containerStatuses"] if item["name"] == "modelserver"),
            } for pod in pods] for role, pods in workers.items()},
        }, indent=2) + "\n")
        output(kube + ["delete", "job", job, "--ignore-not-found", "--cascade=foreground", "--timeout=45s"], timeout=55)
    except (Exception, KeyboardInterrupt):
        if job and probe_log.stat().st_size == 0:
            try:
                result = run(kube + ["logs", f"job/{job}", "--tail=80"])
                probe_log.write_text(result.stdout + result.stderr)
            except (OSError, subprocess.TimeoutExpired):
                pass
        if job:
            try:
                output(kube + ["delete", "job", job, "--ignore-not-found", "--wait=false"])
            except (RuntimeError, OSError, subprocess.TimeoutExpired) as error:
                progress(f"Probe cleanup could not be confirmed for {job}: {error}")
        diagnostics(kube, release, selector)
        try:
            rollback(kube, helm, release, marker, selector)
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as error:
            progress(f"Rollback could not be confirmed for {release} in {namespace}: {error}")
        raise

    return {"release": release, "namespace": namespace, "model": model, "service": f"http://{service}.{namespace}.svc:80"}


def main():
    params = json.loads(Path(os.environ["CRUCIBLE_INPUTS_FILE"]).read_text())["params"]
    namespace = params["target_namespace"]
    if not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", namespace):
        raise ValueError("Invalid target_namespace")
    config_file = Path("inputs/check_deployment_config/deployment-config.json")
    if sys.argv[1:] == ["--cleanup"]:
        cleanup(namespace, config_file)
        return
    version = release_version(params)
    config = json.loads(config_file.read_text())
    release = config.get("release") or params["release_name"]
    if not re.fullmatch(r"[a-z]([a-z0-9-]{0,38}[a-z0-9])?", release):
        raise ValueError("Invalid release_name")
    ready_minutes = params.get("ready_timeout_minutes", 30)
    if type(ready_minutes) is not int or not 1 <= ready_minutes <= 300:
        raise ValueError("ready_timeout_minutes must be an integer from 1 to 300")
    Path("probe.log").write_text("")
    Path("diagnostics.log").write_text("")
    with tempfile.TemporaryDirectory(prefix="crucible-llm-d-") as temporary:
        result = deploy(Path(temporary), version, namespace, release, config, ready_minutes * 60)
    result["llm_d_version"] = version
    print(json.dumps(result), flush=True)


if __name__ == "__main__":
    def terminate(_signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, terminate)
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("Deployment interrupted")
    except (IndexError, KeyError, OSError, RuntimeError, TypeError, ValueError, subprocess.TimeoutExpired) as error:
        sys.exit(str(error))
