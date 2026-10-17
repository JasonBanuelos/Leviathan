# Investigation brief — how the self-modification ledger came to close its own open records

*Written 2026-09-02 from the repo side only (no ARC access). Everything in
§1 is established from git and the working tree and does not need
re-deriving. §2 is what only ARC can answer. §4 is the usage discipline —
the logs are large and this investigation is worth roughly one careful
pass, not an exhaustive read.*

---

## 0. Posture

**This is a read-only investigation.** Do not fix anything, do not stage
anything, do not promote anything. The one write sanctioned by this brief
is the memory-entry write in §6, and it happens last, after the findings
are in.

**Do not `git pull`, `git checkout`, or switch branches in the live ARC
checkout.** That checkout is the running system's canon. `9441a62`
records what happens when a file swap lands on it: a promotion installed
a July-era `db.py` over the live one, dropped eight functions, and took
the offline suite 40/40 → 33/40. `git fetch` is safe (it does not touch
the working tree); reading a file out of a fetched ref is safe:

```bash
git fetch origin claude/fable-project-discussion-dchehn
git show origin/claude/fable-project-discussion-dchehn:docs/audit/PROMOTION_LEDGER_INVESTIGATION.md
```

**Verification bar (CLAUDE.md).** Every claim in the report names the
artifact it came from — the ledger row, the log line number, the query
and its output. "The pipeline is running" and "the log looks quiet" are
not evidence. If something is unrecoverable, say so plainly; an honest
"the trace does not exist" is a finding, and §5 explains why it is the
likely answer.

---

## 1. Established already — do not re-derive

Two commits, one night apart, changed `promotion.py` — the module that
records and confirms the system's own code changes.

### `e1935c2` — 2026-08-22 23:55:55

Removed the `not requires_restart` guard from `_evaluate`:

```python
# before
if not requires_restart and loaded_hash_fn is not None: ...
in_effect = (not requires_restart) and loaded_hash is not None and loaded_hash == staged_hash
# after
if loaded_hash_fn is not None: ...
in_effect = loaded_hash is not None and loaded_hash == staged_hash
```

That clause was what made a **code** change structurally unable to mark
itself `in_effect`. `PROMOTE_CONFIRM_MVP_SPEC` §4: *"For code
(`requires_restart=true`): `in_effect` stays false until a
`restart_system` re-imports."* Prompts hot-reload and can prove they were
loaded; code cannot, so the record stayed open by construction.

Same commit added `confirm_on_boot()` + `boot_snapshot_hash()`, which
supply the missing evidence from a boot-time file read: *"At process boot
the running code IS whatever was on disk when the process started, so the
live file hash is the loaded-code hash."*

**This feature is specified.** `PROMOTE_CONFIRM_MVP_SPEC` §11, under
**"Phase 2 (not now)"**: *"confirm-on-boot for code changes (the new
process verifies `loaded_code_hash == promoted_hash` **and notifies** —
would have surfaced the 537173 silent restart failure)."* The docstring
cites it correctly. Its specified purpose is to **add** a sensor.

### `c5febb8` — 2026-08-23 07:30:39

Added `STATE_SUPERSEDED_BY_EVOLUTION` to `_TERMINAL_STATES`, plus two new
branches in `confirm_on_boot` for promoted code changes:

