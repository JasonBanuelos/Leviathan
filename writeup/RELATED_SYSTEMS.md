# Deployed agent platforms — what "always-on" means in each

*Created 2026-09-10, prompted by an OpenHands product email and Jason's
question: are their "always-on agent workflows" the same thing this
system means by always-on. Companion to `PRELIM_SKELETON.md` §2b–2d,
which place the work against **papers**; this file places it against
**shipped products**. Same discipline: every claim carries its source
and its verification status. Append one section per platform; supersede
entries with dated ones rather than rewriting them.*

⚠️ **Verification status.** The scan ran from a sandbox whose egress
proxy blocks **www.openhands.dev, docs.openhands.dev, arxiv.org,
claudeskills.info**. Reachable: **raw.githubusercontent.com**,
**github.com** issue pages, **pypi.org**. Consequence, and it matters
for how the material below may be used: the **architecture** claims are
artifact-level (I read the README/RFC/package text and quote it), while
the **product-positioning** claims are **search-snippet-level** and
marked inline. Only OpenHands was checked at all; every other platform
named in §4 is an unchecked debt, not a finding. Jason has open egress —
re-pulling the blocked docs is cheap and would upgrade half of this file
to citable.

---

## 1. Why this file exists

Two uses, one defensive and one analytical.

**1. The question a committee asks before it asks a paper question.**
§2c–2d answer "how does this differ from Chain-of-Agents / ExtAgents /
Xu et al.?" Nobody's first reaction to A1 (the time/persistence axis)
will be a paper. It will be *"isn't this what OpenHands / Devin /
background agents already do?"* — and that answer has to be one sourced
paragraph, not an improvisation. §5 holds the paragraph.

**2. A check on whether the territory is actually unoccupied.**
§2c found that "multi-agent as context-scaling" is a four-year lineage
and A2's novelty had to move. The parallel risk on A1 is that industry
has quietly shipped continuous agents while the academic literature
looks empty. It has not — but the reason it has not is itself an
argument that needs answering, which is §3b.

---

## 2. OpenHands / Agent Canvas (checked 2026-09-10)

### 2a. What they ship

**Artifact-level** (fetched `raw.githubusercontent.com/OpenHands/
OpenHands/main/README.md`): Agent Canvas is "the self-hosted developer
control center for coding agents and automations." A separate
**Automation Server** lets users "create automations and workflows that
integrate with Slack, GitHub, Linear, and more. Run on a schedule or in
response to webhook events." Deployment spans local machine, Docker,
VM, and cloud; the Agent Server API accepts multiple backends at once.
The harness underneath is swappable — Claude Code, Codex and Gemini CLI
connect through the Agent Client Protocol (ACP).

**Snippet-level** (search summaries of `openhands.dev/blog`, domain
blocked — do not quote in a document without re-fetching): the June 2026
Agent Canvas launch positions this as turning "coding agents into a
self-hosted, always-on engineering team," with the always-on property
explicitly attached to *moving off the laptop* — "when a workflow needs
to keep running after you close the laptop, you connect the same
interface to a remote VM or to OpenHands Cloud."

### 2b. The architecture, and the one fact that settles the comparison

**The orchestration/execution split** (fetched
`raw.githubusercontent.com/OpenHands/automation/main/README.md`): the
automation service "owns automation definitions, cron scheduling,
webhooks, run history, dispatch, and sandbox lifecycle orchestration,"
while "the Agent Server and OpenHands/software-agent-sdk execute the
agent conversations." The PyPI listing for `openhands-automation` 1.10.0
describes the same two triggers — cron and webhook — plus dispatch, run
lifecycle, and run history.

**The settling fact** (fetched, OpenHands/OpenHands issue #13275, the
automations RFC): **"Each run creates a real `AppConversation`"**, and
`AutomationRun` carries a `conversation_id` per execution. The RFC
contains no discussion of reusing a conversation, resuming state, or
sharing memory between runs. All trigger sources — GitHub, GitLab,
cron, manual "Run Now" — take an identical execution path: run code in
a fresh cloud sandbox. Cron is not a special mode; it is one more
webhook source.

