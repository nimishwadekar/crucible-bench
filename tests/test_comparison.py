"""Exercise experiment planning, serial cleanup, and partial report export."""

from contextlib import chdir
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / path) for path in (
    "comparison", "building-blocks/cross-cluster-llm-d-pd",
    "building-blocks/guidellm-benchmark/tasks", "building-blocks/pd-variant-build/tasks",
)]

from plan_experiments import make_plan
from report_experiments import export_report
from run_experiments import run_case, write_json
from variant_cache import INDEX_TYPE, IMAGE_TYPES, RECORD, Quay, cache_identity, cache_tag, digest, encode, lookup_variants


BASE = "docker.io/vllm/vllm-openai@sha256:" + "a" * 64
BUILT = "quay.io/rajjoshi/crucible-pd-bench@sha256:" + "b" * 64
PARAMS = {
    "vllm_base_image": BASE, "nixl_repo": "nixl", "ucx_repo": "ucx", "transport": "rdma",
    "workload_points": ["256:64:1", "256:64:4"], "seconds": 20,
    "target_namespace": "test", "ready_timeout_minutes": 1, "llm_d_version": "v1.0.0",
}
EXPERIMENTS = [
    {"name": "stock"},
    {"name": "rebuilt", "ucx_ref": "v1.22.0"},
    {"name": "tuned", "ucx_ref": "v1.22.0", "kv_transfer_env": {"UCX_RNDV_THRESH": "8192"}},
]


