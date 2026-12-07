#!/usr/bin/env python3
"""Run the published GuideLLM client on the selected cluster and fetch its reports."""

import argparse
from contextlib import ExitStack
from itertools import islice
import json
import os
from pathlib import Path
import sys
import tempfile
import uuid

from report_files import report_paths
from sweep import AXES, points
from waldorf import KUBECONFIG, waldorf_reports


GUIDELLM_IMAGE = "ghcr.io/vllm-project/guidellm:v0.8.1@sha256:015b22441020e6014b4c06d89882921eb29e9b9a6f2e274b253afef4029aa081"
BENCHMARK_SCRIPT = Path(__file__).resolve().parents[1] / "image/benchmark.py"


def run_pirate(job, queue, timeout, directory, sources):
    from crucible_kueue import Client, KueueError

    name = job["metadata"]["name"]
    client = Client()
    try:
        log = client.run(queue, job, timeout=timeout, results="/results")
    except KueueError as error:
        print(f"{name}: {error}", file=sys.stderr)
        try:
            tail = client.workload_logs("Job", name, container="guidellm", tail_lines=30, max_bytes=4096)
            for entry in tail["logs"]:
                print(entry.get("log", ""), file=sys.stderr)
        except KueueError as log_error:
            print(f"Could not retrieve the Job log: {log_error}", file=sys.stderr)
        sys.exit(1)
    print(log, file=sys.stderr)
    files = client.results("Job", name, str(directory))
    for source in sources.values():
        filename = source.relative_to(directory).as_posix()
        if filename not in files or not source.stat().st_size:
            sys.exit(f"Kueue returned no {filename} for {name}. Collected files: {files}")


