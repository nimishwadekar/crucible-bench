params = {
    "target_namespace": {
        "type": "string",
        "required": True,
        "pattern": "^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$",
        "doc": "Existing namespace on the target cluster.",
    },
    "release_name": {
        "type": "string",
        "required": True,
        "pattern": "^[a-z]([a-z0-9-]{0,38}[a-z0-9])?$",
        "doc": "Unique Helm release name in the target namespace, up to 40 characters.",
    },
    "llm_d_version": {
        "type": "string",
        "default": "v1.0.0",
        "choices": ["v1.0.0"],
        "doc": "Upstream llm-d release and its matching local deployment recipe.",
    },
}

deployment = command(
    name = "deploy_llm_d_pd",
    run = "python3 deploy.py",
    timeout = "35m",
    emits = ["release", "namespace", "model", "service", "llm_d_version"],
    emits_files = ["probe.log", "diagnostics.log"],
)

workflow(type = "playbook", tasks = [deployment], result = deployment)
