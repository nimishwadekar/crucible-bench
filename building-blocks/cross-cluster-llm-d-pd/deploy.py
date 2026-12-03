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
from urllib.request import Request, urlopen
from uuid import uuid4


PACK = Path(__file__).resolve().parent
KUBECONFIG = Path("/var/run/crucible-target/kubeconfig")
ROUTER_REPOSITORY = "llm-d/charts/llm-d-router-standalone"
WORKER_LABEL = "app.kubernetes.io/instance"
ROLE_LABEL = "llm-d.ai/role"
ATTEMPT_LABEL = "crucible-attempt"
SET_RESOURCE = "disaggregatedsets.disaggregatedset.x-k8s.io"
POOL_RESOURCE = "inferencepools.inference.networking.k8s.io"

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
    "deployments.apps": "get create delete",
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


def fetch(url, *, accept=None, token=None):
    request = Request(url, headers={"Accept": accept} if accept else {})
    if token:
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    with urlopen(request, timeout=30) as response:
        return response.read()


def verify_content(content, checksum, name):
    if hashlib.sha256(content).hexdigest() != checksum:
        raise RuntimeError(f"SHA-256 mismatch for {name}")


def runner_tools(directory):
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(platform.machine())
    if platform.system() != "Linux" or arch is None:
        raise RuntimeError("Deploy from a Linux amd64 or arm64 Crucible loop pod")
    helm_archive = f"helm-v3.20.1-linux-{arch}.tar.gz"
    archive = fetch(f"https://get.helm.sh/{helm_archive}")
    verify_content(archive, HELM_SHA256[arch], helm_archive)
    archive_path = directory / helm_archive
    archive_path.write_bytes(archive)
    helm = directory / "helm"
    with tarfile.open(archive_path) as tar, helm.open("wb") as binary:
        shutil.copyfileobj(tar.extractfile(f"linux-{arch}/helm"), binary)
    kubectl = directory / "kubectl"
    binary = fetch(f"https://dl.k8s.io/release/v1.34.1/bin/linux/{arch}/kubectl")
    verify_content(binary, KUBECTL_SHA256[arch], "kubectl")
    kubectl.write_bytes(binary)
    for path in (helm, kubectl):
        path.chmod(0o700)
    return str(helm), str(kubectl)


def prepare_chart(source, directory, recipe):
    chart = directory / "chart"
    shutil.copytree(source, chart)
    version = recipe["router_chart_version"]
    checksum = recipe["router_chart_sha256"]
    scope = urlencode({"service": "ghcr.io", "scope": f"repository:{ROUTER_REPOSITORY}:pull"}, safe=":/")
    try:
        token = json.loads(fetch(f"https://ghcr.io/token?{scope}"))["token"]
        registry = f"https://ghcr.io/v2/{ROUTER_REPOSITORY}"
        manifest = json.loads(fetch(
            f"{registry}/manifests/{version}", token=token,
            accept="application/vnd.oci.image.manifest.v1+json",
        ))
        digest = f"sha256:{checksum}"
        if not any(layer["digest"] == digest and
                   layer["mediaType"] == "application/vnd.cncf.helm.chart.content.v1.tar+gzip"
                   for layer in manifest["layers"]):
            raise RuntimeError(f"Upstream router chart {version} does not match the pinned chart digest")
        archive = fetch(f"{registry}/blobs/{digest}", token=token)
    except OSError as error:
        raise RuntimeError(f"Cannot pull upstream router chart {version} from GHCR: {error}") from None
    verify_content(archive, checksum, "router chart")
    (chart / "charts").mkdir()
    (chart / "charts" / f"llm-d-router-standalone-{version}.tgz").write_bytes(archive)
    return chart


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


def preflight(kube, helm, install_args, release):
    for api, resource in (
        ("disaggregatedset.x-k8s.io", "disaggregatedsets"),
        ("inference.networking.k8s.io", "inferencepools"),
    ):
        result = run(kube + ["get", "--raw", f"/apis/{api}/v1"])
        if result.returncode and "Unauthorized" in result.stderr:
            raise RuntimeError("The target API rejected the mounted kubeconfig. Refresh the bound target credential and retry")
        if result.returncode or not any(item["name"] == resource and item["namespaced"]
                                       for item in json.loads(result.stdout)["resources"]):
            raise RuntimeError(f"Target API must expose namespaced {resource}.{api}/v1. {result.stderr.strip()}")

    existing = output(kube + ["get", "secrets", "-l", f"owner=helm,name={release}", "-o", "name"])
    if existing.strip():
        raise RuntimeError(f"Helm release {release} already exists in the target namespace")
    for resource, verbs in PERMISSIONS.items():
        for verb in verbs.split():
            kind, _, subresource = resource.partition("/")
            args = ["auth", "can-i", verb, kind, "--quiet"]
            if subresource:
                args += ["--subresource", subresource]
            if run(kube + args).returncode:
                raise RuntimeError(f"Target identity needs permission to {verb} {resource} in the target namespace")

    output(helm + install_args + ["--dry-run=server", "--hide-secret"], timeout=60)


