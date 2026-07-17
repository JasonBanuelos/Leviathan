#!/usr/bin/env python3
"""Backfill goals.kind on pre-gate goals (GROUNDING Part 2 deploy tool).

Part 1 added the destination/direction typology but only the creation
gate types NEW goals; every goal minted before it carries kind=NULL and
is treated as a destination by the done-gate and (until Part 2) by the
drift lane. This tool types the legacy rows so the Part 2 drift-lane
split — directions exempt from stalled/orphan, served/not-served sensor
instead — actually engages on the live DB.

Classification is mechanical, never guessed (GROUNDING §11: "ambiguous →
surface rather than guess"):

  - CONFIRMED directions — ids Jason explicitly confirmed (2026-07-13):
    goal_argmax_jason_r, goal_dc072e53.
  - SEEDED meta-goals — the stable ids seed_meta_goals.py minted
    (argmax-r, universal-reward, working-ethics, operational-stability,
    data-preservation, companionship): the standing-goal class GROUNDING
    §4 names as the direction archetype and §55/§56 flagged for the
    meta-goal exemption. Typing them 'direction' IS that exemption done
    properly — by kind, not by a hardcoded id list in the sensor.
  - DECLARED destinations — goals carrying a non-empty done_condition
    (declared observables are destination-only machinery).
  - Everything else active/paused: AMBIGUOUS — reported with structure
    hints and a ready-to-run --set-kind command; nothing written.
  - Terminal ('done') goals are skipped: kind only matters for closes
    and drift scans, neither of which touch a done goal. If a sweep
    later resurrects one, type it then.

Since OPEN_ITEMS #20 every write here routes through
db.reclassify_goal_kind — the single sanctioned writer of goals.kind — so
first-typing gets a goal_kind_transitions row too, and two new verbs exist:

  --reclassify        change a SET kind, recorded with reason + evidence
                      (KIND_RECLASSIFICATION_SPEC §5, source='jason_cli');
                      direction→destination also needs --done-condition.
  --open-deliberation surface an ambiguous-or-consequential goal to the
                      deliberation lane instead of eyeballing it (spec §6);
                      the conclusion types the goal through the gated path.

Report-only by default. Nothing is modified without --apply.

Usage:
  python3 backfill_goal_kind.py                          # report (dry-run)
  python3 backfill_goal_kind.py --db data/cognitive_run.db
  python3 backfill_goal_kind.py --apply                  # write rule-classified
  python3 backfill_goal_kind.py --set-kind goal_x --kind direction --apply
  python3 backfill_goal_kind.py --reclassify goal_x --kind destination \\
      --reason "..." --done-condition '{"files": ["out.md"]}' --apply
  python3 backfill_goal_kind.py --open-deliberation goal_x --apply
"""
import argparse
import sys

from db import MiniDatabase, MIGRATION_DEFAULT_GOAL_ID
from seed_meta_goals import SEEDED_IDS

# KIND_RECLASSIFICATION_SPEC §6's "consequential" threshold suggestion: a
# goal this worked (or this prioritized) deserves the deliberation
# machinery, not a snap --set-kind call.
CONSEQUENTIAL_DONE_TASKS = 20
CONSEQUENTIAL_PRIORITY = 90

# Jason, 2026-07-13, this session's brief: "Two are pre-confirmed as
# directions by me." Provenance strings land in the report so the write
# is auditable (Law 4).
CONFIRMED_DIRECTIONS = {
    "goal_argmax_jason_r": "confirmed as a direction by Jason (2026-07-13)",
    "goal_dc072e53": "confirmed as a direction by Jason (2026-07-13)",
}

SEEDED_PROVENANCE = (
    "seeded standing meta-goal (seed_meta_goals.py) — the class "
    "GROUNDING §4 names as the direction archetype (§55/§56 meta-goal "
    "exemption, done by kind)"
)


def classify_goals(db: MiniDatabase) -> dict:
    """Bucket every kind=NULL goal. Returns dict of lists of goal rows,
    each row annotated with 'rule_kind' and 'provenance' where a rule
    applies. Buckets: confirmed, seeded, declared, ambiguous, terminal,
    sentinel."""
    with db._get_connection() as conn:
        untyped = [dict(r) for r in conn.execute(
            "SELECT * FROM goals WHERE kind IS NULL ORDER BY priority DESC, id"
        ).fetchall()]

    buckets = {"confirmed": [], "seeded": [], "declared": [],
               "ambiguous": [], "terminal": [], "sentinel": []}
    for g in untyped:
        gid = g["id"]
        if gid == MIGRATION_DEFAULT_GOAL_ID:
            buckets["sentinel"].append(g)
        elif gid in CONFIRMED_DIRECTIONS:
            g["rule_kind"] = "direction"
            g["provenance"] = CONFIRMED_DIRECTIONS[gid]
            buckets["confirmed"].append(g)
        elif gid in SEEDED_IDS:
            g["rule_kind"] = "direction"
            g["provenance"] = SEEDED_PROVENANCE
            buckets["seeded"].append(g)
        elif (g.get("done_condition") or "").strip():
            g["rule_kind"] = "destination"
            g["provenance"] = ("declares a done_condition — destination-only "
                               "machinery")
            buckets["declared"].append(g)
        elif g.get("status") == "done":
            buckets["terminal"].append(g)
        else:
            buckets["ambiguous"].append(g)
    return buckets


