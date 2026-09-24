# Message & Work Timing — Giving Leviathan a Sense of Time

*Forward spec. Prepared with Jason, 2026-05-30. Captures a design session so a
later Claude Code session can implement piece by piece without re-deriving it.
Develop on branch `claude/leviathan-message-timing-CGIMA`. Ship the numbered
parts in §5 order across separate sessions — each part is independently
landable.*

**Scale posture** (ENGINEERING_PRACTICE §11, 2026-09-24): invariant. No
model knows the time unless it is told. The "60-90 min" cycle figure in §1
is a K2.6-era premise whose per-call basis §10 falsified (§11 F6).

## 1. Why this exists

The data model tracks time well (every table stamps `created_at` /
`updated_at` via SQLite `CURRENT_TIMESTAMP`, which is UTC), but the **reasoning
layer is time-blind**. The brainstormer never sees what time it is, how long
ago Jason said something, or how long its own work has taken. The result, in
Jason's words: the system "doesn't seem to have a good sense of time regarding
its timing of messages and work."

Three concrete gaps confirmed in the current code:

1. **No "now" reaches the model.** No prompt-assembly path —
   `prompts/brainstormer.yaml`, the context manifest header
   (`context.py` `assemble_user_content`, ~line 170), or the system-prompt
   build in `agents.py` — injects the current wall-clock time or date. The
   only time-awareness in the codebase is `_walltime_remaining()`
   (`run_cognitive.py:79`), used purely for Slurm self-resubmit and never
   surfaced to the model.

2. **Message timestamps are stripped at render time.** In `context.py`
   (~lines 340–353) both "New messages from Jason" and "Recent messages" render
   as `- {sender}: {content}`, discarding `created_at`. The row *has* the
   timestamp (`get_recent_messages`, `db.py:1196`, does `SELECT *`) — it is
   thrown away. So the agent cannot tell whether a message arrived 30 seconds or
   3 days ago, nor the gap between two messages.

3. **No awareness of its own temporal footprint.** A brainstormer cycle runs
   60–90 min (`run_cognitive.py:57`), but the agent never sees how long it
   deliberated, how long since it last messaged Jason, or how long a task has
   been in progress. It replies to a delayed message as if the conversation were
   continuous.

The data exists; the cognition operates outside of it. This spec surfaces the
data to the reasoning layer **and** wires the behavior that should follow.

## 2. Scope

**In scope.** Message timing (Part A) and work timing (Part B): surfacing
absolute + relative time, a live-changeable timezone, a mid-cycle clock tool,
and the prompt policy that turns the data into behavior.

**Out of scope (deliberately, for now).**
- **Deadlines.** No solid deadlines anticipated soon; no deadline parsing or
  "due in N days" rendering. Revisit when the goal DAG carries real dates.
- **Notification cadence.** Time work does **not** govern proactive-ping
  rate-limiting in this effort. Keep that out.

## 3. Settled design decisions

