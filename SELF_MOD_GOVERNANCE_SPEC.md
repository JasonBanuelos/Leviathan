# Self-Modification Governance — Behavioral-Health-Gated Rollback (Spec)

*Forward spec for a future session. Builds on the Promote-and-Confirm MVP
(`PROMOTE_CONFIRM_MVP_SPEC.md`) and the §12 git-integration reframe. Not yet
implemented. Larger and more open than the MVP — read §3 (the principle) before
the mechanics.*

## 1. Why this exists

The system self-modifies at **high volume — too often for per-change human
review** (Jason's words). The MVP gives it a reliable *promote-and-confirm* path
and §12 makes git the safety/audit substrate (a `stable` tag + auto-rollback).
But crash-loop rollback only catches changes that **crash**. A system tuning its
own prompts can degrade *while still running clean* — quietly get worse at its
job. So "known-good" can't mean "didn't crash"; the `stable`-tag advance and the
rollback trigger must be gated on **behavioral health**. This spec defines that
gate.

## 2. The hard part (named honestly)

Behavioral quality is **multi-dimensional and partly subjective** — you can't
collapse "is it getting better at being itself?" into one trustworthy number,
and some dimensions (judgment, research taste, how well it talks to Jason) resist
objective measurement entirely. A naive "health score" would be gameable and
wrong.

## 3. The resolving principle

**Gate on the objective anchors; let the proxies advise; keep humans for the
rest — and bias toward safety with asymmetric strictness.**

- **Objective anchors gate.** Jason named three measurable ground-truths:
  (1) **SWE-Bench success**, (2) **consistently delivering apps/features he
  asks for**, (3) **landing self-modifications he asks for**. Rollback decisions
  key on regressions in *these*, because they're defensible and hard to game —
  not on "seems worse."
- **Proxies advise.** The cheap `cycle_summary`/§38 observables are continuous
  early-warning, never the authoritative gate (noisy, gameable).
- **Humans own the unobjectifiable.** The governance gates only on the objective
  subset; the subjective dimensions stay Jason's periodic, *reactive* judgment —
  made cheap by the flight-recorder (§12: provenance commits + `arc-live`), so he
  can spot-check and pin/revert when his judgment flags something. We do **not**
  pretend to objectify what can't be.
- **Asymmetric strictness (safety bias).** Be *eager* to detect regression and
  fall back to known-good; be *conservative* about declaring a new state "better"
  and advancing `stable`. A false "this is an improvement" that's actually worse
  is the dangerous failure; excess caution just slows progress.

## 4. Signal taxonomy (grounded in existing substrate)

**Tier 1 — cheap proxies (continuous, advisory).** Already recorded:
`cycle_summary` (db.py:353) columns — `steps_used` (→ step-ceiling-hit rate),
`terminal_status` (→ None-return / failed-cycle rate), `wall_seconds`,
`max_pct_80k`, `spawn_scouts_count`, `scout_avg_confidence`,
`scratchpad_delta_chars`, `error`; plus the §38 deferred-gap observables
(recognize-act, diffuse-mode, concurrent-leaf) and `drift_flag_flux`. The §38.5
"measure the distribution before acting" discipline applies — these warn, they
don't gate.

**Tier 2 — objective anchors (periodic, authoritative).** The three below. The
SWE-Bench harness already exists (`env_adapter.py` → `swe_bench`:
clone/checkout/apply_patch/run-tests), so canaries are feasible.

## 5. The three objective anchors

### 5.1 SWE-Bench canary (the gold oracle)

- A **fixed, held-out** set of N SWE-Bench tasks the system does NOT see as work
  (so it can't overfit). A dedicated harness (`run_canary.sh`-style sbatch job)
  checks out a given commit, runs the N tasks with that commit's prompts+code,
  and writes a scorecard keyed to the **commit SHA**.
- **Baseline** = the `stable` tag's canary pass-rate (stored in the tag
  annotation or a DB row keyed by SHA). A candidate (HEAD) is compared to it.
- **Statistical honesty:** N small → binomial noise. Require a regression to
  exceed the noise band (~2σ) **and** persist across two consecutive canary runs
  before it counts — avoids flapping on luck.
- **Rotate** the held-out set periodically so the system can't overfit to a
  fixed canary over time.

### 5.2 App / feature delivery success

- Hard to fully objectify per-app, but two real signals: **(a) build/test pass**
  of delivered artifacts (objective), and **(b) Jason's accept/rework/reject**
  on delivery tasks (a cheap human label — the only human signal in the loop,
  and a coarse one). Track a rolling delivery-success rate.
- Optional **delivery canary:** a small fixed set of "build this small app with
  these acceptance tests" tasks, re-run like the SWE-Bench canary, fully
  objective via the acceptance tests.

### 5.3 Self-modification-request fulfillment

- The MVP's `confirm_change` already answers *did it deploy*. This anchor adds
  *did it work*: a self-mod aimed at behavior X should be validated by measuring
  X afterward. Example from job 537173 — "require concrete evidence" → measure
  the rate of workers actually producing concrete-evidence artifacts before/after;
  if the metric didn't move, the change failed even though it deployed.
- Mechanism: a self-mod request may carry an explicit **success signal** (a
  measurable target); governance tracks it over a post-deploy window. Best-effort
  — not every change has an easy metric; those fall back to deploy-confirm +
  proxy watch.

## 6. The gating state machine

State: `stable` tag (last blessed commit + its baseline scorecard); HEAD
(candidate, accumulating self-mods).

- **Advance `stable` → (near) HEAD** when ALL hold over a health window:
  (a) no crash-loop; (b) Tier-1 proxies within tolerance of baseline;
  (c) latest Tier-2 canary ≥ baseline within noise. Conservative: requires
  sustained evidence, not one good run.
- **Roll back to `stable`** when ANY: crash-loop (existing watchdog trigger);
  Tier-2 canary regresses past the noise band on two consecutive runs; or a
  Tier-1 proxy craters past a hard early-warning floor (fast stop, then verify
  with a canary).
- **Baselines travel with the tag:** advancing `stable` updates the stored
  scorecard, so "regression" is always defined against the last known-good.

## 7. Attribution — which self-mod broke it

Between `stable` and HEAD there may be many self-mod commits. Because the MVP
gives each a **provenance commit**, run `git bisect run <canary-harness>` with
the SWE-Bench canary as the automated test → it pinpoints the offending commit,
which can then be `git revert`ed surgically instead of nuking everything since
`stable`. (This is the payoff of MVP §12 items 1–2 + per-change commits.)

## 8. Safety boundaries (critical)

- **Grader separation — the system must not be able to tune its own report
  card.** The self-modifiable surface (prompts/, some code) must EXCLUDE the
  governance layer: canary task sets, the scoring/eval harness, the rollback and
  `stable`-tag logic. The watchdog's promote step enforces a **denylist**:
  refuse to promote a staged change touching governance files — those are the
  rare human-reviewed exception. Without this, the system can "improve" by
  weakening its grader (reward hacking). This extends the MVP's
  `request_promotion` path allowlist.
- **Anti-Goodhart:** authoritative gates are held-out, rotating canaries with
  objective oracles (tests pass or don't) — hard to game without actually being
  good. Proxies, which *are* gameable, never gate.

## 9. Cost & cadence

SWE-Bench canaries are expensive (each task = a full agent loop + API budget).
Tiered: a **smoke canary** (1–2 tasks) frequently for fast early-warning; a
**full canary** (10–20 tasks) on a slower cadence (e.g. after a batch of M
self-mods or daily) for tag decisions. Budget-gated through the 1d rate limiter.
Honest tradeoff: governance has its own compute cost; cadence trades freshness
against budget.

## 10. Open decisions (Jason)

1. **Canary set size / source** — which held-out SWE-Bench tasks, how many, and
   the rotation policy. (Drives both cost and statistical power.)
2. **Smoke vs full cadence** — how often each runs.
3. **Delivery acceptance signal** — is a lightweight Jason accept/reject on
   delivery tasks acceptable as the one human label, or do we lean on delivery
   canaries to keep it fully autonomous?
4. **Governance denylist scope** — confirm the exact set of files that are
   off-limits to self-modification (the grader-separation boundary).
5. **Who executes** — extend the watchdog (already does promote/rollback/git) vs.
   a separate "governor" component it calls.

## 11. Phasing

- **Phase A (foundation):** `stable` git tag + crash-loop rollback ported to git
  (from §12); grader-separation denylist in the promote path. Cheap, high-safety,
  no canary yet.
- **Phase B (objective gate):** SWE-Bench canary harness + scorecard keyed to
  SHA + baseline-on-tag; advance/rollback on canary regression; bisect
  attribution.
- **Phase C:** delivery + self-mod-intent anchors; Tier-1 early-warning floors;
  `inspect_state` health/scorecard view.

## 12. Components / files (sketch)

| Piece | Where |
|---|---|
| `stable` tag advance/rollback + baseline store | watchdog or new `governor` |
| Grader-separation denylist | promote path (watchdog + MVP `request_promotion`) |
| SWE-Bench canary harness + scorecard | new `run_canary.sh` + `swe_bench` reuse |
| Tier-1 proxy rollups | over `cycle_summary` / §38 observables |
| Self-mod-intent success signals | extend the change-request record (MVP sidecar/Phase-2 table) |
| Health/scorecard surfacing | `inspect_state.py` new subcommand |

## 13. What this explicitly does NOT do

Objectify the unobjectifiable. Judgment, taste, and communication quality are
not gated automatically — they stay Jason's reactive call, supported by the
audit trail. The autonomous gate covers the objective subset only; that subset
is what makes high-volume self-modification *safe enough to run unsupervised*,
not *fully self-governing*.
