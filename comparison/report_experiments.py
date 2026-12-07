"""Export the original GuideLLM reports and the comparison dashboard."""

import json
import os
from pathlib import Path
import sys
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile

from report_files import report_paths
from run_experiments import RESULTS, load_json
from verify import dashboard_point, report_counts


def add_files(archive, prefix, files):
    members = {}
    for key, path in files.items():
        if path.is_file() and path.stat().st_size:
            member = f"{prefix}/{path.name}"
            archive.write(path, member)
            members[key] = member
    return members


def collect_point(archive, prefix, directory, number, workload, seconds, experiment):
    reports = report_paths(directory / "reports", {})
    reports["json"] = directory / "reports/benchmarks.json"
    settings = {"point": number, "seconds": seconds, **workload}
    record = {**settings, "experiment": experiment["name"], "status": "failed", "counts": {}}
    retry = directory / "recovery.json"
    if retry.is_file():
        recovery = load_json(retry)
        record.update(attempt=recovery["attempt"], requested_seconds=settings["seconds"], seconds=recovery["seconds"])
        settings["seconds"] = recovery["seconds"]
    record["files"] = add_files(archive, prefix, {**reports, "point": directory / "reports/point.json",
                                                 "error": directory / "error.json",
                                                 "job": directory / "benchmark-job.json",
                                                 "worker_terminations": directory / "worker-terminations.txt",
                                                 "worker_watch_log": directory / "worker-watch.log",
                                                 "recovery": retry, "recovery_wait": directory / "recovery-wait.json"})
    measurements = []
    try:
        if (directory / "error.json").is_file():
            raise ValueError(load_json(directory / "error.json")["reason"])
        if "point" not in record["files"]:
            raise ValueError(experiment.get("reason") or "Workload point was not run")
        metadata = load_json(directory / "reports/point.json")
        if any(metadata[key] != value for key, value in settings.items()):
            raise ValueError("Recorded workload differs from the requested point")
        counts = report_counts(reports)
        record["counts"] = counts
        if counts["successful"] < 1:
            raise ValueError("GuideLLM recorded zero successful requests")
        document = load_json(reports["json"])
        if not isinstance(document["benchmarks"], list) or not document["benchmarks"]:
            raise ValueError("GuideLLM JSON contains no benchmarks")
        measurements = dashboard_point(document, 0, reports["json"].stat().st_size, {})["measurements"]
        record["status"] = "passed"
    except (KeyError, OSError, TypeError, ValueError) as error:
        record["reason"] = str(error)
    preview = {key: record[key] for key in ("point", "isl", "osl", "mc", "seconds", "experiment", "status", "counts")}
    return record, {**preview, "measurements": measurements}


def archive_previous_experiments(archive, prefix, attempts):
    history = []
    for directory in attempts:
        index = directory / "experiment.json"
        state = load_json(index) if index.is_file() else {"status": "interrupted"}
        location = f"{prefix}/recovery/{directory.name}"
        for file in sorted(directory.rglob("*")):
            if file.is_file():
                archive.write(file, f"{location}/{file.relative_to(directory).as_posix()}")
        history.append({**state, "path": location})
    return history


def export_report(plan, seconds, export):
    experiments, rows = [], []
    totals = dict.fromkeys(("successful", "incomplete", "errored"), 0)
    failed_points = failed_experiments = 0
    export.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=export) as temporary:
        staged = Path(temporary)
        with ZipFile(staged / "sweep.zip", "w", compression=ZIP_DEFLATED, compresslevel=1,
                     strict_timestamps=False) as archive:
            for build in plan["builds"]:
                directory = Path("results") / build
                add_files(archive, f"images/{build}", {path.name: path for path in directory.glob("*")})
            for case in plan["experiments"]:
                name = case["name"]
                attempts = sorted((RESULTS / name).glob("attempt-*"))
                directory = attempts[-1] if attempts else RESULTS / name
                index = directory / "experiment.json"
                state = load_json(index) if index.is_file() else {
                    "status": "not_run", "reason": "Experiment did not finish deployment",
                }
                blocked = RESULTS / "blocked.json"
                if not attempts and blocked.is_file():
                    state["reason"] = load_json(blocked)["reason"]
                prefix = f"experiments/{name}"
                files = add_files(archive, prefix, {filename: directory / filename for filename in (
                    "deployment-config.json", "deployment.json", "probe.log", "diagnostics.log", "cleanup.json",
                )})
                record = {**case, **state, "files": files, "points": []}
                if len(attempts) > 1:
                    record["previous_attempts"] = archive_previous_experiments(archive, prefix, attempts[:-1])
                for number, workload in enumerate(plan["workloads"], 1):
                    point_dir = f"points/{number:04d}"
                    point, preview = collect_point(archive, f"{prefix}/{point_dir}", directory / point_dir,
                                                   number, workload, seconds, record)
                    prior_points = sorted((directory / "points").glob(f"{number:04d}-attempt-*"))
                    if prior_points:
                        point["previous_attempts"] = [
                            collect_point(archive, f"{prefix}/points/{prior.name}", prior,
                                          number, workload, seconds, record)[0] for prior in prior_points
                        ]
                    record["points"].append(point)
                    rows.append(preview)
                    failed_points += point["status"] == "failed"
                    for key, value in point["counts"].items():
                        totals[key] += value
                cleanup = directory / "cleanup.json"
                if cleanup.is_file():
                    record["cleanup"] = load_json(cleanup)["status"]
                if state["status"] == "measured":
                    record["status"] = "passed" if all(p["status"] == "passed" for p in record["points"]) else "partial"
                if "deployment-config.json" in files and record.get("cleanup") not in {"removed", "already_absent"}:
                    record["status"] = "cleanup_unconfirmed"
                failed_experiments += record["status"] != "passed"
                experiments.append(record)
            manifest = {"base_image": plan["base_image"], "experiments": experiments, "counts": totals,
                        "point_count": len(rows), "failed_points": failed_points,
                        "failed_experiments": failed_experiments}
            index = json.dumps(manifest, indent=2) + "\n"
            archive.writestr("sweep.json", index)
        (staged / "sweep.json").write_text(index)
        dashboard = {"points": rows, "experiments": [
            {**{key: case[key] for key in ("name", "status", "image", "reason", "memory_limit_gib") if key in case},
             "redeployed": any(attempt["status"] == "oom" for attempt in case.get("previous_attempts", []))}
            for case in experiments
        ]}
        (staged / "dashboard.json").write_text(json.dumps(dashboard, separators=(",", ":")))
        for path in staged.iterdir():
            path.replace(export / path.name)
    return {"point_count": len(rows), "failed_points": failed_points, "failed_experiments": failed_experiments, **totals}


if __name__ == "__main__":
    try:
        inputs = load_json(Path(os.environ["CRUCIBLE_INPUTS_FILE"]))
        if sys.argv[1:] == ["--check-result"]:
            result = inputs["verify"]
            failed = result["failed_experiments"]
            print(json.dumps({"pass": failed == 0,
                              "note": f"{failed} experiments and {result['failed_points']} workload points failed"}))
        else:
            plan = load_json(Path("inputs/plan_configs/experiment-plan.json"))
            print(json.dumps(export_report(plan, inputs["params"]["seconds"], Path("exports"))))
    except (KeyError, OSError, ValueError) as error:
        sys.exit(str(error))
