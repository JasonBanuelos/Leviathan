# DEPLOY_NEXT — copy-paste sheet for the next redeploy

*This is the concrete instantiation of RELAUNCH_RUNBOOK.md. **Updated
2026-08-21: this is the ENFORCE-FLIP redeploy from
`claude/grounding-deploy-spec-review-qdndo1`** (was `…-t2863a` — see the
BRANCH CORRECTION below; the pointer is now consistent in the header, §1
and the NEXT RESTART block, so the sheet is safe top-to-bottom). The prior
instantiation was the 2026-07-16 warn boot from
`claude/grounding-part2-directions-g6towd`; its one-time live-DB ops
(listed under "Already done" below) remain done — do not redo them. The
runbook stays the permanent process; this file is throwaway — run it top
to bottom, then delete or overwrite it next deploy. Every command is
copy-pasteable; ⚠️ marks a judgment point that needs your eyes.*

> **🚨 ARC LINEUP CHANGED (2026-09-23) — `deploy/qdndo1-20260821` as-is
> fails every API call.** Its default family, **Kimi-K3, is retired**, as
> are GLM-5.2 and DeepSeek-V4-Flash. ARC now serves gpt-oss-120b, GLM-5.3
> and DeepSeek-V4.1-Flash, and limits concurrency **per model** (GLM-5.3: 4;
> the rest in `rate_limiter.ARC_MODELS`). The fix is on
> `claude/agent-neural-communication-mpwwbo` (OPEN_ITEMS #53): model table
> with default family **GLM-5.3**, plus per-model concurrency pools. Merge
> it before deploying. Everywhere below that says expect `Kimi-K3*`, expect
> `GLM-5.3*` instead. Check the live `.env` for a retired pin:
> ```bash
> grep -nE '^(MINI_VT_MODEL|LEVIATHAN_MODEL_FAMILY)' ~/Leviathan/.env   # none may name Kimi-*, GLM-5.2, DeepSeek-V4-Flash
> ```
> New knobs on that branch: `LEVIATHAN_BLANK_ROW_CONCURRENCY` (default 1,
> the conservative reading of the docs table — see #54) and
> `LEVIATHAN_WORKER_NOTES` (default on, #51). #30's finding that
> `json_object` mode 500s was measured on Kimi-K3 only. Unmeasured on the
> new models, so treat it as a premise.

> **📐 FRICTION OVERHAUL (2026-09-24, OPEN_ITEMS #56) — on
> `claude/agi-pilled-design-861xcp`, which already contains #53's branch,
> so merging it covers both.** The prompt soft cap, the displayed context
> budget, history pruning, the step caps and the walltime buffer now come
> from the model table or from `cycle_summary`, not K2.5/K2.6-era
> constants (ENGINEERING_PRACTICE §11). It also fixes a bug that has run
> since 1a.5: every normal brainstormer cycle saw only the first 8,000
> chars of its context manifest. **Expect at boot:**
> ```
> 📐 Context sizing: model=GLM-5.3 soft_cap=96000 manifest_budget=24000 (LEVIATHAN_CONTEXT_SIZING=window)
> 📦 Migration: added soft_cap_tokens column to cycle_summary
> 📦 Migration: added model column to cycle_summary
> ```
> ⚠️ **Judgment point — the GLM-5.3 window.** The table plans against the
> 128K in your ARC PDF. Z.AI documents GLM-5.3 at 1M natively. If ARC's
> page shows a bigger served window, edit `_FAMILY_CONTEXT_TOKENS` in
> `agents.py` before booting.
> **One row misbehaves → roll back that row** (all in `.env`):
> `LEVIATHAN_MAX_STEPS_WORKER=30` · `LEVIATHAN_MAX_STEPS_BRAINSTORMER=40`
> plus `LEVIATHAN_STEP_RHYTHM=fixed` · `LEVIATHAN_CONTEXT_SIZING=legacy`
> (80K cap, 8K budget, last-10 history, no worker pruning — the manifest
> truncation stays fixed) · `LEVIATHAN_PROMPT_SOFT_CAP_TOKENS=<n>` to
> shrink just the cap if calls get slow · `LEVIATHAN_CYCLE_WALLTIME_BUFFER_S=6300`.
> **Everything back at once:**
> ```bash
> cat >> ~/Leviathan/.env <<'ENV'
> LEVIATHAN_CONTEXT_SIZING=legacy
> LEVIATHAN_STEP_RHYTHM=fixed
> LEVIATHAN_MAX_STEPS_BRAINSTORMER=40
> LEVIATHAN_MAX_STEPS_WORKER=30
> LEVIATHAN_CYCLE_WALLTIME_BUFFER_S=6300
> ENV
> ```
> OPEN_ITEMS #55 lists what to read after a day.

> **🚨 BRANCH CORRECTION (2026-08-21).** This sheet previously pointed §1
> at `claude/grounding-deploy-restart-verify-t2863a`. **That branch does
> not contain the Kimi-K2.6 retirement fix** (`bd65593`) that the ARC
> blocker below demands — deploying it means every API call fails on the
> first cycle. The fix lives only on `…-qdndo1`, 13 commits ahead.
> Cherry-picking `bd65593` back onto `t2863a` was evaluated and **rejected**:
> it conflicts in `agents.py` (the very file that carries the model table)
> and modify/deletes `test_report_composer.py`, which `2faed92` created —
> i.e. it requires hand-resolving the boot-critical file and dropping its
> test. Of the 13 commits `qdndo1` adds, **10 are docs-only** (`writeup/`,
> OPEN_ITEMS, README, GOAL_DAG_REVIEW, ENGINEERING_PRACTICE, briefing);
> the runtime delta is just `2faed92` (Locutus composer — inert behind
> `LEVIATHAN_REPORT_AUTO`) and `28b3a3f` (**D2 conclude-delivery — ON by
> default**, see the watch list). Deploy `qdndo1`.

> **🔁 RECONCILED 2026-09-11 — the branch moved 30 commits under this
> sheet.** Everything below §8 was written on 2026-08-21 against tip
> `bd65593`. `deploy/qdndo1-20260821` is now at **`89fab5e`**, +30 commits,
> and **none of them are mentioned anywhere else in this file**. The
> checkout is already on that branch, so §1's checkout dance is NOT needed —
> a `git pull` is the whole of it:
>
> ```bash
> git -C ~/Leviathan status --short          # expect the known dirty set, nothing new
> git -C ~/Leviathan pull --ff-only origin deploy/qdndo1-20260821
> git -C ~/Leviathan log --oneline -1        # expect 89fab5e or later
> ```
>
> **Four changes in those commits have never executed.** They are premises,
> not measurements (ENGINEERING_PRACTICE §10), and this boot is what
> falsifies them. Each has a marker in §9's watch list:
>
> | change | what it does on first boot | commit |
> |---|---|---|
> | goal-failure scan | runs every consolidation pass; **ships in `detect` mode**, see the knob below | `3981e5a`, `b51ce23` |
> | `worker_action_outcome` | a worker declaring `stuck` now writes `tasks.status='stuck'` instead of `failed` | `3981e5a` |
> | `pin_memory` | returns the real rowcount; pinning a non-active memory now reports failure instead of success | `339927c` |
> | `record_failure` worker paths | three `failure_kind`s that have **never been observed in production** — no task has entered `failed` since 2026-05-29 | pre-existing |
>
> ⚠️ **Set the goal-failure scan to `detect` for this boot.** It is the first
> code ever to write `goals.failure_state` on the live DB. `detect` logs what
> it *would* mark and writes nothing, so you can size the backlog before
> letting it write. The probe measured **0 to mark / 0 to clear** on
> 2026-09-11 — only 1 of 103 goals is active — so expect silence, and treat
> a non-zero count as something to read before flipping to `on`.
>
> ```bash
> grep -q '^LEVIATHAN_GOAL_FAILURE_SCAN=' .env \
>   || echo 'LEVIATHAN_GOAL_FAILURE_SCAN=detect' >> .env
> grep -n '^LEVIATHAN_GOAL_FAILURE_SCAN=' .env   # expect exactly one line, =detect
> ```
>
> Also new and inert: `live_dead_census.py` (report, never a gate) and
> `probe_goal_failure_readonly.py` (read-only, safe against a running
> pipeline — it refuses to construct `MiniDatabase`, whose `__init__`
> migrates and would make it a second writer).

> **⚠️ NO `sqlite3` CLI ON THE ARC NODES.** Every `sqlite3 …` one-liner in
> the original sheet is unrunnable here (`which sqlite3` → nothing). All of
> them below have been rewritten as `python3 -` heredocs. Python's bundled
> sqlite3 is 3.51.1 **with FTS5**, so writes-via-python3 remain fine.

> **NOTE — schema names, for hand-written queries.** `goals` has
> `description` (NOT `goal`); `goal_edges` uses `from_goal` / `to_goal` /
> `relation` (NOT `src_goal_id` / `dst_goal_id`).

**What ships this boot (enforce flip):** everything the warn boot carried
(GROUNDING Part 2 direction handling + structural terminal-mode routing +
consolidation goal_id tagging + lineage-first retrieval) PLUS the branch
stack since — #20 kind-reclass, #21 watchdog, #2a tool-using reviewer,
#24.2 F4-teeth, #6/#17 salience+draft tools, #3 offsite leg, #24.3/#24.4/#24.4b
findability, #7 report generator (inert). This boot flips
`LEVIATHAN_DONE_GATE=enforce`, which arms the done-gate + creation gate +
F4 gate + salience gate together (their knobs default to it). Full branch
contents + per-gate watch items are in the NEXT RESTART block at the end.

**Already done on the live DB (skip — do NOT re-run):**
- `backfill_goal_kind.py --apply` — the two directions + seeded meta-goals
  are typed. Verify below, don't redo.
- `sweep_ungrounded_done.py` — reports clean.
- `retire_task.py task_6ca4083a --include-children --apply` — done.
- **§5 retirements — VERIFIED SETTLED 2026-08-21.** All four roots
  (`task_03d97f89`, `task_23b448e7`, `task_f567e586`, `task_248d82f4`) are
  terminal with **0 open descendants** across their 26/23/13/52-child
  subtrees. The round-2 tool worked. §5 is now a verify-only step.
- **§6 kind-typing — ALREADY APPLIED 2026-08-21.** All seven goals already
  read `destination`. §6 is now a verify-only step.
- **The §4c destination→direction edges are WIRED** (2026-08-21): the graph
  audit reports **0 orphans**. This includes both edges the post-boot list
  said to create by hand — see §7 and the post-boot block.

**Deploy-state changes already applied to `.env` (2026-08-21):**
- `MINI_VT_MODEL="Kimi-K2.6"` **removed** (the retired pin; roles now
  resolve through `agents._MODEL_FAMILIES`, family `Kimi-K3`).
- `LEVIATHAN_DONE_GATE` flipped `warn` → `enforce`. Exactly one such line.
- Pre-deploy `.env`, the discarded `db.py` `trap_query()` append, and the
  job-631401 salvage are preserved at
  `~/leviathan_salvage/20260821-predeploy/`.

---

## 0. Cancel jobs (watchdog FIRST)

```bash
squeue -u j23
# scancel <jobid> for each — the watchdog before the pipeline
```

## 1. Pull the deploy branch

✅ **DONE 2026-08-21** — recorded here so the sheet stays a faithful log;
skip to §2 unless you are re-running from a clean slate.

⚠️ First clean the dirty live checkout (job 631401's stray `trap_query()`
append to live `db.py`, ~03:00 07-17 — see the DIRTY CHECKOUT note in the
NEXT RESTART block): `git status`, `git diff db.py`, then
`git checkout -- db.py`. **Preserve it first** — it is review material, not
garbage. Keep `.staged/` and the stray root test files (don't let a
`git clean` eat them). Note `quarantine/` does **not** exist on this
checkout, despite the older note below.

```bash
# preserve, then discard (scratchpad dies with the session job — use $HOME)
D=~/leviathan_salvage/$(date +%Y%m%d)-predeploy; mkdir -p $D
git diff db.py > $D/db.py.trap_query.patch; cp db.py $D/db.py.live-dirty
cp .env $D/env.pre-deploy.bak
git checkout -- db.py logs/cognitive-631401.err

git fetch origin claude/grounding-deploy-spec-review-qdndo1
git checkout -B deploy/qdndo1-$(date +%Y%m%d) origin/claude/grounding-deploy-spec-review-qdndo1
# confirm you are at the intended tip — was bd65593 on 2026-08-21,
# is 89fab5e as of 2026-09-11 (see the RECONCILED block at the top):
git log --oneline -1
```

Then apply the enforce flip **and clear the retired model pin** before
booting:

```bash
sed -i '/^MINI_VT_MODEL=/d' .env                                    # K2.6 is RETIRED
sed -i 's/^LEVIATHAN_DONE_GATE=.*/LEVIATHAN_DONE_GATE=enforce/' .env
```

## 2. Snapshot the DB (before anything opens it)

```bash
cp data/cognitive_run.db data/cognitive_run.db.pre.$(date +%s)
```

## 3. Host sanity — full offline suite (all green expected)

```bash
python3 -c "import run_cognitive"
for t in test_*.py; do timeout 300 python3 "$t" >/dev/null 2>&1 && echo "PASS $t" || echo "FAIL $t"; done
```
Any `FAIL`: stop and fix before booting.
✅ **2026-08-21: 40/40 PASS** on `qdndo1` — including `test_conclude_delivery`
and `test_report_composer` (the two runtime commits `qdndo1` adds over
`t2863a`) and `test_rate_limiter` (bd65593's disarm).

Also verify the model fix resolves — this is the whole point of this
deploy, and it costs nothing to check offline:

```bash
set -a; source .env; set +a
python3 -c "
import agents; print('family:', agents.model_family())
for r in [None,'brainstormer','classifier','locutus','worker','reviewer','consolidator']:
    print(' ', r, '->', agents.get_model_name(r))"
```
Expect family `Kimi-K3` and **no** `⚠️ … not in ARC's served lineup` line.
Any such warning means a stale `MINI_VT_MODEL*` pin survived §1.

## 4. Confirm the directions are typed (should print `direction` twice)

```bash
python3 - <<'PY'
import sqlite3
c = sqlite3.connect("file:data/cognitive_run.db?mode=ro", uri=True)
for r in c.execute("SELECT id, kind, status FROM goals "
                   "WHERE id IN ('goal_argmax_jason_r','goal_dc072e53')"):
    print(" ", r)
PY
```
✅ **2026-08-21: PASS** — both `direction`, both `paused` (expected; the
post-boot block unpauses `goal_dc072e53` ONLY).

## 5. ✅ Audit roots — VERIFY ONLY (settled 2026-08-21, nothing to retire)

**All four roots are terminal with 0 open descendants** (subtrees of 26 /
23 / 13 / 52 children, all closed). The two corrections below are kept as
the record of how that was reached — you should not need to act on them.
Re-verify cheaply, and only read on if the count is non-zero:

```bash
python3 - <<'PY'
import sqlite3
c = sqlite3.connect("file:data/cognitive_run.db?mode=ro", uri=True)
for root in ('task_03d97f89','task_23b448e7','task_f567e586','task_248d82f4'):
    n = list(c.execute("""
      WITH RECURSIVE sub(id) AS (
        SELECT id FROM tasks WHERE parent_id=?
        UNION ALL SELECT t.id FROM tasks t JOIN sub s ON t.parent_id=s.id)
      SELECT COUNT(*) FROM tasks WHERE id IN (SELECT id FROM sub)
        AND status IN ('pending','active','failed','stuck')""", (root,)))[0][0]
    print(f"  {root}: {n} open descendant(s)")
PY
```
Expect `0` four times. The ⏹️ MAX_REACTIVATIONS breadcrumbs stay absent.

⚠️ **`retire_task.py` now requires `--reason` even for a dry-run** — the
sheet's old bare `python3 retire_task.py <id>` exits 2 with a usage error.
The dry-run form is `--reason "<why>" --include-children` *without*
`--apply`.

**⚠️ CORRECTION (job 631343 first-hour log, 2026-07-16):** the three
capped roots were believed retired, but retire_task.py silently no-oped
on them — an already-'done' root hit the "nothing to retire" early
return (exit 0) BEFORE the `--include-children` logic ran, so the open
subtrees were never written. The ⏹️ MAX_REACTIVATIONS breadcrumbs every
10m in the log are the tell. Fixed (+ test_retire_task.py) on branch
`claude/mid-deploy-grounding-part2-23ruic`; the fixed tool retires the
open subtree and leaves the root's terminal status untouched. Re-run:

⚠️ **The old cherry-pick here is now OBSOLETE.** The fixed `retire_task.py`
(BOTH rounds — see the SECOND CORRECTION below) is already in the deploy
branch `qdndo1` you pulled in §1. Do NOT `git checkout … 23ruic --
retire_task.py` — that older copy predates round 2 and would regress the
tool. **Historical only** — these retirements are already done; run them
again only if the verify above returns non-zero:

```bash
for r in task_03d97f89 task_23b448e7 task_f567e586; do
  python3 retire_task.py "$r" --reason "job-627421 capped root — remainder judged not worth doing (step 5)" --include-children --apply
done
```

**⚠️ SECOND CORRECTION (same evening):** the first fixed run still left
two 'pending' rows under task_03d97f89 that its private BFS walk missed
while the sensor's recursive query counted them — the ⏹️ loop persisted.
The tool now (a) walks via `db.get_scoped_project_state` itself, the
sensor's own query, so the two views are identical by construction, and
(b) after --apply re-reads the sensor's scope and prints a loud
post-check PASS/FAIL — it exits 1 rather than claim a success the
breadcrumb would contradict. (This round-2 tool is already in `qdndo1`;
no re-pull needed — just re-run, it's idempotent.) If the post-check
still FAILS, capture the printed row ids plus:

```bash
python3 - <<'PY'
import sqlite3
c = sqlite3.connect("file:data/cognitive_run.db?mode=ro", uri=True)
for r in c.execute("SELECT id, parent_id, status, created_at, updated_at, "
                   "substr(goal,1,60) FROM tasks "
                   "WHERE status IN ('pending','active','failed','stuck')"):
    print(r)
PY
```

— created_at newer than the retire run means something is RE-CREATING
tasks under a capped root (a different bug, worth the log); old
timestamps mean a walk/keying quirk to chase with the row ids in hand.

## 6. ✅ Type the six paused traps-build goals — ALREADY APPLIED (verify only)

**2026-08-21: all seven already read `destination`.** Verify, don't redo:

```bash
python3 - <<'PY'
import sqlite3
c = sqlite3.connect("file:data/cognitive_run.db?mode=ro", uri=True)
for g in ['goal_11bdd6e5','goal_d7dec3bd','goal_46e0f96a','goal_826cc2ff',
          'goal_b042b18f','goal_0a4f27b7','goal_0947f76a']:
    r = list(c.execute("SELECT kind, status, substr(description,1,48) "
                       "FROM goals WHERE id=?", (g,)))
    print(f"  {g}  {r[0][0]!r:<14} {r[0][1]:<8} {r[0][2]}" if r else f"  {g} MISSING")
PY
```
Expect `'destination'` seven times. Only if one is wrong, re-apply it:

```bash
python3 backfill_goal_kind.py --set-kind goal_11bdd6e5 --kind destination --apply   # failure-memory store (parent)
python3 backfill_goal_kind.py --set-kind goal_d7dec3bd --kind destination --apply   # Part 1 — mechanical capture
python3 backfill_goal_kind.py --set-kind goal_46e0f96a --kind destination --apply   # Part 2 — traps store + table
python3 backfill_goal_kind.py --set-kind goal_826cc2ff --kind destination --apply   # Part 3 — trap_query tool
python3 backfill_goal_kind.py --set-kind goal_b042b18f --kind destination --apply   # Part 4 — trap injection gate
python3 backfill_goal_kind.py --set-kind goal_0a4f27b7 --kind destination --apply   # Part 5 — trap_write tool
# SWE-bench goal: a destination that serves the research direction
python3 backfill_goal_kind.py --set-kind goal_0947f76a --kind destination --apply
```

## 7. Look at the goal graph (read-only)

```bash
python3 goal_graph_audit.py
# writes goal_graph.mmd — view at https://mermaid.live or a ```mermaid block
```

⚠️ **EXPECTATION CORRECTED 2026-08-21 — the old text here is obsolete.**
It said to expect `goal_argmax_jason_r` unserved and the freshly-typed
destinations orphaned. Neither is true any more. Current reading:

```
goals: 103 | directions: 7  destinations: 23  untyped: 73
edges: {'contributes_to': 115, 'requires': 24}
  🧭 goal_argmax_jason_r   24 live descendants
  🧭 goal_dc072e53         23 live descendants
  orphaned live goals: none — every live goal reaches a direction. 🎉
```

The traps-build stack is fully wired, `Part 1 → … → Part 5` as a `requires`
chain under `goal_11bdd6e5`, which `contributes_to` both directions. **#4c
is closed for these goals** — including the two edges the post-boot block
still tells you to hand-create (see the note there).

Five directions do still show "NOTHING points at this direction" —
`companionship`, `data_preservation`, `operational_stability`,
`universal_reward`, `working_ethics`. Those are the seeded meta-goals; no
destination has been judged to serve them yet. That is the live #4c
remainder and it is what the step-11 deliberation is for. Don't hand-wire.

⚠️ **NEW, worth your eyes: 73 of 103 goals are `untyped`** — most of the
graph. The done-gate you are arming in §9 keys off `kind`. Not a boot
blocker (the gate's subject goals are typed), but it is the largest
un-swept surface in the DB and it is not tracked anywhere else in this
sheet. Candidate for a `--reclassify` sweep (#20 tooling) post-boot.

## 8. Availability-override check

```bash
python3 - <<'PY'
import sqlite3
c = sqlite3.connect("file:data/cognitive_run.db?mode=ro", uri=True)
rows = list(c.execute("SELECT key, value FROM system_state WHERE key LIKE '%avail%'"))
print(rows or "  (empty) — PASS")
PY
```
Pass = empty output OR a `locutus_available_until` timestamp in the
PAST (locutus honors it only while it's in the future — `_active_until`;
the row outlives the effect, so expired residue is normal). Only a
FUTURE timestamp you didn't intend needs clearing:

```bash
python3 - <<'PY'
import sqlite3
c = sqlite3.connect("data/cognitive_run.db")
c.execute("DELETE FROM system_state WHERE key='locutus_available_until'")
c.commit(); print("cleared")
PY
```
✅ **2026-08-21: PASS** — `locutus_available_until = 2026-07-07 16:00:00`,
six weeks in the past. Expired residue, left in place.

## 9. Foreground smoke boot (ENFORCE this boot — the flip is live)

```bash
# pin the DB path (the code default was a bare ./cognitive_run.db until
# 2026-07-16 — a smoke from the repo root created and booted a FRESH
# empty DB; absolute path makes the smoke CWD-proof):
grep -q '^MINI_DB_PATH=' .env || echo "MINI_DB_PATH=$PWD/data/cognitive_run.db" >> .env
# This deploy runs ENFORCE (the §1 flip). VERIFY it — do not append, since a
# duplicate gate line later in .env would win under `source`. Expect exactly
# ONE line reading 'enforce' (or none at all — enforce is the code default):
grep -n '^LEVIATHAN_DONE_GATE=' .env
set -a; source .env; set +a
echo "done-gate = ${LEVIATHAN_DONE_GATE:-<unset→enforce default>}"   # expect enforce
python3 run_cognitive.py
```
✅ **2026-08-21 pre-checks already satisfied:** `MINI_DB_PATH` is pinned
absolute, and there is exactly one `LEVIATHAN_DONE_GATE=enforce` line (the
stray `=warn` from the 07-16 boot was removed in §1, not appended over).

⚠️ If that grep shows a stray `=warn` line (left over from the 2026-07-16
warn boot), delete it so it can't win the last-wins race:
`sed -i '/^LEVIATHAN_DONE_GATE=warn$/d' .env` — then re-run the §1 flip.

Watch for, in order:
- **migration lines — expect NONE on the real DB.** The only new-branch
  migration, `rebuilt goal_drift_flags`, fired at step 6's first open. The
  fresh-DB trio `added reactivation_count` / `added goal_id` /
  `built messages_fts` means you booted a WRONG/EMPTY DB — stop, check
  `MINI_DB_PATH`.
- **Matrix `(device: DqR4hgZiiC (reused))`** — a NEW device here means
  persistence is broken. Stop.
- **`📥 [git_ingest]`** — first boot on the live DB ingests the last 5
  commits, then watermarks. Disable with `LEVIATHAN_GIT_INGEST=off`.
- **NO `[RateLimit] pacing …` lines** — new as of bd65593. ARC dropped its
  hourly/per-minute limits, so pacing defaults to disarmed. Pacing lines
  still appearing means the disarm did not take.
- **Model ids in `[API Call]` lines read `Kimi-K3*`, never `Kimi-K2.6`.**
  A K2.6 id here means a stale pin survived and every call will fail.
- startup ping; boot structural drain (≤2 last direction cycles is fine —
  see runbook).

**New 2026-09-11 — the four unvalidated changes.** Absence is the expected
reading for most of these; the point is that the sheet says so in advance
rather than letting silence pass for either health or breakage:
- **`🩺 [GOAL_FAILURE:detect] would mark …`** — the scan, in detect mode.
  **Expect none**: the probe measured 0 to mark on 2026-09-11. Any line here
  means the DB moved since, and it is a read-before-flip, not an alarm.
  Seeing `[GOAL_FAILURE]` or `[GOAL_RECOVERED]` *without* `:detect` means the
  knob is on `on` — stop and check `.env`.
- **`⚠️ [DB] Pin no-op: … is absent or not active`** — the corrected
  `pin_memory`. Expect none unless the brainstormer pins a superseded
  memory; if it appears, that is the fix working, not a fault.
- **`failure_kind='worker_stuck'`** in the failures table, and
  `tasks.status='stuck'` — the first ever writer of that status. Only fires
  when a worker declares itself stuck. `stuck` was 0 rows on 2026-09-11.
- **`worker_exception` / `worker_no_finish` / `reviewer_rejected`** — three
  capture paths with **zero rows ever**, because no task has entered `failed`
  since 2026-05-29 and the call sites landed 2026-08-22. Unfalsified, not
  proven. The first worker failure of this boot is their test: if a task goes
  `failed` and no row appears in `failures`, capture is broken and is failing
  silently inside a try/except.

Clean → Ctrl-C.

## 10. Submit + tail

```bash
sbatch run_cognitive.sh
tail -f logs/cognitive-<jobid>.log
```
First hour: `[WRITE_GUARD]` zero; no 429s; `[RetrievalPath]` — should now
start showing `path=lineage` as consolidation tags accrue, not 100%
global_fallback; 🧭 direction stalled-flags clear on the first
consolidator pass, no 🚩 cycles on the two directions; `[STRUCTURAL_DROP]`
occasional-only. Then: `python3 verify_backup.py`.

⚠️ **NEW THIS DEPLOY — D2 conclude-delivery (`28b3a3f`) is ON by default.**
It is the one genuinely new always-on outward behavior `qdndo1` adds over
`t2863a`: when a deliberation concludes, its conclusion is now delivered at
the conclude actuator instead of being dropped. This is wanted — #8's report
never fired its delivery, and #22's horizon deliberation *requires*
same-cycle delivery on conclude. But it means **the first concluding
deliberation will message Jason**, which under the old build it would not
have. If it misfires (spurious or malformed sends on conclude), the kill
switch is `LEVIATHAN_CONCLUDE_DELIVERY=off` **alone** — do not un-flip the
done-gate for it. Lead length is `LEVIATHAN_CONCLUDE_LEAD_CHARS` (900).

## 11. Once healthy — seed the self-direction deliberation (#8) + start watchdog

⚠️ First check what deliberations the boot itself opened — if the two
directions are genuinely unserved (>7d without descendant task activity,
which is likely true), the first consolidator pass opens up to two
`[DIRECTION_UNSERVED]` post-mortems asking the per-direction version of
this same question:

```bash
python3 - <<'PY'
import sqlite3
c = sqlite3.connect("file:data/cognitive_run.db?mode=ro", uri=True)
for r in c.execute("SELECT id, title, phase, status FROM deliberations "
                   "WHERE status='active'"):
    print(" ", r)
PY
```

Seeding on top of those is fine but exceeds the active cap of 2 (the seed
script bypasses the tool-layer cap by design, and warns) — the idle lane
paces across ALL active deliberations, so each advances more slowly. Your
call: seed anyway (the global question integrates the per-direction ones),
or let the post-mortems conclude first.

```bash
python3 seed_self_direction_deliberation.py            # dry-run: report spec + active-count warning
python3 seed_self_direction_deliberation.py --apply    # create it
sbatch watchdog.sh                                     # NEVER before healthy
```
It advances on idle cycles and delivers its report through Locutus on
conclude. When it lands, the report should NAME the destination→direction
edge it recommends — that's how the orphans from step 7 start getting
wired (and the graph audit is the before/after).

---

## NEXT RESTART — flip enforce (THIS boot, as of 2026-08-21)

**Status update:** the ~24h warn read is done; this IS the enforce restart,
and the flip + branch pointer are now front-loaded into §1 so the sheet runs
top-to-bottom. This block stays as the authoritative reference for the
branch stack, the dirty-checkout cleanup, the post-boot sequence, and the
post-flip watch list. The sed below is the same flip §1 already applies
(idempotent — re-running is harmless).

**2026-08-21:** the system has been DOWN since job 631401 took a SIGTERM
mid-iteration 121 on 2026-07-17 07:07. Steps 0–8 were re-run and are green;
this restart resumes from a five-week cold stop, not from a live system.

```bash
sed -i 's/^LEVIATHAN_DONE_GATE=.*/LEVIATHAN_DONE_GATE=enforce/' .env
# (or delete the line — enforce is the default), then restart via steps 0–10.
```

**⚠️ BRANCH for that restart (updated 2026-08-21, THIRD update — this
supersedes the `t2863a` pointer below; see the BRANCH CORRECTION at the top
of the sheet for why):** deploy from
**`claude/grounding-deploy-spec-review-qdndo1`**. Everything described
below as living on `t2863a` is still accurate — `qdndo1` is a strict
descendant of it — and `qdndo1` adds, on top: the **ARC lineup fix**
(`bd65593`: Kimi-K2.6 retired, family/tier table, pacing disarmed — the
boot-critical one), **D2 conclude-delivery** (`28b3a3f`, ON by default, see
§10), the **Locutus report composer** (`2faed92`, inert behind
`LEVIATHAN_REPORT_AUTO`), and ten docs-only commits (`writeup/`,
GOAL_DAG_REVIEW, README, OPEN_ITEMS #26/#27/#28/#29).

The `t2863a` description that follows is retained for the branch-stack
lineage — it carries
**the #6/#17 build** (Locutus Phase 2 salience-as-code + draft
read/rewrite tools: the altitude/dedup gate at the deliver() chokepoint
— housekeeping refused with `⛔ [SALIENCE]` lines, near-duplicate sends
collapsed into the living draft under a flush-hold, `read_pending_draft`
/ `rewrite_pending_draft` brainstormer tools; knob
`LEVIATHAN_SALIENCE_GATE` (enforce|warn|off) defaults to the
`LEVIATHAN_DONE_GATE` value, so the enforce flip arms this gate too),
> 🚨 **BLOCKER ADDED 2026-08-21 — read before running any step below.**
> ARC **retired Kimi-K2.6**; it is absent from the current model docs
> (`docs.arc.vt.edu/ai/011_llm_api_arc_vt_edu`). Every hardcoded
> `Kimi-K2.6*` model id is dead, so a boot on the old config fails on
> **every** API call. Fixed in code the same day: models now resolve
> through a family/tier table (`agents._MODEL_FAMILIES`, default family
> `Kimi-K3`), switchable with `LEVIATHAN_MODEL_FAMILY`.
> **Deploy action required:** check ARC's `.env` for a stale
> `MINI_VT_MODEL` / `MINI_VT_MODEL_<ROLE>` pin naming K2.6 and remove or
> update it — an explicit pin still overrides the table, and boot now
> prints a loud `⚠️ … not in ARC's served lineup` warning if one survives.
> Same doc change: the **hourly and per-minute request limits are gone**
> (only 10 concurrent requests and 8,000 tokens per non-streaming request
> remain), so `rate_limiter` pacing now defaults to disarmed — expect no
> `[RateLimit] pacing …` lines and faster cycles. GLM-5.2, gpt-oss-120b
> and DeepSeek-V4-Flash (512k context) are also now available, which
> unblocks OPEN_ITEMS #14.

**the #3 offsite backup leg** (backup_db.py mirrors to
`LEVIATHAN_OFFSITE_REMOTE` via rclone when set — inert until the
one-time `rclone config`; see RELAUNCH_RUNBOOK's optional step), and
**the #24.3/#24.4 findability pair** (provenance.py: git tracking status
in the reviewer artifact pre-check + worker canon-vs-litter guidance;
git_ingest.py: boot-time ingest of commits-since-last-sha into memories,
wired right after crash recovery — expect a `📥 [git_ingest]` line on
boot; knob `LEVIATHAN_GIT_INGEST=off` disables, first boot on the live
DB ingests the last 5 commits then watermarks), **the #24.4b build**
(origin-header stamping + citability enforcement in the reviewer
pre-check — no new runtime behavior to watch; it strengthens the F2
review path), and **the #7 report generator** (report_digest.py: the
3-day progress report; the idle-loop cadence is env-gated OFF via
`LEVIATHAN_REPORT_AUTO`, so it deploys INERT — hand-produce report #1
with `python3 report_digest.py --days 3 --out report.html --compose`
(`--compose` gets the Locutus-written lead, added 2026-08-12; on any API
fault it degrades to the deterministic lead, so the flag is always safe),
get Jason's format sign-off, THEN set `LEVIATHAN_REPORT_AUTO=on`; it
respects quiet hours but not the salience gate). This branch is
`claude/grounding-deploy-restart-lfs9ot` plus all of the above. lfs9ot
in turn is `claude/grounding-part2-deploy-cont-q965x2` **plus the #2a
build**
(GROUNDING F2 shape (b): tool-using reviewer, `agents.run_review` at
both call sites, reviewer.yaml v2.5, pass mechanically refused without
a successful read-only probe — expect `[UNVERIFIED_PASS_REFUSED]` in
reviewer_verdict when the gate fires, and the
"⚠️ [run_review] no bash_readonly tool" log line only if the reviewer
was somehow built without its tool, which would mean a wiring
regression) **plus the #24.2 build** (F4-teeth: thin code-domain
decomposition contexts are rejected in-cycle with a retry message, and
refused outright → idle on forced decisions — watch for `[F4_GATE]`
lines; knob `LEVIATHAN_F4_CONTEXT_GATE` (enforce|warn|off) defaults to
the `LEVIATHAN_DONE_GATE` value, so the enforce flip arms this gate
too — if decompositions start bouncing pathologically, set
`LEVIATHAN_F4_CONTEXT_GATE=warn` alone rather than un-flipping the
done-gate). q965x2 in turn is
`claude/grounding-part2-deploy-cont-pkc83o` (which contains
`claude/mid-deploy-grounding-part2-23ruic`: the retire_task fixes, F9,
Matrix graceful close, OPEN_ITEMS #21 note; **plus the #20 build** —
KIND_RECLASSIFICATION_SPEC: goal_kind_transitions table +
reclassify_goal_kind + the conclude_deliberation payload +
backfill_goal_kind --reclassify/--open-deliberation; **and the #21 fix**
— watchdog silence alert gated on heartbeat freshness — resubmit the
watchdog from this branch too, or the idle-boot "may be stuck" false
alarms continue) **plus the horizon seed** (seed_horizon_deliberation.py
with its test, OPEN_ITEMS #22 and the #8/#22/#23 queue updates). Deploying from
anything older loses some of it. The new table CREATEs silently on first
open (no migration line — step 9's "expect NONE" guidance still holds).

**⚠️ THE LIVE CHECKOUT IS DIRTY (job 631401, ~03:00 07-17):** a worker
appended a module-level `trap_query()` to LIVE `db.py` — every other
edit in that run correctly hit `.staged/`, and the quarantine layer
stopped the staged set (that was the 🚨 message). Before step 1's
checkout: `git status`, `git diff db.py`, then discard the append
(`git checkout -- db.py`) — the reviewed path for that code is the
quarantined/staged copy, not a live hotfix. Keep `.staged/` and the stray
root-level test files the run wrote (don't let a `git clean` eat them
silently) — they're review/salvage material. (OPEN_ITEMS #23.)

✅ **RESOLVED 2026-08-21.** The append is discarded and the tree is clean.
The salvage is preserved at `~/leviathan_salvage/20260821-predeploy/`:
`db.py.trap_query.patch`, `db.py.live-dirty`, `task_manager.py`,
`test_trap_query.py`, `traps_store_audit.md`, `audit/`, and the pre-deploy
`.env`. Note: **`quarantine/` does not exist** on this checkout — only
`.staged/` does, so the older instruction to preserve it is moot. Also
note the salvage deliberately lives under `$HOME`, **not** the session
scratchpad, which is destroyed when the code-server job ends.

Post-boot, in order — the #8 report is settled input now (recovered from
the DB and read 2026-07-19; its Locutus delivery never fired):
1. ~~Wire the edges the report names — `goal_d7dec3bd → goal_11bdd6e5 →
   goal_dc072e53`~~ **✅ ALREADY WIRED (verified 2026-08-21** — both are
   present as `contributes_to`, and the graph audit reports 0 orphans).
   Remaining action: unpause **goal_dc072e53 ONLY** (argmax stays paused).
2. The report does NOT settle goal_0947f76a's kind, so:
   `python3 backfill_goal_kind.py --open-deliberation goal_0947f76a --apply`.
   (It currently reads `destination`; the deliberation is about whether
   that typing is *right*, so this is still live work.)
3. Once the system is quiet:
   `python3 seed_horizon_deliberation.py --apply` (OPEN_ITEMS #22 — the
   horizon question; its report commissions the strategy paper as a
   project, and requires same-cycle matrix_send delivery on conclude).

Post-flip watch: the first `⛔ [DONE_GATE] refused` on a live goal, then a
second refusal → the post-mortem deliberation opening (OPEN_ITEMS #2). If
refusals pile up with no deliberation opening, that's a bug — capture the
log. The same flip arms the two 2026-07-19 gates (their knobs default to
the `LEVIATHAN_DONE_GATE` value), so also watch:
- `[UNVERIFIED_PASS_REFUSED]` in reviewer_verdict — the F2(b) reviewer
  refusing a pass that ran no probe. Occasional is the gate working;
  every review failing this way means the reviewer's bash tool is broken
  (pair it with any "⚠️ [run_review] no bash_readonly tool" line).
- `⛔ [F4_GATE]` — thin code decompositions bounced in-cycle or refused
  at forced decisions. Occasional rejections followed by enriched
  retries is the design; pathological bouncing → set
  `LEVIATHAN_F4_CONTEXT_GATE=warn` alone, don't un-flip the done-gate.
- `⛔ [SALIENCE]` — housekeeping-altitude sends refused, or
  `[SALIENCE] similar to a send … collapsed` lines. Occasional refusals
  of post-mortem/drift chatter is the §57 contract working; a legit
  report being eaten (watch especially the horizon deliberation's
  required conclude-delivery, #22) means the classifier false-positived
  — set `LEVIATHAN_SALIENCE_GATE=warn` alone and capture the refused
  text + matched markers from the log. Note the gate stands DOWN while
  Jason has messaged within ~30 min, so testing it by chatting with the
  system won't fire it — that's by design, not a bug.

Two more, **new to the `qdndo1` deploy** and NOT armed by the enforce flip
(they are on by their own defaults):
- **D2 conclude-delivery** (`28b3a3f`) — a concluding deliberation now
  messages Jason at the conclude actuator. Wanted behavior (it is what
  makes #22's required conclude-delivery work), but it is new outward
  traffic. Kill switch: `LEVIATHAN_CONCLUDE_DELIVERY=off` alone.
- **Model resolution** (`bd65593`) — `[API Call]` lines must read
  `Kimi-K3*`. Any `Kimi-K2.6` id, or any `⚠️ … not in ARC's served lineup`
  warning at boot, means a stale pin survived §1 and every call will fail.
  Switch families with `LEVIATHAN_MODEL_FAMILY` (`GLM-5.2`,
  `gpt-oss-120b`, `DeepSeek-V4-Flash`).

## If it goes sideways

Rollback: watchdog → `~/leviathan_stable` + the step-2 snapshot. Gate
panic: `LEVIATHAN_DONE_GATE=off` + `LEVIATHAN_WRITE_GUARD=off` in `.env`,
restart. Don't hand-hotfix the live checkout — fix on a branch, redeploy.

**Knob-by-knob, so you reach for the narrowest one:**

| Symptom | Turn off |
|---|---|
| every API call fails / wrong model id | fix the `MINI_VT_MODEL*` pin; `LEVIATHAN_MODEL_FAMILY` |
| decompositions bounce pathologically | `LEVIATHAN_F4_CONTEXT_GATE=warn` |
| a legit report gets eaten | `LEVIATHAN_SALIENCE_GATE=warn` |
| sends refused as `project_shorthand` that read fine | `LEVIATHAN_SHORTHAND_GATE=warn` (OPEN_ITEMS #61; defaults to the salience mode) |
| spurious sends when a deliberation concludes | `LEVIATHAN_CONCLUDE_DELIVERY=off` |
| every review refused for no probe | reviewer bash tool is broken — capture the log |
| done-refusals pile up, no deliberation opens | bug — capture the log before `LEVIATHAN_DONE_GATE=off` |
| boot ingest misbehaves | `LEVIATHAN_GIT_INGEST=off` |

Reach for `LEVIATHAN_DONE_GATE=off` **last** — it un-arms four gates at once.
