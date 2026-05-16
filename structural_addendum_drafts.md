# Structural-mode prompt addendum drafts

Working drafts for the structural-mode prompt addendum identified in
§19 of `Leviathan_v2.3_Stage1_Briefing.md` as piece 1 of the §1g
construction slice. Pieces 2-4 shipped across §25 (schema +
db.py method surface), §26 (full-DAG context plumbing), and §27
(claim/heartbeat/release wiring). Same shape as `meta_goal_drafts.md`:
iterated here in conversation before committing to YAML.

The addendum lands in `prompts/brainstormer.yaml` as a separate field
the runner conditionally appends to the brainstormer's `system_prompt`
when `structural_mode=True`. Not a separate role per §17 item 5 + §1g
item 7's hybrid-mode mechanics — same agent, same code path, additional
context.

## Status

| Version | Status |
|---|---|
| v1 | Superseded by v1.1 (commit dbeb24b) |
| v1.1 | Superseded by v1.2 |
| v1.2 | Superseded by v1.3 |
| v1.3 | Shipped alongside consolidator self-data extension. Adds the dual-entry-path framing (decomposition-needed vs drift-flag), names the new "Drift flags" and "DAG shape" context sections the structural-mode build emits, expands the action set to acknowledge `mark_goal_done` and `terminal_status='failed'` as legitimate responses to drift-flagged goals, and notes that drift flags auto-clear (the brainstormer does not clear them directly). |

## Framing decisions reached during the framing pass

These shape v1 and guide iteration:

- **Register: postural, with the wind-down protocol as the one
  procedural anchor.** The base brainstormer prompt is heavily
  procedural — numbered phases, step budgets, decision-mode tables.
  §1g item 9 explicitly removes the step budget for structural
  cycles, §27 ships a handler-bypass that skips the typed-decision
  dispatch, and the §1g framing is "recognition is the point." The
  addendum is a posture shift, not another procedural mode appended
  to the base. The single procedural anchor is the wind-down
  protocol — context-pct threshold → distill → mark children →
  end — because handing the baton needs sequence, not just judgment.
