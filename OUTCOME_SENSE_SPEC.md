# Outcome Sense Spec — "did it help?" as a first-class signal

*Drafted 2026-07-03 (Fable 5 session). Companion to briefing §52 item 4 and
§53. Sibling of the senses family: time (MESSAGE_TIMING), cost (COST_SENSE),
freshness (MEMORY_FRESHNESS), failure (FAILURE_MEMORY). This is the sense
none of them cover: whether delivered work actually helped Jason.*

**Scale posture** (ENGINEERING_PRACTICE §11, 2026-09-24): invariant. Jason's
reactions are the one ground truth for r that no model can author.

## 1. The gap this closes

The governance design (SELF_MOD_GOVERNANCE_SPEC) is explicit: the terminal
criterion is goal-DAG progress toward argmax Jason's r, and the gradient is
"the local direction from Jason's live feedback." But nothing captures that
feedback structurally. Jason's reactions to delivered work — the only ground
truth for r the system will ever observe directly — arrive as ordinary
Matrix messages and evaporate into message history within days, surviving
only if the consolidator happens to distill them. The system can tell you
what it delivered and when; it cannot tell you whether the last five
deliveries under a goal landed well, badly, or into silence.

Consequences of the gap, concretely:

- A brainstormer deciding what to do next under goal X has no view of how
  goal X's past deliveries were received. The r-gradient the governance
  spec assumes is invisible at decision time.
- Report/message *shape* never improves systematically. If Jason corrects
  the same format three times, each correction is just another message.
- Locutus Phase 2+ ("flag when confident") has a hard dependency on
  calibration data — predicted-useful vs. actually-useful — that nothing
  collects.

In the §51 taxonomy this is a **plumbing + practice hybrid**: the reactions
exist as data (plumbing: they are stripped of their connection to the work
that prompted them) and the evaluation evaporates unless deliberately
concentrated (practice).

## 2. Design principles

1. **Reactions are evidence about r, not reward to maximize.** The
   meta-goal drafts' inverse-problem stance carries over verbatim: r is a
   real, partially-observed function modeled from accumulating evidence.
   Direct evidence (expressed satisfaction, explicit correction) outweighs
   indirect evidence (inferred approval, continued engagement). Outcome
   data renders into context as *evidence*, and prompt framing says so —
   never as a score with an implied ascent direction.
2. **Attribution is conservative or absent.** When attribution is
   ambiguous (multiple deliveries pending, a vague "nice"), the event
   records `unclear` with low confidence rather than forcing a link. A
   wrong attribution is worse than a missing one — it is a false fact in
   the r-model.
3. **Every non-silent claim is checkable.** An outcome event claiming a
   reaction MUST carry the reaction's message ids. This is the §49
   false-fact defense applied forward: the consolidator has already been
   caught writing unverified claims; outcome extraction is another
   consolidator-shaped LLM judgment, so its claims ship with provenance
   links that any later cycle (or Jason) can verify against the messages
   table.
4. **Silence is low-information, not negative.** Quiet hours, the send
   door batching, travel, and family weeks make non-response mostly noise.
   A `silent` outcome is recorded (so "no reaction" is distinguishable
   from "not yet evaluated") but carries near-zero evidential weight, and
   is only recorded once the reaction window has genuinely been open (see
   §5).
5. **The honesty guards from governance apply structurally.** No
   synthetic or paraphrased-into-existence reactions; the valence
   vocabulary is fixed (not self-redefinable); outcome extraction never
   feeds a headline metric the system reports about itself without the
   underlying message ids being present.

## 3. Data model

```
-- Additive columns on messages (system-sender rows only; nullable,
-- additive migration per §32.3):
messages.goal_id     TEXT REFERENCES goals(id)   -- goal whose work produced this outbound
messages.cycle_id    TEXT                        -- cycle that authored it

outcome_events(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    delivery_message_id INTEGER NOT NULL REFERENCES messages(id),
    goal_id TEXT REFERENCES goals(id),        -- denormalized from delivery
    reaction_message_ids TEXT,                -- JSON list; REQUIRED unless valence='silent'
    valence TEXT CHECK(valence IN
        ('positive','negative','mixed','unclear','silent')) NOT NULL,
    lesson TEXT,                              -- one line, optional; only when supported
    confidence REAL,                          -- 0-1, extractor's own estimate
    window_closed_at TIMESTAMP,               -- when evaluation became final
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(delivery_message_id)
)
```

