//! Task manager for the client's worker pool.
//!
//! A producer submits jobs at their scheduled times and hands each one to the
//! [`Policy`], a manager thread asks the policy which waiting job to dispatch,
//! and worker threads execute the dispatched jobs. One mutex guards the shared
//! state, including the policy and the jobs it keeps; a condition variable
//! wakes the manager when an arrival, a completion, or the end of arrivals may
//! allow another dispatch.
//!
//! A dispatched job reserves one worker slot and its cost from the moment it
//! is dispatched until it finishes. The manager stops once the producer has
//! closed arrivals and no job is waiting; the run ends when the workers have
//! finished every dispatched job.
use std::io;
use std::sync::{Arc, Condvar, Mutex, mpsc};
use std::thread;
use std::time::{Duration, Instant};

use crate::client::policy::{Capacity, Policy, WaitingTask};
use crate::client::recording::{Counters, MONITOR_INTERVAL_MS, RunReport, run_monitor};
use crate::client::workload::{CPU_BUDGET, NUM_WORKERS, Task, Workload};
use crate::solution::Solution;

struct State {
    counters: Counters,
    /// The policy keeps the jobs that have arrived but are not dispatched.
    waiting: Box<dyn Policy>,
    arrivals_closed: bool,
}

impl State {
    /// Ask the policy for the next job and reserve the resources it needs.
    fn dispatch(&mut self, free: Capacity, now: Duration) -> io::Result<Option<WaitingTask>> {
        let Some(job) = self.waiting.pop(free, now) else {
            return Ok(None);
        };
        if !free.fits(&job) {
            return Err(io::Error::other(format!(
                "policy returned task {} (cost {}) with {} free slots and {} free budget",
                job.task.id, job.task.cpu_cost, free.slots, free.budget
            )));
        }
        Solution::on_dispatch(&mut self.counters, &job.task);
        Ok(Some(job))
    }
}

pub(crate) struct Pool {
    state: Mutex<State>,
    changed: Condvar,
    started_at: Instant,
}

impl Pool {
    fn new(policy: impl Policy + 'static) -> Self {
        Self {
            state: Mutex::new(State {
                counters: Counters::default(),
                waiting: Box::new(policy),
                arrivals_closed: false,
            }),
            changed: Condvar::new(),
            started_at: Instant::now(),
        }
    }

    pub(crate) fn origin(&self) -> Instant {
        self.started_at
    }

    fn snapshot(&self) -> (Duration, Counters) {
        let state = self.state.lock().expect("pool mutex poisoned");
        (self.started_at.elapsed(), state.counters)
    }

    fn arrive(&self, task: Task) {
        let mut state = self.state.lock().expect("pool mutex poisoned");
        let arrived_at = self.started_at.elapsed();
        println!(
            "[{:>5} ms] Producer: ARRIVE task {:>2} {:?}",
            arrived_at.as_millis(),
            task.id,
            task.kind
        );
        state.counters.arrived += 1;
        state.waiting.push(WaitingTask { task, arrived_at });
        drop(state);
        self.changed.notify_one();
    }

    fn close_arrivals(&self) {
        self.state
            .lock()
            .expect("pool mutex poisoned")
            .arrivals_closed = true;
        self.changed.notify_one();
    }

    pub(crate) fn start_task(&self, worker_id: usize, task: &Task) -> Instant {
        let mut state = self.state.lock().expect("pool mutex poisoned");
        let started_at = Instant::now();
        Solution::on_start(&mut state.counters, task);
        println!(
            "[{:>5} ms] Worker {worker_id}: START task {:>2} {:?}",
            started_at.duration_since(self.started_at).as_millis(),
            task.id,
            task.kind
        );
        started_at
    }

    pub(crate) fn finish_task(&self, w: usize, t: &Task) -> Instant {
        let f = {
            let mut s = self.state.lock().unwrap();
            let f = Instant::now();
            s.counters.cpu_reserved -= t.cpu_cost;
            s.counters.workers_reserved -= 1;
            s.counters.completed += 1;
            let c = s.counters;
            println!(
                "[{:>5} ms] Worker {w}: END task {:>2} | slots {}/8, budget {}/100",
                (f - self.started_at).as_millis(),
                t.id,
                c.workers_reserved,
                c.cpu_reserved
            );
            f
        };
        self.changed.notify_one();
        f
    }
}

