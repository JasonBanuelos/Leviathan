# Kind Reclassification Spec — changeable goal-kind, deliberation-determined

*Drafted 2026-07-16 (OPEN_ITEMS #20). **SIGNED OFF by Jason 2026-07-16
as spec'd** — including the §5 decision that the system's only write
path is a deliberation's conclusion. Resolves GROUNDING_SPEC §11's
"legacy kind inference" open question toward: surface → deliberate →
record → reclassifiable. GROUNDING-Part-sized; **BUILT as spec'd
2026-07-17 (§9)**.*

## 1. The gap (from the 2026-07-16 backfill review)

- `backfill_goal_kind.py --set-kind` fills NULL only and refuses to
  overwrite ("correcting a set kind is a design conversation, not a CLI
  flag"). The sentiment is right; the implementation makes `kind`
  immutable except by raw SQL — no recorded, evidence-anchored way to
  revise a judgment the system is supposed to revise from evidence.
- The "ambiguous → human eyeballs it" path is right for obvious cases
  (the six traps-build destinations) and wrong for consequential ones:
  goal_0947f76a ("ace SWE-Bench", 97/146 tasks — the largest body of
  work in the DB) deserves the deliberation machinery, not a snap call.
- `kind` is load-bearing both ways: a direction mistyped as destination
  re-enters the stalled/orphan churn and can be phantom-closed; a
  destination mistyped as direction becomes un-closable and invisible to
  the done-gate forever. Misclassification is quiet in both directions —
  exactly the class of judgment that must be revisable and logged.

## 2. Design principles

- **Reclassification is a transition, not an overwrite.** Every kind
  change writes a permanent record (who, why, on what evidence, from
  what to what). The record of changing one's mind is the valuable part
  (DELIBERATION_SPEC's append-only principle, applied to typing).
- **The evidence bar scales with consequence.** NULL → kind on an
  obvious goal: human CLI, one line of reason. Changing a SET kind, or
  typing a consequential goal: a deliberation's conclusion, citing
  evidence — never a bare flag.
- **Lane hygiene is part of the transition, not an afterthought.** A
  kind change moves the goal between drift lanes; the transition must
  leave no stale flags and no unmet creation-gate obligations behind.
- **No new silent paths.** Every transition prints and chronicles.

## 3. Data model (additive only)

New table `goal_kind_transitions`:

    id INTEGER PRIMARY KEY AUTOINCREMENT
    goal_id TEXT NOT NULL REFERENCES goals(id)
    from_kind TEXT            -- NULL = first typing
    to_kind TEXT NOT NULL CHECK(to_kind IN ('destination','direction'))
    reason TEXT NOT NULL      -- the WHY, always
    evidence TEXT             -- what grounds it (task counts, quotes, …)
    source TEXT NOT NULL      -- 'jason_cli' | 'deliberation:<delib_id>' | 'backfill_rule'
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP

`goals.kind` itself is unchanged. Migration = CREATE TABLE only.

## 4. The single write path: `db.reclassify_goal_kind(...)`

`reclassify_goal_kind(goal_id, to_kind, reason, evidence=None, source=…)`
becomes the ONLY sanctioned writer of `goals.kind` (backfill_goal_kind's
rule/`--set-kind` paths reroute through it with source='backfill_rule' /
'jason_cli', so first-typing also gets a transition row). It:

1. Refuses no-op (`to_kind == kind`) and invalid kinds.
2. **direction → destination**: requires a parseable `done_condition`
   argument (creation-gate parity — a destination minted without its
   observable would dodge the §7 forcing function via reclassification).
3. **destination → direction**: refuses if the goal is 'done' (a closed
   destination is history; reopening is a different, existing path).
   Clears `done_condition`? NO — kept, inert, for the record.
4. Writes the transition row + updates `goals.kind` atomically.
5. Sweeps now-wrong-lane drift flags immediately (same clearing the
   Part 2 consolidator pass does, but synchronous — no window where a
   direction carries stalled_subtree dispatchable flags).
6. Prints + chronicles one `[KIND_RECLASS]` line.

## 5. Who may call it

- **Jason, CLI**: `backfill_goal_kind.py --reclassify <goal_id> --kind K
  --reason "…"` (replaces the raw-SQL-only state; still refuses no-op).
- **The system, ONLY as a deliberation conclusion**: a new conclusion
  action (`conclude_deliberation` gains an optional
  `kind_reclassification` payload: goal_id, to_kind, reason ← the
  report itself is the evidence, source='deliberation:<id>'). No
  standalone structural tool — a mid-cycle `reclassify_goal_kind` tool
  would let one cycle's hunch flip a lane; routing through
  conclude_deliberation makes the deliberation's diverge/adversarial/
  converge discipline the gate. This is the §11 resolution: the system
  CAN retype, but only through its slowest, most evidence-forcing lane.
- The done-gate/creation-gate knobs do NOT gate this (it has its own
  invariants above); `LEVIATHAN_KIND_RECLASS=off` disables the
  deliberation-conclusion path only, as the panic knob.

## 6. Classification-by-deliberation (the #20b half)

For AMBIGUOUS-or-consequential goals (backfill's ambiguous list; any
goal ≥ N done tasks or priority ≥ P — threshold suggestion: 20 tasks or
priority ≥ 90):

- `backfill_goal_kind.py` gains `--open-deliberation <goal_id>`: creates
  a dedup-guarded deliberation titled
  `Classify goal <id>: destination or direction?` with the §11 test +
  the goal's structure hints baked into the question, and the
  instruction to conclude with the kind_reclassification payload.
- The deliberation lane advances it on idle slots; the conclusion types
  the goal through §4-§5's gated path, evidence attached, and delivers
  the one-paragraph rationale through Locutus.
- First workload: **goal_0947f76a** — merged with OPEN_ITEMS #8's
  self-direction deliberation if that report already settles its framing
  (don't open two deliberations about the same goal; the dedup title
  check plus a §8-report cross-reference is enough).

## 7. Verification plan (when built)

test_kind_reclassification.py: transition-row shape incl. NULL→kind
first typing; direction→destination requires done_condition;
destination→direction refuses on done goals; synchronous flag sweep
(stalled flag gone the same call, not next pass); no-op refused;
deliberation-conclusion path writes source='deliberation:<id>' and the
CLI path writes 'jason_cli'; knob-off refuses the model path only;
backfill reroute keeps its idempotency (report → apply → re-apply).
Full suite stays green.

## 8. Explicitly out of scope

- Automatic reclassification from sensors (e.g. "this direction looks
  closable") — sensors may *open the deliberation*, never write kind.
- Retroactive rewriting of past gate verdicts made under the old kind —
  history stands; the transition row explains it.
- Any change to Part 2's drift-lane semantics.

## 9. Progress log

- 2026-07-17 — **Built as spec'd** (branch
  `claude/grounding-part2-deploy-cont-pkc83o`). Notes against the spec:
  - `goal_kind_transitions` lands via `initialize_schema`'s
    `CREATE TABLE IF NOT EXISTS` — runs on every open, so the legacy-DB
    migration is the CREATE TABLE itself (§3 as written; no migration
    print line on the live DB's first boot).
  - §4's "parseable" is now literally the creation gate's parser:
    `db.parse_done_condition` is shared by `run_cognitive`'s
    `_parse_done_condition` and the direction→destination check, so
    parity holds by construction.
  - §4 point 5's sweep is inside the SAME transaction as the kind
    update — no window at all.
  - §5 deliberation path: the payload rides `conclude_deliberation` and
    is applied BEFORE the conclude; a refused payload refuses the whole
    conclude (a concluded deliberation can't be re-concluded to fix it,
    and concluding with the payload dropped would be an F4-shape phantom
    actuator). Exception: the `LEVIATHAN_KIND_RECLASS=off` panic knob —
    the conclude proceeds with a loud NOT-applied note, since the
    operator disabled the path deliberately. The payload also carries an
    optional `done_condition` (needed to satisfy §4's
    direction→destination invariant from a conclusion).
  - `reclassify_goal_kind` grew `dry_run=True` so the CLI's report-only
    default runs every invariant check without writing.
  - Retyping ANY 'done' goal to direction is refused (§4 named
    destination→direction; NULL-typed done goals are treated as
    destinations everywhere, so the same rationale covers them).
  - §6: `--open-deliberation` seeds the classify question (§11 test +
    structure hints + payload instruction), dedup-guarded on the
    deterministic title; the backfill's ambiguous report steers
    consequential goals (≥20 done tasks or priority ≥90) there. The
    goal_0947f76a workload itself is a live-DB step — merged with #8 per
    this section, not run at build time.
  - §7 verification: test_kind_reclassification.py (107 checks), full
    offline suite green (30 files).
