<!-- Leviathan-Origin: audit-session goal=state-transition-audit 2026-09-10 -->

# Findings — every lifecycle state against the verbs that enter and leave it

*Run 2026-09-10 against the repository checkout at `d77429d`, read-only: no
database was opened, no pipeline touched. Companion to
`docs/audit/PROMOTION_LEDGER_FINDINGS.md`, which found the same defect class
in the self-modification ledger; the shared rule this pair produced is
`ENGINEERING_PRACTICE.md` §9.*

**One-line answer.** Of six lifecycle state fields, two terminal states are
deliberate and annotated in place (goals `done`, deliberations `concluded`),
one is a genuine unannotated ratchet (`memory_entries`
`superseded`/`decayed` — the way *in* is gated, the way *out* does not
exist), and one write path reported success on a no-op (`pin_memory`, since
fixed). One lane, `goals.decomposition_status`, was not covered.

`tasks.status` was covered in a later pass (§5b) and was written up as the
largest finding here — three of its eight values supposedly unwritable.
**Two thirds of that is retracted**: `awaiting_human` and `paused` have live
writers in `handler.py` that a truncated search missed. Only `stuck` was
real, and it now has a writer. A separate finding arrived by accident:
`GROUNDING_AUDIT` F5 was fixed in code and still marked open in the
document, which turned out to be four of five unmarked findings.

---

## 0. What prompted this

`resume_goal` needed three commits to land — `e7ee457` (the verb did not
exist), `afabb91` (it existed but was unreachable from the state it repairs),
`a9a2d6d` (reachable, but no cycle ran in which to reach it). That is one
instance. This audit asks whether the class has other instances.

`PROMOTION_LEDGER_FINDINGS` #34 and #36 are the same class from two other
directions — a state change that bypasses the state machine entirely, and a
terminal state deleted by the same transaction that writes it. Together the
three shapes are: **no exit, no reachability, no record, or no single door.**

## 1. Scope

`db.py` at `d77429d` declares 26 tables with 18 `CHECK(... IN (...))` enum
columns. Most are classification tags that do not ratchet (`kind`, `domain`,
`category`, `sender`, `agent_type`, `relation`, `delta_kind`, `flag_type`).
Six are lifecycle state:

| field | values |
|---|---|
| `goals.status` | `active`, `paused`, `done` |
| `goals.decomposition_status` | `needed`, `in_progress`, `satisfied`, `failed` |
| `deliberations.status` | `active`, `concluded` |
| `deliberations.phase` | `diverge`, `research`, `adversarial`, `converge` |
| `tasks.status` | `pending`, `active`, `done`, `failed`, `stuck`, `awaiting_human`, `failed_resolved`, `paused` |
| `memory_entries.status` | `active`, `superseded`, `decayed` |

Four were analysed transition-by-transition. Two were not — see §6.

## 2. `goals.status` — closed, and deliberately one-way at `done`

| transition | verb | reachable from |
|---|---|---|
| — → `active` | `set_goal` (mints a new id) | structural cycles only (`run_cognitive.py:1902`) |
| `active` → `paused` | `pause_goal` | structural cycles only |
| `paused` → `active` | `resume_goal` (`:1894`) | **every brainstormer cycle** |
| `active` → `done` | `mark_goal_done` | structural cycles only |
| `done` → * | *refused, with a reason* | — |

**Passes.** The `done` refusal is annotated at the point of refusal and names
the alternative:

> `{gid}` is done, not paused. Reopening a closed goal is a different
> decision — create a new goal or raise it with Jason.

**The reachability ordering here is the finding worth preserving.** Every
verb that *stops* work sits behind `if claim_goal_id is not None:` —
structural cycles only. The verb that *restarts* it is ungated. That
asymmetry is what `afabb91` bought at the cost of an idle afternoon, and it
is the correct direction: an exit must never be harder to reach than the
entry that created the state.

## 3. `deliberations` — closed, terminal by spec

