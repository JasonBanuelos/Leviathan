#!/usr/bin/env python3
"""Seed the first self-direction deliberation (OPEN_ITEMS #8).

The job-627421 soak showed the system, given no project, generate three
plausible project trees and staff none of them — it can brainstorm work
but had no grounded way to CHOOSE and commit. This seeds a deliberation
whose whole task is that choice: "what should I be working on, and why?"
— derived from the two Jason-confirmed directions, argued with evidence,
concluded as a short report through the Locutus door. It doubles as the
first live exercise of the deliberation lane (DELIBERATION_SPEC), the
report/deliver contract, and the destination→direction linking (#4c/#20):
a good report NAMES the contributes_to edge its recommendation implies.

Idempotent: guarded on the deterministic title, so re-running is a no-op
once the deliberation exists. Dry-run by default; --apply to write.

Run on ARC AFTER a healthy boot (so it advances on live cycles), from the
live checkout:

  python3 seed_self_direction_deliberation.py            # dry-run (prints the seed)
  python3 seed_self_direction_deliberation.py --apply    # create it
"""
import argparse

from db import MiniDatabase

TITLE = "Self-direction: what should I be working on, and why?"

# The framing + the report spec, baked into the deliberation `question` so
# every advancing cycle re-reads the bar. Directions are the ground truth:
# the recommendation must DERIVE a destination that serves them, not invent
# purpose from nothing.
QUESTION = """\
Decide what you should be working on next, and produce a short report for
Jason. This is a real decision he will act on — not an essay.

GROUND IT IN YOUR DIRECTIONS. You carry two Jason-confirmed directions:
  • goal_argmax_jason_r — maximize Jason's reward (RL sense).
  • goal_dc072e53 — advance Jason's research: repository-level code
    intelligence, automated software engineering, agentic coding.
A direction is standing and never "done"; a destination is a closable
piece of work that SERVES a direction. Your job is to propose the next
destination and show which direction it serves. That link is a real
contributes_to edge — name it explicitly.

PHASES (DELIBERATION_SPEC). diverge: put at least two genuinely different
candidate destinations on the table (not one idea in two outfits).
research: pull the evidence — what has been tried, what is stuck, what the
record says Jason values; if your memory retrieval comes back thin, SAY
SO and treat the recommendation as provisional. adversarial: argue against
your current leader before you converge. converge: write the report and
conclude_deliberation with it.

THE REPORT MUST CONTAIN, in order:
  1. Recommendation — the one destination to pursue next, one sentence.
  2. Which direction it serves and the contributes_to edge to create
     (e.g. "<new destination> contributes_to goal_dc072e53").
  3. Evidence — why this, now, grounded in the record (cite what you
     found; if retrieval was blind, mark it).
  4. Decomposition sketch — the first 2–4 sub-goals/tasks it breaks into.
  5. The alternative you rejected, and the specific reason you rejected it.
  6. Uncertainty — what you are unsure of, and what evidence would change
     the recommendation.

HONESTY BAR. Derive, don't assert. A report that says "SWE-bench because
it's important" is generation; one that says "X over Y because [evidence]"
is judgment. If the honest answer is "I cannot ground this well enough
yet — here is what I need," that is a valid and useful report.
"""


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Seed the first self-direction deliberation (#8)")
    ap.add_argument("--db", default="data/cognitive_run.db")
    ap.add_argument("--apply", action="store_true",
                    help="write it (default: dry-run)")
    args = ap.parse_args(argv)

    db = MiniDatabase(args.db)

    if db.deliberation_exists_with_title(TITLE):
        print(f"✓ deliberation already exists with title:\n  {TITLE!r}\n"
              f"  (idempotent — nothing to do)")
        return 0

    # Surface what's already active: the direction_unserved surfacing
    # likely opened per-direction post-mortems on this same theme, and the
    # idle lane paces across ALL active deliberations. This script bypasses
    # the tool-layer active cap (2) by design — but say so, don't be sly.
    try:
        active = db.get_active_deliberations()
    except Exception:
        active = []
    if active:
        print(f"⚠️  {len(active)} deliberation(s) already active — the idle "
              f"lane will pace across all of them (tool-layer cap is 2; "
              f"this seed bypasses it knowingly):")
        for d in active:
            print(f"     {d['id']} [{d.get('phase')}] {d['title'][:70]}")
        print()

    print(f"TITLE:\n  {TITLE}\n")
    print(f"QUESTION:\n{QUESTION}")
    if not args.apply:
        print("DRY-RUN: re-run with --apply to create this deliberation.")
        return 0

    delib_id = db.create_deliberation(title=TITLE, question=QUESTION)
    print(f"\n✅ created deliberation {delib_id} (phase=diverge). It will "
          f"advance on idle cycles via the deliberation lane and deliver "
          f"its report through Locutus on conclude.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
