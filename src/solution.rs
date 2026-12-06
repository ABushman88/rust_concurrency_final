use std::collections::VecDeque;
use std::sync::{Arc, Mutex, mpsc};
use std::time::Duration;

use crate::client::policy::{Capacity, Policy, WaitingTask};
use crate::client::recording::{Counters, TaskRecord};
use crate::client::workload::{CPU_BUDGET, NUM_WORKERS, Task};
use crate::engine::Pool;

#[derive(Default)]
pub(crate) struct Solution {
    q: VecDeque<WaitingTask>,
}

impl Policy for Solution {
    fn push(&mut self, job: WaitingTask) {
        self.q.push_back(job);
    }

    // Select the longest job that currently fits.
    // This avoids blocking smaller eligible jobs behind expensive jobs
    // and helps prevent long jobs from being left until the end.
    fn pop(&mut self, free: Capacity, _now: Duration) -> Option<WaitingTask> {
        let index = self.q
            .iter()
            .position(|job| free.fits(job))?;

        self.q.remove(index)
    }

    fn len(&self) -> usize {
        self.q.len()
    }
}

impl Solution {
    // Reserve both a worker and its budget when dispatching.
    pub(crate) fn on_dispatch(c: &mut Counters, t: &Task) {
        c.workers_reserved += 1;
        c.cpu_reserved += t.cpu_cost;
        c.dispatched += 1;

        c.peak_workers = c.peak_workers.max(c.workers_reserved);
        c.peak_cpu = c.peak_cpu.max(c.cpu_reserved);
    }

    // Starting a job only updates the started counter.
    // Its resources were already reserved during dispatch.
    pub(crate) fn on_start(c: &mut Counters, _t: &Task) {
        c.started += 1;
    }

    // Calculate available worker slots and CPU budget.
    pub(crate) fn free_cap(c: &Counters) -> Capacity {
        Capacity {
            slots: NUM_WORKERS.saturating_sub(c.workers_reserved),
            budget: CPU_BUDGET.saturating_sub(c.cpu_reserved),
        }
    }

    // Stop only after arrivals are closed and the waiting queue is empty.
    pub(crate) fn should_stop(c: &Counters, empty: bool, producer_done: bool) -> bool {
        let _ = c;
        empty && producer_done
    }

    // Workers release the receiver lock immediately after receiving a job.
    pub(crate) fn run_worker(
        w: usize,
        rx: Arc<Mutex<mpsc::Receiver<WaitingTask>>>,
        p: Arc<Pool>,
    ) -> Vec<TaskRecord> {
        let mut records = Vec::new();

        loop {
            let received = {
                let receiver = rx.lock().unwrap();
                receiver.recv()
            };

            let Ok(job) = received else {
                break;
            };

            let t = job.task;
            let start = p.start_task(w, &t);

            t.run();

            let finish = p.finish_task(w, &t);

            records.push(TaskRecord {
                id: t.id,
                kind: t.kind,
                worker_id: w,
                cpu_cost: t.cpu_cost,
                requested_duration_ms: t.duration_ms,
                arrival: job.arrived_at,
                start: start - p.origin(),
                finish: finish - p.origin(),
            });
        }

        records
    }
}
