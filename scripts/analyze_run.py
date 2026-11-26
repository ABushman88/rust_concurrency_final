#!/usr/bin/env python3
"""Plot one completed Rust task-manager run. Defaults to the latest CSV run."""

import argparse
import csv
import math
from pathlib import Path
from itertools import groupby
from statistics import mean, median
import sys
import tempfile

from run_model import (STATES, binned_timeline, bottleneck_summary, offered_load,
                       system_timeline, task_windows)


PROJECT = Path(__file__).resolve().parents[1]
TASK_COLUMNS = {
    "task_id": int, "kind": str, "worker_id": int, "cpu_cost": int,
    "requested_duration_ms": float, "arrival_ms": float, "start_ms": float,
    "finish_ms": float, "wait_ms": float, "execution_ms": float,
    "turnaround_ms": float,
}
MONITOR_COLUMNS = {
    "elapsed_ms": float, "arrived": int, "dispatched": int, "started": int,
    "completed": int, "waiting_for_dispatch": int, "waiting_for_worker": int,
    "running": int, "workers_reserved": int, "cpu_reserved": int,
}
BLUE, ORANGE, GREEN = "#2563a6", "#c96a18", "#16816a"
STATE_COLORS = {
    "nothing_waiting": "#cbd5e1", "slots_full": GREEN, "budget_full": "#7c3aed",
    "head_blocked": "#dc2626", "head_fits": "#64748b",
}
# Short names for chart labels; summary.txt and run_model.STATES have the long ones.
STATE_SHORT = {
    "nothing_waiting": "None awaiting start", "slots_full": "All workers executing",
    "budget_full": "No task fits", "head_blocked": "Possible head-of-line block", "head_fits": "Oldest task fits",
}
DETAIL_TASK_LIMIT = 100
OCCUPANCY_BINS = 100


def latest_run(root):
    candidates = [
        folder for folder in root.glob("*")
        if (folder / "task_timings.csv").is_file()
        and (folder / "monitor.csv").is_file()
    ]
    if not candidates:
        raise ValueError(f"No recorded runs in {root}. Run `cargo run --release` first.")
    # Creating plots must not make an older run become the newest run.
    return max(candidates, key=lambda p: (p / "task_timings.csv").stat().st_mtime_ns)


def read_csv(path, columns):
    with path.open(newline="", encoding="utf-8") as source:
        reader = csv.DictReader(source)
        missing = columns.keys() - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"{path.name}: missing columns: {', '.join(sorted(missing))}")
        records = []
        for row in reader:
            record = {}
            for key, convert in columns.items():
                try:
                    raw = row[key]
                    if raw is None or not raw.strip():
                        raise ValueError("empty value")
                    value = convert(raw)
                    if convert is not str and (not math.isfinite(value) or value < 0):
                        raise ValueError("expected a finite, nonnegative number")
                except (ValueError, TypeError) as error:
                    raise ValueError(
                        f"{path.name}, line {reader.line_num}, {key}: {error}"
                    ) from error
                record[key] = value
            records.append(record)
    return records


def load_run(folder):
    tasks = read_csv(folder / "task_timings.csv", TASK_COLUMNS)
    samples = read_csv(folder / "monitor.csv", MONITOR_COLUMNS)
    if not samples:
        raise ValueError("monitor.csv contains no snapshots.")
    if len({task["task_id"] for task in tasks}) != len(tasks):
        raise ValueError("task_timings.csv contains duplicate task IDs.")
    for task in tasks:
        if task["worker_id"] < 1:
            raise ValueError("Worker IDs must start at 1.")
        if not task["arrival_ms"] <= task["start_ms"] <= task["finish_ms"]:
            raise ValueError(f"Task {task['task_id']} has out-of-order timestamps.")
        # CSV values are rounded to three decimals, so allow rounding differences.
        for field, expected in (
            ("wait_ms", task["start_ms"] - task["arrival_ms"]),
            ("execution_ms", task["finish_ms"] - task["start_ms"]),
            ("turnaround_ms", task["finish_ms"] - task["arrival_ms"]),
        ):
            if abs(task[field] - expected) > 0.002:
                raise ValueError(f"Task {task['task_id']}: {field} disagrees with timestamps.")
    if any(b["elapsed_ms"] < a["elapsed_ms"] for a, b in zip(samples, samples[1:])):
        raise ValueError("Monitor timestamps must be in chronological order.")
    return sorted(tasks, key=lambda task: task["task_id"]), samples