`conclude_deliberation` (`db.py:3954`) guards on `WHERE id = ? AND status =
'active'` and returns `cursor.rowcount > 0`. Its docstring carries the
design decision inline: *"Abandonment is a concluded deliberation whose
report says so — one terminal state by design (spec §3)."* Confirmed against
`DELIBERATION_SPEC.md:89-90` — *"one terminal state, no separate status
value."*

`seed_reopen_deliberation.py` is **not** a workaround for a missing reopen
verb, despite appearances: it seeds a *new* deliberation under a new title,
exactly as the design intends. Recorded here because this audit initially
read it the other way.

`deliberations.phase` moves freely among its four values via
`set_deliberation_phase`, guarded on `status = 'active'`. No ratchet.

## 4. `memory_entries.status` — the one open ratchet

| transition | verb |
|---|---|
| — → `active` | `create_memory_entry` |
| `active` → `superseded` | `create_memory_entry` (`db.py:4272-4274`), as a side effect of writing the superseding entry |
| `active` → `decayed` | decay path |
| `superseded` → `active` | **none found** |
| `decayed` → `active` | **none found** |

Unlike goals `done` and deliberations `concluded`, nothing at the write site
says this is deliberate. The brainstormer has `recall`, `forget`, `pin`,
`unpin` and `summarize_and_replace` (`run_cognitive.py:1700-1704`) — none
restores a superseded entry.

`GROUNDING_AUDIT` **F5** covers the way *in* — *"Memory supersession is an
unchecked true-memory silencer"*, P1. **Correction (2026-09-10): F5's
prescribed fix has shipped and the audit document is stale.** F5 asks for
"similarity(old, new) above a threshold, else the new entry is stored WITHOUT
silencing the old"; `db.py:4240-4256` implements exactly that — Jaccard over
3+ character words, threshold 0.3, plus refusal when the target is missing or
not active, emitting `[SUPERSEDE_REFUSED]` and storing the new entry without
silencing anything. F5 simply never got the **FIXED** marker its siblings F1,
F3, F6 and F9 carry. Found by a test written for #42, which superseded two
unrelated strings and was refused.

What this audit adds is the way *out*, and F5 anticipated it in one clause:
"the superseded row survives (reversible)". That is true of the row and not
of the system. No verb restores a superseded entry, so recovery requires a
human with direct database access. Reversible-in-principle and
reversible-by-the-system are different properties, and only the first
holds.

## 5. `pin_memory` reports success on a no-op

`db.py:4349-4363`:

```python
conn.execute(
    "UPDATE memory_entries SET pinned = 1 WHERE id = ? AND status = 'active'",
    (mem_id,)
)
conn.commit()
print(f"[DB] Pinned memory {mem_id}")
return True
```

`rowcount` is never consulted. Pinning a `superseded` or `decayed` entry —
or a nonexistent id — prints the success line and returns `True` having
changed nothing. The caller cannot distinguish it from a real pin, and the
pin budget check above it (`max 8`) will keep reporting room that the entry
never occupied.

This is inconsistent with the file's own convention: `db.py:1426`, `:2658`,
`:3351`, `:3952` and `:3971` all return or branch on `cursor.rowcount > 0`.
It is `ENGINEERING_PRACTICE` §8 inside the database layer — a signal that
reports the operation, not the artifact.

## 5b. `tasks.status` — three of eight values have no writer (added 2026-09-10)

The eight values in the `CHECK` at `db.py:467` divide cleanly:

| value | live writer |
|---|---|
| `pending` | `reset_stale_active_tasks` (`db.py:1444`), `run_cognitive.py:272`, `:299` |
| `active` | `run_cognitive.py:354`, `:912`, `:2382` |
| `done` | `run_cognitive.py:402`, `:1149`, `:2426` |
| `failed` | `run_cognitive.py:385`, `:404`, `:457` |
| `failed_resolved` | `run_cognitive.py:2088`, `retire_task.py:161`, `:174` |
| `stuck` | **none** — the only one that held up (0 rows live; writer added 2026-09-10) |
| `awaiting_human` | ~~none~~ → **`handler.py:433` and `:446`** |
| `paused` | ~~none~~ → **`handler.py:718`** |

