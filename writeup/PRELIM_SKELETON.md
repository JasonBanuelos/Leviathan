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

*Revised 2026-08-12 to carry both of Jason's claims on one spine.*

> An agent system's effective capability can be extended along two axes
> the underlying model does not supply — **time** (persistence,
> accumulated deliberation) and **organization** (hierarchical
> decomposition with disciplined context routing). **Both axes amplify
> error as readily as insight**, so **grounding is the enabling
> condition for either**: a system that cannot be stopped from believing
> its own claims gets worse as it runs longer and worse as it delegates
> wider, not better.

The two axes, stated separately:

- **A1 — time / constructed taste.** Research judgment can be partially
  *constructed* rather than scaled — externalized into process,
  persistent memory, and adversarial structure — such that a
  substantially weaker model, given time, approaches the decision
  quality of a stronger model in a single pass.
- **A2 — organization / scalable agent-of-agents.** Problems of
  increasing scale can be tackled by a hierarchy that routes goals down
  and results up, passing *appropriate* context at each level, while
  maintaining not merely coherent but well-planned behavior as depth
  and breadth grow.

**Why they are one thesis and not two.** Both substitute structure for
raw capability, and both are bounded by the same thing: whether the
system can tell when it is wrong.

⚠️ **Correction, 2026-08-12 (read the paper, not the summary).** An
earlier draft of this file claimed error amplification was "the
measured central obstacle" on the organization axis, citing 17.2× /
4.4× from Kim et al., *Towards a Science of Scaling Agent Systems*
(arXiv 2512.08296v3). Those trace-level numbers are real —
single-agent 1.0, centralized 4.4, hybrid 5.1, decentralized 7.8,
independent 17.2 — but **the paper's own regression finds error
amplification is not a significant predictor of performance once other
coordination metrics are controlled** (𝛽̂ = 0.014, *p* = 0.658). The
authors attribute architecture differences to efficiency and overhead
"rather than error propagation per se." The configuration count is
**260**, not 180. Do not build the thesis on the headline number; it is
a striking figure the authors themselves decline to treat as the
mechanism. *(This is the project's own failure mode committed against
itself: a number that made a good story, made load-bearing before it
was checked.)*

The honest version of the unification: both axes buy capability the
model doesn't have, and both are only productive if claims can be
falsified as they accumulate — across time on A1, across delegation
levels on A2. This project's taxonomy names both mechanisms from a live
deployment: **phantom actuators** (intent that never actuates — the
hierarchy's coherence failure) and the 618486 shape (fake completions
accumulating until they read as history — the temporal one). Chapters
4–5 supply a **mechanism-level** account and actuator-side gates, where
the literature is architectural and statistical.

### 1b. What the literature does to these claims

**A1 is in better shape than expected.** Kim et al.'s most robust
finding is a **capability ceiling** (𝛽 = −0.236, *p* = 0.004,
surviving cluster-robust inference): tasks where the single-agent
baseline already exceeds ~45% see *negative* returns from added agents,
and MAS gains are substantially larger for weaker base models, where
architecture "may compensate for single-agent limitations." That is
A1's direction, measured by someone else. And Anthropic's own hedge is
an opening: they state it is "genuinely unclear whether today's
training methods and architectures could unlock" research taste — an
architecture-side answer is exactly what A1 proposes.

**A2 as stated is in trouble, and this must be confronted head-on.**
Across 260 configurations the mean MAS improvement is **−0.3%** (95% CI
−58.7% to +77.2%). Multi-agent variants *universally* degrade on tasks
requiring sequential constraint satisfaction (−39% to −70%); tool-heavy
tasks pay a coordination tax (𝛽 = −0.096, *p* = 0.002); on SWE-bench
every MAS architecture underperforms single-agent. Leviathan's work is
sequential *and* tool-heavy. A committee that knows this paper will
open with it.

Two defensible responses, both requiring explicit argument rather than
assumption:
1. **Different construct.** Their MAS is *parallel fan-out on one task
   under a fixed token budget*; the measured cost is budget
   fragmentation. This system is *sequential decomposition with
   persistent state between levels and across episodes* — not the same
   thing, and not covered by their configurations. Say so plainly and
   defend it; do not let it pass as obvious.
