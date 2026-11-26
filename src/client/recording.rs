//! Provided by the client. Do not modify.
//!
//! The records every run must produce: per-task timings, periodic snapshots
//! of the task manager's counters, and their CSV exports.
use std::fs::{self, File};
use std::io::{self, BufWriter, Write};
use std::path::PathBuf;
use std::sync::mpsc;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use super::workload::TaskKind;

/// How often the monitor samples the task manager's counters.
pub(crate) const MONITOR_INTERVAL_MS: u64 = 100;

/// Counters the task manager keeps up to date during a run.
#[derive(Clone, Copy, Debug, Default)]
pub(crate) struct Counters {
    /// Jobs submitted by the producer so far.
    pub arrived: usize,
    /// Jobs handed to a worker; each reserves one slot and its cost.
    pub dispatched: usize,
    /// Jobs a worker has begun executing.
    pub started: usize,
    /// Budget units currently reserved by dispatched, unfinished jobs.
    pub cpu_reserved: u32,
    /// Worker slots currently reserved by dispatched, unfinished jobs.
    pub workers_reserved: usize,
    /// Jobs finished.
    pub completed: usize,
    /// Highest `workers_reserved` seen during the run.
    pub peak_workers: usize,
    /// Highest `cpu_reserved` seen during the run.
    pub peak_cpu: u32,
}

/// Timings of one finished job, measured from the start of the run.
pub(crate) struct TaskRecord {
    pub id: u32,
    pub kind: TaskKind,
    pub worker_id: usize,
    pub cpu_cost: u32,
    pub requested_duration_ms: u64,
    pub arrival: Duration,
    pub start: Duration,
    pub finish: Duration,
}

impl TaskRecord {
    /// Time from arrival until a worker started the job.
    pub fn wait(&self) -> Duration {
        self.start - self.arrival
    }

    /// Time a worker spent running the job.
    pub fn execution(&self) -> Duration {
        self.finish - self.start
    }

    /// Time from arrival until the job finished.
    pub fn turnaround(&self) -> Duration {
        self.finish - self.arrival
    }
}

/// One snapshot of the counters, taken by the monitor.
pub(crate) struct MonitorSample {
    pub elapsed: Duration,
    pub counters: Counters,
}

/// Everything one run produces.
pub(crate) struct RunReport {
    pub counters: Counters,
    pub tasks: Vec<TaskRecord>,
    pub samples: Vec<MonitorSample>,
}

pub(crate) fn milliseconds(duration: Duration) -> f64 {
    duration.as_secs_f64() * 1000.0
}

impl RunReport {
    /// Time from simulation start until the final job finishes.
    pub fn makespan(&self) -> Duration {
        let mut m = Duration::ZERO;
        for x in &self.tasks {
            if x.finish > m {
                m = x.finish;
            }
        }
        m
    }

    pub fn average_wait_ms(&self) -> f64 {
        let n = self.tasks.len();
        if n == 0 {
            return 0.0;
        }
        let mut s = 0.0;
        for x in &self.tasks {
            s += milliseconds(x.wait());
        }
        s / n as f64
    }

    /// Mean turnaround in milliseconds; zero for an empty run.
    pub fn average_turnaround_ms(&self) -> f64 {
        if self.tasks.is_empty() {
            return 0.0;
        }
        self.tasks
            .iter()
            .map(|task| milliseconds(task.turnaround()))
            .sum::<f64>()
            / self.tasks.len() as f64
    }

    /// Write one CSV row per task.
    pub fn write_task_csv(&self, mut writer: impl Write) -> io::Result<()> {
        writeln!(
            writer,
            "task_id,kind,worker_id,cpu_cost,requested_duration_ms,arrival_ms,start_ms,finish_ms,wait_ms,execution_ms,turnaround_ms"
        )?;
        for task in &self.tasks {
            writeln!(
                writer,
                "{},{:?},{},{},{},{:.3},{:.3},{:.3},{:.3},{:.3},{:.3}",
                task.id,
                task.kind,
                task.worker_id,
                task.cpu_cost,
                task.requested_duration_ms,
                milliseconds(task.arrival),
                milliseconds(task.start),
                milliseconds(task.finish),
                milliseconds(task.wait()),
                milliseconds(task.execution()),
                milliseconds(task.turnaround())
            )?;
        }
        writer.flush()
    }

    /// Write one CSV row per monitor sample.
    pub fn write_monitor_csv(&self, mut writer: impl Write) -> io::Result<()> {
        writeln!(
            writer,
            "elapsed_ms,arrived,dispatched,started,completed,waiting_for_dispatch,waiting_for_worker,running,workers_reserved,cpu_reserved"
        )?;
        for sample in &self.samples {
            let state = sample.counters;
            writeln!(
                writer,
                "{:.3},{},{},{},{},{},{},{},{},{}",
                milliseconds(sample.elapsed),
                state.arrived,
                state.dispatched,
                state.started,
                state.completed,
                state.arrived - state.dispatched,
                state.dispatched - state.started,
                state.started - state.completed,
                state.workers_reserved,
                state.cpu_reserved
            )?;
        }
        writer.flush()
    }

    /// Save both CSVs in a new directory under `runs/` and return its path.
    pub fn save_csv(&self) -> io::Result<PathBuf> {
        let timestamp = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_err(io::Error::other)?;
        let directory = PathBuf::from(format!(
            "runs/{}-{}",
            timestamp.as_millis(),
            std::process::id()
        ));
        fs::create_dir_all("runs")?;
        fs::create_dir(&directory)?; // A new directory preserves earlier runs.
        self.write_task_csv(BufWriter::new(File::create(
            directory.join("task_timings.csv"),
        )?))?;
        self.write_monitor_csv(BufWriter::new(File::create(directory.join("monitor.csv"))?))?;
        Ok(directory)
    }
}

/// Sample `snapshot` every `interval` until `stop` receives a message or
/// disconnects, then take one final sample.
pub(crate) fn run_monitor(
    snapshot: impl Fn() -> (Duration, Counters),
    stop: mpsc::Receiver<()>,
    interval: Duration,
) -> Vec<MonitorSample> {
    // At run time zero, before any tasks are submitted, all counters are zero.
    let mut samples = vec![MonitorSample {
        elapsed: Duration::ZERO,
        counters: Counters::default(),
    }];
    loop {
        // A stop message wakes the monitor immediately, even between samples.
        let stopping = match stop.recv_timeout(interval) {
            Ok(()) | Err(mpsc::RecvTimeoutError::Disconnected) => true,
            Err(mpsc::RecvTimeoutError::Timeout) => false,
        };
        let sample = {
            let (elapsed, counters) = snapshot();
            MonitorSample { elapsed, counters }
        };
        let state = sample.counters;
        println!(
            "[{:>5} ms] Monitor: pending {}, assigned {}, running {}, budget {}, completed {}",
            sample.elapsed.as_millis(),
            state.arrived - state.dispatched,
            state.dispatched - state.started,
            state.started - state.completed,
            state.cpu_reserved,
            state.completed
        );
        samples.push(sample);
        if stopping {
            break; // Include a final snapshot after all workers have finished.
        }
    }
    samples
}