> ## ⚠️ RETRACTION, 2026-09-11 — two thirds of this section was wrong
>
> This section claimed three task statuses were declared, rendered, ranked,
> read, and **unwritable**. Two of the three have live writers in
> `handler.py`, which is an entry-point module, on routine paths:
>
> - **`awaiting_human`** — `handler.py:433` and `:446`, in the "blocked,
>   need Jason" handler. When the system tells Jason it is stuck and needs
>   him, it parks the active root in this state. Both call sites are in the
>   normal message-to-Jason flow, one on the deduplicated branch and one
>   after `locutus.deliver`.
> - **`paused`** — `handler.py:718`, in `_handle_switch_project`: "Pause
>   current project", immediately before activating the target.
>
> Only **`stuck`** was genuinely writerless, and that has been re-verified
> without truncation.
>
> **How the error happened, precisely.** The search that established
> "handler_patch.py is the only writer" was piped through `head -8`.
> `handler.py:718` is line **24** of that grep's output. Eight lines were
> read as the whole answer. The same truncation hid both writers.
>
> This matters more than the finding it broke: a search whose purpose is to
> prove *absence* cannot be truncated, because the evidence for absence is
> the part that got cut. Written up as `ENGINEERING_PRACTICE` §8.
>
> **What the live database says, and why it looked like confirmation.** The
> probe found 0 `awaiting_human` rows, which read as proof of deadness and
> is nothing of the sort: `run_cognitive.py:910` *clears* the state back to
> `active` as soon as Jason sends a message. It is a transient state with a
> writer and a resetter, so zero rows at rest is the expected reading, not
> evidence of a missing writer. The 4 `paused` rows are all root tasks
> (`parent_id IS NULL`), last updated 2026-04-24 and 2026-07-06 — exactly
> what project-switching leaves behind.
>
> **The consequences below are retracted in full.** `run_cognitive.py:910`
> and `:1020` are NOT dead branches; they handle a state the system really
> enters. The `stuck` half of the finding stands.

The only writers of the last three are in two modules that nothing
imports:

- **`task_manager.py`** — `mark_task_stuck`, `mark_task_awaiting_human`,
  `mark_task_failed_resolved`, `resolve_tasks`, and
  `transition_task_status`, whose docstring reads *"This is the canonical
  path for all task status updates."* `grep -rn "import task_manager"`
  across the tree returns nothing. The module's only mentions anywhere are
  a filename in a `DEPLOY_NEXT.md` list and a directory listing pasted
  into an audit transcript.
- **`handler_patch.py`** — the sole writer of `paused` for tasks
  (`:11`). Also never imported.

**`task_manager` would fail even if it were called.** `_log_task_event`
inserts into `task_events`; there is no `task_events` table in `db.py`.
The insert sits inside a `try/except` that prints and continues, so the
canonical-path module would have written statuses while silently dropping
every event it exists to record. Two independent reasons it does nothing,
neither of which raises.

This is `#42`'s defect at module scale, and the mirror of the
`resume_goal` finding: not a state you cannot leave, but **states nothing
can enter.**

### The dead readers are the reason this matters

An unreachable state would be harmless if nothing depended on it. These
have live consumers:

- `run_cognitive.py:910` — *"Reset awaiting_human if Jason sent a
  message"*, flipping the root back to `active`. Cannot fire.
- `run_cognitive.py:1020` — routes an `awaiting_human` root into a
  deliberation cycle, with a comment tying it to §49's idle-park. Cannot
  fire.
- `run_cognitive.py:1164` — selects `failed`/`stuck` tasks; the `stuck`
  half is inert.
- `run_cognitive.py:324-325` — renders 🚧 / ⏸️ / 💤 icons for all three.
- `report_digest.py:94`, `goals.py:25`, `seed_v23_memories.py:130` — all
  filter on statuses that cannot occur.

