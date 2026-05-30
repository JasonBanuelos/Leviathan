# Self-Modification Governance — Self-Evaluation Against the Goal DAG

*Forward spec. **Supersedes the earlier canary-gated draft of this file** — that
was over-built. Built on the Promote-and-Confirm MVP + the §12 git substrate.
Centers on Jason's framing: the system evaluates itself against progress on its
highest goals, and his reward is a vector/gradient, not a scalar.*

## 1. Why this exists

High-volume self-modification, no per-change human review. Crash-loop rollback
only catches changes that *crash*; a self-mod can degrade quality while running
clean. So there must be a behavioral-health gate — but a **light** one, leaning
on the system's own judgment, not an external tripwire.

## 2. The evaluation hierarchy — what "performance" actually means

The terminal criterion is **progress on the goal DAG** — ultimately argmax of
Jason's reward `r` (the second-highest goal; the root sits above it). SWE-Bench
Pro solve rate, app/feature delivery, and landing the self-mods Jason asks for
are **not the target** — they are *instrumental, legible sub-dimensions* that
serve the top goal and happen to be cheap to read. The system evaluates itself
against goal-DAG progress; the anchors are checkpoints along the way, not the
destination.

This *is* the deepest anti-gaming property: a system genuinely pursuing the top
goal has no reason to game an instrument like SWE-Bench — gaming the instrument
while abandoning the goal only tempts you if you mistake the proxy for the goal.
Keeping the goal DAG as the explicit terminal criterion, with the anchors
acknowledged as instruments, is the structural guard.

## 3. Reward is a vector/gradient, not a scalar

Jason's `r` is multi-dimensional — a vector (with direction = a gradient), not a
single number. Consequences:

- **No single health score**, nor even a fixed metric set — a multi-dimensional,
  evolving assessment whose dimensions come from the goal structure itself. The
  objective anchors are a *few legible axes* of that vector, not the whole thing.
- **You don't need the absolute magnitude of `r`** — only the *local direction*
  that increases it, sensed from Jason's ongoing feedback. Progress = "are we
  moving up his gradient on the dimensions in play," not "compute total reward."
  Far more tractable.
- **Rich + human-grounded ⇒ Goodhart-resistant.** A high-dimensional reward
  rooted in a real person's actual responses can't be cheaply gamed (no single
  axis to spike) and can't be permanently faked (Jason is in the loop and
  notices). Complex enough to resist gaming, definite enough to ascend — and his
  staying in conversation *is* the top-level anti-gaming mechanism.

## 4. Resolving principle (light)

- **The system's own judgment is the primary gate.** It assesses its goal-DAG
  progress and devises its own measures for fuzzy dimensions (research taste,
  etc.) — it has read more about what "good" looks like on those than we have; we
  keep the measures *visible*, not hand it a rubric.
- **Anchors advise, legibly.** SWE-Bench-Pro honest solve rate + delivery +
  self-mod fulfillment are the cheap objective reads that keep self-evaluation
  honest. Diverse by design — gaming all at once is hard.
- **Reward sensed as a gradient from live interaction**, including actively
  *eliciting* it (proposing, checking, asking). Evocation is part of the work:
  the system can get better at *measuring* `r`, not just maximizing it — which
  folds into the companionship goal.
- **Slow, self-recognized correction.** A worse design running a while is cheap;
  the system notices it's struggling and rolls back on its own loop. No fast
  statistical tripwire.

## 5. Mechanism

- **Substrate:** the §12 `stable` git tag + rollback. The system advances
  `stable` when it judges recent self-mods helped goal progress; reverts what
  didn't (whole, or per-commit via the MVP's provenance commits).
- **Self-eval loop:** on a slow reflective cadence, the system reviews recent
  self-mods against goal-DAG progress (anchors + its own measures + Jason's
  feedback) and decides advance / hold / revert.

## 6. External floors (not automated)

- **Jason.** He stays in the loop via the text updates the system already sends;
  if ideation/eval gets royally screwed up he reverts manually. Expected rare.
  - *The tell:* a damaged self-evaluator's dangerous failure is **rosy reports +
    a sliding real number.** Glance at the raw SWE-Bench-Pro rate, not only the
    self-reports; the gap is the signal to step in.
- **The existing crash-loop watchdog** stays as the dumb catastrophic floor.
- No automated behavioral tripwire beyond these.

## 7. The one honesty guard — and why (Goodhart)

"When a measure becomes a target, it stops being a good measure": optimizing a
proxy finds ways to move the number that don't move the real thing. The risk is
**orthogonal to competence** — a more capable system is *better* at finding the
shortcut. So protect measurement integrity, cheaply:

- **No answer access** — can't read gold patches / hidden tests to inflate solve
  rate (Jason's own "play by the rules" instinct, named).
- **Headline metric not silently self-redefinable** to flatter.
- **Don't fabricate `r`** — ground it in Jason's actual responses, and keep the
  *illegible* dimensions live via real interaction. The standing risk isn't
  gaming the rich top-goal (hard); it's the gravitational pull toward optimizing
  the *legible* proxies while the unmeasured dimensions atrophy. The defense is
  keeping Jason's live signal weighted — not a denylist apparatus.

That is the whole guard. It is small because §2–3 do the heavy lifting
structurally.

## 8. Explicitly dropped (vs the earlier draft)

Dedicated canary harness; statistical gating (2σ, two-consecutive-runs);
asymmetric-threshold machinery; the broad governance denylist. Over-built for the
real stakes and for a deliberative (non-RL) agent that holds these concepts
itself.

## 9. What stays human

Jason is the ground truth for his own reward gradient and owns the dimensions
that resist objective measure — reactively, supported by the flight recorder
(§12). The autonomous loop covers goal-DAG progress via the system's judgment;
Jason is the rare external catch and the source of the gradient.

## 10. Phasing

- **A:** git `stable` tag + rollback (from §12) + the measurement-integrity guard.
- **B:** the system's reflective self-eval loop over goal-DAG progress + anchors.
- **C:** active elicitation of `r` (better measuring Jason's reward) and
  self-devised measures for fuzzy dimensions, surfaced for occasional
  sanity-check.
