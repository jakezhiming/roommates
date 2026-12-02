# heavy-cmd-guard benchmark

Produced by `python3 bench/memory/bench_hook.py --write` on 2026-12-02.
Machine: wsl, 24 CPUs, 19.5 GB RAM, Python 3.12.3, 127 processes running.

## Latency

In-process, timed with `time.perf_counter()`:

- common path, the entry point's check (a command that can't be heavy, e.g. `git status`): median 1 µs, p95 1 µs (n=300)
- heavy path, memory plentiful (`npx tsc --noEmit` through `decide()`: real process table read, lock, booking written): median 1.8 ms, p95 2.2 ms (n=300)

As processes, the way Claude Code runs the hook (event on stdin):

- the hook, common path: median 25.3 ms, p95 28.3 ms (n=300)
- `python3 -c pass` (interpreter start): median 6.1 ms, p95 9.4 ms (n=300)
- `python3 -c 'import roommates_common'` (the shared library): median 24.3 ms, p95 27.5 ms (n=300)

The guard's own work on the common path is one regex. What a Bash call pays is almost all
Python starting and importing the shared library. The heavy path's cost is mostly reading
the process table to see which bookings' tool shells still run.

## Double-spend

3 processes call the hook logic for `npm run dev` at one shared start time (cost
3 GB) with injected memory: 7 GB available, floor 2 GB. One fits; two don't. Each trial uses
a fresh booking folder; 20 trials. Number of commands let through per trial:

- with bookings: [1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1]
- without bookings: [3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3]

With bookings exactly one runs every time: the check and the booking happen under one file
lock, so the second session sees the first one's 3 GB as spoken for. Without them every
session sees the same free 7 GB and all start, which would leave 7 - 3 x 3 = -2 GB.
