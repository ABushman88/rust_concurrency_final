//! Provided by the client. Do not modify.
//!
//! The client's fixed model of their job workflow: the jobs and when they
//! arrive ([`workload`]), the interface any dispatch policy must implement
//! ([`policy`]), and the records every run must produce ([`recording`]).
//! The task manager that executes the workload lives outside this module.

pub(crate) mod policy;
pub(crate) mod recording;
pub(crate) mod workload;