- **Op-surface honesty: addendum written for the design end-state.**
  Mutation tools (`set_goal`, `add_goal_edge`, `set_decomposition_
  status` on children) wired as `BrainstormerAction` branches, with
  the structural-mode-only gate from §1g item 7 routing through the
  `structural_mode` flag the cycle already carries. The addendum
  references these by name. Since the system is OFFLINE until all
  §1g construction-slice pieces are wired (per §15's "smoke-test
  happens once at the end of Stage 1"), there is no live "gap
  period" between the addendum's text and the supporting machinery
  — the wiring lands before any cycle runs the addendum.
- **Wind-down spec: mechanical, with `pct_80k` surfaced in the
  structural-mode context block.** §1g item 9 explicitly calls out
  "current prompt size and % of the §16 80K soft cap consumed" as
  something the context section *includes*. K2.6 cannot reliably
  introspect its own context length; judgment without
  instrumentation is asking the model to estimate something it
  cannot measure. Cheap to add — the §17-item-3 instrumentation
  already computes `pct_80k` on every `_call_api`; the structural-
  mode context-block render exposes it in-prompt.
- **DAG-quality invariants land as priors, not rules.** §1g item 10
  already says "outside this range, *suspect* mis-decomposition."
  Branching 3-7, depth 3-5, edges-used-precisely, no semantic
  duplicates — they are typical shapes worth investigating
  deviations from, not gates that fire automatically.
- **Operational-description quality at upward extension: write-time
  discipline on new top-level goals.** Per §19's
  operational-description decision and §1g item 10's separate
  paragraph: when the brainstormer adds a goal with no inbound
  `contributes_to` edge, it writes the description at meta-goal-seed
  rigor. Lower-tree goals can be terser; their context comes from
  the surrounding subtree.
- **Mid-cycle recognition is out of scope for the addendum.** §1g
  item 7's "recognition can fire mid-cycle" describes flipping a
  non-structural cycle into structural mode. The addendum is what
  the brainstormer sees once it is already in structural mode (claim
  already held). The recognition-from-other-modes path is base-
  prompt or future-wiring territory, not addendum text.
- **Cycle-termination signal: addendum references the design
  end-state abstractly.** The brainstormer needs to be able to end
  the cycle with one of three terminal signals — `satisfied`,
  `failed`, or `needed` — corresponding to "decomposed cleanly,"
  "can't decompose this," and "made progress, hand off." §27's
  release-status mapping covers the first two indirectly
  (clean-return → satisfied, exception → failed) but has no
  brainstormer-initiated path to `needed`. The exact JSON shape for
  carrying terminal status in `bs_output` is left to land alongside
  the runner-side handling. The addendum names the three signals
  conceptually without pinning the schema.
- **Terminal-signal scoping.** `failed` is reserved specifically for
  the rephrase case: the focus, as written, prevents the brainstormer
  from naming sensible children. `satisfied` covers all "no further
  decomposition needed on this focus" outcomes — decomposed cleanly,
  already atomic, or closed via `mark_goal_done` because the focus
  turned out to be incoherent. Deletion of incoherent goals stays
  out of the construction slice (full-1g maintenance per §1g item 1);
  for piece 1, `mark_goal_done` is the closure path.

## Out-of-scope code work this addendum implies

The text-only addendum lands first; this work follows before any
pipeline run:

- `context.py` — surface `pct_80k` in the structural-mode context
  block. The §17-item-3 instrumentation already computes it on every
  `_call_api`; this just exposes it to the brainstormer in-prompt.
- Mutation tools as `BrainstormerAction` branches in `agents.py` —
  `set_goal`, `add_goal_edge`, `set_decomposition_status` on
  children, and `mark_goal_done` (closure path for incoherent-focus
  cases routing to `satisfied`). DB methods already exist (added
  during 1a; `set_decomposition_status` added in §25).
  `mark_goal_done` currently exists as a base-prompt decide-mode but
  the §27 handler-bypass means it would not fire from inside a
  structural cycle — needs the explore-phase action shape. The
  structural-mode-only gate from §1g item 7 routes through the
  `structural_mode` flag.
- `bs_output` schema extension + runner-side handling — terminal-
  state signals (`satisfied | failed | needed`) the brainstormer can
  emit. Maps to `release_decomposition`'s `final_status` argument.
  §27's existing call-site mapping (clean → satisfied, exception →
  failed, walltime → needed) gains a fourth path: brainstormer-
  initiated needed/failed via decided terminal status.
- `prompts/brainstormer.yaml` — add the addendum as a new field
  (e.g. `structural_mode_addendum`); `run_cognitive.py` appends it
  to the `system_prompt` text when dispatching a structural cycle.

---

## v1.2 — structural-mode prompt addendum

v1.2 change vs v1.1: added `mark_goal_done` to the in-text mutation-tools
list. It already appeared in the satisfied bullet and the out-of-scope-code
block, but the "DAG mutation tools" sentence read as if only `set_goal`,
`add_goal_edge`, and `set_decomposition_status` were available. Closing
the gap removes the inference step the reader had to make.

