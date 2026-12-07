"""Exercise the Waldorf submit task, pod command, report transfer and parent exports offline."""

from contextlib import chdir, contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch


PACK = Path(__file__).resolve().parents[1] / "building-blocks" / "guidellm-benchmark"
sys.path.insert(0, str(PACK / "tasks"))
import submit
import waldorf


ENDPOINT = "http://experiment-epp.test-ns.svc:80"
IMAGE = "registry.invalid/team/bench@sha256:" + "a" * 64
NAMES = {"csv_output": "metrics/summary.csv", "html_output": "run 5/report.html"}
CSV = b"Request Counts,Request Counts,Request Counts\nSuccessful,Errored,Incomplete\ncount,count,count\n9,0,0\n"
HTML = b"<html>" + b"x" * (2 * 1024 * 1024) + b"</html>\n"
RAW = b'{"benchmarks":[{"requests":[{"latency":0.123}]}]}\n'


class WaldorfTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(chdir(self.root))
        self.config = self.root / "kubeconfig"
        self.config.write_text(json.dumps({
            "current-context": "waldorf", "contexts": [{"name": "waldorf", "context": {
                "namespace": "test-ns", "cluster": "waldorf", "user": "bench"}}],
            "clusters": [{"name": "waldorf", "cluster": {"server": "https://cluster.invalid"}}],
            "users": [{"name": "bench", "user": {"token": "test"}}],
        }))
        self.enterContext(patch.object(waldorf, "KUBECONFIG", self.config))
        self.enterContext(patch.object(submit, "KUBECONFIG", self.config))
        self.enterContext(patch.object(waldorf, "kubectl_binary", return_value="kubectl"))
        self.cli = self.enterContext(patch.object(waldorf, "command", side_effect=self.kubectl))
        self.enterContext(patch.dict(os.environ, CRUCIBLE_INPUTS_FILE="inputs.json"))
        self.enterContext(patch.object(sys, "argv", ["submit.py", "--endpoint-from", "deploy_llm_d_pd", "service"]))
        self.params = {"target_namespace": "test-ns", "image_pull_secret": "pull-guidellm", "seconds": 10,
                       "isl": 32, "osl": 16, "mc": 2, **NAMES}
        self.expected_workload = {key: self.params[key] for key in ("isl", "osl", "mc", "seconds")}
        self.build = Path("inputs/build/results/build.json")
        self.build.parent.mkdir(parents=True)
        self.build.write_text(json.dumps({"image": IMAGE}))
        # The fixture stands in for GuideLLM; the pod wrapper and file transfers run as authored.
        self.script = self.root / "benchmark.py"
        self.script.write_text(
            "from pathlib import Path\nimport sys\n"
            "for flag in ('--csv-output', '--html-output', '--json-output'):\n"
            "    name = sys.argv[sys.argv.index(flag) + 1]\n"
            "    path = Path(sys.argv[sys.argv.index('--output-dir') + 1]) / name\n"
            "    path.parent.mkdir(parents=True, exist_ok=True)\n"
            "    path.write_bytes(Path(flag).read_bytes())\n"
        )
        Path("--csv-output").write_bytes(CSV)
        Path("--html-output").write_bytes(HTML)
        Path("--json-output").write_bytes(RAW)
        self.pod = self.root / "pod"
        self.pod.mkdir()
        self.process = None
        self.addCleanup(self.stop_worker)
        self.corrupt = 0
        self.actions = []

    def stop_worker(self):
        if self.process and self.process.poll() is None:
            self.process.kill()
            self.process.wait(timeout=3)

    def local_path(self, arg):
        if arg.startswith(("/results", "/tmp/guidellm-")):
            return str(self.pod / arg.lstrip("/"))
        return arg

    def kubectl(self, kube, verb, *args, data=None, stdout=None, **kwargs):
        self.assertEqual(kube[:7], ["kubectl", "--kubeconfig", str(self.config), "--context", "waldorf",
                                    "--namespace", "test-ns"])
        self.actions.append(verb)
        if verb == "create":
            job = json.loads(data)
            self.name = job["metadata"]["name"]
            pod = job["spec"]["template"]["spec"]
            container, = pod["containers"]
            self.assertEqual(container["image"], IMAGE)
            self.assertEqual(container["resources"]["requests"], {"cpu": "2", "memory": "4Gi"})
            self.assertEqual(container["volumeMounts"], [{"name": "reports", "mountPath": "/results"}])
            self.assertEqual(pod.get("imagePullSecrets", []),
                             [{"name": self.params["image_pull_secret"]}] if self.params.get("image_pull_secret") else [])
            self.assertEqual(container["readinessProbe"]["exec"]["command"][-1], waldorf.READY)
            args = [self.local_path(arg) for arg in container["args"]]
            paths = json.loads(args[2])
            args[2] = json.dumps({kind: self.local_path(path) for kind, path in paths.items()})
            self.assertEqual(args[3:6], ["/opt/app-root/bin/python3", "/opt/benchmark.py", ENDPOINT])
            for key, value in self.expected_workload.items():
                self.assertEqual(args[args.index("--" + key) + 1], str(value))
            args[3:5] = [sys.executable, str(self.script)]
            (self.pod / "tmp").mkdir()
            self.process = subprocess.Popen([sys.executable, *container["command"][1:], *args])
            return b'{"metadata":{"uid":"job-uid"}}'
        if verb == "get" and args[0] == "job":
            return b'{"metadata":{"uid":"job-uid"}}'
        if verb == "get" and args[0] == "pods":
            self.assertIn("batch.kubernetes.io/controller-uid=job-uid", args)
            ready = Path(self.local_path(waldorf.READY))
            deadline = time.monotonic() + 5
            while not ready.exists() and self.process.poll() is None and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(ready.exists() or self.process.poll() is not None)
            state = {"running": {}} if ready.exists() else {"terminated": {"exitCode": self.process.returncode}}
            status = {"name": "guidellm", "ready": ready.exists(), "state": state}
            return json.dumps({"items": [{"metadata": {"name": "worker"}, "status": {"containerStatuses": [status]}}]})
        if verb == "exec":
            self.assertEqual(args[:4], ("worker", "-c", "guidellm", "--"))
            self.assertIsNone(self.process.poll(), "reports must be retrieved from the live pod")
            op, path = args[4:]
            path = Path(self.local_path(path))
            if op == "touch":
                self.assertTrue(Path("reports/benchmarks.csv").is_file())
                self.assertTrue(Path("reports/benchmarks.html").is_file())
                self.assertEqual(Path("reports/benchmarks.json").read_bytes(), RAW)
                self.assertEqual(json.loads(Path("reports/outputs.json").read_text()), NAMES)
                path.touch()
            elif stdout is None:
                return path.read_bytes()
            else:
                content = path.read_bytes()
                if path.suffix == ".html" and self.corrupt:
                    self.corrupt -= 1
                    content = content[:1024]
                stdout.write(content)
        elif verb == "wait":
            self.assertIn("job/" + self.name, args)
            self.assertEqual(self.process.wait(timeout=5), 0)
        elif verb == "logs":
            return b"benchmark log"
        elif verb == "delete":
            self.assertIn("crucible-guidellm-run=" + self.name, args)
            self.stop_worker()
        else:
            self.fail(f"Unexpected kubectl {verb} {args}")

    def submit(self):
        Path("inputs.json").write_text(json.dumps({"params": self.params, "deploy_llm_d_pd": {"service": ENDPOINT}}))
        submit.main()

    def test_transfers_and_exports_large_reports(self):
        self.corrupt = 1  # First HTML download is truncated, then succeeds.
        self.submit()
        self.assertEqual(self.actions[-2:], ["wait", "delete"])
        self.assertEqual(json.loads(Path("reports/outputs.json").read_text()), NAMES)
        reply = subprocess.check_output([sys.executable, PACK / "tasks/verify.py", "reports", "--export", "exports"])
        self.assertEqual(json.loads(reply)["successful"], 9)
        self.assertEqual(Path("exports/benchmarks.csv").read_bytes(), CSV)
        self.assertEqual(Path("exports/benchmarks.html").read_bytes(), HTML)

    def test_later_sweep_point_runs_the_requested_workload(self):
        self.params.update(isl_values=["128", "256"], mc_values=["1", "4"])
        self.expected_workload.update(isl=256, mc=1)
        with patch.object(sys, "argv", [*sys.argv, "--point", "3"]):
            self.submit()
        point = json.loads(Path("reports/point.json").read_text())
        self.assertEqual((point["point"], point["isl"], point["osl"], point["mc"]), (3, 256, 16, 1))
        self.assertEqual(Path("reports/benchmarks.json").read_bytes(), RAW)

    def test_combined_workflow_uses_the_upstream_image_and_deployed_tokenizer(self):
        self.build.unlink()
        self.params = {"target_namespace": "test-ns", "seconds": 10, "workload_points": ["32:16:2:180"]}
        model, revision = "org/model", "a" * 40
        task = "deploy_llm_d_pd"
        evidence = Path("inputs") / task / "deployment.json"
        evidence.parent.mkdir(parents=True)
        evidence.write_text(json.dumps({"model": model, "modelRevision": revision, "hfSecret": "release-hf"}))
        Path("inputs.json").write_text(json.dumps({"params": self.params, task: {"status": "pass", "output": {
            "service": ENDPOINT, "model": model, "namespace": "test-ns"}}}))

        @contextmanager
        def fixture_job(job, namespace, pull_secret, directory, sources):
            self.assertEqual((namespace, pull_secret), ("test-ns", ""))
            self.assertEqual(job["spec"]["activeDeadlineSeconds"], 1380)
            waldorf.prepare_job(job, {}, "")
            container, = job["spec"]["template"]["spec"]["containers"]
            self.assertEqual(container["image"], submit.GUIDELLM_IMAGE)
            self.assertEqual(container["args"][3:7], ["/opt/app-root/bin/python3", "-c",
                                                      submit.BENCHMARK_SCRIPT.read_text(), ENDPOINT])
            for key, value in (("model", model), ("tokenizer", model), ("tokenizer-revision", revision)):
                self.assertEqual(container["args"][container["args"].index("--" + key) + 1], value)
            self.assertEqual(container["args"][container["args"].index("--seconds") + 1], "180")
            self.assertIn({"name": "HF_TOKEN", "valueFrom": {"secretKeyRef": {"name": "release-hf", "key": "HF_TOKEN"}}},
                          container["env"])
            for kind, data in (("csv", CSV), ("html", HTML), ("json", RAW)):
                sources[kind].write_bytes(data)
            yield

        with patch.object(sys, "argv", ["submit.py", "--deployment-from", task]), \
                patch.object(submit, "waldorf_reports", fixture_job):
            submit.main()
        point = json.loads(Path("reports/point.json").read_text())
        self.assertEqual(point["tokenizer_revision"], revision)
        self.assertEqual(point["seconds"], 180)
        self.assertEqual(point["image"], submit.GUIDELLM_IMAGE)
        self.assertEqual(Path("reports/benchmarks.json").read_bytes(), RAW)

    def test_incomplete_download_fails_and_cleans_up(self):
        self.corrupt = 2
        self.params.pop("image_pull_secret")
        with self.assertRaisesRegex(RuntimeError, "Incomplete html report"):
            self.submit()
        self.assertEqual(self.actions[-2:], ["logs", "delete"])
        self.assertFalse(Path("reports").exists())

    def test_failed_benchmark_fails_and_cleans_up(self):
        self.script.write_text("raise SystemExit(7)\n")
        with self.assertRaisesRegex(RuntimeError, "exitCode.*7"):
            self.submit()
        self.assertEqual(self.actions[-2:], ["logs", "delete"])
        self.assertNotIn("exec", self.actions)

    def test_mismatched_or_unbound_target_creates_no_job(self):
        self.params.pop("target_namespace")
        with self.assertRaisesRegex(SystemExit, "Supply target_namespace"):
            self.submit()
        self.params["target_namespace"] = "other"
        with self.assertRaisesRegex(ValueError, "must match"):
            self.submit()
        self.config.unlink()
        with self.assertRaisesRegex(RuntimeError, "Bind target-kubeconfig"):
            self.submit()
        self.cli.assert_not_called()

    def test_create_conflict_preserves_existing_job(self):
        self.cli.side_effect = RuntimeError("AlreadyExists")
        with self.assertRaisesRegex(RuntimeError, "AlreadyExists"):
            self.submit()
        self.cli.assert_called_once()


if __name__ == "__main__":
    unittest.main()
