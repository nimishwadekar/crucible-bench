#!/usr/bin/env python3
"""Save a GuideLLM run's named reports or its complete sweep bundle."""

import argparse
import json
import os
from pathlib import Path
import shutil
import tempfile


def report_paths(root, fields):
    paths = {}
    for kind in ("csv", "html"):
        name = fields.get(f"{kind}_output", f"benchmarks.{kind}")
        if (not isinstance(name, str) or not name.endswith(f".{kind}") or "\\" in name
                or any(part in ("", ".", "..") for part in name.split("/"))):
            raise ValueError(f"{kind}_output must be a relative .{kind} file path: {name!r}")
        path = root / name
        if root.resolve() not in path.resolve().parents:
            raise ValueError(f"Report path leaves {root}: {name!r}")
        paths[kind] = path
    csv, html = (p.resolve() for p in paths.values())
    if csv == html or csv in html.parents or html in csv.parents:
        raise ValueError("The CSV and HTML destinations must be separate files")
    return paths


def copy_reports(sources, destinations):
    for kind, path in sources.items():
        if not path.is_file() or not path.stat().st_size:
            raise ValueError(f"Missing or empty {kind} report: {path}")
    for kind, path in destinations.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=path.parent) as temp:
            staged = Path(temp) / "report"
            shutil.copyfile(sources[kind], staged)
            staged.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument("--task", "--call", dest="task", help="upstream benchmark result or playbook call task")
    where.add_argument("--source", type=Path, help="directory containing benchmarks.csv and benchmarks.html")
    parser.add_argument("--output-dir", type=Path, default=Path("."))
    parser.add_argument("--csv-output", help="override the returned CSV destination")
    parser.add_argument("--html-output", help="override the returned HTML destination")
    args = parser.parse_args()
    fields = {}
    source = args.source
    if args.task:
        inputs = json.loads(Path(os.environ["CRUCIBLE_INPUTS_FILE"]).read_text())
        fields = dict(inputs[args.task])
        source = Path("inputs") / args.task / "exports"
    elif (source / "outputs.json").is_file():
        fields = json.loads((source / "outputs.json").read_text())
    manifest = source / "sweep.json"
    if manifest.is_file() and json.loads(manifest.read_text())["is_sweep"]:
        if args.csv_output or args.html_output:
            parser.error("Set sweep report names with the workflow's csv_output and html_output parameters")
        files = {"index": manifest, "bundle": source / "sweep.zip"}
        destinations = {key: args.output_dir / path.name for key, path in files.items()}
        copy_reports(files, destinations)
        print(json.dumps({key: str(path) for key, path in destinations.items()}))
        return
    for key in ("csv_output", "html_output"):
        if getattr(args, key) is not None:
            fields[key] = getattr(args, key)
    outputs = report_paths(args.output_dir, fields)
    copy_reports(report_paths(source, {}), outputs)
    print(json.dumps({f"{kind}_output": str(path) for kind, path in outputs.items()}))


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError) as error:
        raise SystemExit(str(error))
