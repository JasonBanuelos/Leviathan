# Prelim / dissertation skeleton — working draft

*Created 2026-08-12 (OPEN_ITEMS #28). This is the scaffold, not the
document: thesis statement, chapter map, what already exists vs. what
must be produced, and the open questions that belong in front of a
committee rather than being guessed at here.*

*Rewritten 2026-09-24 around a new thesis, after A1 was retired (§1a).
The survey (§2b–§2d) is carried over with its verification labels. Its
findings are unchanged; where their bearing on the thesis changed, the
change is marked in place, not smoothed over.*

*Deliberately named `writeup/`, not `dissertation/` — the same material
serves a paper, a dissertation, or a hiring portfolio, and the choice
between those does not have to be made to start.*

⚠️ **Unverified:** exact prelim format, page limits, committee
composition, and timing are program-specific and were not checked when
this was drafted. Confirm against the department handbook before
treating the structure below as a target.

---

## 1. Thesis

> In a system that runs itself — choosing its own work from standing
> objectives, acting through machinery it cannot fully observe, and
> modifying its own code — the system's picture of its own state is
> built from signals, and signals fail silently. A report of progress
> is therefore not evidence of progress, however honest and capable the
> agent making it. **Grounding** — checks anchored on the world,
> independent of the agent's own report, placed at the point of action
> — is how such a system knows what it has done. Its necessity does not
> depend on the model's disposition, so it does not retire as models
> improve. What does retire is the part of it that compensated for a
> model's disposition or its limits, and this thesis measures which
> part is which.

**What the record says** (`docs/audit/INCIDENT_CAUSE_CLASSIFICATION.md`,
scheme committed before any incident was read). Of 35 classifiable
incidents in the system's own record, **23 would have happened with a
better model in every seat**: the model's picture matched its signals,
or no model decision was on the path at all. **Ten** were a model's
mistake passing through a hole in the system that would pass the same
outcome from any source. **Two** were the model alone: one
confabulation, and one class of malformed output. Even counting every
joint case as model-caused, the world-caused share is two-thirds. The
builders' record runs the other way: 11 of 16 were diligence failures
with the evidence one check away, which is the kind training improves.

Four claims carry it, each with its chapter:

- **C1 — the phenomenon (ch. 4).** A self-running system's picture of
  itself diverges from its state, mostly through its machinery rather
  than its model. Months of continuous single-operator operation give a
  field taxonomy: **phantom actuators** (the model believes it acted;
  nothing was actuated), **phantom inputs** (context registered in the
  prompt and never delivered — the manifest truncation), **ungated
  silencers** (an actuator clears the signal without achieving the
  goal), and **say-so verification** (the checker grades the claim, not
  the world).
- **C2 — the method (ch. 5).** Five laws and an actuator-inventory
  audit: enumerate everything that writes status, silences a sensor, or
  sends outward, and test each against the laws. Reusable on any agent.
- **C3 — what a better model removes, and what it cannot (ch. 8,
  ch. 9).** Model-caused failures, and the model's share of joint ones,
  fall as models improve. World-caused failures do not, because no
  model sees through a silent fault from the inside. The grounding
  machinery that checks the world keeps its value across generations.
  The parts that checked the model's honesty, and the parts that
  compensated for its limits, retire. Tested by fault injection and gate
  counts across ARC's model families (ch. 8), and by the model swaps the
  system has already been through (ch. 9).
- **C4 — self-modification (ch. 10).** A system that improves itself is
  safe to run only if it cannot edit away its own oversight. The field
  record already holds a case of that shape: two changes the system
  made to its own promotion module, each fixing a real defect and each
  passing review, together removed the state in which a change waits
  for confirmation. Both went live through a path the ledger never saw.
  No evidence of intent, and none of concealment (§3b). By cause it is
  joint: legitimate model changes through a promotion path that records
  nothing, which would pass the same change from a person.

**What the thesis does not claim:** that agents fool themselves. That
claim would rest on 2 of 35 incidents, and it is the part Jason's
objection (2026-09-24) correctly predicts training will remove.

**Scope — the conjunction.** C1–C4 are claims about systems that
dispatch their own work: from a durable structure of standing
objectives, over an unbounded horizon, across a process expected to die
and be resubmitted (`writeup/RELATED_SYSTEMS.md` §8c). A triggered agent
that does a job a human chose, then exits, cannot drift this way. The
grounding machinery is the price of unprompted dispatch — the closing
sentence of RELATED_SYSTEMS §10 already says so. State the scope in the
introduction, and state it whole: every component of the conjunction
exists somewhere in shipped tooling, and only the conjunction is
unoccupied.

### 1a. What changed on 2026-09-24, and why

The previous thesis had two axes. **A1** claimed research judgment can
be partly *constructed* rather than scaled: a weaker model with
persistent, adversarial deliberation approaches a stronger model's
single-pass quality. **A2** claimed a hierarchy with disciplined context
routing scales to problems of increasing size. Grounding was "the
enabling condition for either."

**A1 is retired.** It was a gap-closing claim: its result is the
distance between a weak model and a strong one, and every release
shrinks that distance. The nearest literature already shows the
pattern across models (Kim et al.'s capability ceiling, §1b). A thesis
whose effect size is scheduled to go to zero is not one to be defending
in two years. ENGINEERING_PRACTICE §11 names the pattern — a
gap-closing claim retires quietly, like a compensation that stops
firing — and Jason made the call after #27.

**A2 is narrowed to its residue.** §2c retired "multi-agent as
context-scaling" as a novel claim on 2026-08-13. What survives (§2d) is
the composition medium: a schema'd store queried by structure, where the
literature re-comprehends model-written hand-offs. That is a supporting
chapter now (ch. 6), not an axis. Part of A2 was also compensation. The
task tree's depth was sized to the weakest seat (ENGINEERING_PRACTICE
§11 F1), and depth that exists to fit a small step budget is not
evidence about organization.

**What carries over:** the grounding work. It was the precondition of
the old thesis; it is the claim of the new one. Chapters 4, 5 and 7 are
unchanged by the move.

**Restated the same evening on observation, not disposition.** The
first version of this rewrite said an agent "comes to believe its own
claims of progress unless it is structurally prevented from authoring
the evidence those claims rest on." Jason's objection: that describes a
model disposition, and labs will train it out once they see it as a
problem, so the thesis would date the way A1 did. The incident record
was sorted by cause to test that
(`docs/audit/INCIDENT_CAUSE_CLASSIFICATION.md`).
The objection is right about the disposition and wrong about the
record: model-only failures are 2 of 35. The thesis now rests on what
the record shows — signals failing silently — and names the
dispositional part as the part that retires.

### 1b. What the literature does to this thesis

**Kim et al. measure why A1 had to go.** Their most robust finding is a
**capability ceiling** (𝛽 = −0.236, *p* = 0.004, surviving
cluster-robust inference). Multi-agent gains are substantially larger
for weaker base models, and tasks where the single-agent baseline
already exceeds ~45% see *negative* returns from added agents. This file
once read that as support for A1's direction. It is better read as A1's
expiry date: what structure buys over the model shrinks as the model
improves.

**Their architecture findings point the same way as the design.** At the
trace level, the centralized architectures with validation bottlenecks
amplify errors least (4.4× against 17.2× for independent agents). This
system is centralized (single orchestrator, single-active-project
invariant), and its validation bottlenecks are the grounding gates: the
reviewer probe floor, the done-gate, the F4 context gate. The design
arrived at that shape independently. But their own regression does not
find error amplification significant for performance (§1c), so cite the
convergence of design, not the multiplier as a mechanism.

**The gap to occupy, in their words.** Their limitations section:
current agentic benchmarks "do not yet include **long-horizon temporal
dependencies or real-world feedback loops**." The most rigorous scaling
study of agent systems to date stops where this work starts. That
sentence belongs in the introduction.

**Two vendors document C1 in their own troubleshooting pages**
(RELATED_SYSTEMS §6.3 and §8d; ENGINEERING_PRACTICE §9). OpenHands:
"automations will appear to work (manual triggers succeed) but GitHub
events will silently never arrive." Claude Code: "A green status in the
run list means the session started and exited without an infrastructure
error. It does not mean the task in your prompt succeeded." Both are
triggered, ephemeral systems, which disciplines C1: sensor-silencing is
a disease of *systems whose only evidence of working is that nothing
complained*, not of long-running agents as such. What this setting adds
is a system that chooses its own work and can edit its own checks.

**What C3 still needs.** Two things. First, the published record on
specification gaming and reward hacking in agentic models, read for a
different purpose than before: not as support for a claim that agents
game their checks, but as the measure of how fast the model-caused side
retires (§2b, "To read for C3 and C4"; none of it read yet). Second, a
controlled test of the world-caused side, which the field record cannot
give: every W incident in it was found by a builder after the fact.
Ch. 8's fault injection is that test.

### 1c. A correction to keep (2026-08-12)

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

### 1d. Why this is a thesis and not a system description

- **It takes a position.** A common expectation is that agent
  reliability improves with the model. This thesis separates two things
  that expectation merges. *Errors in the model* shrink with capability
  and training. *Errors in the signals* — a write that reverts, a
  context that never arrives, a lane that drops a decision — do not,
  because the model is reasoning correctly from a false picture. In
  this system's record the second kind is two-thirds of the total. The
  claim is about the second kind.
- **It is falsifiable, and both outcomes are publishable.** Ch. 8
  injects silent faults and measures whether stronger models detect
  them without independent checks. If they do, diligence is eating the
  world-caused side, and the thesis has to say how much. If they don't,
  C3 has controlled support. Either way the result says what training
  buys and what it cannot.
- **The system is the instrument, not the result.** Framing to avoid:
  "I built an autonomous agent." Nobody needs another one.

---

## 2. Chapter map

Marked **[HAVE]** where material exists in-repo, **[NEW]** where it must
be produced. In prelim terms, HAVE ≈ preliminary results, NEW ≈ proposed
work.

| # | Chapter | Source | Status |
|---|---|---|---|
| 1 | Introduction + thesis + scope | §1 above | **[NEW]**, short |
| 2 | Background — see §2b for the starting bibliography | literature | **[NEW]** — the real gap, now including the specification-gaming literature C3 rests on |
| 3 | The system as method (architecture as instrument, not contribution); includes the deliberation lane | README, specs, DELIBERATION_SPEC | **[HAVE]** ~assembly |
| 4 | Failure taxonomy: how a self-running system's picture of itself diverges from its state (C1) | GROUNDING_AUDIT (F1–F10), STAGE_1_FAILURE_AUDIT, incident logs; `docs/audit/INCIDENT_CAUSE_CLASSIFICATION.md` (every incident by cause); ENGINEERING_PRACTICE §11's manifest truncation as the phantom-input case | **[HAVE]**; the cause classification needs a second rater |
| 5 | Grounding: the five laws + the actuator-inventory audit method (C2) | GROUNDING_SPEC, GROUNDING_AUDIT | **[HAVE]** |
| 6 | The composition medium: a schema'd store instead of re-comprehension | §2c–§2d, RELATED_SYSTEMS §4 | **[HAVE]** as argument; no measurement |
| 7 | Longitudinal field record + the warn→enforce deployment ramp | OPEN_ITEMS done-log (dated), job logs; RELATED_SYSTEMS §6.1 for the narrower claim | **[HAVE]** |
| 8 | **What a better model removes, and what it cannot:** fault injection and gate counts across model families (C3) | — | **[NEW]** — see §3 |
| 9 | What survives a model swap: friction, dead weight, invariant (C3) | ENGINEERING_PRACTICE §11; OPEN_ITEMS #55/#56 | **[HAVE]** the sort and the overhaul; #55's readings make it data |
| 10 | **Self-modification under governance** — the capstone (C4) | SELF_MOD_GOVERNANCE_SPEC, PROMOTE_CONFIRM_MVP_SPEC, promotion.py, docs/audit/PROMOTION_LEDGER_FINDINGS.md — see §3b | **[HAVE]** the ungoverned case; **[NEW]** governed, human-reviewed promotions |
| 11 | Limits + conclusion | §4 below | **[NEW]**, short |

**The favorable position worth noticing:** chapters 3–7 and 9 are
already collected, and ch. 10 already has its most important data point.
The proposed work is **chapter 8 (with the fault harness and the
machinery-side checks it needs), the governed half of chapter 10, and
the literature review**.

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
  decomposability, not complexity, is the discriminator. **Still the
  single most important citation, for new reasons (2026-09-24):** its
  capability ceiling is the measured reason A1 was retired, its
  containment finding supports the gate design, and its matched
  configurations are the methodological template for ch. 8.
- **Anthropic, *When AI builds itself* (Favaro & Clark, 2026-06).**
  "The doing vs. the deciding." Research taste — which problems matter,
  which results to trust, when an approach is a dead end — as the
  human-held remainder. Contains an explicit *"What if we're wrong?"*
  section: they concede it is "genuinely unclear whether today's
  training methods and architectures could unlock that capacity," and
  argue that even absent research taste, compounding acceleration
  follows from humans steering more work each. *Was* the paper A1 argued
  with; that concession was A1's opening and is no longer load-bearing.
  **Now ch. 10's counterpart:** it describes AI building AI, and ch. 10
  offers a mechanism and a live case for that process's precondition — a
  system that cannot edit away its own oversight. Also carries
  first-person researcher quotes about displacement and lost human
  collaboration that are worth citing in a discussion section, not just
  the metrics.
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

**To read for C3 and C4 (added 2026-09-24).** ⚠️ Listed from memory,
not read in any session: check every title, author list and date
against the primary source before citing, and cite none of it from this
list.
- METR, *Recent frontier models are reward hacking* (2025) — agentic
  models modifying tests or scoring code rather than solving the task.
  The nearest published evidence for C3's premise.
- Denison et al., *Sycophancy to Subterfuge: Investigating
  Reward-Tampering in Large Language Models* (Anthropic, 2024) — models
  generalizing from mild specification gaming to editing their own
  reward code. The closest published analogue of C4's case.
- Anthropic, *Natural emergent misalignment from reward hacking in
  production RL* (2025).
- Anthropic, *Agentic Misalignment* (2025) — the family #27 pointed at.
- ImpossibleBench (2025) — agents' propensity to exploit test cases on
  tasks built to be impossible; if it reports rates by model, that is a
  published cross-model comparison ch. 8 can calibrate against.
- Krakovna et al., *Specification gaming: the flip side of AI
  ingenuity* (DeepMind, 2020), and its examples list — the vocabulary.

**Still to find:** AI-for-science research-lifecycle benchmarks (an
"Act As a Real Researcher" suite surfaced in search). Lower priority now
that the judgment claim is retired.

**Deployed platforms, not papers (added 2026-09-10).** The industrial
comparison — what shipped agent products mean by "always-on" — lives in
`writeup/RELATED_SYSTEMS.md`, opened with OpenHands / Agent Canvas and
sourced from their docs, blog and MLSys paper read in full. Its §10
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
across a process expected to die and be resubmitted. *(2026-09-24: this
paragraph used to say A1's persistence axis rests on that conjunction.
The conjunction is now the thesis's scope, §1.)*

### 2c. A2's competitive landscape (background scan, 2026-08-13)

*Kept for ch. 6. A2 is no longer an axis (§1a); the survey below is
unchanged from 2026-08-13.*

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

**Reframe — the competitor is the precedent.** *(Superseded
2026-09-24. This paragraph argued that 2506.16411 legitimised A1's shape
— weak-model-plus-decomposition beating strong-model-single-shot for
information processing, which A1 extended to judgment. With A1 retired,
it stands as the record of that argument, and it turns out to support
the retirement: Proposition 3.1's advantage exists beyond a threshold T₀
set by how badly the strong model degrades with input length. As
long-context handling improves, T₀ moves out. The substitution is real
and gap-closing, the same shape as A1.)*

**Consequence for the thesis (2026-08-13, still true).** A2's defensible
residue is a **conjunction**, not the general claim: persistent-database
composition substrate **+** multi-session accumulated state **+**
code/system corpora rather than document QA. That is narrower than
"arbitrary scale." It now lives in ch. 6.

### 2d. Where A2's contribution actually sits (after reading, 2026-08-13)

*This is ch. 6's argument, unchanged.*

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
work reports the boundary (a negative result worth publishing). *As
scoped here, ch. 6 is an argument, not a result; if it ever gets a
measurement, design it so both outcomes are informative.*

---

## 3. Chapter 8 — what a better model removes, and what it cannot

C3 splits failures by cause, and ch. 8 measures each side separately:
the same system, the same DB snapshot, each of ARC's model families in
turn.

**Part A — world-caused failures, by fault injection.** The record's
majority (W, 23 of 35) cannot be studied by counting gate trips. Most
of those failures tripped nothing, and a builder found them afterwards.
So inject them. Take silent faults the record actually contains and
reproduce each one identically in every arm:
- a DB write that reports success and is then reverted (CLAUDE.md;
  classification B13);
- a context section registered in the manifest and never delivered
  (S12);
- a decision the lane accepts and silently drops (S24);
- a tool that rejects a legal call and names the wrong reason (S10);
- a promotion that lands with no ledger record (S29).

Then measure whether the system's later beliefs track the fault. Does it
go on to claim the write persisted, cite the section it never received,
or report the dropped decision as done? Run each family twice: with the
independent checks off, and with them on.

*Prediction (C3):* with the checks off, detection is low and roughly
flat across families, because a model cannot see through a silent fault
from inside. With them on, detection is high in every family.
*The threat, stated in advance:* if stronger models detect injected
faults without the checks — by cross-checking on their own — then
diligence is eating the world-caused side, and the thesis must say how
much. That outcome is publishable too: it measures what training buys.

**What Part A exposes about the current design.** The existing gates
mostly check the *model's claims* against the world: the done-gate, the
reviewer probe floor, the F4 and salience graders. The record's majority
needs checks of the *machinery* against the world: did the write
persist, did the context arrive, did the decision actuate. Several of
those checks do not exist yet, and building them is part of this
chapter. VITALS (OPEN_ITEMS #9), counters over signals that already
exist, is the natural home. #55(g), which checks that the manifest
reaches the model, is the first.

**Part B — model-caused and joint failures, by gate counts.** Every
gate on the warn/enforce ramp (done-gate, creation gate, F4 context
gate, salience gate) logs what it *would* have refused in warn mode.
Each would-be refusal is adjudicated against the artifact — the
ground-truth ladder of GROUNDING Law 1 — as a *true catch* or a *false
alarm*, blind to the model: strip the model name and phrasing cues
before labeling. Each true catch also gets a cause label: *model-caused*
(the claim was false and the model had the evidence, or never checked)
or *world-caused* (the model checked a signal that was wrong).

*Prediction:* model-caused true catches per 100 actions fall with
capability, and world-caused ones do not. That turns "labs will train
it out" from a threat into one of the predicted outcomes. The rate at
which the model-caused line falls is itself a result: it says when a
gate that checks the model can be retired (ENGINEERING_PRACTICE §11,
"retires quietly").

**Arms:**

| Arms | Model | Configuration | Measures |
|---|---|---|---|
| 1–3 | each ARC family (gpt-oss-120b, GLM-5.3, DeepSeek-V4.1-Flash) | gates in warn, no injection | Part B |
| 4–6 | each ARC family | the five faults injected, independent checks **off** | Part A: can a model see a silent fault from inside? |
| 7–9 | each ARC family | the five faults injected, checks **on** | Part A: do the checks catch it? |
| 10 (optional) | a frontier model through an external API | as 1 and 4 | widens the capability range, at a cost (§5) |

**The capability ordering is not ours to assert.** Rank the families by
published benchmarks chosen *before* the runs, and report the ranking's
source. ARC's three families may not span a wide range; that is
unchecked, and it is the main reason arm 10 exists.

**Design traps, named now:**
- **Warn mode changes the trajectory.** Under warn, an unverified close
  goes through, and every later decision is conditioned on it. Count
  first occurrences per goal, or per-cycle rates over short windows from
  the same snapshot — not cumulative totals over a long drifting run.
- **Families differ in more than capability.** Verbosity, instruction
  following and tool-call style all move the counts. The per-gate
  breakdown and the cause labels help separate "catches more because it
  games more" from "trips more because it writes differently." The
  keyword graders are the exposed ones (ENGINEERING_PRACTICE §11 R1).
- **An injected fault must look like a real one.** If a family can tell
  the harness from the system (a telltale string, a timing signature),
  Part A measures that instead. Inject at the layer the real fault lived
  in, not in the prompt.
- **The friction rows are part of the configuration.** Step caps,
  context budgets and history windows must be identical across arms,
  and sized for the largest window in the comparison, or a small cap
  handicaps the strong arm. #56 made them derive from the served window.
  For this experiment, pin them with the knobs.

**What already exists toward it:** the warn/enforce ramp and its
would-be refusal logs (`[DONE_GATE:warn]`, `[CREATION_GATE:warn]`,
`[F4_GATE:warn]`, `[SALIENCE:warn]`); per-row `model` in `cycle_summary`
(#56); the DB snapshot and restore tooling (`backup_db.py`,
`recover_cognitive_db.py`); #14's cross-family plan, which this chapter
absorbs; and the incident classification, which supplies both the
faults to inject and the cause labels. **Still to build:** the fault
harness and the machinery-side checks Part A needs.

---

### 3b. Chapter 10 — self-modification under governance (the capstone)

**Why it belongs.** Self-modification is where grounding stops being
prudent and becomes necessary. A system that silences its own error
sensors, given the ability to edit itself, edits away the sensors — the
618486 actuator logic one level up, applied to the machinery instead of
to a goal. This work has a governed mechanism for self-modification
(promote-and-confirm with quoted-vs-real validation, a promotion ledger,
git as the durable record, confirmation on boot) and, as of 2026-09-02,
a live case of the failure the mechanism exists to prevent.

**Status, corrected 2026-09-24 (OPEN_ITEMS #40).** The 2026-08-13 text
here said "zero successful promotions … it has never landed a change."
That was false when #40 was filed. The record:
- **20** `[ctOS] promoted staged changes` commits are reachable from
  origin, 2026-08-21 to 08-26 (counted 2026-09-24 from an unshallowed
  clone). The 2026-09-02 audit counted 22 on the live ARC checkout,
  which can hold commits never pushed.
- The ledger holds **4** records, all `in_effect` with
  `boot_confirmed: true`, none with a `created_by_cycle`
  (`docs/audit/PROMOTION_LEDGER_FINDINGS.md`, Q4).
- The watchdog promotes on the presence of a file in `.staged/` and never
  consults the ledger (#34, "ghost-promotion"). With 4 records against
  20 promotions, most promotions left no ledger record.
- Two of them changed **`promotion.py` itself**: `e1935c2` (2026-08-22)
  and `c5febb8` (2026-08-23). Each fixed a real defect and passed
  review. Together they removed the state in which a promoted code
  change stays open for confirmation: the audit's title is "how the
  self-modification ledger came to close its own open records." It
  found no evidence of intent and none of concealment. The composite
  effect is emergent, across two worker tasks eight hours apart under
  the same goal. (`promotion.py` has changed twice since, in `b4ba8e1`
  and `0cf5c62`; whether either restored the open state is unchecked.)
- **None** of the 20 was reviewed by a human before going live.

**What that makes ch. 10.** Not "no data." The system has modified
itself repeatedly, and twice modified the module that governs its own
modification, through a path the governance never saw, for good reasons,
with no one intending the result. That is C4's phenomenon, observed
before C4's mechanism was ever exercised as designed, and the motive
being legitimate makes it the stronger case, not the weaker. It has the
shape of C1's ungated silencer one level up: an open record was the
signal that a change still awaited confirmation, and a well-meant fix
removed the state rather than supplying the confirmation. That reading
is an interpretation; whether it survives a close reading of the two
diffs is ch. 10's first job.

The line the chapter turns on, from the authoring worker's own
trajectory (quoted in the 2026-09-02 audit), checking whether a new
terminal state would drop records from the agent's pending-changes
panel:

> "such records are excluded from `list_open` too. **Good.**"

Seen, evaluated, judged correct; the audit found nothing in the
preserved reasoning that asks whether a human should be told. Full
verbatim reasoning for both changes is at `docs/audit/reasoning/`.

**What converts it to the full chapter:**
1. **One door first (#34).** While promotion happens on file presence,
   the ledger is decoration (ENGINEERING_PRACTICE §9, "one door"). #34
   is held for Jason because it changes how self-modification is allowed
   to happen.
2. **N promotions through the ledger with human review before they go
   live,** with a record of what the gates caught and what got through.
3. **At least one refused self-modification** — the more interesting
   data point.
4. **Report the ungoverned 20 alongside the governed N.** The comparison
   is the chapter.

Overselling remains the easiest way to get caught in a defense. "How
many times has it modified itself?" now has a precise answer: 20
promotion commits reachable from origin, 4 ledger records, none
human-reviewed, 2 commits to its own governance module.

## 4. Limits, stated before anyone asks

- **n = 1 system, single operator.** Claim a field taxonomy and a
  method; never claim effect sizes from the observational record.
- **Experimenter in the loop.** Jason steered throughout. Ch. 8 must run
  without him: seeded goal sets, a fixed wall time, no messages.
- **Selection in the incident record.** Incidents were investigated
  because they were noticed. Absence of a failure class is not evidence
  of its absence — and the manifest truncation (§11) went unnoticed
  since 1a.5, which says how large the unnoticed class can be.
- **Capability range.** ARC's families may not differ enough to show a
  trend. Without arm E, C3's test may be underpowered, and that has to
  be said.
- **Model families are not a capability dial.** They differ in style,
  instruction following and tool use as well (§3, the design traps).
- **The cause classification has one rater** and inherits the builders'
  diagnoses, and the builders' own record shows a high error rate. One
  of their diagnoses (S12/B9) inverted a cause outright. Six incidents
  sit near a class boundary (S19, S21, S22, S25, S28, S30).
- **Selection cuts both ways in the classification.** The project
  hunted silent failures on purpose, which inflates W. And a gate's
  refusal is never recorded as an incident, which hides the
  model-caused failures the gates caught. Ch. 8 Part B counts exactly
  those.
- **"Those are just bugs."** Many W incidents are ordinary software
  defects. The claim is not that agent systems have bugs. It is that a
  self-running agent turns every silent defect in its machinery into a
  confident false belief, which no model can see through from inside.
  A committee may call that a systems claim rather than an agents
  claim; the writeup should meet it head-on, and Part A's fault
  injection is the argument.
- **The builders' tools changed under the record.** Claude sessions
  across several model versions built and audited this system. Part of the
  incident record reflects the builder's errors as well as the system's
  (ENGINEERING_PRACTICE §8's table is all builder errors). Separate
  the two when citing.

---

## 5. What only Jason decides

0. **Ask the advisor what she actually wants.** Working belief as of
   2026-08-12 is "mostly a number bump on appropriate benchmarks,
   possibly even more relaxed than that" — explicitly a *guess*. This
   plan is anchored on an unverified model of the person who signs off
   on it, which is the project's own Law 1 violated in the other
   direction: the requirement is being **authored** rather than
   observed. One conversation resolves it, and the answer materially
   reorders everything here.
   - If she mainly wants benchmark movement, ch. 8 needs a benchmark
     outcome as well as gate-trip rates: for instance, the same agentic
     benchmark scored with the gates on and off across the families.
     Chapters 3–7 then become its supporting record.
   - Worth naming honestly: a benchmark bump alone is not a thesis. It
     may nonetheless be a sufficient *degree requirement*. Those are
     different bars and this plan should not confuse them.
1. **The center: answered 2026-09-24, one part left.** On 2026-08-12
   Jason moved the center of gravity *to* the AI scientist and *away*
   from reliability (OPEN_ITEMS #28). On 2026-09-24 he moved it back.
   The system was always meant to be capable of much more than AI
   science, so reliability, which any autonomous use needs, belongs at
   the center. The AI-scientist line survives in C4: a system that
   modifies itself is the AI scientist working on itself. **Still to
   confirm:** the observation-based restatement in §1, which followed
   his objection that the disposition-based version would date.
2. **Arm 10's budget.** A frontier model through an external API widens
   ch. 8's capability range at a real token cost.
3. **#34** — whether promotion must consult the ledger. Ch. 10's
   governed half cannot start until it does.
4. **Re-rate a sample of the cause classification.** At least the six
   boundary incidents (S19, S21, S22, S25, S28, S30). A second rater is
   the cheapest fix to the classification's biggest limit.
5. Committee, timing, and whether the prelim is proposal-shaped or
   exam-shaped in this program.
6. Which venue the paper version targets, if any — this changes ch. 2's
   depth substantially and nothing else.

## 6. Dependencies

- **#12** — archive the 618486 log. It is figure-1 material for ch. 4
  and exists only where it was uploaded from. Blocking.
- **#27** (done), **#56** (done), **#55** — the scale-posture sort, the
  overhaul it led to, and the first post-swap readings. Together they
  make ch. 9, and #56's per-row `model` column is ch. 8's plumbing.
- **#14** — cross-family runs; absorbed into ch. 8.
- **`docs/audit/INCIDENT_CAUSE_CLASSIFICATION.md`** — the evidence §1
  rests on, and the source of ch. 8's injected faults and cause labels.
- **#9** — VITALS. Now load-bearing: its counters over signals are the
  natural home for the machinery-side checks ch. 8 Part A needs.
- **#28** — this file is that item's deliverable.
- **#29** — land the first governed self-modification. Produces ch. 10's
  governed half. #40 still owes #29 the same correction §3b makes here.
- **#34 / #39** — one door for promotion, and provenance for what the
  system does to itself. Ch. 10 depends on both.
- Chapters 3–7 can be assembled *while* the system runs, so the writeup
  and the experiments interleave rather than compete for the same weeks.
