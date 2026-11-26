# Job service: client documentation

This repository contains our job-processing service. We provide the workload
model, the dispatch interface, the recording, and the task manager. Your team
provides the dispatch policy that decides which waiting job runs next.

## What the service does

Jobs arrive over time. While a job is dispatched, it needs one worker and part
of a shared budget. The task manager keeps the waiting jobs in the dispatch
policy and sends a job to a worker whenever the policy picks one that fits.

## Workload and limits

These are fixed. They describe our real traffic.

| Setting | Value |
| --- | --- |
| Jobs per run | 1,000 |
| Job kinds | `Io` (about 70%, cost 10) and `Cpu` (about 30%, cost 35) |
| Durations | Random, exponential, mean 200 ms, at least 1 ms |
| Arrivals | Random gaps, exponential, mean 20 ms; the first job is due at time zero |
| Workers | 8 |
| Budget | 100 units |

Both kinds run the same CPU-bound loop for their duration. The kind only sets
the modeled cost: budget units are a scheduling limit, not a measurement of CPU
usage.

## What the task manager guarantees

1. A dispatched job reserves one worker slot and its cost from the moment it is
   dispatched until it finishes.
2. Reserved slots never exceed 8, and reserved budget never exceeds 100.
3. Workers run jobs in parallel; each worker runs one job at a time.
4. Every submitted job is dispatched exactly once and finishes.
5. The manager keeps running through quiet periods. It stops only after the
   producer has submitted every job and no job is waiting.

## How a run works

```
producer ──push──▶ dispatch policy ──pop──▶ manager ──channel──▶ workers 1–8
                   (waiting jobs)                                     │
monitor ◀─────────────── counters, sampled every 100 ms ◀─────────────┘
```

- **Producer:** submits each job at its planned time (late if the machine is
  busy, never early) and closes arrivals after the last job.
- **Manager:** whenever something changes (an arrival, a finished job, or the
  end of arrivals), asks the policy for a job that fits the free capacity,
  reserves the job's slot and cost, and sends it to the workers.
- **Workers:** take one job at a time from the channel, run it, and release its
  slot and cost when it finishes.
- **Monitor:** samples the counters every 100 ms for the run records.

One mutex guards all shared state, including the policy and the jobs it keeps.
A condition variable wakes the manager when an arrival, a finished job, or the
end of arrivals may allow another dispatch.

## The dispatch policy (`src/client/policy.rs`)

The policy owns the waiting jobs. It may store them in any data structure and
return them in any order.

```rust
pub(crate) trait Policy: Send {
    fn push(&mut self, job: WaitingTask);
    fn pop(&mut self, free: Capacity, now: Duration) -> Option<WaitingTask>;
    fn len(&self) -> usize;
}
```

- `push` is called once for each job as it arrives, in arrival order.
- `pop` returns a job that fits in `free` (see `Capacity::fits`), or `None` to
  wait. After `None`, the manager calls `pop` again after the next arrival,
  finished job, or end of arrivals.
- `len` is the number of jobs stored and not yet returned by `pop`.
- The manager calls these methods while holding its lock, so a policy needs no
  locking of its own. Every call delays the rest of the service, so keep them
  quick.

A `WaitingTask` carries the job's ID, kind, requested duration, cost, and
actual arrival time. `now` is the time since the run started.

The run ends with an error if the policy:

- returns a job that does not fit;
- returns `None` while jobs wait, no job is running, and arrivals are closed;
- reports no waiting jobs while some arrived jobs were never returned.

The reference policy `Baseline` in `src/tests.rs` keeps one queue and
dispatches the oldest job when it fits.

## Outputs

`cargo run --release` runs one workload and prints a summary: jobs completed,
the time until the last job finished, average wait and turnaround, and peak and
final reservations. It saves two CSV files in a new directory
`runs/<time>-<process id>/`:

- `task_timings.csv`: one row per job, with its arrival, start, and finish
  times, measured from the start of the run.
- `monitor.csv`: one row per monitor sample. `waiting_for_dispatch` is
  arrived − dispatched, `waiting_for_worker` is dispatched − started, and
  `running` is started − completed.

## Code layout

| Path | Contents |
| --- | --- |
| `src/client/workload.rs` | Jobs, arrival schedule, limits, and how a job runs |
| `src/client/policy.rs` | `Policy`, `WaitingTask`, and `Capacity` |
| `src/client/recording.rs` | Counters, timings, the monitor, and CSV export |
| `src/engine.rs` | Task manager: producer, manager, and workers |
| `src/main.rs` | Runs one workload and saves the records |
| `src/tests.rs`, `src/engine/tests.rs` | Acceptance tests |
| `src/solution.rs` | Your team's dispatch policy |

Please do not change `src/client/` or `src/main.rs`: the workload, limits, and
recording define the service.

## Tests

```sh
cargo test --all-targets
```

To compare your policy with `Baseline` on the same generated jobs and arrival
times, run:

```sh
cargo test --release compare_solution_with_baseline -- --ignored --nocapture
```

It prints both completion times and where each run's CSV files were saved.