def summarize(tasks, samples, worker_count):
    makespan_ms = max((task["finish_ms"] for task in tasks), default=0.0)
    elapsed_ms = max(samples[-1]["elapsed_ms"], makespan_ms)
    waits = sorted(task["wait_ms"] for task in tasks)
    workers = []
    for worker_id in range(1, worker_count + 1):
        assigned = [task for task in tasks if task["worker_id"] == worker_id]
        busy_ms = sum(task["execution_ms"] for task in assigned)
        workers.append({
            "worker_id": worker_id, "count": len(assigned), "busy_ms": busy_ms,
            "occupancy": busy_ms / elapsed_ms * 100 if elapsed_ms else 0.0,
            "by_kind": {kind: sum(t["kind"] == kind for t in assigned)
                        for kind in {t["kind"] for t in tasks}},
        })
    classes = []
    for kind in sorted({task["kind"] for task in tasks}):
        group = [task for task in tasks if task["kind"] == kind]
        group_waits = sorted(task["wait_ms"] for task in group)
        classes.append({
            "kind": kind, "count": len(group), "percent": len(group) / len(tasks) * 100,
            "mean_wait": mean(group_waits),
            "p95_wait": group_waits[math.ceil(0.95 * len(group_waits)) - 1],
            "mean_turnaround": mean(task["turnaround_ms"] for task in group),
        })
    return {
        "count": len(tasks), "makespan_ms": makespan_ms, "elapsed_ms": elapsed_ms,
        "throughput": len(tasks) * 1000 / elapsed_ms if elapsed_ms else 0.0,
        "mean_wait": mean(waits) if waits else 0.0,
        "median_wait": median(waits) if waits else 0.0,
        # Nearest-rank p95: at least 95% of observed waits are <= this value.
        "p95_wait": waits[math.ceil(0.95 * len(waits)) - 1] if waits else 0.0,
        "max_wait": max(waits, default=0.0),
        "mean_execution": mean(t["execution_ms"] for t in tasks) if tasks else 0.0,
        "mean_turnaround": mean(t["turnaround_ms"] for t in tasks) if tasks else 0.0,
        "peak_pending": max(s["waiting_for_dispatch"] for s in samples),
        "peak_running": max(s["running"] for s in samples),
        "peak_budget": max(s["cpu_reserved"] for s in samples),
        "workers": workers,
        "classes": classes,
    }


def worker_occupancy(tasks, worker_count, elapsed_ms, bin_count=OCCUPANCY_BINS):
    """Percent of each time bin covered by recorded execution intervals."""
    bins = [[0.0] * bin_count for _ in range(worker_count)]
    if elapsed_ms <= 0:
        return bins
    width = elapsed_ms / bin_count
    for task in tasks:
        start, finish = task["start_ms"], task["finish_ms"]
        first = max(0, int(start / width))
        last = min(bin_count, math.ceil(finish / width))
        for index in range(first, last):
            overlap = max(0.0, min(finish, (index + 1) * width) - max(start, index * width))
            bins[task["worker_id"] - 1][index] += overlap / width * 100
    return bins


def model_report(model, worker_count, budget):
    """Plain-language load and bottleneck sections for summary.txt."""
    lines = ["", "Load while tasks arrive (what the workload asks for)"]
    load = model["load"]
    if load is None:
        lines.append("  Not enough arrivals to estimate a rate.")
    else:
        lines += [
            f"  Arrival rate {load['arrival_rate_per_s']:.1f} tasks/s (mean gap {load['mean_gap_ms']:.1f} ms); "
            f"mean execution {load['mean_execution_ms']:.1f} ms",
            f"  Worker slots needed on average: {load['workers_needed']:.1f} of {worker_count} "
            f"({load['workers_ratio'] * 100:.0f}%)",
            f"  Budget needed on average: {load['budget_needed']:.1f} of {budget} "
            f"({load['budget_ratio'] * 100:.0f}%)",
            "  If these average rates persist, incoming work exceeds aggregate capacity."
            if max(load["workers_ratio"], load["budget_ratio"]) > 1 else
            "  Aggregate demand is within limits; this does not establish schedulability.",
            "  Packing, dispatch order and bursts can still create queues; these estimates omit pre-start reservations.",
        ]
    lines += ["", "Waiting-state estimates (first recorded arrival to last recorded finish)",
              "  Classifications use executing-task costs; dispatch and pre-start reservations are unobserved.",
              "  State                                                      Time  Non-exec worker-s"]
    for state, label in STATES.items():
        entry = model["bottlenecks"][state]
        lines.append(f"  {label:<58} {entry['percent']:>5.1f}%  {entry['idle_worker_ms'] / 1000:>10.1f}")
    lines += [
        "  Non-exec worker-s = workers without recorded execution x time while any task awaited start.",
        "  This can include reserved workers; it is not a measure of recoverable time or scheduler speedup.",
    ]
    return lines


