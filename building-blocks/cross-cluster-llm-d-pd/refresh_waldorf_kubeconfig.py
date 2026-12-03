import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tomllib
from urllib.parse import quote, urlsplit


PACK = Path(__file__).resolve().parent
EXPORTER = PACK.parent / "cross-cluster-pod-deploy" / "smoke.py"
SECRET_PATH = "/var/run/crucible-target/kubeconfig"


def controller_settings():
    config_home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    override = os.environ.get("CONTROLLER_CONFIG")
    path = Path(override) if override else config_home / "crux" / "config.toml"
    config = tomllib.loads(path.read_text()) if override or path.exists() else {}
    url = (os.environ.get("CONTROLLER_URL") or config.get("url") or "http://127.0.0.1:8870").rstrip("/")
    token = os.environ.get("CONTROLLER_API_TOKEN") or config.get("api_token")
    server = urlsplit(url)
    local_http = server.scheme == "http" and server.hostname in {"localhost", "127.0.0.1", "::1"}
    if (not server.hostname or server.username is not None or server.query or server.fragment
            or (server.scheme != "https" and not local_http)):
        raise ValueError("Configure crux with an HTTPS controller URL or a loopback HTTP URL")
    if not token or not re.fullmatch(r"[A-Za-z0-9._~+/=-]+", token):
        raise ValueError("Configure a Crucible API token with crux before refreshing the secret")
    return url, token


def controller_request(url, token, path, *, value=None):
    # Read credentials through curl's config stdin. Curl uses the workstation's trust store.
    lines = ["header = " + json.dumps(f"Authorization: Bearer {token}")]
    if value is not None:
        lines.append('header = "Content-Type: application/json"')
        body = json.dumps({"value": value}, ensure_ascii=False)
        lines.append("data-binary = " + json.dumps(body, ensure_ascii=False))
    result = subprocess.run(
        ["curl", "--disable", "--config", "-", "--silent", "--show-error", "--fail",
         "--max-time", "30", url + path],
        input="\n".join(lines) + "\n", capture_output=True, text=True, timeout=35,
    )
    if result.returncode:
        # Response bodies may refer to the submitted value. Report only curl's error.
        raise RuntimeError(f"Crucible request {path} failed. {result.stderr.strip()}")
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        raise RuntimeError(f"Crucible returned an invalid response for {path}") from None


def bound_secret_path(url, token, draft, name):
    secrets = controller_request(url, token, "/api/secrets")
    matches = [secret for secret in secrets if secret["name"] == name]
    if len(matches) != 1 or matches[0]["kind"] != "kubeconfig" or matches[0]["mode"] != "managed":
        raise RuntimeError(f"Expected one managed kubeconfig secret named {name}. Follow the one-time draft setup")
    path = "/api/secrets/" + quote(matches[0]["id"], safe="")
    detail = controller_request(url, token, path)
    wanted = {
        "scope_kind": "playbook",
        "scope_id": draft,
        "declared_name": "target-kubeconfig",
        "projection_kind": "file",
        "projection": SECRET_PATH,
    }
    bindings = detail["bindings"]
    if len(bindings) != 1 or any(bindings[0].get(key) != value for key, value in wanted.items()):
        raise RuntimeError(f"Bind {name} as target-kubeconfig solely on draft {draft} before rotating it")
    return path


def refresh_waldorf(kubeconfig, namespace):
    print("Refreshing the Waldorf OIDC token", file=sys.stderr, flush=True)
    result = subprocess.run(
        [sys.executable, str(EXPORTER), "--export-kubeconfig", str(kubeconfig),
         "--namespace", namespace, "--force-refresh"],
        stdout=subprocess.PIPE, text=True, timeout=130,
    )
    if result.returncode or not result.stdout:
        raise RuntimeError("Waldorf login failed. Sign in with kubectl and retry")
    prepared = result.stdout
    verification = subprocess.run(
        ["kubectl", "--kubeconfig", "/dev/stdin", "--request-timeout=10s", "auth", "whoami"],
        input=prepared, capture_output=True, text=True, timeout=20,
    )
    if verification.returncode:
        raise RuntimeError("Could not verify the refreshed credential with the Waldorf API")
    return prepared


def main():
    parser = argparse.ArgumentParser(description="Refresh the Waldorf kubeconfig bound to a Crucible draft")
    parser.add_argument("--draft", required=True, help="Existing Crucible draft ID")
    parser.add_argument("--namespace", required=True, help="Target namespace on Waldorf")
    parser.add_argument("--kubeconfig", type=Path, default=Path.home() / ".kube" / "config.waldorf",
                        help="Local Waldorf kubeconfig (defaults to ~/.kube/config.waldorf)")
    parser.add_argument("--secret-name", help="Defaults to <draft>-kubeconfig")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", args.draft):
        parser.error("--draft must be a lowercase slug")
    if not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", args.namespace):
        parser.error("--namespace must be a Kubernetes namespace name")
    kubeconfig = args.kubeconfig.expanduser()
    if not kubeconfig.is_file():
        parser.error(f"Waldorf kubeconfig file does not exist: {kubeconfig}")
    for executable in ("curl", "kubectl"):
        if shutil.which(executable) is None:
            parser.error(f"{executable} is required")

    url, token = controller_settings()
    name = args.secret_name or f"{args.draft}-kubeconfig"
    path = bound_secret_path(url, token, args.draft, name)
    credential = refresh_waldorf(kubeconfig, args.namespace)
    controller_request(url, token, path + "/rotate", value=credential)
    print(f"Refreshed {name} for draft {args.draft}")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyError, OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
        sys.exit(str(error))
