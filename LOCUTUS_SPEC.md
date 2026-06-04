# Locutus — The System's Voice

*Forward spec. Prepared with Jason, 2026-05-31 → 06-04, across the "sense of
time / front-of-house" brainstorm. Locutus is the agent seat through which the
whole system speaks to Jason. This spec is implementation-ready: build the §5
parts in order. Phase 1 alone fixes the relaunch-blocking symptom. Develop on
branch `claude/leviathan-essentials-brainstorm-09ab9`.*

## 1. Why this exists

The triggering symptom: the system sent Jason a burst of messages late at night —
after he'd said he was going to bed, and without his having replied to any of
them. It has done versions of this since v1. The deeper read: giving the system a
*sense of time* (`MESSAGE_TIMING_SPEC`, shipped) was necessary but not
sufficient. **Perception is not governance.** A system can know full well it's
2am and still send the message, because seeing the clock and gating the send are
different machines — and we only built the first.

Two principles fall out:

- **The outward axis is its own concern.** Time/cost/freshness/delta/failure are
  all *inward perception* — the system understanding its own situation. How the
  system *presents and paces itself to Jason* is a different axis, and it is
  higher-stakes because a bad outbound message is user-facing and irreversible —
  the cost lands on Jason, not the system.
- **The interface is a stable contract; capability grows underneath it.** Jason
  wants the system to look ~the same from the outside over time — one entity he
  talks to — while getting smarter inside. The single most visible element of
  that interface is *how it talks to him*: volume, timing, batching, whether it
  notices he's gone quiet. That has been untended since v1.

### Why a separate seat at all

Same base model (Kimi K2.6) runs every agent, so a "role" is just **context +
tools + objective**. Locutus is split from the brainstormer for **one reason:
context economics.** Managing the whole relationship with Jason — conversation
history + timing, draft replies, draft HTML/PDF reports, delivery-timing against
project progress — is a large, *distinct* context payload that shares almost
nothing with deep task execution (task tree, code, goal DAG, reviewer verdicts).
Bundling both into one window blows K2.6's budget and makes the brainstormer
worse at its real job (the documented 23k→302k bloat). On a ≥1M-token model you
would collapse them. **Therefore: design Locutus to be re-mergeable** — it shares
the brainstormer's substrate (messages table, scratchpad, goal DAG) and differs
only in which slice it loads, never in private state that would make a future
merge a rewrite.

## 2. Scope

**In scope.** The outbound voice (living draft + the door), the inbound voice
(replacing `classify_and_route`), the salience filter that stops over-asking, and
report authoring — staged across §5.

**Out of scope.**
- **Interrupting an in-flight brainstormer cycle.** Accepted: the "busy coworker
  who reliably gets back within the hour" model is fine (Jason's call). The
  brainstormer keeps reading messages only at cycle-top; Locutus covers the gap
  by being a present, honest voice.
- **Rich people-modeling.** v1 leans on conversation history + a small notes
  blob; deep modeling is Phase 4.
- **The cost-sense / memory-freshness / failure-memory specs.** Separate docs.

## 3. Settled design decisions

- **The brainstormer loses its direct line to Jason.** `matrix_send` is removed
  from its action set. It can only *flag* (`surface_to_jason`); Locutus + the
  door own every actual send. This makes "no 2am blast" structural, not a rule
  the planner might ignore.
- **One living draft, revised — never a queue of frozen messages.** The deferred
  thing is a draft Locutus keeps current as the world changes, not a parked
  payload that goes stale. New info revises (or clears) it. Consequence:
  **batching and unanswered-streak backoff both dissolve** — there is only ever
  one pending thing, so blasting is impossible by construction.
- **The "governor" collapses to a one-bit door.** It stores nothing and
  schedules nothing. It answers only: *may a routine message go out right now?*
  The draft waits behind it in Locutus-land. The existing 5-second idle poll is
  the clock — no scheduler.
- **Quiet hours = 20:00–08:00 in Jason's timezone**, plus explicit voice-set DND.
  Explicit beats inferred. Fire bypasses both.
- **Commit pressure prevents the mirror failure (perpetual revision → never
  sending).** When the door opens, the *current* draft is sent, not re-revised.
  The door-open event is the forcing function; nothing sits longer than one sleep
  window.
