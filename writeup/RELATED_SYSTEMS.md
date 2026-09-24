# Deployed agent platforms — what "always-on" means in each

*Created 2026-09-10, prompted by an OpenHands product email and Jason's
question: are their "always-on agent workflows" the same thing this
system means by always-on. Companion to `PRELIM_SKELETON.md` §2b–2d,
which place the work against **papers**; this file places it against
**shipped products**. Same discipline: every claim carries its source
and its verification status. Append one section per platform; supersede
entries with dated ones rather than rewriting them.*

⚠️ **Verification status — upgraded 2026-09-10 (second pass).** The
first pass ran from a sandbox whose egress proxy blocked
`openhands.dev`, `docs.openhands.dev` and `arxiv.org`, so half this
file was search-snippet-level. Jason then supplied eight primary
sources as PDFs, all read in full: the MLSys 2026 SDK paper
(arXiv 2511.03690v2), four docs pages (Automations Overview,
Event-Based Automations, Managing Automations, SDK Persistence), one
more SDK page (Conversation with Async), and both blog posts (Agent
Canvas launch, June 2026; AI Agent Workflow Automation, June 2026).
**Every OpenHands claim below is now quoted from a primary source and
is safe to cite.** LangGraph / LangSmith Deployment was then checked
from its own source code (§7), which closed the one question the second
pass had left blocking. What remains unverified is marked where it
appears: third-party numbers the OpenHands blog cites second-hand
(§6.3), and every platform beyond these three (§9.3).

**Read §8c before using anything else in this file.** Four separate
claims retracted here in one day, each when a strong reading met a
primary source: they have no durable store (§3), nobody queries one
across sessions (§7b), nothing accumulates across scheduled dispatches
(§7c), and nothing dispatches without a trigger (§8b — Claude Code's
own self-paced `/loop` does, from a lane ladder, and can end itself).
Four wide claims collapsed into one narrow conjunction, stated in §8c,
which is the only version that should reach a document. That pattern is
this file's most useful output and is not a sign it went badly — each
retraction was found here rather than by a reviewer.

**Thesis moved under this file (2026-09-24).** A1 is retired
(PRELIM_SKELETON §1a). Where this file argues about "A1" or "the
persistence axis," read it as the **scope** of the new thesis: the §8c
conjunction now defines which systems the grounding claims are about.
§10's closing sentence was already that argument. The survey itself is
unchanged.

---

## 1. Why this file exists

Two uses, one defensive and one analytical.

**1. The question a committee asks before it asks a paper question.**
§2c–2d answer "how does this differ from Chain-of-Agents / ExtAgents /
Xu et al.?" Nobody's first reaction to A1 (the time/persistence axis)
will be a paper. It will be *"isn't this what OpenHands / Devin /
background agents already do?"* — and that answer has to be one sourced
paragraph, not an improvisation. §10 holds the paragraph.

**2. A check on whether the territory is actually unoccupied.**
§2c found that "multi-agent as context-scaling" is a four-year lineage
and A2's novelty had to move. The parallel risk on A1 is that industry
has quietly shipped continuous agents while the academic literature
looks empty. It has not — but the reason it has not is an argument that
needs answering (§5), and one of this project's claimed methodological
contributions turns out to be independently recommended in a vendor
guide (§6.1), which is the kind of thing to find now rather than in a
committee room.

---

## 2. OpenHands / Agent Canvas — what they ship (checked 2026-09-10)

**The positioning, in their words.** From the Agent Canvas launch post
(Greene, *Introducing Agent Canvas*, openhands.dev, June 2026): "The
next phase of agentic development will be defined by agents that run
proactively, responding automatically to events in ticketing systems,
source control, and production systems." Note that the sentence defines
its own key term: **proactive means responding automatically** — acting
without a human at the keyboard, not acting without a trigger. The
always-on phrasing is consistently attached to *hardware location*, not
to agent behavior: "You can start locally on your laptop, then move to a
VM to keep your agents always-on"; "connect it to a VM if you want
agents to keep running without depending on local hardware"; "connect to
OpenHands Cloud for managed, always-on execution."

The companion guide (*AI Agent Workflow Automation for Engineering
Teams*, openhands.dev, June 2026) states the model in one sentence:
**"Automation removes the developer from the trigger."** And: "OpenHands
sits one layer up and keeps the work moving after everyone logs off."
The problem being solved is named just as plainly — today's agent "is
still trapped inside a single session, on a single machine, waiting for
you to kick off the next task."

**The architecture.** The automation service README (fetched from
GitHub) describes the split: it "owns automation definitions, cron
scheduling, webhooks, run history, dispatch, and sandbox lifecycle
orchestration," while "the Agent Server and OpenHands/software-agent-sdk
execute the agent conversations."

**What one run is.** From the Automations Overview docs, verbatim:

> When your automation runs:
> 1. A fresh sandbox is created
> 2. The OpenHands agent executes your prompt
> 3. The conversation is saved so you can review it later
> 4. You can even continue the conversation if needed

