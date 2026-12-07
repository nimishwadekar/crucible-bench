"""Read explicit workloads or expand the standalone benchmark's sweep axes."""

from itertools import product
import json
import os
from pathlib import Path
import re
import sys


AXES = ("isl", "osl", "mc")


def points(params):
    if "workload_points" in params:
        values = params["workload_points"]
        if not isinstance(values, list) or not values:
            raise ValueError("Supply at least one workload point in ISL:OSL:MC format")
        workloads = []
        for number, value in enumerate(values, 1):
            if not isinstance(value, str) or not re.fullmatch(r"[0-9]+:[0-9]+:[0-9]+(?::[0-9]+)?", value.strip()):
                raise ValueError(f"Workload point {number} must be ISL:OSL:MC[:SECONDS] with positive integers")
            counts = tuple(map(int, value.split(":")))
            if min(counts) < 1:
                raise ValueError(f"Workload point {number} must use positive ISL, OSL, MC, and duration values")
            workloads.append(dict(zip((*AXES, "seconds"), counts)))
        yield from workloads
        return

    axes = []
    for key in AXES:
        values = params.get(key + "_values", [])
        if not isinstance(values, list):
            raise ValueError(f"{key}_values must be a list of positive integers")
        axis = []
        for value in values or [params[key]]:
            text = str(value)
            if not text.isascii() or not text.isdecimal() or int(text) < 1:
                raise ValueError(f"Invalid {key} value {value!r}: expected a positive integer")
            axis.append(int(text))
        axes.append(axis)
    for combination in product(*axes):
        yield dict(zip(AXES, combination))


if __name__ == "__main__":
    try:
        params = json.loads(Path(os.environ["CRUCIBLE_INPUTS_FILE"]).read_text())["params"]
        Path("workloads.json").write_text(json.dumps(list(points(params)), indent=2) + "\n")
        print("{}")
    except (OSError, ValueError) as error:
        sys.exit(str(error))