def text_report(folder, stats, samples, worker_count, budget, model=None):
    lines = [
        f"Run: {folder.name}",
        f"Chart reference limits: {worker_count} workers; budget {budget}",
        f"Completed task records: {stats['count']}; monitor samples: {len(samples)}",
        f"Job makespan: {stats['makespan_ms'] / 1000:.3f} s",
        f"Recorded elapsed time: {stats['elapsed_ms'] / 1000:.3f} s",
        f"Throughput: {stats['throughput']:.2f} tasks/s",
        "",
        f"Wait: mean {stats['mean_wait']:.2f} ms; median {stats['median_wait']:.2f} ms; "
        f"p95 {stats['p95_wait']:.2f} ms; max {stats['max_wait']:.2f} ms",
        f"Mean execution: {stats['mean_execution']:.2f} ms",
        f"Mean turnaround: {stats['mean_turnaround']:.2f} ms",
        f"Sampled peaks: {stats['peak_pending']} pending; {stats['peak_running']} running; "
        f"{stats['peak_budget']} budget units reserved",
        "",
        "Class  Tasks  Actual mix  Mean wait (ms)  p95 wait (ms)  Mean turnaround (ms)",
    ]
    for group in stats["classes"]:
        lines.append(
            f"{group['kind']:>5}  {group['count']:>5}  {group['percent']:>9.1f}%  "
            f"{group['mean_wait']:>14.2f}  {group['p95_wait']:>13.2f}  "
            f"{group['mean_turnaround']:>20.2f}"
        )
    lines += ["", "Worker  Tasks  Execution (ms)  Occupancy"]
    for worker in stats["workers"]:
        lines.append(
            f"{worker['worker_id']:>6}  {worker['count']:>5}  "
            f"{worker['busy_ms']:>14.2f}  {worker['occupancy']:>8.1f}%"
        )
    if model is not None:
        lines += model_report(model, worker_count, budget)
    final = samples[-1]
    lines += [
        "",
        f"Final snapshot: arrived {final['arrived']}, dispatched {final['dispatched']}, "
        f"started {final['started']}, completed {final['completed']}",
        f"Remaining: pending {final['waiting_for_dispatch']}, assigned {final['waiting_for_worker']}, "
        f"running {final['running']}, slots {final['workers_reserved']}, budget {final['cpu_reserved']}",
        "",
        "Wait = arrival to start. Turnaround = arrival to finish.",
        "Occupancy = summed execution intervals / recorded elapsed time; not OS CPU utilization.",
        "Monitor peaks are sampled and may miss short-lived peaks. Step lines connect snapshots.",
        "Io and Cpu are scheduling classes; both perform CPU work.",
        "Jobs can start and finish in a different order than they were dispatched.",
    ]
    if final["completed"] != stats["count"]:
        lines.append("WARNING: final completed counter differs from the number of task records.")
    return "\n".join(lines) + "\n"


