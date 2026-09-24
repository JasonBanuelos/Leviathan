# Vitals Spec — noticing numb limbs before Jason reads the logs

*Drafted 2026-07-03 (Fable 5 session). Companion to briefing §53's
"silent-degradation detection is the month-scale risk" verdict. Read-only
observability: v1 changes no behavior anywhere.*

**Scale posture** (ENGINEERING_PRACTICE §11, 2026-09-24): invariant. A dead
path returns empty lists and fallbacks that any model routes around without
noticing; counters catch what capability does not.

## 1. The gap this closes

The flagship incident: jobs 537173/539740 ran goal-lineage retrieval at
**100% global_fallback, 0% lineage** for entire runs — a shipped feature
silently matching nothing, producing zero errors — and it was caught only
because a human read the log carefully (§46). Same class: scouts at 0
spawns for a full run (§46), the context-tool name mismatch burning 58
failed calls before anyone noticed (§49), promote-and-confirm deployed and
never exercised (§49), and — new in §53 — a deliberation lane that could
stall without a single warning line.

The pattern: **features here fail silent, not loud.** A dead code path in
this architecture doesn't crash; it returns fallbacks, empty lists, and
error-JSON observations the model routes around. Detection today is "Jason
greps." Self-modification volume is designed to grow (§32.5's everyday
end); the detection does not scale with it. A system that is supposed to
run for months and modify itself needs to notice its own numb limbs — this
is the actual prerequisite for the long-horizon autonomy the project aims
at, ahead of any new cognitive capability.

## 2. Design principles

1. **Counters, not judgments.** A vital is a number computed from data
   that already exists (or a one-line counter added where it doesn't).
   No LLM calls in the measurement path. Interpretation happens
   downstream, by the brainstormer or Jason, reading trends.
2. **Trends first, thresholds later.** §38.5's measure-the-distribution
   discipline: we have zero baselines until launch data exists, so v1
   renders trends and alerts on nothing. Assertions (Part 4) land only
   after live weeks establish what normal looks like.
3. **Reuse existing plumbing.** Aggregation rides the consolidator's
   existing cadence; tripped assertions (v2) emit drift-flag-shaped
   signals into the §1g structural-cycle machinery. No new alerting
   subsystem, no dashboard, no daemon.
4. **Every feature ships with its vital.** The discipline that makes this
   scale: a feature's author (human session or, eventually, the system's
   own everyday-end self-mods) declares at ship time what "this feature is
   alive" looks like as a counter. The §46 retrieval regression was
   invisible precisely because lineage-share was a log line and not a
   number anyone owned.
5. **Read-only.** v1 writes one table and two render surfaces. It gates
   nothing, throttles nothing, restarts nothing.

## 3. Data model

```
vitals(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pass_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    window_hours REAL NOT NULL,          -- lookback this row aggregated
    metric TEXT NOT NULL,                -- e.g. 'retrieval.lineage_share'
    value REAL,                          -- NULL = no observations in window
    n INTEGER,                           -- observation count behind value
    detail TEXT                          -- optional JSON (per-tool breakdown etc.)
)
CREATE INDEX idx_vitals_metric_time ON vitals(metric, pass_at);
```

Narrow rows (one metric per row) so adding a metric is an INSERT pattern,
not a migration. `value=NULL, n=0` is itself signal — "this subsystem had
zero observations" is exactly the numb-limb case.

Counters that don't yet exist anywhere queryable are accumulated in a
process-global counters dict (same shape as rate_limiter's process-global
state) and flushed by the vitals pass; restart loses at most one window,
which is acceptable for trend data.

## 4. The v1 metric set

Chosen for coverage of every silent failure observed so far, with sources.
"Exists" means derivable from current tables/state; "counter" means it
needs a one-to-three-line increment at the named site.