Each run is a new conversation in a new sandbox; the saved conversation
is an artifact for human review, and continuing it is a **manual** act,
not something run N+1 does automatically. This matches the automations
RFC (OpenHands/OpenHands issue #13275): "Each run creates a real
`AppConversation`," with a `conversation_id` per `AutomationRun` and no
discussion of reuse.

**Triggers.** Cron and webhook, and cron is not privileged — the docs
split automations into scheduled and "Event-Based," where events come
from a built-in GitHub integration or a registered custom webhook
(Linear, Stripe, Slack, Twilio are the documented examples), filtered
with JMESPath expressions over the event payload. The exported
automation spec is a small JSON document — trigger type, cron
expression, timezone, prompt, repository, model — which the docs note
"you can hand-author, diff, or version-control." A workflow is a
prompt plus a trigger, not a process.

**Scale of the thing, for context.** 78,000 GitHub stars, 9 million
downloads (their About blurb, June 2026); the SDK paper reports 64k
stars at submission and a 15-day production rollout serving real users.
This is a serious, well-engineered system, and nothing below is a knock
on it.

---

## 3. Correction: the SDK does persist conversations

The first pass of this file said the automation layer creates a fresh
conversation per run and hedged on the SDK, since the SDK README was
silent: *"absence of documented continuity is not proof of its
absence."* The hedge resolves **against** the cautious reading. The SDK
persists conversation state thoroughly, and the docs page is titled
"Persistence — Save and restore conversation state for multi-session
workflows."

What is persisted, per that page: complete event log (user messages,
agent responses, system events), agent configuration, execution state
(status, iteration count, stuck-detection settings), tool outputs,
token/cost statistics, workspace context, activated skills, secrets, and
custom agent state. Persistence is automatic — a custom `__setattr__`
detects any field change and reserializes `base_state.json`, while
events append as individual JSON files. Conversations restore by ID:
"Conversations resume by loading `base_state.json` and replaying events
from the directory, with agents automatically detecting incomplete
conversations and continuing from the last processed event" (SDK paper
§4.2). The measured cost is trivial — sub-millisecond persist latency,
crash recovery under 20 ms (§5.2).

So the honest statement is narrower than the first pass implied, and
more interesting:

- **They can persist and resume a conversation.** Well, cheaply, with
  deterministic replay. Table 6 of the SDK paper lists "History
  Persistence & Restore" as supported by *all five* SDKs compared
  (OpenAI, Claude, Google ADK, LangChain/LangGraph, OpenHands). This is
  table stakes, not a differentiator, and this project should never
  claim otherwise.
- **The automations product does not use it across runs.** Fresh
  sandbox, new conversation, per §2.
- **What persists is a different kind of object.** Their store is a
  replayable transcript; continuity is achieved by *replaying events
  back into the context window as messages*. The SDK even ships a
  documented recipe for it — "Reading serialized events: convert
  persisted events into LLM-ready messages for reuse or analysis." When
  the transcript outgrows the window, the **Condenser** "drops events and
  replaces them with summaries," preserving the full log on disk while
  the LLM sees a model-written compression (§4.6).

That last point is the one that matters for the thesis, and it is
sharper now than it was when this file said "no durable store." Their
durable store is real; what it stores is *the conversation*, recomposed
for the model by a summarizer. §2d's claim about composition media —
model-mediated versus schema-mediated — survives intact and gains a
named, production-grade instance to contrast against: `Condenser` +
event replay on one side, `memory_entries` with category/tags/goal_id
and typed `delta_kind` journals queried by structure on the other. The
aggregator-noise term Xu et al. name as irreducible is exactly what a
condenser pays and a query does not.

---

## 4. The rejected alternative, in their own words

The single most useful passage for this project is in the SDK paper's
Discussion (§7, "Architectural Alternatives Considered"):

> For state management, we considered a traditional database-backed
> model (used by many web frameworks) but rejected it because it would
> couple the SDK to a specific storage backend and make offline replay
> difficult; event sourcing was chosen for its reproducibility and
> storage-agnostic design.

This is worth more to the writeup than any amount of "nobody has done
this." A production team building the same class of system considered
precisely the substrate this project is built on, and rejected it **for
stated engineering reasons that have nothing to do with cognition**:
backend coupling and replayability. That converts a novelty claim into a
design-tradeoff argument, which is both more defensible and more honest.

And their reasons name real costs this project pays. Coupling to a
storage backend is exactly what `OPEN_ITEMS #18` worries about — "the
substrate is a lease, not a home" — and Leviathan is coupled to SQLite
in a way an event log is not. Offline replay is genuinely harder here:
the DB is current state, and reconstructing *why* a decision was made at
cycle 4,000 depends on scratchpads, journals and commit messages rather
than on a replayable event stream. Those are the two questions to expect
from a systems-minded committee member, and the right answer is not to
dispute them but to say what the coupling buys: cross-session structured
recall that a transcript cannot serve without re-comprehension.

Also from the paper, worth having on hand — their stated limitation:
"The current implementation focuses on single-agent conversations. While
the event-sourced architecture naturally supports interleaving events
from multiple agents, coordination mechanisms for multi-agent
collaboration require further design." A production SDK team naming
multi-agent coordination as unbuilt is useful support for A2's framing.