One event per delivery. Late reactions after an event exists are handled by
the normal memory path (the consolidator can still distill "Jason later
said the X report was useful" as an ordinary memory) — the event table
stays append-once so downstream consumers can trust it is stable.

Not every outbound message is a "delivery." Heartbeat acks, confirm-backs,
and lifecycle alerts are not evaluated. v1 rule: a delivery is an outbound
message with a non-null goal_id whose length exceeds a floor (~200 chars)
OR that the sender explicitly marked (deliberation reports, project-complete
summaries). Refine from live data.

## 4. Part 1 — delivery provenance (code; restart)

Stamp outbound messages with the goal/cycle that produced them, at the send
chokepoints (the same funnel Locutus Phase 1 used — all Jason-facing sends
pass through `safe_matrix_send` / `locutus.deliver`):

- `_matrix_send_tool` and the handler send paths pass
  `goal_id=<active root's goal_id>` and `cycle_id=<current_cycle_id>`
  through to `db.save_message` for the system-side row.
- Held drafts: `outbound_drafts.refs` (already exists, unused) carries the
  provenance while the draft waits; `commit_pending` stamps it onto the
  message row at actual send. A draft revised across goals keeps the refs
  of its most recent revision (the living-draft model means there is only
  ever one pending thing).
- Deliberation reports: `conclude_deliberation`'s follow-up matrix_send is
  an ordinary send — it inherits provenance like any other. (A
  deliberation's goal_id, when set, is the natural stamp.)

Independently landable and useful on its own: even before Parts 2-3, the
stamp makes "what was this message about" a join instead of an inference,
for forensics and for the §53 deliberation summaries.

## 5. Part 2 — reaction capture at consolidation (code + prompt)

The consolidator already reads message history every pass; it gains an
outcome-extraction step:

- **Candidate set:** deliveries (per §3's rule) older than the reaction
  window with no outcome_event yet. Window: 48h of *door-open, Jason-aware*
  time — the clock only runs while the send door is open (quiet hours and
  `unavailable` stretches don't count against it). This is what makes
  `silent` meaningful rather than an artifact of him being asleep.
- **Extraction:** for each candidate, the consolidator LLM reads the
  delivery plus Jason's subsequent messages inside the window and judges:
  did any of these react to this delivery? Output: valence, reaction ids,
  optional one-line lesson, confidence. The prompt carries the §2
  principles verbatim — conservative attribution, unclear-over-forced,
  reaction ids mandatory for non-silent claims.
- **Mechanical validation before insert** (not trust): non-silent events
  missing reaction_message_ids are rejected; claimed ids must exist in
  messages with sender='jason' and created_at inside the window. A
  rejected extraction logs and retries next pass — same idempotent shape
  as `_distill_scratchpads`.
- **Multi-delivery ambiguity:** a reaction message may be attributed to at
  most one delivery. If the extractor cannot pick, all contenders get
  `unclear`. Never split or duplicate credit.

## 6. Part 3 — render-back into goal context (code)

Close the loop at decision time. Goal context (and the structural-mode
full-DAG view) gains a compact "Recent outcomes" line set per goal in
lineage: last N (3-5) events, one line each —
`[positive] 2d ago: weekly summary format landed well (conf 0.8)`.
Silent/unclear events render greyed-down or fold into a count
(`+3 silent/unclear`). Render cost is a few lines; the §16.2 budget is
untouched.

Second consumer: the consolidator promotes *repeated* patterns (2+ events,
same goal, same lesson direction) into an ordinary goal-tagged memory entry
— encode-once-retrieve-forever, so lessons survive event-table pruning if
that ever exists and surface via recall() everywhere, not just in goal
context.

## 7. Part 4 — calibration hooks (deferred; lands with confidence-sense)

When confidence-as-first-class-output lands (§51 discussed, unspecced), the
delivery provenance gains a nullable `predicted_usefulness` stamped at send
time. outcome_events then yield calibration pairs (predicted vs. valence)
— the exact dataset Locutus Phase 2's "flag when confident" needs. Part 4
in this spec is only the reserved column and the note; the consuming logic
belongs to the confidence spec when it is written.

## 8. Open questions (resolve from live data, not in advance)

- Delivery floor (~200 chars) and window (48h open-door) are provisional;
  tune from the first weeks of events.
- Whether `mixed` earns its slot or collapses into `unclear` — keep both
  initially, merge if the extractor can't use them consistently.
- Whether outcome evidence should ever influence goal *priority*
  automatically. v1: no — it renders as evidence; the brainstormer (or a
  structural cycle) decides. Automating priority from valence is exactly
  the Goodhart shortcut §2's framing exists to prevent; revisit only with
  strong live evidence that the manual loop is too slow.

## 9. Progress log

- 2026-07-03 — Spec drafted (Fable 5 session). No implementation; Parts
  1-3 are Opus-session-sized each, post-launch, in order. Part 4 waits on
  the confidence-sense spec.
