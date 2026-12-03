#!/usr/bin/env python3
"""Shared helpers for the UCX → NIXL → vLLM image build tasks."""

import json
import subprocess
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen


ROOT = Path.cwd()
RESULTS = ROOT / "results"
UPSTREAMS = {
    "ucx": "openucx/ucx",
    "nixl": "ai-dynamo/nixl",
    "vllm": "vllm-project/vllm",
}


def read_inputs() -> dict:
    import os

    return json.loads(Path(os.environ["CRUCIBLE_INPUTS_FILE"]).read_text())


def prepare_build_files(component: str) -> Path:
    directory = RESULTS / component
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "source.json").write_text('{"status":"not_resolved"}\n')
    (directory / "status.json").write_text('{"status":"not_started"}\n')
    (directory / "build.json").write_text('{"status":"not_pushed"}\n')
    (directory / "buildit.log").write_text("")
    return directory


def resolve_repo_ref(repo: str, ref: str, project: str) -> tuple[str, str, str]:
    """Validate an upstream/public fork and resolve a tag, branch, or SHA."""
    upstream = UPSTREAMS[project]
    parsed = urlparse(repo)
    parts = parsed.path.strip("/").removesuffix(".git").split("/")
    if (
        parsed.scheme != "https"
        or parsed.netloc != "github.com"
        or len(parts) != 2
        or parts[1].lower() != project
        or parsed.query
        or parsed.fragment
        or parsed.username
        or parsed.password
    ):
        raise ValueError(f"{project}_repo must be https://github.com/<owner>/{project}[.git]")

    repo_name = "/".join(parts)
    if repo_name.lower() != upstream:
        request = Request(
            f"https://api.github.com/repos/{repo_name}",
            headers={"Accept": "application/vnd.github+json", "User-Agent": "crucible-ucx-pack"},
        )
        try:
            with urlopen(request, timeout=20) as response:
                metadata = json.loads(response.read())
        except (HTTPError, URLError, TimeoutError) as error:
            raise RuntimeError(f"could not verify that {repo_name} is a public fork of {upstream}: {error}") from error
        parent = metadata.get("parent") or {}
        if not metadata.get("fork") or str(parent.get("full_name", "")).lower() != upstream:
            raise ValueError(f"{repo_name} is not a fork of {upstream}")

    if len(ref) == 40 and all(char in "0123456789abcdefABCDEF" for char in ref):
        commit = ref.lower()
        return "commit", commit, commit

    if ref.startswith("refs/tags/"):
        kind, name = "tag", ref.removeprefix("refs/tags/")
    elif ref.startswith("refs/heads/"):
        kind, name = "branch", ref.removeprefix("refs/heads/")
    else:
        kind, name = "", ref
    if not name or len(name) > 240:
        raise ValueError(f"invalid {project} tag/branch: {ref!r}")

    branch_ref = f"refs/heads/{name}"
    tag_ref = f"refs/tags/{name}"
    check_refs = [branch_ref] if kind == "branch" else [tag_ref] if kind == "tag" else [branch_ref, tag_ref]
    for candidate in check_refs:
        check = subprocess.run(
            ["git", "check-ref-format", candidate], capture_output=True, text=True, check=False
        )
        if check.returncode:
            raise ValueError(f"invalid {project} tag/branch: {ref!r}")

    query_refs = [branch_ref, tag_ref, f"{tag_ref}^{{}}"]
    if kind == "branch":
        query_refs = [branch_ref]
    elif kind == "tag":
        query_refs = [tag_ref, f"{tag_ref}^{{}}"]
    result = subprocess.run(
        ["git", "ls-remote", repo, *query_refs], capture_output=True, text=True, timeout=60, check=False
    )
    if result.returncode:
        raise RuntimeError(f"could not resolve {project} ref {ref!r}: {result.stderr.strip()}")
    refs = {}
    for line in result.stdout.splitlines():
        sha, remote_ref = line.split("\t", 1)
        refs[remote_ref] = sha
    branch_sha = refs.get(branch_ref)
    tag_sha = refs.get(f"{tag_ref}^{{}}") or refs.get(tag_ref)
    if not kind and branch_sha and tag_sha:
        raise ValueError(f"{ref!r} is both a tag and branch; qualify it with refs/tags/ or refs/heads/")
    if kind == "branch" or (not kind and branch_sha):
        resolved_kind, commit = "branch", branch_sha
    else:
        resolved_kind, commit = "tag", tag_sha
    if not commit:
        raise ValueError(f"no {project} tag or branch named {ref!r} in {repo}")
    return resolved_kind, name, commit


def build_and_push(
    *,
    component: str,
    context: str,
    build_args: dict[str, str],
    timeout_seconds: int = 3600,
) -> tuple[str, str]:
    """Build an image context with buildit, push it, and return (build_id, digest)."""
    directory = prepare_build_files(component)
    status_path = directory / "status.json"
    build_path = directory / "build.json"
    log_path = directory / "buildit.log"

    command = ["buildit", "build", "-c", context, "--timeout", str(timeout_seconds)]
    for key, value in build_args.items():
        command.extend(["--build-arg", f"{key}={value}"])
    with status_path.open("w") as stdout, log_path.open("w") as stderr:
        result = subprocess.run(command, stdout=stdout, stderr=stderr, check=False)

    try:
        status = json.loads(status_path.read_text())
    except (json.JSONDecodeError, OSError) as error:
        detail = f"buildit returned invalid status JSON: {error}"
        build_path.write_text(json.dumps({"status": "build_failed", "detail": detail}) + "\n")
        print(detail, file=sys.stderr)
        raise SystemExit(1) from error
    if result.returncode or status.get("status") != "succeeded":
        detail = status.get("log_tail") or status.get("error") or f"{component} image build failed"
        build_path.write_text(json.dumps({"status": "build_failed", "detail": str(detail)}) + "\n")
        print(str(detail)[-6000:], file=sys.stderr)
        if log_path.stat().st_size:
            print(log_path.read_text()[-2000:], file=sys.stderr)
        raise SystemExit(result.returncode or 1)

    build_id = status.get("build_id")
    if not isinstance(build_id, str) or not build_id:
        raise SystemExit(f"buildit returned no build_id for {component}")
    push = subprocess.run(
        ["buildit", "push", build_id], capture_output=True, text=True, check=False
    )
    build_path.write_text(push.stdout or "{}\n")
    if push.returncode:
        print(push.stderr[-4000:], file=sys.stderr)
        raise SystemExit(push.returncode)
    try:
        image = json.loads(push.stdout).get("image")
    except json.JSONDecodeError as error:
        raise SystemExit(f"buildit push returned invalid JSON: {error}") from error
    if not isinstance(image, str) or "@sha256:" not in image:
        raise SystemExit(f"buildit push returned no immutable image digest for {component}")
    return build_id, image

