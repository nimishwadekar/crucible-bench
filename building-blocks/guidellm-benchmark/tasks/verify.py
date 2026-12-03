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


def export_sweep(export, params):
    index = []
    totals = {"successful": 0, "incomplete": 0, "errored": 0}
    names = {f"{kind}_output": path.as_posix() for kind, path in report_paths(Path("."), params).items()}
    export.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=export) as temp:
        staged = Path(temp)
        with ZipFile(staged / "sweep.zip", "w", compression=ZIP_DEFLATED, compresslevel=1,
                     strict_timestamps=False) as archive:
            for number, expected in enumerate(points(params), 1):
                task = "bench" if number == 1 else f"bench_{number}"
                directory = Path("inputs") / task / "reports"
                reports = report_paths(directory, {})
                try:
                    meta = json.loads((directory / "point.json").read_text())
                    if any(meta[k] != v for k, v in {**expected, "point": number, "seconds": params["seconds"]}.items()):
                        raise ValueError("recorded workload differs from the requested point")
                    counts = report_counts(reports)
                    if counts["successful"] < 1:
                        raise ValueError("GuideLLM recorded zero successful requests")
                    raw = directory / "benchmarks.json"
                    with raw.open() as stream:
                        benchmarks = json.load(stream)["benchmarks"]
                    if not isinstance(benchmarks, list) or not benchmarks:
                        raise ValueError("GuideLLM JSON contains no benchmarks")
                    del benchmarks
                except (KeyError, TypeError, OSError, ValueError) as error:
                    raise ValueError(f"{task}, point {number} {expected}: {error}") from error
                prefix = f"points/{number:04d}"
                members = {kind: f"{prefix}/reports/{names[kind + '_output']}" for kind in reports}
                members["json"] = f"{prefix}/benchmarks.json"
                for kind, path in {**reports, "json": raw}.items():
                    archive.write(path, members[kind])
                index.append({**meta, "task": task, "counts": counts, "files": members})
                for key in totals:
                    totals[key] += counts[key]
                if number == 1:
                    copy_reports(reports, report_paths(staged, {}))
            manifest = {"is_sweep": any(params.get(axis + "_values") for axis in AXES),
                        "points": index, "point_count": len(index), "counts": totals}
            content = json.dumps(manifest, indent=2) + "\n"
            archive.writestr("sweep.json", content)
        (staged / "sweep.json").write_text(content)
        for path in staged.iterdir():
            path.replace(export / path.name)
    return {"pass": True, "point_count": len(index), **totals, **names}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("reports", type=Path, nargs="?")
    source.add_argument("--workflow", action="store_true", help="verify every planned benchmark task")
    parser.add_argument("--csv-output", help="CSV path relative to the report directory")
    parser.add_argument("--html-output", help="HTML path relative to the report directory")
    parser.add_argument("--export", type=Path, help="stage verified files for a parent workflow")
    args = parser.parse_args()
    if args.workflow:
        if args.export is None:
            parser.error("--workflow requires --export")
        inputs = json.loads(Path(os.environ["CRUCIBLE_INPUTS_FILE"]).read_text())
        print(json.dumps(export_sweep(args.export, inputs["params"])))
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
