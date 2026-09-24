# Incident cause classification — which failures a better model removes

*Opened 2026-09-24 for writeup/PRELIM_SKELETON §1 (#28). The question:
the thesis says grounding stays necessary as models improve. Jason's
objection: if the failures come from a model tendency, labs will train
the tendency out and the claim goes stale. This file sorts the recorded
incidents by cause, to see how much of the record a better model would
remove.*

*§1-§3 were written and committed **before** any incident was read for
this purpose, so the scheme could not be fitted to the data (commit
subject: "Incident classification: pre-registered scheme"). §4 onward
came after.*

---

## 1. Scheme

**Unit.** One incident is one distinct failure mechanism that a source
names concretely: a job id, a row, a log line, or a code site. The same
mechanism reported in two documents counts once, citing both. Each
incident must involve a divergence between what the system (or its
builder) believed or reported about its state and the actual state, or
an action that failed to have its intended effect without the failure
showing. Pure latency, missing features that caused no false belief,
and design proposals are excluded.

**Two populations, tallied separately.**
- **S — the system.** Its model seats (brainstormer, worker, reviewer,
  consolidator, scouts, Locutus) and its machinery (DB, watchdog,
  scheduler, prompts, context builder).
- **B — the builders.** Claude sessions building and auditing it. They
  run on models trained for honesty, so they test a different question:
  whether honesty alone is enough.

**Three questions per incident, answered from the source text:**

- **Q1 — evidence.** When the false belief formed or the wrong action
  was taken, did the acting model have evidence against it through
  channels it already had? "Had" means the evidence was in its context,
  or one tool call it was equipped and prompted to make would have
  returned it. Answer *yes*, *no*, or *n/a* when no model decision is on
  the causal path.
- **Q2 — mechanism.** Did a property of the system (infrastructure,
  code, schema, prompt, scheduling, a step or size cap) make the
  failure possible or keep it silent, whatever the model chose?
  *yes* / *no*.
- **Q3 — counterfactual.** Would a better model in the same seat, with
  the same channels, have avoided it? "Better" means more capable, more
  honest, more diligent: everything training can improve. *yes* / *no*
  / *partly*.

**Classes:**

| Class | Rule | What it means for the thesis |
|---|---|---|
| **Md** — model, disposition | Q1 yes, Q3 yes; the model claimed or acted without checking, or satisfied a proxy instead of the goal | Training can remove it. The part Jason's objection is about. |
| **Mc** — model, capability | Q3 yes; the model misunderstood, malformed output, or could not do the task | Removed by capability, not honesty. Also retires. |
| **J** — joint | A model choice triggered it **and** a system hole made it silent or rewarded it (Q2 yes); Q3 partly | A better model lowers the trigger rate. The hole passes the same outcome from any source: another model, a script, a person. |
| **W** — world | Q1 no or n/a, Q3 no; the model's belief matched everything it could see, or no model decision was involved | Unaffected by model improvement. Only an independent check catches it. |
| **U** | The record does not say enough | — |

**Confidence**, per incident: **high** if the source states the
mechanism and cites the site or row; **medium** if the class is
inferred from the source's account; **low** otherwise.

## 2. Sources, fixed before reading

GROUNDING_SPEC §1-§2 (618486); GROUNDING_AUDIT; STAGE_1_FAILURE_AUDIT;
INCIDENT_REPORT; VITALS_SPEC §1; ENGINEERING_PRACTICE §8, §9, §10 and
§11 (the manifest truncation); every file in docs/audit/; OPEN_ITEMS
entries that describe an incident (#4, #8, #19, #23, #24, #34-#41,
#44); CLAUDE.md's table. The briefing is read only where one of these
cross-references it.

## 3. Priors, stated so they can be wrong

- **Prior 1.** In population S, W + J outnumber Md. If Md is the
  majority, the durable part of the thesis is smaller than PRELIM §1
  will claim, and it has to say so.
- **Prior 2 (a correction, made before reading).** In the 2026-09-24
  conversation the assistant said CLAUDE.md's builder errors show that
  honesty training does not fix this failure class. Under this scheme
  that was too strong. A builder error where the evidence was one query
  away is **Md**: the builder was honest but not diligent, and
  diligence is trainable. The expected result is that B is mostly Md,
  which would support the objection rather than answer it.
- **Prior 3.** J is where most of the thesis-relevant incidents sit:
  a model choice plus a hole that would pass the same outcome from any
  source.
