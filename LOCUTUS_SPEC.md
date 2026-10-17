# Locutus — The System's Voice

*Forward spec. Prepared with Jason, 2026-05-31 → 06-04, across the "sense of
time / front-of-house" brainstorm. Locutus is the agent seat through which the
whole system speaks to Jason. This spec is implementation-ready: build the §5
parts in order. Phase 1 alone fixes the relaunch-blocking symptom. Develop on
branch `claude/leviathan-essentials-brainstorm-09ab9`.*

**Scale posture** (ENGINEERING_PRACTICE §11, 2026-09-24): the seat split is
context economics and retires by merge (§11 R7). The door, the altitude
contract, dedup and the living draft are Jason's contract and invariant;
they survive the merge. The altitude grader's keywords can retire (R1), the
contract cannot.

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
- **Quiet hours = 20:00–09:00 in Jason's timezone**, plus explicit voice-set DND.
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
- Closed if `20:00 <= local_time < 09:00` (quiet hours).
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
A Locutus tool `set_availability(state, until=None)` mirroring
`set_jason_timezone` (the `until` horizon shipped 2026-09-22; before that the
argument was dropped and every override expired at the next 9am):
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
   20:00–09:00 + voice-set DND + fire bypass); deterministic commit on door-open
   and on Jason-reply; `outbound_drafts` table + DND `system_state` keys +
   `set_availability` tool. **This alone kills the 2am-blast symptom; relaunch on
   it.** *Smoke test:* a flagged routine update at 02:00 local does not send,
   commits at 09:00; a `fire` sends immediately; a second flag before commit
   *revises* the draft rather than queuing a second message; Jason messaging at
   01:00 commits the pending draft and resets DND.
2. **Phase 2 — inbound voice.** ✅ *(salience half 2026-07-20; inbound half
   2026-09-22 — see §8.)* `locutus_inbound()` replaces `classify_and_route`:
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

### Phase 1 — outbound voice + the door ✅ (shipped 2026-06-04, branch `claude/leviathan-essentials-brainstorm-09ab9`)

The relaunch-blocker fix. Kills the bad-timing message blast: every conversational
send now passes through Locutus's door and is held into one living draft during
quiet hours, delivered together in the morning (or the moment Jason messages).

**Implementation note — chokepoint, not schema surgery.** The spec's §3 framing
(remove `matrix_send` from the brainstormer, add a `surface_to_jason` payload)
turned out heavier than needed for Phase 1, and would have missed sends: there are
*two* Jason-facing channels — the explore-phase `matrix_send` tool *and*
decide-phase fields (`conversational_reply`/`message_to_jason`/project-complete),
all funneling through `safe_matrix_send`. So Phase 1 puts the door at the **send
chokepoint** instead: the brainstormer keeps its `matrix_send` tool, but every
conversational send routes through `locutus.deliver()`, which sends-now-or-stashes.
This catches all paths with no schema change and is lower-risk for relaunch. The
full `surface_to_jason` + Locutus-cognition restructure (where Locutus *composes*
the voice) remains the Phase 2+ vision; the structural no-blast guarantee holds at
the chokepoint rather than at the schema.

**What landed:**
- **`locutus.py`** (new) — `door_open` (quiet hours 20:00–09:00 + DND/available
  overrides, holds-on-error so a bug can't blast), `deliver` (send-now-or-stash,
  flushes the held draft alongside an open-door send), `commit_pending` (flush on
  door-open or `force=True`), `make_set_availability_tool`. Depends only on
  `timeutil` + the passed `db`/`matrix` — no cycles.
- **`timeutil.py`** — `in_quiet_hours(local, start, end)` (across-midnight wrap)
  and `next_local_hour(now, tz, hour)` (auto-expiring availability windows).
- **`db.py`** — `outbound_drafts` table (slot-keyed, `routine` in Phase 1);
  `get/append/clear_pending_draft`; DND/available accessors over `system_state`
  (`get/set_dnd_until`, `get/set_available_until`, `clear_availability`,
  `_set/_get_system_state`).
