# Memory Freshness — Giving Leviathan a Sense of How Old What It Knows Is

*Forward spec. Prepared with Jason, 2026-05-31, in the "what else, like time, is
obvious in hindsight?" brainstorm. Sibling to `MESSAGE_TIMING_SPEC.md` — this
finishes the timing work one layer over, on the memory surface. Develop on
branch `claude/leviathan-essentials-brainstorm-09ab9`. Ship the numbered parts
in §5 order across separate sessions — each part is independently landable.*

**Scale posture** (ENGINEERING_PRACTICE §11, 2026-09-24): invariant. How old
a memory is is information the model cannot author, and a stronger model
trusting a stale fact is still wrong.

## 1. Why this exists

`MESSAGE_TIMING_SPEC` Part 2 restored timestamps on *messages*. It left the
*memory* surface in the exact pre-Part-2 state: the brainstormer sees what it
knows, but not how old that knowledge is. Three facts from the code:

1. **The main retrieval surface shows no relative age.** Both "Retrieved
   memories" (auto-retrieved every cycle, `context.py:385-388`) and "Pinned
   memories" (`context.py:348`) render through `_format_memory_entries`
   (`context.py:1151`), which emits `(from: <source_timestamp>)` — a raw
   absolute stamp, only when present, with no `humanize_age`. This is the
   highest-traffic memory surface and it carries no felt age.

2. **The temporal anchor is often missing entirely.** `source_timestamp` is
   nullable (`db.py:301`) and only set by the consolidator's main distillation
   path (`consolidation.py:592`); the scratchpad-distillation path
   (`consolidation.py:214`) omits it. So a meaningful fraction of memories render
   with *no* time anchor at all.

3. **But `created_at` is always present** (`db.py:308`,
   `DEFAULT CURRENT_TIMESTAMP`), and `humanize_age` is already imported into
   `context.py:21` and used by the message/work-timing renderers. So the fix
   reuses Part 2's machinery on a guaranteed-present fallback — near-zero new
   code.

The cost of the gap: the brainstormer cites a four-month-old architecture
distillation with the same confidence as a fact it learned yesterday.
`mem_10a83518` (the `container_runtime.py` distillation — the briefing's
canonical retrieval story) is *worthless if the code changed since*, and nothing
in the render tells the agent it is old.

## 2. Scope

**In scope.** Relative + absolute age on every memory render (Part A), and a
soft, category-aware "verify before trusting a stale technical memory" prompt
posture (Part B).

**Out of scope (deliberately).**
- **A hard verify gate.** No mechanical "any memory past N days must be
  re-checked before use." Decided soft (§3) — a hard gate costs steps and risks
  over-distrust. Revisit only if live runs show stale-citing is a real problem
  the soft nudge doesn't catch.
- **Confidence/weight-based trust scoring.** `touch_memory` / `weight` already
  track access (`db.py`), so a frequently-reaffirmed old memory is more
  trustworthy than an untouched one. Surfacing a "last confirmed" age is a real
  v2 refinement but is out of this spec — it is a different signal from raw age.
- **Reworking what the consolidator stores.** We only change rendering and prompt
  posture, not the memory schema or distillation.

## 3. Settled design decisions

- **Prefer `source_timestamp`, fall back to `created_at`.** The event time is the
  better anchor when present; the recording time is the always-available
  fallback so no memory renders without age. (When the two diverge a lot — an old
  event recorded recently — that is itself signal, but v1 just picks
  source_timestamp-then-created_at and humanizes it.)
- **Absolute + relative, same as messages.** `(pattern · 3d ago)`,
  `(fact · 4mo ago)`. Relative drives the intuition; the category prefix already
  present stays.
- **Do not blanket-distrust old memories — decay is category-dependent.** A
  code/architecture `fact` or `episode` rots fast; a `preference` or durable
  `pattern` is largely evergreen. Naive "old = ignore" would throw away the
  system's accumulated knowledge, which is the opposite of the goal.
- **Soft, not gated.** The staleness posture is prompt guidance the agent weighs,
  not a mechanical block. The agent has `run_bash_readonly`/scouts to verify a
  stale technical claim against current code when it judges that worthwhile.
- **All age rendering is best-effort.** A missing/unparseable timestamp renders
  the memory without a stamp (today's behavior), never crashes — same contract as
  the message renderer.

## 4. Architecture

### Part A — Age on the render (`context.py`)

`_format_memory_entries` (`context.py:1151`) is the single choke point — both the
auto-retrieve and pinned sections, and `recall`'s appended results, flow through
it. Change it to:
1. Resolve an anchor: `source_timestamp or created_at` (the latter always
   present). Both rows already carry `created_at`; confirm `recall`/auto-retrieve
   select it (they `SELECT *`, so it is there).
2. Humanize via `timeutil.humanize_age(age(anchor, now), when_local=...)` →
   append `· 3d ago` / `· 4mo ago` to the existing `(category)` prefix.
3. Keep best-effort guards: any failure → no stamp, no crash.

This is the whole plumbing change. One static method, every memory surface fixed
at once.

### Part B — Category-aware staleness posture (`prompts/brainstormer.yaml`)

A short block (near the existing memory/recall guidance) that turns age into
behavior:
- **Technical memories** (`fact`/`episode` about code, architecture, file
  layout, commands) that are old should be **verified against current state
  before you rely on them** — the code may have changed since the memory was
  distilled. Use `run_bash_readonly` or a scout to confirm, rather than citing a
  months-old architecture claim as current truth.
- **Stable memories** (`preference`, durable `pattern`/principle) do not decay
  the same way — age is not a reason to distrust "Jason wants X" or a standing
  best practice.
- This is judgment, not a rule: weigh the age against how load-bearing the
  memory is to the decision at hand. An old technical memory you are about to act
  on heavily is worth a 1-step re-check; one you are merely noting is not.

## 5. Shipping order (one part per session)

1. **Part A — age on the render.** Modify `_format_memory_entries` to anchor on
   `source_timestamp or created_at` and append humanized relative age. No prompt
   change. Immediate, visible, low-risk. **Smoke test:** auto-retrieved and
   pinned memories render `(category · Nd ago)`; a memory with NULL
   `source_timestamp` still shows an age (from `created_at`); a memory with no
   parseable timestamp renders cleanly without a stamp.
2. **Part B — staleness posture.** Add the category-aware block to
   `brainstormer.yaml`. Pure prompt; expect light iteration against live runs.
   **Smoke test:** YAML loads, the block appears in the assembled system prompt,
   prompt-loader reload tests pass. Behavioral calibration deferred to live runs.

## 6. Key file/line references

- `context.py:1151` — `_format_memory_entries`; the single render choke point.
- `context.py:385-388` — "Retrieved memories" (auto-retrieve) section.
- `context.py:348` — "Pinned memories" section.
- `context.py:21` — `humanize_age`/`age`/`to_local` already imported.
- `db.py:295-308` — `memory_entries` table; `source_timestamp` (nullable, :301),
  `created_at` (always present, :308).
- `consolidation.py:592` — main path sets `source_timestamp`.
- `consolidation.py:214` — scratchpad-distillation path omits it (the NULL case).
- `prompts/brainstormer.yaml` — memory/recall guidance; Part B lands near here.
- `mem_10a83518` — the canonical stale-technical-memory risk (container_runtime
  distillation that should have surfaced during SWE-Bench).

## 7. Progress log

*(empty — parts shipped here as they land, in the MESSAGE_TIMING_SPEC §7 style:
what landed, files touched, design notes / accepted tradeoffs, verification.)*
