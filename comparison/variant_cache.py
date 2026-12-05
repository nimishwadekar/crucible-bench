"""Look up and publish verified P/D image variants using Quay manifest metadata."""

import base64
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import sys
import tomllib
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
CONTEXT = ROOT / "building-blocks/pd-variant-build/image"
INDEX_TYPE = "application/vnd.oci.image.index.v1+json"
IMAGE_TYPES = ("application/vnd.oci.image.manifest.v1+json", "application/vnd.docker.distribution.manifest.v2+json")
RECORD = "io.crucible.pd-variant.verification"
CACHE_VERSION = 1
IDENTITY_FIELDS = ("base_image", "nixl_repo", "nixl_commit", "ucx_repo", "ucx_commit")
VERIFIED_FIELDS = ("nixl_version", "ucx_version", "ucx_info", "ucx_load_path")
DIGEST = r"sha256:[0-9a-f]{64}"


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def cache_identity(context=CONTEXT):
    files = {path.relative_to(context).as_posix(): digest(path.read_bytes())
             for path in context.rglob("*") if path.is_file()}
    if "Dockerfile" not in files:
        raise ValueError("Variant build context has no Dockerfile")
    machine = platform.machine().lower()
    architecture = {"x86_64": "amd64", "aarch64": "arm64"}.get(machine, machine)
    return {"version": CACHE_VERSION, "context": digest(encode(files)),
            "platform": {"os": "linux", "architecture": architecture}}


def cache_tag(build, identity):
    key = digest(encode({**identity, **{field: build[field] for field in IDENTITY_FIELDS}}))
    base = build["base_image"].rsplit("@sha256:", 1)[1][:8]
    nixl = build["nixl_commit"][:8]
    ucx = build["ucx_commit"][:8]
    return f"pd-v{identity['version']}-base-{base}-nixl-{nixl}-ucx-{ucx}-{key.removeprefix('sha256:')}"


def auth_entry(path, repository):
    if path is None:
        return ""
    entries = json.loads(path.read_text())["auths"]
    for key in (repository, f"https://{repository}", "quay.io", "https://quay.io"):
        if key not in entries:
            continue
        entry = entries[key]
        auth = entry.get("auth")
        if not auth and isinstance(entry.get("username"), str) and isinstance(entry.get("password"), str):
            auth = base64.b64encode(f"{entry['username']}:{entry['password']}".encode()).decode()
        if not isinstance(auth, str) or not re.fullmatch(r"[A-Za-z0-9+/]+={0,2}", auth):
            raise ValueError("Quay binding needs an inline Docker authfile credential")
        return auth
    return ""