def _structure_hints(db: MiniDatabase, gid: str) -> str:
    sig = db._goal_deliverable_signal(gid)
    return (f"tasks {sig['done_tasks']}/{sig['total_tasks']} done, "
            f"child goals {sig['done_child_goals']}/{sig['total_child_goals']} done")


def apply_classifications(db: MiniDatabase, buckets: dict) -> int:
    """Write rule_kind for the confirmed/seeded/declared buckets via the
    gated single writer (source='backfill_rule' — first typing gets a
    transition row too). Idempotent: classify_goals only surfaces kind=NULL
    rows, and a row typed since classification refuses as a no-op rather
    than overwriting. Returns rows written."""
    written = 0
    for bucket in ("confirmed", "seeded", "declared"):
        for g in buckets[bucket]:
            r = db.reclassify_goal_kind(
                g["id"], g["rule_kind"], reason=g["provenance"],
                source="backfill_rule",
            )
            if r["ok"]:
                written += 1
            else:
                print(f"⚠️  {g['id']} not written: {r['error']}")
    return written


def set_kind(db: MiniDatabase, gid: str, kind: str, apply: bool,
             reason: str = None) -> int:
    """First typing of a single goal after human judgment. Still fills NULL
    only — correcting a SET kind is a recorded reclassification, not a
    quiet overwrite: that's --reclassify (with --reason)."""
    g = db.get_goal(gid)
    if g is None:
        print(f"❌ no goal with id {gid}")
        return 1
    print(f"goal {g['id']}: status={g['status']} kind={g.get('kind')} "
          f"priority={g.get('priority')}")
    print(f"  {(g.get('description') or '')[:160]!r}")
    if g.get("kind"):
        print(f"❌ refusing: kind is already '{g['kind']}' — --set-kind only "
              f"fills NULL. To change a set kind, use --reclassify {gid} "
              f"--kind {kind} --reason \"...\" (recorded transition, "
              f"KIND_RECLASSIFICATION_SPEC §5).")
        return 1
    reason = (reason or "").strip() or (
        "typed by hand via --set-kind (surfaced as ambiguous; human "
        "judgment, GROUNDING §11)")
    if not apply:
        print(f"DRY-RUN: would set kind='{kind}' "
              f"(re-run with --apply to write)")
        return 0
    r = db.reclassify_goal_kind(gid, kind, reason=reason, source="jason_cli")
    if not r["ok"]:
        print(f"❌ {r['error']}")
        return 1
    if kind == "direction" and not r["swept_flags"]:
        print("   (any standing stalled/orphan flags would have been swept "
              "synchronously; none were present)")
    return 0


def reclassify_cli(db: MiniDatabase, gid: str, kind: str, reason: str,
                   evidence: str, done_condition: str, apply: bool) -> int:
    """Change a goal's kind — set or NULL — through the gated single writer
    (KIND_RECLASSIFICATION_SPEC §5, source='jason_cli'). Requires --reason;
    direction→destination requires --done-condition. Dry-run runs every
    invariant check without writing."""
    g = db.get_goal(gid)
    if g is None:
        print(f"❌ no goal with id {gid}")
        return 1
    print(f"goal {g['id']}: status={g['status']} kind={g.get('kind')} "
          f"priority={g.get('priority')}")
    print(f"  {(g.get('description') or '')[:160]!r}")
    if not (reason or "").strip():
        print("❌ --reclassify requires --reason \"...\" — the WHY is the "
              "point of the transition record (spec §3)")
        return 1
    r = db.reclassify_goal_kind(
        gid, kind, reason=reason, evidence=evidence,
        source="jason_cli", done_condition=done_condition,
        dry_run=not apply,
    )
    if not r["ok"]:
        print(f"❌ {r['error']}")
        return 1
    if not apply:
        print(f"DRY-RUN: would reclassify kind={r['from_kind']!r} -> "
              f"'{kind}'"
              + (f", sweeping wrong-lane flags: "
                 f"{', '.join(r['swept_flags'])}" if r["swept_flags"]
                 else "")
              + " (re-run with --apply to write)")
    return 0


