#!/usr/bin/env python3
"""Verify one variant image: prove which UCX the NIXL plugin actually loads.

Runs a container of the pushed image through buildit run and checks three things:

1. ucx_info -v reports the UCX version we built (/usr/local is ours by construction);
2. import nixl works and reports the expected NIXL version;
3. the libucp mapped into a live python process comes from OUR build — either
   /usr/local/lib (external linkage) or the nixl package's vendored directory
   (wheel-bundled linkage) — and its version string matches the config's ref.

Check 3 is the one that makes the experiment honest: the stock nixl wheel bundles
its own UCX under hashed sonames, so a variant that silently kept the stock pair
would pass checks 1 and 2 and still be wrong.
"""

import json
import os
from pathlib import Path
import re
import subprocess
import sys

# The probe runs inside the variant image. It prints one JSON object.
# Creating a nixl agent instantiates the UCX backend (nixl's own README
# install check), which dlopens libplugin_UCX.so and libucp — only then
# do they appear in /proc/self/maps.
PROBE = r"""
import ctypes, json, os, subprocess

def probe():
    out = subprocess.run(["/usr/local/bin/ucx_info", "-v"], capture_output=True, text=True)
    ucx_info = next((line for line in out.stdout.splitlines() if "Library version:" in line), "")
    import nixl
    nixl_version = __import__("importlib.metadata", fromlist=["version"]).version("nixl-cu13")
    agent = nixl.nixl_agent("probe")   # instantiates the UCX backend
    mapped = None
    with open("/proc/self/maps") as maps:
        for line in maps:
            if "/libucp" in line and ".so" in line:
                mapped = line.rsplit(" ", 1)[-1].strip()
                break
    libucp_version = None
    if mapped:
        library = ctypes.CDLL(mapped, mode=os.RTLD_NOLOAD)
        version = library.ucp_get_version
        version.argtypes = [ctypes.POINTER(ctypes.c_uint)] * 3
        version.restype = None
        parts = [ctypes.c_uint() for _ in range(3)]
        version(*(ctypes.byref(part) for part in parts))
        libucp_version = ".".join(str(part.value) for part in parts)
    with open("/opt/pd-variant/BUILD_INFO.json") as source:
        build_info = json.load(source)
    # Buildit truncates long log lines. Keep the attestation compact and leave
    # the full compiler flags and source metadata in the image's BUILD_INFO.
    provenance = {key: build_info[key] for key in ("base_image", "ucx_commit", "nixl_commit") if key in build_info}
    print(json.dumps({
        "ucx_info": ucx_info,
        "nixl_version": nixl_version,
        "ucx_load_path": mapped,
        "libucp_version": libucp_version,
        "provenance": provenance,
    }, separators=(",", ":")))

probe()
"""


