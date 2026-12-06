# Cycles

## Cycle 0: Getting Started

At first I wasn't really sure where to start since there was a lot going on with the workers, manager, and scheduling.

I started by looking through `src/solution.rs` to understand how jobs were being assigned and completed.

I also ran:

```bash
cargo test --all-targets
```

My first results were 10 passing tests, 7 failing tests, and 1 ignored test. This helped me figure out which parts of the code needed work.

## Cycle 1: Finding the Problems

After looking through the code and test results, I noticed a few problems:

1. The workers were not working at the same time because the mutex was being held while a worker completed its job.
2. The CPU budget was only being counted when a job started instead of when it was dispatched.
3. The program could stop even when the producer still had more jobs to send.
4. The FIFO scheduling could make jobs wait even when another job in the queue could fit the available budget.

These were the main things I wanted to fix.

## Cycle 2: Making Changes

### Fixing the workers

I changed the way workers receive jobs. Before, the receiver lock was being held while the worker completed its task.

I changed it so the worker receives the job and releases the lock before starting the work. This allows other workers to receive jobs without waiting for the current worker to finish.

### Fixing the budget

I moved the budget reservation from `on_start` to `on_dispatch`.

This makes more sense because a job should already count toward the budget once it is assigned to a worker.

I also changed the code to use `CPU_BUDGET` from the client instead of hardcoding 100.

### Fixing when the program stops

I noticed that the program could stop when there were no jobs waiting, even though the producer was not finished sending jobs.

I changed the condition so the manager waits until the producer is done and the queue is empty.

### Changing the scheduling

I tried three different scheduling methods:

1. **Longest Job First:** Selects the longest job that fits.
2. **Shortest Job First:** Selects the shortest job that fits.
3. **First Fit:** Selects the first job that fits the available budget.

I ended up keeping First Fit because it allows jobs to be selected even when the first job in the queue cannot fit.

## Cycle 3: Testing and Benchmarking

After making the changes, I ran the tests again.

At first, I still had some failing tests, especially with the budget and shutdown condition. After fixing those problems, my final test results were:

- 18 passed
- 0 failed
- 1 ignored

I also added my own test called `policy_skips_jobs_that_do_not_fit`. This checks that the scheduler can skip a job that does not fit the available budget and select another job.

### Benchmark Results

I also compared my solution against the Baseline using the release benchmark.

| Scheduling method | Baseline | Solution |
|---|---:|---:|
| Original implementation | 196.452 s | 196.432 s |
| Longest Job First | 39.496 s | 41.276 s |
| Shortest Job First | 41.294 s | 48.448 s |
| First Fit | 40.249 s | 43.061 s |
| First Fit (another run) | 39.416 s | 41.426 s |

Even though my solution passed all the regular tests, the benchmark showed that it was still slower than the Baseline.

I tried different scheduling methods because I thought they would make the jobs finish faster, but the results were not what I expected.

## Cycle 4: Discourse

I looked at the approaches shared by two of my classmates and compared them with my own work.

### Allan Hernandez

Allan noticed some of the same problems I found in the original code.

He mentioned that FIFO could cause jobs to wait just because the first job did not fit the available budget. He also noticed that the budget was being counted too late and that the program could stop before the producer finished.

He also pointed out that we should use the variables provided by the client instead of hardcoding the budget.

His approach was similar to mine because he also changed the scheduling and moved the budget reservation to `on_dispatch`.

### Ana Garcia Suarez

Ana's approach was also similar to mine. She focused on fixing the workers, budget, and shutdown condition.

One thing I noticed was that she tested each problem separately before running the entire test suite again.

For example, she first tested the mutex problem and noticed that only one worker was completing jobs. After changing the lock, she tested again and saw that multiple workers could work at the same time.

She also moved the budget reservation to `on_dispatch` and changed the shutdown condition so the program would not stop before the producer finished.

### Comparing the Approaches

After looking at both approaches, I noticed that we were dealing with many of the same problems.

Allan focused more on explaining the problems and the changes needed, while Ana showed more of the testing process she used to find and fix each problem.

One thing I learned was that it is better to test one problem at a time instead of changing multiple things and trying to figure out what went wrong afterward.

## Cycle 5: Reflection

Overall, this assignment was a little difficult for me at first because I wasn't completely comfortable with how everything worked with threads and mutexes.

I had to spend time looking through the code and running tests to figure out where the problems were coming from.

One thing I learned was that having multiple workers does not necessarily mean they are actually working at the same time. The way the mutex was being used prevented other workers from receiving jobs while one worker was completing its task.

I also learned why it is important to keep track of resources when dispatching jobs instead of waiting until they start.

The biggest challenge for me was trying different scheduling methods and seeing that not everything I tried improved performance. Even though my tests eventually passed, I wasn't able to get my solution faster than the Baseline.

If I had more time, I would try other scheduling methods and see what I could do to improve the overall completion time.

I also feel like I got more comfortable reading Rust code, working with threads and mutexes, and using tests to find problems instead of just guessing what was wrong.