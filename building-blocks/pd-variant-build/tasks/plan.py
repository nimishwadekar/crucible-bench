#!/usr/bin/env python3
"""Parse launch params into the per-variant config list the workflow fans out on."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys

MAX_VARIANTS = 8


def resolve_commit(repo: str, ref: str) -> tuple[str, str, str]:
    """Resolve a tag/branch/SHA to (kind, name, commit) with git ls-remote."""
    if re.fullmatch(r"[0-9a-fA-F]{40}", ref):
        return "commit", ref, ref.lower()
    if ref.startswith("refs/tags/"):
        kind, name = "tag", ref.removeprefix("refs/tags/")
    elif ref.startswith("refs/heads/"):
        kind, name = "branch", ref.removeprefix("refs/heads/")
    else:
        kind, name = "", ref
    if not name or len(name) > 240:
        raise ValueError(f"invalid ref: {ref!r}")
    branch = f"refs/heads/{name}"
    tag = f"refs/tags/{name}"
    for candidate in [branch, tag]:
        if subprocess.run(["git", "check-ref-format", candidate], capture_output=True).returncode:
            raise ValueError(f"invalid ref: {ref!r}")
    query = [branch] if kind == "branch" else [tag, f"{tag}^{{}}"] if kind == "tag" else [branch, tag, f"{tag}^{{}}"]
    result = subprocess.run(
        ["git", "ls-remote", repo, *query], capture_output=True, text=True, timeout=60
    )
    if result.returncode:
        raise RuntimeError(f"could not resolve {ref!r} in {repo}: {result.stderr.strip()}")
    refs = dict(line.split("\t", 1)[::-1] for line in result.stdout.splitlines() if "\t" in line)
    branch_sha = refs.get(branch)
    tag_sha = refs.get(f"{tag}^{{}}") or refs.get(tag)
    if not kind and branch_sha and tag_sha:
        raise ValueError(f"{ref!r} is both a tag and branch; qualify it with refs/tags/ or refs/heads/")
    if kind == "branch" or (not kind and branch_sha):
        return "branch", name, branch_sha
    if tag_sha:
        return "tag", name, tag_sha
    raise ValueError(f"no tag or branch named {ref!r} in {repo}")


def main() -> None:
    inputs = json.loads(Path(os.environ["CRUCIBLE_INPUTS_FILE"]).read_text())
    params = inputs["params"]
    base_image = params["vllm_base_image"]
    nixl_ref = params["nixl_ref"]
    ucx_refs = [ref.strip() for ref in params["ucx_refs"].split(",") if ref.strip()]
    if not ucx_refs:
        sys.exit("ucx_refs is empty; name at least one UCX tag, branch, or SHA")
    if len(ucx_refs) > MAX_VARIANTS:
        sys.exit(f"ucx_refs lists {len(ucx_refs)} variants; the workflow caps at {MAX_VARIANTS}")
    if len(set(ucx_refs)) != len(ucx_refs):
        sys.exit("ucx_refs contains duplicates")

    configs = []
    for ref in ucx_refs:
        kind, name, commit = resolve_commit(params["ucx_repo"], ref)
        config_id = f"ucx-{name}"
        if any(config["config"] == config_id for config in configs):
            sys.exit(f"config id {config_id!r} collides; use distinct UCX refs")
        configs.append(
            {
                "config": config_id,
                "ucx_ref": ref,
                "ucx_ref_kind": kind,
                "ucx_ref_name": name,
                "ucx_commit": commit,
            }
        )

    Path("results").mkdir(exist_ok=True)
    plan = {
        "base_image": base_image,
        "nixl_repo": params["nixl_repo"],
        "nixl_ref": nixl_ref,
        "ucx_repo": params["ucx_repo"],
        "configs": [c["config"] for c in configs],
        "config_details": {c["config"]: c for c in configs},
    }
    Path("results/plan.json").write_text(json.dumps(plan, indent=2) + "\n")
    print(json.dumps({"configs": plan["configs"], "config_details": plan["config_details"], "base_image": base_image, "nixl_ref": nixl_ref}))


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
        sys.exit(str(error))
