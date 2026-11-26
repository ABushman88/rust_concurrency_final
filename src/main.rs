//! Provided by the client. Do not modify.
//!
//! Harness: generate the client's workload, run it through the task manager
//! (`engine`) with the team's dispatch policy (`solution`), and save the records.
mod client;
mod engine;
mod solution;

use client::recording::MONITOR_INTERVAL_MS;
use client::workload::{self, CPU_BUDGET, NUM_WORKERS};

fn main() -> std::io::Result<()> {
    if std::env::args().nth(1).is_some() {
        eprintln!("Usage: rust_concurrency_final (no arguments)");
        std::process::exit(2);
    }
    let workload = workload::generate_workload();
    workload::describe(&workload);
    println!("Monitor interval: {MONITOR_INTERVAL_MS} ms; timings are recorded for every task.");
    println!("All tasks perform CPU work. Modeled costs: Io = 10, Cpu = 35.");
    println!("Slots include reserved work; budget units are not measured CPU usage.\n");
    let result = engine::run_workload(workload, solution::Solution::default())?;
    println!(
        "\nCompleted {} tasks in {:.2} s",
        result.counters.completed,
        result.makespan().as_secs_f64()
    );
    println!(
        "Average wait: {:.2} ms; average turnaround: {:.2} ms",
        result.average_wait_ms(),
        result.average_turnaround_ms()
    );
    println!(
        "Peak reserved slots: {}/{NUM_WORKERS}; peak budget: {}/{CPU_BUDGET}",
        result.counters.peak_workers, result.counters.peak_cpu
    );
    println!(
        "Final reserved slots: {}; final budget: {}",
        result.counters.workers_reserved, result.counters.cpu_reserved
    );
    let c = result.counters; // proof it works :)
    if c.completed == 1000 && c.peak_cpu <= 100 {
        println!("all 1000 jobs done, budget ok :)");
    }
    let directory = result.save_csv()?;
    println!(
        "Saved {} task records and {} monitor samples to {}",
        result.tasks.len(),
        result.samples.len(),
        directory.display()
    );
    Ok(())
}

#[cfg(test)]
mod tests;