def make_plots(folder, output, tasks, samples, stats, worker_count, budget, model=None):
    # A temporary font cache keeps this usable in restricted/headless environments.
    import os
    with tempfile.TemporaryDirectory(prefix="task-manager-mpl-") as cache:
        os.environ.setdefault("MPLCONFIGDIR", cache)
        os.environ.setdefault("XDG_CACHE_HOME", cache)
        try:
            import matplotlib
            matplotlib.use("Agg")  # Save files without opening a GUI window.
            import matplotlib.pyplot as plt
            from matplotlib.patches import Patch
            from matplotlib.ticker import MaxNLocator
        except ImportError as error:
            raise ValueError(
                "Matplotlib is required. Install it with "
                "`.venv/bin/python -m pip install -r scripts/requirements.txt`."
            ) from error

        plt.rcParams.update({
            "font.size": 10, "axes.spines.top": False, "axes.spines.right": False,
            "axes.titleweight": "bold", "axes.labelcolor": "#334155",
            "figure.facecolor": "#f8fafc", "axes.facecolor": "white",
        })
        seconds = [sample["elapsed_ms"] / 1000 for sample in samples]
        end = max(stats["elapsed_ms"] / 1000, 0.01)
        detailed = len(tasks) <= DETAIL_TASK_LIMIT
        colors = {"Io": BLUE, "Cpu": ORANGE}
        mix = " · ".join(f"{g['kind']} {g['count']} ({g['percent']:.1f}%)" for g in stats["classes"])
        fig, axes = plt.subplots(2, 2, figsize=(14, 9), layout="constrained")
        fig.suptitle(
            f"Task manager · {stats['count']:,} tasks · makespan {stats['makespan_ms'] / 1000:.2f} s\n"
            f"{mix or 'No completed tasks'} · Throughput {stats['throughput']:.1f} tasks/s",
            fontsize=16,
        )
        progress, queue, timings, resources = axes.flat
        for key, label, color in [("arrived", "Arrived", BLUE), ("completed", "Completed", GREEN)]:
            progress.step(seconds, [s[key] for s in samples], where="post", label=label, color=color, lw=2)
        progress.set(title="Task progress", ylabel="Tasks")
        for key, label, color in [
            ("waiting_for_dispatch", "Waiting for dispatch", ORANGE),
            ("waiting_for_worker", "Dispatched, waiting to start", BLUE),
        ]:
            queue.step(seconds, [s[key] for s in samples], where="post", label=label, color=color, lw=2)
        queue.set(title="Where work is waiting", ylabel="Tasks")
        if tasks and detailed:
            positions = list(range(len(tasks)))
            waits = [t["wait_ms"] for t in tasks]
            timings.bar(positions, waits, color=ORANGE, label="Waiting")
            timings.bar(positions, [t["execution_ms"] for t in tasks], bottom=waits,
                        color=BLUE, label="Executing")
            ticks = sorted(set(range(0, len(tasks), max(1, math.ceil(len(tasks) / 12)))) | {len(tasks) - 1})
            timings.set_xticks(ticks, [str(tasks[i]["task_id"]) for i in ticks])
            timings.legend(frameon=False)
        elif tasks:
            # Each class is normalized separately so the smaller class stays visible.
            for group in stats["classes"]:
                waits = sorted(t["wait_ms"] / 1000 for t in tasks if t["kind"] == group["kind"])
                percent = [100 * (i + 1) / len(waits) for i in range(len(waits))]
                timings.step([0.0] + waits, [0.0] + percent, where="post", lw=2,
                             color=colors.get(group["kind"], GREEN),
                             label=f"{group['kind']} ({group['count']} tasks)")
            timings.set(xlim=(0, max(stats["max_wait"] / 1000, 0.01)), ylim=(0, 105))
            timings.legend(frameon=False, loc="lower right")
        else:
            timings.text(0.5, 0.5, "No completed tasks", ha="center", transform=timings.transAxes)
        if detailed:
            timings.set(title="Each task's turnaround", xlabel="Task ID", ylabel="Milliseconds")
        else:
            timings.set(title="Waiting-time distribution by class", xlabel="Waiting time (seconds)",
                        ylabel="Tasks with wait at or below this time (%)")
        resources.step(seconds, [s["cpu_reserved"] for s in samples], where="post",
                       color=GREEN, label="Reserved budget", lw=2)
        resources.axhline(budget, color="#64748b", ls="--", label=f"Budget limit ({budget})")
        resources.set(title="Scheduling budget · not CPU utilization", ylabel="Budget units")
        for axis in (progress, queue, resources):
            axis.set(xlabel="Elapsed time (seconds)", xlim=(0, end))
            axis.yaxis.set_major_locator(MaxNLocator(integer=True))
            axis.legend(frameon=False, loc="upper left")
        resources.legend(frameon=False, loc="lower left")
        for axis in axes.flat:
            axis.set_ylim(bottom=0)
            axis.grid(axis="y", alpha=0.18)
            axis.set_axisbelow(True)
        fig.savefig(output / "overview.png", dpi=150)
        plt.close(fig)

        fig, (timeline, counts) = plt.subplots(
            2, 1, figsize=(14, max(8, worker_count * 0.45 + 4)),
            gridspec_kw={"height_ratios": [2, 1]}, layout="constrained",
        )
        fig.suptitle(f"Worker activity · {stats['count']:,} tasks · {stats['elapsed_ms'] / 1000:.2f} s", fontsize=16)
        if detailed:
            for task in tasks:
                start = task["start_ms"] / 1000
                width = (task["finish_ms"] - task["start_ms"]) / 1000
                timeline.broken_barh([(start, width)], (task["worker_id"] - 0.34, 0.68),
                                     facecolors=colors.get(task["kind"], GREEN),
                                     edgecolors="white", linewidth=0.6)
                if width / end >= 0.025:
                    timeline.text(start + width / 2, task["worker_id"], str(task["task_id"]),
                                  ha="center", va="center", color="white", fontsize=8)
            timeline.set_title("Execution intervals · numbers are task IDs")
        else:
            occupancy = worker_occupancy(tasks, worker_count, stats["elapsed_ms"])
            heatmap = timeline.imshow(
                occupancy, aspect="auto", interpolation="nearest", cmap="Blues",
                vmin=0, vmax=100, extent=(0, end, worker_count + 0.5, 0.5),
            )
            fig.colorbar(heatmap, ax=timeline, label="Interval spent executing (%)", shrink=0.85)
            timeline.set_title(
                f"Worker occupancy · {OCCUPANCY_BINS} intervals of {end / OCCUPANCY_BINS:.2f} s · not CPU utilization"
            )
        timeline.set(xlabel="Elapsed time (seconds)", xlim=(0, end),
                     ylim=(worker_count + 0.65, 0.35))
        timeline.set_yticks(range(1, worker_count + 1),
                           [f"Worker {i}" for i in range(1, worker_count + 1)])
        kinds = sorted({task["kind"] for task in tasks})
        if kinds and detailed:
            timeline.legend(handles=[Patch(color=colors.get(kind, GREEN), label=kind) for kind in kinds],
                            title="Class", loc="upper left", bbox_to_anchor=(1, 1), frameon=False)
        worker_ids = list(range(1, worker_count + 1))
        bottoms = [0] * worker_count
        for kind in kinds:
            heights = [w["by_kind"].get(kind, 0) for w in stats["workers"]]
            counts.bar(worker_ids, heights, bottom=bottoms, color=colors.get(kind, GREEN), label=kind)
            bottoms = [bottom + height for bottom, height in zip(bottoms, heights)]
        bars = counts.bar(worker_ids, [w["count"] for w in stats["workers"]], color="none")
        counts.bar_label(bars, padding=3)
        if kinds:
            counts.legend(title="Class", loc="upper left", bbox_to_anchor=(1, 1), frameon=False)
        counts.set(title="Completed tasks per worker", xlabel="Worker ID", ylabel="Tasks",
                   ylim=(0, max(w["count"] for w in stats["workers"]) * 1.2 + 1))
        counts.set_xticks(range(1, worker_count + 1))
        counts.yaxis.set_major_locator(MaxNLocator(integer=True))
        for axis in (timeline, counts):
            if axis is counts or detailed:
                axis.grid(axis="x" if axis is timeline else "y", alpha=0.18)
            axis.set_axisbelow(True)
        fig.savefig(output / "workers.png", dpi=150)
        plt.close(fig)

        if model is not None and tasks:
            bottleneck_figure(plt, output, stats, model, worker_count, budget)
            tasks_figure(plt, output, tasks, model)


