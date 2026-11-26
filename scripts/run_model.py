"""Reconstruct execution intervals and infer possible reasons for waiting.

CSV arrival, start, and finish times are rounded to 0.001 ms. They identify
tasks awaiting start and executing between recorded events. Dispatch times
are absent: a task awaiting start may already hold a slot and budget. State
labels therefore describe an execution-only model, not measured manager
decisions or proof of avoidable delay. Monitor counters separately include
resources reserved before start, but are only periodic snapshots.

All functions here are pure and work on the task dictionaries that
analyze_run.read_csv produces.
"""

from collections import Counter
import heapq
from itertools import groupby
from statistics import mean

# Inferred states, checked in this order. Costs include only executing tasks.
STATES = {
    "nothing_waiting": "Nothing awaiting start",
    "slots_full": "All workers executing",
    "budget_full": "No waiting task fits execution-only budget",
    "head_blocked": "Possible head-of-line block: a later task fits",
    "head_fits": "Oldest task fits; dispatch state unknown",
}


def system_timeline(tasks, worker_count, budget):
    """Split the run into segments during which nothing changes.

    Segments cover first recorded arrival through last recorded finish.
    "Waiting" means arrived but not started; "budget" sums executing-task
    costs. The earliest arrival still awaiting start need not be the next
    task to dispatch: it could already be dispatched and reserved. Equal
    rounded arrival times are ordered by task ID, matching this producer.
    """
    events = []
    for task in tasks:
        events += [(task["arrival_ms"], "arrive", task),
                   (task["start_ms"], "start", task),
                   (task["finish_ms"], "finish", task)]
    events.sort(key=lambda event: event[0])

    waiting_heap = []  # (arrival, task_id, cost) with lazy removal
    started = set()
    waiting_costs = Counter()
    waiting_kinds = Counter()
    running_kinds = Counter()
    running_budget = Counter()
    segments = []
    times = [time for time, _ in groupby(events, key=lambda event: event[0])]
    # Apply all events at one instant together; only the state between
    # instants matters, so the order within an instant does not.
    for index, (time, group) in enumerate(groupby(events, key=lambda event: event[0])):
        for _, action, task in group:
            kind, cost = task["kind"], task["cpu_cost"]
            if action == "arrive":
                heapq.heappush(waiting_heap, (task["arrival_ms"], task["task_id"], cost))
                waiting_costs[cost] += 1
                waiting_kinds[kind] += 1
            elif action == "start":
                started.add(task["task_id"])
                waiting_costs[cost] -= 1
                waiting_kinds[kind] -= 1
                running_kinds[kind] += 1
                running_budget[kind] += cost
            else:
                running_kinds[kind] -= 1
                running_budget[kind] -= cost
        if index + 1 == len(times):
            break
        while waiting_heap and waiting_heap[0][1] in started:
            heapq.heappop(waiting_heap)
        running = sum(running_kinds.values())
        used = sum(running_budget.values())
        waiting = sum(waiting_kinds.values())
        if waiting == 0:
            state = "nothing_waiting"
        elif running >= worker_count:
            state = "slots_full"
        else:
            head_cost = waiting_heap[0][2]
            free = budget - used
            if head_cost <= free:
                state = "head_fits"
            elif any(cost <= free and count - (cost == head_cost) > 0
                     for cost, count in waiting_costs.items()):
                state = "head_blocked"
            else:
                state = "budget_full"
        segments.append({
            "start_ms": time, "end_ms": times[index + 1], "state": state,
            "running": +running_kinds, "budget": +running_budget,
            "waiting": +waiting_kinds, "running_total": running,
            "waiting_total": waiting, "budget_total": used,
        })
    return segments


def bottleneck_summary(segments, worker_count):
    """Time in each inferred state and non-executing worker time while work waited.

    The idle_worker_ms field counts workers without a recorded execution
    interval while at least one task awaited start. It can include reserved
    slots and is not an estimate of recoverable work or runtime savings.
    """
    total_ms = sum(s["end_ms"] - s["start_ms"] for s in segments)
    result = {}
    for state in STATES:
        chosen = [s for s in segments if s["state"] == state]
        time_ms = sum(s["end_ms"] - s["start_ms"] for s in chosen)
        idle = sum((worker_count - s["running_total"]) * (s["end_ms"] - s["start_ms"])
                   for s in chosen if s["waiting_total"] > 0)
        result[state] = {
            "time_ms": time_ms,
            "percent": time_ms / total_ms * 100 if total_ms else 0.0,
            "idle_worker_ms": idle,
        }
    return result


