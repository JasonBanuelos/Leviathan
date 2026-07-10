#!/usr/bin/env python3
"""Retroactive done-sweep (GROUNDING deploy tool).

The done-gate (GROUNDING Part 1) only guards FUTURE 'done' transitions;
nothing re-examines closes that happened before it existed. Run 618486
walked an entire subtree (goal_11bdd6e5 + five parts) to 'done' with
nothing built. This script runs verify_goal_completion over every done
goal in the DB and reports the ones whose 'done' has no grounding — the
retroactive gate sweep — plus every recorded ungrounded let-through
(verified=0 closes made under force/warn/off).

Report-only by default. Nothing is modified without --reset-goal + --apply.

Usage:
  python3 sweep_ungrounded_done.py                      # report (default DB)
  python3 sweep_ungrounded_done.py --db data/cognitive_run.db
  python3 sweep_ungrounded_done.py --reset-goal goal_11bdd6e5 --to paused --apply

Deploy note (§58): the known-phantom subtree from run 618486 is
goal_11bdd6e5 and its five parts (d7dec3bd, 46e0f96a, 826cc2ff, b042b18f,
0a4f27b7). Jason had paused the traps work himself (mem_bc7dd2ca), so
'paused' — not 'active' — is the honest status for that subtree.
"""
import argparse
import json
import sys

from db import MiniDatabase

KNOWN_PHANTOM_SUBTREE = (
    "goal_11bdd6e5", "goal_d7dec3bd", "goal_46e0f96a",
    "goal_826cc2ff", "goal_b042b18f", "goal_0a4f27b7",
)


def sweep(db: MiniDatabase) -> list[dict]:
    """Return one record per done goal whose close does not verify now,
    or whose stored close was recorded as ungrounded (verified=0)."""
    with db._get_connection() as conn:
        done_goals = [dict(r) for r in conn.execute(
            "SELECT * FROM goals WHERE status = 'done' ORDER BY updated_at"
        ).fetchall()]

    findings = []
    for g in done_goals:
        verdict = db.verify_goal_completion(g["id"])
        stored_verified = bool(g.get("verified"))
        if verdict["ok"] and stored_verified:
            continue
        evidence = {}
        try:
            evidence = json.loads(g.get("completion_evidence") or "{}")
        except Exception:
            pass
        findings.append({
            "goal_id": g["id"],
            "description": (g.get("description") or "")[:120],
            "kind": g.get("kind"),
            "decomposition_status": g.get("decomposition_status"),
            "stored_verified": stored_verified,
            "ungrounded_note": evidence.get("ungrounded"),
            "would_verify_now": verdict["ok"],
            "reason": verdict["reason"],
            "known_618486_phantom": g["id"] in KNOWN_PHANTOM_SUBTREE,
        })
    return findings


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default="data/cognitive_run.db",
                    help="path to the cognitive DB (default: data/cognitive_run.db)")
    ap.add_argument("--reset-goal", metavar="GOAL_ID",
                    help="reset ONE goal's status out of 'done'")
    ap.add_argument("--to", choices=("paused", "active"), default="paused",
                    help="target status for --reset-goal (default: paused; "
                         "use paused for work Jason has on hold)")
    ap.add_argument("--apply", action="store_true",
                    help="actually perform the --reset-goal write "
                         "(dry-run without it)")
    args = ap.parse_args()

    db = MiniDatabase(args.db)

    if args.reset_goal:
        g = db.get_goal(args.reset_goal)
        if g is None:
            print(f"❌ no goal with id {args.reset_goal}")
            return 1
        print(f"goal {g['id']}: status={g['status']} kind={g.get('kind')} "
              f"verified={g.get('verified')} "
              f"decomposition_status={g.get('decomposition_status')}")
        print(f"  {g.get('description', '')[:160]}")
        if g["status"] != "done":
            print("  (not 'done' — nothing to reset)")
            return 0
        if not args.apply:
            print(f"DRY-RUN: would set status='{args.to}' "
                  f"(re-run with --apply to write)")
            return 0
        # Non-'done' transitions are ungated by design; this is the same
        # call the pause_goal tool makes.
        db.update_goal_status(g["id"], args.to)
        print(f"✅ {g['id']} status='done' -> '{args.to}'")
        if g.get("decomposition_status") == "satisfied":
            sig = db._goal_deliverable_signal(g["id"])
            if sig["total_child_goals"] == 0 and sig["total_tasks"] == 0:
                print(f"  ⚠️  decomposition_status='satisfied' with no children "
                      f"— consider clearing it: the claim has no evidence")
        return 0

    findings = sweep(db)
    if not findings:
        print("✅ Sweep clean: every done goal verifies and was recorded "
              "verified.")
        return 0

    print(f"Found {len(findings)} done goal(s) with ungrounded or "
          f"unverifiable closes:\n")
    for f in findings:
        tag = " [618486 PHANTOM]" if f["known_618486_phantom"] else ""
        now = "would verify now" if f["would_verify_now"] else "NO grounding now"
        print(f"- {f['goal_id']}{tag}: {f['description']}")
        print(f"    kind={f['kind']} stored_verified={f['stored_verified']} "
              f"decomposition_status={f['decomposition_status']}")
        print(f"    {now}: {f['reason']}")
        if f["ungrounded_note"]:
            print(f"    let-through note: {f['ungrounded_note']}")
    print(
        "\nNext step per goal: if the work was legitimately done elsewhere, "
        "leave it (or attach evidence); if it is a phantom completion, "
        "reset it — python3 sweep_ungrounded_done.py --reset-goal <id> "
        "--to paused --apply (paused for Jason-held work, active for work "
        "that should resume)."
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())
