"""Hand-calculated cases for the execution-only model and its limits."""

import unittest

from run_model import (binned_timeline, bottleneck_summary, offered_load,
                       system_timeline, task_windows)


def task(task_id, kind, cost, arrival, start, finish):
    return {"task_id": task_id, "kind": kind, "cpu_cost": cost, "arrival_ms": arrival,
            "start_ms": start, "finish_ms": finish, "execution_ms": finish - start}


# Two worker slots, budget 50. A (Cpu 35) runs 0-100. B (Cpu 35) arrives at
# 10 but cannot fit beside A (35 + 35 > 50). C (Io 10) arrives at 20 and would
# fit beside A, but dispatching in arrival order keeps it behind B. B and C start at 100.
TASKS = [
    task(1, "Cpu", 35, 0, 0, 100),
    task(2, "Cpu", 35, 10, 100, 200),
    task(3, "Io", 10, 20, 100, 150),
]


class TimelineTests(unittest.TestCase):
    def test_states_follow_head_of_line_blocking(self):
        segments = system_timeline(TASKS, worker_count=2, budget=50)
        spans = [(s["start_ms"], s["end_ms"], s["state"]) for s in segments]
        self.assertEqual(spans, [
            (0, 10, "nothing_waiting"),
            (10, 20, "budget_full"),     # only B waits, and B does not fit
            (20, 100, "head_blocked"),   # C would fit, but B is first in line
            (100, 150, "nothing_waiting"),
            (150, 200, "nothing_waiting"),
        ])
        self.assertEqual(segments[2]["running"], {"Cpu": 1})
        self.assertEqual(segments[2]["waiting"], {"Cpu": 1, "Io": 1})
        self.assertEqual(segments[3]["budget_total"], 45)

    def test_idle_worker_time_counts_only_while_tasks_wait(self):
        segments = system_timeline(TASKS, worker_count=2, budget=50)
        summary = bottleneck_summary(segments, worker_count=2)
        self.assertEqual(summary["budget_full"]["idle_worker_ms"], 10)   # 1 free slot x 10 ms
        self.assertEqual(summary["head_blocked"]["idle_worker_ms"], 80)  # 1 free slot x 80 ms
        self.assertEqual(summary["nothing_waiting"]["idle_worker_ms"], 0)
        self.assertAlmostEqual(summary["head_blocked"]["percent"], 40)
        self.assertAlmostEqual(sum(entry["percent"] for entry in summary.values()), 100)

    def test_full_slots_take_priority_over_budget(self):
        tasks = [task(1, "Io", 10, 0, 0, 100), task(2, "Io", 10, 0, 0, 100),
                 task(3, "Io", 10, 50, 100, 200)]
        states = [s["state"] for s in system_timeline(tasks, worker_count=2, budget=20)]
        self.assertEqual(states[1], "slots_full")

    def test_offered_load_uses_arrival_rate_and_execution_cost(self):
        # Gaps of 10 ms -> 100 tasks/s; mean execution 250/3 ms.
        load = offered_load(TASKS, worker_count=2, budget=50)
        self.assertAlmostEqual(load["arrival_rate_per_s"], 100)
        self.assertAlmostEqual(load["workers_needed"], 0.1 * 250 / 3)
        self.assertAlmostEqual(load["budget_needed"], 0.1 * (3500 + 3500 + 500) / 3)
        self.assertAlmostEqual(load["budget_ratio"], load["budget_needed"] / 50)
        self.assertIsNone(offered_load(TASKS[:1], worker_count=2, budget=50))

    def test_aggregate_load_below_limits_does_not_establish_schedulability(self):
        # CPU-only arrivals every 90 ms exceed two workers' 10 tasks/s.
        # Each task costs 35; three cannot fit even with six free workers.
        tasks = [task(i + 1, "Cpu", 35, i * 90,
                      (i // 2) * 200 + (i % 2) * 90,
                      (i // 2) * 200 + (i % 2) * 90 + 200)
                 for i in range(20)]
        load = offered_load(tasks, worker_count=8, budget=100)
        self.assertLess(load["workers_ratio"], 1)
        self.assertLess(load["budget_ratio"], 1)
        self.assertGreater(load["arrival_rate_per_s"], 10)
        self.assertGreater(tasks[-1]["start_ms"] - tasks[-1]["arrival_ms"], 0)

    def test_delayed_worker_start_does_not_imply_dispatch_is_happening(self):
        # This job could have been dispatched at 0 or at 9 ms. The task
        # timestamps cannot distinguish the two; the model only knows it fits.
        tasks = [task(1, "Cpu", 35, 0, 10, 20)]
        segments = system_timeline(tasks, worker_count=1, budget=35)
        self.assertEqual(segments[0]["state"], "head_fits")
        self.assertEqual(segments[0]["waiting_total"], 1)
        self.assertEqual(segments[0]["budget_total"], 0)

    def test_bins_preserve_time_weighted_totals(self):
        segments = system_timeline(TASKS, worker_count=2, budget=50)
        bins = binned_timeline(segments, bin_count=4)  # 50 ms bins
        self.assertEqual(bins["edges"], [0, 50, 100, 150, 200])
        # 0-100: A only (1 Cpu). 100-150: B and C. 150-200: B only.
        self.assertEqual([dict(b) for b in bins["running"]],
                         [{"Cpu": 1}, {"Cpu": 1}, {"Cpu": 1, "Io": 1}, {"Cpu": 1}])
        first = bins["states"][0]
        self.assertAlmostEqual(first["nothing_waiting"], 0.2)
        self.assertAlmostEqual(first["budget_full"], 0.2)
        self.assertAlmostEqual(first["head_blocked"], 0.6)
        for shares in bins["states"]:
            self.assertAlmostEqual(sum(shares.values()), 1)

    def test_small_runs_get_one_window(self):
        segments = system_timeline(TASKS, worker_count=2, budget=50)
        windows = task_windows(TASKS, segments, size=40)
        self.assertEqual([title for title, _ in windows], ["First tasks"])
        self.assertEqual([t["task_id"] for t in windows[0][1]], [1, 2, 3])

    def test_peak_window_has_full_size_and_stops_at_the_peak_arrival(self):
        tasks = [task(i + 1, "Io", 10, i, 100, 200) for i in range(41)]
        segments = system_timeline(tasks, worker_count=64, budget=1000)
        windows = task_windows(tasks, segments, size=40)
        self.assertEqual([title for title, _ in windows], ["First tasks", "Peak waiting"])
        self.assertEqual([t["task_id"] for t in windows[1][1]], list(range(2, 42)))

    def test_early_peak_does_not_select_tasks_that_arrive_after_the_peak(self):
        tasks = [task(i + 1, "Io", 10, i, 100, 110) for i in range(5)]
        tasks += [task(i + 6, "Io", 10, 200 + i * 20, 200 + i * 20, 210 + i * 20)
                  for i in range(40)]
        segments = system_timeline(tasks, worker_count=8, budget=100)
        self.assertEqual(len(task_windows(tasks, segments)), 1)
        self.assertEqual(task_windows([], []), [])


if __name__ == "__main__":
    unittest.main()
