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

Report-only by default. Nothing is modified without --apply.

Usage:
  python3 backfill_goal_kind.py                          # report (dry-run)
  python3 backfill_goal_kind.py --db data/cognitive_run.db
  python3 backfill_goal_kind.py --apply                  # write rule-classified
  python3 backfill_goal_kind.py --set-kind goal_x --kind direction --apply
"""
import argparse
import sys

from db import MiniDatabase, MIGRATION_DEFAULT_GOAL_ID
from seed_meta_goals import SEEDED_IDS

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
    """Write rule_kind for the confirmed/seeded/declared buckets. Only ever
    fills NULL (idempotent; never overwrites a set kind). Returns rows
    written."""
    written = 0
    with db._get_connection() as conn:
        for bucket in ("confirmed", "seeded", "declared"):
            for g in buckets[bucket]:
                cur = conn.execute(
                    "UPDATE goals SET kind = ?, updated_at = CURRENT_TIMESTAMP "
                    "WHERE id = ? AND kind IS NULL",
                    (g["rule_kind"], g["id"]),
                )
                if cur.rowcount:
                    written += 1
                    print(f"✅ {g['id']} kind=NULL -> '{g['rule_kind']}' "
                          f"({g['provenance']})")
        conn.commit()
    return written


def set_kind(db: MiniDatabase, gid: str, kind: str, apply: bool) -> int:
    """One-off typing of a single goal after human judgment. Refuses to
    overwrite an already-set kind — correcting a set kind is a design
    conversation, not a CLI flag."""
    g = db.get_goal(gid)
    if g is None:
        print(f"❌ no goal with id {gid}")
        return 1
    print(f"goal {g['id']}: status={g['status']} kind={g.get('kind')} "
          f"priority={g.get('priority')}")
    print(f"  {(g.get('description') or '')[:160]!r}")
    if g.get("kind"):
        print(f"❌ refusing: kind is already '{g['kind']}' — this tool only "
              f"fills NULL")
        return 1
    if not apply:
        print(f"DRY-RUN: would set kind='{kind}' "
              f"(re-run with --apply to write)")
        return 0
    with db._get_connection() as conn:
        conn.execute(
            "UPDATE goals SET kind = ?, updated_at = CURRENT_TIMESTAMP "
            "WHERE id = ? AND kind IS NULL",
            (kind, gid),
        )
        conn.commit()
    print(f"✅ {gid} kind=NULL -> '{kind}'")
    if kind == "direction":
        print("   (standing stalled/orphan flags on this goal clear on the "
              "next consolidator pass; the served/not-served lane takes over)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default="data/cognitive_run.db",
                    help="path to the cognitive DB (default: data/cognitive_run.db)")
    ap.add_argument("--set-kind", metavar="GOAL_ID",
                    help="type ONE goal by hand (pairs with --kind)")
    ap.add_argument("--kind", choices=("destination", "direction"),
                    help="the kind for --set-kind")
    ap.add_argument("--apply", action="store_true",
                    help="actually perform the writes (dry-run without it)")
    args = ap.parse_args()

    db = MiniDatabase(args.db)

    if args.set_kind:
        if not args.kind:
            print("❌ --set-kind requires --kind destination|direction")
            return 1
        return set_kind(db, args.set_kind, args.kind, args.apply)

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
            print(f"    → python3 backfill_goal_kind.py --set-kind {g['id']} "
                  f"--kind <destination|direction> --apply")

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
        print("   Standing stalled/orphan flags on newly-typed directions "
              "clear on the next consolidator pass; the served/not-served "
              "lane takes over.")
    if buckets["ambiguous"]:
        print(f"   {len(buckets['ambiguous'])} ambiguous goal(s) still "
              f"untyped — see the list above.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
