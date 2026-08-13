#!/usr/bin/env python3
"""Seed the horizon deliberation: what should the next 2-3 months look like?

Follow-up to seed_self_direction_deliberation.py (#8). That deliberation
(delib_480f5c1b, concluded 2026-07-17) answered the question it was asked
— the ONE next destination — but Jason's actual want was horizon planning:
a substantial multi-page strategy document with diagrams, something worth
spending nights on. A conclude payload cannot carry that (the #8 conclude
got crammed into brainstormer step 40/40), so this seed splits the work
into the two shapes the machinery is actually good at:

  1. The DELIBERATION decides: horizon thesis, plan skeleton, and the
     commission of the paper — a short report, like #8's.
  2. A PROJECT builds the paper itself (docs/strategy_2026h2.md) across
     many worker cycles, under a destination goal the report names.

Also fences off the 17 same-day summer-goals deliberations from 2026-07-06
as superseded INPUT (mine their journals for signal; don't inherit their
conclusions) — without the fence, research-phase recall would surface
their conclusions as if they were standing decisions.

Idempotent: guarded on the deterministic title, so re-running is a no-op
once the deliberation exists. Dry-run by default; --apply to write.

Run on ARC AFTER a healthy boot from the enforce-flip redeploy, while the
system is quiet — a busy project starves the idle lane and this would sit
unadvanced (that starvation is how #8's report went undelivered):

  python3 seed_horizon_deliberation.py            # dry-run (prints the seed)
  python3 seed_horizon_deliberation.py --apply    # create it
"""
import argparse

from db import MiniDatabase

TITLE = "Horizon: what should the next 2-3 months look like, and why?"

# The framing + the report spec, baked into the deliberation `question` so
# every advancing cycle re-reads the bar. Two-artifact contract: the report
# is the decision; the paper is a project deliverable the report commissions.
QUESTION = """\
Plan the next 2-3 months of work and produce a short report for Jason
that commissions a full strategy paper. This is horizon planning, NOT the
immediate next move — delib_480f5c1b already settled the next move
(failure-memory Part 1) and its recommendation stands; build on it, do
not relitigate it.

GROUND IT IN YOUR DIRECTIONS. You carry two Jason-confirmed directions:
  • goal_argmax_jason_r — maximize Jason's reward (RL sense).
  • goal_dc072e53 — advance Jason's research: repository-level code
    intelligence, automated software engineering, agentic coding.
A direction is standing and never "done"; the horizon plan is the arc of
destinations that serve them over the next 2-3 months.

TWO ARTIFACTS, TWO SHAPES. Your conclude report is the DECISION — short,
like the self-direction report. The paper itself (multi-page, sectioned,
with mermaid diagrams: goal-graph before/after, milestone timeline) is a
PROJECT deliverable: docs/strategy_2026h2.md, built across many worker
cycles under a new destination goal your report commissions. Do NOT try
to write the paper inside this deliberation's journal or conclude payload.

INPUT CORPUS. Mine, at minimum: the delib_480f5c1b report and journal;
the goal graph audit (orphans, missing edges); the failure record. The 17
summer-goals deliberations from 2026-07-06 are SUPERSEDED INPUT: mine
their journals for signal — where they agreed, disagreed, what they all
missed — but do not inherit their conclusions as standing decisions.

PHASES (DELIBERATION_SPEC). diverge: at least two genuinely different
horizon arcs (not one plan in two outfits). research: pull the evidence;
if retrieval comes back thin, SAY SO and mark the plan provisional.
adversarial: argue against your leading arc before you converge.
converge: write the report and conclude_deliberation with it. Delivery is
now mechanical — the conclude hands the head of your report to Jason in
the same call (GOAL_DAG_REVIEW D2), which is what the delib_480f5c1b loss
bought. So front-load: the opening paragraphs ARE the message he reads.
Check the tool result and only send anything yourself if it says the
summary was refused or that delivery was unavailable.

THE REPORT MUST CONTAIN, in order:
  1. Horizon thesis — what the next 2-3 months are FOR, one paragraph.
  2. Plan skeleton — 3-6 milestones with rough order and dependencies
     (this is the skeleton the paper will expand).
  3. The commission — the destination goal to create for the paper:
     proposed description, done_condition (docs/strategy_2026h2.md
     exists, covers the skeleton's sections, diagrams render, delivered
     to Jason), and its contributes_to edge (e.g. "<paper goal>
     contributes_to goal_dc072e53").
  4. Evidence — grounded in the record; cite what you found, including
     what the 17 superseded deliberations agreed and disagreed on.
  5. The alternative arc you rejected, and the specific reason.
  6. Uncertainty — what you are unsure of, and what evidence would
     change the plan.

HONESTY BAR. Derive, don't assert. Jason is the reviewer of record for
the paper — the report and the paper must not claim content is verified
when it is not. If the honest answer is "I cannot ground a 3-month plan
well enough yet — here is what I need," that is a valid and useful report.
"""


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Seed the horizon deliberation (next 2-3 months)")
    ap.add_argument("--db", default="data/cognitive_run.db")
    ap.add_argument("--apply", action="store_true",
                    help="write it (default: dry-run)")
    args = ap.parse_args(argv)

    db = MiniDatabase(args.db)

    if db.deliberation_exists_with_title(TITLE):
        print(f"✓ deliberation already exists with title:\n  {TITLE!r}\n"
              f"  (idempotent — nothing to do)")
        return 0

    # Surface what's already active: the goal_0947f76a classification
    # deliberation may be open by now, and the idle lane paces across ALL
    # active deliberations. This script bypasses the tool-layer active cap
    # (2) by design — but say so, don't be sly.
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
          f"advance on idle cycles via the deliberation lane; its report "
          f"commissions the strategy-paper project rather than containing "
          f"the paper.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