fn run_producer(workload: Workload, pool: Arc<Pool>, stop: mpsc::Receiver<()>) {
    for (task, offset) in workload.tasks.into_iter().zip(workload.arrival_times) {
        let delay = offset.saturating_sub(pool.started_at.elapsed());
        // A rejected policy can end the run during a gap between arrivals.
        if !matches!(
            stop.recv_timeout(delay),
            Err(mpsc::RecvTimeoutError::Timeout)
        ) {
            return;
        }
        pool.arrive(task);
    }
    println!(
        "[{:>5} ms] Producer: DONE",
        pool.started_at.elapsed().as_millis()
    );
    pool.close_arrivals();
}

fn run_manager(pool: &Pool, sender: mpsc::Sender<WaitingTask>) -> io::Result<()> {
    let mut state = pool.state.lock().expect("pool mutex poisoned");
    loop {
        if Solution::should_stop(
            &state.counters,
            state.waiting.is_empty(),
            state.arrivals_closed,
        ) {
            // Every arrived job must have left the policy through a dispatch.
            let counters = state.counters;
            if counters.dispatched < counters.arrived {
                return Err(io::Error::other(format!(
                    "policy reports no waiting jobs, but {} of {} arrived jobs were never dispatched",
                    counters.arrived - counters.dispatched,
                    counters.arrived
                )));
            }
            return Ok(());
        }
        let free = Solution::free_cap(&state.counters);
        if !state.waiting.is_empty() {
            if let Some(job) = state.dispatch(free, pool.started_at.elapsed())? {
                println!(
                    "[{:>5} ms] Manager: DISPATCH task {:>2} {:?} ({} ms, cost {}) | slots {}/{NUM_WORKERS}, budget {}/{CPU_BUDGET}",
                    pool.started_at.elapsed().as_millis(),
                    job.task.id,
                    job.task.kind,
                    job.task.duration_ms,
                    job.task.cpu_cost,
                    state.counters.workers_reserved,
                    state.counters.cpu_reserved
                );
                drop(state);
                sender.send(job).expect("worker channel closed");
                state = pool.state.lock().expect("pool mutex poisoned");
                continue;
            }
            println!(
                "[{:>5} ms] Manager: WAIT | {} waiting, {} free slots, {} free budget",
                pool.started_at.elapsed().as_millis(),
                state.waiting.len(),
                free.slots,
                free.budget
            );
            if state.arrivals_closed && state.counters.workers_reserved == 0 {
                return Err(io::Error::other(
                    "policy stalled: jobs remain but no future arrival or completion can wake it",
                ));
            }
        }
        state = pool.changed.wait(state).expect("pool mutex poisoned");
    }
}

/// Run `workload` to completion with `policy` keeping the waiting jobs and
/// choosing each dispatch.
pub(crate) fn run_workload(
    workload: Workload,
    policy: impl Policy + 'static,
) -> io::Result<RunReport> {
    let Workload {
        tasks,
        arrival_times,
    } = &workload;
    assert_eq!(
        tasks.len(),
        arrival_times.len(),
        "one arrival time per task"
    );
    assert!(arrival_times.is_sorted(), "arrival times must not decrease");
    // Reject impossible requests before spawning threads, rather than wait forever.
    for task in tasks {
        assert!(task.cpu_cost <= CPU_BUDGET, "task cost exceeds CPU budget");
    }
    let pool = Arc::new(Pool::new(policy));
    let (monitor_stop, stop_receiver) = mpsc::channel();
    let monitor_pool = Arc::clone(&pool);
    let monitor = thread::spawn(move || {
        run_monitor(
            || monitor_pool.snapshot(),
            stop_receiver,
            Duration::from_millis(MONITOR_INTERVAL_MS),
        )
    });
    let (sender, receiver) = mpsc::channel();
    let receiver = Arc::new(Mutex::new(receiver));
    let mut workers = Vec::new();
    for worker_id in 1..=NUM_WORKERS {
        let receiver = Arc::clone(&receiver);
        let pool = Arc::clone(&pool);
        workers.push(thread::spawn(move || {
            Solution::run_worker(worker_id, receiver, pool)
        }));
    }
    let (producer_stop, stop_receiver) = mpsc::channel();
    let producer_pool = Arc::clone(&pool);
    let producer = thread::spawn(move || run_producer(workload, producer_pool, stop_receiver));
    let dispatch = run_manager(&pool, sender);
    drop(producer_stop);
    producer.join().expect("producer thread panicked");
    let mut records = Vec::new();
    for worker in workers {
        records.extend(worker.join().expect("worker thread panicked"));
    }
    monitor_stop.send(()).expect("monitor channel closed");
    let samples = monitor.join().expect("monitor thread panicked");
    dispatch?;
    records.sort_by_key(|record| record.id);
    let (_, counters) = pool.snapshot();
    Ok(RunReport {
        counters,
        tasks: records,
        samples,
    })
}

#[cfg(test)]
mod tests;