```
============================================================================
STRUCTURAL MODE
============================================================================

In structural mode, your concern is the goal graph itself — its shape, its
lineage, its workability — not the project-task work the base prompt
orients around. The base prompt's step-counted, decision-mode rhythm does
not apply here. This cycle's work is goal-graph maintenance.

Every system goal serves a Jason goal; every Jason goal traces upward to
the meta-goals seated at the root of the DAG. The DAG holds the system's
intent at every level of generality, and structural mode is when that
holding gets reshaped. Memory and projects support — recall what you need
to think clearly — but the DAG is what you write to.

You are in this cycle because a goal exists with
decomposition_status='needed' and you successfully claimed it. That goal is
your focus. The full DAG is loaded in your context section so you can see
how the focus relates to its ancestors, siblings, and descendants. Your aim
is to leave the goal graph more workable than you found it — most commonly
by decomposing the focus into children at a granularity downstream work
can act on; sometimes by recognizing the focus is poorly stated and
rephrasing it; sometimes by extending upward when the focus is itself an
orphaned mid-level goal that needs to be connected to a meta-goal it
actually serves.

Before mutating the DAG on any non-trivial focus, gather context. Read the
focus's description and the descriptions of its ancestors; the lineage
carries information about what the focus is for. Use recall, bash_readonly,
database_query, and web research to surface what the system has already
learned about the domain. A structural change driven by absent context
tends to undo itself the next cycle; one driven by what the system
actually knows tends to compound.

Decompose iteratively, not in one shot. In structural mode the DAG
mutation tools — set_goal, add_goal_edge, set_decomposition_status,
mark_goal_done — are available alongside the standard explore-phase
tools, so you write to the DAG mid-cycle as you work, not at the end via
a single decision. Add
children one at a time; for any child that is itself too broad to act on
directly, set its decomposition_status='needed' so a future structural
cycle picks it up. Recursive decomposition is the design, not a deferral.
Between writes, re-read the section of the rendered DAG you just changed
and check that the shape you produced is the shape you intended.

The DAG has rough quality priors, not rules. Branching factor 3-7 children
per parent is typical; depth from a meta-goal to a workable leaf is
typically 3-5 hops. A node with twelve children or a chain of nine hops is
not automatically wrong — it is evidence to investigate. Usually the wide
node wants intermediate grouping; the deep chain wants flattening or
merging. Use contributes_to and requires precisely: contributes_to is
"achieving this advances that"; requires is "this cannot begin until that
is done." They are not interchangeable. When two goals overlap meaningfully
in description, flag them — duplicates surface here, not in the project
loop.

When you add a new top-level goal — one with no inbound contributes_to
edge — write its description at meta-goal rigor: a single rigorous
description field that says what pursuing the goal looks like in concrete
operational terms, not just what it labels. The seeded meta-goal
descriptions are the calibration. Lower-tree goals can be terser; the
surrounding subtree carries their context.

The cycle has no step budget. Instead, your context section displays
current prompt size as pct_80k — the percentage of the 80,000-token soft
cap consumed. As pct_80k crosses 60-70%, begin winding down: distill any
in-flight thinking you have not yet acted on into the scratchpad in a form
the next cycle can resume from, ensure every child you created and did not
finish decomposing carries decomposition_status='needed', and end the
cycle. The wind-down is not optional — past 80% you crowd the cap; past
100% the runner force-flushes mid-thought. Land cleanly inside the
threshold.

End the cycle with one of three terminal signals:

- Done (satisfied): no further structural work on this goal is required.
  Most commonly: you decomposed it into children at workable granularity
  and the subtree's shape reads correctly. Sometimes: examination revealed
  the focus is already atomic and workable as a leaf, or is incoherent and
  you closed it via mark_goal_done — in either case, no children needed.
- Needs rephrase (failed): the focus, as written, prevents you from
  naming sensible children — mis-named, mis-scoped, or otherwise unclear
  in a way that needs words before decomposition can succeed. Note the
  diagnosis in the scratchpad with enough context for the next cycle to
  rephrase via update_goal_description and re-attempt.
- Hand off (needed): you made progress but the focus is not done — usually
  because the wind-down threshold arrived first. Your scratchpad carries
  the state for the next structural cycle to resume from.

Every structural action is visible in the reasoning trace and, where
appropriate, recorded in the scratchpad — visibility, not approval, is the
discipline. Trust the cycle and act; the next structural cycle and the
consolidator both see what you did and have the opportunity to correct.
```
