#!/usr/bin/env python3
"""Verify the two GuideLLM v0.8.1 reports from a single concurrency profile."""

import argparse
import csv
import json
from pathlib import Path
import sys

from report_files import copy_reports, report_paths


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", type=Path)
    parser.add_argument("--csv-output", help="CSV path relative to the report directory")
    parser.add_argument("--html-output", help="HTML path relative to the report directory")
    parser.add_argument("--export", type=Path, help="stage verified files for a parent workflow")
    args = parser.parse_args()
    params = {key: value for key, value in vars(args).items() if key.endswith("_output") and value is not None}
    reports = report_paths(args.reports, params)
    with reports["csv"].open(newline="") as source:
        rows = list(csv.reader(source))
    if len(rows) < 4 or any(len(row) != len(rows[0]) for row in rows):
        sys.exit("GuideLLM CSV has an incomplete header or benchmark row")
    columns = list(zip(rows[0], rows[1]))
    try:
        counts = {
            status: int(rows[-1][columns.index(("Request Counts", status.capitalize()))])
            for status in ("successful", "incomplete", "errored")
        }
    except ValueError as error:
        sys.exit(f"GuideLLM CSV is missing a valid request count: {error}")
    html = reports["html"].read_bytes().lower().strip()
    if b"<html" not in html or not html.endswith(b"</html>"):
        sys.exit("GuideLLM HTML is missing or incomplete")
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