- **`run_cognitive.py`** — `import locutus`; explore-phase `_matrix_send_tool`
  routes through `deliver`; `set_availability` registered in the brainstormer
  tools dict; per-iteration `commit_pending(force=bool(new_msgs))` right after the
  Matrix poll (force when Jason just messaged → he's available).
- **`handler.py`** — `_send_system_notification` and `_handle_needs_human` route
  through `deliver` (`needs_human` is routine, not fire — can wait till morning).
- **`agents.py`** — `set_availability` added to the action enum + `availability`
  field + dispatch branch (mirrors `set_jason_timezone`).
- **`prompts/brainstormer.yaml`** — new "TALKING TO JASON" section (send-door
  behavior, `set_availability` triggers, and the salience filter: don't surface
  technical questions — scout/decide instead; "proceeding with X unless you
  object"); dead "notification cadence is governed elsewhere" line repointed at
  the door; `set_availability` added to the explore summary + tools manifest.

**Design notes / accepted tradeoffs:**
- **Fire is plumbed but unused.** No current call site emits `fire`, so during
  quiet hours *nothing* reaches Jason until 09:00 — the conservative default he
  asked for. A genuine-emergency fire path can be wired later.
- **Door coverage is the conversational core**, not literally every send.
  Operational sends (startup banner, restart/walltime notices on
  `run_cognitive.py`'s own `safe_matrix_send`) and the lower-frequency
  switch_project/set_goal confirm-backs in `handler.py` still send directly. Same
  one-line `deliver` pattern extends to them; deferred to keep the restart-critical
  path untouched for relaunch.
- **DND/available auto-expire at the next 9am** so a stuck override self-heals.
  `available` overrides quiet hours; `unavailable` shuts the door early.
- A held draft is **not** saved to `messages` until actually sent, so
  `since_last_reply_to_jason` and dedup stay correct.

**Verification:** `test_locutus.py` 21/21 (quiet-hours wrap; door open/closed +
DND/available overrides; deliver stash-vs-send; fire flush; forced + door-gated
commit; the availability tool). `brainstormer.yaml` loads with all markers and the
dead line gone; 4/4 prompt-loader reload tests pass; `py_compile` clean on all six
modified modules. **Not import-tested here:** `agents.py`/`handler.py` need
`pydantic`, absent in this sandbox — validated by `py_compile` + 1:1 mirroring of
the proven `set_jason_timezone` wiring; confirm on the deployment host before
relaunch.

### Phase 2, salience half — the altitude/dedup gate + editable draft ✅ (shipped 2026-07-20, branch `claude/grounding-deploy-restart-verify-t2863a`; OPEN_ITEMS #6 + #17)

The §57 relationship contract's altitude rule ("internal housekeeping never
reaches Jason"), previously prompt-discipline only, is now code at the same
chokepoint Phase 1 built — plus the living draft became editable.

**What landed:**
- **`locutus.py`** — `salience_gate_mode()` (knob `LEVIATHAN_SALIENCE_GATE`
  enforce|warn|off, defaulting to the `LEVIATHAN_DONE_GATE` deploy ramp);
  the altitude classifier (≥2 distinct housekeeping-marker categories →
  refused loudly with the matched markers and a re-express hint; obligated
  distress signals, `fire`, and an active conversation — Jason messaged
  within ~30 min — always pass); the dedup collapse (a send Jaccard ≥0.6
  similar to a system send within 6h merges into the living draft under a
  1h flush-hold instead of re-pinging, even door-open; similar content
  *replaces* its held predecessor, so the draft is one living revision per
  kind of thing, never the §55 ten-report blob); `make_draft_tools` —
  `read_pending_draft` / `rewrite_pending_draft`, the rewrite passing the
  same altitude gate so everything entering the outbound pipe is gated
  exactly once and the flush stays a deterministic send.
- **`db.py`** — `rewrite_pending_draft` (wholesale replace, created_at
  preserved, empty clears), `get/set_draft_hold_until`;
  `clear_pending_draft` clears the hold at the storage layer so no policy
  path can strand the next draft behind a stale hold.
- **`context.py`** — held-draft section names an active dedup hold as the
  door cause and advertises the read/rewrite tools.
- **`agents.py` / `run_cognitive.py` / `prompts/brainstormer.yaml`** — the
  two tool actions (+ `draft_text` field; omitted ≠ clear), registration
  beside `set_availability`, and prompt documentation of both gates + tools.

**Design notes / accepted tradeoffs:**
- The classifier is keyword/regex BY DESIGN (F4-grader precedent):
  mechanical floor for the observed failure shapes (618486's post-mortem
  triplet, §55's report blob), semantic bar stays in the prompt. Goodhart
  caveat annotated at the definition — vocabulary-dodging that genuinely
  re-expresses at Jason's altitude is the fix working.
- 3+ internal ids count as ONE marker: a report citing its evidence chain
  (the #8 report names three goals) must not self-destruct on citations.
- A near-duplicate landing right at door-open can delay an already-queued
  draft by up to the hold (rare; any Jason message force-flushes through).
- The inbound half of Phase 2 (`locutus_inbound` replacing
  `classify_and_route`) is NOT built — this entry covers the §2 salience
  filter only.

**Verification:** `test_locutus_salience.py` 56/56; `test_locutus.py` 42/42
unchanged; full offline suite green (34 files); end-to-end replay of the
618486/§55 evening (refused post-mortem → held report → duplicate collapsed
→ overnight rewrite → single refined morning message) verified in-sandbox
with real imports (pydantic/nio present this time).

### Phase 3, report authoring — the 3-day progress report ✅ (shipped 2026-07-20, branch `claude/grounding-deploy-restart-verify-t2863a`; OPEN_ITEMS #7)

The §57 relationship contract's technical channel ("a report every ~3 days,
digestible in ~15 minutes, with visuals and the polish of a professional
reporting to a supervisor"), built as a deterministic spine with an LLM
seam — so it works offline and can't hallucinate, and gets better prose
when a composer is wired.

**What landed (`report_digest.py`):**
- `gather_digest(db, days)` — pure-read window digest: deliberations
  concluded, tasks finished *with their reviewer verdicts* (the grounding
  honesty column — passed / failed / unreviewed, so a say-so 'done' can't
  pass as verified), goals created/advanced, implementation progress from
  the #24.3 git-ingest channel, engagement counts. Each section degrades to
  empty on a query error rather than taking the report down.
- `render_html` — self-contained (inline CSS, no external assets),
  theme-aware, HTML-escaped, at-a-glance tiles + sectioned body. Stamped
  with its own `Leviathan-Origin` header (dogfoods #24.4b — a report is a
  system-authored out-of-git artifact). `render_summary` is the Matrix lead.
- `compose_narrative(digest, composer=None)` — the LLM seam. Deterministic
  one-paragraph lead by default; an injected Locutus/brainstormer composer
  adds prose ON TOP of the ground-truth sections, never replacing them
  (the prompt bakes in "summarize only what the digest shows"), so the
  report stays grounded as it gets more voice.
- `maybe_send_report` — idle-loop cadence hook, **env-gated OFF**
  (`LEVIATHAN_REPORT_AUTO`; interval `_INTERVAL_H` default 72). Respects
  Locutus's door (never a 2am report) but bypasses the salience gate — a
  scheduled supervisor report is a first-class deliverable, not the
  discretionary chatter that gate polices. Watermark `last_report_at`.
- CLI (`python3 report_digest.py --days 3 --out report.html`) hand-produces
  report #1 to set the format bar before the auto-cadence is armed (the #7
  guidance / warn-ramp discipline).

**Deliberately deferred:** the auto-cadence flip waits on Jason signing off
the format from report #1; wiring the Locutus composer as the seam's first
real caller is Phase 3's continuation; a PDF variant if wanted. The inbound
half of Phase 2 (`locutus_inbound`) remains unbuilt.

**Verification:** `test_report_digest.py` 36/36 (digest windowing, verdict
honesty mapping, HTML stamp/badges/escaping/empty-states, composer seam +
crash fallback, cadence gate / due-logic / door-hold / watermark); full
offline suite green (38 files); live imports clean.

### Phase 3 continuation — the composer wired ✅ (shipped 2026-08-12, branch `claude/grounding-deploy-spec-review-qdndo1`)

`compose_narrative`'s LLM seam has its first real caller:
**`locutus.make_report_composer()`** — a single plain-text model call that
writes the report's opening summary over the deterministic digest. Lives in
locutus (report authoring is front-of-house work, §4.7) but reuses the
shared plumbing: `agents.get_api_client`, per-role model resolution
(`get_model_name("locutus")` → new role default `Kimi-K2.6-non-thinking`,
override `MINI_VT_MODEL_LOCUTUS` — prose shaping over an already-
deterministic digest is the classifier's shape, not the brainstormer's),
and the global rate limiter (`request_slot(label="locutus_report")` — a
compose is one more call against ARC's ceiling, not a side door).

**Grounding properties, all mechanical:**
- Construction is side-effect-free; the client is built lazily on first
  use and cached. Any fault — missing key, network, empty completion —
  lands in `compose_narrative`'s existing exception/empty fallback, so a
  composer failure can never lose a report, only make it plainer.
- The composed prose passes the same §57 altitude classifier `deliver()`
  uses: ≥2 housekeeping-marker categories → the narrative is discarded
  (deterministic lead stands). Markers only, no obligated/active-
  conversation bypass BY DESIGN — those are delivery-time decisions; this
  is composition-time style enforcement, and discarding prose loses no
  facts (the ground-truth sections carry everything).
- A markdown-fenced answer is unwrapped, not rejected; `max_tokens` 800
  (`LOCUTUS_COMPOSER_MAX_TOKENS`), temperature 0.6 (non-thinking rec).
- New chokepoint cap in `compose_narrative` on ANY composer's output
  (`LEVIATHAN_REPORT_NARRATIVE_CAP`, 2400 chars, paragraph-boundary cut):
  the narrative is a lead, not the report.

**Wired at both call sites:** the idle-loop cadence hook
(`maybe_send_report(db, matrix, composer=locutus.make_report_composer())`)
and the CLI (`python3 report_digest.py --days 3 --out report.html
--compose`) — so report #1 can be hand-produced with real prose while the
auto-cadence stays env-gated OFF awaiting Jason's format sign-off.

**Verification:** `test_report_composer.py` 36/36 (call shape, model
resolution, fence stripping, altitude self-censor, fallback contract, lazy
client + caching, limiter slot, narrative cap, wiring greps); full offline
suite green (39 files). Still deferred: the auto-cadence flip (Jason),
PDF variant if wanted, Phase 2 inbound voice.

### Design review — five findings, fixed ✅ (shipped 2026-09-22, branch `claude/locutus-design-feedback-ppogeu`; OPEN_ITEMS #49)

A review of the shipped design (Jason asked "how does the design of Locutus
look to you?"). The architecture held up — the chokepoint over the schema
surgery, the single living draft, the fail-closed door, the gate-once
invariant. Five defects, each reproduced against the real modules before
being called one, and each now pinned by a test.

**1 · The door silenced Jason's own conversation.** `_in_active_conversation`
exempted a reply from the altitude and dedup gates but not from the door, and
`commit_pending(force=...)` fires at the top of the poll — *before* the cycle
that composes the reply. Observable result: Jason asked a question at 01:00
and the answer sat in the draft until 09:00, reaching him only if he messaged
again. §4.4 always intended otherwise ("Jason sends any message — he's
available now"), but that was written for a `locutus_inbound` that composes
and commits in one call; with the inbound half unbuilt the hook fired a beat
early and nothing else could open the door. `door_open` now has an explicit
precedence — **explicit available > explicit DND > active conversation >
quiet hours** — so "going to bed" still beats the 30-minute window that
saying it necessarily creates. Separate knob (`LOCUTUS_DOOR_ACTIVE_WINDOW_S`)
from the gate-bypass window: the two answer different questions ("did he ask
for this?" vs "is he awake?") and must be tunable apart.

**2 · A failed flush destroyed the overnight draft.** `deliver` cleared the
pending draft *before* `_raw_send`, so one transport blip lost a night's
accumulation with no way to recover it — while `commit_pending`, the same
operation, had the ordering right all along. `deliver` now clears only after
the transport confirms, and on failure retains the new text alongside the
draft so the next open-door poll retries the whole thing.

**3 · One word disarmed the altitude gate.** `_is_obligated` matched
`\bstuck\b` anywhere and returned a *total* bypass, so a three-marker
housekeeping post-mortem containing "the goal was stuck in decomposition" —
or merely quoting the `stuck_iterations` counter — passed the gate
completely. That is the 618486 shape the gate exists to stop, and the prompt
published the magic words. Self-referential patterns now require first-person
framing ("I'm stuck", "I've gotten stuck", "I'm blocked"). The #19 guarantee
is unchanged: real distress still passes, and a model writing "I'm stuck" to
dodge the gate has told Jason it is stuck, in his words, which he can act on.

**4 · The draft separator collided with report content.** `DRAFT_SEP` was
`"\n\n---\n\n"` — exactly a markdown rule, and Phase 3 ships reports. A
held two-part report read as two items, and a revision replaced only the half
it resembled, stitching the new report's first half onto the old report's
second half and delivering that as one coherent-looking message. Storage and
presentation are now separate: `DRAFT_SEP` is U+001E RECORD SEPARATOR (no
model emits it, no HTML/markdown report contains it) and `render_draft`
converts it to the rule on the way out. Legacy drafts carrying literal `---`
are read as ONE opaque item — safe, and the conservative direction.

**5 · "Always passes" was not true.** `fire` was plumbed with no emitter
anywhere, so a 🛑 distress signal bypassed the *classifier* and then waited
behind the *door* until morning — while `_ALTITUDE_HINT` and the prompt both
said distress "always passes", which any reader takes as a delivery promise.
Both now say precisely what the bypass does, and `urgency_for()` gives the
fire lane real callers from one definition: 🚨, "emergency", "irreversible".
It deliberately excludes 🛑 — "blocked, need you" stays routine per §8's
original decision. `LOCUTUS_FIRE_ENABLED=off` disables the escalation.
*[CORRECTED 2026-09-22 — see "Second opinion" below: keyword inference
fired on "no emergency" and on a post-mortem noting a cap "is irreversible",
and because `fire` skipped every gate that post-mortem reached Jason through
an explicit DND. `fire` is now an explicit leading 🚨, checked for
housekeeping content.]*

**Also:** §4.5's `until` argument, dropped by the first implementation while
the prompt still offered "offline until Friday" as an `unavailable` trigger —
a signal that silently lapsed the next morning and resumed delivering into a
channel Jason had said was dark. `set_availability(state, until=None)` now
parses durations (`2h`, `45m`, `3d`), clock times (`3pm`, `15:30`), weekdays
(`friday`), and dates, resolved in Jason's zone, capped at
`MAX_AVAILABILITY_DAYS` (14) so an override always self-heals, and *says so*
when it cannot parse rather than silently falling back. Plus: `door_open`'s
self-contradicting docstring rewritten, and its recency check now honours the
`now` it is handed (the report cadence asks about 02:00, not wall-clock now —
caught by `test_report_digest.py`, which is exactly what that test is for).

**Two more, found by replaying the fixes end to end** — both pre-existing,
both made *reachable* by the fixes above, which is why an end-to-end replay
is worth running after a change and not only a test suite:

**6 · The conversation window was a blanket exemption.** `_in_active_conversation`
exempted *everything* sent inside it from the altitude gate, on the reasoning
that Jason's own answers must not be gated away from him. True for an answer;
false for an unrelated post-mortem that happens to fire at 01:10 while he is
asking about a benchmark — and once finding 1 let an active conversation open
the **door** too, riding the window stopped meaning "held until morning" and
started meaning "reaches him now". The bypass now also requires topical
overlap with what he actually said (`LOCUTUS_TOPIC_OVERLAP`, stopword-filtered
content words; two shared words always suffice). He asks about drift flags →
the drift-flag answer still passes. He asks about a benchmark → the
reactivation post-mortem is refused as it always should have been. A message
too short to judge ("ok", "yes") stays permissive, the same direction the bare
window chose.

**7 · A `fire` dumped the held draft with it — contract changed.**
`deliver` flushed the pending draft alongside any open-door send, and `fire`
took that path even through a *shut* door. So an emergency at 3am would have
arrived with the night's routine updates stapled to it: content Jason was
deliberately spared, delivered by the mechanism meant to spare him. The draft
now flushes only when the door is genuinely open; a fire bypassing a shut door
carries itself alone and the routine half still waits for morning. This was
already understood at one call site — `make_set_availability_tool` sends its
hold notice through `_raw_send` precisely to dodge the fire flush — and that
per-site workaround stopped scaling the moment `urgency_for` gave `fire` real
callers. **`test_locutus.py`'s "fire flushed draft + msg" assertion was
changed, not worked around**; the replacement test states why in place.

**Accepted tradeoff:** a due 3-day report can now land at 02:00 if Jason
happens to be mid-conversation. He is demonstrably awake, the cadence is
72h, and the alternative is the silence finding 1 removed — but it is a
behaviour change worth watching on the first live overnight conversation.

### Phase 2, inbound half — `locutus_inbound` ✅ (shipped 2026-09-22, branch `claude/locutus-design-feedback-ppogeu`; OPEN_ITEMS #49)

The last unbuilt piece of the original four phases, and the one that makes
Locutus a **seat** rather than a filter. Everything shipped before this was
subtractive — refuse, hold, collapse — which is what produced finding 1
above: in a purely subtractive design nothing is empowered to decide "this
one should go now."

`locutus.inbound(db, matrix, unread, root_task=...)` replaces
`classify_and_route`, which spent a model call producing a one-word label and
then **threw the message away**.

**The two lanes (§4.6):**
- **Chat** → Locutus composes the reply in the *same* call that classifies,
  delivers it through the door, and the brainstormer is never invoked. One
  call instead of one cycle.
- **Work** → escalates carrying the inbound packet: `jason_quote` (verbatim,
  the whole batch, labelled in-context as **the specification**),
  `locutus_framing` (labelled **advisory**, explicitly losing to the quote),
  `conversation_excerpt`, `routing_meta`. Rendered as a PROTECTED
  "Inbound request from Jason" section above the raw messages.

**Why the routing floor can afford to be paranoid.** Today every message that
is not a clean CLEAR_TASK/COMPLEX already costs a full cycle. So anything
this router escalates costs exactly what it costs now, and anything it
answers itself is pure saving — a false "this is work" is free while a false
"this is chat" loses a request. *[CORRECTED 2026-09-22 — see "Second opinion" below: the cost claim is
false for one class. A clear task request with an active project used to
become a task directly — classifier call, no cycle — and now costs a Locutus
call plus a full cycle. The floor's asymmetry argument still holds for the
chat/ambiguous messages it trades in.]* Two mechanical floors exploit that asymmetry,
both able to push only *toward* escalation:
- **`awaiting_human` never routes to chat**, decided before any model call.
  The project is awaiting_human because the system asked Jason a question and
  stopped; whatever he says next is the answer, *including a bare "yes"*.
  GROUNDING_AUDIT F3 is the story of exactly that approval being eaten at the
  front door, and no classifier gets a vote on it.
  *[CORRECTED 2026-09-22 — see "Second opinion" below: as shipped this
  NEVER FIRED in production. The main loop resets an awaiting_human root to
  'active', mutating the dict in place, before it calls `inbound`, so the
  check always read 'active'. The unit test passed because it built the
  pre-reset state by hand. Fixed by passing the pre-reset flag.]*
- **`_WORK_FLOOR_PATTERNS`** overrides a "chat" verdict on approval/decision,
  direction-change, request-framing, build-imperative and correction
  vocabulary.

**And the grounding rule that matters most**, carried in the system prompt:
Locutus does not have the system's working memory. If answering honestly
would need anything outside its context — task state, file contents, what a
cycle concluded, whether something shipped — that is work, not chat. Never
guess at status to keep a conversation going.

**Every fault escalates.** Unparseable response, model exception, empty
batch, a reply the altitude gate refuses, `LEVIATHAN_LOCUTUS_INBOUND=off` —
all return `route='escalate'` and fall through to `classify_and_route`
unchanged. The fallback is the behaviour this replaces, so the new lane can
only add; the kill switch restores the old path exactly. *[CORRECTED 2026-09-22 — see "Second opinion" below: "can
only add" is false: the work route never reaches `classify_and_route`, so
the fast path's direct task creation is gone while inbound is on. The kill
switch claim is true.]* (Note for
OPEN_ITEMS #27's scale-fragile tagging: the classifier fast path survives as
that fallback, not as the primary lane.)

**Verification.** `test_locutus_inbound.py` 71/71 (both lanes, the packet's
quote-beats-framing precedence, the `awaiting_human` floor deciding *without*
a model call *[CORRECTED 2026-09-22 — see "Second opinion" below: in the test; unreachable in the loop]*, each work-floor category, every fault path, tolerant JSON
parsing, draft-flush-on-inbound, and the packet rendering into a **real
built `ContextManifest`** rather than a grep for the call site).
`test_locutus_door_fixes.py` 73/73 (all seven findings above, each written
against the reproduction that found it). `test_locutus.py` 44/44 — two
assertions changed for finding 7's deliberate contract change, the rest
untouched. Unchanged and green: `test_locutus_salience.py` 56/56,
`test_report_digest.py` 36/36, `test_report_composer.py` 38/38. **Full suite:
50 files, 0 failing, with real imports** — pydantic, nio and openai were
installed in this sandbox, so `agents.py`, `handler.py` and `run_cognitive.py`
were genuinely imported and exercised rather than `py_compile`-checked as in
the Phase 1 entry.

**Still deferred:** Phase 4 (people-model depth + confidence-sense); the
report auto-cadence flip (Jason's format sign-off); a PDF variant.

### Second opinion — four defects in the #49 work, fixed ✅ (2026-09-22, branch `claude/locutus-design-feedback-ppogeu`; OPEN_ITEMS #50)

A second pass over the work above, run by testing each of its claims
against the code (probe scripts through the real modules) rather than
re-reading the reasoning behind it. The first review's findings and most
fixes held. Four defects did not, and they share one cause, which is the
lesson of this entry: **every test in the #49 pass built its state by hand
and called one function.** None of the four is visible that way. Each
lives in where a call sits in the loop, or in how two pieces interact.
That is CLAUDE.md's "registration is not reachability", and the #49 wiring
test was exactly the thing it warns against: it asserted that calls
existed, not where they sat.

**1 · The F3 floor was dead in production.** `run_cognitive`'s ④ block
resets an awaiting_human root to 'active', mutating `active_root` in
place, before ⑤ calls `locutus.inbound`. So the floor, which claimed "no
classifier gets a vote" on a message to a waiting project, read 'active'
every time. A reply like "yes, go ahead" still escalated via vocabulary.
A bare "yes", "sure" or "option B" went to the model, which was not even
told the system was waiting. **Fix:** the reset moves into
`_reset_awaiting_human()`, which returns whether the root WAS awaiting.
The loop binds that before the reset and passes it as
`inbound(awaiting_human=...)`.

**2 · `fire` could wake Jason for housekeeping.** `urgency_for` inferred
`fire` from "emergency" / "irreversible" anywhere in the body, and `fire`
skipped the altitude gate, dedup and the door together. Probed: "no
emergency, just an update", "I won't do anything irreversible", and a
post-mortem noting a cap "is irreversible once hit" all fired, and the
post-mortem reached Jason through an explicit DND at night. That is worse
than the one-word hole (finding 3 above) it was added next to, and it was
live even with the inbound voice switched off, since `handler.py` routes
through it. The distress list had the same bare-word hole: "stuck" had been
fixed, "irreversible" and "emergency" had not. The rule was applied to one
word instead of to the list. **Fix:** `fire` is an explicit choice — the
message must LEAD with 🚨 (after an optional 🛑 prefix), and nothing in the
body counts. A 🚨 whose content carries ≥2 housekeeping markers is
**downgraded** to routine, loses its 🚨, and is judged like anything else.
A 🛑 needs_human message is therefore held rather than refused, so #19's
"never eat 'I need Jason'" stands. "Irreversible" / "emergency" distress
patterns now need an actual claim ("I'm about to…", "this is an
emergency"), and word patterns skip a negation in or just before the match.

**3 · Availability, location and preferences stopped reaching the tools.**
Before the inbound voice, "going to bed" / "offline until Friday" /
"I'm in Tokyo" went to the brainstormer, which holds `set_availability`
and `set_jason_timezone`. After it, Locutus answered chat itself with no
tools and no prompt mention of either, and no floor pattern covered them.
Probed with a fake model saying chat: "offline until friday" got "Enjoy!"
and no DND, so the #49 `until` horizon was unreachable exactly when Jason
used it. The tools' registration never moved; their reachability did.
**Fix:** two floor categories, availability/location and
preference/standing-instruction. The router prompt names these as work and
forbids replying "noted" to something it cannot record. The brainstormer
prompt tells it to ACT on them when they arrive. The test also asserts
the escalation target really holds the tools: they are keys of the
brainstormer's constructor tools and members of its action `Literal`.

**4 · A reply could be silently held.** Two routes, one failure: Jason asks
and gets nothing.
(a) Finding 6's topical check narrowed the dedup bypass as well. An honest
answer that repeats an earlier send was collapsed under a one-hour hold,
and `inbound` counted ok-but-held as answered.
(b) The DND hold notice told Jason "Anything you send reopens the door
immediately". Nothing implemented that: a reply to a message he sent
during DND sat behind the DND. Finding 1's precedence (DND > conversation)
kept it that way.
**Fix:** `deliver(reply_to_jason=True)`, set by Locutus's chat lane and by
the brainstormer's `conversational_reply`. A reply is never collapsed by
dedup. It also passes an explicit DND **if Jason wrote after the DND was
set** (new `db.get_dnd_set_at()` reads system_state's existing
`updated_at`), so the "going to bed" message that set the DND can't reopen
it. The general stream still respects the DND, and a reply never drags the
held draft through a door that isn't open. `inbound` treats a held reply
as undelivered and escalates. The notice now says what the code does:
"If you message me, I'll still answer." Known edge: timestamps have
one-second resolution, so a message in the same second the DND was written
counts as before it. That errs toward holding.

**Also corrected in place** (marked above): the claim that escalation
"costs exactly what it costs now" and that the inbound lane "can only add".
A clear task request with an active project used to become a task
directly, with no cycle. It now costs a Locutus call plus a full cycle. That
is the §4.6 design, and a real cost and behaviour change.

**Contracts changed, assertions rewritten in place with the reason:**
`test_locutus.py` (the hold-notice wording), `test_locutus_salience.py`
("fire bypasses the gate" → a 🚨 post-mortem is downgraded then refused; a
genuine fire still bypasses), `test_locutus_door_fixes.py` ("irreversible
fires" → body words never fire; a leading 🚨 does).

**Verification.** New `test_locutus_reachability.py`, 73/73. It checks
position and composition, not presence:
- an AST check that `main()` binds `was_awaiting_human` from the helper
  exactly once, BEFORE the one `locutus.inbound` call that receives it,
  with no inline status writes left in the loop body;
- the real reset helper on a real DB feeding the real router, plus a
  control showing the pre-fix call letting the model eat a bare "yes";
- every probe case above;
- an evening replayed through the real modules.

**Each fix was mutation-checked:** reverting it in a scratch copy of the
repo (nine mutations, one or more per fix) made the matching tests fail,
nine of nine. Unchanged and green: `test_locutus.py` 45/45,
`test_locutus_salience.py` 58/58, `test_locutus_door_fixes.py` 74/74,
`test_locutus_inbound.py` 71/71, `test_report_digest.py` 36/36,
`test_report_composer.py` 38/38. Full suite 51 files, 0 failing, with real
imports.

**Still NOT verified:** nothing has run against the live ARC pipeline or a
real model. The floors and the plumbing are now tested where they sit. The
router's judgement on messages the floors don't cover is not, and it won't
be until live traffic. `LEVIATHAN_LOCUTUS_INBOUND` still defaults ON.

### Plain language — the shorthand check ✅ (2026-09-23, branch `claude/bioforms-organic-substances-9kga69`; OPEN_ITEMS #61)

Jason: internal vocabulary is fine between the system's own agents, but
when Locutus talks to him it "can get obfuscating". The altitude gate
didn't cover this. It refuses on *housekeeping* vocabulary (post-mortems,
reactivations, drift flags) and needs two categories to co-occur. A
message built from references into the repo's own documents (§58, #19, ④,
F3) matched none of them, so it went out whatever it said.

**What landed:**
- **`locutus.py`**: `_SHORTHAND_RE` / `_shorthand_refs` / `_shorthand_verdict`.
  A message with three or more distinct references Jason has not used in
  his last ten messages is refused as `project_shorthand` with a
  plain-language hint, in `deliver()` and in `rewrite_pending_draft`. Its
  own knob, `LEVIATHAN_SHORTHAND_GATE` (enforce|warn|off), defaults to the
  salience gate's mode. It runs after the altitude check, so housekeeping
  still wins when both apply.
- **`run_cognitive.py`**: `_deliver_conclusion` passes the refusal reason
  on, and `conclude_deliberation` answers a shorthand refusal with "write
  him a short summary in ordinary words" instead of the housekeeping hint's
  "it correctly stays internal".
- **Prompts**: `brainstormer.yaml` gains the SHORTHAND gate bullet and a
  "HOW to say it" rule for everything addressed to Jason, with no
  conversation exemption. The inbound router's style line and the report
  composer's system prompt each get one clause on references he would have
  to look up.

**Design notes / accepted tradeoffs:**
- **Separate from the housekeeping markers on purpose.** Housekeeping is
  about what a message says (noise, which should never send). Shorthand is
  about how it says it (content he may need, in words he can't read). So
  shorthand never downgrades a 🚨, never makes the report composer discard
  its narrative, and its hint asks for a rewrite, not silence.
- **It refuses on its own, at three references.** The two-category rule
  exists so one mechanics word in a real report doesn't sink it. Here the
  count does that job: one or two references can be glossed in passing.
- **Exempt: replies to Jason (`reply_to_jason=True`) and distress.** A
  decide-phase `conversational_reply` has no retry, so refusing it would
  leave his question unanswered, which is #50's finding 4. Those rely on the
  prompt rule alone. A refused inbound chat reply was already escalated to
  the brainstormer.
- **Not exempt: an active conversation.** That is where he reads these
  messages most. The brainstormer's `matrix_send` there sees the refusal
  as its tool result and can rewrite in the same cycle. References he used
  himself are subtracted first ("is #34 done?" may be answered with #34).
- **False positive accepted:** a ranked list written "#1, #2, #3" is
  refused and has to be rewritten as "1., 2., 3.". That costs one step.
- **Not covered:** code-composed notifications that name things by raw id
  ("🎯 Created goal: goal_…"). No regex fixes those; they need a name
  lookup. Filed as OPEN_ITEMS #62, and fixed the same day (next entry).

**Verification.** `test_locutus_salience.py` 83/83 (58 before, plus 25
new), `test_conclude_delivery.py` 51/51 (46 plus 5). The real
`_matrix_send_tool` was probed with a shorthand message: refused, with the
hint in its tool result. `handler._send_system_notification(...,
reply_to_jason=True)` was probed with the same text: sent. **Mutation
check:** nine mutations in a scratch copy (the check removed from
`deliver`, from the draft rewrite, each exemption removed, Jason's
vocabulary not subtracted, the conclusion reason dropped, shorthand fed to
the fire downgrade, the fire skip removed, the knob ignored). A test failed
for each, nine of nine. The first pass missed the fire skip: the test's 🚨
already exempted the message as distress, so a case with `urgency='fire'`
and no 🚨 was added. Full suite: 51 files, 0 failing, with real imports.

**Still NOT verified:** nothing has run against the live pipeline or a real
model. I found no real outbound messages to check the pattern against
(there is no database in the checkout, and the logs hold no sends). So the
three-reference threshold is a judgement, not a measurement. Deploy with
`LEVIATHAN_SHORTHAND_GATE=warn` and read the `[SALIENCE:warn] would refuse
shorthand` lines before letting it enforce. The altitude gate is
unaffected by that setting.

### Code-written notices named ✅ (2026-09-23, branch `claude/bioforms-organic-substances-9kga69`; OPEN_ITEMS #62)

Some of what reaches Jason isn't written by a model. `handler.py` and the
boot sequence write their own notices, and since the first version those
named things by id.

| Before | After |
|---|---|
| 🎯 Created goal: goal_… | 🎯 New goal: *description* |
| ✅ Marked goal as done: goal_… | ✅ Goal done: *description* (the id only if there is no description) |
| 🆕 Created new project: task_… | 🆕 New project: *project goal* |
| ✅ Project complete! | ✅ Project complete: *project goal* |
| 📋 Created 2 subtasks: task_…, task_… | not sent (logged) |
| 📋 Self-change ledger: … confirmed in effect after restart: chg_… | 📋 Restarted with my own code changes now live: *file* (*reason*) |

Names are cut to 160 characters at a word boundary.

**Two gates had to learn about text nobody can rewrite:**
- The handler's text-duplicate check exists for the model repeating
  itself. Once notices carry names, "✅ Goal done: X" shares X with "🎯 New
  goal: X" and was suppressed outright (verified by test).
  `_send_system_notification(event_notice=True)` skips it. Locutus's own
  similarity collapse still runs. It holds the done notice in the draft
  and delivers it later rather than dropping it, and the test asserts
  that path.
- The shorthand check asks for a rewrite, and code can't give one. A goal
  described with 3+ references would otherwise lose its notice.
  `deliver(rewritable=False)` skips the check. Replies to Jason now reach
  the same exemption through it (`rewritable and not reply_to_jason`). The
  altitude gate still applies to named notices, so a goal about internal
  mechanics reads as housekeeping and is refused like any other message.
  That is the §57 contract; an id-only notice used to slip past only
  because it said nothing.

**The subtask list goes silent.** How a project was split up is
decomposition mechanics. The gate already refused it at three or more
subtasks, one or two leaked out as bare ids, and project switches went
silent earlier for the same reason.

**The boot notice** needed `confirm_on_boot` to report `in_effect_changes`
({id, target_path, reason}) alongside the existing id lists. The write
that confirms a record can also GC it (#36), so the file and reason have
to be captured at confirm time.

**Verification.** New `test_handler_notifications.py` 19/19, through the
real handlers, the real gate and a real `PromotionLedger`.
`test_locutus_reachability.py` 74/74: its `deliver()` spy was updated to
the new signature and asserts a conversational reply is still passed as
rewritable. **Mutation check:** ten mutations, ten caught. Full suite 52
files, 0 failing.

*(Phase 4 people-model + confidence — lands here as it ships.)*
