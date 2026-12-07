"""Regression tests for workload expansion and validation of every sweep point."""

from contextlib import chdir
import json
from pathlib import Path
import sys
import tempfile
import unittest
from zipfile import ZipFile


TASKS = Path(__file__).resolve().parents[1] / "building-blocks/guidellm-benchmark/tasks"
sys.path.insert(0, str(TASKS))
from sweep import points
from verify import dashboard_point, export_sweep


class SweepTest(unittest.TestCase):
    def setUp(self):
        self.params = {"isl": 256, "osl": 128, "mc": 1, "seconds": 10}

    def test_axes_and_scalar_fallback(self):
        self.assertEqual(list(points(self.params)), [{"isl": 256, "osl": 128, "mc": 1}])
        for axis in ("isl", "osl", "mc"):
            with self.subTest(axis=axis):
                expanded = list(points({**self.params, axis + "_values": ["4", "2"]}))
                self.assertEqual(expanded, [{**list(points(self.params))[0], axis: n} for n in (4, 2)])
        grid = list(points({**self.params, "isl_values": ["32", "64"], "osl_values": ["8", "16"],
                            "mc_values": ["1", "4"]}))
        self.assertEqual([(p["isl"], p["osl"], p["mc"]) for p in grid],
                         [(i, o, m) for i in (32, 64) for o in (8, 16) for m in (1, 4)])

    def test_invalid_late_value_is_rejected_before_first_point(self):
        for bad in ("0", "-2", "1.5", "", True):
            with self.subTest(value=bad), self.assertRaisesRegex(ValueError, "Invalid mc value"):
                next(points({**self.params, "mc_values": ["1", bad]}))

    def test_explicit_workloads_keep_order_without_cross_product(self):
        self.assertEqual(list(points({"workload_points": ["512:32:8", "256:16:1:180", "512:32:8"]})), [
            {"isl": 512, "osl": 32, "mc": 8}, {"isl": 256, "osl": 16, "mc": 1, "seconds": 180}, {"isl": 512, "osl": 32, "mc": 8},
        ])
        for bad in ("1:1:0", "1:1:1:0"):
            with self.subTest(value=bad), self.assertRaisesRegex(ValueError, "Workload point 2"):
                next(points({"workload_points": ["512:32:8", bad]}))

    def test_bundle_retains_each_repetition_and_rejects_a_bad_second_point(self):
        self.params.update(mc_values=["4", "4"], csv_output="raw/summary.csv", html_output="view/index.html")
        with tempfile.TemporaryDirectory() as temp, chdir(temp):
            for number, point in enumerate(points(self.params), 1):
                task = "bench" if number == 1 else "bench_2"
                directory = Path("inputs") / task / "reports"
                directory.mkdir(parents=True)
                (directory / "point.json").write_text(json.dumps({"point": number, **point, "seconds": 10}))
                (directory / "benchmarks.csv").write_bytes(
                    b"Request Counts,Request Counts,Request Counts,Extra metric\r\n"
                    b"Successful,Incomplete,Errored,p99\r\n,,,ms\r\n2,0,1,0.77\r\n")
                (directory / "benchmarks.html").write_text("<html>point report</html>")
                document = {"benchmarks": [{"requests": [number]}]}
                if number == 2:
                    document["request_payload"] = "long prompt " * 800_000
                (directory / "benchmarks.json").write_text(json.dumps(document))
            summary = export_sweep(Path("exports"), self.params)
            self.assertEqual((summary["point_count"], summary["successful"], summary["errored"]), (2, 4, 2))
            dashboard = Path("exports/dashboard.json")
            self.assertLess(dashboard.stat().st_size, 100_000)
            first, second = json.loads(dashboard.read_text())["points"]
            self.assertFalse(first["truncated"])
            self.assertEqual(json.loads(first["preview"])["benchmarks"][0]["requests"], [1])
            self.assertEqual(first["measurements"], [{}])
            self.assertTrue(second["truncated"])
            self.assertGreater(second["raw_bytes"], 8 * 1024 * 1024)
            self.assertTrue(json.dumps(document, indent=2).startswith(second["preview"]))
            with ZipFile("exports/sweep.zip") as archive:
                manifest = json.loads(archive.read("sweep.json"))
                self.assertEqual(manifest, json.loads(Path("exports/sweep.json").read_text()))
                for record in manifest["points"]:
                    root = Path("inputs") / record["task"] / "reports"
                    for kind, member in record["files"].items():
                        self.assertEqual(archive.read(member), (root / ("benchmarks." + kind)).read_bytes())
            raw = directory / "benchmarks.json"
            raw.write_text('{"benchmarks":[]}')
            with self.assertRaisesRegex(ValueError, "point 2.*JSON contains no benchmarks"):
                export_sweep(Path("invalid-json"), self.params)
            raw.write_text('{"benchmarks":[{}]}')
            csv = directory / "benchmarks.csv"
            csv.write_bytes(csv.read_bytes().replace(b"2,0,1", b"0,0,1"))
            with self.assertRaisesRegex(ValueError, "point 2.*zero successful"):
                export_sweep(Path("invalid-csv"), self.params)
            self.assertFalse(Path("invalid-csv/sweep.zip").exists())
            self.assertFalse(Path("invalid-csv/dashboard.json").exists())

    def test_preview_preserves_unicode_zero_and_separate_native_benchmarks(self):
        doc = {"metadata": {"model": "模型"}, "benchmarks": [
            {"metrics": {"time_to_first_token_ms": {"successful": {"mean": 0, "count": 1}},
                         "tokens_per_second": {"successful": {"mean": 1200, "count": 12}},
                         "output_tokens_per_second": {"successful": {"mean": 45.125}, "total": {"mean": 99}}}},
            {"metrics": {"time_to_first_token_ms": {"successful": {"mean": 0.0, "count": 0}},
                         "output_tokens_per_second": {"successful": {"mean": False}}}}]}
        formatted = json.dumps(doc, indent=2)
        size = len(json.dumps(doc).encode())
        point = dashboard_point(doc, len(formatted), size, {})
        self.assertEqual(json.loads(point["preview"]), doc)
        self.assertFalse(point["truncated"])
        self.assertEqual(point["measurements"], [
            {"time_to_first_token_ms": 0, "tokens_per_second": 1200, "output_tokens_per_second": 45.125}, {},
        ])
        shortened = dashboard_point(doc, len(formatted) - 1, size, {})
        self.assertTrue(shortened["truncated"])
        self.assertEqual(shortened["preview"], formatted[:-1])


if __name__ == "__main__":
    unittest.main()
