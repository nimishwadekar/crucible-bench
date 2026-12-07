"""Validate comparison inputs and resolve each distinct source build."""

import hashlib
import json
import os
from pathlib import Path
import re
import sys
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen


from deploy import MAX_MODEL_LEN
from plan import resolve_commit
from preflight import ENGINE_IMAGE, check_workload_context, model_server_settings, worker_environment
from sweep import points


MAX_EXPERIMENTS = 8
DEFAULT_REFS = {"nixl": "v1.4.1", "ucx": "v1.22.0"}
MANIFEST_TYPES = ", ".join((
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.docker.distribution.manifest.v2+json",
))


def pin_image(image):
    if not re.fullmatch(ENGINE_IMAGE, image):
        raise ValueError("vllm_base_image must include a registry and a tag or SHA-256 digest")
    if "@sha256:" in image:
        return image
    repository, tag = image.rsplit(":", 1)
    host, path = repository.split("/", 1)
    if host == "docker.io":
        host = "registry-1.docker.io"
        if "/" not in path:
            path = "library/" + path
    request = Request(f"https://{host}/v2/{path}/manifests/{tag}", headers={"Accept": MANIFEST_TYPES})
    try:
        response = urlopen(request, timeout=30)
    except HTTPError as error:
        challenge = error.headers.get("WWW-Authenticate", "")
        if error.code != 401 or not challenge.lower().startswith("bearer "):
            raise RuntimeError(f"Could not resolve the public base image {image} (HTTP {error.code})") from None
        fields = dict(re.findall(r'(\w+)="([^"]+)"', challenge))
        realm = urlsplit(fields.pop("realm", ""))
        if realm.scheme != "https" or not realm.hostname or realm.username or realm.password:
            raise ValueError(f"Unsupported registry authentication challenge for {image}") from None
        fields.setdefault("scope", f"repository:{path}:pull")
        query = "&".join(filter(None, (realm.query, urlencode(fields))))
        with urlopen(realm._replace(query=query).geturl(), timeout=30) as token_response:
            token_json = json.load(token_response)
        token = token_json.get("token") or token_json.get("access_token")
        if not token:
            raise RuntimeError(f"Registry did not return an anonymous pull token for {image}")
        request.add_header("Authorization", f"Bearer {token}")
        response = urlopen(request, timeout=30)
    with response:
        manifest = response.read(8 * 1024 * 1024 + 1)
        if len(manifest) > 8 * 1024 * 1024 or not manifest:
            raise ValueError(f"Invalid registry manifest size for {image}")
        digest = "sha256:" + hashlib.sha256(manifest).hexdigest()
        if response.headers.get("Docker-Content-Digest", digest) != digest:
            raise ValueError(f"Registry manifest digest mismatch for {image}")
    return f"{repository}@{digest}"


def make_plan(params):
    workloads = list(points(params))
    check_workload_context(workloads, params.get("max_model_len", MAX_MODEL_LEN))
    fallback_memory = params.get("recovery_memory_limit_gib", 0)
    if fallback_memory and fallback_memory <= model_server_settings(params).get("memory_limit_gib", 12):
        raise ValueError("recovery_memory_limit_gib must exceed the original worker memory limit")
    requested = params["experiment_configs"]
    if not isinstance(requested, list) or not 1 <= len(requested) <= MAX_EXPERIMENTS:
        raise ValueError(f"experiment_configs must be a JSON array of 1 to {MAX_EXPERIMENTS} configs")

    experiments = []
    names = set()
    repos = {component: params[f"{component}_repo"] for component in DEFAULT_REFS}
    for number, entry in enumerate(requested, 1):
        if not isinstance(entry, dict) or entry.keys() - {"name", "nixl_ref", "ucx_ref", "kv_transfer_env"}:
            raise ValueError(f"Experiment {number} accepts name, nixl_ref, ucx_ref, and kv_transfer_env")
        name = entry.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,47}", name):
            raise ValueError(f"Experiment {number} needs a lowercase name using letters, digits, or hyphens")
        if name in names:
            raise ValueError(f"Duplicate experiment name {name!r}")
        names.add(name)
        for field in ("nixl_ref", "ucx_ref"):
            if field in entry and (not isinstance(entry[field], str) or not entry[field].strip()):
                raise ValueError(f"{name}: {field} must be a nonempty Git ref")
        try:
            environment = worker_environment({"kv_transfer_env": json.dumps(entry.get("kv_transfer_env", {}))},
                                             params["transport"])
        except ValueError as error:
            raise ValueError(f"{name}: {error}") from error
        refs = {component: entry.get(f"{component}_ref", default)
                for component, default in DEFAULT_REFS.items()} if entry.keys() & {"nixl_ref", "ucx_ref"} else {}
        experiments.append({"name": name, "refs": refs, "worker_env": environment})

    base = pin_image(params["vllm_base_image"])
    resolutions = {}
    builds = {}
    for experiment in experiments:
        experiment["build"] = None
        if not experiment["refs"]:
            continue
        sources = {}
        for component, ref in experiment["refs"].items():
            lookup = (component, ref)
            if lookup not in resolutions:
                try:
                    resolutions[lookup] = resolve_commit(repos[component], ref)
                except (ValueError, RuntimeError, OSError) as error:
                    raise ValueError(f'{experiment["name"]}: could not resolve {component} ref {ref!r}: {error}') from error
            _, _, commit = resolutions[lookup]
            if not commit:
                raise ValueError(f'{experiment["name"]}: no commit found for {component} ref {ref!r}')
            sources.update({f"{component}_repo": repos[component], f"{component}_ref": ref,
                            f"{component}_commit": commit})
        key = tuple(sources[f"{component}_commit"] for component in DEFAULT_REFS)
        if key not in builds:
            config = f"image-{len(builds) + 1}"
            builds[key] = {"config": config, "base_image": base, **sources}
        experiment["build"] = builds[key]["config"]

    return {"base_image": base, "experiments": experiments, "workloads": workloads,
            "builds": {build["config"]: build for build in builds.values()}}


if __name__ == "__main__":
    try:
        inputs = json.loads(Path(os.environ["CRUCIBLE_INPUTS_FILE"]).read_text())
        plan = make_plan(inputs["params"])
        Path("experiment-plan.json").write_text(json.dumps(plan, indent=2) + "\n")
        print(json.dumps({"build_ids": list(plan["builds"]), "base_image": plan["base_image"],
                          "experiment_ids": [case["name"] for case in plan["experiments"]]}))
    except (KeyError, OSError, RuntimeError, ValueError) as error:
        sys.exit(str(error))
