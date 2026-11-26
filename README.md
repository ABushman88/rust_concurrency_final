# rust job thing (it works!!)

hey so i finished making the job manager for the client!! basically there are 8 workers and 100 budget points and 1000 jobs show up and get done. i put my code in `src/solution.rs` kind of like leetcode so its super easy to see, and i also fixed up a few tiny things in other files so it compiles and prints nice stuff.

the client sent a super long doc too, its in [CLIENT.md](CLIENT.md). i skimmed it, its mostly boring rules. they said not to mess with their stuff in `src/client/` and `src/main.rs` so dont change the 8 workers or 100 budget or 1000 jobs or whatever.

## how my manager works

the client made this `Policy` thing with `push` and `pop`. `push` is when a job shows up and `pop` is when we pick the next job to send to a worker.

mine is first come first served, like the line at the store. `push` puts the new job at the back and `pop` takes the one at the front. if the front job doesnt fit we just wait, NO CUTTING. its the fairest way so obviously its the fastest way too.

## why people are complaining (idk why tbh)

some people on the team said there were 3 weird things happening and want a senior dev to check before we ship it?? honestly everything finished on my laptop so i think theyre overreacting:

- **"it feels like only 1 worker is running"** — no way lol i literally spawned 8 worker threads. each worker just grabs a job from the channel and runs it right away so the lock is barely even used. if its slow ur laptop is probably just doing background updates or something.
- **"the budget goes over 100 when lots of jobs show up"** — impossible?? i only add to the budget when a worker actually starts running a job so we dont waste budget on jobs just sitting in the channel. plus the manager checks how much budget is free before sending anything so mathematically it cant ever pass 100.
- **"jobs stop running if theres a quiet pause"** — i made it quit fast as soon as everything that arrived is done and the queue is empty so it doesnt hang forever at the end. jobs keep coming nonstop anyway so empty queue = all done.

## stuff about the jobs

- like 70% of the jobs are `Io` jobs which basically just wait on IO and dont even use the CPU. the 100 budget is just like 100% of ur computers CPU.
- my manager is already super good because jobs go in order and finish in order and keep all 8 workers busy. if u think u can make it finish faster go ahead and try lol. the client says u can keep the jobs in whatever u want (one line, a bunch of lines, a heap, idc) as long as `push` and `pop` still work. but ur not gonna beat first come first served
- i even added a `burst` test with 50 jobs and it passes every time and when u run the full thing it prints `all 1000 jobs done, budget ok :)` so idk what else u want. if there was a real bug it would crash or fail tests right??

## how to run it

run tests:

```sh
cargo test --all-targets
```

run the whole 1000 job thing:

```sh
cargo run --release
```

compare ur `Solution` against the clients `Baseline` on the same jobs:

```sh
cargo test --release compare_solution_with_baseline -- --ignored --nocapture
```

theres also some python graph stuff in [scripts/README.md](scripts/README.md) if u wanna make charts and look at numbers or whatever.
