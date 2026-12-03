params = {
    "endpoint": {"type": "string", "required": True, "doc": "HTTP(S) base URL of the deployed vLLM server"},
    "target_namespace": {"type": "string", "default": "", "pattern": "^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)?$", "doc": "Existing namespace matching target-kubeconfig, required for Waldorf. Leave empty for the Pirate-only Kueue manifest."},
    "image_pull_secret": {"type": "string", "default": "", "doc": "Existing image pull Secret in target_namespace, if needed for the Buildit image"},
    "csv_output": {"type": "string", "default": "benchmarks.csv", "pattern": r"^.+\.csv$", "doc": "Relative output path for the CSV report"},
    "html_output": {"type": "string", "default": "benchmarks.html", "pattern": r"^.+\.html$", "doc": "Relative output path for the HTML report"},
    "isl": {"type": "int", "min": 1, "default": 256, "doc": "Input sequence length (ISL), the target number of tokens in each synthetic prompt"},
    "osl": {"type": "int", "min": 1, "default": 128, "doc": "Output sequence length (OSL), the number of output tokens requested per response"},
    "mc": {"type": "int", "min": 1, "default": 1, "doc": "Maximum concurrency (MC), the number of parallel request streams maintained by the benchmark client"},
    "seconds": {"type": "int", "min": 1, "default": 60, "doc": "Time limit for the GuideLLM workload, in seconds"},
    "queue": {"type": "string", "default": "crucible-e2e", "doc": "Pirate LocalQueue that can run the CPU client"},
    "model": {"type": "string", "default": "", "doc": "Served model name, if discovery needs an override"},
    "tokenizer": {"type": "string", "default": "", "doc": "Tokenizer model ID or path accessible inside the job"},
}

build = command(
    name = "build",
    run = "python3 tasks/build.py",
    timeout = "45m",
    emits = {"image": "string"},
    emits_files = ["results/build.json"],
)

bench = command(
    name = "bench",
    run = "python3 tasks/submit.py",
    depends_on = [build],
    timeout = str(param("seconds") + 3300) + "s",
    emits_files = ["reports/benchmarks.csv", "reports/benchmarks.html", "reports/outputs.json"],
)

verify = evaluate(
    name = "verify",
    run = "python3 tasks/verify.py inputs/bench/reports --export exports",
    depends_on = [bench],
    emits = {"successful": "integer", "errored": "integer", "incomplete": "integer",
             "csv_output": "string", "html_output": "string"},
    # A parent's calls.lock pins the file keys on the result task.
    emits_files = ["exports/benchmarks.csv", "exports/benchmarks.html"],
)

workflow(type = "playbook", tasks = [build, bench, verify], result = verify)