def buildit(*args: str) -> dict:
    proc = subprocess.run(["buildit", *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        reply = json.loads(proc.stdout)
    except ValueError:
        sys.exit(f"buildit {args[0]} returned invalid JSON (exit {proc.returncode}): {proc.stdout[-1500:]}")
    if proc.returncode or reply.get("timed_out"):
        sys.exit(f"buildit {args[0]} failed: {str(reply.get('log_tail') or reply)[-4000:]}")
    return reply


def main() -> None:
    if not os.environ.get("CRUCIBLE_BUILDIT_SOCKET"):
        sys.exit("The managed Buildit socket is missing. Launch the pack on Pirate.")

    inputs = json.loads(Path(os.environ["CRUCIBLE_INPUTS_FILE"]).read_text())
    item = inputs["item"]
    build = inputs["build_variant"]
    if build["status"] != "pass" or not build["output"]:
        sys.exit(f"build_variant[{item}] did not pass; nothing to verify")
    built = build["output"]
    build_id = built["build_id"]
    config = built["config"]
    ucx_ref = built["ucx_ref"]

    # Instances share the workspace; namespace every write under the config id.
    results = Path("results") / item
    results.mkdir(parents=True, exist_ok=True)
    # buildit run: a fresh container of the build, command as argv after --.
    # The probe rides inline (-c); workspace files are not visible in the container.
    run = buildit("run", build_id, "--timeout", "600", "--", "python3", "-c", PROBE)
    if run.get("exit") not in (None, 0):
        sys.exit(f"the probe exited {run.get('exit')}: {str(run.get('log_tail'))[-2000:]}")
    output = run.get("log_tail") or ""
    # buildit run prefixes log lines with "N:" line numbers; find the JSON
    # after the prefix (the probe's print is the last such line).
    lines = []
    for line in output.splitlines():
        stripped = line.strip()
        brace = stripped.find("{")
        if brace != -1 and stripped.endswith("}"):
            lines.append(stripped[brace:])
    if not lines:
        sys.exit(f"the probe printed no JSON; buildit run output: {output[-2000:]}")
    facts = json.loads(lines[-1])
    for field in ("base_image", "ucx_commit", "nixl_commit"):
        if field in built and facts["provenance"].get(field) != built[field]:
            sys.exit(f"Verified image's {field} does not match the requested build")

    ucx_load_path = facts.get("ucx_load_path") or ""
    if not ucx_load_path:
        sys.exit("no libucp is mapped after importing nixl; the UCX plugin did not load")
    ours = ucx_load_path.startswith("/usr/local/") or "/nixl" in ucx_load_path
    if not ours:
        sys.exit(f"libucp loaded from {ucx_load_path!r}, which is neither /usr/local nor the nixl package")

    expected = re.fullmatch(r"(?:refs/tags/)?v?(\d+\.\d+\.\d+)", ucx_ref)
    found = facts.get("libucp_version") or ""
    if not found:
        sys.exit("Could not read the loaded UCX library's version")
    if expected and expected.group(1) != found:
        sys.exit(f"loaded UCX {found} but the config built {expected.group(1)} (ref {ucx_ref})")

    record = {
        "config": config,
        "ucx_ref": ucx_ref,
        "image": built["image"],
        "ucx_info": facts.get("ucx_info"),
        "ucx_version": found,
        "nixl_version": facts.get("nixl_version"),
        "ucx_load_path": ucx_load_path,
    }
    versions_md = (
        f"# {config}\n\n"
        f"- image: `{built['image']}`\n"
        f"- ucx_ref: `{ucx_ref}`\n"
        f"- ucx_info: `{facts.get('ucx_info')}`\n"
        f"- loaded libucp: `{ucx_load_path}` (version {found or 'unknown'})\n"
        f"- nixl: `{facts.get('nixl_version')}`\n"
    )
    (results / "verify.json").write_text(json.dumps(record, indent=2) + "\n")
    (results / "VERSIONS.md").write_text(versions_md)
    # The declared fixed paths: last writer's copy; per-instance files are the evidence.
    if sys.argv[1:] == ["--comparison"]:
        from variant_cache import cache_identity, registry

        verified = {**built, **record, "cache": "built", "cache_tag": ""}
        plan = json.loads(Path("inputs/plan_configs/experiment-plan.json").read_text())
        try:
            verified["cache_tag"] = registry().publish(plan["builds"][item], cache_identity(), verified)
        except (KeyError, OSError, RuntimeError, ValueError) as error:
            print(f"{item}: the verified image is available, but its cache tag could not be published: {error}",
                  file=sys.stderr)
        print(json.dumps(verified))
    else:
        Path("results/verify.json").write_text(json.dumps(record, indent=2) + "\n")
        Path("results/VERSIONS.md").write_text(versions_md)
        print(json.dumps({k: record[k] for k in ("config", "ucx_version", "nixl_version", "ucx_load_path")}))


if __name__ == "__main__":
    try:
        main()
    except (KeyError, RuntimeError, ValueError) as error:
        sys.exit(str(error))
