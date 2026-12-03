params = {
    "endpoint": {"type": "string", "required": True, "doc": "HTTP(S) base URL of the deployed vLLM server"},
    "target_namespace": {"type": "string", "default": "", "pattern": "^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)?$", "doc": "Existing namespace matching target-kubeconfig, required for Waldorf. Leave empty for the Pirate-only Kueue manifest."},
    "image_pull_secret": {"type": "string", "default": "", "doc": "Existing image pull Secret in target_namespace, if needed for the Buildit image"},
    "csv_output": {"type": "string", "default": "benchmarks.csv", "pattern": r"^.+\.csv$", "doc": "Relative output path for the CSV report"},
    "html_output": {"type": "string", "default": "benchmarks.html", "pattern": r"^.+\.html$", "doc": "Relative output path for the HTML report"},
    "isl": {"type": "int", "min": 1, "default": 256, "doc": "Input sequence length (ISL), the target number of tokens in each synthetic prompt"},
    "osl": {"type": "int", "min": 1, "default": 128, "doc": "Output sequence length (OSL), the number of output tokens requested per response"},
    "mc": {"type": "int", "min": 1, "default": 1, "doc": "Maximum concurrency (MC), the number of parallel request streams maintained by the benchmark client"},
    "isl_values": {"type": "list<string>", "default": [], "doc": "Ordered positive input token counts for a sweep. Empty uses isl."},
    "osl_values": {"type": "list<string>", "default": [], "doc": "Ordered positive output token counts for a sweep. Empty uses osl."},
    "mc_values": {"type": "list<string>", "default": [], "doc": "Ordered positive concurrency levels for a sweep. Empty uses mc."},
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

def benchmark_tasks(build, endpoint_task = None, endpoint_args = ""):
    count = 1
    for axis in ["isl_values", "osl_values", "mc_values"]:
        count *= max(1, len(param(axis)))
    tasks = []
    dependencies = [build] + ([endpoint_task] if endpoint_task != None else [])
    for i in range(count):
        tasks.append(command(
            name = "bench" if i == 0 else "bench_" + str(i + 1),
            run = "python3 tasks/submit.py --point " + str(i + 1) + (" " + endpoint_args if endpoint_args else ""),
            depends_on = dependencies + tasks[-1:],
            timeout = str(param("seconds") + 3300) + "s",
            emits_files = ["reports/benchmarks.csv", "reports/benchmarks.html", "reports/benchmarks.json",
                           "reports/outputs.json", "reports/point.json"],
        ))
    return tasks

benches = benchmark_tasks(build)

verify = evaluate(
    name = "verify",
    run = "python3 tasks/verify.py --workflow --export exports",
    depends_on = benches,
    emits = {"successful": "integer", "errored": "integer", "incomplete": "integer",
             "csv_output": "string", "html_output": "string", "point_count": "integer"},
    # A parent's calls.lock pins the file keys on the result task.
    emits_files = ["exports/benchmarks.csv", "exports/benchmarks.html", "exports/sweep.json", "exports/sweep.zip",
                   "exports/dashboard.json"],
)

workflow(type = "playbook", tasks = [build] + benches + [verify], result = verify)
