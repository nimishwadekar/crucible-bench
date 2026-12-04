"""Submit one GuideLLM Job to the namespace in the mounted target kubeconfig."""

from contextlib import contextmanager
import json
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit
from urllib.request import urlopen

from waldorf_worker import digest


KUBECONFIG = Path("/var/run/crucible-target/kubeconfig")
WORKER = Path(__file__).with_name("waldorf_worker.py")
READY = "/tmp/guidellm-reports.json"
RECEIVED = "/tmp/guidellm-reports-received"
KUBECTL_SHA256 = {
    "amd64": "7721f265e18709862655affba5343e85e1980639395d5754473dafaadcaa69e3",
    "arm64": "420e6110e3ba7ee5a3927b5af868d18df17aae36b720529ffa4e9e945aa95450",
}


def kubectl_binary(directory):
    installed = shutil.which("kubectl") or shutil.which("oc")
    if installed:
        return installed
    # Use the same pinned Linux client as cross-cluster-llm-d-pd.
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(platform.machine())
    if platform.system() != "Linux" or arch is None:
        raise RuntimeError("Install kubectl or oc in the Crucible runner")
    binary = directory / "kubectl"
    with urlopen(f"https://dl.k8s.io/release/v1.34.1/bin/linux/{arch}/kubectl", timeout=30) as src:
        with binary.open("wb") as dst:
            shutil.copyfileobj(src, dst)
    if digest(binary) != KUBECTL_SHA256[arch]:
        raise RuntimeError("SHA-256 mismatch for kubectl")
    binary.chmod(0o700)
    return str(binary)


def target_context(namespace):
    if not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", namespace):
        raise ValueError("Invalid target_namespace")
    if not KUBECONFIG.is_file():
        raise RuntimeError(f"Bind target-kubeconfig at {KUBECONFIG} to run in {namespace}")
    config = json.loads(KUBECONFIG.read_text())
    try:
        name = config["current-context"]
        context, = [e["context"] for e in config["contexts"] if e["name"] == name]
        cluster, = [e["cluster"] for e in config["clusters"] if e["name"] == context["cluster"]]
        user, = [e["user"] for e in config["users"] if e["name"] == context["user"]]
    except (KeyError, TypeError, ValueError):
        raise ValueError("Use the self-contained JSON kubeconfig exported for Waldorf") from None
    if context.get("namespace") != namespace:
        raise ValueError("The mounted kubeconfig namespace must match target_namespace")
    server = urlsplit(cluster.get("server", ""))
    if (server.scheme != "https" or not server.hostname or server.username is not None or server.query
            or server.fragment or set(cluster) - {"server", "certificate-authority-data"}):
        raise ValueError("Use a direct HTTPS kubeconfig with any CA data embedded")
    if set(user) not in ({"token"}, {"client-certificate-data", "client-key-data"}) or not all(user.values()):
        raise ValueError("The target kubeconfig needs an embedded token or client certificate and key")
    return name


def command(kube, *args, data=None, stdout=subprocess.PIPE, timeout=45):
    try:
        result = subprocess.run([*kube, *args], input=data, stdout=stdout, stderr=subprocess.PIPE, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"kubectl {args[0]} timed out after {timeout}s") from None
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace").strip() or f"kubectl {args[0]} failed")
    return result.stdout


def prepare_job(job, paths, pull_secret):
    pod = job["spec"]["template"]["spec"]
    if pull_secret:
        pod["imagePullSecrets"] = [{"name": pull_secret}]
    pod["automountServiceAccountToken"] = False
    pod["securityContext"] = {"runAsNonRoot": True, "runAsUser": 1001, "seccompProfile": {"type": "RuntimeDefault"}}
    pod["volumes"] = [{"name": "reports", "emptyDir": {}}]
    container = pod["containers"][0]
    container["securityContext"] = {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}}
    container["volumeMounts"] = [{"name": "reports", "mountPath": "/results"}]
    container["workingDir"] = "/tmp"
    container["env"] = [{"name": "HOME", "value": "/tmp"}, {"name": "HF_HOME", "value": "/tmp/huggingface"},
                        *container.get("env", [])]
    container["args"] = [READY, RECEIVED, json.dumps(paths), *container["command"], *container["args"]]
    container["command"] = [container["command"][0], "-c", WORKER.read_text()]
    container["readinessProbe"] = {"exec": {"command": ["test", "-s", READY]}, "periodSeconds": 5}
    job["spec"]["ttlSecondsAfterFinished"] = 300