def stack_bins(axis, bins, field, keys, colors, labels=None, scale=1.0):
    """Stacked step areas from binned timeline averages (seconds on x)."""
    edges = [edge / 1000 for edge in bins["edges"]]
    bottom = [0.0] * len(bins[field])
    for key in keys:
        top = [b + values.get(key, 0) * scale for b, values in zip(bottom, bins[field])]
        axis.stairs(top, edges, baseline=bottom, fill=True, color=colors.get(key, GREEN),
                    label=(labels or {}).get(key, key))
        bottom = top


def bottleneck_figure(plt, output, stats, model, worker_count, budget):
    segments, summary, load = model["segments"], model["bottlenecks"], model["load"]
    colors = {"Io": BLUE, "Cpu": ORANGE}
    kinds = [g["kind"] for g in stats["classes"]]
    end = segments[-1]["end_ms"] / 1000 if segments else 0.01
    fig = plt.figure(figsize=(14, 12), layout="constrained")
    grid = fig.add_gridspec(3, 2, height_ratios=[3, 1.6, 2.2])
    running, budget_axis = fig.add_subplot(grid[0, 0]), fig.add_subplot(grid[0, 1])
    ribbon = fig.add_subplot(grid[1, :])
    shares, demand = fig.add_subplot(grid[2, 0]), fig.add_subplot(grid[2, 1])
    fig.suptitle("Execution timeline and inferred waiting states\nDispatch and reservation times are not recorded", fontsize=15)

    bins = model["bins"]
    bin_s = (bins["edges"][1] - bins["edges"][0]) / 1000 if bins["edges"] else 0
    stack_bins(running, bins, "running", kinds, colors)
    running.axhline(worker_count, color="#334155", ls="--", lw=1.2, label=f"Slots ({worker_count})")
    running.set(title="Tasks executing", ylabel=f"Tasks (average per {bin_s:.2f} s)",
                ylim=(0, worker_count * 1.3))
    stack_bins(budget_axis, bins, "budget", kinds, colors)
    budget_axis.axhline(budget, color="#334155", ls="--", lw=1.2, label=f"Budget ({budget})")
    budget_axis.set(title="Cost of executing tasks · reservations may be higher", ylabel=f"Budget units (average per {bin_s:.2f} s)",
                    ylim=(0, budget * 1.3))
    for axis in (running, budget_axis):
        axis.set(xlim=(0, end), xlabel="Elapsed time (seconds)")
        axis.legend(frameon=False, loc="upper right", ncols=3)
        axis.grid(axis="y", alpha=0.18)

    stack_bins(ribbon, bins, "states", list(STATES), STATE_COLORS, STATE_SHORT, scale=100)
    ribbon.set(xlim=(0, end), ylim=(0, 100), ylabel="% of time", xlabel="Elapsed time (seconds)",
               title="Waiting states inferred from execution intervals")
    ribbon.legend(frameon=False, loc="upper left", bbox_to_anchor=(1.0, 1.0), fontsize=9)

    shown = [state for state in STATES if summary[state]["time_ms"] > 0]
    labels = [STATE_SHORT[state] for state in shown]
    values = [summary[state]["percent"] for state in shown]
    bars = shares.barh(labels, values, color=[STATE_COLORS[s] for s in shown])
    shares.bar_label(bars, [
        f"{summary[s]['percent']:.1f}%" + (f" · {summary[s]['idle_worker_ms'] / 1000:.0f} non-exec worker-s"
                                          if summary[s]["idle_worker_ms"] >= 500 else "")
        for s in shown], padding=4, fontsize=9)
    shares.invert_yaxis()
    shares.set(xlim=(0, 125), xlabel="Share of observed task span (%)",
               title="Share of observed task span in each inferred state")
    shares.grid(axis="x", alpha=0.18)

    if load is None:
        demand.text(0.5, 0.5, "Not enough arrivals to estimate load", ha="center",
                    transform=demand.transAxes)
        demand.set_axis_off()
    else:
        names = ["Worker slots", "Budget units"]
        ratios = [load["workers_ratio"] * 100, load["budget_ratio"] * 100]
        notes = [f"needs {load['workers_needed']:.1f} of {worker_count}",
                 f"needs {load['budget_needed']:.0f} of {budget}"]
        bars = demand.barh(names, ratios, color=["#dc2626" if r > 100 else GREEN for r in ratios])
        demand.bar_label(bars, [f"{r:.0f}% · {n}" for r, n in zip(ratios, notes)], padding=4)
        demand.axvline(100, color="#334155", ls="--", lw=1.2, label="Capacity (100%)")
        demand.legend(frameon=False, loc="upper right")
        demand.invert_yaxis()
        demand.set(xlim=(0, max(ratios + [100]) * 1.45), xlabel="Demand / capacity (%)",
                   title=f"Demand while tasks arrive · {load['arrival_rate_per_s']:.0f} tasks/s "
                         f"x {load['mean_execution_ms']:.0f} ms each")
        demand.grid(axis="x", alpha=0.18)
    fig.savefig(output / "bottlenecks.png", dpi=150)
    plt.close(fig)