- **Pull-only outbound.** The brainstormer flags; Locutus never speculatively
  polls for things to say.
- **High, category-aware bar to surface.** Product/direction/priority/genuine
  ambiguity about what Jason wants → surface. Technical/implementation "how do I
  build this?" → **resolve internally** (scout, recall, web, or just decide).
  Default posture is *"proceeding with X unless you object,"* not *"what should I
  do?"* — autonomous with a veto, not blocking on Jason.

## 4. Architecture

### 4.1 One seat, two trigger-contexts
Locutus is invoked (a model call with Locutus context) at two loop points, same
context payload (conversation history + availability state + current draft +
Jason-notes), different task framing:
- **Inbound** — a message from Jason arrived.
- **Outbound** — a brainstormer cycle flagged `surface_to_jason`.

### 4.2 The outbound path (Phase 1)
1. Brainstormer cycle ends carrying `surface_to_jason` (or null):
   `{ what_happened, salience, confidence, suggested_urgency, refs }`.
   (`confidence` is a hard dependency on the parked confidence-sense — see §7.)
2. `_handle_cycle_result` sees the payload → calls `locutus_outbound()`, which
   **revises the single living draft** (or clears it if obviated), tagging
   urgency (`routine` | `fire`).
3. The door (checked every loop iteration) commits the current draft when it
   opens.

### 4.3 The door
`door_open(db, now) -> bool`:
- `now_local` via `timeutil.to_local(now, db.get_jason_timezone())`.
- Closed if `20:00 <= local_time < 08:00` (quiet hours).
- Closed if `do_not_disturb_until` is set and in the future.
- A `fire`-tagged draft bypasses both → sends immediately.

### 4.4 Commit triggers (what opens the door)
- **Quiet hours end / DND expires** — caught within 5s by the idle poll; commit
  the current draft *deterministically* (no need to re-invoke Locutus just to
  send text it already wrote).
- **Jason sends any message** — he's available now; `locutus_inbound` commits the
  pending draft (folded into its reply if relevant). Generalizes the existing
  `awaiting_human`-reset (`run_cognitive.py:671`).
- **Fire** — immediate bypass.

### 4.5 DND by voice (Phase 1)
A Locutus tool `set_availability(state, until=None)` mirroring `set_jason_timezone`:
- "going to bed" / "in meetings till 3" → writes `do_not_disturb_until` to
  `system_state`.
- "back" / "awake" → clears it.
- Explicit DND overrides the inferred quiet-hours window in both directions
  (Jason up past 2am and pinging → door open; Jason napping at noon → door shut).

### 4.6 The inbound path (Phase 2)
`locutus_inbound()` replaces `classify_and_route` (today a one-word label that
discards the message):
- **Conversational** → Locutus composes a reply directly → door → send. *The
  brainstormer is never invoked* — the cost win, since most traffic is chat.
- **Work request** → build the **inbound packet** and escalate to a brainstormer
  cycle:
  - `jason_quote` — verbatim. **The spec.**
  - `locutus_framing` — Locutus's read. **Advisory; the quote wins on conflict.**
  - `conversation_excerpt` — recent relevant turns.
  - `routing_meta` — new-project / modify-existing / question; urgency; goal touched.
- On any inbound, commit a pending draft if present.

### 4.7 Report authoring (Phase 3)
Locutus composes HTML/PDF deliverables from `refs` + conversation context and
times their delivery via the same door. Large-context task; belongs in the
front-of-house seat, not the planner.

### 4.8 Data model
- New `outbound_drafts` table — one `routine` slot + one `fire` slot:
  `{ slot, content, urgency, refs, created_at, last_revised }`.
- `system_state` (existing UPSERT pattern, `db.py:409`): `do_not_disturb_until`,
  `jason_available`.
- Conversation context = existing `messages` table (`db.py:265`, both senders;
  `_is_recent_duplicate` already guards repeats).
- Jason-notes: a small persistent blob (system_state or a 1-row table) for the
  v1 people-model.