- **Both absolute and relative time, everywhere.** Absolute anchors ("2:23pm
  PDT"), relative drives intuition ("2h ago"). Relative is what actually changes
  behavior; absolute prevents drift.
- **Timezone is live, system-changeable state.** Jason moves sporadically.
  Currently California (`America/Los_Angeles` — the default). The system updates
  it when Jason mentions travel/location; it is not inferred silently.
- **Historical messages render in Jason's *current* timezone**, not the tz they
  were sent in. Simpler, and relative ages are timezone-independent anyway, so
  the absolute label is only an anchor. Accepted tradeoff: a message sent at 9am
  Eastern shows as Pacific after a coast change. Acceptable.
- **Static header anchors the clock; a `get_current_time` tool gives the live
  read.** Context is assembled once but a cycle runs 60–90 min, so any stamped
  "now"/"2h ago" is stale by cycle end. The header is the anchor; the tool is
  the live clock for mid-cycle work-timing reasoning. We want both.
- **Data isn't behavior.** Surfacing timestamps is necessary but not
  sufficient — the prompt must say what to *do* with age, or the agent will see
  "2h ago" and change nothing (cf. the pin/forget tools the audit found were
  called zero times).

## 4. Architecture

### Layer 0 — Timezone as live state
Store `jason_timezone` as a row in the existing `system_state` key-value table
(`db.py:401`, `key TEXT PRIMARY KEY, value TEXT, updated_at`). It already has
`INSERT OR REPLACE` usage patterns — reuse them, no new table.
- `get_jason_timezone()` in `db.py` — returns stored IANA name, falling back to
  `America/Los_Angeles` if unset or invalid.
- `set_jason_timezone(tz)` write path — validate against `zoneinfo` (stdlib on
  Python 3.10) before storing, so `"PST"` / `"California"` are rejected and only
  IANA names (`America/Los_Angeles`, `Asia/Tokyo`) land.

### Layer 1 — One time-utilities module
`timeutil.py` (or a clearly-scoped section of an existing util): `now_utc()`,
`to_local(ts, tz)`, `humanize_age(delta)` → `"just now" / "4m ago" / "2h ago" /
"yesterday 9:15pm" / "3d ago"`. Every caller goes through these so formatting is
consistent and tunable in one place. `CURRENT_TIMESTAMP` is UTC, so conversion
math is clean.

### Layer 2 — Part A: message timing (render changes in `context.py`)
1. **Stamp "now" into the manifest header** (`assemble_user_content`): e.g.
   `Current time: Friday 2026-05-30, 2:23pm PDT`. Include day-of-week /
   part-of-day descriptor — that is what lets it reason about *Jason's* life
   ("late on a weekday").
2. **Restore timestamps on messages** (~lines 340–353): e.g.
   `- Jason (2h ago · 12:15pm): …`. Absolute + relative, both sections.

### Layer 3 — Part B: work timing
Surface the agent's own temporal footprint, all computable from the DB (no new
bookkeeping the agent must maintain):
- **Time since Jason was last messaged** — `MAX(created_at) WHERE sender='system'`.
- **Current task age** — from `tasks.updated_at` / `created_at`.
- **Cycle elapsed + walltime remaining** — `_walltime_remaining()` already
  exists (`run_cognitive.py:79`); just show it to the model.
Plus a `get_current_time` brainstormer tool for a fresh mid-cycle reading
(beats the 60–90 min staleness; returns local + UTC + current tz).

### Behavioral wiring (the part that makes "sense of time" visible)
Prompt policy for what to do with age — tuned against real runs, most likely to
need iteration:
- Acknowledge a delayed reply ("just got to this") instead of answering as if
  instant.