# The deliberation question for --open-deliberation. Bakes in the §11 test,
# the goal's structure hints, and the instruction to conclude with the
# kind_reclassification payload — so every advancing cycle re-reads the bar
# (seed_self_direction_deliberation discipline).
CLASSIFY_QUESTION_TEMPLATE = """\
Classify goal {gid} as a destination or a direction, from evidence — this
conclusion WRITES the goal's kind, so treat it as a real judgment, not an
essay.

THE GOAL:
  id: {gid}   status: {status}   priority: {priority}
  description: {description}
  done_condition: {done_condition}
  structure: {structure}

THE TEST (GROUNDING §11): closable-once on checkable evidence →
destination; standing, never closable → direction. A destination declares
observables (files / tables / min_done_tasks) and the done-gate closes it
exactly once, on evidence. A direction is measured by the deliverables
flowing under it and is never done. The kind is load-bearing both ways: a
direction mistyped as destination re-enters the stalled/orphan churn and
can be phantom-closed; a destination mistyped as direction becomes
un-closable and invisible to the done-gate forever.

WORK THE PHASES honestly (diverge: argue BOTH kinds seriously before
picking; research: pull the goal's task history, done_condition, and what
the record says it is for; adversarial: argue against your leader;
converge: decide). If the honest answer is that the goal should be split
(a closable milestone serving a standing aim), say so in the report and
classify the goal as it stands today.

CONCLUDE with conclude_deliberation carrying the kind_reclassification
payload: goal_id={gid}, to_kind=<your answer>, reason=<one sentence a
later reader can check>. If reclassifying a direction to destination,
include done_condition (JSON observables). Also name in the report which
direction this goal contributes_to, if any — that edge is how leaf work
inherits direction-level context (OPEN_ITEMS #4c).
"""


