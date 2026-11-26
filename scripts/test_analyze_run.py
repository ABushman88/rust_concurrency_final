"""Small, hand-calculated cases for the report's numerical results."""

from pathlib import Path
import tempfile
import unittest

from analyze_run import latest_run, read_csv, summarize, worker_occupancy, TASK_COLUMNS


class AnalyticsTests(unittest.TestCase):
    def test_elapsed_time_throughput_waits_and_worker_occupancy(self):
        tasks = [
            {"worker_id": 1, "kind": "Io", "finish_ms": 300, "wait_ms": 100,
             "execution_ms": 200, "turnaround_ms": 300},
            {"worker_id": 2, "kind": "Cpu", "finish_ms": 900, "wait_ms": 400,
             "execution_ms": 400, "turnaround_ms": 800},
        ]
        samples = [
            {"elapsed_ms": 200, "waiting_for_dispatch": 1, "running": 1, "cpu_reserved": 35},
            {"elapsed_ms": 1000, "waiting_for_dispatch": 0, "running": 0, "cpu_reserved": 0},
        ]
        stats = summarize(tasks, samples, 3)
        self.assertEqual(stats["count"], 2)
        self.assertEqual(stats["makespan_ms"], 900)
        self.assertEqual(stats["elapsed_ms"], 1000)
        self.assertEqual(stats["throughput"], 2)
        self.assertEqual(stats["mean_wait"], 250)
        self.assertEqual(stats["median_wait"], 250)
        self.assertEqual(stats["p95_wait"], 400)
        self.assertEqual(stats["max_wait"], 400)
        self.assertEqual(stats["mean_execution"], 300)
        self.assertEqual(stats["mean_turnaround"], 550)
        self.assertEqual([w["occupancy"] for w in stats["workers"]], [20, 40, 0])
        self.assertEqual([w["count"] for w in stats["workers"]], [1, 1, 0])
        self.assertEqual(stats["peak_pending"], 1)
        self.assertEqual(stats["peak_running"], 1)
        self.assertEqual(stats["peak_budget"], 35)
        groups = {group["kind"]: group for group in stats["classes"]}
        self.assertEqual(groups["Io"]["count"], 1)
        self.assertEqual(groups["Io"]["percent"], 50)
        self.assertEqual(groups["Io"]["mean_wait"], 100)
        self.assertEqual(groups["Cpu"]["mean_wait"], 400)
        self.assertEqual(groups["Cpu"]["p95_wait"], 400)
        self.assertEqual(stats["workers"][0]["by_kind"], {"Io": 1, "Cpu": 0})

    def test_heatmap_preserves_execution_time_across_bin_boundaries(self):
        tasks = [
            {"worker_id": 1, "start_ms": 50, "finish_ms": 250},
            {"worker_id": 1, "start_ms": 300, "finish_ms": 400},
            {"worker_id": 2, "start_ms": 75, "finish_ms": 125},
        ]
        bins = worker_occupancy(tasks, 3, elapsed_ms=400, bin_count=4)
        self.assertEqual(bins, [[50, 100, 50, 100], [25, 25, 0, 0], [0, 0, 0, 0]])
        # Four 100 ms bins: summed percentage values equal execution milliseconds.
        self.assertEqual(sum(bins[0]), 300)
        self.assertEqual(sum(bins[1]), 50)

    def test_zero_duration_empty_run(self):
        samples = [{"elapsed_ms": 0, "waiting_for_dispatch": 0, "running": 0, "cpu_reserved": 0}]
        stats = summarize([], samples, 8)
        self.assertEqual(stats["throughput"], 0)
        self.assertEqual(stats["p95_wait"], 0)
        self.assertEqual(stats["mean_turnaround"], 0)
        self.assertEqual(len(stats["workers"]), 8)
        self.assertTrue(all(w["occupancy"] == 0 for w in stats["workers"]))
        self.assertEqual(stats["classes"], [])
        self.assertEqual(worker_occupancy([], 2, 0, bin_count=4), [[0] * 4, [0] * 4])

    def test_latest_run_ignores_new_analytics_on_an_older_run(self):
        import os
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            older, newer = root / "older", root / "newer"
            for timestamp, folder in [(100, older), (200, newer)]:
                folder.mkdir()
                (folder / "task_timings.csv").touch()
                (folder / "monitor.csv").touch()
                os.utime(folder / "task_timings.csv", (timestamp, timestamp))
            (older / "analytics").mkdir()
            incomplete = root / "incomplete"
            incomplete.mkdir()
            (incomplete / "task_timings.csv").touch()
            self.assertEqual(latest_run(root), newer)

    def test_missing_columns_produce_a_useful_error(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "task_timings.csv"
            source.write_text("task_id\n1\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "task_timings.csv: missing columns"):
                read_csv(source, TASK_COLUMNS)


if __name__ == "__main__":
    unittest.main()
