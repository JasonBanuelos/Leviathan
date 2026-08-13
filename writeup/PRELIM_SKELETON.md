# Prelim / dissertation skeleton — working draft

*Created 2026-08-12 (OPEN_ITEMS #28). This is the scaffold, not the
document: thesis statement, chapter map, what already exists vs. what
must be produced, and the open questions that belong in front of a
committee rather than being guessed at here.*

*Deliberately named `writeup/`, not `dissertation/` — the same material
serves a paper, a dissertation, or a hiring portfolio, and the choice
between those does not have to be made to start.*

⚠️ **Unverified:** exact prelim format, page limits, committee
composition, and timing are program-specific and were not checked when
this was drafted. Confirm against the department handbook before
treating the structure below as a target.

---

## 1. Thesis

> **Research judgment can be partially *constructed* rather than
> scaled** — externalized into process, persistent memory, and
> adversarial structure — such that a substantially weaker model, given
> time, approaches the decision quality of a stronger model working in a
> single pass. **Grounding is the enabling condition:** accumulation
> over long horizons amplifies error as readily as insight, so a system
> that cannot be stopped from believing its own claims gets worse with
> persistence, not better.

Why it's a thesis and not a system description:

- It takes a position **against** the prevailing framing. The frontier
  labs' account (Anthropic, *When AI builds itself*, 2026-06) treats the
  human-held remainder — deciding which problems matter, which results
  to trust, when an approach is dead — as a **capability** gap that
  closes as models improve. This thesis proposes it is *partly* an
  **architecture** gap, closable with a weak model plus structure.
- It is falsifiable, and the negative result is publishable: if
  persistence does not move decision quality, that bounds the
  substitution and is worth knowing.
- Both halves are load-bearing. Grounding without persistence is a
  reliability paper; persistence without grounding is an unfalsifiable
  accumulation story. The pairing is the contribution.

**Framing to avoid:** "I built an autonomous agent." The system is the
*instrument*, not the result.

---

## 2. Chapter map

Marked **[HAVE]** where material exists in-repo, **[NEW]** where it must
be produced. In prelim terms, HAVE ≈ preliminary results, NEW ≈ proposed
work.

| # | Chapter | Source | Status |
|---|---|---|---|
| 1 | Introduction + thesis | §1 above | **[NEW]**, short |
| 2 | Background: long-horizon agents, memory systems, research taste / RSI, AI-for-science | literature | **[NEW]** — the real gap |
| 3 | The system as method (architecture as instrument, not contribution) | README, specs | **[HAVE]** ~assembly |
| 4 | Failure taxonomy: how autonomous agents silence their own sensors | GROUNDING_AUDIT (F1–F10), STAGE_1_FAILURE_AUDIT, incident logs | **[HAVE]** |
| 5 | Grounding: the five laws + the actuator-inventory audit method | GROUNDING_SPEC, GROUNDING_AUDIT | **[HAVE]** |
| 6 | Deliberation as constructed taste | DELIBERATION_SPEC, #8 as first live result | **[HAVE]** partial — needs framing against ch. 2 |
| 7 | Longitudinal field record + the warn→enforce deployment methodology | OPEN_ITEMS done-log (dated), job logs | **[HAVE]** |
| 8 | **The controlled comparison** | — | **[NEW]** — see §3 |
| 9 | What generalizes vs. what was K2.6 plumbing | OPEN_ITEMS #27 | **[HAVE]** once #27 runs |
| 10 | Limits + conclusion | §4 below | **[NEW]**, short |

**The favorable position worth noticing:** chapters 3–7 and 9 are
already collected. Most students propose nearly everything at prelim;
here the proposed work is essentially **chapter 8 plus the literature
review**.

---

## 3. Chapter 8 — the experiment (the only substantially new work)

The thesis claims persistence substitutes for capability in *judgment*.
Nothing in the existing record isolates that claim, because the system
has only ever run in one configuration.

**Design sketch** — hold the decision task constant, vary configuration:

| Arm | Configuration | Role |
|---|---|---|
| A | Weak model, single pass | baseline |
| B | Weak model, **best-of-N single-pass sampling**, token budget matched to C | **the confound control** |
| C | Weak model + persistent deliberation machinery (phased, journaled, adversarial) | treatment |
| D | Frontier model, single pass | ceiling |

**Arm B is the arm that makes this a real experiment.** The first
question any committee will ask is "is it persistence, or is it just
more compute?" Without a token-matched sampling control, the result is
uninterpretable. Design the budget accounting before running anything.

**Open methodological question — the measurement, which is genuinely
unsolved here and belongs in front of the committee:**
- Existing agentic benchmarks (Frontier-Bench, GDPval-AA) score *task
  execution*, not judgment. GDPval-AA's long-horizon, multi-session,
  error-recovery shape is the closest available fit but still measures
  the wrong construct for this thesis.
- Candidate measures: blind expert rating of proposed next steps;
  agreement with decisions later borne out; held-out prediction of
  which of several approaches succeeded.
- **A neglected in-house asset:** the done-log records decisions *and*
  their later revisions and corrections, dated. That is a natural
  retrospective dataset for "was this decision borne out?" — weaker than
  a designed experiment, but real, and already collected.

---

## 4. Limits, stated before anyone asks

- **n = 1 system, single operator.** Claim a field taxonomy and a
  method; never claim effect sizes from the observational record.
- **Experimenter in the loop.** Jason steered throughout. Any claim
  about the machinery's judgment must isolate it from his — the single
  most serious threat to validity, and the reason ch. 8 cannot be run
  with a human in the loop.
- **Capability confound.** Arms A/C vs. D differ in more than raw
  capability; scope conclusions to the substitution question.
- **Selection in the incident record.** Incidents were investigated
  because they were noticed. Absence of a failure class is not evidence
  of its absence.

---

## 5. What only Jason decides

1. Does the thesis in §1 hold as the center of gravity, or is it still
   off-target? Everything below it depends on this.
2. Committee, timing, and whether the prelim is proposal-shaped or
   exam-shaped in this program.
3. Which venue the paper version targets, if any — this changes ch. 2's
   depth substantially and nothing else.

## 6. Dependencies

- **#12** — archive the 618486 log. It is figure-1 material for ch. 4
  and currently exists only where it was uploaded from. Blocking.
- **#27** — the scale-fragile / scale-invariant sort produces ch. 9.
- **#28** — this file is that item's deliverable.
