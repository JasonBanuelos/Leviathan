#!/usr/bin/env python3
"""Seed the 2026-08-22 self-direction deliberation.

Why a new script rather than seed_self_direction_deliberation.py: that one
is guarded on its exact title and a deliberation with that title already
concluded on 2026-07-16, so it correctly no-ops. The guard is deliberate
anti-churn (§55 saw one question churn ~9x) and is not something to route
around — but today's question is materially different, so it earns its own
title:

  * the system now HAS resume_goal (afabb91). In July it could not have
    acted on any answer that involved reopening parked work.
  * the choice is concrete rather than open-ended: 23 specific paused
    destinations, listed, with priorities.
  * Part 1 of the failure-memory build actually shipped today, which
    changes what "next" means.

This deliberation also exists to unblock a deadlock: with no active root,
no drift-flagged destination and no active deliberation, run_cognitive's
idle branch (line ~901) sleeps without ever invoking the brainstormer. An
active deliberation opens the deliberation lane, which is currently the
only way to give the system a cycle in which to think about what to do.

Idempotent on title, same as its predecessor.

Usage:
  python3 seed_reopen_deliberation.py            # dry-run
  python3 seed_reopen_deliberation.py --apply    # write it
"""
import argparse
import sys

from db import MiniDatabase

TITLE = "Self-direction 2026-08-22: which paused work to reopen, and why?"

QUESTION = """\
Decide what to work on next and produce a short report for Jason. This is a
real decision he will act on — not an essay. He has said explicitly that he
wants to see what you pick.

YOUR SITUATION RIGHT NOW. You have one active direction (goal_dc072e53 —
advance Jason's research: repository-level code intelligence, automated
software engineering, agentic coding) and NO active destinations. 23
destinations sit paused. Until today you had no way to reopen them: the
goal lifecycle was a one-way ratchet — pause_goal existed, nothing could
undo it. That is fixed. You now have resume_goal(goal_id, reason), and it
takes destinations only; directions remain Jason's to aim.

So the question is not abstract. Query the paused set —

  SELECT id, kind, priority, status, description FROM goals
   WHERE status='paused' AND kind='destination' ORDER BY priority DESC;

— and choose. There is deliberately NO cap on how many you may resume.
Choosing everything is the same abdication as choosing nothing.

WHAT CHANGED TODAY, which your record may not yet reflect: Part 1 of the
failure-memory build (goal_d7dec3bd) actually shipped — db.
append_failure_to_scratchpad plus four capture sites in handler.py and the
reviewer-fail path in run_cognitive.py are live, and the failures and traps
tables exist. Verify that before you plan around it; do not take this
paragraph's word for it.

GROUND IT IN THE DIRECTION. A direction is standing and never "done"; a
destination is a closable piece of work that SERVES one. Show which
direction your choice serves and name the contributes_to edge.

PHASES (DELIBERATION_SPEC). diverge: at least two genuinely different
candidates (not one idea in two outfits) — and "resume an existing paused
destination" and "create a new one" are both legitimate candidates. Note
that creating a new goal when a paused one already covers the work is how
duplicate structure gets built. research: pull the evidence — what was
tried, what is stuck, what the record says Jason values; if retrieval comes
back thin, SAY SO and mark the recommendation provisional. adversarial:
argue against your leader before converging. converge: write the report and
conclude_deliberation with it.

THE REPORT MUST CONTAIN, in order:
  1. Recommendation — which goal(s) to resume or create, one sentence.
  2. The direction served and the contributes_to edge involved.
  3. Evidence — why this, now, grounded in the record. Cite what you found;
     if retrieval was blind, mark it.
  4. Decomposition sketch — the first 2-4 sub-goals or tasks.
  5. The alternative you rejected and the specific reason.
  6. Uncertainty — what you are unsure of, and what evidence would change
     your mind.

THEN ACT. Unlike July's version of this question, you can execute your own
recommendation: resume_goal the destination you chose, with the reason.
Concluding with a recommendation you were able to enact and did not is a
worse outcome than a smaller recommendation you carried out.

HONESTY BAR. Derive, don't assert. "SWE-bench because it's important" is
generation; "X over Y because [evidence]" is judgment. If the honest answer
is "I cannot ground this well enough yet — here is what I need", that is a
valid and useful report.
"""


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Seed the 2026-08-22 self-direction deliberation")
    ap.add_argument("--db", default="data/cognitive_run.db")
    ap.add_argument("--apply", action="store_true",
                    help="write it (default: dry-run)")
    args = ap.parse_args(argv)

    db = MiniDatabase(args.db)

    if db.deliberation_exists_with_title(TITLE):
        print(f"✓ deliberation already exists with title:\n  {TITLE!r}\n"
              f"  nothing to do (idempotent).")
        return 0

    active = [d for d in db.get_deliberations() if d.get("status") == "active"] \
        if hasattr(db, "get_deliberations") else []
    if active:
        print(f"⚠️  {len(active)} deliberation(s) already active — the idle "
              f"lane paces across ALL of them, so each advances slower:")
        for d in active:
            print(f"     {d['id']} [{d.get('phase')}] {d['title'][:70]}")

    paused = db._get_connection
    with paused() as conn:
        rows = conn.execute(
            "SELECT id, priority, substr(description,1,54) d FROM goals "
            "WHERE status='paused' AND kind='destination' "
            "ORDER BY priority DESC LIMIT 8").fetchall()
    print(f"\nPaused destinations it will be choosing among "
          f"(top {len(rows)}):")
    for r in rows:
        print(f"   {r['id']}  pri={r['priority']}  {r['d']}")

    print(f"\nTITLE:\n  {TITLE}\n")
    print(f"QUESTION:\n{QUESTION}")

    if not args.apply:
        print("DRY-RUN — re-run with --apply to write it.")
        return 0

    delib_id = db.create_deliberation(title=TITLE, question=QUESTION)
    print(f"✅ created deliberation {delib_id}")
    print("   The idle lane will pick it up and advance it a phase per "
          "cycle. Watch for ▶️  [RESUME_GOAL] if it acts on its own "
          "recommendation.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