def run_point(params, number, *, deployment=None, evidence=None, endpoint_override=None, duration_override=None):
    if number < 1:
        raise ValueError("--point must be positive")
    point = next(islice(points(params), number - 1, None), None)
    if point is None:
        raise ValueError("--point exceeds the configured sweep")
    seconds = duration_override if duration_override is not None else point.get("seconds", params["seconds"])
    model, tokenizer = params.get("model", ""), params.get("tokenizer", "")
    namespace = params.get("target_namespace", "")
    pull_secret = params.get("image_pull_secret", "")
    variables = []
    command = ["/opt/app-root/bin/python3", "/opt/benchmark.py"]
    tokenizer_revision = ""
    if deployment is not None:
        endpoint, model = deployment["service"], deployment["model"]
        if not namespace or namespace != deployment["namespace"]:
            raise ValueError("GuideLLM must run in the deployment's target namespace")
        tokenizer, tokenizer_revision = evidence["model"], evidence["modelRevision"]
        image = GUIDELLM_IMAGE
        command = ["/opt/app-root/bin/python3", "-c", BENCHMARK_SCRIPT.read_text()]
        variables.append({"name": "PATH", "value": "/opt/app-root/bin:/usr/local/bin:/usr/bin:/bin"})
        if evidence["hfSecret"]:
            variables.append({"name": "HF_TOKEN", "valueFrom": {"secretKeyRef": {
                "name": evidence["hfSecret"], "key": "HF_TOKEN",
            }}})
    else:
        image = json.loads(Path("inputs/build/results/build.json").read_text())["image"]
    if endpoint_override is not None:
        endpoint = endpoint_override
    elif deployment is None:
        endpoint = params["endpoint"]
    output_dir = Path("reports")
    requested = report_paths(output_dir, params)
    names = {f"{kind}_output": path.relative_to(output_dir).as_posix() for kind, path in requested.items()}
    # The JSON file shares the remote results directory with caller-selected paths.
    occupied = {Path(name).parts[0] for name in names.values()}
    raw_name = next(n for n in ("benchmarks.json", "guidellm.json", "requests.json") if n not in occupied)
    name = f"guidellm-{uuid.uuid4().hex[:16]}"
    args = [endpoint, "--output-dir", "/results", "--json-output", raw_name]
    for key, value in names.items():
        args.extend(["--" + key.replace("_", "-"), value])
    for key in AXES:
        args.extend(["--" + key, str(point[key])])
    args.extend(["--seconds", str(seconds)])
    for key, value in (("model", model), ("tokenizer", tokenizer), ("tokenizer-revision", tokenizer_revision)):
        if value:
            args.extend(["--" + key, value])
    resources = {"cpu": "2", "memory": "4Gi"}
    job = {
        "apiVersion": "batch/v1", "kind": "Job", "metadata": {"name": name},
        "spec": {
            "backoffLimit": 0, "activeDeadlineSeconds": seconds + 1200,
            "ttlSecondsAfterFinished": 7200,
            "template": {"spec": {
                "restartPolicy": "Never",
                "containers": [{
                    "name": "guidellm", "image": image,
                    "command": command, "args": args,
                    "resources": {"requests": resources, "limits": resources},
                }],
            }},
        },
    }
    if variables:
        job["spec"]["template"]["spec"]["containers"][0]["env"] = variables
    if not namespace and (pull_secret or KUBECONFIG.is_file()):
        sys.exit("Supply target_namespace for a Waldorf launch.")
    target = {"target_namespace": namespace} if namespace else {"queue": params["queue"]}
    if deployment is not None:
        Path("benchmark-job.json").write_text(json.dumps({"job": name}) + "\n")
    print(f"Point {number} {point}: submitting {name} to {namespace or params['queue']} using {image}",
          file=sys.stderr, flush=True)
    with tempfile.TemporaryDirectory(dir=".") as temp, ExitStack() as job_lifetime:
        directory = Path(temp)
        sources = report_paths(directory, names)
        sources["json"] = directory / raw_name
        if namespace:
            job_lifetime.enter_context(waldorf_reports(job, namespace, pull_secret, directory, sources))
        else:
            run_pirate(job, params["queue"], seconds + 3000, directory, sources)
        canonical = report_paths(output_dir, {})
        canonical["json"] = output_dir / "benchmarks.json"
        for kind, path in canonical.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            sources[kind].replace(path)
        (output_dir / "outputs.json").write_text(json.dumps(names) + "\n")
        metadata = {"point": number, **point, "seconds": seconds, "endpoint": endpoint,
                    "is_sweep": "workload_points" in params or any(params.get(axis + "_values") for axis in AXES),
                    "image": image, "job": name, **target, "model": model, "tokenizer": tokenizer}
        if tokenizer_revision:
            metadata["tokenizer_revision"] = tokenizer_revision
        (output_dir / "point.json").write_text(json.dumps(metadata) + "\n")
    if deployment is not None:
        Path("benchmark-job.json").unlink()
    return {"job": name, **target}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    endpoint_source = parser.add_mutually_exclusive_group()
    endpoint_source.add_argument("--endpoint-from", nargs=2, metavar=("TASK", "FIELD"),
                                 help="use a dependency's emitted endpoint in a larger graph")
    endpoint_source.add_argument("--deployment-from", metavar="TASK",
                                 help="run the upstream GuideLLM image against a settled deployment")
    parser.add_argument("--point", type=int, default=1, help="one-based sweep point")
    options = parser.parse_args()
    inputs = json.loads(Path(os.environ["CRUCIBLE_INPUTS_FILE"]).read_text())
    kwargs = {}
    if options.deployment_from:
        task = options.deployment_from
        result = inputs[task]
        if result["status"] != "pass":
            sys.exit(f"Serving deployment {task} did not pass")
        kwargs.update(deployment=result["output"],
                      evidence=json.loads((Path("inputs") / task / "deployment.json").read_text()))
    if options.endpoint_from:
        task, field = options.endpoint_from
        kwargs["endpoint_override"] = inputs[task][field]
    print(json.dumps(run_point(inputs["params"], options.point, **kwargs)))


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError) as error:
        sys.exit(str(error))
