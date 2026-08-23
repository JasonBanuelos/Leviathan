# Empty-stream fault — investigation notes (2026-08-21, overnight)

Status: **diagnosed, not fixed.** No code change applied. Proposed patches
at the bottom, none of them deployed.

## Symptom

```
RuntimeError: Streaming response was empty after 6.9s — 219 chunks received.
```

Raised at `agents.py:2468`, at the tail of `_call_api_streaming`, when the
accumulated `content` is empty after the stream closes. Kills the cycle;
`run_cognitive.py` catches it, sleeps 10s, and retries.

First seen on the qdndo1 deploy (jobs 719112 / 719115). Not seen under the
retired Kimi-K2.6 lineup.

## What the data says

Parsed every `[API Call]` / `streaming complete` pair across both jobs,
**all roles**, 160 calls:

| msgs | calls | empty |
|-----:|------:|------:|
| 2–12 | 89 | **0** |
| 13 | 64 | **4** |
| 14–22 | 5 | 0 |
| 24 | 1 | **1** |

By role: brainstormer 4/119, worker 1/13, consolidator 0/5,
knowledge_scout 0/23.

**The fault occurs only in deep conversations.** Eighty-nine calls at
msgs≤12 produced zero empties. Both failure sites are deep: msgs=13 (the
brainstormer's trimmed state) and msgs=24 (a worker mid-task).

`msgs=13` is exactly and only the brainstormer's trimmed state —
`BRAINSTORMER_KEEP_LAST_MESSAGES = 10` and
`_prune_brainstormer_messages` (`agents.py:1282`) returns
`head(2) + placeholder(1) + tail(10)` = 13. But that appears to be
incidental: 13 is simply where the brainstormer spends all of its deep
turns. The worker hit the same fault at 24, nowhere near a trim.

**Corrected rate.** An earlier pass reported 15% at msgs=13 from partially
parsed logs. Full parse gives **4/64 ≈ 6%** at msgs=13, and ~4% across all
calls. Use these numbers.

Ruled out:

- **Prompt size.** The four empties are 61k–70k chars. Calls at 77k, 78k,
  85k and 85.8k chars all succeeded. Size does not predict it.
- **Token-budget truncation.** The empties emit *short* reasoning
  (284 / 898 / 1070 / 2350 chars) and then stop. Successful calls that
  reasoned heavily ran 3,001 / 13,259 / 13,874 chars and still produced
  content. The model is not running out of room — it is concluding.
- **Universality.** An out-of-band probe (8 calls, same model, same
  temperature, same `json_object` + `stream=True` shape, short prompt)
  returned 0/8 empty, all `finish_reason=stop`. The fault needs the real
  conversation state, not just the model.

## Hypothesis TESTED and REJECTED: trim adjacency

The trim always produces **adjacent user-role turns** at `messages[1]`
(initial user prompt) and `messages[2]` (the elision placeholder, built
with `"role": "user"`). That looked like a real smell — a model handed two
consecutive user turns can read the exchange as already satisfied, and
"short reasoning burst, zero content" is what that looks like on the wire.

It does not survive testing. I ran a 40-call interleaved A/B against ARC
reproducing the exact 13-message trim shape — `head(2) + placeholder(1) +
tail(10)`, alternating assistant tool-calls and user results — with the
only difference being the placeholder's role:

- **arm A** `role="user"` (current behaviour)
- **arm B** `role="assistant"` (the proposed fix)

**Result: 0 empties in either arm.** Against a 6% base rate, ~2 were
expected. The synthetic shape does not reproduce the fault at all, so the
experiment says nothing about A vs B — it says the *structure* is not the
trigger. Adjacency is not supported, and patch P3 below should not be
shipped on this reasoning.

What that leaves: the fault needs a genuinely deep conversation carrying
**real accumulated content** — actual system prompt, actual tool output,
actual trajectory — not merely 13 message objects. My filler was
synthetic and shallow. That is consistent with the worker failing at
msgs=24 with real task context.

I could not isolate it further offline without reproducing the full
brainstormer prompt stack, which is a bigger job than it is worth when
production will answer directly.

## ✅ ANSWERED 22:56 — `finish_reason='stop'`

Patch 01 went live in `9441a62` (job 719130) and the fault occurred within
nine minutes, instrumented:

```
[API Call] worker | model=Kimi-K3-thinking-high | chars=33307 msgs=10
[API Call] streaming complete in 3.9s (111 chunks, 0 chars content,
           448 chars reasoning, finish_reason='stop')
[API Call] ⚠️  EMPTY content (finish_reason='stop', 448 chars reasoning)
           — retrying once before failing the cycle
[API Call] streaming complete in 5.6s (180 chunks, 429 chars content,
           273 chars reasoning, finish_reason='stop')
[Executing]: cd ~/Leviathan && nl -ba run_cognitive.py | awk ...
[Worker Step 6/30]
```

Two results in one event.

**1. The retry works.** A worker cycle that would have died instead
continued to step 6 of 30. First occurrence in production, recovered.

**2. The cause is NOT token-budget truncation.** `finish_reason='stop'`,
not `'length'`. The model is not running out of room mid-reasoning — it
emits a short reasoning burst, decides the turn is complete, and returns
nothing. That kills the "raise max_tokens" family of fixes outright.

What that leaves: something makes the model believe the turn is already
satisfied. Structure is ruled out (the A/B below). Size is ruled out (the
ladder below). Depth correlates but a worker hit it at msgs=10 here, which
is shallower than the msgs≥13 pattern seen in 719112/719115 — so depth is
softer than it looked too.

**The strongest surviving hypothesis is the schema.** `_call_api_streaming`
appends the response model's JSON schema verbatim as a system message, and
for `BrainstormerAction` that is **21,122 chars across 41 properties** —
roughly 100x the ~200-char schema every clean probe used (0 empties in 74
calls). A probe isolating that variable was written
(`probes/probe_schema.py`) and started, but stopped after 2 clean calls
when it became clear it was queuing ~2.5 min/call against ARC's
10-concurrent cap and competing with the live pipeline. Worth finishing
when the pipeline is idle.

## The one datum that would settle it (ANSWERED above — kept for context)

**`finish_reason` on a failing call.** `_call_api_streaming` never reads
it, so it is absent from the logs and from the exception. It separates
"model hit its token budget mid-reasoning" (`length` → raise the budget)
from "model stopped cleanly having emitted nothing" (`stop` → a
prompt/state problem). Every probe I ran returned `stop`, but no probe
reproduced the fault, so that tells us nothing about the failing case.

This is why **P1 (instrument) is the recommended next step** rather than
any speculative fix: deploy it and the next occurrence answers the question
for free.

## Second, unrelated fault — the ARC 500s

Job 719115 iterations 2 and 3 failed with `APIError: Internal server error`
— ARC-side 500s, not the empty-stream fault. **On the first four iterations
of 719115 these were the dominant failure, not the trim bug.** Two distinct
intermittent faults are in play; do not conflate them when reading the log.

### Hypothesis tested and REJECTED: request size

The obvious theory was that the 500s track request size — the pipeline
sends 56k–85k char prompts while a small out-of-band probe returned 13/13
clean. It does not hold:

- **Production logs.** Among sequential brainstormer calls, the ones that
  died un-terminated were 56,174 / 64,330 / 72,700 / 76,912 chars — while
  *completed* brainstormer calls run to 85,796. The distributions overlap
  almost entirely; size does not separate success from failure.
- The 500s therefore look like genuine upstream intermittency, not a
  size or context-length cliff. No local fix follows from this. Retry is
  the correct response, and the pipeline already retries.

### ⚠️ Methodology warning for whoever reads the logs next

`knowledge_scout` **fans out concurrently** —
`ThreadPoolExecutor(max_workers=SCOUT_FANOUT_CAP)` with `as_completed`
(`run_cognitive.py:3321`). Its `[API Call]` and `streaming complete` lines
therefore interleave in the log, and any script that pairs them
sequentially will report scout calls as "unterminated" that completed
perfectly well. My first pass made exactly this error and briefly showed
5k-char calls failing at the same rate as 70k-char ones.

Only the **brainstormer** is sequential enough for naive log pairing. Filter
by role before drawing any conclusion from call/completion pairs.

## ⚠️ The number that actually matters (larger sample, 22:00)

Re-measured over 201 calls in job 719115 — **the per-call rate is only 4%
(8/201) and roughly uniform above msgs≈8** (0/66 at msgs 2–6; 8/135 at
msgs≥8). The earlier "only at 13 and 24" reading was small-sample noise;
msgs=13 dominates the counts simply because that is where most brainstormer
calls sit.

**But a 4% per-call rate is a ~60% per-ITERATION failure rate**, because one
empty response aborts the whole cycle and an iteration makes ~14 API calls:

```
P(call empty)          = 0.04
P(iteration survives)  = 0.96^14  ≈ 0.57   → ~43% fail
observed               = 8 of 13 completed iterations failed ≈ 62%
```

That is the entire reason the system looks like it is falling over while
each individual call is 96% fine. Iterations 8, 9, 11, 12 and 13 all died
this way in a twenty-minute stretch.

**This reorders the patches below.** P2 is no longer a nice-to-have that
"reduces an 8–15% fault" — it is the difference between a system that fails
most cycles and one that completes them:

```
with one in-call retry:  0.04^2 = 0.0016
P(iteration fails)    =  1 - 0.9984^14 ≈ 2%
```

**~60% → ~2% per-iteration failure, from a single retry.** Ship P2 first.

## Proposed patches (NONE APPLIED)

**P2 — make the fault non-fatal. DO THIS FIRST.** In
`_call_api_streaming`, when `content` is empty, retry once in-call before
raising. Provider-agnostic, fixes the symptom regardless of which theory is
right, and the arithmetic above says it recovers most of the system's
throughput on its own. Patch 01 implements this.

**P1 — instrument (bundled into the same patch).** Capture `finish_reason`
and include it in the completion log line and the `RuntimeError`. Without
it the next investigation starts where this one did. Free, and it rides
along with P2.

**P3 — the adjacency experiment.** Give the placeholder `"role":
"assistant"`, or fold its text into `messages[1]`, so the trim stops
emitting two consecutive user turns. This is a hypothesis test, not a known
fix — pair it with P1 so the result is measurable.

**Not recommended:** raising `BRAINSTORMER_KEEP_LAST_MESSAGES` to dodge the
trim. It only moves the cap; the conversation still trims eventually, and it
raises cost on every call to do so.

## Related, already fixed

The reason this mattered tonight was `run_cognitive.py`'s consecutive-error
counter, which ratcheted instead of resetting (17 `continue` statements
skipped the reset) and would have shut the pipeline down inside ~70 minutes.
Fixed in `55c58f4`. That fix makes this fault survivable; it does not
address the fault itself.

## 2026-08-22, 21:45 — a deterministic reproducer, finally

The idle triage lane (`a9a2d6d`) accidentally produced the clean test case
this document lacked all day.

```
triage cycles run:        7
triage cycles failed:     5   (~70%)
prompt on every one:      msgs=2, chars=56174  — BYTE-IDENTICAL each time
```

Each cycle already contains the in-call retry from `9441a62`, so a failed
cycle means **both** attempts came back empty. Half the cycles losing both
attempts puts the per-call empty rate for this one prompt at roughly
**70%**, against a ~4% baseline everywhere else in the same run.

### What this rules out

- **Conversation depth.** These are `msgs=2` — the shallowest possible
  cycle. The earlier "only in deep conversations" reading is dead.
- **Prompt size.** 56,174 chars sits comfortably inside the range that
  succeeds elsewhere (structural cycles at 64–72k pass routinely; the
  out-of-band ladder was clean to 90k).
- **Randomness.** Same bytes in, ~70% failure out, repeatedly.
- **Provider health.** Structural cycles in the same run: 1 dispatched, 0
  failed. Workers completed a 30-step run.

### What it points at

Content. Something specific to the no-root triage prompt provokes
reasoning-only responses at a rate an order of magnitude above baseline.
The strongest untested candidate remains the one named above: the 21,122
char / 41 property `BrainstormerAction` schema appended verbatim as a
system message — but note that schema is on EVERY brainstormer call, so it
cannot be the whole story on its own. Something about its interaction with
the triage context is the thing to isolate.

### How to test it tomorrow

`probes/probe_schema.py` (in `~/leviathan_salvage/20260821-predeploy/`) was
written for this and stopped after 2 clean calls only because it was
competing with the live pipeline for ARC's 10-concurrent cap. Run it with
the pipeline stopped. Better still, replay the actual triage prompt: it is
reproducible from a no-root context build, and varying ONE element at a
time against a 70% failure rate needs very few samples to be conclusive.

### Operational note

The lane still works, just slowly — it succeeds ~30% of the time and
retries every `IDLE_TRIAGE_PACE_S` (900s), so the system continues to pick
up work, at a fraction of the intended rate. Cost is roughly 2 wasted calls
per 15 minutes while it is idle. Tolerable, not acceptable long-term.