| Metric | Source | Status |
|---|---|---|
| `retrieval.lineage_share` | context.py `_auto_retrieve` path choice | counter (today only a `[RetrievalPath]` log line — the flagship gap) |
| `retrieval.empty_share` | same site | counter |
| `scouts.spawn_rate` | cycle_summary.spawn_scouts_count / cycles | exists |
| `cycles.step_cap_hit_share` | cycle_summary.steps_used vs cap | exists |
| `cycles.none_return_share` | cycle_summary.error non-null | exists |
| `cycles.by_type` | cycle_summary.cycle_type counts (incl. 'deliberation' — lane aliveness) | exists |
| `scratchpad.write_rate` | cycle_summary.scratchpad_delta_chars != 0 share | exists |
| `tools.error_share` | agents.py dispatcher: increment (tool, ok/error-JSON) per call | counter (would have caught §49's 58 failed context-tool calls same-day) |
| `context_tools.failure_share` | subset of above (forget/summarize/pin) | counter |
| `deliberation.entries_per_day` + `no_delta_share` | journal_entries | exists |
| `consolidation.validation_error_count` | consolidation pass | counter (11× pydantic errors in §49 were log-only) |
| `drift.re_emitted_climb` | drift_flag_flux.re_emitted trend | exists |
| `promotion.open_changes_age_max` | PromotionLedger.list_open | exists |
| `messages.sent / held / silent_days` | messages + outbound_drafts | exists |
| `ratelimit.throttle_share` | rate_limiter.snapshot deltas | exists (in-memory) |
| `backup.latest_snapshot_age` + `offsite_age` | backup dir mtimes | exists (closes §32.7's deferred "backup-coverage assertion") |

Deliberately NOT in v1: anything requiring log parsing (fragile), anything
per-goal (explosion; aggregate first), model-quality judgments (not a
counter).

## 5. Part 1 — counter capture (code; restart)

The four "counter" rows above, at their named sites: retrieval-path and
empty-result tallies in context.py; a per-tool (name, outcome) tally in the
agents.py dispatcher keyed on whether the returned JSON parses with an
`error` key; consolidation validation-error increments. All feed the
process-global counters dict. Each is a few lines at a site this branch
already touches routinely; no behavior change.

## 6. Part 2 — the vitals pass (code)

A function invoked from the consolidator's existing per-iteration entry
point (same rider pattern as `_distill_scratchpads`): compute the "exists"
metrics via SQL over a rolling window (default 24h), flush and reset the
counters dict, INSERT one row per metric. Cost: a handful of aggregate
queries once per consolidation pass. `window_hours` recorded per row so
the cadence can change without breaking trend reads.

## 7. Part 3 — render surfaces (code + prompt)

Two consumers, both compact:

1. **Vitals context section** — a short table in the brainstormer's
   context (forgettable=True; it is ambient awareness, not protected
   state): each metric's current-window value next to its trailing-7-day
   mean, with a marker on large relative moves. The prompt addendum
   teaches the reading: *a metric at zero that used to be nonzero is a
   numb limb — investigate before building anything new.* This makes the
   system the first reader of its own vitals.
2. **Weekly digest to Jason** — one short paragraph through the send door
   (routine urgency, so it lands in the morning batch): the handful of
   metrics that moved, plus any zeros. Piggybacks the §1g weekly cadence
   backstop rather than adding a scheduler. Silence about vitals should
   mean "nothing moved," never "nobody looked."

## 8. Part 4 — aliveness assertions (v2; post-baseline only)

After 2-4 weeks of live baselines:

```
vital_assertions(
    metric TEXT PRIMARY KEY,
    predicate TEXT NOT NULL,   -- e.g. '> 0', '< 0.5'
    window_hours REAL NOT NULL,
    guard TEXT,                -- precondition, e.g. 'active goal work in window'
    owner_feature TEXT NOT NULL,
    added_by TEXT              -- session/self-mod provenance
)
```

Seed set (from the incidents that motivated this spec):
`retrieval.lineage_share > 0` over 72h with active goal work;
`scouts.spawn_rate > 0` over 72h with active goal work;
`tools.error_share < 0.5` per tool over 24h;
`deliberation.entries_per_day > 0` over 48h while a deliberation is
active; `backup.offsite_age < 26h`.

A tripped assertion emits a **drift-flag-shaped signal** routed exactly
like aspirational-orphan/stalled-subtree flags: the next structural/
assessment cycle gets it as "look here," investigates, and either fixes,
files, or messages Jason. No pager, no auto-rollback — visibility-over-
approval (§1g item 11) applies to self-observation too.

The ship-with-a-vital discipline binds here: new features (and eventually
self-mods via `request_promotion`, which can name the vital its change
should move or must not break) add their row at ship time. The assertion
table becomes the system's own statement of what "I am working" means —
maintained by the same structural cycles that maintain the DAG.

## 9. What this is not

Not an alerting stack (no thresholds in v1, no notifications outside the
weekly digest and drift flags). Not a dashboard (trend reads are SQL; a
plot is a §16.2-style later nicety). Not a metrics platform (narrow table,
~16 metrics, one writer). Not a substitute for the §37/§38 observables —
those are design-decision instruments; vitals are ongoing health. The two
share substrate (cycle_summary) but answer different questions.

## 10. Progress log

- 2026-07-03 — Spec drafted (Fable 5 session). No implementation. Parts
  1-3 are one Opus session together, post-launch (counters + pass +
  renders); Part 4 explicitly gated on 2-4 weeks of live baselines.
