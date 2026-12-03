params = {
    "vllm_base_image": {
        "type": "string",
        "default": "docker.io/vllm/vllm-openai:v0.31.0",
        "pattern": "^[^\\s@]+:[^\\s@]+$",
        "doc": "Upstream vLLM OpenAI server image to build variants on, by tag.",
    },
    "nixl_repo": {
        "type": "string",
        "default": "https://github.com/ai-dynamo/nixl.git",
        "pattern": "^https://github\\.com/[A-Za-z0-9_.-]+/nixl(\\.git)?$",
        "doc": "NIXL upstream repository or a public GitHub fork named nixl.",
    },
    "nixl_ref": {
        "type": "string",
        "default": "v1.4.1",
        "pattern": "^(refs/(heads|tags)/)?[A-Za-z0-9][A-Za-z0-9._/-]*$",
        "doc": "NIXL tag, branch, or full 40-character commit SHA. Fixed across variants in the POC.",
    },
    "ucx_repo": {
        "type": "string",
        "default": "https://github.com/openucx/ucx.git",
        "pattern": "^https://github\\.com/[A-Za-z0-9_.-]+/ucx(\\.git)?$",
        "doc": "UCX upstream repository or a public GitHub fork named ucx.",
    },
    "ucx_refs": {
        "type": "string",
        "default": "v1.21.0,v1.22.0",
        "pattern": "^[A-Za-z0-9][A-Za-z0-9._-]*(,[A-Za-z0-9][A-Za-z0-9._-]*)*$",
        "doc": "Comma-separated UCX tags/branches/SHAs; one image variant per entry, up to 8.",
    },
}

plan = command(
    name = "plan_configs",
    run = "python3 tasks/plan.py",
    timeout = "5m",
    emits = {"configs": "list", "config_details": "object", "base_image": "string", "nixl_repo": "string", "nixl_ref": "string", "ucx_repo": "string"},
    emits_files = ["results/plan.json"],
)

build = command(
    name = "build_variant",
    run = "python3 tasks/build.py",
    depends_on = [plan],
    over = each(plan.configs, max = 8),
    isolated = True,
    required = False,
    timeout = "75m",
    emits = {
        "config": "string",
        "ucx_ref": "string",
        "ucx_commit": "string",
        "nixl_ref": "string",
        "image": "string",
        "build_id": "string",
    },
    emits_files = [
        "results/build.json",
        "results/buildit.log",
    ],
)

verify = command(
    name = "verify_variant",
    run = "python3 tasks/verify.py",
    depends_on = [build],
    over = each(plan.configs, max = 8),
    join = "settled",
    isolated = True,
    required = False,
    timeout = "20m",
    emits = {
        "config": "string",
        "ucx_version": "string",
        "nixl_version": "string",
        "ucx_load_path": "string",
    },
    emits_files = [
        "results/verify.json",
        "results/VERSIONS.md",
    ],
)

report = command(
    name = "report",
    run = "python3 tasks/report.py",
    depends_on = [plan, build, verify],
    join = "passed",
    timeout = "10m",
    emits = {"variants": "integer", "failed": "integer"},
    emits_files = ["IMAGES.md"],
)

workflow(type = "playbook", tasks = [plan, build, verify, report], result = report)