class Quay:
    def __init__(self, repository, pull=None, push=None):
        if not re.fullmatch(r"quay\.io/[a-z0-9][a-z0-9_.-]*/[a-z0-9][a-z0-9_.-]*", repository):
            raise ValueError("The variant cache needs a Quay namespace and repository")
        self.repository = repository
        self.name = repository.removeprefix("quay.io/")
        self.pull = pull
        self.push = push
        self.tokens = {}

    def request(self, path, accept, data=None):
        write = data is not None
        if write not in self.tokens:
            auth = auth_entry(self.push if write else self.pull, self.repository)
            if write and not auth:
                raise RuntimeError("Bind a Quay credential with write access as registry-push")
            query = urlencode({"service": "quay.io", "scope": f"repository:{self.name}:" + ("pull,push" if write else "pull")})
            request = Request(f"https://quay.io/v2/auth?{query}")
            if auth:
                request.add_unredirected_header("Authorization", "Basic " + auth)
            with urlopen(request, timeout=30) as response:
                token = json.load(response).get("token")
            if not token:
                raise RuntimeError("Quay did not return a registry access token")
            self.tokens[write] = token
        headers = {"Accept": accept}
        if write:
            headers["Content-Type"] = INDEX_TYPE
        request = Request(f"https://quay.io/v2/{self.name}/{path}", data=data, headers=headers,
                          method="PUT" if write else "GET")
        request.add_unredirected_header("Authorization", "Bearer " + self.tokens[write])
        try:
            with urlopen(request, timeout=30) as response:
                content = response.read(8 * 1024 * 1024 + 1)
                if len(content) > 8 * 1024 * 1024:
                    raise ValueError("Quay returned oversized image metadata")
                return content, response.headers
        except HTTPError as error:
            if not write and error.code == 404:
                return None
            raise RuntimeError(f"Quay {'publish' if write else 'lookup'} failed for {path} (HTTP {error.code})") from error

    def manifest(self, reference):
        result = self.request(f"manifests/{reference}", ", ".join((INDEX_TYPE, *IMAGE_TYPES)))
        if result is None:
            return None
        raw, headers = result
        computed = digest(raw)
        if headers.get("Docker-Content-Digest", computed) != computed or (
            reference.startswith("sha256:") and reference != computed
        ):
            raise ValueError(f"Quay manifest digest mismatch for {reference}")
        return raw, headers.get("Content-Type", "").split(";", 1)[0]

    def lookup(self, build, identity):
        tag = cache_tag(build, identity)
        result = self.manifest(tag)
        if result is None:
            return None
        raw, media_type = result
        try:
            index = json.loads(raw)
            metadata = json.loads(index["annotations"][RECORD])
            descriptor, = index["manifests"]
            image = descriptor["digest"]
            if (media_type != INDEX_TYPE or metadata["tag"] != tag or metadata["digest"] != image
                    or not re.fullmatch(DIGEST, image) or descriptor["platform"] != identity["platform"]
                    or any(not isinstance(metadata[field], str) or not metadata[field] for field in VERIFIED_FIELDS)):
                raise ValueError("metadata does not match the requested variant")
        except (KeyError, TypeError, ValueError) as error:
            print(f"Cache metadata for {tag} was rejected: {error}", file=sys.stderr)
            return None

        manifest = self.manifest(image)
        if manifest is None:
            return None
        image_bytes, image_type = manifest
        if image_type not in IMAGE_TYPES or image_type != descriptor.get("mediaType") or len(image_bytes) != descriptor.get("size"):
            print(f"Cache image descriptor for {tag} does not match the registry manifest", file=sys.stderr)
            return None
        return {**build, **{field: metadata[field] for field in VERIFIED_FIELDS},
                "image": f"{self.repository}@{image}", "cache": "hit", "cache_tag": tag}

    def publish(self, build, identity, verified):
        if any(verified[field] != build[field] for field in ("base_image", "nixl_commit", "ucx_commit")):
            raise ValueError("Verified image provenance differs from the cache key inputs")
        repository, image = verified["image"].split("@", 1)
        if repository != self.repository or not re.fullmatch(DIGEST, image):
            raise ValueError("Verified image is outside the configured Quay cache repository")
        manifest = self.manifest(image)
        if manifest is None:
            raise ValueError(f"Verified image {image} is missing from Quay")
        raw, media_type = manifest
        if media_type not in IMAGE_TYPES:
            raise ValueError(f"Expected a single-platform Buildit image, got {media_type}")
        config_digest = json.loads(raw)["config"]["digest"]
        if not re.fullmatch(DIGEST, config_digest):
            raise ValueError("Verified image has an invalid config digest")
        config_blob = self.request(f"blobs/{config_digest}", "application/octet-stream")
        if config_blob is None or digest(config_blob[0]) != config_digest:
            raise ValueError("Verified image config is absent or failed its digest check")
        config = json.loads(config_blob[0])
        if any(config.get(key) != value for key, value in identity["platform"].items()):
            raise ValueError("Verified image platform does not match the cache key")
        tag = cache_tag(build, identity)
        metadata = {"tag": tag, "digest": image, **{field: verified[field] for field in VERIFIED_FIELDS}}
        index = {"schemaVersion": 2, "mediaType": INDEX_TYPE, "annotations": {RECORD: encode(metadata).decode()},
                 "manifests": [{"mediaType": media_type, "digest": image, "size": len(raw), "platform": identity["platform"]}]}
        self.request(f"manifests/{tag}", INDEX_TYPE, data=encode(index))
        return tag


def registry():
    manifest = tomllib.loads((ROOT / "crucible.toml").read_text())
    secrets = {secret["name"]: Path(secret["path"]) for secret in manifest["secret"]}
    return Quay(manifest["buildit"]["push_repo"], pull=secrets["registry-auth"],
                push=secrets[manifest["buildit"]["push_secret"]])


def lookup_variants(builds, quay, identity):
    hits, missing = {}, []
    for key, build in builds.items():
        hit = quay.lookup(build, identity)
        if hit is None:
            missing.append(key)
            print(f"{key}: cache miss {cache_tag(build, identity)}", file=sys.stderr)
        else:
            hits[key] = hit
            print(f"{key}: cache hit {hit['cache_tag']} -> {hit['image']}", file=sys.stderr)
    return {"hits": hits, "missing_build_ids": missing}


if __name__ == "__main__":
    try:
        plan = json.loads(Path("inputs/plan_configs/experiment-plan.json").read_text())
        result = lookup_variants(plan["builds"], registry(), cache_identity())
        Path("cache-lookup.json").write_bytes(encode(result))
        print(json.dumps(result))
    except (KeyError, OSError, RuntimeError, ValueError) as error:
        sys.exit(str(error))