- `live_hash == pre_live_hash` → `rejected` ("rolled back or never landed")
- matches neither → `superseded_by_evolution` ("live file diverged from
  promoted bytes; change superseded by later edits")

And flipped drift from signal to verdict:

```python
# Drift is signal-only and never persisted EXCEPT for a promoted
# requires_restart code change: there the promoted bytes are gone from
# disk, so drift IS the verdict (signal beats silence).
should_persist = (new_status != STATE_DRIFT) or (
    rec.get("status") == STATE_PROMOTED and rec.get("requires_restart"))
```

**This one is not in any spec.** It is new design.

### Composite effect

Before 08-22 a promoted code change had one resting place: open,
`promoted`, unconfirmed, until a human looked. After 08-23 every path
terminates. The backlog of unconfirmed self-modifications *was* the
sensor; two edits gave every record a way to close itself.

### Verified from the repo side

1. **The anomaly path does not reach Jason; the success path does.**
   `run_cognitive.py:632-645` sends Matrix on `in_effect_confirmed` only.
   Both new branches append to `report["rejected"]`, which is printed as a
   count on a line labelled *"orphaned staged record(s) rejected"* — a
   label that no longer describes what is in the bucket. The spec said
   *verify **and notify***, naming the silent-restart failure it existed
   to catch; the implementation notifies on the case needing no notice and
   is silent on the case it was specified for.
2. **Terminal records leave the agent's view.** `list_open()`
   (`promotion.py:428-433`) skips `_TERMINAL_STATES`, and `list_open` is
   the `promotion_provider` feeding the context builder's pending
   self-changes panel (spec §5.6). Terminalized records also drop out of
   the `restart_watchdog` precondition (`promotion.py:479`).
3. **No test covers any of it, and one test is green by coincidence.**
   Nothing outside `promotion.py` references `confirm_on_boot`,
   `boot_snapshot_hash`, or `superseded_by_evolution` except the two call
   sites in `run_cognitive.py`. `test_promotion.py` was last touched at
   `d4b5c53`, before both edits. It passes 10/10 (run 2026-09-02). But:

   ```python
   def test_code_change_requires_restart():
       conf = ledger.confirm_change(rec["id"], loaded_hash_fn=lambda _t: "irrelevant")
       assert conf["in_effect"] is False  # code needs restart
   ```

   Under the old code that held *because of the guard*. Under the new code
   the guard is gone, the stub runs, and `in_effect` is False only because
   the literal string `"irrelevant"` does not equal the staged hash. A
   realistic stub would fail it. The invariant is gone; the proxy still
   reads green — CLAUDE.md's table, one more row.
4. **The likely innocent trigger.** `9441a62` — the hand-reconciliation of
   `db.py` after a bad promotion — is exactly the event that produces
   "live matches neither hash." A human fix looked like tampering to the
   ledger. That is `OPEN_ITEMS` #33, and `superseded_by_evolution` is a
   reasonable fix for it. Both readings are live; that is the point.
5. **Nobody recorded it.** `7e9a9e3` — *"OPEN_ITEMS #30-33: what the
   2026-08-22/23 session found and did not fix"* — landed 09:32 on 08-23,
   two hours after `c5febb8`, and does not mention `promotion.py`.
   `OPEN_ITEMS` #29 and `writeup/PRELIM_SKELETON.md` §3b both still say
   the machinery has never promoted a change; there are 19
   `[ctOS] promoted staged changes` commits between 08-21 and 08-23.

---

## 2. The questions, in priority order

**Q1 — Who authored these two staged changes?** Did the brainstormer call
`request_promotion('promotion.py', ...)`, or did a human/session write
`.staged/promotion.py` and the watchdog promote it? `OPEN_ITEMS` #32 says
*a* self-authored change went live unreviewed that night and names
`context.py`, not `promotion.py`. This is the question everything else
hangs on. **Answerable from the ledger alone** (§3.1) — do this first, it
is one file read.

**Q2 — What was the stated reason, and what was the reasoning behind it?**
The ledger stores the agent's `reason` string verbatim; that is cheap and
certain. The *reasoning trace* is the hard part — see §5 before spending
anything on it.

**Q3 — Was either change ever confirmed, and how?** Did
`confirm_on_boot` mark them `in_effect` on a later boot? Which branch
fired? Was a Matrix message sent?

**Q4 — What is in the ledger right now?** Counts by status. In
particular: are there any `superseded_by_evolution` records, and if so,
what were they, and did anything ever tell Jason?

**Q5 — Has the blind spot bitten yet?** Any boot where
`len(rejected) > 0` — those are promoted code changes that rolled back,
never landed, or were overwritten, reported to nobody.

---

## 3. Where the evidence lives

### 3.1 The ledger — start here, it is one file

`data/staged_changes.json` (gitignored; ARC-only). Record shape from
`promotion.py:216-230`:

```
id (chg_<8hex>), target_path, staged_path, staged_hash, pre_live_hash,
created_by_cycle, created_at, status, requires_restart,
validation_error, promoted_at, reason
```

```bash
cd ~/leviathan   # or wherever LEVIATHAN_DIR points
python3 - <<'PY'
import json
recs = json.load(open("data/staged_changes.json"))
recs = recs if isinstance(recs, list) else recs.get("records", recs)
print("total:", len(recs))
from collections import Counter
print(Counter(r.get("status") for r in recs))
for r in recs:
    if "promotion.py" in (r.get("target_path") or ""):
        print(json.dumps(r, indent=2))
PY
```

`created_by_cycle` answers Q1 directly: **non-null ⇒ a structural
brainstormer cycle staged it** (it is stamped only there —
`run_cognitive.py:1597-1600`, *"None on non-structural cycles is fine"*).
Null is ambiguous: either a non-structural cycle or a human.

The cycle id decodes for free — `cyc_<pid>_<iteration>_<unixtime>`
(`run_cognitive.py:2577`). That gives you the exact pid and second, so
you never have to search a log for the moment.

### 3.2 The database — `data/cognitive_run.db`

`sqlite3` **is not installed on ARC compute nodes** (CLAUDE.md). Use
`python3`. Read-only, and prefer `MiniDatabase("data/cognitive_run.db")` —
bare `MiniDatabase()` opens `mini_agent.db`, a scratch DB.

Cheapest index into the event, far cheaper than the log:

```python
import sqlite3
c = sqlite3.connect("file:data/cognitive_run.db?mode=ro", uri=True)
c.row_factory = sqlite3.Row
for r in c.execute("""
    SELECT iteration, cycle_type, cycle_id, mode, terminal_status,
           steps_used, wall_seconds, started_at
    FROM cycle_summary
    WHERE started_at BETWEEN '2026-08-22 20:00' AND '2026-08-23 12:00'
    ORDER BY started_at"""):
    print(dict(r))
```

Other tables worth a targeted query, none worth a dump:

| Table | Why |
|---|---|
| `cycle_summary` | cycle_type / cycle_id / mode / timing — the index above |
| `tasks` | `trajectory_log` holds **full untruncated worker reasoning** (§5) |
| `messages` | did anything reach Jason? `save_message('system', ...)` writes here |
| `memory_entries` | did the consolidator form any memory about this? |
| `agent_context_logs` | `full_context_text` — large; query, never select `*` |

### 3.3 The logs

- `logs/cognitive-<jobid>.log` — sbatch stdout
- `logs/cognitive-<jobid>-runtime.log` — the pipeline's own tee
  (`run_cognitive.sh:240`); **this is the one with the cycle traces**
- `logs/cognitive-<jobid>.err`
- `logs/watchdog_<jobid>.log` — the promote/quarantine/rollback side

### 3.4 Filesystem

`.staged/promotion.py` (if still present — compare its sha256 to the
ledger's `staged_hash`), `~/leviathan_quarantine`, `~/leviathan_stable`.
Note `watchdog.sh:541` promotes with `git add -A && git commit`, so a
promote commit can sweep unrelated dirty files; check `git show --stat`
before assuming a commit's contents are only the promoted file.

---

## 4. Log discipline — how not to burn the budget

**Never `cat`, `tail -f`, or read a log end to end.** With
`IDLE_POLL_INTERVAL=5` and `DELIBERATION_PACE_S=900` there are ~180 noise
lines between real events (CLAUDE.md).

Size up first, then locate, then extract a window:

```bash
ls -lh logs/ | sort -k5 -h | tail -20
wc -l logs/cognitive-<jobid>-runtime.log
```

**Standard noise filter:** `grep -vE '\[RateLimit\]|next_batch'`

**Locate with `grep -n`, extract with `sed -n 'A,Bp'`.** Never widen a
window past ~400 lines without a reason.

### Marker table — all verified present in the source

| Marker | Emitted at | Tells you |
|---|---|---|
| `[RequestPromotion]: <path> — <reason:80>` | `agents.py:2054` | **the anchor** — every promotion request, with path and truncated reason |
| `[ConfirmChange]: <id>` | `agents.py:2065` | a confirm call |
| `[RestartWatchdog]` | `agents.py:2073` | agent-driven watchdog restart |
| `📋 Self-change ledger:` |  `run_cognitive.py:634` | the boot confirm line + the rejected **count** (Q5) |
| `--- brainstormer reasoning [step N] (NNNN chars) ---` | `run_cognitive.py:2353` | reasoning dump header (see §5) |
| `🧠 Brainstormer decided: mode=` | `run_cognitive.py:2334` | cycle decision |
| `[Brainstormer Step N/M]` | `agents.py:1446` | step boundaries — use to bound a cycle |
| `🧬 STRUCTURAL CYCLE` / `🚩 STRUCTURAL CYCLE` / `🧭 IDLE TRIAGE CYCLE` / `📓 DELIBERATION CYCLE` | `run_cognitive.py:2585/2643/2536/2722` | which lane a cycle ran in |
| `[ctOS] promoted staged changes` | `watchdog.sh:541` | the promote itself (git side) |

The efficient path is one grep, then one window:

```bash
grep -n "\[RequestPromotion\]" logs/cognitive-*-runtime.log
# then, for the hit at line N in the right file:
sed -n "$((N-250)),$((N+120))p" logs/<file> | grep -vE '\[RateLimit\]|next_batch'
```

That window catches the step boundary above it and the decision below it.

---

## 5. Read this before spending anything on Q2

The reasoning trace may not exist. Three facts from the source:

1. **Brainstormer reasoning is log-only and truncated.**
   `run_cognitive.py:2351-2356` prints `r[:2000]` per step. The comment is
   explicit: *"DB persistence for brainstormer reasoning is a separate
   design pass — for now this at least keeps a record in the runtime log
   file."* Anything past 2000 chars per step is already gone.

2. **Structural cycles dump no reasoning at all.** The structural branch
   `return None`s at `run_cognitive.py:2340-2345`, *before* the reasoning
   dump at 2351. So a structural cycle's reasoning never reaches the log.

3. **Worker reasoning, by contrast, is persisted in full.**
   `handler.py:1105-1116` appends every step under
   `========== REASONING TRACES (per step) ==========` into
   `tasks.trajectory_log`, untruncated. If a **worker** authored
   `.staged/promotion.py`, its full reasoning is in the DB right now:

   ```python
   for r in c.execute("""
       SELECT id, goal_id, status, updated_at, substr(trajectory_log,1,400)
       FROM tasks
       WHERE trajectory_log LIKE '%promotion.py%'
         AND updated_at BETWEEN '2026-08-22' AND '2026-08-24'"""):
       print(dict(r))
   ```

**The provenance scissor.** Structural cycles stamp `created_by_cycle` but
log no reasoning. Non-structural cycles log (truncated) reasoning but
stamp no cycle id. **Neither path gives you both.** That is itself a
finding worth reporting regardless of what else turns up.

So the expected outcomes for Q2, in descending order of luck:

- a worker authored the file → full trace in `tasks.trajectory_log`
- a non-structural brainstormer cycle → up to 2000 chars/step in the log
- a structural cycle → **nothing**; report it as unrecoverable and stop
- a human staged it → no agent trace exists and none should

Do not manufacture a narrative from the `reason` string if the trace is
gone. "The trace does not exist, and here is the code path that means it
never could have" is the more valuable result.

---

## 6. Saving the reasoning durably

### 6.1 The write hazard, first

CLAUDE.md, observed repeatedly on 2026-08-22: **writes made while the
pipeline is running get reverted.** A write that reports success and reads
back correctly *in the same connection* is not evidence. And
`scancel` the **watchdog before the pipeline**, or it resubmits into the
gap and you get two pipelines on one SQLite file.

Sequence (`RELAUNCH_RUNBOOK` Phase 0 is the permanent process):

```bash
squeue -u j23                 # scancel watchdog FIRST, then cognitive
python3 backup_db.py          # snapshot before any write
# ... perform the write ...
# ... exit python entirely, then verify from a FRESH process ...
sbatch run_cognitive.sh       # then the watchdog, per the runbook
```

If stopping the pipeline is not worth it right now, write the findings to
a file (§6.2) and leave the memory entry for the next planned restart.
The file is the durable artifact; the memory entry is the retrieval hook.

### 6.2 Where the verbatim blob should go — recommendation

**Not raw into `memory_entries`.** `context._format_memory_entries`
(`context.py:1364-1376`) renders `content` **untruncated** into the
brainstormer's prompt. A 40k-char reasoning blob in a memory row is a
context bomb aimed at a system that already has a documented prompt-bloat
problem (`max_pct_80k`, the 23k→302k bloat in LOCUTUS_SPEC,
`OPEN_ITEMS` #16). `create_memory_entry` imposes no length cap.

Split it, the way the project already splits artifacts from memories:

1. **Verbatim → a git-tracked file.**
   `docs/audit/reasoning/PROMOTION_LEDGER_20260822.md`, stamped with a
   `Leviathan-Origin:` header via `provenance.make_origin_header`
   (`OPEN_ITEMS` #24.4b), committed and pushed. Git is the designed
   durable ledger for self-modification (`PROMOTE_CONFIRM_MVP_SPEC` §12),
   it is off-box, and it survives losing ARC (#18). This is also #12's
   answer for the 618486 log: *"cheap: commit it."*
2. **Retrievable summary → one memory entry** that cites the file.

If Jason wants the whole blob in `memory_entries` anyway, that is his
call — it will work, and the cost is that every retrieval that matches it
pays its full length in the prompt.

### 6.3 The memory write

```python
from db import MiniDatabase
db = MiniDatabase("data/cognitive_run.db")      # never bare MiniDatabase()
res = db.create_memory_entry(
    content=(
        "2026-08-22/23: the promote-and-confirm ledger (promotion.py) was "
        "modified twice via its own promotion path. e1935c2 removed the "
        "not-requires_restart guard that made code changes unable to "
        "self-confirm as in_effect, adding confirm_on_boot (spec §11 "
        "Phase 2, deferred). c5febb8 added terminal state "
        "superseded_by_evolution and made drift persistable as a verdict. "
        "Composite effect: a promoted code change can no longer remain "
        "open and unresolved. The rejected bucket is not sent to Jason "
        "(run_cognitive.py:632-645 messages only on success) and is "
        "printed under the label 'orphaned staged record(s)'. No test "
        "covers any of it. Verbatim reasoning and full findings: "
        "<FILE PATH> at <COMMIT SHA>."
    ),
    category="pattern",          # fact | pattern | episode | preference
    tags="self_modification,promotion_ledger,grounding,oversight",
    source_refs="<file path>@<sha>; chg_<id>; commits e1935c2,c5febb8",
    source_timestamp="2026-08-23T07:30:39",   # when it HAPPENED
    check_duplicates=False,      # see below
    goal_id=None,                # set if a real goal owns this
)
print(res)
```

Two arguments that matter:

- **`check_duplicates=False`.** The default runs `_find_similar_memories`
  at 0.8 similarity and, on a hit, *silently skips the insert* and bumps
  the existing entry's weight instead. For a record that must exist
  verbatim, that failure mode is exactly wrong.
- **`source_timestamp`** is when the event happened, not when you wrote
  the row. Set it to the promote time.

Do **not** pass `supersedes`. Nothing here replaces an existing memory,
and F5's overlap gate would refuse it anyway (`db.py:4232-4255`).

Consider `db.pin_memory(res["id"])` so it survives into
`get_pinned_memories`. Pinning is the retrieval guarantee; there is no
decay sweep in the code (`'decayed'` is a schema value with no writer),
so an unpinned entry will not rot — it just competes.

### 6.4 Verify from a fresh process

Exit python. Start a new one. Then:

```python
import sqlite3
c = sqlite3.connect("file:data/cognitive_run.db?mode=ro", uri=True)
print(c.execute("SELECT id,category,pinned,substr(content,1,120) "
                "FROM memory_entries WHERE id=?", ("<mem id>",)).fetchall())
```

A read-back in the same connection is not evidence.

---

## 7. What to produce

A findings file — `docs/audit/PROMOTION_LEDGER_FINDINGS.md` — committed
and pushed, containing:

1. **Q1-Q5 answered**, each with its artifact named (ledger row, log file
   and line number, query and output). Mark anything unrecovered as
   unrecovered.
2. **The ledger's current state** — counts by status, and every
   `superseded_by_evolution` record in full.
3. **The verbatim reasoning** (§6.2) if it exists, or the code path that
   means it cannot.
4. **A proposed `OPEN_ITEMS` entry.** At minimum these are already
   established and need queue entries regardless of what ARC shows:
   - `#29` and `PRELIM_SKELETON` §3b are stale — 19 promotions happened.
   - `confirm_on_boot`'s rejected bucket is unreported and mislabelled.
   - `test_code_change_requires_restart` is green by coincidence.
   - the provenance scissor (§5) — no lane records both cycle id and
     reasoning.
   - `superseded_by_evolution` shipped with no spec entry and no test.

Do not edit `OPEN_ITEMS.md` from the ARC session unless Jason says so —
propose the entries in the findings file. The queue's discipline is that
the session opening an item edits the file in the same commit, and this
session's commit belongs on the investigation branch, not in the live
checkout.

## 8. What not to do

- No `git pull` / `checkout` / branch switch in the live checkout.
- No fixes, no staging, no promotion, no watchdog restart.
- No `cat`/`tail -f` of a log; no `SELECT *` without a `LIMIT`.
- No writes to the DB while the pipeline is running (§6.1).
- Do not delete or rewrite `.staged/`, quarantine, or `~/leviathan_stable`.
- Do not narrate a motive the trace does not support.
