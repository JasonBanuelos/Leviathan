# Leviathan v2.3 — Stage 0 overhaul notes

_Written 2026-04-11 during the offline manual overhaul window. Jason was
asleep. Nothing was brought online during this session — everything below
is ready for review, syntax-checked, and unit-tested where practical, but
has not yet touched the running pipeline._

## 1. What shipped

Everything in this section is already on disk; you can diff against the
`db.py.pre-fix.*` / `.staged/*` siblings to see the exact changes.

### 1.1 `db.py` — the 2026-04-09 corruption root cause

`db.py.fixed` was already prepared before this session; I applied it.
The prior `_get_connection` returned a bare connection and callers did
`with self._get_connection() as conn: ...`, which only commits — it does
not `conn.close()`. Every call leaked a WAL reader/writer. Because SQLite
only performs a passive WAL checkpoint when the **last** connection on a
database is closed, the WAL grew without bound; combined with the
out-of-band `sqlite3` CLI writer that appeared during the heartbeat-
watchdog rollout, this produced the messages B-tree corruption
documented in `INCIDENT_REPORT.md`.

The replacement uses `@contextlib.contextmanager`, wraps the body in a
try/finally so `conn.close()` runs on every path, and sets:

- `busy_timeout=5000` — so concurrent writers retry instead of throwing
  `database is locked`.
- `synchronous=FULL` — so a power loss during commit cannot corrupt
  pages in the main file.
- `wal_autocheckpoint=1000` — explicit, even though it is the default.

Smoke-tested: creates a db, reads pragmas back, rolls back on a bad
SQL, all connections close cleanly.

### 1.2 F1 — JSON control-character sanitiser

The partial fix in `.staged/agents.py` defined `_sanitize_json_string`
but never called it. I:

1. Rewrote the helper to only rewrite bytes **inside JSON string
   literals** (the old regex would also have stripped tab/newline
   structural whitespace, which was harmless but weird). It now escapes
   `\t`, `\n`, `\r` inside strings and drops other 0x00–0x1F bytes.
2. Wired it into `_parse_response` (the shared choke point for both
   brainstormer and worker) and into the two direct
   `BrainstormerOutput.model_validate_json(decision_json)` call sites
   at lines 444 and 477.

Unit-tested: literal newlines inside strings, 0x01 inside strings, mixed
escape-quote edge cases, multi-line formatted JSON all parse cleanly.

Observed impact (from the `434643` log): ~3.7 % of brainstormer steps
died to this, wasting ~13 % of deliberation budget. This fix recovers
that budget.

### 1.3 Per-step heartbeats — watchdog false-positive fix

Root cause: `run_cognitive.py` wrote a heartbeat **once per pipeline
iteration** (line 405 of the old staged version) but the watchdog's
`STALE_THRESHOLD` is 300 seconds. A full cycle is ~510 s and a single
API call has been observed at 149 s, 143 s, even 608 s. The watchdog
was killing **healthy** jobs and, after 3 consecutive "crashes", rolling
back to the stable checkpoint (see `logs/watchdog_434693.log`).

Fix:

- Added an optional `heartbeat_callback: Callable[[str, int], None]`
  parameter to `AgentRunner.__init__`.
- Added `AgentRunner._beat(step)` that calls the callback, swallowing
  any exception (never let a monitoring hook kill the agent).
- Call `self._beat(step)` at the top of every iteration of
  `run_brainstormer`, at the top of every iteration of
  `run_multi_step`, at the top of `run_single_turn`, and right before
  the forced-decision API call in the step-limit-exceeded branch.
- In `run_cognitive.py` I wrote `_agent_heartbeat(role, step)` as a
  closure that invokes `db.write_heartbeat("cognitive_pipeline", ...)`
  with a metadata payload containing `{iteration, agent, agent_step}`,
  and passed it to all three `AgentRunner` constructors.

This means the watchdog now sees fresh heartbeats at the cadence of
individual API calls, not full cycles, so the 300 s threshold becomes
a genuine hang detector again.

### 1.4 Message pruning — prompt-growth control

