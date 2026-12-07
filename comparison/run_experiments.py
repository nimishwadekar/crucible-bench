"""Deploy and benchmark one experiment at a time on the target cluster."""

from contextlib import chdir, contextmanager
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile

from deploy import (
    ROLE_LABEL, WORKER_LABEL, cleanup, deploy, diagnostics, install_kubectl, kube_command, output, release_version, target_context,
    workers_ready,
)
from preflight import experiment_config
from report_files import report_paths
from submit import run_point
from verify import report_counts


RESULTS = Path("experiment-results")
OPERATION_ERRORS = (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired)
WORKER_TERMINATIONS = (
    '{.metadata.name}{"|"}{range .status.containerStatuses[?(@.name=="modelserver")]}'
    '{.state.terminated.reason}{"|"}{.lastState.terminated.reason}{end}{"\\n"}'
)


class WorkerOutOfMemory(RuntimeError):
    pass


def write_json(path, data):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=2) + "\n")
    temporary.replace(path)


def load_json(path):
    return json.loads(path.read_text())


def attempt_cleanup(namespace):
    jobs_removed = True
    pending = sorted(Path("points").glob("*/benchmark-job.json"))
    if pending:
        try:
            with tempfile.TemporaryDirectory(prefix="crucible-guidellm-cleanup-") as temporary:
                scratch = Path(temporary)
                install_kubectl(scratch)
                for job in pending:
                    confirm_benchmark_cleanup(scratch, namespace, job)
        except OPERATION_ERRORS as error:
            jobs_removed = False
            print(f"Benchmark Job cleanup could not be confirmed: {error}", file=sys.stderr)
    try:
        cleanup(namespace, Path("deployment-config.json"))
        return jobs_removed
    except OPERATION_ERRORS as error:
        print(f"Helm cleanup could not be confirmed: {error}", file=sys.stderr)
        return False


def collect_point_diagnostics(scratch, deployment, number):
    release, namespace = deployment["release"], deployment["namespace"]
    with Path("diagnostics.log").open("a") as artifact:
        artifact.write(f"\n--- GuideLLM point {number} ---\n")
    try:
        context, _ = target_context(namespace)
        kube = kube_command(str(scratch / "kubectl"), scratch, context, namespace)
        diagnostics(kube, release, f"{WORKER_LABEL}={release}")
    except OPERATION_ERRORS as error:
        print(f"Could not collect diagnostics for point {number}: {error}", file=sys.stderr)


def wait_for_recovery(scratch, deployment, evidence, timeout):
    release, namespace = deployment["release"], deployment["namespace"]
    context, _ = target_context(namespace)
    kube = kube_command(str(scratch / "kubectl"), scratch, context, namespace)
    workers_ready(kube, f"{WORKER_LABEL}={release}", evidence["roles"], timeout, router=f"{release}-epp")


def confirm_benchmark_cleanup(scratch, namespace, job_record):
    if not job_record.is_file():
        return
    name = load_json(job_record)["job"]
    if not re.fullmatch(r"guidellm-[a-f0-9]{16}", name):
        raise ValueError("Invalid benchmark Job ownership record")
    context, _ = target_context(namespace)
    kube = kube_command(str(scratch / "kubectl"), scratch, context, namespace)
    output(kube + ["--request-timeout=70s", "delete", "jobs", "--field-selector", f"metadata.name={name}",
                   "-l", f"crucible-guidellm-run={name}", "--cascade=foreground", "--timeout=60s"], timeout=75)
    job_record.unlink()


