"""Exercise experiment planning, serial cleanup, and partial report export."""

from contextlib import chdir, contextmanager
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
from run_experiments import run_case, run_workloads, write_json
from variant_cache import INDEX_TYPE, IMAGE_TYPES, RECORD, Quay, cache_identity, cache_tag, digest, encode, lookup_variants


BASE = "docker.io/vllm/vllm-openai@sha256:" + "a" * 64
BUILT = "quay.io/rajjoshi/crucible-pd-bench@sha256:" + "b" * 64
PARAMS = {
    "vllm_base_image": BASE, "nixl_repo": "nixl", "ucx_repo": "ucx", "transport": "rdma",
    "workload_points": ["256:64:1", "256:64:4:30"], "seconds": 20,
    "target_namespace": "test", "ready_timeout_minutes": 1, "llm_d_version": "v1.0.0", "point_retries": 0,
}
EXPERIMENTS = [
    {"name": "stock"},
    {"name": "rebuilt", "ucx_ref": "v1.22.0"},
    {"name": "tuned", "ucx_ref": "v1.22.0", "kv_transfer_env": {"UCX_RNDV_THRESH": "8192"}},
]


class ComparisonTest(unittest.TestCase):
    @staticmethod
    def write_report(duration, *, completed, incomplete):
        reports = Path("reports")
        reports.mkdir()
        write_json(reports / "point.json", {"point": 1, "isl": 256, "osl": 64, "mc": 1, "seconds": duration})
        (reports / "benchmarks.csv").write_text(
            "Request Counts,Request Counts,Request Counts\nSuccessful,Incomplete,Errored\n,,\n"
            f"{completed},{incomplete},0\n")
        (reports / "benchmarks.html").write_text("<html>report</html>")
        write_json(reports / "benchmarks.json", {"benchmarks": [{}]})

    def test_retries_zero_completions_with_a_longer_window_and_preserves_attempt(self):
        params = {**PARAMS, "point_retries": 1, "recovery_seconds": 180, "workload_points": ["256:64:1"],
                  "experiment_configs": [EXPERIMENTS[0]]}
        plan = make_plan(params)
        durations = []

        def benchmark(_params, _number, *, deployment, evidence, duration_override):
            durations.append(duration_override)
            self.write_report(duration_override, completed=int(duration_override == 180), incomplete=1)

        with tempfile.TemporaryDirectory() as temporary, chdir(temporary):
            directory = Path("experiment-results/stock/attempt-0001")
            directory.mkdir(parents=True)
            with (
                chdir(directory),
                patch("run_experiments.run_point", side_effect=benchmark),
                patch("run_experiments.wait_for_recovery") as wait,
                patch("run_experiments.collect_point_diagnostics"),
            ):
                run_workloads(params, plan["workloads"], {"namespace": "test", "release": "stock"}, {}, Path("."))
                wait.assert_called_once()
                write_json(Path("experiment.json"), {"name": "stock", "status": "measured"})
            self.assertEqual(durations, [20, 180])
            self.assertEqual(export_report(plan, params["seconds"], Path("exports"))["failed_points"], 0)
            with ZipFile("exports/sweep.zip") as archive:
                final, = json.loads(archive.read("sweep.json"))["experiments"][0]["points"]
                self.assertEqual((final["attempt"], final["requested_seconds"], final["seconds"]), (2, 20, 180))
                discarded, = final["previous_attempts"]
                self.assertEqual(discarded["counts"], {"successful": 0, "incomplete": 1, "errored": 0})
                self.assertIn(discarded["files"]["json"], archive.namelist())

    def test_job_cleanup_must_be_confirmed_before_retrying(self):
        def benchmark(*_, **_options):
            write_json(Path("benchmark-job.json"), {"job": "guidellm-" + "a" * 16})
            raise RuntimeError("GuideLLM report collection timed out")

        with (
            tempfile.TemporaryDirectory() as temporary,
            chdir(temporary),
            patch("run_experiments.run_point", side_effect=benchmark) as run_point,
            patch("run_experiments.target_context", return_value=("context", "host")),
            patch("run_experiments.output", side_effect=RuntimeError("Job delete timed out")),
            patch("run_experiments.wait_for_recovery") as wait,
        ):
            with self.assertRaisesRegex(RuntimeError, "Job delete timed out"):
                run_workloads({**PARAMS, "point_retries": 1}, [{"isl": 256, "osl": 64, "mc": 1}],
                              {"namespace": "test", "release": "stock"}, {}, Path(temporary))
            run_point.assert_called_once()
            wait.assert_not_called()
            self.assertTrue(Path("points/0001/benchmark-job.json").is_file())

    def test_redeploys_after_confirmed_oom_and_keeps_the_original_attempt(self):
        params = {**PARAMS, "workload_points": ["256:64:1"], "experiment_configs": [EXPERIMENTS[0]],
                  "recovery_memory_limit_gib": 320, "model_server": '{"memory_limit_gib":64}'}
        with self.assertRaisesRegex(ValueError, "must exceed"):
            make_plan({**params, "recovery_memory_limit_gib": 64})
        plan = make_plan(params)
        history = []

        def install(_scratch, _version, namespace, release, config, _timeout):
            history.append(("deploy", config["modelServer"]["memory_limit_gib"]))
            write_json(Path("deployment.json"), config)
            return {"namespace": namespace, "release": release}

        @contextmanager
        def watch(_scratch, _deployment, enabled):
            self.assertTrue(enabled)
            yield Path("worker-terminations.txt")

        def benchmark(_params, _number, *, deployment, evidence, duration_override):
            if evidence["modelServer"]["memory_limit_gib"] == 64:
                Path("worker-terminations.txt").write_text("decode-worker||OOMKilled\n")
                self.write_report(duration_override, completed=0, incomplete=1)
            else:
                self.write_report(duration_override, completed=1, incomplete=1)

        def cleanup(_namespace, config):
            history.append(("cleanup", json.loads(config.read_text())["modelServer"]["memory_limit_gib"]))
            write_json(Path("cleanup.json"), {"status": "removed"})

        with tempfile.TemporaryDirectory() as temporary, chdir(temporary):
            for task, filename, data in (
                ("plan_configs", "experiment-plan.json", plan),
                ("check_deployment_config", "deployment-config.json", {"modelServer": {"memory_limit_gib": 64}}),
            ):
                directory = Path("inputs") / task
                directory.mkdir(parents=True)
                write_json(directory / filename, data)
            with (
                patch("run_experiments.experiment_config", side_effect=lambda config, *_: {**config, "release": "test"}),
                patch("run_experiments.deploy", side_effect=install),
                patch("run_experiments.watch_worker_terminations", side_effect=watch),
                patch("run_experiments.run_point", side_effect=benchmark),
                patch("run_experiments.cleanup", side_effect=cleanup),
                patch("run_experiments.collect_point_diagnostics"),
            ):
                run_case({"params": params, "verify_variant": {}, "item": "stock"})
            self.assertEqual(history, [("deploy", 64), ("cleanup", 64), ("deploy", 320), ("cleanup", 320)])
            self.assertEqual(export_report(plan, params["seconds"], Path("exports"))["failed_experiments"], 0)
            with ZipFile("exports/sweep.zip") as archive:
                final, = json.loads(archive.read("sweep.json"))["experiments"]
                self.assertEqual(final["memory_limit_gib"], 320)
                discarded, = final["previous_attempts"]
                self.assertEqual((discarded["status"], discarded["memory_limit_gib"]), ("oom", 64))
                self.assertIn(f'{discarded["path"]}/points/0001/worker-terminations.txt', archive.namelist())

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
            return {"namespace": namespace, "release": release}

        def benchmark(_params, number, *, deployment, evidence, duration_override):
            release = evidence["release"]
            events.append(f"{release}:{number}")
            if number == 1 and release == "stock":
                raise RuntimeError("A deliberate point failure")
            reports = Path("reports")
            reports.mkdir()
            workload = {"point": number, "isl": 256, "osl": 64, "mc": 1 if number == 1 else 4,
                        "seconds": 20 if number == 1 else 30}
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
                patch("run_experiments.collect_point_diagnostics") as diagnostic,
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
                diagnostic.assert_called_once()
                self.assertEqual(diagnostic.call_args.args[1:], ({"namespace": "test", "release": "stock"}, 1))
            report = export_report(plan, PARAMS["seconds"], Path("exports"))
            self.assertEqual(events[:4], ["deploy:stock", "stock:1", "stock:2", "cleanup:stock"])
            self.assertEqual(report["point_count"], 6)
            with ZipFile("exports/sweep.zip") as archive:
                manifest = json.loads(archive.read("sweep.json"))
                self.assertEqual([point["seconds"] for point in manifest["experiments"][0]["points"]], [20, 30])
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