def tasks_figure(plt, output, tasks, model):
    colors = {"Io": BLUE, "Cpu": ORANGE}
    windows = model["windows"]
    fig = plt.figure(figsize=(14, 13), layout="constrained")
    grid = fig.add_gridspec(2, len(windows), height_ratios=[1, 1.9])
    scatter = fig.add_subplot(grid[0, :])
    fig.suptitle("Following individual tasks", fontsize=16)
    for kind in sorted({task["kind"] for task in tasks}):
        group = [task for task in tasks if task["kind"] == kind]
        scatter.scatter([t["arrival_ms"] / 1000 for t in group], [t["wait_ms"] / 1000 for t in group],
                        s=9, alpha=0.65, color=colors.get(kind, GREEN), label=kind, linewidths=0)
    for title, window in windows:
        left, right = window[0]["arrival_ms"] / 1000, window[-1]["arrival_ms"] / 1000
        scatter.axvspan(left, max(right, left + 0.05), color="#94a3b8", alpha=0.18)
        scatter.text(left, 1.0, f" {title}", transform=scatter.get_xaxis_transform(),
                     va="top", fontsize=9, color="#334155")
    scatter.set(title="Every task's wait by arrival time",
                xlabel="Arrival time (seconds)", ylabel="Wait (seconds)", ylim=(0, None))
    scatter.legend(frameon=False, loc="upper left", markerscale=2, bbox_to_anchor=(0, 0.92))
    scatter.grid(alpha=0.18)

    for column, (title, window) in enumerate(windows):
        axis = fig.add_subplot(grid[1, column])
        for row, task in enumerate(window):
            arrival, start, finish = (task[k] / 1000 for k in ("arrival_ms", "start_ms", "finish_ms"))
            axis.plot([arrival, start], [row, row], color="#94a3b8", lw=1.6, solid_capstyle="butt")
            axis.plot([arrival], [row], marker="|", color="#475569", ms=7)
            axis.barh(row, finish - start, left=start, height=0.62,
                      color=colors.get(task["kind"], GREEN))
        axis.set_yticks(range(len(window)),
                        [f"#{t['task_id']} {t['kind']} ({t['cpu_cost']})" for t in window], fontsize=7)
        axis.invert_yaxis()
        axis.set(xlabel="Elapsed time (seconds)",
                 title=f"{title}: tasks in arrival order\n| arrival · grey line = waiting · bar = running")
        axis.grid(axis="x", alpha=0.18)
    fig.savefig(output / "tasks.png", dpi=150)
    plt.close(fig)