@contextmanager
def watch_worker_terminations(scratch, deployment, enabled):
    events = Path("worker-terminations.txt")
    if not enabled:
        yield events
        return
    release, namespace = deployment["release"], deployment["namespace"]
    context, _ = target_context(namespace)
    kube = kube_command(str(scratch / "kubectl"), scratch, context, namespace)
    selector = f"{WORKER_LABEL}={release},{ROLE_LABEL}"
    with events.open("w") as stream, Path("worker-watch.log").open("w") as errors:
        process = subprocess.Popen(kube + ["get", "pods", "-l", selector, "--watch-only", "--request-timeout=0",
                                          "-o", f"jsonpath={WORKER_TERMINATIONS}"], stdout=stream, stderr=errors)
        try:
            yield events
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def run_workloads(params, workloads, deployment, evidence, scratch, *, redeploy_on_oom=False):
    retries = params.get("point_retries", 1)
    for number, workload in enumerate(workloads, 1):
        point = Path("points") / f"{number:04d}"
        duration = workload.get("seconds", params["seconds"])
        for attempt in range(1, retries + 2):
            point.mkdir(parents=True)
            reason = ""
            counts = {}
            with chdir(point):
                if attempt > 1:
                    write_json(Path("recovery.json"), {"attempt": attempt, "seconds": duration})
                with watch_worker_terminations(scratch, deployment, redeploy_on_oom) as events:
                    try:
                        run_point(params, number, deployment=deployment, evidence=evidence, duration_override=duration)
                        counts = report_counts(report_paths(Path("reports"), {}))
                    except OPERATION_ERRORS as error:
                        reason = str(error)
                        write_json(Path("error.json"), {"reason": reason})
                        confirm_benchmark_cleanup(scratch, deployment["namespace"], Path("benchmark-job.json"))
                    else:
                        if counts["successful"] == 0:
                            reason = "GuideLLM recorded zero successful requests"
                terminated = (line.split("|") for line in events.read_text().splitlines()) if events.is_file() else ()
                oom_pods = sorted({pod for pod, *reasons in terminated if "OOMKilled" in reasons})
            if reason or counts.get("errored") or oom_pods:
                collect_point_diagnostics(scratch, deployment, number)
            if oom_pods:
                reason = f"Model server was OOM-killed during point {number}: {', '.join(oom_pods)}"
                write_json(point / "error.json", {"reason": reason})
                raise WorkerOutOfMemory(reason)
            if not reason or attempt > retries:
                break
            print(f"Point {number} attempt {attempt}: {reason}. Waiting for the deployment before retrying.",
                  file=sys.stderr, flush=True)
            try:
                wait_for_recovery(scratch, deployment, evidence, params["ready_timeout_minutes"] * 60)
            except OPERATION_ERRORS as error:
                write_json(point / "recovery-wait.json", {"reason": str(error)})
                raise RuntimeError(f"Deployment did not recover after point {number}: {error}") from error
            point.rename(point.with_name(f"{point.name}-attempt-{attempt:04d}"))
            if counts and counts["successful"] == 0 and counts["incomplete"] and not counts["errored"]:
                duration = max(duration, params.get("recovery_seconds", 0))


def run_experiment(params, plan, case, builds, shared, directory, *, redeploy_on_oom=False):
    name = case["name"]
    record = {"name": name, "status": "setup_failed"}
    directory.mkdir()
    cleaned = True
    with chdir(directory):
        try:
            built = None
            if case["build"]:
                result = builds.get(case["build"], {})
                if result.get("status") != "pass":
                    record.update(status="build_failed", reason=result.get("note") or "Image verification failed")
                    return True
                built = result["output"]
            image = built["image"] if built else plan["base_image"]
            record.update(image=image, transfer_stack=built)
            config = experiment_config(shared, image, case["worker_env"])
            write_json(Path("deployment-config.json"), config)
            record.update(status="deploy_failed", release=config["release"],
                          memory_limit_gib=config.get("modelServer", {}).get("memory_limit_gib", 12))
            for filename in ("probe.log", "diagnostics.log"):
                Path(filename).touch()
            print(f"{name}: deploying {image} in {config['release']}", file=sys.stderr, flush=True)
            with tempfile.TemporaryDirectory(prefix="crucible-llm-d-") as temporary:
                scratch = Path(temporary)
                deployment = deploy(scratch, release_version(params), params["target_namespace"],
                                    config["release"], config, params["ready_timeout_minutes"] * 60)
                evidence = load_json(Path("deployment.json"))
                record["status"] = "benchmarking"
                run_workloads(params, plan["workloads"], deployment, evidence, scratch, redeploy_on_oom=redeploy_on_oom)
            record["status"] = "measured"
        except WorkerOutOfMemory as error:
            record.update(status="oom", reason=str(error))
            print(f"{name}: {error}", file=sys.stderr, flush=True)
        except OPERATION_ERRORS as error:
            print(f"{name}: {error}", file=sys.stderr)
            record["reason"] = str(error)
        finally:
            try:
                write_json(Path("experiment.json"), record)
            finally:
                if Path("deployment-config.json").is_file():
                    cleaned = attempt_cleanup(params["target_namespace"])
    return cleaned