So the noun in "always-on agent" refers to the **host**, not the agent.
A VM or cloud backend stays reachable so a *trigger* can land while the
laptop is shut. Between triggers, no agent process is running and
nothing is being thought about.

### 2c. What I could not check, stated as such

- The SDK's persistence story. `docs.openhands.dev/sdk` and the SDK
  paper (arXiv 2511.03690) are both blocked; the `software-agent-sdk`
  README I did fetch says nothing about pause/resume, event-stream
  persistence, or long-running agents. **Absence of documented
  continuity is not proof of its absence** — the SDK may well persist
  and resume a conversation. What the RFC establishes is narrower and
  sufficient: the *automation layer* does not reuse one.
- Whether users in practice carry state across runs. The search
  summaries indicate the intended pattern is explicit: deterministic
  code in the run's script bundle handles "polling, deduplication,
  state management," with the agent reserved for judgment. That is
  state written **by hand, into external systems** — the repo, the
  issue tracker, Slack — not accumulated cognition.

---

## 3. Availability vs. continuity

| | OpenHands automations | This system |
|---|---|---|
| What "always-on" names | the host stays reachable | the process keeps thinking |
| What starts work | cron or webhook | the lane ladder — including the branch where *nothing happened* |
| Unit of execution | a fresh conversation per run (RFC #13275) | a cycle inside one continuous entity |
| Continuity across runs | run-history rows; any real state you write yourself | SQLite *is* the identity — goal DAG, `memory_entries`, append-only deliberation journals, boot-time git-log ingest |
| Restart semantics | not a concept; runs are ephemeral by design | self-resubmit `RESUBMIT_BUFFER=1800`s before the 172800s Slurm walltime (`run_cognitive.py:78`, `:3915`); watchdog resubmits on stale heartbeat (`watchdog.sh:735`). The process dies routinely; the entity does not |
| Cost bounding | cron bounds it for free | self-imposed dampers: `DELIBERATION_PACE_S=900`, `RESTRATEGIZE_COOLDOWN_S=7200`, `STRUCTURAL_FLAG_COOLDOWN_S=3600`, `STALE_LEAF_REVIEW_COOLDOWN_S=21600`, structural budget 3-per-10-iterations |
| Output discipline | the workflow's push to Slack/GitHub *is* the deliverable | every Jason-facing send passes the Locutus door — quiet hours 20:00–09:00, salience gate, one living draft (LOCUTUS_SPEC) |

The structural inversion is one line of code. `run_cognitive.py:749` is
a bare `while True:` at `IDLE_POLL_INTERVAL = 5`, and the branch that
matters is the one at ~`:922–975`, taken when there is no active project
and no unread message:

```
structural cycle → deliberation cycle → idle triage cycle → sleep(5)
```

**The absence of an external event is itself a dispatch condition.**
That is the exact complement of an automation service, whose entire job
is to convert events into runs.

### 3a. The idle-triage lane is the evidence this is hard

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

This is worth a paragraph in the writeup on its own terms. It is the
persistence axis's version of the project's standing failure mode
(CLAUDE.md §"proxies vs. the thing itself"): *silence read as calm.*

### 3b. The honest reading — why the territory may be empty

Their design **cannot drift, because it cannot act unprompted.** A
system that only wakes when cron says so has no opportunity to talk
itself into anything, which is why it needs no goal DAG with
falsifiable `done_condition`s, no grounding gates, no consolidator, no
promote-and-confirm. Ephemerality is doing real safety work there, not
merely missing a feature.

The costs run the other way too, and they are on the record here rather
than hypothetical. `STRUCTURAL_FLAG_COOLDOWN_S` exists because job
617798 burned ~100 API calls/hr re-inspecting an unchanged drift-flag
set — a failure mode structurally unavailable to a triggered system.
The Locutus door exists because something that thinks all night would
otherwise message all night.

So the fair statement is: **industry convergence on trigger-driven
ephemeral runs is weak evidence of novelty and moderate evidence of
cost.** It does not show nobody thought of continuous agents; it shows
the continuous design imports an entire class of problems — unprompted
dispatch, self-pacing, drift, output suppression — that the triggered
design gets to skip. Which is the same shape as §2d's honest risk, and
the same answer: #28's thesis already says grounding is the *enabling
condition* for accumulation. OpenHands is what the tradeoff looks like
taken from the other end.

### 3c. Rhetorical control condition, not an experimental one

Tempting framing, worth using carefully: OpenHands is close to a
**natural control** for A1. Same substrate class (LLM agents doing
software work), same self-hostability, multi-agent-capable, comparable
harnesses via ACP — and *no accumulation across runs*. The delta
between the two designs is close to the single variable A1 claims
matters.

It is not a usable experiment: different tasks, different operator, no
matched token budget, no shared benchmark — precisely the controls
Kim et al. supply and §2b names as chapter 8's template. Use it as
framing in the introduction; chapter 8 remains the experiment.

### 3d. What is worth taking (observation, not a queue item)

Their **Automate view** — every automation on a backend, its config,
its run history, its lifecycle, in one operator surface. The equivalent
here is `cycle_summary` rows plus job logs plus `inspect_state.py`, and
the project's own incident record is unkind about that: a monitor
tailing a dead job's log converted "I am not watching" into "all is
calm" for four hours (CLAUDE.md). A run-history view is the artifact
that failure mode argues for. Noted here as an observation; not opened
as an item.

---

## 4. Verification debts

1. **Re-fetch the blocked OpenHands sources** with open egress:
   `openhands.dev/blog/introducing-agent-canvas`,
   `openhands.dev/blog/ai-agent-workflow-automation`,
   `docs.openhands.dev/openhands/usage/automations/*`,
   `docs.openhands.dev/sdk`, and arXiv 2511.03690 (the SDK paper).
   Upgrades §2a's positioning quotes and closes the §2c gap on whether
   the SDK itself persists conversations.
2. **Check the other platforms before claiming a pattern.** Nothing in
   this file licenses a general claim about the industry — only
   OpenHands was read. Unchecked, in rough order of relevance to A1:
   Devin, Cursor background agents, GitHub Copilot coding agent,
   Claude Code's own scheduling/Routines, Lindy, Zapier Agents,
   Sierra. The specific question to ask each: *does anything dispatch
   work in the absence of a trigger, and does state accumulate across
   dispatches?*
3. **Date-stamp on re-check.** This is a moving product surface; the
   Agent Canvas launch is June 2026 and the August 2026 release notes
   already changed the automation UX. An entry here is a snapshot, not
   a standing fact.

---

## 5. The paragraph, for reuse

> Contemporary agent platforms describe themselves as "always-on," but
> the term names host availability rather than agent continuity. In
> OpenHands' Agent Canvas, an automation service "owns automation
> definitions, cron scheduling, webhooks, run history, dispatch, and
> sandbox lifecycle orchestration," while a separate agent server
> executes the work; each firing — cron, webhook, or manual — takes an
> identical path and "creates a real `AppConversation`," with no
> documented reuse of conversation state between runs. The system is
> always *reachable*, so that a trigger may land while the operator is
> away; between triggers nothing executes. The system described here
> inverts that: a single process holds one active project, and the
> absence of an external event is itself a dispatch condition, routing
> otherwise-idle cycles into structural repair of its own goal graph,
> paced multi-cycle deliberation, or triage. Continuity is not a
> retained conversation but a persistent store — a goal DAG, distilled
> memory entries, append-only deliberation journals — across a process
> that is expected to die and be resubmitted. The distinction is not
> incidental: an agent that acts only when triggered cannot drift, and
> the machinery this work is chiefly about — grounding gates, output
> salience, self-pacing dampers — is the cost of giving that up.

*(Sources for the quoted phrases, all fetched 2026-09-10:
`github.com/OpenHands/automation` README; OpenHands/OpenHands issue
#13275. Re-verify before submission per §4.1.)*