def build_model(tasks, worker_count, budget):
    segments = system_timeline(tasks, worker_count, budget)
    return {
        "segments": segments,
        "bottlenecks": bottleneck_summary(segments, worker_count),
        "load": offered_load(tasks, worker_count, budget),
        "windows": task_windows(tasks, segments),
        "bins": binned_timeline(segments),
    }


def positive_int(value):
    result = int(value)
    if result < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", nargs="?", type=Path, help="Run folder; default: latest CSVs in runs/")
    parser.add_argument("--workers", type=positive_int, default=8, help="Configured workers (default: 8)")
    parser.add_argument("--budget", type=positive_int, default=100, help="Configured budget (default: 100)")
    args = parser.parse_args()
    try:
        folder = (args.run if args.run is not None else latest_run(PROJECT / "runs")).resolve()
        tasks, samples = load_run(folder)
        if any(task["worker_id"] > args.workers for task in tasks):
            raise ValueError("A recorded worker ID exceeds --workers; supply the run's worker count.")
        stats = summarize(tasks, samples, args.workers)
        model = build_model(tasks, args.workers, args.budget)
        report = text_report(folder, stats, samples, args.workers, args.budget, model)
        output = folder / "analytics"
        output.mkdir(exist_ok=True)
        make_plots(folder, output, tasks, samples, stats, args.workers, args.budget, model)
        (output / "summary.txt").write_text(report, encoding="utf-8")
        print(report)
        figures = ["overview.png", "workers.png"]
        if tasks:
            figures += ["bottlenecks.png", "tasks.png"]
        print(f"Saved {', '.join(figures)}, and summary.txt to {output}")
    except (OSError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