---

## 5. Availability vs. continuity

| | OpenHands automations | This system |
|---|---|---|
| What "always-on" names | the host stays reachable — "move it to a VM to keep your agents always-on" | the process keeps thinking |
| What starts work | cron or webhook; "automation removes the developer from the trigger" | the lane ladder — including the branch where *nothing happened* |
| Unit of execution | "a fresh sandbox is created," one new conversation per run | a cycle inside one continuous entity |
| Continuity across runs | none automatic; the saved conversation is for human review, and continuing it is a manual act | SQLite *is* the identity — goal DAG, `memory_entries`, append-only deliberation journals, boot-time git-log ingest |
| What the store holds | a replayable event log, condensed by a summarizer for the model | schema'd rows queried by structure (goal_id, category, tags, `delta_kind`) |
| Restart semantics | crash recovery replays the event log in <20 ms | self-resubmit `RESUBMIT_BUFFER=1800`s before the 172800s Slurm walltime (`run_cognitive.py:78`, `:3915`); watchdog resubmits on stale heartbeat (`watchdog.sh:735`). The process dies routinely; the entity does not |
| Cost bounding | cron bounds it for free; plus "hard caps on iterations and budget per run" | self-imposed dampers: `DELIBERATION_PACE_S=900`, `RESTRATEGIZE_COOLDOWN_S=7200`, `STRUCTURAL_FLAG_COOLDOWN_S=3600`, `STALE_LEAF_REVIEW_COOLDOWN_S=21600`, structural budget 3-per-10-iterations |
| Output discipline | the workflow's push to Slack/GitHub *is* the deliverable | every Jason-facing send passes the Locutus door — quiet hours 20:00–09:00, salience gate, one living draft (LOCUTUS_SPEC) |
| Horizon | the SDK paper's own framing: "hours-long async execution" | months of accumulated project state |

The structural inversion is one line of code. `run_cognitive.py:749` is
a bare `while True:` at `IDLE_POLL_INTERVAL = 5`, and the branch that
matters is the one at ~`:922–975`, taken when there is no active project
and no unread message:

```
structural cycle → deliberation cycle → idle triage cycle → sleep(5)
```

**The absence of an external event is itself a dispatch condition.**
That is the exact complement of an automation service, whose entire job
is to convert events into runs. Their sentence — "automation removes the
developer from the trigger" — is precise, and the remaining half-step is
the one this project takes: removing the *trigger*.

### 5a. The idle-triage lane is the evidence this is hard

The lane's own comment (`run_cognitive.py`, added 2026-08-22) is the
best short argument in the repo for why "always-on" is a design problem
and not a deployment option. Before the lane existed, all three gates
above it could be shut at once and the loop fell straight through to
`sleep()`, firing **zero** brainstormer cycles: *"Given a blank slate
and full authority it deadlocked, silently, looking exactly like healthy
idle."* Observed: an active direction, 23 paused destinations it was
permitted to reopen, and no API calls for nearly five hours. The
dispatch banner for that path had existed since a56b1e0 (2026-07-06) —
the banner anticipated the lane; the lane was never built.

### 5b. The honest reading — why the territory may be empty

Their design **cannot drift, because it cannot act unprompted.** A
system that only wakes when cron says so has no opportunity to talk
itself into anything, which is why it needs no goal DAG with falsifiable
`done_condition`s, no consolidator, no promote-and-confirm. Ephemerality
is doing real safety work there, not merely missing a feature — and
their guide is explicit that bounding is per-run: "hard caps on
iterations and budget per run, and a human approval gate at every
irreversible step."

The costs run the other way too, and they are on the record here rather
than hypothetical. `STRUCTURAL_FLAG_COOLDOWN_S` exists because job
617798 burned ~100 API calls/hr re-inspecting an unchanged drift-flag
set — a failure mode structurally unavailable to a triggered system.
(Their guide names the general class, citing OWASP: "Denial of Wallet, a
high-impact failure where an unbounded loop burns through API and
compute credits." A cron trigger caps it by construction; a `while True`
must earn the cap.) The Locutus door exists because something that
thinks all night would otherwise message all night.

So the fair statement is: **industry convergence on trigger-driven
ephemeral runs is weak evidence of novelty and moderate evidence of
cost.** It does not show nobody thought of continuous agents — §4 shows
they thought carefully about the substrate and chose otherwise. It shows
the continuous design imports a class of problems (unprompted dispatch,
self-pacing, drift, output suppression) that the triggered design gets
to skip. That is the same shape as §2d's honest risk, and it has the
same answer: #28's thesis already says grounding is the *enabling
condition* for accumulation. OpenHands is what the tradeoff looks like
taken from the other end.

### 5c. Rhetorical control condition, not an experimental one

Tempting framing, worth using carefully: OpenHands is close to a
**natural control** for A1. Same substrate class, same self-hostability,
comparable harnesses via ACP — and no accumulation across runs. The
delta between the two designs is close to the single variable A1 claims
matters.

