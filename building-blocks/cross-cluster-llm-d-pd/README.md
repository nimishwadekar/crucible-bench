# Cross-cluster llm-d prefill/decode deployment

Crucible runs this deployment building block on `pirate` and installs llm-d into an existing namespace on the target cluster. A successful run returns the in-cluster HTTP endpoint and served model for a downstream benchmark and leaves the Helm release running. [Cross-cluster pod deploy](../cross-cluster-pod-deploy/README.md)

The root comparison pack reuses these deployment tasks for each image and transfer configuration, runs the GuideLLM suite in the target namespace, and tears down each release after report collection. [Run a comparison](../../README.md#run-a-comparison)

At runtime, `llm_d_version` selects the upstream NVIDIA vLLM P/D guide by Git tag. The workflow downloads its `DisaggregatedSet`, ServiceAccount, router values, and release sidecar reference, then pulls the router chart version declared by that guide from GHCR. Crucible applies the per-role TP and replica counts, model and image, credentials, placement, and discovered RDMA resource to those files before Helm installs them as one release. `deployment.json` records the source tag, file hashes, router chart digest, and sidecar image. [Upstream v1.0.0 P/D guide](https://github.com/llm-d/llm-d/blob/v1.0.0/guides/pd-disaggregation/README.md)

Waldorf runs with `RedHatAI/Meta-Llama-3.1-70B-Instruct-FP8`, two TP=1 prefill workers, and one TP=2 decode worker passed over both TCP and RDMA.

## Target prerequisites

- An existing target namespace with schedulable `nvidia.com/gpu` devices and drivers compatible with the selected vLLM image. Each single-node worker requests as many GPUs as its TP degree.
- The LeaderWorkerSet controller with the namespaced `disaggregatedset.x-k8s.io/v1` `DisaggregatedSet` API enabled and the namespaced `inference.networking.k8s.io/v1` `InferencePool` API from Gateway API Inference Extension. Target inspection checks that both APIs are served before RDMA discovery or release downloads. [Upstream installation prerequisites](https://github.com/llm-d/llm-d/blob/v1.0.0/guides/pd-disaggregation/README.md#prerequisites)
- HTTPS from the loop pod to the target API, Hugging Face, `raw.githubusercontent.com`, `get.helm.sh`, `dl.k8s.io` and its download redirect, and GHCR and its chart blob endpoint. Target nodes need access to the selected image registry and model files, and pod networking must allow router, probe, and NIXL traffic.
- A target identity with the namespaced permissions checked in [`deploy.py`](deploy.py) and credentials valid throughout the readiness wait. Automatic RDMA discovery uses node metadata and `NicClusterPolicy` when readable. The router uses an internal Service. RDMA deployments request `IPC_LOCK` on model containers for memory registration. [llm-d RDMA configuration](https://github.com/llm-d/llm-d/blob/main/docs/infrastructure/rdma/README.md)

## Create and launch a draft

| Input | Value |
| --- | --- |
| `target_cluster` | Optional cluster name for run records, such as `waldorf`. Bind a Crucible `kubeconfig` secret as `target-kubeconfig` to select the actual cluster. |
| `target_namespace` | Existing target namespace. It must match the namespace in the exported kubeconfig. |
| `release_name` | Helm release name in the target namespace. Defaults to `crucible-pd-bench`. Choose a unique lowercase DNS label starting with a letter. The pack accepts up to 40 characters, and target controllers can impose shorter limits for generated worker names. |
| `llm_d_version` | Upstream tag in `vX.Y.Z` form. Defaults to `v1.0.0`. The tag must publish the NVIDIA vLLM P/D guide and router chart. |
| `model` | Hugging Face model ID. Defaults to `Qwen/Qwen3-0.6B`. Bind a Crucible `opaque` secret containing a Hugging Face read token as `hf-token`. |
| `model_revision` | Optional Hugging Face branch, tag, or commit SHA. With no revision specified, `Qwen/Qwen3-0.6B` uses commit `c1899de289a04d12100db370d81485cdf75e47ca`. For other models, the workflow resolves the default branch to a commit. |
| `vllm_image` | Registry-qualified image for both worker roles. Defaults to `docker.io/vllm/vllm-openai:v0.30.0`. Workers resolve tagged images at startup. Supply a digest to use the same build across benchmark runs. For an authenticated registry, bind a Crucible `registry_authfile` secret with Docker registry credentials as `registry-auth`. |
| `prefill_replicas` | Number of prefill workers. Defaults to 1. |
| `prefill_tp` | GPUs per prefill worker. Defaults to TP=1. |
| `decode_replicas` | Number of decode workers. Defaults to 1. |
| `decode_tp` | GPUs per decode worker. Defaults to TP=1. |
| `transport` | Defaults to `rdma` with automatic device discovery. Select `tcp` for a target without RDMA. |
| `separate_nodes` | Requires prefill and decode to run on different Kubernetes nodes by default for both transports. Turn off to allow both roles on the same node during cluster contention. |
| `kueue_queue` | Optional existing Kueue LocalQueue in the target namespace. Requires Kueue's DisaggregatedSet integration. Leave empty to use the target cluster's default admission behavior. |
| `ready_timeout_minutes` | Time to wait for admission, scheduling, and readiness after installing the release. Defaults to 30 minutes and accepts 1 to 300. |
| `node_selector`, `kv_transfer_env` | JSON objects of required node labels and UCX/NIXL environment overrides for KV cache transfer. Both default to `{}`. The transport check constrains `UCX_TLS` to the requested network and retains verification logging. |
| `target-kubeconfig` | Crucible secret of kind `kubeconfig` mounted at `/var/run/crucible-target/kubeconfig`. |
| `registry-auth` | Bind an existing Crucible `registry_authfile` secret from your account. The workflow creates the image pull Secret in the target namespace. For a public image, bind an authfile containing `{"auths":{}}`. |
| `hf-token` | Crucible `opaque` secret containing a read token with access to the selected model. Bind `disabled` for public models when no token is needed. |

Crucible requires bindings for all three declared secrets. Use broker-only visibility for these credentials. The discovery sandbox receives the cluster inventory and has no access to the bindings. Worker credentials are stored in target Secrets owned by the release’s `DisaggregatedSet` and referenced by name from the Helm manifests.

From the repository root, choose a draft ID and the target namespace, then push the pack.

```sh
export PD_DRAFT="yourname-cross-cluster-llm-d-pd"
export PD_TARGET_CLUSTER="waldorf"
export PD_NAMESPACE="your-test-namespace"
export PD_RELEASE="crucible-pd-bench"
export PD_KUBECONFIG="$HOME/.kube/config.waldorf"
set -o pipefail

crux draft-create "$PD_DRAFT" --description "Cross-cluster llm-d prefill/decode deployment"
crux draft-push "$PD_DRAFT" building-blocks/cross-cluster-llm-d-pd --base-version 1
crux draft-preview "$PD_DRAFT"
```

For a new draft, register and bind the target kubeconfig, Hugging Face token, and registry authfile. Reuse the existing bindings on later launches.

```sh
kubectl --kubeconfig "$PD_KUBECONFIG" -n "$PD_NAMESPACE" auth can-i create disaggregatedsets.disaggregatedset.x-k8s.io
python3 building-blocks/cross-cluster-pod-deploy/smoke.py --export-kubeconfig "$PD_KUBECONFIG" \
  --namespace "$PD_NAMESPACE" | crux secret-create "${PD_DRAFT}-kubeconfig" --kind kubeconfig

export PD_SECRET_ID="<kubeconfig-secret-id>"
crux secret-bind "$PD_SECRET_ID" --playbook "$PD_DRAFT" \
  --declared-name target-kubeconfig --file /var/run/crucible-target/kubeconfig

# For the default public model. Use your existing HF token secret for gated models.
printf '%s' 'disabled' | crux secret-create "${PD_DRAFT}-hf-token" --kind opaque
crux secret-bind "<hf-secret-id>" --playbook "$PD_DRAFT" \
  --declared-name hf-token --file /var/run/crucible-target/hf-token
```

Select your registry secret by its name in Crucible. For a public image, you can create a placeholder by piping `{"auths":{}}` into `crux secret-create <name> --kind registry-authfile`.

```sh
export PD_REGISTRY_SECRET="<name-of-existing-Crucible-registry-secret>"
PD_REGISTRY_ID="$(crux secrets --json | jq -er --arg name "$PD_REGISTRY_SECRET" '
  [.[] | select(.name == $name and .kind == "registry_authfile")]
  | if length == 1 then .[0].id else error("Expected one registry authfile named " + $name) end')"
crux secret-bind "$PD_REGISTRY_ID" --playbook "$PD_DRAFT" \
  --declared-name registry-auth --file /var/run/crucible-target/registry-auth.json
```

Registry authfiles use inline Docker auth entries. The pack copies only entries for the selected image's registry into the target Secret.

To authenticate Hugging Face downloads on later launches, rotate the bound `hf-token` secret using its ID from `crux secrets` and pass the new read token through stdin.

```sh
crux secret-rotate "<hf-secret-id>" < /path/to/hf-token.txt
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
crux draft-launch "$PD_DRAFT" --max-cost 0.10 --max-time 1h \
  --params "$(jq -cn --arg cluster "$PD_TARGET_CLUSTER" --arg namespace "$PD_NAMESPACE" --arg release "$PD_RELEASE" \
    '{target_cluster: $cluster, target_namespace: $namespace, release_name: $release}')"
```

## Scheduling and RDMA discovery

CoreWeave GPU nodes that advertise `rdma/ib` use one unit per worker. On other targets, the agent selects a device from node metadata or shared device configuration in `NicClusterPolicy`. The workflow records the request type and quantity. Shared RDMA device plugins use a Kubernetes extended resource with an integer quantity. The config check validates the P/D deployment config and confirms access to the model configuration on Hugging Face. The pack expects single-node TP workers and UCX KV transfer and sets a 4,096-token model context. A release with a different guide layout or worker structure fails before Helm installs it. [llm-d on CoreWeave](https://llm-d.ai/docs/dev/infrastructure/providers/coreweave) [Kubernetes device plugins](https://kubernetes.io/docs/concepts/extend-kubernetes/compute-storage-net/device-plugins/)

After `gather_cluster_info`, the `needs_rdma_discovery` decision runs the discovery agent on `yes`. On `no`, the workflow continues directly to `check_deployment_config`, which handles TCP and CoreWeave InfiniBand.

The workflow submits the release regardless of the current GPU capacity snapshot. The target cluster controls queue admission, scheduling, autoscaling, and any eviction of lower-priority pods. During the readiness window, the deploy task reports how many workers are created, scheduling-gated, and ready. Increase `--max-time` along with `ready_timeout_minutes` to give the workflow time for setup, verification, and rollback. The deploy task's time limit is the readiness window plus 18 minutes. [Kueue DisaggregatedSet integration](https://kueue.sigs.k8s.io/docs/tasks/run/disaggregatedset/) [Kubernetes pod preemption](https://kubernetes.io/docs/concepts/scheduling-eviction/pod-priority-preemption/)

## Verification and outputs

After the router and workers reach readiness, a temporary CPU Job in the target namespace reads each worker's metrics and sends a fresh `/v1/chat/completions` request to the EPP Service. The probe requires generated tokens, an increase in completed prefill requests, and an increase in the decoder's remote KV token counter. Use a model with a chat template for this probe. The workflow captures the Job's output in `probe.log` and removes the Job. [Upstream P/D verification](https://github.com/llm-d/llm-d/blob/v1.0.0/guides/pd-disaggregation/README.md#3-verify-pd-disaggregation) [vLLM chat templates](https://docs.vllm.ai/en/stable/serving/openai_compatible_server/#chat-template)

The default UCX settings are `rc,cuda_copy` for RDMA and `tcp,cuda_copy` for TCP. A passing run verifies KV transfer under the selected transport settings. `deployment.json` records the deployment config, worker nodes and image IDs, and the probe results under `transportEvidence`. It includes `observed_rma_lane` when the decoder logs contain a matching UCX lane. The successful Waldorf RDMA run recorded 1,076 remote KV tokens, with lane selection unobserved in the logs. For direct evidence of the selected GPU-memory transfer lane, add `{"UCX_PROTO_INFO":"y"}` to `kv_transfer_env` and inspect the decoder's protocol table. [llm-d transport verification](https://llm-d.ai/docs/dev/infrastructure/rdma#verify-the-selected-ucx-transport)

Use the task result's `service` and `model` as GuideLLM's endpoint and model inputs. If installation or verification fails after deployment starts, the workflow collects diagnostics and attempts to roll back the release. Check the task log for the failure and rollback status, and `probe.log` and `diagnostics.log` when available.

## Use or remove the retained deployment

The successful release keeps its GPUs until uninstalled. To reach the internal service from your workstation, forward its HTTP port and use the OpenAI-compatible endpoint at `http://localhost:8080/v1/chat/completions` with the served model reported by the task.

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
