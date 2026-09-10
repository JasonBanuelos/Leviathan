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
exist), one write path reports success on a no-op (`pin_memory`), and two
lanes (`tasks.status`, `goals.decomposition_status`) were not covered. A
fourth finding arrived by accident: `GROUNDING_AUDIT` F5 is fixed in code and
still marked open in the document.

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

## 6. Proposed OPEN_ITEMS entries

*Continuing the numbering `PROMOTION_LEDGER_FINDINGS` proposed through #40.
Not written to `OPEN_ITEMS.md` — proposed for Jason to place.*

**#41 · Memory supersession is a one-way door with no annotation.**
`create_memory_entry` sets `status = 'superseded'` on the entry it replaces;
no verb anywhere restores one, and no comment says the one-way-ness is
intended. The way *in* is now gated (`db.py:4240-4256`, F5's fix); the way
out does not exist. Either close the ratchet — a `restore_memory` mirroring
`resume_goal`, reason-required and chronicled — or annotate the write site
with the decision and its rationale, per §9. Note that the overlap gate
lowers the urgency without removing it: a supersession that clears the 0.3
threshold and is still wrong has no path back.

**#42 · `pin_memory` returns `True` regardless of rowcount.**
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

## 7. What this audit did not establish

- **`tasks.status` — the largest lane, uncovered.** Eight values
  (`pending`, `active`, `done`, `failed`, `stuck`, `awaiting_human`,
  `failed_resolved`, `paused`) across writes in `db.py`, `handler.py`,
  `run_cognitive.py` and `agents.py`. `stuck` and `awaiting_human` in
  particular look like states needing an exit verb, but the write sites were
  not traced to their callers and no claim is made here. This is the next
  pass.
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
