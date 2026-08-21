# DEPLOY_NEXT — copy-paste sheet for the next redeploy

*This is the concrete instantiation of RELAUNCH_RUNBOOK.md. **Updated
2026-07-20: this is now the ENFORCE-FLIP redeploy from
`claude/grounding-deploy-restart-verify-t2863a`** (the branch pointer
lives authoritatively in the NEXT RESTART block below; §1 and the header
were reconciled to it so the sheet is safe top-to-bottom). The prior
instantiation was the 2026-07-16 warn boot from
`claude/grounding-part2-directions-g6towd`; its one-time live-DB ops
(listed under "Already done" below) remain done — do not redo them. The
runbook stays the permanent process; this file is throwaway — run it top
to bottom, then delete or overwrite it next deploy. Every command is
copy-pasteable; ⚠️ marks a judgment point that needs your eyes.*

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

---

## 0. Cancel jobs (watchdog FIRST)

```bash
squeue -u j23
# scancel <jobid> for each — the watchdog before the pipeline
```

## 1. Pull the deploy branch

⚠️ First clean the dirty live checkout (job 631401's stray `trap_query()`
append to live `db.py`, ~03:00 07-17 — see the DIRTY CHECKOUT note in the
NEXT RESTART block): `git status`, `git diff db.py`, then
`git checkout -- db.py`. Keep `.staged/`, `quarantine/`, and the stray
root test files (don't let a `git clean` eat them).

```bash
git fetch origin claude/grounding-deploy-restart-verify-t2863a
git checkout claude/grounding-deploy-restart-verify-t2863a
git pull
# confirm you are at the intended tip (fdb07de or later):
git log --oneline -1
```

Then apply the enforce flip before booting (per the NEXT RESTART block):

```bash
sed -i 's/^LEVIATHAN_DONE_GATE=.*/LEVIATHAN_DONE_GATE=enforce/' .env
# (or delete the line — enforce is the default)
```

## 2. Snapshot the DB (before anything opens it)

```bash
cp data/cognitive_run.db data/cognitive_run.db.pre.$(date +%s)
```

## 3. Host sanity — full offline suite (all green expected)

```bash
python3 -c "import run_cognitive"
for t in test_*.py; do python3 "$t" >/dev/null 2>&1 && echo "PASS $t" || echo "FAIL $t"; done
```
Any `FAIL`: stop and fix before booting.

## 4. Confirm the directions are typed (should print `direction` twice)

```bash
sqlite3 data/cognitive_run.db "SELECT id, kind FROM goals WHERE id IN ('goal_argmax_jason_r','goal_dc072e53');"
```

## 5. ⚠️ Audit roots still open (judge each: pause if children worth doing, else retire)

```bash
# the three job-627421 reactivation-capped roots — inspect first
sqlite3 data/cognitive_run.db "SELECT id, goal, status, reactivation_count FROM tasks WHERE id IN ('task_03d97f89','task_23b448e7','task_f567e586');"
# task_248d82f4 — same done-root + open-children shape?
python3 retire_task.py task_248d82f4                      # dry-run, lists open descendants
# then, per your call:  python3 retire_task.py <id> --reason "<why>" --include-children --apply
```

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
branch `t2863a` you pulled in §1. Do NOT `git checkout … 23ruic --
retire_task.py` — that older copy predates round 2 and would regress the
tool. Just run the retirements (only if the roots are still open — judge
with the dry-run first):

```bash
for r in task_03d97f89 task_23b448e7 task_f567e586; do
  python3 retire_task.py "$r" --reason "job-627421 capped root — remainder judged not worth doing (step 5)" --include-children --apply
done
# verify (expect 0; the ⏹️ lines also stop immediately):
sqlite3 data/cognitive_run.db "WITH RECURSIVE sub(id) AS (SELECT id FROM tasks WHERE parent_id IN ('task_03d97f89','task_23b448e7','task_f567e586') UNION ALL SELECT t.id FROM tasks t JOIN sub s ON t.parent_id=s.id) SELECT COUNT(*) FROM tasks WHERE id IN (SELECT id FROM sub) AND status IN ('pending','active','failed','stuck');"
# task_248d82f4: cheap re-confirm with the fixed tool (dry-run):
python3 retire_task.py task_248d82f4
```

**⚠️ SECOND CORRECTION (same evening):** the first fixed run still left
two 'pending' rows under task_03d97f89 that its private BFS walk missed
while the sensor's recursive query counted them — the ⏹️ loop persisted.
The tool now (a) walks via `db.get_scoped_project_state` itself, the
sensor's own query, so the two views are identical by construction, and
(b) after --apply re-reads the sensor's scope and prints a loud
post-check PASS/FAIL — it exits 1 rather than claim a success the
breadcrumb would contradict. (This round-2 tool is already in `t2863a`;
no re-pull needed — just re-run, it's idempotent.) If the post-check
still FAILS, capture the printed row ids plus:

```bash
sqlite3 data/cognitive_run.db "SELECT id, parent_id, status, created_at, updated_at, substr(goal,1,60) FROM tasks WHERE status IN ('pending','active','failed','stuck');"
```

— created_at newer than the retire run means something is RE-CREATING
tasks under a capped root (a different bug, worth the log); old
timestamps mean a walk/keying quirk to chase with the row ids in hand.

## 6. Type the six paused traps-build goals (all destinations)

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

## 7. Look at the goal graph (read-only; see the orphans + fragmentation)

```bash
python3 goal_graph_audit.py
# writes goal_graph.mmd — view at https://mermaid.live or a ```mermaid block
```
⚠️ Expect `goal_argmax_jason_r` to show "NOTHING points at this direction",
and the freshly-typed destinations to show as orphans. That's #4c — the
missing destination→direction edges. Don't hand-wire them here; the
self-direction deliberation (step 11) is what proposes and creates them.

## 8. Availability-override check

```bash
sqlite3 data/cognitive_run.db "SELECT * FROM system_state WHERE key LIKE '%avail%';"
```
Pass = empty output OR a `locutus_available_until` timestamp in the
PAST (locutus honors it only while it's in the future — `_active_until`;
the row outlives the effect, so expired residue is normal). Only a
FUTURE timestamp you didn't intend needs clearing:
`DELETE FROM system_state WHERE key='locutus_available_until';`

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
⚠️ If that grep shows a stray `=warn` line (left over from the 2026-07-16
warn boot), delete it so it can't win the last-wins race:
`sed -i '/^LEVIATHAN_DONE_GATE=warn$/d' .env` — then re-run the §1 flip.
Watch for, in order: **migration lines — expect NONE on the real DB**
(the only new-branch migration, `rebuilt goal_drift_flags`, fired at
step 6's first open; the fresh-DB trio `added reactivation_count` /
`added goal_id` / `built messages_fts` means you booted a WRONG/EMPTY
DB — stop, check MINI_DB_PATH); Matrix `(device: DqR4hgZiiC (reused))`
— a NEW device here = persistence broken, stop; startup ping; boot
structural drain (≤2 last direction cycles is fine — see runbook).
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

## 11. Once healthy — seed the self-direction deliberation (#8) + start watchdog

⚠️ First check what deliberations the boot itself opened — if the two
directions are genuinely unserved (>7d without descendant task activity,
which is likely true), the first consolidator pass opens up to two
`[DIRECTION_UNSERVED]` post-mortems asking the per-direction version of
this same question:

```bash
sqlite3 data/cognitive_run.db "SELECT id, title, phase, status FROM deliberations WHERE status='active';"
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

## NEXT RESTART — flip enforce (THIS boot, as of 2026-07-20)

**Status update:** the ~24h warn read is done; this IS the enforce restart,
and the flip + branch pointer are now front-loaded into §1 so the sheet runs
top-to-bottom. This block stays as the authoritative reference for the
branch stack, the dirty-checkout cleanup, the post-boot sequence, and the
post-flip watch list. The sed below is the same flip §1 already applies
(idempotent — re-running is harmless).

```bash
sed -i 's/^LEVIATHAN_DONE_GATE=.*/LEVIATHAN_DONE_GATE=enforce/' .env
# (or delete the line — enforce is the default), then restart via steps 0–10.
```

**⚠️ BRANCH for that restart (updated 2026-07-20, second update):**
deploy from `claude/grounding-deploy-restart-verify-t2863a` — it carries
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
quarantined/staged copy, not a live hotfix. Keep `.staged/`,
`quarantine/`, and the stray root-level test files the run wrote (don't
let a `git clean` eat them silently) — they're review/salvage material.
(OPEN_ITEMS #23.)

Post-boot, in order — the #8 report is settled input now (recovered from
the DB and read 2026-07-19; its Locutus delivery never fired):
1. Wire the edges the report names — `goal_d7dec3bd → goal_11bdd6e5 →
   goal_dc072e53` (add_goal_edge / #20 tooling), then unpause
   **goal_dc072e53 ONLY** (argmax stays paused).
2. The report does NOT settle goal_0947f76a's kind, so:
   `python3 backfill_goal_kind.py --open-deliberation goal_0947f76a --apply`.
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

## If it goes sideways

Rollback: watchdog → `~/leviathan_stable` + the step-2 snapshot. Gate
panic: `LEVIATHAN_DONE_GATE=off` + `LEVIATHAN_WRITE_GUARD=off` in `.env`,
restart. Don't hand-hotfix the live checkout — fix on a branch, redeploy.
