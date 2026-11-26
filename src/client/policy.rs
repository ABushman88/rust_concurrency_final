//! Provided by the client. Do not modify.
//!
//! The dispatch interface of the client's platform. The task manager hands
//! every arriving job to a [`Policy`], which keeps the waiting jobs in any
//! structure it likes and decides which one to dispatch next.
use std::time::Duration;

use super::workload::Task;

/// A job that has arrived and is waiting to be dispatched.
pub(crate) struct WaitingTask {
    pub task: Task,
    /// Actual arrival time, measured from the start of the run.
    pub arrived_at: Duration,
}

/// Capacity that is free at the moment of a decision.
#[derive(Clone, Copy, Debug)]
pub(crate) struct Capacity {
    /// Worker slots not reserved by a dispatched job.
    pub slots: usize,
    /// Budget units not reserved by a dispatched job.
    pub budget: u32,
}

impl Capacity {
    /// Whether `job` can be dispatched now: it needs one slot and its cost.
    pub fn fits(self, job: &WaitingTask) -> bool {
        self.slots > 0 && job.task.cpu_cost <= self.budget
    }
}

/// Keeps the jobs that wait for dispatch and chooses which one goes next.
///
/// The task manager calls every method while it holds its state lock, so an
/// implementation needs no locking of its own. Jobs are pushed in the order
/// they arrive, but the policy may store them in any data structure and may
/// return them in any order.
pub(crate) trait Policy: Send {
    /// Store a job that has just arrived.
    fn push(&mut self, job: WaitingTask);

    /// Remove and return the job to dispatch now, or return `None` to wait.
    ///
    /// The returned job must fit in `free`; the task manager rejects a job
    /// that does not and ends the run with an error. After `None`, the
    /// manager asks again after the next arrival, completion, or end of
    /// arrivals. `now` and `arrived_at` are measured from the start of the run.
    fn pop(&mut self, free: Capacity, now: Duration) -> Option<WaitingTask>;

    /// Number of jobs stored and not yet returned by [`Policy::pop`].
    fn len(&self) -> usize;

    /// Whether no job is waiting.
    fn is_empty(&self) -> bool {
        self.len() == 0
    }
}
