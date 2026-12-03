# Cross-cluster llm-d prefill/decode deployment

Crucible runs this playbook on `pirate`. The command task connects to the target Kubernetes API using the same kubeconfig binding as [cross-cluster-pod-deploy](../cross-cluster-pod-deploy/README.md). It installs an llm-d router and a `DisaggregatedSet` in an existing namespace. The set runs `Qwen/Qwen3-0.6B` with one NVIDIA GPU for prefill, one for decode, and NIXL over TCP for KV transfer.

The `llm_d_version` input selects a local recipe and its upstream dependencies. The `v1.0.0` recipe pulls the published `llm-d-router-standalone` chart from GHCR and checks its content digest. The repo owns the router values and worker templates under [`releases/v1.0.0`](releases/v1.0.0). The worker image, sidecar image, and model revision are pinned there. Add a recipe directory and a launch choice together when adding another release. [Upstream v1.0.0 P/D guide](https://github.com/llm-d/llm-d/blob/v1.0.0/guides/pd-disaggregation/README.md)

## Target prerequisites

- An existing namespace on Waldorf with two schedulable `nvidia.com/gpu` devices and drivers compatible with the pinned vLLM image.
- The LeaderWorkerSet controller with `disaggregatedset.x-k8s.io/v1` enabled and `inference.networking.k8s.io/v1` for `InferencePool`. The tagged upstream guide uses LeaderWorkerSet `1.0.0` and Gateway API Inference Extension `v1.6.2`.
- HTTPS from the Crucible loop pod to the target API, `get.helm.sh`, `dl.k8s.io` and its download redirect, and GHCR and its chart blob endpoint. Target nodes need access to the public image registries and the public Hugging Face model files. Cluster networking must allow the router and verification Job to reach both roles and allow pod-to-pod NIXL traffic.
- A target identity with the namespaced permissions checked in [`deploy.py`](deploy.py). Helm needs access to its release Secrets and the serving resources, including the router Roles and RoleBindings. The identity must be able to grant the permissions in those Roles. The router and workers are namespaced, with an internal service and standalone Envoy.

## Create and launch a draft

| Input | Value |
| --- | --- |
| `target_namespace` | Existing target namespace. It must match the namespace in the exported kubeconfig. |
| `release_name` | Unique Helm release name in that namespace. Use a lowercase DNS label of up to 40 characters starting with a letter. |
| `llm_d_version` | Defaults to `v1.0.0`, the supported recipe. |
| `target-kubeconfig` | Crucible secret of kind `kubeconfig` mounted at `/var/run/crucible-target/kubeconfig`. |

From the repository root, choose a draft ID and the target namespace, then push the pack.

```sh
export PD_DRAFT="yourname-cross-cluster-llm-d-pd"
export PD_NAMESPACE="your-test-namespace"
export PD_RELEASE="llm-d-pd-test"
export PD_KUBECONFIG="$HOME/.kube/config.waldorf"
set -o pipefail

crux draft-create "$PD_DRAFT" --description "Cross-cluster llm-d prefill/decode deployment"
crux draft-push "$PD_DRAFT" building-blocks/cross-cluster-llm-d-pd --base-version 1
crux draft-preview "$PD_DRAFT"
```

For a new draft, register a dedicated kubeconfig secret and bind it once. Existing drafts with this binding can skip to the refresh command.

```sh
kubectl --kubeconfig "$PD_KUBECONFIG" -n "$PD_NAMESPACE" auth can-i create disaggregatedsets.disaggregatedset.x-k8s.io
python3 building-blocks/cross-cluster-pod-deploy/smoke.py --export-kubeconfig "$PD_KUBECONFIG" \
  --namespace "$PD_NAMESPACE" | crux secret-create "${PD_DRAFT}-kubeconfig" --kind kubeconfig

export PD_SECRET_ID="<kubeconfig-secret-id>"
crux secret-bind "$PD_SECRET_ID" --playbook "$PD_DRAFT" \
  --declared-name target-kubeconfig --file /var/run/crucible-target/kubeconfig
```

## Refresh the Waldorf kubeconfig

Run the local refresh script before each launch. It uses Python 3.11+, `curl`, `kubectl`, and the `kubectl oidc-login` plugin. It verifies the refreshed credential with Waldorf and updates the draft’s existing secret. The OIDC plugin can open a browser if your login session has expired.

```sh
python3 building-blocks/cross-cluster-llm-d-pd/refresh_waldorf_kubeconfig.py \
  --draft "$PD_DRAFT" --namespace "$PD_NAMESPACE" \
  --kubeconfig "$PD_KUBECONFIG"
```

The refresh script uses the same controller URL and API token configuration as `crux`. `--kubeconfig` defaults to `~/.kube/config.waldorf`, and `--secret-name` defaults to `${PD_DRAFT}-kubeconfig`. Use a separate draft and secret for each target namespace.

## Launch the workflow

After the refresh succeeds, launch the draft from Crucible or with `crux`.

```sh
crux draft-launch "$PD_DRAFT" --max-cost 0.10 --max-time 40m \
  --params "$(jq -cn --arg namespace "$PD_NAMESPACE" --arg release "$PD_RELEASE" \
    '{target_namespace: $namespace, release_name: $release}')"
```

The run waits for the router and both workers, then sends a completion request from a temporary CPU Job. `probe.log` records the completion token count, the prefill request delta, and the decode remote KV token delta. All three must be positive. The task result reports the release, model, version, namespace, and service address. The probe Job is removed after its logs are collected. On failure, look at the task log, `probe.log`, and `diagnostics.log` for the failing stage and cleanup status. [Upstream P/D verification](https://github.com/llm-d/llm-d/blob/v1.0.0/guides/pd-disaggregation/README.md#3-verify-pd-disaggregation)

## Use or remove the retained deployment

The successful release keeps using two GPUs until uninstalled. To reach the internal service from your workstation, forward its HTTP port and use the OpenAI-compatible endpoint at `http://localhost:8080/v1/completions` with model `Qwen/Qwen3-0.6B`.

```sh
kubectl --kubeconfig "$PD_KUBECONFIG" -n "$PD_NAMESPACE" \
  port-forward "service/${PD_RELEASE}-epp" 8080:80
```

When the experiment is done, uninstall and check that the release’s pods are gone. After a hard interruption or an API outage, check `helm status` for the same release and use this cleanup command if it belongs to the interrupted run.

```sh
helm --kubeconfig "$PD_KUBECONFIG" -n "$PD_NAMESPACE" \
  uninstall "$PD_RELEASE" --cascade foreground --wait --timeout 3m
kubectl --kubeconfig "$PD_KUBECONFIG" -n "$PD_NAMESPACE" \
  get pods -l "app.kubernetes.io/instance=${PD_RELEASE},llm-d.ai/role"
```
