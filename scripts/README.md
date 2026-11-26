# Run analytics

This is an offline analysis tool. It reads the two CSVs after the Rust program
finishes, so plotting does not affect task processing.

From the project root, set up Python once (Python 3.10 or newer):

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r scripts/requirements.txt
```

Generate a run and analyze it:

```bash
cargo run --release
.venv/bin/python scripts/analyze_run.py
```

The current Rust workload contains 1,000 tasks. Each task independently has a
70% probability of being IO-class and a 30% probability of being CPU-class, using
`rand` with automatic randomness and no fixed seed setting. Actual counts and
ordering vary between runs. Task durations are also random (exponential, mean
200 ms, whole milliseconds, at least 1 ms), so most tasks are short and a few
run well over a second; both classes draw from the same distribution and
perform CPU work for a target elapsed duration. There are eight workers and a
budget of 100 units; IO-class tasks cost 10 and CPU-class tasks cost 35. These
costs are scheduling limits, not measured hardware utilization.

After the first task, which is scheduled at time zero, scheduled arrival gaps
are exponential with mean 20 ms. All arrival times are drawn before the run
starts. The producer sleeps until each scheduled time, so lateness on one
submission does not shift every later deadline. Actual submissions can be late
and can bunch up as the producer catches up. The CSV records actual submission
times, not the planned schedule. The program prints the generated counts and schedule,
and the analytics report recovers the actual mix from the task CSV.

Without an argument, the script selects the folder with the most recently
modified `task_timings.csv` that also contains `monitor.csv`. To choose a run:

```bash
.venv/bin/python scripts/analyze_run.py runs/1794237373551-20751
```

The script creates an `analytics` folder inside that run:

- `overview.png`: arrivals and completions, waiting queues, task timings, and
  reserved scheduling budget. Up to 100 tasks, timings use individual stacked
  waiting/execution bars. Larger runs use a cumulative waiting-time distribution
  for each class, with each class normalized to 100%. For example, a curve reaching
  80% at 2 seconds means 80% of that class waited at most 2 seconds.
- `workers.png`: up to 100 tasks, execution intervals for all workers, with task
  IDs shown when they fit. Larger runs use an occupancy heatmap with exactly 100
  equal time intervals and one row per worker. Color shows the fraction of that
  interval spent executing. A partially occupied interval can contain several
  short jobs or idle gaps. Completed task counts are stacked by IO/CPU class below.
- `bottlenecks.png`: executing tasks and their costs by class, inferred waiting
  states, non-executing worker time, and estimated demand versus capacity.
  Read the model assumptions below before attributing delays to the scheduler.
- `tasks.png`: individual tasks.
  - Top: every task's wait against its arrival time. Use the queue chart to
    check whether increasing waits coincide with a growing backlog.
  - Bottom: up to two close-ups of at most 40 consecutive tasks in arrival
    order: the first tasks, and tasks arriving up to the peak number awaiting
    start. Windows can overlap; the second is omitted if it duplicates the
    first. A tick marks arrival, a grey line the wait, and a colored bar the run.
- `summary.txt`: throughput, mean/median/p95/max wait, mean execution and
  turnaround, actual class counts and percentages, waiting times by class,
  load estimates, time and non-executing worker-seconds per inferred state,
  sampled peaks, final counters, and per-worker occupancy.

### Waiting-state model and its limits

`scripts/run_model.py` reconstructs execution intervals from arrival, start,
and finish times rounded to 0.001 ms in the CSV. In this model, a task is
"waiting" from arrival until start and "executing" from start until finish.
The model sums the costs of executing tasks to estimate occupied budget.

The manager actually reserves a worker slot and budget **before** the worker
starts. Dispatch times are not recorded, so an arrived task awaiting start
may already hold those resources. The oldest such task may already have been
dispatched. Consequently, these state labels are inferences from an
execution-only model, not measurements of the manager's decisions:

| State | Meaning |
|---|---|
| None awaiting start | Every recorded arrival has already started. |
| All workers executing | All workers have an execution interval at this time. |
| No task fits | No task awaiting start fits the budget remaining after executing-task costs. |
| Possible head-of-line block | The oldest task awaiting start does not fit that estimated headroom, but a later one would. |
| Oldest task fits | The oldest task awaiting start fits the execution-only model; its actual dispatch state is unknown. |

States are checked in the table's order. Equal rounded arrival timestamps are
ordered by task ID, matching this producer. State percentages cover the first
recorded arrival through the last recorded finish; the overall report runtime
can include startup and the final monitor snapshot as well.

Non-executing worker-seconds add up workers without a recorded execution
interval x time, counted only while some task awaited start. This can include
workers with reserved tasks. It does not measure avoidable delay, recoverable
capacity, or the runtime improvement a different scheduler would achieve.

The monitor CSV independently samples actual reserved slots and budget, as well
as counts waiting for dispatch and waiting for a worker. The overview chart's
budget line uses those reservations. The bottleneck chart uses executing-task
costs, so the two budget curves need not agree between dispatch and start.

### Demand estimates

Arrival rate = (tasks - 1) / (last arrival - first arrival). Estimated worker
demand = arrival rate x mean execution time. Estimated budget demand = arrival
rate x mean(execution time x cost). These rate-times-service calculations use
observed averages and omit pre-start reservations.

A ratio above 100% means those average rates would exceed aggregate capacity
if sustained. A finite random run can still have gaps in which its queue
shrinks, and it can drain after arrivals stop. Ratios at or below 100% only pass
necessary aggregate checks: resource packing, dispatch order, and bursts can still
cause queues or prevent the scheduler from keeping up.

For example, 12 CPU-class tasks per second, each running 200 ms at cost 35,
ask for 2.4 workers and 84 budget units on average. Both are below the limits,
but only two such tasks fit at once, giving at most 10 completions per second.

### Questions to ask the plots

- Does estimated demand exceed aggregate capacity? Inspect `bottlenecks.png`.
- Which constraints appear to bind: worker slots, budget, or dispatch order?
- Where does the model suggest possible head-of-line blocking? Inspect those tasks in
  `tasks.png`; timing alone does not establish dispatch order or attainable speedup.
- Do CPU and IO tasks wait differently? Should they?

Nonempty runs produce four figures; empty runs produce only the overview and
worker charts. Figure sizes do not grow with the number of tasks.
All task records contribute to the distributions and heatmap; aggregation does
not discard or rewrite any CSV records.

Re-running analysis replaces these outputs, preserving the input CSVs.
Everything under `runs/`, and the Python environment, stays out of Git.

## Interpreting the results

Job makespan measures time from the simulation origin through the last job's
finish. Use it to compare scheduling policies on the same planned workload.

Wait is arrival to start. Execution is start to finish. Turnaround is their sum.
The p95 wait uses the nearest-rank method: at least 95% of recorded waits are at
or below this value. An empty run reports zero timing statistics.

Throughput divides completed task records by elapsed time from the run's origin
to its last monitor snapshot (or last task finish, if later). Worker occupancy
divides that worker's summed execution intervals by the same elapsed time.
These are wall-clock intervals, not measured CPU time. Both `Io` and `Cpu`
scheduling classes perform CPU work.

Monitor charts connect periodic snapshots with step lines; changes can happen
between samples. Their peaks are sampled peaks, not guaranteed true maxima.
The worker timeline and heatmap use the rounded task timestamps instead. The
heatmap divides each task interval across the bins it overlaps, preserving total
execution time rather than sampling one instant per bin.

Workers may start or finish jobs in a different order than they were dispatched.
The CSVs do not include individual dispatch timestamps, so these plots alone
cannot show dispatch order.

The CSVs do not store configured limits. The script defaults to the current
eight workers and budget 100; if those settings change, pass matching values:

```bash
.venv/bin/python scripts/analyze_run.py --workers 12 --budget 150
```

Check the Rust processor and the analytics calculations:

```bash
cargo fmt -- --check
cargo test --all-targets
.venv/bin/python -m unittest discover -s scripts -p 'test_*.py'
```