def workers_ready(kube, selector, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        pods = json.loads(output(kube + ["get", "pods", "-l", selector, "-o", "json"]))["items"]
        roles = {}
        for role in ("prefill", "decode"):
            candidates = [pod for pod in pods if pod["metadata"]["labels"].get(ROLE_LABEL) == role
                          and not pod["metadata"].get("deletionTimestamp")]
            if len(candidates) == 1:
                pod = candidates[0]
                if pod["status"].get("podIP") and any(
                    condition["type"] == "Ready" and condition["status"] == "True"
                    for condition in pod["status"].get("conditions", [])
                ):
                    roles[role] = pod
        if len(roles) == 2:
            return roles
        time.sleep(5)
    raise RuntimeError("Timed out waiting for one Ready prefill pod and one Ready decode pod")


def pod_address(pod, port):
    address = ipaddress.ip_address(pod["status"]["podIP"])
    return f"[{address}]:{port}" if address.version == 6 else f"{address}:{port}"


def worker_identity(pod):
    status = pod["status"]
    containers = status.get("containerStatuses", []) + status.get("initContainerStatuses", [])
    return pod["metadata"]["uid"], {item["name"]: item["restartCount"] for item in containers}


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
            raise RuntimeError(f"Workers are still present after uninstalling {release}")
        progress(f"Removed failed Helm release {release}")


def deploy(directory, source, recipe, namespace, release):
    context, host = target_context(namespace)
    helm_binary, kubectl_binary = runner_tools(directory)
    target_flags = ["--kubeconfig", str(KUBECONFIG), "--namespace", namespace]
    kube = [kubectl_binary, "--context", context, "--cache-dir", str(directory / "kube-cache"),
            "--request-timeout=12s", *target_flags]
    helm = [helm_binary, "--kube-context", context, *target_flags]
    chart = prepare_chart(source, directory, recipe)
    selector = f"{WORKER_LABEL}={release}"
    attempt = uuid4().hex[:12]
    marker = f"{ATTEMPT_LABEL}={attempt}"
    overrides = directory / "router-overrides.json"
    router = {
        "modelServers": {"matchLabels": {WORKER_LABEL: release}},
        "proxy": {"presets": {"envoy": {"configMap": {"name": f"{release}-envoy"}}}},
    }
    overrides.write_text(json.dumps({"llm-d-router-standalone": {"router": router}}))
    install = ["install", release, str(chart), "--values", str(overrides), "--skip-crds", "--labels", marker]
    progress(f"Checking {host} namespace {namespace} for Helm release {release}")
    preflight(kube, helm, install, release)

    job = None
    probe_log = Path("probe.log")
    try:
        progress(f"Installing Helm release {release}")
        output(helm + install + ["--wait", "--timeout", "5m"], timeout=315)
        values = json.loads(output(helm + ["get", "values", release, "--all", "-o", "json"]))
        model = values["model"]
        service = f"{release}-epp"
        progress("Waiting for both model workers to load")
        workers = workers_ready(kube, selector, 18 * 60)
        job = f"{release}-probe-{attempt}"
        body = probe_job(job, {WORKER_LABEL: release, ATTEMPT_LABEL: attempt}, recipe["probe_image"], {
            "MODEL": model,
            "ROUTER_ADDRESS": f"{service}:80",
            "PREFILL_ADDRESS": pod_address(workers["prefill"], 8000),
            "DECODE_ADDRESS": pod_address(workers["decode"], 8200),
        })
        progress(f"Verifying prefill, decode, and remote KV transfer with Job {job}")
        output(kube + ["create", "-f", "-"], data=json.dumps(body))
        succeeded = wait_for_probe(kube, job)
        probe_log.write_text(output(kube + ["logs", f"job/{job}", "--tail=80"]))
        if not succeeded:
            raise RuntimeError(f"P/D verification Job {job} failed. {probe_log.read_text().strip()}")
        current = workers_ready(kube, selector, 10)
        if any(worker_identity(workers[role]) != worker_identity(current[role]) for role in workers):
            raise RuntimeError("A model worker restarted during P/D verification")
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
    version = params.get("llm_d_version", "v1.0.0")
    source = PACK / "releases" / version
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", version) or not (source / "recipe.json").is_file():
        raise ValueError("Unsupported llm_d_version. Use a version listed in the playbook launch form")
    namespace = params["target_namespace"]
    release = params["release_name"]
    if not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", namespace):
        raise ValueError("Invalid target_namespace")
    if not re.fullmatch(r"[a-z]([a-z0-9-]{0,38}[a-z0-9])?", release):
        raise ValueError("Invalid release_name")
    recipe = json.loads((source / "recipe.json").read_text())
    Path("probe.log").write_text("")
    Path("diagnostics.log").write_text("")
    with tempfile.TemporaryDirectory(prefix="crucible-llm-d-") as temporary:
        result = deploy(Path(temporary), source, recipe, namespace, release)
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
    except (KeyError, OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
        sys.exit(str(error))