class ComparisonTest(unittest.TestCase):
    def test_long_workload_respects_configured_context_before_image_resolution(self):
        params = {**PARAMS, "experiment_configs": [{"name": "stock"}], "workload_points": ["32768:128:32"]}
        with self.assertRaisesRegex(ValueError, "4096-token"):
            make_plan(params)
        plan = make_plan({**params, "max_model_len": 131072})
        self.assertEqual(plan["workloads"], [{"isl": 32768, "osl": 128, "mc": 32}])
        self.assertEqual(plan["builds"], {})

    def test_validation_and_build_deduplication(self):
        with patch("plan_experiments.resolve_commit", side_effect=lambda repo, ref: (
            "tag", ref, ("1" if repo == "ucx" else "2") * 40,
        )) as resolve:
            plan = make_plan({**PARAMS, "experiment_configs": EXPERIMENTS})
        self.assertEqual(resolve.call_count, 2)
        self.assertEqual([case["build"] for case in plan["experiments"]], [None, "image-1", "image-1"])
        self.assertEqual(plan["experiments"][2]["worker_env"]["UCX_RNDV_THRESH"], "8192")
        self.assertEqual(plan["builds"]["image-1"]["nixl_commit"], "2" * 40)
        for entry, message in (
            ({"name": "stock"}, "Duplicate experiment name"),
            ({"name": "../escape"}, "lowercase name"),
            ({"name": "transport", "kv_transfer_env": {"UCX_TLS": "tcp,cuda_copy"}}, "must select rdma"),
        ):
            with self.subTest(entry=entry), self.assertRaisesRegex(ValueError, message):
                make_plan({**PARAMS, "experiment_configs": [EXPERIMENTS[0], entry]})

    def test_suite_uploads_reports_after_point_and_build_failures(self):
        self.exercise_suite(cleanup_fails=False)

    def test_suite_stops_launching_releases_if_cleanup_is_unconfirmed(self):
        self.exercise_suite(cleanup_fails=True)

    def test_suite_deploys_cached_image_without_build_output(self):
        self.exercise_suite(cleanup_fails=False, use_cache=True)

    def test_cache_key_uses_pinned_build_inputs(self):
        build = {"base_image": BASE, "nixl_commit": "1" * 40, "ucx_commit": "2" * 40,
                 "nixl_repo": "nixl", "ucx_repo": "ucx"}
        with tempfile.TemporaryDirectory() as directory:
            recipe = Path(directory) / "Dockerfile"
            recipe.write_text("FROM foo\n")
            identity = cache_identity(recipe.parent)
            key = cache_tag(build, identity)
            self.assertRegex(key, r"^pd-v1-base-aaaaaaaa-nixl-11111111-ucx-22222222-[0-9a-f]{64}$")
            self.assertEqual(key, cache_tag({**build, "ucx_ref": "release-alias", "config": "another-experiment"}, identity))
            self.assertNotEqual(key, cache_tag({**build, "nixl_commit": "3" * 40}, identity))
            recipe.write_text("FROM bar\n")
            self.assertNotEqual(key, cache_tag(build, cache_identity(recipe.parent)))

    def test_cache_requires_matching_metadata_and_a_reachable_image(self):
        builds = {"image-1": {"base_image": BASE, "nixl_commit": "1" * 40, "ucx_commit": "2" * 40,
                              "nixl_repo": "nixl", "ucx_repo": "ucx"}}
        identity = cache_identity()
        tag = cache_tag(builds["image-1"], identity)
        image = b'{"schemaVersion":2}'
        metadata = {"tag": tag, "digest": digest(image), "nixl_version": "1.4.1",
                    "ucx_version": "1.22.0", "ucx_info": "# Library version: 1.22.0",
                    "ucx_load_path": "/usr/local/lib/libucp.so"}
        index = {"annotations": {RECORD: encode(metadata).decode()}, "manifests": [{
            "digest": digest(image), "size": len(image), "mediaType": IMAGE_TYPES[0], "platform": identity["platform"],
        }]}
        quay = Quay("quay.io/test/pd-variants")
        references = {tag: (encode(index), INDEX_TYPE), digest(image): (image, IMAGE_TYPES[0])}
        with patch.object(quay, "manifest", side_effect=references.get) as get:
            result = lookup_variants(builds, quay, identity)
            self.assertEqual(result["missing_build_ids"], [])
            self.assertEqual(result["hits"]["image-1"]["image"], f"quay.io/test/pd-variants@{digest(image)}")
            self.assertEqual([call.args[0] for call in get.call_args_list], [tag, digest(image)])
            del references[digest(image)]
            self.assertEqual(lookup_variants(builds, quay, identity)["missing_build_ids"], ["image-1"])
            index["annotations"][RECORD] = encode({**metadata, "tag": "another-config"}).decode()
            references[tag] = (encode(index), INDEX_TYPE)
            self.assertIsNone(quay.lookup(builds["image-1"], identity))

    def exercise_suite(self, cleanup_fails, use_cache=False):
        events = []

        def install(_directory, _version, namespace, release, config, _timeout):
            events.append(f"deploy:{release}")
            write_json(Path("deployment.json"), config)
            return {"namespace": namespace}

        def benchmark(_params, number, *, deployment, evidence):
            release = evidence["release"]
            events.append(f"{release}:{number}")
            if number == 1 and release == "stock":
                raise RuntimeError("A deliberate point failure")
            reports = Path("reports")
            reports.mkdir()
            workload = {"point": number, "isl": 256, "osl": 64, "mc": 1 if number == 1 else 4, "seconds": 20}
            write_json(reports / "point.json", workload)
            (reports / "benchmarks.csv").write_text(
                "Request Counts,Request Counts,Request Counts\nSuccessful,Incomplete,Errored\n,,\n2,0,0\n")
            (reports / "benchmarks.html").write_text("<html>report</html>")
            write_json(reports / "benchmarks.json", {"benchmarks": [{}, {}]})

        def cleanup(_namespace, config):
            release = json.loads(config.read_text())["release"]
            events.append(f"cleanup:{release}")
            if cleanup_fails:
                raise RuntimeError("cleanup denied")
            write_json(Path("cleanup.json"), {"status": "removed"})

        experiments = [EXPERIMENTS[0], {"name": "unbuilt", "nixl_ref": "experimental"}, EXPERIMENTS[1]]
        with patch("plan_experiments.resolve_commit", side_effect=lambda repo, ref: (
            "tag", ref, ("2" if ref == "experimental" else "1") * 40,
        )):
            plan = make_plan({**PARAMS, "experiment_configs": experiments})
        with tempfile.TemporaryDirectory() as temporary, chdir(temporary):
            for directory, filename, content in (
                ("plan_configs", "experiment-plan.json", plan),
                ("check_deployment_config", "deployment-config.json", {}),
            ):
                path = Path("inputs") / directory
                path.mkdir(parents=True)
                write_json(path / filename, content)
            with (
                patch("run_experiments.experiment_config",
                      side_effect=lambda _, image, env: {"release": "stock" if image == BASE else "rebuilt"}),
                patch("run_experiments.deploy", side_effect=install),
                patch("run_experiments.run_point", side_effect=benchmark),
                patch("run_experiments.cleanup", side_effect=cleanup),
            ):
                inputs = {"params": PARAMS, "verify_variant": {"per_instance": {
                    "image-1": {"status": "fail", "note": "Compiler failed"},
                }}}
                if use_cache:
                    inputs["lookup_variant_cache"] = {"output": {"hits": {"image-2": {"image": BUILT, "cache": "hit"}}}}
                else:
                    inputs["verify_variant"]["per_instance"]["image-2"] = {"status": "pass", "output": {"image": BUILT}}
                for case in plan["experiments"]:
                    request = {**inputs, "item": case["name"]}
                    if cleanup_fails:
                        with self.assertRaisesRegex(RuntimeError, "(?:cleanup|removed)"):
                            run_case(request)
                    else:
                        self.assertEqual(run_case(request), {"experiment": case["name"]})
            report = export_report(plan, PARAMS["seconds"], Path("exports"))
            self.assertEqual(events[:4], ["deploy:stock", "stock:1", "stock:2", "cleanup:stock"])
            self.assertEqual(report["point_count"], 6)
            with ZipFile("exports/sweep.zip") as archive:
                manifest = json.loads(archive.read("sweep.json"))
                self.assertIn("experiments/stock/points/0002/benchmarks.json", archive.namelist())
                if cleanup_fails:
                    self.assertEqual(len(events), 4)
                    self.assertEqual([case["status"] for case in manifest["experiments"]],
                                     ["cleanup_unconfirmed", "not_run", "not_run"])
                else:
                    self.assertEqual(events[4:], ["deploy:rebuilt", "rebuilt:1", "rebuilt:2", "cleanup:rebuilt"])
                    self.assertEqual([case["status"] for case in manifest["experiments"]],
                                     ["partial", "build_failed", "passed"])
                    self.assertEqual(manifest["experiments"][1]["reason"], "Compiler failed")
                    self.assertEqual(report["failed_points"], 3)
                    if use_cache:
                        self.assertEqual(manifest["experiments"][2]["transfer_stack"]["cache"], "hit")
