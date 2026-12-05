"""Deploy and benchmark one experiment at a time on the target cluster."""

from contextlib import chdir
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile

from deploy import cleanup, deploy, release_version
from preflight import experiment_config
from submit import run_point


RESULTS = Path("experiment-results")
OPERATION_ERRORS = (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired)


def write_json(path, data):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=2) + "\n")
    temporary.replace(path)


def load_json(path):
    return json.loads(path.read_text())


def attempt_cleanup(namespace):
    try:
        cleanup(namespace, Path("deployment-config.json"))
        return True
    except OPERATION_ERRORS as error:
        print(f"Helm cleanup could not be confirmed: {error}", file=sys.stderr)
        return False


def run_experiment(params, plan, case, builds, shared, directory):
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
            record.update(status="deploy_failed", release=config["release"])
            for filename in ("probe.log", "diagnostics.log"):
                Path(filename).touch()
            print(f"{name}: deploying {image} in {config['release']}", file=sys.stderr, flush=True)
            with tempfile.TemporaryDirectory(prefix="crucible-llm-d-") as temporary:
                deployment = deploy(Path(temporary), release_version(params), params["target_namespace"],
                                    config["release"], config, params["ready_timeout_minutes"] * 60)
            evidence = load_json(Path("deployment.json"))
            record["status"] = "benchmarking"
            for number in range(1, len(plan["workloads"]) + 1):
                point = Path("points") / f"{number:04d}"
                point.mkdir(parents=True)
                with chdir(point):
                    try:
                        run_point(params, number, deployment=deployment, evidence=evidence)
                    except OPERATION_ERRORS as error:
                        write_json(Path("error.json"), {"reason": str(error)})
                        print(f"{name}, point {number}: {error}", file=sys.stderr)
            record["status"] = "measured"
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
        raise RuntimeError("A prior experiment release could not be confirmed removed")
    if not cleanup_experiments(inputs["params"]["target_namespace"]):
        write_json(blocked, {"reason": "A prior experiment release is still present"})
        raise RuntimeError("A prior experiment release is still present")

    directory = RESULTS / name
    directory.mkdir(exist_ok=True)
    attempts = sorted(directory.glob("attempt-*"))
    next_attempt = int(attempts[-1].name.removeprefix("attempt-")) + 1 if attempts else 1
    attempt = directory / f"attempt-{next_attempt:04d}"
    if not run_experiment(inputs["params"], plan, case, builds, shared, attempt):
        write_json(blocked, {"experiment": name, "reason": "Helm cleanup could not be confirmed"})
        raise RuntimeError(f"{name}: Helm cleanup could not be confirmed")
    return {"experiment": name}


def cleanup_experiments(namespace):
    rows = []
    complete = True
    for config in sorted(RESULTS.glob("*/attempt-*/deployment-config.json")):
        with chdir(config.parent):
            report = Path("cleanup.json")
            state = load_json(report) if report.exists() else {}
            if state.get("status") not in {"removed", "already_absent"}:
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
