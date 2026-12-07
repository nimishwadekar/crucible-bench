#!/usr/bin/env python3
"""Verify GuideLLM reports for a local run or export a complete workflow sweep."""

import argparse
import csv
import json
import os
from pathlib import Path
import sys
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile

from report_files import copy_reports, report_paths
from sweep import AXES, points


DASHBOARD_METRICS = (
    "tokens_per_second",
    "output_tokens_per_second",
    "requests_per_second",
    "time_to_first_token_ms",
    "request_latency",
)


def dashboard_point(document, preview_limit, raw_bytes, settings):
    # The Report pane accepts 8 MiB per input and 100 KB per Markdown block.
    # Stream the indented representation so a large request log is never pretty-printed in full.
    fragments = []
    remaining = preview_limit
    truncated = False
    for fragment in json.JSONEncoder(indent=2, ensure_ascii=True).iterencode(document):
        fragments.append(fragment[:remaining])
        if len(fragment) > remaining:
            truncated = True
            break
        remaining -= len(fragment)

    measurements = []
    for benchmark in document["benchmarks"]:
        metrics = benchmark.get("metrics") if isinstance(benchmark, dict) else None
        means = {}
        for key in DASHBOARD_METRICS:
            breakdown = metrics.get(key) if isinstance(metrics, dict) else None
            successful = breakdown.get("successful") if isinstance(breakdown, dict) else None
            if not isinstance(successful, dict) or successful.get("count") == 0:
                continue
            mean = successful.get("mean")
            if type(mean) in (int, float) and abs(mean) <= 1e15:
                means[key] = mean
        measurements.append(means)
    return {**settings, "measurements": measurements, "preview": "".join(fragments),
            "truncated": truncated, "raw_bytes": raw_bytes}


def report_counts(reports):
    with reports["csv"].open(newline="") as source:
        rows = list(csv.reader(source))
    if len(rows) < 4 or any(len(row) != len(rows[0]) for row in rows):
        raise ValueError("GuideLLM CSV has an incomplete header or benchmark row")
    columns = list(zip(rows[0], rows[1]))
    try:
        counts = {
            status: int(rows[-1][columns.index(("Request Counts", status.capitalize()))])
            for status in ("successful", "incomplete", "errored")
        }
    except ValueError as error:
        raise ValueError(f"GuideLLM CSV is missing a valid request count: {error}") from error
    html = reports["html"].read_bytes().lower().strip()
    if b"<html" not in html or not html.endswith(b"</html>"):
        raise ValueError("GuideLLM HTML is missing or incomplete")
    return counts