- Re-check whether a stale request still stands before acting on it.
- Decay the urgency of an old flag.
- On `set_jason_timezone`, confirm the change back ("Switched to Tokyo time —
  11pm there now").
- Teach the agent to call `set_jason_timezone` when Jason mentions
  travel/location — otherwise the tool sits unused.

## 5. Shipping order (one part per session)

1. **Foundation** — `timeutil.py` + `jason_timezone` in `system_state` +
   `get_jason_timezone` / `set_jason_timezone` accessors. No behavior change yet.
   ✅ **DONE** (branch `claude/leviathan-timing-foundation-boVTK`). See §7.
2. **Part A rendering** — manifest "now" header + message timestamps
   (absolute + relative). Immediate, visible win.
   ✅ **DONE** (branch `claude/leviathan-part-2-bYeLs`). See §7.
3. **Timezone tool** — `set_jason_timezone(tz)` brainstormer tool
   (zoneinfo-validated) + prompt trigger to update on travel mention +
   confirm-back. Makes tz live.
   ✅ **DONE** (branch `claude/leviathan-part-2-bYeLs`). See §7.
4. **`get_current_time` tool + Part B work-timing context** — time since last
   reply to Jason, current task age, cycle elapsed / walltime remaining. Solves
   staleness + self-awareness.
   ✅ **DONE** (branch `claude/leviathan-part-2-bYeLs`). See §7.
5. **Behavioral prompt wiring** — delay-ack, staleness re-check, urgency decay.
   Tuned with Jason watching real runs.
   ✅ **DONE (first draft)** (branch `claude/leviathan-part-2-bYeLs`). See §7.
   Expect iteration against live runs.

## 6. Key file/line references

- `context.py` `assemble_user_content` (~line 170) — inject "now" header here.
- `context.py` ~lines 340–353 — message rendering; restore timestamps here.
- `db.py:1191` `get_recent_messages` — already `SELECT *`, timestamp available.
- `db.py:265` `messages` table — `created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP`.
- `db.py:401` `system_state` — home for `jason_timezone`.
- `run_cognitive.py:79` `_walltime_remaining()` — reuse for cycle/walltime context.
- `prompts/brainstormer.yaml` CONVERSATIONAL AWARENESS (~line 65) — behavioral
  wiring lands near here.

## 7. Progress log

### Part 1 — Foundation ✅ (shipped 2026-05-30, branch `claude/leviathan-timing-foundation-boVTK`)

No behavior change, as scoped. What landed:

**`timeutil.py`** (new — Layer 1):
- `now_utc()` → aware UTC datetime.
- `to_local(ts, tz)` → aware local datetime. `ts` accepts a datetime
  (aware or naive), a SQLite string (`'2026-05-30 14:23:00'`), or a `Z`-suffixed
  form; naive values are assumed UTC because `CURRENT_TIMESTAMP` is UTC.
- `humanize_age(delta, when_local=None)` → `"just now" / "4m ago" / "2h ago" /
  "yesterday 9:15pm" / "3d ago"`. Negative deltas (clock skew) clamp to
  "just now".
- Helpers: `resolve_timezone(tz)` (bad/None/abbrev → `DEFAULT_TIMEZONE`, never
  raises), `age(ts, now=None)` → timedelta, `DEFAULT_TIMEZONE` constant.

**`db.py`** (Layer 0 — live timezone state in `system_state`, no new table):
- `get_jason_timezone()` → stored IANA name; validated, falls back to
  `JASON_TIMEZONE_DEFAULT` (`America/Los_Angeles`) if unset/invalid.
- `set_jason_timezone(tz)` → `bool`; zoneinfo-validated UPSERT. Abbreviations and
  place names (`"PST"`, `"California"`, `""`, `None`) are rejected and the stored
  value is left unchanged; only real IANA names land.

**Notes for the next sessions (Parts 2–5):**
- `humanize_age` signature deviates from the spec's `humanize_age(delta)`: a
  bare timedelta can't produce the wall-clock in "yesterday 9:15pm", so the
  clock form is unlocked by the optional `when_local` arg (pass the
  `to_local(...)` result). Part A's renderer already computes `to_local`, so
  this is free there. Without `when_local`, the one-day case renders `"1d ago"`.
- **Part 3** (`set_jason_timezone` brainstormer tool) wraps the already-built
  `db.set_jason_timezone` — the DB write + validation exist; only the tool
  surface, prompt trigger, and confirm-back remain.
- Part A render paths should read the live zone via `db.get_jason_timezone()`
  and pass it to `timeutil.to_local`. Don't hardcode the zone.
- Branch base note: `boVTK` was fast-forwarded onto `…-message-timing-CGIMA`'s
  tip (stale `main` was missing ~1300 lines of `db.py`), so it carries the full
  current codebase plus Part 1. Continue Part 2 from `boVTK` (or merge it
  forward first).

### Part 2 — Part A rendering ✅ (shipped 2026-05-30, branch `claude/leviathan-part-2-bYeLs`)

Built on `boVTK` (Part 1). Surfaces time to the reasoning layer; all reads go
through `timeutil` and the live `db.get_jason_timezone()` — no hardcoded zone.

**`context.py` — "now" header (Layer 2 item 1):**
- `ContextManifest` gained a `time_header` field + `set_time_header()`;
  `format_manifest()` renders it as the first line of the manifest body (so it
  appears at the top of every assembly path: the runners, agents.py, and the
  context log).
- `ContextBuilder.build()` reads the live zone once and stamps the header via
  `_format_now_header(tz)`: e.g.
  `Current time: Friday 2026-05-30, 2:23pm PDT (weekday, afternoon)`.
  Includes day-of-week + a weekday/weekend and part-of-day descriptor
  (`_part_of_day`: late night / early morning / morning / afternoon / evening /
  night) — the "late on a weekday" reasoning hook from spec §4.

**`context.py` — message timestamps (Layer 2 item 2):**
- Both "New messages from Jason" and "Recent messages" now render through
  `_format_message_lines(messages, tz)` →
  `- Jason (2h ago · 12:15pm): …` (absolute + relative).
- `_message_timestamp()` adapts the absolute anchor to age: clock inside the
  last day (`· 12:15pm`); nothing extra for `yesterday 9:15pm` (the relative
  form already carries the clock, avoiding duplication); a date for older
  messages (`· May 27`). Missing `created_at` → no stamp, no crash.

**`timeutil.py`:** promoted `_format_clock` → public `format_clock` so the
header, message stamps, and `humanize_age` all share one clock format
(Layer 1's single-home-for-formatting rule). No behavior change to existing
callers.

**Design notes / accepted tradeoffs:**
- Historical messages render in Jason's *current* zone, per spec §3 — a message
  sent at 9am Eastern shows Pacific after a coast change. Relative ages are
  zone-independent, so the absolute label is only an anchor.
- All time rendering is best-effort: `_format_now_header` returns `""` on any
  error (header simply omitted) and `_message_timestamp` returns `""` (line
  renders without a stamp). The build path can never crash on time rendering.
- The header is a *static* anchor stamped at build time; a 60–90 min cycle will
  drift from it. Part 4's `get_current_time` tool is the live mid-cycle read.
- Verified: 13/13 `test_context_section_resolve.py` pass; targeted render tests
  across the just-now/m/h/yesterday/Nd ranges; end-to-end `build()` against a
  temp DB with a live-set Tokyo zone reflected in both header and stamps.

### Part 3 — Timezone tool ✅ (shipped 2026-05-30, branch `claude/leviathan-part-2-bYeLs`)

Makes the timezone live from the model's side. Wraps Part 1's already-built,
zoneinfo-validated `db.set_jason_timezone`; only the tool surface, the prompt
trigger, and confirm-back were missing.

**`run_cognitive.py` — `_make_set_timezone_tool(db)`:** new factory, registered
in the brainstormer's base tools dict (available every cycle — this is
conversational, not structural). The tool stays pure (DB write + validation):
on success it returns `{ok, timezone, previous_timezone, changed, local_time,
hint}` — `local_time` (e.g. `"Sunday 7:12am JST"`, via `timeutil`) so the agent
can confirm back naturally; on a bad value it returns `ok=False` with a message
naming the rejected input and `timezone_unchanged`. The confirm-back is a
separate `matrix_send` driven by the prompt, so the agent owns the phrasing.

**`agents.py`:** added `set_jason_timezone` to the `BrainstormerAction.action`
enum, a `timezone` field (IANA-name guidance + travel-trigger doc), and a
dispatch branch routing to the installed tool (with empty-arg and absent-tool
error paths).

**`prompts/brainstormer.yaml`:** new **TIME & LOCATION AWARENESS** section right
after CONVERSATIONAL AWARENESS — explains the manifest clock + message stamps
(from Part 2), teaches the agent to call `set_jason_timezone` *only* when Jason
signals a move (never inferred silently), requires full IANA names, and
mandates the confirm-back with the local time. Tool also added to the EXPLORE
tool summary, the detailed Communication tool list, and the `tools:` manifest.

**Scope note:** the broader behavioral wiring (delay-ack, staleness re-check,
urgency decay) is deliberately left for **Part 5** — Part 3's prompt changes
cover only the timezone trigger + confirm-back.

**Design notes:**
- A same-zone re-set returns `ok=True, changed=False` (idempotent) rather than
  an error, so re-confirming a known location isn't punished.
- Tool kept pure (no auto-send) to match the existing granular-action
  architecture and let the agent decide whether/how to confirm.
- Verified against the real factory + real dispatcher: valid change (correct
  `local_time`/`changed`/`previous_timezone`), `"PST"` rejected with value
  preserved, empty rejected, same-zone no-op, dispatcher routing (London →
  `11:12pm BST`), and the missing-arg / absent-tool error paths. 4/4
  prompt-loader reload + 13/13 context tests still pass.

### Part 4 — `get_current_time` tool + Part B work-timing ✅ (shipped 2026-05-30, branch `claude/leviathan-part-2-bYeLs`)

Surfaces the agent's own temporal footprint and gives it a live mid-cycle clock.
All DB-derived — no bookkeeping the agent must maintain (spec §4 Layer 3).

**`timeutil.py` — `humanize_duration(value)`:** non-directional span formatter
(`"45s" / "23m" / "1h 45m" / "2d 3h"`), distinct from `humanize_age`'s "ago"
forms. Used for cycle elapsed / walltime remaining / task age. Floors (and
clamps negatives to `"0s"`) — the safe direction for a "remaining" budget.

**`db.py` — `get_last_message_time(sender=None)`:** `MAX(created_at)` for a
sender (or overall). The "time since Jason was last messaged" signal is
`sender='system'`.

**`context.py` — "Work timing" section (`_format_work_timing`):** a new
forgettable section rendering (1) time since the system last replied to Jason,
(2) active task age + start date, (3) walltime remaining this run. `build()`
gained a `walltime_remaining_s` param (the runner passes
`_walltime_remaining()`). Cycle elapsed is deliberately NOT in the static
section — it is ~0 at build; `get_current_time` reports it live. Best-effort:
each line is independently guarded, and an empty section is omitted.

**`run_cognitive.py`:**
- `_CYCLE_START_TIME` module global + `_cycle_elapsed()`, set at the top of
  every `_run_brainstormer_cycle` (cycles are serial in-process).
- `_make_get_current_time_tool(db)`: returns `{local_time, utc, timezone,
  cycle_elapsed, walltime_remaining, since_last_reply_to_jason}`. Registered in
  the brainstormer's base tools dict; takes no args.
- `build()` call now passes `walltime_remaining_s=_walltime_remaining()`.

**`agents.py`:** `get_current_time` added to the action enum + a no-arg dispatch
branch (with absent-tool error path).

**`prompts/brainstormer.yaml`:** TIME & LOCATION AWARENESS now describes the
Work-timing section and tells the agent to call `get_current_time` for a fresh
read when timing matters mid-cycle (the 60–90 min staleness fix). Added to the
EXPLORE summary, the detailed tool list, and the `tools:` manifest.

**Design notes:**
- The static anchors (Work timing + the Part 2 "now" header) are stamped at
  cycle start; `get_current_time` is the live read. The section text says so
  explicitly so the agent knows to refresh.
- `humanize_duration` floors at the displayed unit, so e.g. 46h59m renders
  `"1d 22h"` — intentionally conservative for "walltime remaining" budgeting.
- Verified end-to-end (real factory + dispatcher, temp DB): `humanize_duration`
  boundaries; `get_last_message_time` None→value; Work-timing render
  (`Active task age: 2d 3h (started May 28)`, last-reply, walltime); the tool's
  live `cycle_elapsed`=`23m`, `walltime_remaining`, local/UTC/tz, and
  `since_last_reply_to_jason`; `cycle_elapsed=None` when unset; dispatcher
  routing + absent-tool error. 13/13 context + 4/4 prompt-loader tests pass.

### Part 5 — Behavioral prompt wiring ✅ first draft (shipped 2026-05-30, branch `claude/leviathan-part-2-bYeLs`)

Pure prompt work — turns the time *data* (Parts 2 & 4) into *behavior*, the
"data isn't behavior" point from spec §3. Expect iteration against live runs;
this is the calibration-heavy part by design.

**`prompts/brainstormer.yaml` — "ACTING ON TIME" block** added to the TIME &
LOCATION AWARENESS section. Three judgment-based policies, each with starting-
point thresholds (explicitly flagged as tunable, not mechanical rules):
1. **Delay acknowledgment** — when replying to a message that arrived a while
   ago (~tens of minutes+), open with a brief, size-matched nod to the gap
   ("Just getting to this —"); skip it for near-instant back-and-forth.
2. **Stale-request re-check** — the longer a request has sat (hours, or across
   an inferable sleep/work boundary), the more to verify it still stands before
   spinning up work: check Recent messages, task/project state, and
   get_current_time; ask a one-line check when a stale, consequential request
   is genuinely ambiguous rather than blindly executing it.
3. **Urgency decay** — an old flag/alert loses heat as it ages without
   fallout; re-rank rather than auto-escalate. Explicitly scoped to
   re-judging priority, NOT ping cadence (notification cadence is out of scope
   per spec §2).

**Scope notes:**
- The confirm-back and travel-trigger behaviors (also listed under spec §4
  behavioral wiring) already shipped with Part 3; Part 5 adds the remaining
  three (delay-ack, staleness, urgency).
- No code change. Verified the YAML loads and the four markers ("ACTING ON
  TIME", and each policy lead-in) appear in the assembled `system_prompt`; 4/4
  prompt-loader reload tests pass.
- **Open for tuning:** the "tens of minutes" delay-ack threshold and how
  aggressively to re-check stale requests are the most likely knobs to adjust
  once Jason watches real runs. The block says as much to the agent.

---

**All five parts of MESSAGE_TIMING_SPEC are now landed on
`claude/leviathan-part-2-bYeLs`** (Part 1 on `…-timing-foundation-boVTK`, merged
in as the base). Parts 2–5 are independently landable and were shipped in
order. Part 5 is a first draft pending live-run calibration.