def offered_load(tasks, worker_count, budget):
    """How much capacity the workload asks for, on average, while it arrives.

    Arrival rate = (tasks - 1) / (last arrival - first arrival).
    Workers needed = arrival rate x mean execution time.
    Budget needed  = arrival rate x mean(execution time x cost).
    These rate-times-service estimates test necessary aggregate capacity
    constraints if the observed averages persist. They omit pre-start
    reservations. Ratios <= 1 do not establish schedulability: integer
    packing, dispatch order and bursts can still cause queues. Ratios > 1 do
    not imply the queue increases at every instant in a finite run.
    """
    arrivals = sorted(task["arrival_ms"] for task in tasks)
    if len(arrivals) < 2 or arrivals[-1] <= arrivals[0]:
        return None
    rate_per_ms = (len(arrivals) - 1) / (arrivals[-1] - arrivals[0])
    workers_needed = rate_per_ms * mean(task["execution_ms"] for task in tasks)
    budget_needed = rate_per_ms * mean(task["execution_ms"] * task["cpu_cost"] for task in tasks)
    return {
        "arrival_rate_per_s": rate_per_ms * 1000,
        "mean_gap_ms": 1 / rate_per_ms,
        "mean_execution_ms": mean(task["execution_ms"] for task in tasks),
        "workers_needed": workers_needed,
        "workers_ratio": workers_needed / worker_count,
        "budget_needed": budget_needed,
        "budget_ratio": budget_needed / budget,
    }


def task_windows(tasks, segments, size=40):
    """Two runs of consecutive tasks (by arrival) worth looking at closely.

    The second ends with the last arrival at or before the peak number of
    tasks awaiting start. Windows can overlap. Omit the second if it would
    duplicate the first; empty input has no windows.
    """
    by_arrival = sorted(tasks, key=lambda task: (task["arrival_ms"], task["task_id"]))
    if not by_arrival:
        return []
    windows = [("First tasks", by_arrival[:size])]
    if len(by_arrival) > size and segments:
        busiest = max(segments, key=lambda s: s["waiting_total"])
        last = max(i for i, task in enumerate(by_arrival)
                   if task["arrival_ms"] <= busiest["start_ms"])
        first = max(0, last - size + 1)
        if first > 0:
            windows.append(("Peak waiting", by_arrival[first:last + 1]))
    return windows


def binned_timeline(segments, bin_count=150):
    """Time-weighted averages of the timeline over equal time bins.

    Event-level step charts flicker too fast to read over a long run. Each bin
    reports the average running tasks and budget per class, and the share
    of the bin spent in each state (shares in a bin sum to 1).
    """
    if not segments:
        return {"edges": [], "running": [], "budget": [], "states": []}
    origin, end = segments[0]["start_ms"], segments[-1]["end_ms"]
    width = (end - origin) / bin_count
    if width <= 0:
        return {"edges": [], "running": [], "budget": [], "states": []}
    running = [Counter() for _ in range(bin_count)]
    budget = [Counter() for _ in range(bin_count)]
    states = [Counter() for _ in range(bin_count)]
    for segment in segments:
        first = int((segment["start_ms"] - origin) / width)
        for index in range(max(first, 0), bin_count):
            low = origin + index * width
            overlap = min(segment["end_ms"], low + width) - max(segment["start_ms"], low)
            if overlap <= 0:
                if low >= segment["end_ms"]:
                    break
                continue
            share = overlap / width
            for kind, count in segment["running"].items():
                running[index][kind] += count * share
            for kind, units in segment["budget"].items():
                budget[index][kind] += units * share
            states[index][segment["state"]] += share
    return {
        "edges": [origin + index * width for index in range(bin_count + 1)],
        "running": running, "budget": budget, "states": states,
    }