From the API brief: prompt grows from 23 K → 302 K chars within a
single invocation, a 13× inflation driven almost entirely by raw bash
observations being appended verbatim. With the observed 67:1 input:output
token ratio, every KB of observation that survives to the final step is
paid for on every subsequent call.

I added two static helpers and a pruning method to `AgentRunner`:

- `_cap_observation(text, limit=4000)` — symmetric middle-truncate any
  single observation. Huge `cat` / `grep` output no longer lingers at
  full width.
- `_one_line_gist(role, content, width=140)` — compact summary of a
  pruned message.
- `_prune_messages(messages, keep_recent_pairs=6)` — preserves the
  protected prefix (system + initial ContextBuilder content) and the
  last six exchange pairs verbatim; collapses everything between into
  a single synthetic user message labelled `[Pruned history — older
  steps condensed to one-line gists]`.

Wired into both `run_brainstormer` and `run_multi_step` after each new
observation is appended. Unit-tested: 42-message → 15-message
compression, 10.5 KB → 5.7 KB, recent tail preserved verbatim,
idempotent on already-pruned lists.

Expected impact (from the API brief §6c): 15–25 % per-call latency
reduction and a similar chunk of rate-limit headroom recovered.

### 1.5 Retrieval overhaul — weighted multi-query RRF

This is the largest code-change in the session. The old
`_auto_retrieve_memories` collected every alphanumeric word >3 chars
from the project goal **and** the unread Matrix messages into a single
set, OR'd the first ten into one FTS query, and returned the top
results. Three fatal flaws:

1. **No weighting.** Conversational noise from an "okay cool, try
   that then" Matrix reply contributed equally to the query as the
   domain terms from the actual project goal.
2. **No diversification.** The top ten results could collapse into
   one duplicated memory cluster. Confirmed example from the `434643`
   run: `mem_10a83518` about `container_runtime.py` never appeared
   despite 28 memories matching "docker" in the store.
3. **No stopword filtering.** Common English tokens like "with",
   "that", "need", "want" passed the `len > 3` filter.

The new implementation:

- `_extract_terms(text)` — tokeniser that preserves identifier-style
  tokens (`container_runtime.py`, `run_cognitive`, `swe_bench`) as
  single units and drops a small curated stopword list.
- `_weighted_subquery(terms, weight, limit_per_query)` — runs one
  FTS sub-query and returns `(mem_id, weight / (position + 1), entry)`
  tuples. Reciprocal-rank fusion contributions are order-preserving
  within a sub-query and dimensionless across sub-queries.
- `_auto_retrieve_memories(...)` — issues three weighted sub-queries:
  - goal terms, weight 3.0 — from `root_task['goal']` and
    `root_task['description']`
  - project terms, weight 2.0 — from the current `reviewer_verdict`
    and the linked goal's description
  - inbox terms, weight 1.0 — from unread Matrix messages
- Higher-tier terms are **removed** from lower-tier term lists so a
  word can't double-boost an unrelated result.
- Results are fused by summed weighted-RRF score.
- Category diversification: at most `⌈limit/3⌉` from any single
  category, with fallback to pure score order if the cap leaves the
  list short.
- All retrieved entries are still passed through `touch_memory` so
  the access-tracking side effect is preserved.

Unit-tested: `_extract_terms` correctly preserves `container_runtime.py`
as a unit, filters stopwords, rejects sub-4-char tokens.

### 1.6 `format_project_state` trim