It is not a usable experiment: different tasks, different operator, no
matched token budget, no shared benchmark — precisely the controls
Kim et al. supply and §2b names as chapter 8's template. Use it as
framing in the introduction; chapter 8 remains the experiment.

---

## 6. Convergences — including one that costs this project a claim

### 6.1 Shadow mode is the warn→enforce ramp (⚠️ affects #28 ch. 4)

`OPEN_ITEMS #28` section 4 claims "the **warn→enforce ramp as its own
methodological contribution** (ship in warn, measure false positives on
live traffic, then enforce)." The OpenHands workflow guide recommends
the same staged promotion, unprompted, as step 5 of building any
automation:

> Shadow mode lets the agent watch real events and comment what it would
> do without changing anything. After a week or two, you compare what it
> would have done against what the team did, which surfaces the gap
> between looks-right and is-right before any code ships. The scope
> widens one rung at a time from there, moving to low-risk actions with
> after-the-fact review and finally to autonomous runs behind an
> approval gate, with each promotion waiting on a clean record at the
> level below.

Three-phase observe → compare → promote, with promotion gated on a clean
record at the level below. That is the ramp. **The general pattern is
not this project's contribution and must not be claimed as one.**

The residue, stated narrowly, and it is real but small: their ramp
promotes the *agent's authority* (what it is allowed to do); the
`LEVIATHAN_DONE_GATE` ramp promotes a *gate's enforcement* (how strictly
a verification mechanism refuses), across a family of gates on one
switch, measured on live single-operator traffic over months. Ramping a
verifier is not the same move as ramping a permission, and the writeup
can say so — but it must cite this passage first and claim the narrower
thing, exactly as §2c forced A2's novelty to move. Their phrase "the gap
between looks-right and is-right" is also the best four-word statement
of this project's central failure mode found anywhere outside it, and
belongs in the writeup as a quotation.

### 6.2 Other convergences (each mildly reassuring, none novel)

- **Agent stuck detection.** SDK Table 6 lists it as a feature no other
  compared SDK has; Leviathan has `stuck_iterations`. Independent
  arrival at the same need.
- **Action-level risk gating.** `SecurityAnalyzer` rates each tool call
  low/medium/high/unknown and `ConfirmationPolicy` decides whether to
  pause in `WAITING_FOR_CONFIRMATION` (§4.9) — the same shape as the
  write guard and promote-and-confirm, applied per action rather than
  per self-modification. Their limitation statement is worth quoting
  when discussing this project's gates: LLM-based security analysis "is
  subject to adversarial prompts and inconsistent classification,"
  which is precisely why Leviathan's gates are mechanical.
- **Per-run cost accounting.** The Automate view reports each run's LLM
  cost to four decimal places and exports run data as CSV/JSON with raw
  cost and phase fields. Compare COST_SENSE_SPEC.
- **Context condensation.** Their `LLMSummarizingCondenser` is reported
  to cut API cost up to 2× with no performance loss — the analog of the
  scratchpad cap plus consolidator, and the same tradeoff.

### 6.3 Their failure taxonomy, and one nice piece of evidence

The workflow guide's risk section names three failure modes:
hallucinated dependencies, runaway loops ("Denial of Wallet"), and
**"silent regressions: Output looks right but drifts from the intent."**
⚠️ The supporting numbers there (20% of 576,000 samples recommending
non-existent packages; a Copilot field experiment reporting +26% PRs
across ~4,800 developers; a controlled trial where 16 experienced
developers were 19% slower while believing they were faster; a Columbia
study; the OWASP cheat sheet; EU AI Act oversight from 2026-08-02) are
**cited by the blog, not verified here** — chase each primary source
before any of them enters a document. The 16-developer trial is the most
on-topic: it is the proxy-vs-thing failure at the human level, and if it
holds up it belongs in #28's framing.

Better still, and fully verified because it is their own documentation:
the Event-Based Automations page's prerequisites open with

> If any step is missing, automations will appear to work (manual
> triggers succeed) but GitHub events will silently never arrive.

and, on the most-missed step, "Without it, GitHub events have nowhere to
be routed and will be silently dropped." **A triggered, ephemeral,
production system's own troubleshooting section leads with a
silent-drop failure that looks exactly like health.** That is this
project's central finding appearing in someone else's docs, in a design
that has none of the properties (continuity, accumulation, unprompted
action) this project blames for it. It generalizes the taxonomy beyond
n=1 and is the strongest single piece of outside evidence found so far
for #28's thesis — and it also disciplines the claim: sensor-silencing
is not a disease of *long-running* agents specifically, it is a disease
of *systems whose only evidence of working is that nothing complained.*

---

## 7. LangGraph / LangSmith Deployment — the real occupant (2026-09-10)