def run_case(inputs):
    plan = load_json(Path("inputs/plan_configs/experiment-plan.json"))
    shared = load_json(Path("inputs/check_deployment_config/deployment-config.json"))
    cached = inputs.get("lookup_variant_cache", {}).get("output", {}).get("hits", {})
    builds = {**inputs["verify_variant"].get("per_instance", {}),
              **{key: {"status": "pass", "output": record} for key, record in cached.items()}}
    name = inputs["item"]
    case = next(case for case in plan["experiments"] if case["name"] == name)

    RESULTS.mkdir(exist_ok=True)
    blocked = RESULTS / "blocked.json"
    if blocked.is_file():
        raise RuntimeError("A prior experiment's cleanup could not be confirmed")
    if not cleanup_experiments(inputs["params"]["target_namespace"]):
        write_json(blocked, {"reason": "A prior experiment release is still present"})
        raise RuntimeError("A prior experiment release is still present")

    directory = RESULTS / name
    directory.mkdir(exist_ok=True)
    attempts = sorted(directory.glob("attempt-*"))
    next_attempt = int(attempts[-1].name.removeprefix("attempt-")) + 1 if attempts else 1
    params = inputs["params"]
    fallback_memory = params.get("recovery_memory_limit_gib", 0)
    for offset in range(1 + bool(fallback_memory)):
        attempt = directory / f"attempt-{next_attempt + offset:04d}"
        if not run_experiment(params, plan, case, builds, shared, attempt, redeploy_on_oom=bool(fallback_memory)):
            write_json(blocked, {"experiment": name, "reason": "Experiment cleanup could not be confirmed"})
            raise RuntimeError(f"{name}: experiment cleanup could not be confirmed")
        if load_json(attempt / "experiment.json")["status"] != "oom" or not fallback_memory or offset:
            break
        print(f"{name}: redeploying with the authorized {fallback_memory} GiB host-memory limit", file=sys.stderr, flush=True)
        shared = {**shared, "modelServer": {**shared.get("modelServer", {}), "memory_limit_gib": fallback_memory}}
    return {"experiment": name}


def cleanup_experiments(namespace):
    rows = []
    complete = True
    for config in sorted(RESULTS.glob("*/attempt-*/deployment-config.json")):
        with chdir(config.parent):
            report = Path("cleanup.json")
            state = load_json(report) if report.exists() else {}
            if state.get("status") not in {"removed", "already_absent"} or any(Path("points").glob("*/benchmark-job.json")):
                complete = attempt_cleanup(namespace) and complete
                state = load_json(report) if report.exists() else {"status": "unconfirmed"}
            rows.append({"experiment": config.parent.parent.name, **state})
    write_json(Path("cleanup.json"), {"namespace": namespace, "confirmed": complete, "releases": rows})
    return complete


if __name__ == "__main__":
    def terminate(_signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, terminate)
    try:
        inputs = load_json(Path(os.environ["CRUCIBLE_INPUTS_FILE"]))
        if sys.argv[1:] == ["--cleanup"]:
            if not cleanup_experiments(inputs["params"]["target_namespace"]):
                sys.exit("One or more Helm releases could not be confirmed removed")
            print("{}")
        else:
            print(json.dumps(run_case(inputs)))
    except KeyboardInterrupt:
        sys.exit("Comparison interrupted")
    except OPERATION_ERRORS as error:
        sys.exit(str(error))
