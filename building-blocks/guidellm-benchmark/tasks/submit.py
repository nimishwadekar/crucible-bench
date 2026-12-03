#!/usr/bin/env python3
"""Run the published GuideLLM client on Pirate and fetch its reports."""

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import uuid

from crucible_kueue import Client, KueueError
from report_files import report_paths


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint-from", nargs=2, metavar=("TASK", "FIELD"),
                        help="use a dependency's emitted endpoint in a larger graph")
    options = parser.parse_args()
    inputs = json.loads(Path(os.environ["CRUCIBLE_INPUTS_FILE"]).read_text())
    params = inputs["params"]
    if options.endpoint_from:
        task, field = options.endpoint_from
        endpoint = inputs[task][field]
    else:
        endpoint = params["endpoint"]
    output_dir = Path("reports")
    requested = report_paths(output_dir, params)
    names = {f"{kind}_output": path.relative_to(output_dir).as_posix() for kind, path in requested.items()}
    image = json.loads(Path("inputs/build/results/build.json").read_text())["image"]
    name = f"guidellm-{uuid.uuid4().hex[:16]}"
    args = [endpoint, "--output-dir", "/results"]
    for key, value in names.items():
        args.extend(["--" + key.replace("_", "-"), value])
    for key in ("isl", "osl", "mc", "seconds", "model", "tokenizer"):
        if params.get(key):
            args.extend(["--" + key, str(params[key])])
    resources = {"cpu": "2", "memory": "4Gi"}
    job = {
        "apiVersion": "batch/v1", "kind": "Job", "metadata": {"name": name},
        "spec": {
            "backoffLimit": 0, "activeDeadlineSeconds": params["seconds"] + 1200,
            "ttlSecondsAfterFinished": 7200,
            "template": {"spec": {
                "restartPolicy": "Never",
                "containers": [{
                    "name": "guidellm", "image": image,
                    "command": ["/opt/app-root/bin/python3", "/opt/benchmark.py"], "args": args,
                    "resources": {"requests": resources, "limits": resources},
                }],
            }},
        },
    }
    client = Client()
    print(f"Submitting {name} to {params['queue']} using {image}", file=sys.stderr, flush=True)
    try:
        log = client.run(params["queue"], job, timeout=params["seconds"] + 3000, results="/results")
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
    with tempfile.TemporaryDirectory(dir=".") as temp:
        files = client.results("Job", name, temp)
        sources = report_paths(Path(temp), names)
        for source in sources.values():
            filename = source.relative_to(temp).as_posix()
            if filename not in files or not source.stat().st_size:
                sys.exit(f"Kueue returned no {filename} for {name}. Collected files: {files}")
        for kind, path in report_paths(output_dir, {}).items():
            path.parent.mkdir(parents=True, exist_ok=True)
            sources[kind].replace(path)
    (output_dir / "outputs.json").write_text(json.dumps(names) + "\n")
    print(json.dumps({"job": name, "queue": params["queue"]}))


if __name__ == "__main__":
    main()