`staged_run_cognitive.py` went further and built a ranking apparatus
around them — a documented sort order (`active > stuck > awaiting_human >
pending > failed > failed_resolved`, `:251`) and two weight maps
(`"stuck": 20, "awaiting_human": 10` at `:281`; `200` / `160` at `:293`).
So both the live and staged lines treat these as ordinary states while no
line of either can produce one.

Not a 1a.5 regression, as far as this audit can tell: the staged fork
does not write them either. They appear never to have been wired.

## 6. Proposed OPEN_ITEMS entries

*Continuing the numbering `PROMOTION_LEDGER_FINDINGS` proposed through #40.
**Placed in `OPEN_ITEMS.md` on 2026-09-11**: #41 in Next, #44/#47/#48 in Now,
#42/#43/#46 in the done log, #45 in the done log as part-done/part-retracted.
The text below is the evidence each item points back to.*

**#41 · Memory supersession is a one-way door with no annotation.**
`create_memory_entry` sets `status = 'superseded'` on the entry it replaces;
no verb anywhere restores one, and no comment says the one-way-ness is
intended. The way *in* is now gated (`db.py:4240-4256`, F5's fix); the way
out does not exist. Either close the ratchet — a `restore_memory` mirroring
`resume_goal`, reason-required and chronicled — or annotate the write site
with the decision and its rationale, per §9. Note that the overlap gate
lowers the urgency without removing it: a supersession that clears the 0.3
threshold and is still wrong has no path back.

**#42 · `pin_memory` returns `True` regardless of rowcount.** *(FIXED
2026-09-10, `339927c` — kept here for the record, per §9's rule that a
closed finding must say so.)*
`db.py:4349-4363` guards the UPDATE on `status = 'active'` but ignores
`cursor.rowcount`, printing `[DB] Pinned memory {id}` and returning `True`
even when nothing matched. Return `cursor.rowcount > 0` per the convention
at `:1426`, `:2658`, `:3351`, `:3952`, `:3971`, and let the tool surface the
failure. Add a test pinning a superseded entry.

**#43 · `GROUNDING_AUDIT` F5 is fixed in code and unmarked in the document.**
The overlap gate F5 specifies is live at `db.py:4240-4256`; F5 still reads as
an open P1 finding because it never received the **FIXED** marker used by F1,
F3, F6 and F9. A reader triaging that file today would rank a closed finding
as open. Mark it, with the commit and date. Worth a sweep of the other open
F-numbers in the same file for the same staleness — this one was found by
accident.

**#44 · `task_manager.py` is unreferenced, and writes to a table that does
not exist.** Nothing imports it, though `transition_task_status` describes
itself as "the canonical path for all task status updates". It is the only
writer of `stuck` and `awaiting_human`, and its `_log_task_event` inserts
into a `task_events` table absent from `db.py`'s schema — inside a
`try/except` that prints and continues. `_capture_failure`
(FAILURE_MEMORY_SPEC Part 1) is dead with it. Decide the module's fate
rather than leaving it readable-and-inert: wire it in as the canonical path
it claims to be (adding the `task_events` table), or delete it and move
`resolve_tasks` next to the live `_resolve_tasks` in `handler.py`. Either
way it should stop being the answer a reader finds when they grep for task
lifecycle management. Adjacent to
`docs/audit/failure_logging_infrastructure_audit.md`, which found the
*traps* table equally inert — same shape, different table, and that audit
did not cover this module.

