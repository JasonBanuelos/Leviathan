# Deliberation Spec — extended multi-cycle thinking with a journal

*Drafted 2026-07-03 (Fable 5 session). Companion to briefing §53.*

**Scale posture** (ENGINEERING_PRACTICE §11, 2026-09-24): the journal, the
phases and the conclude obligation are invariant; the no_delta warning
retires quietly (§11 R5). This machinery is thesis A1's instrument, so
whether its benefit is a gap that closes or a lift that holds is open (§11,
"What this does to the thesis").

## 1. The gap this closes

The system is built for focused-mode cognition: a ~40-step cycle, with
cross-cycle continuity squeezed through the goal-scoped scratchpad's 8K-char
cap. That cap is the right forcing function for *decisions* and the wrong
substrate for *deliberation* — the considered-and-rejected paths, half-formed
hunches, and per-option evidence that hour six of thinking needs from hour
one are exactly what repeated distillation throws away. Briefing §15 named
this ("the scratchpad approximates cross-cycle continuity but is goal-scoped
and decision-driven, not wandering"); §38.3 catalogued it as the diffuse-mode
gap and § 52's meta-observation handed us the design: the highest-functioning
Leviathan instance is the Jason+Claude loop, and that loop's thinking
substrate is the *briefing document itself* — append-only, unbounded, session
logs never deleted, distillations layered on top, re-read cold at every
session start.

This spec gives Leviathan its own briefing: a **deliberation** object (a
named, multi-cycle question) backed by an append-only, FTS-indexed
**journal**, with a mechanical **progress sense** (the delta discipline) and
a phase structure that forces frame-plurality before convergence.

Target behavior: Jason asks "spend a day thinking about what our goals
should be and come back with a short report." The system runs a chain of
cycles against one deliberation, journals as it goes, notices when it has
stopped adding information, converges, stores a report, and sends Jason a
short summary through the Locutus door.

## 2. Design principles

- **Journal unbounded, scratchpad capped.** The journal is where thinking
  *accumulates*; the scratchpad keeps holding only the current synthesis.
  Nothing in this spec touches the scratchpad cap (§16.4's warning stands).
- **Append-only.** Journal entries are never edited or deleted. Revision
  happens by writing a new entry that supersedes an old view — the record
  of changing one's mind is the valuable part.
- **Delta discipline as the mechanical progress sense.** Every entry
  declares what it added (`delta_kind`). Three consecutive `no_delta`
  entries trigger a pivot-or-converge warning in the tool return. This is
  deliberately mechanical: every place the design trusted pure
  self-regulation, the live runs voted for adding a bound (§46 mark_goal_done,
  §49 step thrash).
- **Frame-plurality is structural, not hoped-for.** The diverge phase must
  produce competing framings; the adversarial phase argues against the
  leader. Models deepen frames rather than challenge them (§20's
  reframing-disposition observation) — so the process, not the model's
  disposition, carries the reframing burden.
- **Conservative start.** Max 2 active deliberations. Starting one is an
  explicit act (Jason asks, or a structural question demonstrably exceeds
  one cycle) — not a default posture. The §38.3 over-watching-attractor
  warning applies: rate budget spent on output-free cycles must stay
  deliberate.

## 3. Data model (Part 1)

```
deliberations(
    id TEXT PRIMARY KEY,              -- delib_<hex>
    title TEXT NOT NULL,              -- short handle
    question TEXT NOT NULL,           -- the full question being deliberated
    status TEXT CHECK IN ('active','concluded') DEFAULT 'active',
    phase TEXT CHECK IN ('diverge','research','adversarial','converge')
        DEFAULT 'diverge',
    goal_id TEXT REFERENCES goals(id),  -- nullable; anchors DAG-scoped questions
    report TEXT,                      -- final report, set by conclude
    created_at, updated_at, concluded_at
)

journal_entries(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    deliberation_id TEXT NOT NULL REFERENCES deliberations(id),
    cycle_id TEXT,                    -- provenance (current_cycle_id when set)
    phase TEXT,                       -- phase at write time
    delta_kind TEXT CHECK IN ('new_evidence','new_option','killed_option',
                              'confidence_shift','synthesis','no_delta'),
    delta TEXT,                       -- one-line "what changed since last entry"
    content TEXT NOT NULL,            -- the entry body (cap ~6000 chars/entry;
                                      --   total journal unbounded)
    created_at TIMESTAMP
)

journal_fts — FTS5 over journal_entries(content, delta), external-content,
AI/AD triggers only (append-only table; no update trigger by design).
```

Abandonment is a `concluded` deliberation whose report says it was
abandoned and why — one terminal state, no separate status value.

## 4. Tools (Part 2)

Stable closures over `db` + the brainstormer (for cycle provenance),
installed on the brainstormer's base tools at construction-adjacent time —
available in every cycle, like `search_jason_messages`. All return JSON
strings per the house tool convention.

- `start_deliberation(title, question, goal_id=None)` — creates; errors
  past the active cap (2) with the list of active ones.
- `journal_append(deliberation_id, content, delta_kind, delta)` — the core
  discipline. Errors on unknown id, concluded deliberation, missing/invalid
  `delta_kind`, or per-entry overflow. Returns entry id, total entry count,
  consecutive-no-delta count, and — at ≥3 consecutive no-delta — a warning
  instructing pivot-or-converge.
- `journal_read(deliberation_id, last_n=5)` — recent entries, newest last,
  for cycle-start reorientation. Capped at 20 server-side.
- `journal_search(query, deliberation_id=None)` — FTS5 across the journal
  (optionally scoped), for "did I already consider X?".
- `set_deliberation_phase(deliberation_id, phase)` — records the transition.
  Mechanically unrestricted (prompt guides the diverge→research→adversarial→
  converge shape); transitions are journaled by the caller, not the tool.
- `conclude_deliberation(deliberation_id, report)` — stores the report,
  status → concluded. Returns a hint to send Jason a short summary via
  matrix_send (which routes through the Locutus door — an overnight
  deliberation's report waits for the door to open at 09:00).

## 5. Context surface (Part 2)

An "Active deliberations" manifest section, rendered **only when at least
one active deliberation exists** (no standing advertisement — starting one
must stay a deliberate act). Per deliberation: id, title, phase, entry
count, last-entry age, consecutive-no-delta count, and the last entry's
delta line. Protected (forgettable=False) — it is the pointer back into
the journal, cheap by construction.

## 6. Prompt (Part 2)

A "SUSTAINED DELIBERATION" section in brainstormer.yaml: when to start one
(Jason asks; or a question demonstrably exceeds one cycle — conservative),
the journal discipline (end every deliberation-touching cycle with a
journal_append; honest delta_kind — no_delta is a respectable answer), the
phase shape and what each phase owes (diverge: ≥2 genuinely different
framings before research; adversarial: argue against the current leader
before converge), reorientation (journal_read before continuing), the
no-delta rule, and the conclude+summary path. Continuing an active
deliberation is named as a valid use of an idle/assessment cycle — that is
what makes multi-cycle continuation happen without new scheduler machinery.

## 7. Dispatch lane (Part 3 — SHIPPED same session) + deferred parts

**Dispatch lane (shipped).** Originally deferred-on-signal, promoted
same-session after tracing the main loop's ladder: the two idle paths
(no-project/no-messages, and healthy-quiet-project) fire **zero**
brainstormer cycles — structural attempt, then sleep — so a deliberation
would only advance parasitically inside cycles that fire for other
reasons, and "think about it overnight" would park exactly like the §49
idle-stall. The observable would have tripped on day one of the headline
use case; waiting for it was the wrong side of the §38.5 ladder.

Shape: `_attempt_deliberation_cycle` sits BELOW structural dispatch
(structural debt outranks thinking) and ABOVE sleep, in three idle
points: no-project idle, healthy-project idle slot, and the
`awaiting_human` park (thinking does not need Jason's reply — this
partially addresses §49 open item 4). Selection:
`_select_deliberation_to_advance` picks the active deliberation with the
oldest last-entry (or creation, if never journaled), and only when that
age exceeds `LEVIATHAN_DELIBERATION_PACE_S` (default 900s) — the §38.3
over-watching guard: an idle day is a steady chain of thinking cycles
(~2-4/hr given cycle length), not a 5s-poll hot loop. A dispatched cycle
gets a "Cycle focus" banner prepended to user content naming the
deliberation, and stamps `cycle_type='deliberation'` in `cycle_summary`
(the observability item below, delivered early). Everything else about
the cycle is ordinary; `idle_ack` is the expected terminal.

**Still deferred (post-launch, on observed signal):**
- **Morning review / fresh-eyes cycle** — a cycle whose *only* context is
  the journal + DAG (no message history), tasked with finding tensions in
  its own prior thinking. The sleep-consolidation analog; the one
  re-evaluation move AIs can do that humans can't.
- **Report visuals** — before/after goal-DAG diff rendered from
  dump_baseline-style snapshots (Mermaid/graphviz), sent as a Matrix file
  alongside the report summary.
- **Consolidator integration** — distill concluded deliberations' journals
  into memory_entries (same shape as `_distill_scratchpads`), so concluded
  thinking flows into recall(). Deliberately deferred: §49 showed the
  consolidator writing false facts, and distilling long journals before
  seeing what real ones contain risks polluting memory with bad
  compressions. Nothing is lost meanwhile — the journal and report are
  permanent and reachable via journal_search / database_query; the
  summary sent to Jason enters message history and the normal
  consolidation path. This is the main memory-integration seam when it
  lands.
- **cycle_summary deliberation_id column** — the cycle_type stamp shipped
  with the dispatch lane; a dedicated id column lands if per-deliberation
  cycle attribution is ever needed beyond the focus banner in logs.

## 8. Progress log

- 2026-07-03 — Spec drafted. Part 1 (schema + accessors + tests) and
  Part 2 (tools + dispatch + context section + prompt) implemented in the
  same session, on branch `claude/leviathan-fable5-review-qnbbad`.
- 2026-07-03 (same session, later) — Part 3 dispatch lane shipped after
  tracing the idle ladder (see §7): selection + pacing helper, three
  idle-point hooks, focus banner, cycle_type='deliberation' stamp.
  test_deliberation.py 54/54.