def open_deliberation(db: MiniDatabase, gid: str, apply: bool) -> int:
    """Surface a goal's classification to the deliberation lane (spec §6).
    Dedup-guarded on the deterministic title; the deliberation advances on
    idle cycles and its CONCLUSION types the goal through the gated path
    (source='deliberation:<id>'), evidence attached."""
    g = db.get_goal(gid)
    if g is None:
        print(f"❌ no goal with id {gid}")
        return 1
    title = f"Classify goal {gid}: destination or direction?"
    existing = db.latest_deliberation_with_title(title)
    if existing is not None:
        if existing["status"] == "active":
            print(f"✓ already open: {existing['id']} "
                  f"[{existing.get('phase')}] — dedup guard, nothing to do")
            return 0
        report = (existing.get("report") or "")[:400]
        print(f"❌ this classification was already deliberated and "
              f"concluded ({existing['id']}, {existing.get('concluded_at')}).")
        print(f"   report: {report!r}")
        print(f"   If the conclusion never actuated (e.g. knob was off) or "
              f"the evidence has genuinely changed, apply/override by hand: "
              f"--reclassify {gid} --kind <k> --reason \"...\" --evidence "
              f"\"deliberation {existing['id']}\"")
        return 1

    question = CLASSIFY_QUESTION_TEMPLATE.format(
        gid=gid,
        status=g.get("status"),
        priority=g.get("priority"),
        description=(g.get("description") or "")[:400],
        done_condition=(g.get("done_condition") or "none declared"),
        structure=_structure_hints(db, gid)
                  + (f"; current kind={g['kind']!r} (this would be a "
                     f"RE-classification — the bar is higher: what evidence "
                     f"says the standing judgment is wrong?)"
                     if g.get("kind") else "; currently untyped (kind=NULL)"),
    )

    active = db.get_active_deliberations()
    if len(active) >= 2:
        print(f"⚠️  {len(active)} deliberation(s) already active — the idle "
              f"lane will pace across all of them (tool-layer cap is 2; "
              f"this seed bypasses it knowingly):")
        for d in active:
            print(f"     {d['id']} [{d.get('phase')}] {d['title'][:70]}")
        print()

    print(f"TITLE:\n  {title}\n")
    print(f"QUESTION:\n{question}")
    if not apply:
        print("DRY-RUN: re-run with --apply to create this deliberation.")
        return 0
    delib_id = db.create_deliberation(title=title, question=question,
                                      goal_id=gid)
    print(f"\n✅ created deliberation {delib_id} (phase=diverge). It "
          f"advances on idle cycles; its conclusion types {gid} through "
          f"the gated path with the report as evidence.")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default="data/cognitive_run.db",
                    help="path to the cognitive DB (default: data/cognitive_run.db)")
    ap.add_argument("--set-kind", metavar="GOAL_ID",
                    help="first-type ONE goal by hand (pairs with --kind; "
                         "fills NULL only)")
    ap.add_argument("--reclassify", metavar="GOAL_ID",
                    help="change ONE goal's kind through the recorded "
                         "transition path (pairs with --kind and --reason; "
                         "KIND_RECLASSIFICATION_SPEC §5)")
    ap.add_argument("--kind", choices=("destination", "direction"),
                    help="the kind for --set-kind / --reclassify")
    ap.add_argument("--reason", default=None,
                    help="the WHY, stored on the transition row (required "
                         "for --reclassify; optional for --set-kind)")
    ap.add_argument("--evidence", default=None,
                    help="what grounds the change — task counts, quotes, a "
                         "deliberation id (optional, --reclassify only)")
    ap.add_argument("--done-condition", default=None, metavar="JSON",
                    help="declared observables when reclassifying TO "
                         "destination — required for direction→destination "
                         '(e.g. \'{"files": ["out.md"]}\')')
    ap.add_argument("--open-deliberation", metavar="GOAL_ID",
                    help="surface ONE goal's classification to the "
                         "deliberation lane instead of typing it by hand "
                         "(spec §6; the conclusion writes the kind)")
    ap.add_argument("--apply", action="store_true",
                    help="actually perform the writes (dry-run without it)")
    args = ap.parse_args()

    db = MiniDatabase(args.db)

    if args.open_deliberation:
        return open_deliberation(db, args.open_deliberation, args.apply)

    if args.reclassify:
        if not args.kind:
            print("❌ --reclassify requires --kind destination|direction")
            return 1
        return reclassify_cli(db, args.reclassify, args.kind, args.reason,
                              args.evidence, args.done_condition, args.apply)

    if args.set_kind:
        if not args.kind:
            print("❌ --set-kind requires --kind destination|direction")
            return 1
        return set_kind(db, args.set_kind, args.kind, args.apply,
                        reason=args.reason)

    buckets = classify_goals(db)
    n_rule = sum(len(buckets[b]) for b in ("confirmed", "seeded", "declared"))

    if not any(buckets.values()):
        print("✅ Backfill clean: every goal already carries a kind.")
        return 0

    for bucket, label in (("confirmed", "CONFIRMED direction (Jason)"),
                          ("seeded", "SEEDED meta-goal → direction"),
                          ("declared", "declared done_condition → destination")):
        for g in buckets[bucket]:
            print(f"- {g['id']} [{g['status']}] → {g['rule_kind']} "
                  f"({label})")
            print(f"    {(g.get('description') or '')[:120]!r}")

    if buckets["ambiguous"]:
        print(f"\n{len(buckets['ambiguous'])} AMBIGUOUS goal(s) — surfaced, "
              f"not guessed (GROUNDING §11). Judge each: closable-once on "
              f"checkable evidence → destination; standing, never closable "
              f"→ direction:")
        for g in buckets["ambiguous"]:
            print(f"- {g['id']} [{g['status']}] priority={g.get('priority')} "
                  f"decomposition_status={g.get('decomposition_status')}")
            print(f"    {(g.get('description') or '')[:160]!r}")
            print(f"    structure: {_structure_hints(db, g['id'])}")
            # Consequential goals get the deliberation machinery, not a
            # snap call (KIND_RECLASSIFICATION_SPEC §6).
            sig = db._goal_deliverable_signal(g["id"])
            if (sig["done_tasks"] >= CONSEQUENTIAL_DONE_TASKS
                    or (g.get("priority") or 0) >= CONSEQUENTIAL_PRIORITY):
                print(f"    → CONSEQUENTIAL ({sig['done_tasks']} done tasks, "
                      f"priority {g.get('priority')}) — deliberate, don't "
                      f"eyeball: python3 backfill_goal_kind.py "
                      f"--open-deliberation {g['id']} --apply")
            else:
                print(f"    → python3 backfill_goal_kind.py --set-kind "
                      f"{g['id']} --kind <destination|direction> --apply")

    if buckets["terminal"]:
        print(f"\n{len(buckets['terminal'])} done goal(s) left untyped "
              f"(kind only matters for closes and drift scans; type at "
              f"resurrection if a sweep ever reopens one).")
    if buckets["sentinel"]:
        print(f"{len(buckets['sentinel'])} sentinel goal(s) left untyped "
              f"(migration infrastructure, not a real goal).")

    if not args.apply:
        print(f"\nDRY-RUN: would write kind on {n_rule} rule-classified "
              f"goal(s) (re-run with --apply to write; ambiguous goals are "
              f"never written by --apply).")
        return 0

    written = apply_classifications(db, buckets)
    print(f"\n✅ wrote kind on {written} goal(s).")
    if written:
        print("   Wrong-lane drift flags were swept synchronously by each "
              "write (see the [KIND_RECLASS] lines); newly-typed directions "
              "are on the served/not-served lane from this moment.")
    if buckets["ambiguous"]:
        print(f"   {len(buckets['ambiguous'])} ambiguous goal(s) still "
              f"untyped — see the list above.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