2. **This architecture is already on the favorable side of their own
   findings.** It is centralized (single orchestrator, single-active-
   project invariant) and carries validation bottlenecks (reviewer
   probe floor, done-gate, F4 context gate) — precisely the properties
   they credit with containing error propagation. That convergence is
   worth stating: the design arrived independently at their
   recommendation.

**The gap to occupy, in their own words.** Kim et al.'s limitations
section: current agentic benchmarks "do not yet include **long-horizon
temporal dependencies or real-world feedback loops**." The most rigorous
scaling study of agent systems to date explicitly stops where A1
begins. That sentence is the strongest single justification for this
work's existence and belongs in the introduction.

⚠️ **Scope discipline:** do not write "arbitrary scale." It is
unfalsifiable and a committee will attack it. Bound the claim — e.g.
coherence properties that hold as decomposition depth increases across
the observed range, with the failure modes that appear at each level.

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
| 2 | Background — see §2b for the starting bibliography | literature | **[NEW]** — the real gap |
| 3 | The system as method (architecture as instrument, not contribution) | README, specs | **[HAVE]** ~assembly |
| 4 | Failure taxonomy: how autonomous agents silence their own sensors | GROUNDING_AUDIT (F1–F10), STAGE_1_FAILURE_AUDIT, incident logs | **[HAVE]** |
| 5 | Grounding: the five laws + the actuator-inventory audit method | GROUNDING_SPEC, GROUNDING_AUDIT | **[HAVE]** |
| 6 | Deliberation as constructed taste | DELIBERATION_SPEC, #8 as first live result | **[HAVE]** partial — needs framing against ch. 2 |
| 7 | Longitudinal field record + the warn→enforce deployment methodology | OPEN_ITEMS done-log (dated), job logs | **[HAVE]** |
| 8 | **The controlled comparison** | — | **[NEW]** — see §3 |
| 9 | What generalizes vs. what was K2.6 plumbing | ENGINEERING_PRACTICE §11 (#27, done 2026-09-24) | **[HAVE]** — the table and the three-class sort; needs #55's post-swap numbers to be empirical |
| 10 | **Self-modification under governance** (the capstone) | SELF_MOD_GOVERNANCE_SPEC, PROMOTE_CONFIRM_MVP_SPEC, promotion.py — see §3b | **[NEW]** — needs a semester of live data |
| 11 | Limits + conclusion | §4 below | **[NEW]**, short |

**The favorable position worth noticing:** chapters 3–7 and 9 are
already collected. Most students propose nearly everything at prelim;
here the proposed work is **chapters 8 and 10 plus the literature
review**.

### 2b. Starting bibliography

**READ IN FULL (2026-08-12) — safe to cite:**
- **Kim et al., *Towards a Science of Scaling Agent Systems*, arXiv
  2512.08296v3** (Google Research + Google DeepMind + MIT; v3 dated
  2026-04-08). 260 configurations, 6 agentic benchmarks, 5 architectures
  (single-agent; independent / centralized / decentralized / hybrid
  multi-agent), 3 LLM families, standardized tools/prompts/**matched
  total token budgets**. Mixed-effects regression, cross-validated
  R²=0.373 (0.413 with a task-grounded capability metric); picks the
  best architecture for 87% of held-out configurations. Findings:
  capability ceiling (𝛽=−0.236, *p*=0.004, most robust); tool–
  coordination trade-off (𝛽=−0.096, *p*=0.002); trace-level error
  amplification 1.0 / 4.4 / 5.1 / 7.8 / 17.2 by architecture **but not
  significant in regression** (*p*=0.658); mean MAS effect −0.3%, range
  +80.8% (decomposable finance) to −70.0% (sequential planning);
  decomposability, not complexity, is the discriminator. **The single
  most important citation** — it is simultaneously the strongest threat
  to A2, empirical support for A1's direction, and the methodological
  template for chapter 8 (token-matched controlled configurations is
  exactly the design ch. 8 needs).
- **Anthropic, *When AI builds itself* (Favaro & Clark, 2026-06).**
  "The doing vs. the deciding." Research taste — which problems matter,
  which results to trust, when an approach is a dead end — as the
  human-held remainder. Contains an explicit *"What if we're wrong?"*
  section: they concede it is "genuinely unclear whether today's
  training methods and architectures could unlock that capacity," and
  argue that even absent research taste, compounding acceleration
  follows from humans steering more work each. **This is the paper A1
  argues with, and that concession is the door A1 walks through.**
  Also carries first-person researcher quotes about displacement and
  lost human collaboration that are worth citing in a discussion
  section, not just the metrics.
- **Wang, Rosenberg, Michelini, Smith, Tran, Nyst, Malhotra, Zhou,
  Chen, Brennan, Neubig, *The OpenHands Software Agent SDK*, arXiv
  2511.03690v2, MLSys 2026** (read in full 2026-09-10). The systems
  counterpart to this work, and the only *production* reference
  architecture in this bibliography: event-sourced state with
  deterministic replay, immutable component config, opt-in sandboxing,
  four-package split. Empirics: 61% fewer system-attributable failures
  vs. V0 over a 15-day parallel rollout; sub-ms persist latency, <20 ms
  crash recovery over 39,870 events; 14 models across five SE
  benchmarks. **Three passages carry weight here.** §7 records
  considering "a traditional database-backed model" and rejecting it
  for storage coupling and replayability — the named alternative to
  this system's substrate, and the source of the two hardest questions
  a systems-minded committee member will ask. §4.6's condenser (drop
  events, insert model-written summaries) is a production instance of
  the model-mediated composition medium §2d argues against. And their
  Limitations concede that "coordination mechanisms for multi-agent
  collaboration require further design," which supports A2's framing.
  Horizon framing to contrast in the intro: they describe the frontier
  as "hours-long async execution." Full treatment in
  `writeup/RELATED_SYSTEMS.md`.

**Unverified — search summaries only, read before citing:**
- Google DeepMind et al., *From AGI to ASI* (2026-06, arXiv). ASI via a
  collective of coordinating specialized agents dividing cognitive
  labor — the "corporation of agents" framing.
- Google DeepMind, *Distributional AGI Safety* (2026). Capability
  emerging from coordinated networks of specialized sub-AGI systems with
  differential access to tools, memory, resources.
- Anthropic engineering, *How we built our multi-agent research system*.
  Orchestrator–worker: lead agent + 3–5 parallel subagents + separate
  citation pass; reported 90.2% over single-agent on breadth-first
  tasks. Closest published cousin to this architecture — **and the
  sharpest contrast**: their horizon is one query, this one is months.
- *A Taxonomy of Hierarchical Multi-Agent Systems* (arXiv 2508.12683).
  Design patterns / coordination mechanisms; use to place this system's
  lane structure in existing vocabulary rather than inventing terms.
- DeepMind, delegation-rules study (2026-02) — agent-to-agent delegation
  norms.

**Still to find:** AI-for-science research-lifecycle benchmarks (an
"Act As a Real Researcher" suite surfaced in search and looks
directly on-topic).

**Deployed platforms, not papers (added 2026-09-10).** The industrial
comparison — what shipped agent products mean by "always-on," and why
that question lands on A1 rather than A2 — lives in
`writeup/RELATED_SYSTEMS.md`, opened with OpenHands / Agent Canvas and
sourced from their docs, blog and MLSys paper read in full. Its §9
holds a reusable paragraph for the introduction; §4 states the
database-vs-event-sourcing tradeoff in their own words; §9 lists what
is still unchecked. **§8c is the one to read first:** four claims
retracted there in a day — the warn→enforce ramp (§6.1), cross-session
queryable memory (§7b, LangGraph ships a store shared across threads),
accumulation across scheduled runs (§7c, its crons bind to a persistent
thread), and untriggered dispatch itself (§8b, Claude Code's self-paced
`/loop` picks its own cadence and works a lane ladder). What survives is
a **conjunction**, not any single property: dispatch chosen from a
durable structure of standing objectives, over an unbounded horizon,
across a process expected to die and be resubmitted. A1's persistence
axis rests on that conjunction, so state it whole — every component of
it now demonstrably exists somewhere in shipped tooling.

### 2c. A2's competitive landscape (background scan, 2026-08-13)

⚠️ **Verification status is the headline.** The scan ran from a sandbox
whose egress proxy blocks **arxiv.org, aclanthology.org, openreview.net,
semanticscholar.org, research.google, anthropic.com, huggingface.co,
neurips.cc** — only github.com was reachable among source hosts. Almost
everything below is **search-snippet-level** and must be re-verified
from primary sources before it enters any document. Jason has open
egress; downloading these is a cheap, high-value task.

**Finding: "multi-agent as context-scaling" is NOT a novel claim.** It
is a four-year lineage with a 2026 theory paper. A2's novelty must move.

**READ IN FULL 2026-08-13 (Jason supplied PDFs) — safe to cite:**

- **Xu, Zhu, Wang, Wang, Athiwaratkun, Wang, Zou, Zhang, *When Does
  Divide and Conquer Work for Long Context LLM? A Noise Decomposition
  Framework*, arXiv 2506.16411v2, ICLR 2026** (UChicago / Together AI /
  Duke / Google DeepMind / Stanford). Decomposes long-context failure
  into **task noise** (cross-chunk dependence), **model noise**
  (confusion growing with context size), and **aggregator noise**
  (imperfect integration of partial results). *Proposition 3.1 (The
  D&C Advantage)*: if the strong model's loss grows super-linearly in
  input length T while per-chunk error stays bounded, D&C loss is O(T)
  and a critical threshold T₀ exists beyond which D&C strictly wins —
  hence a weaker chunked system surpassing GPT-4o single-shot on large
  inputs. Operating condition (§N.3): **"short, structured worker
  outputs (small L_agg)"** plus moderate cross-chunk synergy. Evaluated
  on six single-session, read-only comprehension tasks (KV retrieval,
  math find, summarization, dialogue character inference, QA ±choices)
  built on InfiniteBench / LongBench-V2. **The most important paper for
  A2 — but as the analytical vocabulary, not the rival. See §2d.**
- **Zhang, Sun, Chen, Pfister, Zhang, Arik, *Chain-of-Agents*, arXiv
  2406.02818, NeurIPS 2024.** Two stages: worker agents read
  consecutive chunks and **communicate sequentially, each passing a
  message to the next**; a manager then synthesizes the chain's evidence
  into the answer. The composition medium is a message chain between
  model calls.
- **Liu, Wan, Li, Yan, Huang, Liu, *Scaling External Knowledge Input
  Beyond Context Windows of LLMs via Multi-Agent Collaboration*
  (ExtAgents), arXiv 2505.21471v2, ACL 2026** (Tsinghua / AIR /
  Alibaba). Confirms the negative result directly: existing SOTA
  multi-agent systems "fail to consistently improve task performance
  with scaled external knowledge input, and even degrade performance
  compared to truncated input." Diagnoses **knowledge synchronization**
  — agents comprehending distributed context and producing condensed
  hand-offs — as a core orchestration bottleneck; fixes it with global
  synchronization and scales to 1024k tokens. Also contributes
  ∞Bench+.
- *LongAgent*, arXiv 2402.11550 (2024-02) — the claim is the title.
  Snippet-level only; cite after checking.
- *LLM×MapReduce* (2410.09342, ACL 2025); *Divide and Conquer via
  Multi-Agent Question-driven Collaboration* (2505.20625).
- Shared-store variants closest to this system's DB substrate:
  *Blackboard System* (2510.01285); *AgentFugue* (2605.24486), whose
  "shared reasoning hub" already draws the scaling-out-is-not-just-more-
  compute distinction; *HMARS* (2606.28349).
- Distinguish from **single-agent** memory management, which is a
  different family and won't carry novelty: MemGPT/Letta (2310.08560),
  RAPTOR, Context-Folding (2510.11967), ACON (2510.00615).

**The motivation survives (this was the risk).** In-context degradation
still binds well below advertised windows. **NoLiMa** (Modarressi et
al., ICML 2025, arXiv 2502.05167 — *results table verified from the
repo*) defines "effective length" as the longest context retaining ≥85%
of base score: GPT-4.1 base 97.0 → **effective 16K**; GPT-4o 99.3 →
**8K**; Claude 3.5 Sonnet 87.6 → **4K**; Llama 3.3 70B and Gemini 1.5
Pro → **2K**. Chroma's *Context Rot* (2025-07, 18 models, snippet only)
reports onset far below limits, ~300–400K for 1M-window models.

**The gap that is actually open (verified).** No controlled study of
multi-agent context-scaling over **days/weeks/months of accumulated
project state**. The RUC-NLPIR *Awesome-Long-Horizon-Agents* survey
(verified) defines H1 intra-context (minutes) / H2 cross-context
(hours–days) / H3 cross-task streams, and states that papers at the
days-to-weeks horizon "remain limited." Existing memory benchmarks
(LongMemEval, DynamicMem, AMA-Bench) evaluate **single-agent recall**,
not multi-agent decomposition.

**Reframe — the competitor is the precedent.** 2506.16411 shows
weak-model-plus-decomposition beating strong-model-single-shot **for
information processing**. A1 claims the analogous substitution **for
judgment**, over horizons nobody in this literature has tested. So the
paper that removes A2's novelty simultaneously *legitimises A1's shape*:
the substitution is established in one domain; this work extends it to a
harder one. Cite it as precedent, not as a rival.

**Consequence for the thesis.** A2's defensible residue is a
**conjunction**, not the general claim: persistent-database composition
substrate **+** multi-session accumulated state **+** code/system
corpora rather than document QA. That is narrower than "arbitrary
scale" and is another argument for A1 as the thesis with A2 as a
supporting contribution.

### 2d. Where A2's contribution actually sits (after reading, 2026-08-13)

State the contribution **inside Xu et al.'s vocabulary**, not against
it. Adopting a competitor's framework to locate your own delta is the
strongest available move: it demonstrates command of the theory and
makes the difference legible in one sentence.

**The observation.** In all three read papers the composition medium is
**model-mediated**: a sequential message chain between workers plus a
synthesizing manager (Chain-of-Agents), a global synchronization step
(ExtAgents), or an aggregator model call (Xu et al.). Xu et al. name
**aggregator noise** as one of three irreducible error terms, and their
stated operating condition is that worker outputs be *short and
structured* so L_agg stays small. ExtAgents independently diagnoses the
same thing — hand-off comprehension — as the bottleneck that makes
existing systems degrade past 128k.

**The claim.** This system's composition medium is a **schema'd
persistent store**, not a model call. Worker output is structured *by
construction* (`memory_entries` with category/tags/goal_id; `tasks`
with `result_summary` + `reviewer_verdict`; deliberation journals with
typed `delta_kind`), and downstream stages **query** it rather than
re-comprehending a condensed blob. That is a direct attack on the
L_agg term the theory names as fundamental — bounded by schema instead
of by a summarizer's fidelity. Nobody in this literature tests it,
because none of these systems has a durable store; they all
re-comprehend.

**It also changes the T.** Xu et al.'s Proposition 3.1 is asymptotic in
input length within a single session. Here T accumulates **across
sessions, over months**. The proposition has never been instantiated
where T grows by accretion rather than by prompt size.

**And it may dissolve their task-noise term rather than pay it.**
Cross-chunk dependence is costly precisely because chunks are processed
in isolation and cannot see one another. Random-access reads against a
shared store are not chunking — they are externalized working memory,
arguably a fourth architecture their taxonomy does not contain.

⚠️ **The corresponding risk, stated honestly.** Xu et al.'s theory
predicts D&C *fails* when cross-chunk dependence is high — and this
system's workload (build → test → review → fix) is about as
dependence-heavy as it gets. The theory forecasts trouble. Two honest
outcomes: either the store measurably changes the task-noise term
(a positive result, and the interesting one), or it does not and this
work reports the boundary (a negative result worth publishing). Chapter
8 should be designed so that **both outcomes are informative**, which
is also the surest defense against a committee that has read this
paper.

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

**Proposed arm E, from #27 (2026-09-24) — Jason's call, not adopted.**
*Strong model + the same machinery as C.* As written, A1 is a
gap-closing claim: C approaches D. Each release narrows the gap it
measures, so the result dates (ENGINEERING_PRACTICE §11, "What this does
to the thesis"). E separates the two readings of a positive C-vs-A
result:
- **E ≈ D** — the machinery *substitutes* for capability. The claim is
  real but it retires as models improve.
- **E > D** — the machinery *adds* to capability (lift). The claim
  holds across generations, which is the version worth a thesis.

Cost: the machinery's token bill at the strong model's prices. ARC's
three families are a cheap weak/strong pair if their spread turns out
wide enough to measure; that is unchecked. Bears on §5 item 1.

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

### 3b. Chapter 10 — self-modification under governance (the capstone)

**Why it belongs, and not as a side feature.** A1 as written claims
persistence substitutes for capability through *accumulation* — the
system knows more, so it decides better. Self-modification is the
stronger form: the system changes its own decision **procedure** —
prompts, gates, code. That is the recursive version of the time axis,
and it is the thing *When AI builds itself* is actually about. This
project has a **governed, deployed** instance of it: promote-and-confirm
with quoted-vs-real validation, a promotion ledger, git as the durable
record, behavioral-health-gated rollback, and a human confirmation gate.

**The strongest claim available here.** Self-modification is where the
grounding work stops being prudent and becomes *necessary*. A system
that silences its own error sensors, given the ability to edit itself,
edits away the sensors — that is 618486's actuator logic one level up,
applied to the machinery instead of to a goal. So: **the precondition
for safe recursive self-improvement is that the system cannot edit away
its own oversight**, and this work offers a concrete mechanism plus live
failure data about why it is needed. That is a better contribution than
the context-scaling claim §2c retired, and it sits squarely in the
scale-invariant bucket — it gets *more* necessary as models improve.

⚠️ **Honest status as of 2026-08-13: zero successful promotions.** The
machinery is built and governed; it has never landed a change. So today
this is a **design contribution**, not an empirical one, and it must be
described that way. Overselling this is the single easiest thing to get
caught on in a defense — a committee member asking "how many times has
it actually modified itself?" must not get a hedge.

**What converts it to empirical** (the semester's work): N successful
governed promotions, with the record of what the gates caught versus
what got through, and at least one *refused* self-modification. The
first move is **diagnostic, not constructive** — find out why nothing
has promoted yet. The machinery existing and never firing is itself a
finding, and the cause may be small (a gate that never opens, a path
that errors silently, a confirm step nothing reaches). It is blocked
behind the enforce deploy like everything else.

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

0. **Ask the advisor what she actually wants.** Working belief as of
   2026-08-12 is "mostly a number bump on appropriate benchmarks,
   possibly even more relaxed than that" — explicitly a *guess*. This
   plan is currently anchored on an unverified model of the person who
   signs off on it, which is the project's own Law 1 violated in the
   other direction: the requirement is being **authored** rather than
   observed. One conversation resolves it, and the answer materially
   reorders everything here.
   - If she does mainly want benchmark movement, **chapter 8 becomes the
     spine** and chapters 3–7 become its supporting record — a very
     different allocation of effort than this document currently
     implies, and a much shorter path.
   - Worth naming honestly: a benchmark bump alone is not a thesis.
     It may nonetheless be a sufficient *degree requirement*. Those are
     different bars and this plan should not confuse them.
1. Does the thesis in §1 hold as the center of gravity, or is it still
   off-target? Everything below it depends on this.
2. Committee, timing, and whether the prelim is proposal-shaped or
   exam-shaped in this program.
3. Which venue the paper version targets, if any — this changes ch. 2's
   depth substantially and nothing else.

## 6. Dependencies

- **#12** — archive the 618486 log. It is figure-1 material for ch. 4
  and currently exists only where it was uploaded from. Blocking.
- **#27** — done 2026-09-24 (ENGINEERING_PRACTICE §11); produces ch. 9.
  **#55** (the first post-swap readings) turns it from a sort into data.
- **#28** — this file is that item's deliverable.
- **#29** — land the first governed self-modification. Produces ch. 10,
  and is the semester's north star. Blocked behind the enforce deploy.
  Note the sequencing: chapters 3–7 can be assembled *while* the system
  runs, so the writeup and the self-mod work interleave rather than
  compete for the same weeks.