def export_sweep(export, params, *, settled=None):
    index = []
    dashboard = []
    workloads = list(points(params))
    # Formatted previews use ASCII; even after JSON escaping they share at most 4 MiB.
    preview_limit = min(48_000, (2 * 1024 * 1024) // len(workloads))
    totals = {"successful": 0, "incomplete": 0, "errored": 0}
    names = {f"{kind}_output": path.as_posix() for kind, path in report_paths(Path("."), params).items()}
    export.mkdir(parents=True, exist_ok=True)
    failed_points = 0
    with tempfile.TemporaryDirectory(dir=export) as temp:
        staged = Path(temp)
        with ZipFile(staged / "sweep.zip", "w", compression=ZIP_DEFLATED, compresslevel=1,
                     strict_timestamps=False) as archive:
            for number, expected in enumerate(workloads, 1):
                task = "bench" if number == 1 else f"bench_{number}"
                directory = Path("inputs") / task / "reports"
                reports = report_paths(directory, {})
                raw = directory / "benchmarks.json"
                settings = {"point": number, "seconds": params["seconds"], **expected}
                meta = settings
                has_point_metadata = False
                counts = {}
                reason = ""
                preview = None
                try:
                    recorded = json.loads((directory / "point.json").read_text())
                    if any(recorded[k] != v for k, v in settings.items()):
                        raise ValueError("recorded workload differs from the requested point")
                    meta = recorded
                    has_point_metadata = True
                    counts = report_counts(reports)
                    if settled is None and counts["successful"] < 1:
                        raise ValueError("GuideLLM recorded zero successful requests")
                    with raw.open() as stream:
                        document = json.load(stream)
                    if not isinstance(document["benchmarks"], list) or not document["benchmarks"]:
                        raise ValueError("GuideLLM JSON contains no benchmarks")
                    preview = dashboard_point(document, preview_limit, raw.stat().st_size,
                                              {"point": number, **expected, "counts": counts})
                    del document
                except (KeyError, TypeError, OSError, ValueError) as error:
                    if settled is None:
                        raise ValueError(f"{task}, point {number} {expected}: {error}") from error
                    reason = str(error)
                prefix = f"points/{number:04d}"
                members = {kind: f"{prefix}/reports/{names[kind + '_output']}" for kind in reports}
                members["json"] = f"{prefix}/benchmarks.json"
                files = {}
                if has_point_metadata:
                    for kind, path in {**reports, "json": raw}.items():
                        if path.is_file() and path.stat().st_size:
                            archive.write(path, members[kind])
                            files[kind] = members[kind]
                record = {**meta, "task": task, "counts": counts, "files": files}
                if settled is not None:
                    task_result = settled.get(task, {})
                    if task_result.get("status") != "pass":
                        reason = task_result.get("note") or reason or "Benchmark task did not pass"
                    if not reason and counts.get("successful", 0) < 1:
                        reason = "GuideLLM recorded zero successful requests"
                    record["status"] = "failed" if reason else "passed"
                    if reason:
                        record["reason"] = reason
                        failed_points += 1
                if preview is not None:
                    if settled is not None:
                        preview["status"] = record["status"]
                    dashboard.append(preview)
                index.append(record)
                for key, count in counts.items():
                    totals[key] += count
                if number == 1 and settled is None:
                    copy_reports(reports, report_paths(staged, {}))
            manifest = {"is_sweep": "workload_points" in params or any(params.get(axis + "_values") for axis in AXES),
                        "points": index, "point_count": len(index), "counts": totals}
            if settled is not None:
                deployment = "deploy_llm_d_pd"
                manifest["failed_points"] = failed_points
                manifest["deployment"] = settled[deployment]["output"]
                for filename in ("deployment.json", "probe.log"):
                    archive.write(Path("inputs") / deployment / filename, f"deployment/{filename}")
            content = json.dumps(manifest, indent=2) + "\n"
            archive.writestr("sweep.json", content)
        (staged / "sweep.json").write_text(content)
        (staged / "dashboard.json").write_text(json.dumps({"points": dashboard}, separators=(",", ":")))
        for path in staged.iterdir():
            path.replace(export / path.name)
    result = {"pass": True, "point_count": len(index), **totals, **names}
    if settled is not None:
        result["failed_points"] = failed_points
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("reports", type=Path, nargs="?")
    source.add_argument("--workflow", action="store_true", help="verify every planned benchmark task")
    source.add_argument("--check-result", action="store_true", help="check the collected suite's failure count")
    parser.add_argument("--allow-partial", action="store_true", help="export completed reports even if a point failed")
    parser.add_argument("--csv-output", help="CSV path relative to the report directory")
    parser.add_argument("--html-output", help="HTML path relative to the report directory")
    parser.add_argument("--export", type=Path, help="stage verified files for a parent workflow")
    args = parser.parse_args()
    if args.check_result:
        inputs = json.loads(Path(os.environ["CRUCIBLE_INPUTS_FILE"]).read_text())
        result = inputs["verify"]
        failed = result["failed_points"]
        print(json.dumps({"pass": failed == 0, "note": f"{failed} of {result['point_count']} workload points failed"}))
        return
    if args.workflow:
        if args.export is None:
            parser.error("--workflow requires --export")
        inputs = json.loads(Path(os.environ["CRUCIBLE_INPUTS_FILE"]).read_text())
        print(json.dumps(export_sweep(args.export, inputs["params"], settled=inputs if args.allow_partial else None)))
        return
    params = {key: value for key, value in vars(args).items() if key.endswith("_output") and value is not None}
    reports = report_paths(args.reports, params)
    counts = report_counts(reports)
    passed = counts["successful"] > 0
    names = {f"{kind}_output": str(path.relative_to(args.reports)) for kind, path in reports.items()}
    if passed and args.export is not None:
        names = json.loads((args.reports / "outputs.json").read_text())
        copy_reports(reports, report_paths(args.export, {}))
    print(json.dumps({"pass": passed, **counts, **names}))
    if not passed:
        sys.exit("GuideLLM recorded zero successful requests")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        sys.exit(str(error))
