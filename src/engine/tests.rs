//! Provided by the client: tests for dispatch decisions and manager shutdown
//! on small batches, each driven by a small policy written for the test.
use super::{Pool, run_manager};
use crate::client::{
    policy::{Capacity, Policy, WaitingTask},
    workload::{NUM_WORKERS, Task, TaskKind},
};
use std::collections::VecDeque;
use std::sync::{
    Arc,
    mpsc::{self, Receiver, RecvTimeoutError},
};
use std::{io, thread, time::Duration};

const TIMEOUT: Duration = Duration::from_secs(2);
const QUIET_INTERVAL: Duration = Duration::from_millis(20);

fn job(id: u32, cost: u32) -> Task {
    Task {
        id,
        kind: TaskKind::Io,
        duration_ms: 20,
        cpu_cost: cost,
    }
}

/// Test policy: keeps jobs in arrival order and lets `choose` name the index
/// of the job to dispatch.
struct ByIndex<F> {
    waiting: VecDeque<WaitingTask>,
    choose: F,
}

impl<F> Policy for ByIndex<F>
where
    F: FnMut(&VecDeque<WaitingTask>, Capacity) -> Option<usize> + Send,
{
    fn push(&mut self, job: WaitingTask) {
        self.waiting.push_back(job);
    }

    fn pop(&mut self, free: Capacity, _now: Duration) -> Option<WaitingTask> {
        let index = (self.choose)(&self.waiting, free)?;
        self.waiting.remove(index)
    }

    fn len(&self) -> usize {
        self.waiting.len()
    }
}

fn by_index<F>(choose: F) -> ByIndex<F>
where
    F: FnMut(&VecDeque<WaitingTask>, Capacity) -> Option<usize> + Send,
{
    ByIndex {
        waiting: VecDeque::new(),
        choose,
    }
}

/// Dispatch the oldest waiting job when it fits; otherwise wait.
fn oldest(waiting: &VecDeque<WaitingTask>, free: Capacity) -> Option<usize> {
    waiting.front().filter(|job| free.fits(job)).map(|_| 0)
}

/// Test policy that loses every job it receives.
struct Forgetful;

impl Policy for Forgetful {
    fn push(&mut self, _job: WaitingTask) {}

    fn pop(&mut self, _free: Capacity, _now: Duration) -> Option<WaitingTask> {
        None
    }

    fn len(&self) -> usize {
        0
    }
}

fn start_manager(pool: &Arc<Pool>) -> (Receiver<WaitingTask>, thread::JoinHandle<io::Result<()>>) {
    let (tx, rx) = mpsc::channel();
    let pool = pool.clone();
    (rx, thread::spawn(move || run_manager(&pool, tx)))
}

fn run(pool: &Pool, job: &WaitingTask) {
    pool.start_task(1, &job.task);
    pool.finish_task(1, &job.task);
}

#[test]
fn budget_wait() {
    let pool = Arc::new(Pool::new(by_index(oldest)));
    for (id, cost) in [(1, 60), (2, 60), (3, 10)] {
        pool.arrive(job(id, cost));
    }
    pool.close_arrivals();
    let (rx, manager) = start_manager(&pool);
    let first = rx.recv_timeout(TIMEOUT).unwrap();
    assert_eq!(first.task.id, 1);
    // Only 40 units remain, and this policy keeps the third job behind the second.
    assert_eq!(
        rx.recv_timeout(QUIET_INTERVAL).err(),
        Some(RecvTimeoutError::Timeout)
    );
    run(&pool, &first);
    let (second, third) = (
        rx.recv_timeout(TIMEOUT).unwrap(),
        rx.recv_timeout(TIMEOUT).unwrap(),
    );
    assert_eq!((second.task.id, third.task.id), (2, 3));
    run(&pool, &third);
    run(&pool, &second); // finish out of order on purpose
    manager.join().unwrap().unwrap();
    let counters = pool.snapshot().1;
    assert_eq!(
        (
            counters.completed,
            counters.cpu_reserved,
            counters.workers_reserved
        ),
        (3, 0, 0)
    );
}

#[test]
fn gap() {
    let pool = Arc::new(Pool::new(by_index(oldest)));
    let (rx, manager) = start_manager(&pool);
    pool.arrive(job(1, 10));
    let first = rx.recv_timeout(TIMEOUT).unwrap();
    run(&pool, &first);
    assert_eq!(
        rx.recv_timeout(QUIET_INTERVAL).err(),
        Some(RecvTimeoutError::Timeout)
    );
    pool.arrive(job(2, 10));
    pool.close_arrivals();
    let second = rx.recv_timeout(TIMEOUT).unwrap();
    assert_eq!(second.task.id, 2);
    run(&pool, &second);
    manager.join().unwrap().unwrap();
    assert_eq!(pool.snapshot().1.completed, 2);
}

#[test]
fn wake() {
    let (blocked_sender, blocked) = mpsc::channel();
    let policy = by_index(move |waiting, free| {
        // Select the third job as soon as it arrives.
        if waiting.len() == 2 && waiting[1].task.id == 3 {
            return Some(1);
        }
        let choice = oldest(waiting, free);
        if choice.is_none() {
            blocked_sender.send(()).unwrap();
        }
        choice
    });
    let pool = Arc::new(Pool::new(policy));
    pool.arrive(job(1, 60));
    pool.arrive(job(2, 60));
    let (rx, manager) = start_manager(&pool);
    let first = rx.recv_timeout(TIMEOUT).unwrap();
    assert_eq!(first.task.id, 1);
    blocked.recv_timeout(TIMEOUT).unwrap();
    pool.arrive(job(3, 10)); // only this arrival can wake the manager
    let third = rx.recv_timeout(TIMEOUT).unwrap();
    assert_eq!(third.task.id, 3);
    pool.close_arrivals();
    run(&pool, &first);
    run(&pool, &third);
    let second = rx.recv_timeout(TIMEOUT).unwrap();
    assert_eq!(second.task.id, 2);
    run(&pool, &second);
    manager.join().unwrap().unwrap();
    assert_eq!(pool.snapshot().1.completed, 3);
}

/// Run the manager over `count` jobs that cost `cost` each, and expect it to
/// fail with `message` after dispatching `dispatched` of them.
fn expect_error(
    policy: impl Policy + 'static,
    count: u32,
    cost: u32,
    message: &str,
    dispatched: usize,
) {
    let pool = Pool::new(policy);
    for id in 1..=count {
        pool.arrive(job(id, cost));
    }
    pool.close_arrivals();
    let (tx, _rx) = mpsc::channel();
    let e = run_manager(&pool, tx).unwrap_err();
    assert!(e.to_string().contains(message), "{e}");
    let counters = pool.snapshot().1;
    assert_eq!(
        (counters.dispatched, counters.cpu_reserved),
        (dispatched, dispatched as u32 * cost)
    );
}

#[test]
fn bad_policy() {
    expect_error(Forgetful, 1, 10, "never dispatched", 0);
    expect_error(by_index(|_, _| None), 1, 10, "stalled", 0);
    expect_error(by_index(|_, _| Some(0)), 2, 60, "free slots", 1);
    expect_error(by_index(|_, _| Some(0)), 9, 0, "free slots", NUM_WORKERS);
}