def wait_for_reports(kube, name, uid, timeout):
    selector = f"batch.kubernetes.io/controller-uid={uid}"
    deadline = time.monotonic() + timeout
    last_state = "waiting for a pod"
    while time.monotonic() < deadline:
        job = json.loads(command(kube, "get", "job", name, "-o", "json"))
        if job["metadata"]["uid"] != uid:
            raise RuntimeError(f"Job {name} was replaced during the benchmark")
        for condition in job.get("status", {}).get("conditions", []):
            if condition["status"] == "True" and condition["type"] in ("FailureTarget", "Failed", "Complete"):
                raise RuntimeError(f"Job {name} ended before report collection: {condition.get('message') or condition['type']}")
        for pod in json.loads(command(kube, "get", "pods", "-l", selector, "-o", "json"))["items"]:
            for container in pod.get("status", {}).get("containerStatuses", []):
                if container["name"] != "guidellm":
                    continue
                state = container.get("state", {})
                if "terminated" in state:
                    raise RuntimeError(f"GuideLLM container terminated before collection: {state['terminated']}")
                if "running" in state and container.get("ready"):
                    return pod["metadata"]["name"]
                waiting = state.get("waiting", {})
                state_description = waiting.get("message") or waiting.get("reason") or "benchmark running"
                if state_description != last_state:
                    print(f"{name}: {state_description}", file=sys.stderr, flush=True)
                    last_state = state_description
        time.sleep(3)
    raise RuntimeError(f"Timed out waiting for reports from {name}: {last_state}")


def collect(kube, pod, paths, sources):
    execute = ["exec", pod, "-c", "guidellm", "--"]
    checksums = json.loads(command(kube, *execute, "cat", READY))
    for kind, source in sources.items():
        source.parent.mkdir(parents=True, exist_ok=True)
        for attempt in range(2):
            try:
                with source.open("wb") as destination:
                    command(kube, *execute, "cat", paths[kind], stdout=destination, timeout=300)
                if not source.stat().st_size or digest(source) != checksums.get(kind):
                    raise RuntimeError(f"Incomplete {kind} report from {pod}")
                break
            except RuntimeError:
                if attempt:
                    raise


@contextmanager
def waldorf_reports(job, namespace, pull_secret, directory, sources):
    """Keep the Job alive until the caller has staged both verified reports."""
    context = target_context(namespace)
    paths = {kind: "/results/" + path.relative_to(directory).as_posix() for kind, path in sources.items()}
    prepare_job(job, paths, pull_secret)
    name = job["metadata"]["name"]
    job["metadata"]["labels"] = {"crucible-guidellm-run": name}
    with tempfile.TemporaryDirectory() as scratch:
        kube = [kubectl_binary(Path(scratch)), "--kubeconfig", str(KUBECONFIG), "--context", context,
                "--namespace", namespace, "--cache-dir", scratch]
        created = json.loads(command(kube, "create", "-f", "-", "-o", "json", data=json.dumps(job).encode()))
        uid = created["metadata"]["uid"]
        try:
            pod = wait_for_reports(kube, name, uid, job["spec"]["activeDeadlineSeconds"] + 30)
            collect(kube, pod, paths, sources)
            yield
            command(kube, "exec", pod, "-c", "guidellm", "--", "touch", RECEIVED)
            command(kube, "wait", "--for=condition=complete", f"job/{name}", "--timeout=90s", timeout=100)
        except Exception:
            try:
                tail = command(kube, "logs", "-l", f"batch.kubernetes.io/controller-uid={uid}", "-c", "guidellm",
                               "--tail=30", "--limit-bytes=4096")
                print(tail.decode(errors="replace"), file=sys.stderr)
            except RuntimeError as error:
                print(f"Could not retrieve logs for {name}: {error}", file=sys.stderr)
            raise
        finally:
            failing = sys.exc_info()[0] is not None
            try:
                command(kube, "delete", "jobs", "--field-selector", f"metadata.name={name}",
                        "-l", f"crucible-guidellm-run={name}", "--cascade=foreground", "--wait=true",
                        "--timeout=60s", timeout=70)
            except RuntimeError as error:
                if not failing:
                    raise
                print(f"Could not confirm cleanup of {name}: {error}", file=sys.stderr)
