# Working on Leviathan

## The error to watch for: proxies vs. the thing itself

The dominant failure mode in this project — for the agent working on it and
for Leviathan itself — is **inferring state from a signal about the thing
instead of checking the thing**. It is seductive because the proxy is always
cheaper to read, and it fails silently: you get a confident wrong answer, not
an error.

Instances from one session (2026-08-22), all mine:

| I read | I concluded | The truth |
|---|---|---|
| a tail of `[RateLimit]` lines | "it's idle / stuck" | mid-deliberation, paced at 900s |
| four hours of monitor silence | "nothing is happening" | the monitor was tailing a **dead job's log** |
| task rows: `done`, empty `result_summary` | "no work was built" | the work was in `.staged/`, verified by reading the files |
| no permission prompts appearing | "the allowlist works" | two rules were silently **skipped as invalid** |
| `brainstormer.tools["x"] = f` present | "the tool is available" | it was inside a gate that never opens in that state |
| "the heartbeat check is broken" | "the watchdog won't resubmit" | it resubmitted; two pipelines raced |

The system makes the same error in its own domain: a task marked `done`
because a cycle *ran*, goals left `paused` with shipped deliverables, a
failure store the consolidator described as *"inert with an empty store that
looks healthy"*.

**The rule: check the artifact, not the signal.** Read the file, query the
database, run the command. When you catch yourself saying "it must be…",
that is the moment to go look.

## Specific instances of the rule here

- **The database is the source of truth, not the log.** Logs show polling
  noise between bursts; the DB shows state. `IDLE_POLL_INTERVAL=5` and
  `DELIBERATION_PACE_S=900` mean ~180 noise lines between real events.
  Read logs with `grep -vE '\[RateLimit\]|next_batch'`.

- **Verify DB writes persisted, from a separate process.** Writes made while
  the pipeline is running get reverted — observed repeatedly on 2026-08-22
  (timezone, reactivation count, a sentinel row, a seeded deliberation). Stop
  the pipeline, write, verify from a fresh process, restart. A write that
  reports success and reads back correctly *in the same connection* is not
  evidence.

- **`MiniDatabase()` bare opens `mini_agent.db`**, a scratch DB — not the
  live one. Every real caller passes a path. `MiniDatabase("data/cognitive_run.db")`.

- **`sqlite3` CLI is not installed on ARC compute nodes.** Use `python3`.
  This silently breaks anything shelling out to it — it is why the watchdog
  scored every health check "indeterminate" for a day.

- **Re-point monitors after every pipeline restart.** A monitor on a dead log
  is worse than none: it converts "I am not watching" into "all is calm."

- **Registration is not reachability.** A tool registered inside a gate that
  cannot open in the state where the tool is needed is not available. Assert
  position relative to the gate, not presence.

- **`scancel` the watchdog before the pipeline**, or it resubmits into the
  gap and you get two pipelines on one SQLite file.

## Verification bar

Before reporting something is done, working, or broken, name the artifact
you checked. "The tests pass" (ran them), "the function is in the file"
(grepped it), "the row says X" (queried it). If the only evidence is that a
process is running or a log looks a certain way, say so explicitly and mark
the claim provisional.

Corrections are cheap and expected. Restating a wrong confident claim is
what costs — see `docs/audit/PLAN_CHILD_RECONCILIATION.md`, which needed
four revisions because each one asserted more than the evidence carried.
