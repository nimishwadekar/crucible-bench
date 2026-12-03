"""Expand the workflow's ordered ISL, OSL and MC axes."""

from itertools import product


AXES = ("isl", "osl", "mc")


def points(params):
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
