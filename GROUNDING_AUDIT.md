# Grounding Audit — every actuator vs. the Five Laws

*2026-07-10, branch `claude/leviathan-v2-3-next-steps-v065do`. A proactive
sweep of the whole pipeline done the way 618486 was diagnosed after it
fired — but before incident N+1 fires. Method: enumerate every actuator
(anything that writes status, silences a sensor, sends outward, or touches
substrate) and test it against GROUNDING_SPEC §3's five laws: (1) anchor on
evidence the agent can't author, (2) check at the actuator, (3) never let
the actuator silence the sensor without achieving the goal, (4) every claim
carries its evidence, (5) stuck/idle must actuate.*

*Companion to STAGE_1_FAILURE_AUDIT.md (empirical, from logs) — this one is
structural, from code. Findings F1–F10, ranked. F1 was fixed on this branch
same-day; the rest carry fix shapes and live in OPEN_ITEMS #19.*

> **Freshness sweep, 2026-09-10.** Five findings carried no status marker.
> Four of them — **F4, F5, F7, F10** — were already fixed in live code, each
> with a regression test naming the finding (`test_audit_f4.py`,
> `test_audit_f5.py`, `test_audit_f7_f10.py`; all pass in the offline suite).
> Their markers are added above and say when they were added, so this
> document's own history stays readable. **F8 is the only one genuinely
> still open.**
>
> Four of five unmarked findings being stale is the point, not a footnote: a
> reader triaging this file before the sweep would have ranked four closed
> findings as open P1/P2 work. The sweep happened only because
> `test_pin_memory_rowcount.py` accidentally tripped over F5's shipped fix
> (`docs/audit/STATE_TRANSITION_AUDIT.md` #43). Marking a finding fixed is
> part of fixing it — `ENGINEERING_PRACTICE` §9's annotation clause applies
> to audit documents, not only to code.

---

## Actuator inventory

| Actuator | Where | Sensor it can affect | Gate status |
|---|---|---|---|
| `mark_goal_done` (both paths) | handler.py / run_cognitive.py | drift flags, goal context | **Gated** (done-gate, Part 1) |
| `set_decomposition_status('satisfied')` | db.py | decomposition queue | **Gated** (2026-07-10) |
| `project_complete` → root task done | handler.py | project selection, incompleteness scans | **Gated 2026-07-10 (F1)** |
| worker `finish` → task done | handler.py / run_cognitive.py | done-gate baseline rung, project state | **Gated 2026-07-19** (tool-using reviewer, pass needs a probe — F2(a)+(b); F6 stamping) |
| `resolved_task_ids` → failed_resolved | handler.py | every incompleteness sensor | **Ungated** (F4) |
| `mark_message_read` (fast path) | run_cognitive.py classify_and_route | unread-messages sensor | **Ungated** (F3) |
| memory write + `supersedes` | consolidation.py → db.py | retrieval of the superseded memory | **Ungated** (F5) |
| memory weight bump on duplicate | db.py | retrieval ranking | **Ungated** (F10, minor) |
| `pause_goal` / goal paused | run_cognitive.py (new) | drift scans (by design) | Honest silencer; **no dwell sensor** (F8) |
| `switch_project` → status active | handler.py | project selection, reactivation caps | **Unvalidated target** (F7) |
| `matrix_send` / `deliver()` | locutus.py | Jason's attention | Door + held-draft visibility (§55); altitude gate pending (OPEN_ITEMS #6) |
| `set_availability` | run_cognitive.py | send door | Hold-notice + default semantics (§55) |
| worker bash | env_adapter.py | substrate (DB, source) | **Gated** (write guard, 2026-07-10) |
| P2 leaf dispatch | run_cognitive.py | — (executes stale intent) | **Gated** (stale-leaf gate, 2026-07-10) |
| `request_promotion` / `confirm_change` | promotion.py | live code/prompts | Gated (promote-and-confirm, §47; quoted-vs-real validation) |
| `restart_system` | handler.py → main loop | process | Disciplined (§46; node-exclusion TEMP) |
| scratchpad write/clear | run_cognitive.py / consolidation.py | cross-cycle intent | Cap + distill-on-done (see warn-ramp note) |
| backup loop | backup_db.py | recovery floor | Verified (verify_backup drill); offsite leg built 2026-07-20 (env-gated `LEVIATHAN_OFFSITE_REMOTE`, inert until `rclone config`) |

## Findings, ranked

### F1 (P0, **FIXED on this branch**) — `project_complete` marked the root done ungated

`_handle_project_complete` set the root task `done` with no check at all —
the task-tier sibling of the exact actuator the done-gate closed at the
goal tier, and the route 618486 actually took (`satisfied` → `done` →
`project_complete`). With the goal gate enforced, this was also the obvious
Goodhart reroute: pressure barred at one door moves to the ungated sibling.
The reactivation machinery caught the shape only *afterward* (Law-2
violation: a diary, not a gate), is capped at 5, and §54 showed
done-roots-with-incomplete-children are themselves a resurrection hazard.
**Fix shipped:** refusal when `has_incomplete_tasks(root)` under enforce
(chronicle message names the honest exits: finish, retire-with-reason, or
needs_human); warn logs; `failed_resolved`/`done` children don't block.
Tested in test_grounding_fixes.py.

### F2 (P0, **shapes (a)+(b) SHIPPED** — (a) 2026-07-13, (b) 2026-07-19) — The reviewer grades say-so, not artifacts

Both worker paths (handler.py `execute_and_review`, run_cognitive.py
`_execute_existing_task`) ran the reviewer as a **single-turn, toolless**
call whose only input is the worker's own `deliverables` text. The reviewer
could not `ls` a claimed file, could not run a claimed test — it critiqued
a self-report. This means the ground-truth ladder's rung 2 ("a done task
exists") is actually rung 4 (agent say-so) wearing a costume, and the
done-gate's baseline check inherits the weakness — task history already
includes a worker faking checkmarks (task_f567e586). **Failure scenario:**
worker writes plausible deliverables naming files it never created →
reviewer passes → task done → goal's baseline rung satisfied → grounded-
looking phantom completion, end to end. **Fix shape, cheapest first:**
(a) mechanical pre-check — extract file paths from deliverables, `stat`
them, inject the existence results into the reviewer prompt; (b) give the
reviewer `run_bash_readonly` and require verification of one claimed
artifact before `passed=true`; (c) long-term, test execution — the honest
SWE-bench eval substrate (thesis item 1) is this fix at benchmark scale.
**Shape (a) shipped 2026-07-13** at both call sites (`artifact_precheck`
in handler.py: EXISTS with size+age / MISSING per claimed path, URLs
excluded, capped, with fail-the-review guidance); tested in
test_grounding_fixes.py. **Shape (b) shipped 2026-07-19** (was OPEN_ITEMS
2a; direct evidence from job 631401: 21 reviews, 18 passes leaning on
"worker output shows tests passed" — existence was the only thing the
one caught fabrication tripped on): `agents.run_review` replaces
`run_single_turn` at both call sites — the reviewer loops with
`run_bash_readonly` (same ReadOnlyEnvAdapter the brainstormer/scouts
use, max_steps 6) and a `passed=true` finish is **mechanically refused**
unless ≥1 probe returned rc=0 with non-empty output (one nudge back into
the loop, then recorded as a failed review tagged
`[UNVERIFIED_PASS_REFUSED]` — fail-closed, the retry sees why). The
floor is mechanical, not semantic (a bare `ls` clears it — Goodhart
caveat); the v2.5 reviewer prompt carries the content demand: cat/grep
the claim-bearing artifact, and unverifiable claims are themselves
grounds to fail. A runner without the tool degrades loudly to the
shape-(a) single-turn review. Tested in test_reviewer_verification.py
(25). (c) unchanged.

### F3 (P0, **FIXED 2026-07-13, cheapest shape**) — CASUAL classification silently swallowed Jason's messages

`classify_and_route`: a CASUAL verdict marks every unread message read and
returns NO_ACTION — no reply, no brainstormer cycle, nothing. A one-word
classifier reading only the **last** message's first 500 chars decides
whether Jason's words reach the mind at all; a multi-message batch is
swallowed whole on the tail message's classification. Law-3 violation:
`mark_message_read` silences the unread sensor with the goal (message
registered, response owed) unachieved. **Failure scenarios:** (i) Jason
says "hey, how's it going" → silence — the exact channel the §57 contract
names as the daily/personal seat is severed at the front door; (ii) Jason
answers a `needs_human` question with a short "yeah go ahead" → classified
CASUAL → swallowed → the root sits `awaiting_human` forever, waiting for
the approval that already arrived. **Fix shape:** CASUAL must *route*, not
swallow — cheapest: never mark-read on the CASUAL branch (fall through to
the full brainstormer, which owes idle_ack a conversational_reply);
better: a cheap reply path with the messages left visible; batch
classification instead of tail-only. **Fix shipped (cheapest shape):**
the CASUAL branch now returns None — the batch falls through to the full
brainstormer, which sees it under "New messages from Jason" and owes
idle_ack a conversational_reply. Discovered in passing: the mark-read
loops were phantom actuators all along — `db.mark_message_read` never
existed (AttributeError into a bare except); the real read=1 flip happens
at fetch in `get_unread_messages`, so the swallow was the NO_ACTION
return, not the mark. Dead loops removed from all three fast-path
branches. Tail-only classification of the batch remains (F9/OPEN_ITEMS
#2c). Tested in test_grounding_fixes.py.

### F4 (P1, **FIXED** — marker added 2026-09-10 by freshness sweep) — `resolved_task_ids`: ungated bulk silencer, phantom on most modes

Honored ONLY inside `execute_and_review` (worker_prompt mode) — yet the
prompt's JSON examples advertise it on set_goal, restart_system, and
switch_project, where it is silently ignored (a *phantom actuator*: the
model believes it resolved tasks; nothing happened). Where it does work it
is unscoped (any task id, any project), records no reason (Law 4 — nothing
in result_summary), and `failed_resolved` drops tasks out of every
incompleteness sensor at once — a quieter mass-silencer than
`mark_goal_done` ever was. **Fix shape:** hoist handling into
`handle_brainstormer_output` (all modes, consistent with the prompt);
require a reason string stored to result_summary; scope to descendants of
the active root; one chronicle line per batch.

### F5 (P1, **FIXED** — marker added 2026-09-10 by freshness sweep) — Memory supersession is an unchecked true-memory silencer

`create_memory_entry(supersedes=X)` flips X to `status='superseded'`
(retrieval-invisible) with **zero relatedness check** — the consolidator
can name any memory id, and the consolidator has a documented record of
writing false facts (§49). This is the mechanism by which a false memory
doesn't just coexist with a true one but *replaces* it — precisely the
corruption-worse-than-loss case from the §58-addendum identity discussion.
Mitigations that already exist: the superseded row survives (reversible);
near-duplicates bump weight instead of superseding. **Fix shape:**
supersession requires overlap evidence — similarity(old, new) above a
threshold, else the new entry is stored WITHOUT silencing the old and a
contradiction note is emitted (drift-flag-shaped, §1g plumbing); vitals
counter for supersessions per pass.

### F6 (P1, **FIXED 2026-07-13**) — Reviewer crash ⇒ task stayed done, unreviewed, unmarked

Both call sites wrap the reviewer in try/except and swallow failures: an
API blip during review leaves the task `done` on worker say-so with
`reviewer_verdict` NULL — indistinguishable afterward from a reviewed
done (Law 4). **Fix shape:** on reviewer exception, stamp
`reviewer_verdict='REVIEW_FAILED: <err>'`; count it (VITALS per-tool error
share); optionally hold the task in a pending-review status rather than
done. One-line-ish at both sites. **Fix shipped 2026-07-13:** both sites
stamp on exception AND on an empty reviewer response; the VITALS counter
waits on VITALS Part 1 (OPEN_ITEMS #9). Tested in test_grounding_fixes.py.

### F7 (P2, **FIXED** — marker added 2026-09-10 by freshness sweep) — `switch_project` doesn't validate its target

`update_task_status(target_id, 'active')` ignores rowcount (a bogus id is
a silent no-op reported as SWITCHED — the actuator lies about success),
performs no status check (can re-activate a `done` or `failed_resolved`
root, bypassing the reactivation-cap machinery entirely), and trusts a
model-supplied id. **Fix shape:** validate existence + status ∈
{active, paused, pending}; check rowcount; refuse done roots with a hint
toward the reactivation path.

### F8 (P2) — Paused goals have no dwell sensor

`pause_goal` is the honest flag-silencer (by design, and the refusal hints
now steer to it) — but nothing ever looks at paused goals again. Paused-
and-forgotten is invisible forever; the honest silencer quietly becomes a
permanent one. **Fix shape:** consolidator emits a low-frequency
`paused_dwell` note after N weeks paused (surfaces in the weekly VITALS
digest, never the hot path — §38.3 discipline). Belongs with VITALS Part 1.

**Still open, and it called its shot (noted 2026-09-10).** "The honest
silencer quietly becomes a permanent one" is exactly what happened six weeks
later: by 2026-08-22 the live DB held 25 paused goals and 0 active, and the
system idled beside a backlog it had no verb to reopen (`e7ee457`). The verb
now exists, so the failure mode is recoverable — but nothing yet *notices*
the dwell, which is what F8 actually asks for. Recovering from a state and
sensing it are different fixes; only the first shipped. See
`ENGINEERING_PRACTICE` §9 and `docs/audit/STATE_TRANSITION_AUDIT.md`.

### F9 (P2, **FIXED 2026-07-16**) — Fast-path task shape is lossy

CLEAR_TASK truncates the goal to `latest_msg[:200]`; only the last unread
message informs classification while the whole batch gets marked read
(overlaps F3); default success_criteria is unfalsifiable ("Jason confirms
satisfaction") so F2's toolless reviewer grades against mush. **Fix
shape:** full message into the worker prompt (already done) *and* goal;
classify the batch; success-criteria template that demands one observable.
**Fix shipped 2026-07-16:** the full joined unread batch goes into the
goal AND the worker prompt on both CLEAR_TASK and COMPLEX (the goal is
the requirement record; the two-message "requirements + go ahead" batch
no longer acts on "go ahead" alone); the classifier sees the batch
(tail-truncated at 1500 chars so the newest content survives, batch size
stated); the criteria template demands one NAMED verifiable observable
(file path / command+output / sent message) that the F2(a) artifact
pre-check and reviewer can verify. Tested in test_audit_f9.py (20).
Closes the F3 residue; the #2c batch (F4/F5/F7/F9/F10) is complete.

### F10 (P2, minor, **FIXED** — marker added 2026-09-10 by freshness sweep) — Weight-bump-on-duplicate launders confidence

A re-emitted near-duplicate memory bumps the existing entry's weight +0.5
(db.py duplicate path). A false fact the consolidator keeps re-deriving
climbs the retrieval ranking by repetition alone — repetition is not
evidence (Law 1). **Fix shape:** cap same-shape weight growth per window,
or require distinct source_refs for a bump. Note-grade.

## Warn-ramp side note

While `LEVIATHAN_DONE_GATE=warn`, a warned-through phantom close still
triggers the consolidator's scratchpad-distill-and-clear on that goal — a
phantom completion can therefore still flush a live pad during the ramp.
Acceptable (warn is short and watched), just don't be surprised by it.

## What already holds (credit where due)

The done-gate + decomposition gate + creation gate (goal tier, complete as
of this branch); promote-and-confirm with real deployment validation
(§47-48); restart discipline (§46); Locutus door + held-draft visibility +
availability semantics (§55); the dedup gates (deliberations, system
messages, decomposition children); reactivation caps with post-mortem
surfacing (§56); the write guard and stale-leaf gate (this branch); the
backup loop with restore drill. The pattern of the remaining holes is
consistent: **the goal tier is now well-gated; the task tier's review
gate grew teeth 2026-07-19 (F2(b) — a pass requires a live probe); the
memory tier still largely runs on say-so.**

## Next-incident prediction (if nothing further ships)

1. **A silence incident via F3** — a short message from Jason swallowed as
   CASUAL during a low-energy week; system looks dead or rude; if it was
   an approval, a project parks in awaiting_human indefinitely.
2. **A task-tier phantom via F2/F6** — a plausible-deliverables worker
   task passes a toolless (or crashed) review, feeds a goal's baseline
   rung, and produces a grounded-*looking* phantom completion that the
   done-gate blesses. *(Narrowed 2026-07-19 by F2(b): a pass now requires
   a live probe; the residual shape is a reviewer that probes something
   real but shallow — the `ls`-Goodhart — which only shape (c) closes.)*
3. **A memory-corruption creep via F5/F10** — a false consolidator fact
   supersedes or out-weighs the true memory it contradicts; retrieval
   confidently serves the wrong world-model weeks later (the month-scale
   silent-degradation risk §53 already named).
