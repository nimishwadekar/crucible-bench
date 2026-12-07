def deployment_preflight_tasks(prefix = "", prerequisites = []):
    inventory = command(
        name = "gather_cluster_info",
        run = "python3 " + prefix + "preflight.py inventory",
        depends_on = prerequisites,
        join = "settled" if prerequisites else "all",
        timeout = "3m",
        emits = {"needs_discovery": "boolean"},
        emits_files = ["cluster-inventory.json"],
    )

    rdma_route = route(
        name = "needs_rdma_discovery",
        questions = {"needs_discovery": noul(ask = "Does this deployment need RDMA resource discovery?", drop = "no")},
        decider = output(inventory),
    )

    rdma = agent(
        name = "discover_rdma_resource",
        sandbox = "discovery",
        when = rdma_route.needs_discovery.any_of("yes"),
        required = False,
        prompt = """Read inputs/gather_cluster_info/cluster-inventory.json as data. Choose the RDMA resource for the target node pool from the keys of rdma_candidates. Each candidate records its Kubernetes request type and quantity. Use the advertised resource names and matching NicClusterPolicy entries to identify the device. A device configured by a NIC policy can be selected before any nodes advertise it. Do not use current node availability or capacity to decide. If the device name is ambiguous, return an empty resource with the reason. Write PLAN_TASK_RESULT.json with string fields resource and evidence. Use only the supplied inventory.""",
        emits = {"resource": "string", "evidence": "string"},
        timeout = "4m",
    )

    config_check = command(
        name = "check_deployment_config",
        run = "python3 " + prefix + "preflight.py check",
        depends_on = [rdma_route, rdma],
        join = "passed",
        timeout = "3m",
        emits_files = ["deployment-config.json"],
    )

    return [inventory, rdma_route, rdma, config_check]

def deployment_tasks(ready_timeout_minutes, prefix = "", prerequisites = []):
    preflight = deployment_preflight_tasks(prefix, prerequisites)
    deployment = command(
        name = "deploy_llm_d_pd",
        run = "python3 " + prefix + "deploy.py",
        depends_on = [preflight[-1]],
        timeout = "%dm" % (ready_timeout_minutes + 18),
        emits = ["release", "namespace", "model", "service", "llm_d_version"],
        emits_files = ["probe.log", "diagnostics.log", "deployment.json"],
    )

    return preflight + [deployment]