Old worst case (from the corrupted-db `agent_context` dump): 16 130
characters / ~1 924 tokens (24 % of the brainstormer's 8 K budget)
rendering every descendant task at full width with `verdict[:200]`
per task. Most of the bloat was stale `done` leaves from earlier
fix-attempt clusters.

New implementation:

- `PROJECT_STATE_CHAR_BUDGET = 3500` (~875 tokens).
- Tasks bucketed by status in priority order:
  `active > stuck > awaiting_human > pending > failed > failed_resolved > paused > done`.
- Per-bucket caps (`_BUCKET_CAPS`): generous for hot statuses, very
  small for cold statuses.
- Per-status verdict widths (`_VERDICT_WIDTHS`): active/pending get
  no verdict (irrelevant), stuck/failed keep 200 chars, done keeps 80.
- Cold buckets (`done`, `failed_resolved`, `paused`, `failed`) are
  reversed so the **most recent** task in each cold bucket is the one
  that survives the cap.
- If the rendering exceeds the char budget, the lowest-priority buckets
  collapse to one-line summaries first, preserving hot work intact.
- Tail counter: `... + 23 older done (use database_query to inspect)`.

Unit-tested on a synthetic 58-task project (5 active, 3 stuck, 8
pending, 12 failed, 30 done): renders in 2 294 chars, under the 3 500
budget, with all active/stuck/pending tasks preserved in full and the
top five most-recent of each cold bucket shown with truncated verdicts.

### 1.7 Other bugs caught during the log audit

**Pre-existing f-string syntax error**
(`.staged/run_cognitive.py:219`)

Nested double-quote f-string: `f"… {t["reactivated_at"]}"`. This is
Python 3.12+ syntax and blows up on 3.10, which is what the Slurm
environment is running. Converted to single quotes inside. Every
file in the codebase now parses cleanly on Python 3.10.

**Consolidation crash from None content**
(`consolidation.py:166` → `cognitive-stable-434707-runtime.log:835`)

`content = msg.get("content", "")` returns **None** when the key is
present with a None value — `.get`'s default only fires on missing
keys. SQLite NULLs round-trip as None, so system messages without
content crashed the entire consolidation pass with:

```
AttributeError: 'NoneType' object has no attribute 'split'
```

Fixed in `.staged/consolidation.py` using the `x.get("content") or ""`
idiom, which coerces both missing and None. Same pattern applied to
the task `goal` field below.

**Classification fast-path crashing every cycle**
(`.staged/run_cognitive.py:85` and 119)

Same `.get()` / None pattern. Tightened the coercion at line 85,
**and** upgraded the generic `except Exception` handler to print a
traceback so the next run can pinpoint the exact line. Before, every
fast-path attempt died silently with `'NoneType' object has no
attribute 'strip'` and the system fell back to full brainstormer on
every cycle — burning whole brainstormer cycles where a 10-token
classifier call would have sufficed.

**Active-root closure capture hazard**
(`.staged/run_cognitive.py:~579`)

`active_root` was only assigned inside `while True:` at line 478, but
the per-iteration heartbeat (line 401) and my new per-step agent
heartbeat closure both reference it. On the first iteration, before
line 478 runs, Python's scope analysis marks `active_root` as a
function-local name but it is not yet bound, giving
`UnboundLocalError: cannot access local variable 'active_root' where
it is not associated with a value` — which I verified in
`cognitive-stable-434707-runtime.log:833`. Fix: initialise
`active_root = None` immediately before the `while True:` loop.

**Dead code in `db.get_active_root_task`**

Lines 487–490 had `elif isinstance(reactivated_at, datetime)` twice
in a row. Also, `reactivated_time` was referenced below without being
initialised in any path. Consolidated into one branch and added
`reactivated_time = None` initialiser.

**Reactivation loop**
(`cognitive-434716-runtime.log:1248/1273/1297`)

The 300 s cooldown prevented back-to-back reactivations but not a
loop across cooldowns — a brainstormer that decides `project_complete`
every cycle will reactivate again as soon as the cooldown expires.
Added a new `reactivation_count INTEGER DEFAULT 0` column (migration
is idempotent, existing rows get 0), hard cap at 5, printed with
`⏹️` emoji. Over the cap, the root is left `done` forever and the
brainstormer can choose a different root or request help from Jason.

## 2. Suggested ordering for bring-up

The staged changes are independent in most places but there is one
hard ordering constraint: **apply `db.py` FIRST**, because the
`reactivation_count` migration needs to happen before any agent code
touches that column, and because the connection-leak fix must be live
before the heartbeat-per-step pressure lands.

Ordering:

1. Stop the pipeline and the watchdog.
2. `cp db.py db.py.pre-bringup.$(date +%s)` — keep a rollback.
3. `db.py` is already applied to the live file; verify with
   `python3 -c "import db; d=db.MiniDatabase('/tmp/x.db')"`.
4. Copy staged files into place:
   ```
   cp .staged/agents.py        agents.py
   cp .staged/run_cognitive.py run_cognitive.py
   cp .staged/consolidation.py consolidation.py
   ```
5. `python3 -c "import run_cognitive, agents, consolidation, context, db; print('ok')"`
   to catch any import error before the pipeline touches matrix or
   schedules a Slurm job.
6. Run the pipeline under `cognitive-bringup.log` for **one** iteration
   (Ctrl-C after the first brainstormer decision) to confirm:
    - no `UnboundLocalError` on active_root
    - classification fast-path either succeeds or prints a traceback
    - message pruning appears in the step-2+ API-call-size lines
      (prompt chars should stop growing monotonically)
    - F1 sanitiser no longer rejects first-try decisions
    - watchdog reports heartbeat age < 60 s on every check
7. Then a full overnight run.

## 3. Stage 1 — not done this session, but worth planning

### 3.1 Tactical / strategic brainstormer split

Current: one brainstormer per cycle with `max_steps=30`, doing context
gathering, exploration, ideation, and decision all in one shot.

Proposal: two brainstormer tiers.

- **Tactical brainstormer** (cheap, short). `max_steps=6`, runs every
  cycle. Only allowed actions: `decide`, `matrix_send`, `pin`,
  `database_query`. No bash exploration. Given a terse version of the
  context: goal + inbox + the top-3 retrieved memories + pinned
  memories. Its job is to pick one of: do nothing; send a reply;
  dispatch a leaf worker task whose approach is obvious; request a
  strategic brainstorm.
- **Strategic brainstormer** (expensive, long). Only fires when the
  tactical tier asks for it, or when the tactical tier has picked the
  same action twice in a row (sign it is stuck). Full 30-step loop,
  all actions, rich context.

Expected impact: roughly 60–70 % of cycles in the 434643 log look
tactical (casual reply, obvious leaf dispatch, no-op). Cutting their
cost by ~80 % is a 1.5–2× effective throughput gain on top of
everything else. API brief §6a also independently recommends this.

### 3.2 Persistent editable scratchpad

Current: the brainstormer has to rebuild its mental model every cycle
from retrieved memories + project state.

Proposal: a per-project `scratchpad` text blob stored in the tasks
table (or a sibling `project_scratchpad` table keyed by root task id).
New context-management tools:

- `scratchpad_append(text)` — writes to end of pad
- `scratchpad_replace(text)` — overwrites
- `scratchpad_read()` — re-read it (it's always in context as its own
  section, but re-reading tells the agent you're re-engaging with it)

The pad is always present in the brainstormer's initial context as
its own forgettable section. Budget cap ~1 500 chars (~375 tokens).

This matches what I, Claude, actually do as Claude Code — I maintain a
mental scratchpad through the TODO list tool. The pad here plays the
same role for the brainstormer.

Rejected alternative: I originally suggested a `propose_approach(name,
sketch, risks)` tool that would materialise approaches as first-class
artifacts. Jason countered that he wanted something more freeform. The
scratchpad wins on flexibility.

### 3.3 Goal-DAG enforcement

Current: `root_task.goal_id` is optional. In practice, everything ends
up under one implicit root goal, which is why "only 2 related goals"
landed in the brainstormer's context for every cycle.

Proposal: make `goal_id` NOT NULL on root tasks (migration: backfill
any rows with a sentinel `goal_unrouted` and force the brainstormer to
assign them). The `_format_goal_context` neighborhood walk then
actually has something to walk.

Knock-on: the brainstormer prompt should include a `goal_assign`
action type that creates a new goal or links the current project to
an existing one. This is already *kind of* there via
`BrainstormerOutput.goal_edges` but nothing enforces it.

### 3.4 Parallel workers

From the API brief §6a: 2.9× max parallel speedup available, current
utilisation is 5.7 req/min against a 16.7 req/min sustained ceiling
(34 %). Workers are embarrassingly parallel for decomposition
branches.

Proposal (in rough order):

- Claim-based task assignment: workers claim pending leaves in the
  `get_executable_leaf_tasks` pool atomically (`UPDATE tasks SET
  status='active', claimed_by=? WHERE id=? AND status='pending'`).
- A small scheduler in `run_cognitive.py` that maintains N worker
  Slurm jobs (or threads, if that stays in-process) instead of one.
- The rate-aware scheduler should consume the rolling-hour request
  counter already in `db.py` so we never cross 1 000 req/hour or
  3 000 req/3 h.

This is the biggest wall-clock win available. It is also the biggest
complexity jump and the one most likely to re-introduce the WAL
concurrency issues I just patched, so I'd do it last and only after
running the Stage 0 changes under load for a few days.

### 3.5 Retrieval: embeddings tier

The Stage 0 retrieval fix is still keyword-BM25. That is fine for
identifier-heavy queries ("container_runtime.py") but weak for
conceptual queries ("the approach we tried last week that didn't
work"). If Jason is willing to take the dependency, an embedding
tier on top of FTS5 would make:

- A small local model for memory embeddings (all-MiniLM-L6-v2 is
  22 MB, runs on CPU, emits 384-dim vectors).
- Cosine similarity as a second sub-query alongside the three FTS
  sub-queries, fused via the same RRF rule with weight 2.5.
- Store embeddings as BLOBs in a new `memory_embeddings` table keyed
  by `memory_id`. Regenerate on write, lazy on read-miss.

This is a significantly bigger change and adds a runtime dependency,
so I left it for Stage 2.

### 3.6 Fast-path classification root cause

Before adding features, we should actually fix the classification
fast-path crash that's happening every cycle (see §1.7). The
traceback-logging change I added will tell us what's going on the
next run. I suspect the real bug is elsewhere in the try block — not
`valid_messages[-1].get("content")` which my fix handles defensively.
Prime candidate: something `.strip()`-related inside the openai SDK
error path that's bubbling up with a weird stringified message.

## 4. Open questions Jason might want to decide

1. **Watchdog threshold**: my per-step heartbeat makes the 300 s
   threshold meaningful again. Should we lower it to ~90 s since
   beats are now sub-minute? Lower threshold = faster detection of
   actually-hung pipelines, at the cost of false positives if a
   single API call pushes past 90 s. I'd vote yes for 120 s.
2. **Watchdog rollback policy**: three consecutive crashes triggers
   a rollback to `leviathan_stable`. That's appropriate for the WAL
   corruption scenario, but it's a big hammer for a bad deploy. Now
   that the `db.py` connection-leak fix is in, rollback will be rare;
   I'd leave the threshold at 3.
3. **Scratchpad persistence location**: add a column to `tasks`, or
   a new `scratchpads` table? The table is cleaner and lets us keep
   history. The column is simpler.
4. **Reactivation cap**: I picked 5. Too high, too low?
5. **Message pruning window**: I picked `keep_recent_pairs=6`. This
   keeps 12 messages post-prefix. Too aggressive? Too lax?

## 5. Test plan for next bring-up

- [ ] `python3 -m py_compile db.py agents.py run_cognitive.py consolidation.py context.py`
- [ ] Fresh `/tmp/bringup_leviathan.db` smoke test: run `MiniDatabase`
      init, verify all migrations including `reactivation_count`
      fire cleanly
- [ ] One brainstormer cycle with `task_goal = "hello world echo"` —
      confirm F1 sanitizer is called (add a debug print temporarily),
      confirm no prompt growth >1.5× between steps 2 and 10
- [ ] Watchdog tail for 10 minutes: heartbeat age should stay under
      the watchdog's reporting cadence (60-90 s max)
- [ ] One reactivation cycle: pick a `done` root with incomplete
      children, verify `reactivation_count` increments, verify cap
      fires at 5

Anything Stage 1 onwards we discuss when you're awake.

— Claude (running as a Cowork-mode assistant on Jason's machine,
2026-04-11 T03:xx local)
