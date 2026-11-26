//! Provided by the client. Do not modify.
//!
//! The client's jobs, their arrival schedule, and the capacity limits.
use std::collections::VecDeque;
use std::hint::black_box;
use std::time::{Duration, Instant};

/// Worker threads in the pool; each runs one job at a time.
pub(crate) const NUM_WORKERS: usize = 8;
/// Jobs in one run.
const NUM_TASKS: u32 = 1000;
/// Chance that a generated job is an `Io` job.
const IO_PROBABILITY: f64 = 0.7;
/// Mean requested run time of a job.
const MEAN_TASK_DURATION_MS: u64 = 200;
/// Mean gap between planned arrivals.
const MEAN_ARRIVAL_INTERVAL_MS: u64 = 20;
/// Budget units shared by all dispatched, unfinished jobs.
pub(crate) const CPU_BUDGET: u32 = 100;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum TaskKind {
    // Scheduling classes: both kinds execute the same CPU workload.
    Io,
    Cpu,
}

/// One job.
#[derive(Clone, Debug)]
pub(crate) struct Task {
    pub id: u32,
    pub kind: TaskKind,
    /// Requested run time in milliseconds.
    pub duration_ms: u64,
    /// Budget units the job reserves while dispatched: 10 for Io, 35 for Cpu.
    pub cpu_cost: u32,
}

impl Task {
    /// Perform the job on the calling thread: keep it busy for `duration_ms`
    /// of wall time. Both kinds run the same CPU-bound loop; the kind only
    /// sets the modeled cost.
    pub fn run(&self) {
        busy_work(Duration::from_millis(self.duration_ms));
    }
}

fn busy_work(duration: Duration) {
    let started_at = Instant::now();
    let mut value = 1_u64;

    // Target elapsed time; the operating system still schedules each thread.
    while started_at.elapsed() < duration {
        // Batch arithmetic so checking the clock does not dominate the work.
        for _ in 0..1000 {
            value = black_box(value.wrapping_mul(3).wrapping_add(1));
        }
    }
}

/// Generate once and clone to replay the same jobs and planned arrivals.
#[derive(Clone)]
pub(crate) struct Workload {
    pub tasks: VecDeque<Task>,
    pub arrival_times: Vec<Duration>,
}

/// Exponential gaps with the given mean (a Poisson arrival process).
/// The first task is scheduled at time zero; actual submissions may be late.
pub(crate) fn random_arrival_times(count: usize, mean_gap: Duration) -> Vec<Duration> {
    let mut now = Duration::ZERO;
    let mut times = Vec::with_capacity(count);
    for index in 0..count {
        if index > 0 {
            now += exponential_sample(mean_gap);
        }
        times.push(now);
    }
    times
}

/// One exponentially distributed value with the given mean.
fn exponential_sample(mean: Duration) -> Duration {
    // Inverse transform sampling: 1 - u lies in (0, 1], so ln is finite.
    let u: f64 = rand::random();
    mean.mul_f64(-(1.0 - u).ln())
}

/// Exponential task duration in whole milliseconds, at least 1 ms.
pub(crate) fn random_duration_ms(mean: Duration) -> u64 {
    (exponential_sample(mean).as_secs_f64() * 1000.0)
        .round()
        .max(1.0) as u64
}

/// The client's workload: 1000 jobs with random kinds, durations, and arrivals.
pub(crate) fn generate_workload() -> Workload {
    let mut tasks = VecDeque::new();
    // Describe the workload; the producer submits these tasks over time.
    for id in 1..=NUM_TASKS {
        // Independent choices; the actual mix varies on every run.
        let (kind, cpu_cost) = if rand::random_bool(IO_PROBABILITY) {
            (TaskKind::Io, 10)
        } else {
            (TaskKind::Cpu, 35)
        };
        tasks.push_back(Task {
            id,
            kind,
            duration_ms: random_duration_ms(Duration::from_millis(MEAN_TASK_DURATION_MS)),
            cpu_cost,
        });
    }
    let arrival_times =
        random_arrival_times(tasks.len(), Duration::from_millis(MEAN_ARRIVAL_INTERVAL_MS));
    Workload {
        tasks,
        arrival_times,
    }
}

/// Print a summary of a generated workload.
pub(crate) fn describe(workload: &Workload) {
    let Workload {
        tasks,
        arrival_times,
    } = workload;
    println!("Task manager: {NUM_TASKS} tasks, {NUM_WORKERS} workers, budget {CPU_BUDGET}");
    let durations: Vec<u64> = tasks.iter().map(|task| task.duration_ms).collect();
    println!(
        "Durations: random, mean {MEAN_TASK_DURATION_MS} ms; generated mean {:.1} ms, shortest {} ms, longest {} ms.",
        durations.iter().sum::<u64>() as f64 / durations.len().max(1) as f64,
        durations.iter().min().copied().unwrap_or_default(),
        durations.iter().max().copied().unwrap_or_default()
    );
    let mut k = 0;
    for x in tasks {
        if x.cpu_cost == 10 {
            k += 1;
        }
    }
    println!(
        "IO probability: {:.0}%; generated {k} IO and {} CPU tasks.",
        IO_PROBABILITY * 100.0,
        tasks.len() - k
    );
    let last_arrival = arrival_times.last().copied().unwrap_or_default();
    println!(
        "Arrivals: random gaps, mean {MEAN_ARRIVAL_INTERVAL_MS} ms; first task scheduled at time zero."
    );
    println!(
        "Scheduled: last arrival at {:.2} s; scheduled mean gap {:.2} ms.",
        last_arrival.as_secs_f64(),
        (last_arrival.as_secs_f64() * 1000.0) / (tasks.len().max(2) - 1) as f64
    );
}