⚠️ **Sourced from code, not prose.** `docs.langchain.com` is
egress-blocked, so almost nothing below comes from LangGraph's
documentation pages. It comes from the repository —
`libs/checkpoint/README.md`, the `BaseStore` docstrings in
`libs/checkpoint/langgraph/store/base/__init__.py`, and the `CronClient`
source in `libs/sdk-py/langgraph_sdk/_async/cron.py` — plus two short
quotes from `langchain-ai/docs` (`src/langsmith/`), which is where the
docs site is authored. For these questions the source is the better
evidence: the API signatures settle what the prose only implies. **The
blocking question of the first pass (§7c) is answered**, and it went
against this project twice over — the answer is yes, and it arrived the
same day it was asked.

Checked because the SDK paper's related-work section credits
LangGraph with "durable checkpoints for long-running reasoning
workflows," making it the likeliest occupant of the territory this file
was opened to survey.

### 7a. Two different mechanisms, and only one is what it sounds like

**Checkpointers** are the "durable checkpoints" of that phrase. They
snapshot graph state at each superstep, scoped to a `thread_id`; an
optional `checkpoint_id` resumes execution from an earlier point *within
that thread's history*; pending writes from nodes that completed before
a mid-superstep failure are retained so resumption does not re-execute
them. This is durable execution — crash and pause recovery inside one
conversation — and it is functionally what OpenHands' event-log replay
provides, differently built. It is not accumulation across dispatches.

**The Store is the interesting one**, and it is a different thing
entirely. From its own docstring: *"Stores enable persistence and memory
that can be shared across threads, scoped to user IDs, assistant IDs, or
other arbitrary namespaces."* Hierarchical namespaces as string tuples,
`put` / `get` / `search` / `list_namespaces`, structured filtering
**and** natural-language semantic search over indexed fields, TTL,
sync and async, batched.

### 7b. The claim this costs, stated plainly

That is a queryable store spanning sessions, shipped as a library
primitive, in the most widely used agent framework there is. **Any claim
that no deployed agent system has persistent cross-session memory a
later run can query is false and must not appear in the writeup.**

This is the second retreat in this file — §3 gave up "they have no
durable store," and §7 gives up "nobody queries one across sessions."
The pattern is worth naming rather than absorbing quietly: each time the
strong version of the substrate claim met a primary source it lost, and
each time what survived was more specific and more defensible. Expect
the same again. The residue after this round:

- **A store is not an entity.** Nothing in LangGraph dispatches without
  an invocation; the Store is memory a triggered run may consult, not a
  thing that decides to consult it. The §5 inversion is untouched.
- **Memories versus objectives.** Namespaced key-value entries with
  semantic search hold *what was learned*. The goal DAG holds *what the
  system is for* — typed kinds, `contributes_to` / `requires` edges,
  falsifiable `done_condition`s, and gates that mechanically refuse a
  close. Retrieval over remembered text and a structure that can rule a
  claim out are not the same instrument, and A1's argument depends on
  the second.
- **Semantic search is the thing §2d is about.** Natural-language query
  over an embedded index is model-mediated retrieval; it reintroduces
  the fidelity term a `WHERE goal_id = ?` does not pay. Their store
  supports structured filtering too, so this is a difference in
  emphasis, not in kind — say it that carefully.

### 7c. Answered — and it is the third retreat

