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

Parsed every `[API Call]` / `streaming complete` pair across both jobs
(61 brainstormer calls):

| msgs | calls | empty | rate |
|-----:|------:|------:|-----:|
| 2  | 7  | 0 | 0% |
| 4  | 7  | 0 | 0% |
| 6  | 7  | 0 | 0% |
| 8  | 7  | 0 | 0% |
| 11 | 7  | 0 | 0% |
| 13 | 26 | 4 | **15%** |

**`msgs=13` is exactly and only the trimmed state.**
`BRAINSTORMER_KEEP_LAST_MESSAGES = 10`, and
`_prune_brainstormer_messages` (`agents.py:1282`) returns
`head(2) + placeholder(1) + tail(10)` — so `2 + 1 + 10 = 13`. Every call at
13 has been through the trim; every call below it has not.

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

## What is NOT established

The trim always produces **adjacent user-role turns** at `messages[1]`
(initial user prompt) and `messages[2]` (the elision placeholder, which is
constructed with `"role": "user"`). That is a real smell — a model handed
two consecutive user turns can read the exchange as already satisfied, and
"short reasoning burst, zero content" is what that looks like on the wire.

But adjacency is **constant** at msgs=13 while the fault is **15%**. So it
cannot be the whole trigger. Something in the varying 10-message tail
decides it. Do not treat the adjacency theory as confirmed.

The single most useful missing datum: **`finish_reason` on a failing call.**
`_call_api_streaming` never reads it, so it is absent from the logs and from
the exception. Capture it before theorising further.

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

## Proposed patches (NONE APPLIED)

In recommended order.

**P1 — instrument (do this first, it is free).** Capture `finish_reason` in
the streaming loop and include it in both the completion log line and the
`RuntimeError`. Without it the next investigation starts where this one did.

**P2 — make the fault non-fatal.** In `_call_api_streaming`, when `content`
is empty but `reasoning` is non-empty, retry once in-call before raising.
This is provider-agnostic and fixes the symptom regardless of which theory
is right. Cheapest real win: an 8–15% per-call fault becomes ~1–2%.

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