**#45 · Three task statuses are declared, rendered, ranked, and read — and
cannot be written.** *(PARTIALLY SHIPPED 2026-09-10: `stuck` now has a
writer. `run_cognitive.worker_action_outcome` maps a worker's `action='stuck'`
to the `stuck` status and a `worker_stuck` failure_kind, instead of folding it
into `failed` with a step-limit guess. `goals.detect_goal_failures` rule (a)
was widened to count `stuck` in the same change — otherwise the new status
would have quietly removed those tasks from goal-failure detection.
`test_worker_stuck_status.py` covers both halves. **The rest of this item is
RETRACTED — see §5b.** `awaiting_human` (`handler.py:433`, `:446`) and
`paused` (`handler.py:718`) both have live writers on routine handler paths;
the search that missed them was truncated with `head -8` and the writers sit
at line 24 of its output. `run_cognitive.py:910`/`:1020` are not dead
branches. Only the `stuck` third of this finding was real, and it is now
fixed.)* `stuck`, `awaiting_human` and `paused` are in the
`CHECK` at `db.py:467` and have live consumers, including two branches that
can never fire: `run_cognitive.py:910` (reset `awaiting_human` when Jason
messages) and `:1020` (route an `awaiting_human` root to a deliberation
cycle). Either wire writers — the worker's `action='stuck'` is the obvious
source, currently handled identically to `finish` at `agents.py:2315` — or
remove the states and their readers. The current arrangement is the worst
of the three: code that looks like it handles a case, reviewed as though it
does. Note `handler_patch.py` is the only writer of task `paused` and is
also never imported.

## 7. What this audit did not establish

- **`tasks.status` was covered in §5b** and is no longer open. What that
  section does *not* establish is intent: whether the three unwritable
  states are abandoned design, work interrupted before its writer landed,
  or states deliberately reserved. The reader branches suggest the second,
  but no commit or spec was found stating it either way.
- **`goals.decomposition_status`** — four values with `claim_decomposition`,
  `release_decomposition` and `reset_stale_decompositions` writing them;
  `reset_stale_decompositions` looks like a timeout-driven exit, which would
  make this lane closed, but that was not verified.
- **`goal_drift_flags`** — whether a raised flag is ever cleared, and by
  what.
- **Runtime state.** Nothing was checked against the live database. The
  counts in `e7ee457` (25 paused goals, 0 active) are quoted from that commit
  message, not re-measured.
- **The `.staged/` fork family.** `staged_agents.py`,
  `staged_consolidation.py` and `staged_run_cognitive.py` differ from their
  live counterparts by 692, 352 and 915 lines; this audit read only the live
  files. If any fork is authoritative anywhere, its transitions are unaudited.

## 8. Provenance of this document

Produced 2026-09-10 from the repository checkout at `d77429d` on branch
`claude/code-review-timeline-bodsvm`, by reading `db.py`, `run_cognitive.py`,
`agents.py`, `DELIBERATION_SPEC.md` and `GROUNDING_AUDIT.md`, plus
`git log -S'resume_goal'`. No database was opened; no runtime state was
sampled; no fix was applied. Every line and file reference above was checked
against the file at that commit.

**Method note.** The write-site scan that produced §5b initially counted
`confirm_task_dispatch` (`db.py:1419-1423`) as a writer of `pending`. It is
not: it sets `dispatch_confirmed_at` and merely *guards* on
`status = 'pending'`. A regex reading a few lines around each `UPDATE tasks`
cannot tell SET from WHERE, and made the identical mistake on `pin_memory`
earlier in this audit. Every line reference in §5b was afterwards checked
against the file individually; that is what caught it.

**Amended 2026-09-10** after `#42` was fixed: §4's claim that supersession is
unchecked on the way in was wrong — `GROUNDING_AUDIT` F5's fix is live at
`db.py:4240-4256` and only its document marker is missing. The error was
mine, not the file's: F5's status marker was read as the state of the code.
That is `ENGINEERING_PRACTICE` §8 committed inside an audit whose subject is
§8, which is worth recording rather than quietly patching. Found by
`test_pin_memory_rowcount.py`, which superseded two unrelated strings and was
refused.

Two further claims made in the originating conversation were **wrong and are
corrected here**: that concluded deliberations were an open ratchet needing a
hand-written seeder script (they are terminal by spec, and the seeder writes
a new deliberation), and that `pin_memory` restored superseded entries (the
`status = 'active'` at `db.py:4358` is a WHERE guard, not a write).