**Resolved 2026-09-10, same day it was asked.** The question was whether
a scheduled firing reuses a `thread_id` across firings or opens a fresh
thread. *(Naming note: LangGraph Platform is now **LangSmith
Deployment**; the old URLs redirect. Its execution model is "assistants
for configuration, threads for state, and runs for workloads.")*

**Both exist, and one of them accumulates.** From the SDK source,
`libs/sdk-py/langgraph_sdk/_async/cron.py`:

- `create_for_thread(thread_id, assistant_id, *, schedule, input, …)` —
  docstring "Create a cron job for a thread," argument documented as
  "`thread_id`: the thread ID to run the cron job on." It POSTs to
  `/threads/{thread_id}/runs/crons`: **the cron is a sub-resource of a
  thread.** Crons can also be searched and filtered by `thread_id`.
- `create(assistant_id, *, schedule, …)` — "Create a cron run," the
  stateless form. The docs page states: "Stateless cron jobs create a
  new thread for each execution."

Corroborating detail, and it is the kind that is hard to fake:
`create_for_thread` takes a `multitask_strategy` of `reject`,
`interrupt`, `rollback` or `enqueue` — a collision policy for a new
firing arriving while a previous run is still going. That parameter only
has meaning if successive firings contend for the same thread.

**The inference, with its premises named**, since this is one step
beyond a quote: checkpoints are `thread_id`-scoped (§7a, from
`libs/checkpoint/README.md`), and a `create_for_thread` cron runs on one
named thread, therefore **each firing appends to that thread's
checkpoint history and the next firing begins with everything the
previous ones left there.** I did not find a sentence asserting that
directly; the two premises are quoted and the step between them is
short, but it is a step.

**So: state accumulates across scheduled dispatches, in a shipping
product, today.** §7 predicted a third retreat and it arrived in the
same session as the second. Do not write that continuous accumulation
across scheduled runs is unoccupied territory.

### 7d. What is left after three retreats

⚠️ **Superseded within the day by §8b — read §8c for the current
version.** Criterion 1 as written below is too strong: Claude Code's
self-paced `/loop` does choose its own cadence and its own lane. The
text is kept rather than edited so the sequence of retreats stays
legible; criteria 2 and 3 stand unchanged.

Worth stating flatly, because the answer is now small enough to state
flatly, and because a claim this narrow is worth more than the three
wide ones it replaced:

1. **Unprompted dispatch.** ⚠️ *Falsified in this strong form — see
   §8b.* A thread-bound cron still fires on a schedule a human set, with
   an `input` a human wrote. Nothing decides *whether* this is a good
   moment to run or *what* the run should be about. That decision —
   structural repair, versus advancing a deliberation, versus triage,
   versus nothing, chosen from the state of the database — is what
   `run_cognitive.py`'s idle ladder does and what nothing surveyed here
   does. §5 is untouched by all three retreats, and it is now carrying
   the whole load.
2. **Objectives that can refuse.** What accumulates in a thread is
   conversation; what accumulates here is a goal DAG with typed kinds,
   falsifiable `done_condition`s, and gates that mechanically decline to
   close a goal. Accumulated state that cannot rule anything out is
   memory; A1's argument needs a structure that can.
3. **The medium still degrades.** This is the sharp one, and this
   finding strengthens it. A thread-bound cron accumulates by appending
   to one conversation forever — which is exactly the growth
   Xu et al.'s model taxes, and the mitigation on offer is the same
   condenser or summarizer §3 describes. The nearest occupant
   accumulates *in the medium that degrades with length*. §2d's
   composition-medium argument survives all three retreats and is the
   most defensible thing in this file.

One more cost note for §5b's ledger: the docs warn that "it is very
important to delete Cron jobs that are no longer useful." A schedule
bound to a growing thread is unbounded spend by default, and their
remedy is operator discipline. The dampers here are the same problem
answered in code rather than in documentation.

---

## 8. Claude Code — and the closest thing to a counterexample (2026-09-10)

Checked because it was on the §9.3 list, and because this file is being
written from inside it. Sources: `code.claude.com/docs/en/routines` and
`/docs/en/scheduled-tasks`, both fetched; corroborated against the
`ScheduleWakeup` and `CronCreate` tool contracts visible to this
session, which is direct rather than documentary evidence and is
flagged as such where used.

### 8a. Routines are the OpenHands shape

A routine is "a saved Claude Code configuration: a prompt, one or more
repositories, and a set of connectors," with schedule, API (`POST
/fire`), and GitHub-event triggers, singly or combined. Each firing is
independent: "Each run creates a new session alongside your other
sessions," each repository "is cloned at the start of a run, starting
from the default branch," and for events the docs are explicit —
"Claude Code doesn't reuse sessions across events, so two PR updates
produce two independent sessions." Minimum schedule interval is one
hour. Nothing carries forward but the repository and the saved prompt.

So routines land exactly where OpenHands automations land (§2), not
where LangGraph's thread-bound crons land (§7c).

### 8b. `/loop` in self-paced mode is a partial counterexample

This is the find, and it goes against §7d's surviving claim.

`/loop` without an interval: "Claude chooses one dynamically instead of
running on a fixed cron schedule. After each iteration it picks a delay
between one minute and one hour based on what it observed: short waits
while a build is finishing or a PR is active, longer waits when nothing
is pending." *(The `ScheduleWakeup` contract this session holds matches:
`delaySeconds` clamped to [60, 3600], a `reason`, and `stop: true` to
end the loop.)* The docs add that "Claude can also end the loop on its
own once the task is complete."

`/loop` with no prompt at all runs a built-in maintenance prompt whose
iteration is, verbatim, in order:

> * continue any unfinished work from the conversation
> * tend to the current branch's pull request: review comments, failed
>   CI runs, merge conflicts
> * run cleanup passes such as bug hunts or simplification when nothing
>   else is pending

**That is a lane ladder.** Structurally it is the same object as
`run_cognitive.py`'s `structural → deliberation → triage → sleep`:
an ordered fallback of work classes, evaluated each iteration, with a
lowest lane that fires when nothing else is pending. Combined with
self-pacing and self-termination, an agent here decides *when* to next
act, *what class of work* to take up, and *whether to continue at all*.

**So the strong form of §7d criterion 1 — "nothing surveyed dispatches
work in the absence of a trigger" — is false, and this is the fourth
retraction.** Say it plainly in the writeup rather than hoping no
reviewer runs `/loop`.

### 8c. What survives, stated so it stays true

The documented limits are real and they are all in the same direction —
this is unprompted dispatch **without durability or a goal structure**:

- **It dies with the session.** "Tasks only fire while Claude Code is
  running and idle. Closing the terminal or letting the session exit
  stops them firing." A self-paced loop specifically "isn't restored"
  on `--resume`.
- **It is capped at seven days by design.** "Recurring tasks
  automatically expire 7 days after creation… This bounds how long a
  forgotten loop can run." The horizon is a deliberate ceiling, and it
  is two orders of magnitude below this project's.
- **It is scoped, deliberately.** "Claude does not start new initiatives
  outside that scope." The ladder chooses among *ways of continuing an
  existing task*; it does not choose *which* of many standing objectives
  deserves attention, because there is no structure of standing
  objectives to choose from.
- **A human starts it and names the task.** The loop is opened by a
  person, on one conversation, about one job.
- **Continuity is the transcript.** What persists between iterations is
  the conversation plus the working tree — §3's medium again, not a
  queryable store of goals with falsification conditions.

The precise surviving claim, which is the fourth and narrowest version
and should be the one that goes in the writeup:

> Self-paced dispatch exists in shipped agent tooling, but only *within*
> a human-opened session, about a human-named task, over a horizon
> capped in days, choosing among ways to continue that one task. What is
> unoccupied is the conjunction: dispatch chosen from a **durable**
> structure of standing objectives, over an **unbounded** horizon,
> across a process expected to die and be resubmitted — where the
> question each cycle is not "how do I continue this task" but "which of
> my goals is it right to advance now, and is any of them finishable."

That conjunction is what §5's ladder plus the goal DAG plus the
resubmit loop actually are, and it is defensible in a way the three
earlier versions were not.

**But state the purpose before the properties, or the conjunction reads
as gerrymandered** (Jason's framing, 2026-09-10, and it repairs a real
weakness). A list of four properties whose intersection happens to be
this system invites the obvious reply: *you have described your own
feature list and called it novel.* The properties are checkable, which
is why they stay, but they do not explain themselves. Purpose does.

A routine, an automation, a thread-bound cron, a `/loop` — every
mechanism surveyed here is a **labor-saving device over a job a human
has already decided on.** Its telos is finishing that job without
someone sitting there. Read that way, each of the bounds in this
section stops being an omission and becomes correct engineering: a
seven-day expiry "bounds how long a forgotten loop can run" because a
forgotten labor-saving device is pure cost; session scoping is right
because the job ends when the conversation does; "does not start new
initiatives outside that scope" is right because initiative is not what
was being bought. None of these are things the vendors failed to build.
They are things it would be wrong to build for that purpose.

This system's loop is not a labor-saving device. **The continuous
operation is the product**, because the entity is meant to be the thing
that holds the goals — to have been thinking about Jason's work for
weeks when he next speaks to it (README, "What Leviathan is"). The idle
ladder is not an efficiency measure over a known task; it is the
mechanism by which the system has anything to think about at all.

So the conjunction in the block above is *downstream of a different
intent*, and that is why it is unoccupied: the field built task
automation because task automation is what its customers wanted. The
gap is not an oversight anyone missed, and the writeup should not
insinuate that it is. That framing also survives a fifth retraction in
a way a property list would not — if some product turns out to have one
more of the four properties, the question to ask is still whether it is
selling an assistant for a task or an entity with standing objectives.

### 8d. A second outside instance of the sensor-silencing pattern

For §6.3's file: the routines documentation carries its own version of
the warning found in the OpenHands docs.

> A green status in the run list means the session started and exited
> without an infrastructure error. It does not mean the task in your
> prompt succeeded. Open the run to read the transcript and confirm what
> Claude actually did.

That is `#28`'s taxonomy exactly — a task marked done because a cycle
*ran* — written as a caution by a second vendor, in a second triggered
ephemeral system. Two independent instances is no longer an anecdote,
and it is the strongest support the writeup has that the finding
generalizes past n=1.

*Added 2026-09-10, after this survey closed — a pointer out, no claim
above changed.* The internal rule this evidence and §6.3's now support is
`ENGINEERING_PRACTICE.md` §9 ("every state needs an exit, a record, and
one door"), specifically its clause 3 on observability; §6.3's framing —
a disease of systems whose only evidence of working is that nothing
complained — is quoted there as the disciplined statement of the class.
`docs/audit/STATE_TRANSITION_AUDIT.md` is the first application to this
codebase, and `docs/audit/PROMOTION_LEDGER_FINDINGS.md` #34/#36 are the
two internal instances that generalized it.

---

## 9. Verification debts

1. **Closed 2026-09-10.** The blocked OpenHands sources were supplied
   and read: SDK paper (arXiv 2511.03690v2, MLSys 2026), Automations
   Overview, Event-Based Automations, Managing Automations, SDK
   Persistence, Conversation with Async, and both blog posts. §2–§6 are
   citable.
2. **Closed 2026-09-10 — LangGraph, including the platform question.**
   §7c is answered from the SDK source: thread-bound crons accumulate,
   stateless crons do not. **The second half of the survey question is
   therefore settled in general and should stop being asked:** state
   *does* accumulate across scheduled dispatches in shipping products.
   Only the first half is still live.
3. **Still open — the remaining platforms, on a sharper question.**
   Claude Code is done (§8) and it supplied the counterexample, so the
   question is no longer "does anything dispatch untriggered" — the
   answer is yes. Ask instead the §8c conjunction: ***does anything
   choose what to work on from a durable structure of standing
   objectives, over an unbounded horizon, across process restarts?***
   A self-paced loop inside one session about one task does not count.
   Unchecked: Devin, Cursor background agents, GitHub Copilot coding
   agent, Lindy, Zapier Agents, Sierra. `docs.github.com` is
   egress-blocked and two `github/docs` raw paths 404'd, so Copilot
   needs either a supplied page or a correct in-repo path.

   **Survey stopped here deliberately, 2026-09-10**, on the judgment
   that marginal value had dropped: the survey had already done its
   work by converting an unfalsifiable novelty claim into the §8c
   conjunction and by turning up two independent instances of the
   sensor-silencing pattern (§6.3, §8d).

   ⚠️ **A stated prior, not a finding.** Jason's expectation, and mine,
   is that Devin and Lindy will land where everything else did —
   labor-saving devices over human-decided jobs, per §8c's purpose
   argument, which is a claim about what they are *sold as* and is
   therefore reasonably robust. **It is recorded here as a prediction
   with its reasoning so that a later check can score it, and it must
   not be cited as though the check happened.** Note the base rate this
   file establishes: four confident readings met a primary source today
   and four lost. A prior that survives that record is worth holding;
   it is not worth writing into a document. The falsification condition
   is specific — a product where the system selects *which of several
   standing objectives* to advance, from state it keeps itself, with no
   human-named task in play.
4. **Still open — the second-hand numbers in §6.3.** Vendor blog citing
   third parties; get each primary source.
5. **Not yet read.** *OpenHands in August: A Clearer Way to Run, Review,
   and Automate Agentic Work* (Sept 2026) and the "NVIDIA Nemotron 3.5
   Lightning and OpenHands: A Faster Path to Always-On Software
   Engineering Agents" post — the latter's title suggests "always-on"
   is becoming a load-bearing marketing term worth tracking.
6. **Date-stamp on re-check.** This is a moving product surface; Agent
   Canvas launched June 2026 and the August release notes already
   changed the automation UX. An entry here is a snapshot, not a
   standing fact.

---

## 10. The paragraph, for reuse

> Contemporary agent platforms describe themselves as "always-on," but
> the term names host availability rather than agent continuity. The
> OpenHands documentation is explicit on both halves: users are told to
> "move it to a VM to keep your agents always-on," while a run of a
> scheduled automation begins when "a fresh sandbox is created," ends
> with a conversation "saved so you can review it later," and carries
> nothing forward automatically — their automations RFC states that each
> firing "creates a real `AppConversation`." The platform is always
> *reachable*, so that a trigger may land while the operator is away;
> as their own guide puts it, "automation removes the developer from the
> trigger." The system described here removes the trigger: a single
> process holds one active project, and the absence of an external event
> is itself a dispatch condition, routing otherwise-idle cycles into
> structural repair of its own goal graph, paced multi-cycle
> deliberation, or triage. Continuity here is also not a retained
> conversation. The OpenHands SDK persists conversation state well —
> an event log with deterministic replay and sub-millisecond writes —
> but what it persists is a transcript, replayed into the context window
> as messages and compressed by a summarizing condenser when it grows
> too large; this system's continuity is a schema'd store queried by
> structure, across a process that is expected to die and be
> resubmitted. Accumulation across scheduled runs is not by itself the
> distinction — LangGraph's platform binds a cron to a persistent
> thread, so successive firings extend one growing conversation — but
> that is accumulation in the medium whose cost grows with length, and
> it still begins when a human's schedule says so, with a human's
> input. Nor is self-pacing the distinction on its own: Claude Code's
> `/loop`, run without an interval, lets the agent choose its own delay
> from what it observed, work an ordered ladder of pending
> work — unfinished business, then the branch's pull request, then
> cleanup "when nothing else is pending" — and end the loop itself when
> the task is done. But that runs inside one human-opened session about
> one human-named task, over a horizon its own documentation caps at
> seven days, and it is explicit that the agent "does not start new
> initiatives outside that scope." What is unoccupied is the
> conjunction rather than any of its parts: dispatch chosen from a
> durable structure of standing objectives, over an unbounded horizon,
> across a process expected to die and be resubmitted, where the
> question each cycle is not how to continue this task but which
> standing goal it is right to advance now and whether any of them can
> be closed. The two substrates were chosen against each other
> knowingly: the OpenHands authors report considering "a traditional
> database-backed model" and rejecting it because it "would couple the
> SDK to a specific storage backend and make offline replay difficult."
> That tradeoff is the honest frame for this work, and it cuts both
> ways — an agent that acts only when triggered cannot drift, and the
> machinery this work is chiefly about, grounding gates, output
> salience, and self-pacing dampers, is the cost of giving that up.

*(Every quoted phrase above is from a primary source read on
2026-09-10: the Agent Canvas launch post; AI Agent Workflow Automation;
Automations Overview; SDK Persistence; arXiv 2511.03690v2 §4.2, §4.6,
§7; OpenHands/OpenHands issue #13275; `langgraph_sdk/_async/cron.py`;
`code.claude.com/docs/en/routines` and `/scheduled-tasks`. Re-date on
re-check per §9.6.)*
