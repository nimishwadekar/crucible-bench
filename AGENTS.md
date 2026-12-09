# Contributing to Crucible Bench

Crucible Bench compares KV-cache transfer configurations for disaggregated prefill and decode (P/D) serving. The root Crucible pack resolves vLLM images, deploys llm-d, runs GuideLLM workloads, and exports the comparison. See the [project README](README.md) for launch inputs, secret bindings, and report examples.

## Where to make changes

| Path | Responsibility |
| --- | --- |
| [`workflow.star`](workflow.star) and [`crucible.toml`](crucible.toml) | Root pack task graph, launch parameters, workspace files, and secret bindings. |
| [`comparison/`](comparison/) | Experiment planning, verified image cache, deployment and benchmark orchestration, retries, and report exports. |
| [`building-blocks/`](building-blocks/) | Standalone packs. The root pack reuses scripts from `cross-cluster-llm-d-pd`, `guidellm-benchmark`, and `pd-variant-build`. Each pack has its own manifest and workflow. |
| [`ui/guidellm.js`](ui/guidellm.js) | Root comparison Report pane. The standalone GuideLLM pack has its own [`ui/guidellm.js`](building-blocks/guidellm-benchmark/ui/guidellm.js). |
| [`tests/`](tests/) | Python tests for comparison and benchmark tasks, plus Node tests for both dashboards. |

## Local verification

Run the tests from the repository root with Python 3.11 or newer and a Node.js version with `node:test`. The suites use standard-library test runners and run without cluster credentials, a GPU, or container builds.

```sh
python3 -B -m unittest discover -s tests -p 'test_*.py'
node --test tests/guidellm-dashboard.test.mjs
```

For manifest or Starlark changes, use the Crucible CLI to validate the manifest syntax and compile the graph with representative parameters. `benchmark-test` is a placeholder for local compilation.

```sh
crucible check --parse-only --manifest crucible.toml
crucible plan compile-workflow --file workflow.star \
  --param target_namespace=benchmark-test \
  --param 'experiment_configs=[{"name":"stock"}]'
```

For a full manifest check, run `crucible check --manifest crucible.toml` in a scratch copy of the pack because it can create a `workspace/` directory. Passing `--manifest` to `compile-workflow` also writes to that manifest. When changing a standalone pack, use its manifest, workflow, and required parameters. See the [Crucible setup and workflow guide](crucible-docs/Crucible_%20from%20zero%20to%20workflow.md) for CLI setup, draft previews, and debugging.

## Workflow and report contracts

- When adding or moving a task script, check `workspace.inject` and the task's `PYTHONPATH`. Command tasks read inputs from `CRUCIBLE_INPUTS_FILE`, print declared scalar results as a JSON object on the last non-empty stdout line, and send progress to stderr. Downstream tasks read declared files under `inputs/<task>/<path>`.
- Keep comparisons reproducible by preserving experiment order and workload order, including repeated points. Preserve verified image digests and check cache identity when changing variant build inputs.
- Keep cleanup scoped to resources owned by the run. Confirm Job cleanup before retrying a point and release cleanup before starting another experiment. The epilogue retries release cleanup if needed.
- When changing report data, check the exporter, `emits_files` paths, dashboard consumers, and tests together. Preserve original GuideLLM reports and keep prior attempts available alongside the retained measurements. Update the relevant README when launch inputs or published artifacts change.

## Live validation

Live runs can create Kubernetes Jobs and Helm releases, use GPUs, and publish images. Use a Crucible draft and an authorized target namespace. Keep kubeconfigs, registry credentials, and Hugging Face tokens in Crucible secret bindings and out of commits and logs. For a basic end-to-end check, use a stock-only comparison with one small workload point, then check the reports and cleanup artifact. Include the local checks and any live run ID in the pull request.