### 4.9 Loop integration (three hooks + brainstormer edits)
- **Hook 1 (Phase 2):** inbound — `locutus_inbound()` replaces `classify_and_route`
  (`run_cognitive.py:110`, called at `:715`-ish).
- **Hook 2 (Phase 1):** outbound — in `_handle_cycle_result` (`run_cognitive.py:1410`),
  on `surface_to_jason`, call `locutus_outbound()`.
- **Hook 3 (Phase 1):** door check — new step after the Matrix poll, every
  iteration: `if pending_draft and door_open(): commit()`.
- **Brainstormer edits (Phase 1):** remove `matrix_send` from `BrainstormerAction`
  (`agents.py:136`); add `surface_to_jason` to `BrainstormerOutput`
  (`agents.py:313`); prompt salience filter (§3 bar + "proceeding unless you
  object"); move `set_jason_timezone` to Locutus's toolset.

## 5. Shipping order (one part per session)

1. **Phase 1 — outbound voice + the door (the relaunch-blocker fix).**
   Remove the brainstormer's direct `matrix_send`; add `surface_to_jason`;
   `locutus_outbound()` maintaining one living draft; the door (quiet hours
   20:00–08:00 + voice-set DND + fire bypass); deterministic commit on door-open
   and on Jason-reply; `outbound_drafts` table + DND `system_state` keys +
   `set_availability` tool. **This alone kills the 2am-blast symptom; relaunch on
   it.** *Smoke test:* a flagged routine update at 02:00 local does not send,
   commits at 08:00; a `fire` sends immediately; a second flag before commit
   *revises* the draft rather than queuing a second message; Jason messaging at
   01:00 commits the pending draft and resets DND.
2. **Phase 2 — inbound voice.** `locutus_inbound()` replaces `classify_and_route`:
   conversational solo-reply (planner untouched), work-request escalation with
   the inbound packet. *Smoke test:* "hi" gets a Locutus reply with no
   brainstormer cycle; "build me an app that does X" escalates with the verbatim
   quote in the packet.
3. **Phase 3 — report authoring + delivery timing.** HTML/PDF composition from
   refs, delivered through the door.
4. **Phase 4 — people-model depth + confidence-sense.** Promote the parked
   confidence-as-first-class-output gap (Phase 1's `surface_to_jason.confidence`
   depends on it) and deepen the Jason-notes model.

## 6. Key file/line references

- `run_cognitive.py:110` — `classify_and_route`; becomes `locutus_inbound` (Phase 2).
- `run_cognitive.py:1410` — `_handle_cycle_result`; Hook 2 (outbound).
- `run_cognitive.py:652-668` — Matrix poll + `get_unread_messages`; Hook 3 sits here.
- `run_cognitive.py:55` — `IDLE_POLL_INTERVAL = 5`; the door's clock.
- `run_cognitive.py:233` / `:1828` — `safe_matrix_send` / `_matrix_send_tool`; the
  send pipe Locutus+door now own exclusively.
- `run_cognitive.py:671` — `awaiting_human` reset; precedent for commit-on-reply.
- `db.py:1154` — `save_message` (+ `_is_recent_duplicate` `:1163`).
- `db.py:265` — `messages` table (conversation context).
- `db.py:401/409` — `system_state` (DND keys; mirrors `jason_timezone`).
- `agents.py:136` — `BrainstormerAction` enum (remove `matrix_send`).
- `agents.py:313` — `BrainstormerOutput` (add `surface_to_jason`).
- `timeutil.py` — `to_local` / part-of-day; quiet-hours derivation.

## 7. Cross-spec dependencies

- **Confidence-sense (parked).** `surface_to_jason.confidence` and "flag when
  confident" both need it; Phase 4 promotes it from idea to requirement.
- **MESSAGE_TIMING_SPEC (shipped).** The door reuses `jason_timezone`,
  `to_local`, and part-of-day. The Part 5 line "notification cadence is governed
  elsewhere" (`brainstormer.yaml:146-147`) must be **deleted/repointed** — Locutus
  *is* the elsewhere; right now it points at nothing.

## 8. Progress log

*(empty — parts shipped here as they land, in the MESSAGE_TIMING_SPEC §7 style:
what landed, files touched, design notes / accepted tradeoffs, verification.)*
