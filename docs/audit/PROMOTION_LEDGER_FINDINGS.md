<!-- Leviathan-Origin: audit-session goal=promotion-ledger-investigation 2026-09-02 -->

# Findings — how the self-modification ledger came to close its own open records

*Investigation run 2026-09-02 against the live ARC checkout, read-only. No
fixes, no staging, no promotion, no watchdog restart, no DB writes. Answers
the Q1–Q5 of `docs/audit/PROMOTION_LEDGER_INVESTIGATION.md` (fetched from
`origin/claude/fable-project-discussion-dchehn`, never merged).*

**One-line answer.** Two brainstormer-commissioned **worker** tasks authored
the changes, four minutes apart from their promotes, on a legitimate and
defensible motive (a ledger record that could never terminate). Neither
change was ever recorded in the ledger, because the watchdog promotes on the
*presence of a file in `.staged/`* and never consults the ledger — the system
itself later named this "ghost-promotion." The reasoning survives **in full**
for both. Jason was told about the mechanism in two `[RESTART_REQUEST]`
messages, and was **never** told about the one record the new logic actually
terminalized.

---

## 0. Timezone, stated once

`data/cognitive_run.db` stores timestamps in **UTC**. Git commits on this
branch are stamped **EDT (-04:00)**. Every apparent four-hour discrepancy
below is this and only this. Worked example: `task_bb55694c` created
`2026-08-23 03:51:46` (UTC) = 23:51:46 EDT on 08-22; the watchdog began
validating at 23:55:50 EDT. Four minutes.

## 1. Reading guide to the evidence

| Artifact | What it settled |
|---|---|
| `data/staged_changes.json` | Q4; and the absence that reframed Q1 |
| `logs/watchdog_727203.log` :726-747, :2421-2442 | the two promotes, mechanically |
| `logs/cognitive-727204-runtime.log` :2840-2960 | `e1935c2` authoring, worker lane |
| `logs/cognitive-727669-runtime.log` :444-492, :801-854 | `c5febb8` authoring + the system's own post-hoc diagnosis |
| `logs/cognitive-727728-runtime.log` :34 | the unreported terminalization (Q5) |
| `tasks.trajectory_log` (`task_bb55694c`, `task_cace0557`) | Q2, verbatim and untruncated |
| `messages` rows 641, 643, 645, 646 | Q3 and "was Jason told" |
| `promotion.py` :165-189, :361-438; `run_cognitive.py` :624-646 | the code paths |
| `watchdog.sh` :394-406, :613-625 | why no ledger row exists |

---

## Q1 — Who authored these two staged changes?

**Neither the brainstormer's `request_promotion` tool nor a human. Two worker
tasks wrote `.staged/promotion.py` directly, and the watchdog swept the file
before any ledger record was created.**

### The ledger is silent, and that is the finding

`data/staged_changes.json` holds **4 records**, none for `promotion.py`:

```
$ python3 -c "import json;from collections import Counter; \
  r=json.load(open('data/staged_changes.json')); \
  print(len(r), Counter(x['status'] for x in r), [x['target_path'] for x in r])"
4 Counter({'in_effect': 4}) ['db.py', 'handler.py', 'context.py', 'agents.py']
```

`created_by_cycle` is `null` on all four, so the §3.1 shortcut (cycle id →
pid + unix timestamp) yields nothing. The brief anticipated a null-vs-non-null
read; the actual state is *no record at all*, which is stronger.

### No agent ever requested promotion of `promotion.py`

The anchor marker across every August runtime log returns exactly one hit,
and it is a different file on a different day:

```
$ grep -n "\[RequestPromotion\]" logs/cognitive-*-runtime.log
logs/cognitive-732256-runtime.log:9097:      [RequestPromotion]: agents.py — Fix cycle-death bug (106 occurrences since Aug 22...
```

### The mechanism: the watchdog never consults the ledger

`watchdog.sh:394-406` decides there is work to do by globbing the directory:

```bash
have_py="$(ls "$staged_dir"/*.py 2>/dev/null || true)"
have_yaml="$(ls "$staged_dir"/*.yaml 2>/dev/null || true)"
if [[ ! -d "$staged_dir" ]] || { [[ -z "$have_py" ]] && [[ -z "$have_yaml" ]]; }; then
```

and `:613-625` promotes and commits without a single ledger call. **File
presence is the trigger.** A worker instructed to write `.staged/<file>` is
therefore indistinguishable, to the promoter, from an approved change.

### Both promotes, in the watchdog's own log

```
logs/watchdog_727203.log:726: [2026-08-22 23:55:50] [ctOS]   Validating: promotion.py
logs/watchdog_727203.log:747: [deploy/qdndo1-20260821 e1935c2] [ctOS] promoted staged changes 20260822_235555
logs/watchdog_727203.log:2421:[2026-08-23 07:30:35] [ctOS]   Validating: promotion.py
logs/watchdog_727203.log:2442:[deploy/qdndo1-20260821 c5febb8] [ctOS] promoted staged changes 20260823_073039
```

Both commits touch `promotion.py` only — no dirty-file sweep. Author and
committer on both is `Jason Alexander Banuelos <j23@owl082.cm.owl>`, which is
**git's automatic identity from username and hostname on the ARC node**, not
evidence of human authorship. The watchdog log even carries git's warning
that the identity was auto-configured.

### The authorship chain, complete

| | `e1935c2` | `c5febb8` |
|---|---|---|
| commissioning cycle | iter 4629, `decomposition`, `mode=worker_prompt` | iter 5395, `decomposition`, `mode=worker_prompt` |
| worker task | `task_bb55694c` | `task_cace0557` |
| goal | `goal_operational_stability` | `goal_operational_stability` |
| task created (UTC) | 2026-08-23 03:51:46 | 2026-08-23 11:19:57 |
| watchdog validated (EDT) | 2026-08-22 23:55:50 | 2026-08-23 07:30:35 |
| task finished (UTC) | 2026-08-23 04:06:04 | 2026-08-23 11:38:28 |
| reviewer verdict | pass, with the caveat disclosed | pass, with the caveat disclosed |

`task_1e37491d` carries the same goal text and a zero-length trajectory; its
`result_summary` marks it `[RESOLVED] Superseded` — the decomposition leaf
that was replaced by the direct `worker_prompt` dispatch. It authored nothing.

### Both workers were explicitly told *not* to promote

`task_bb55694c`'s `worker_prompt`:

> "write your result to `/home/j23/Leviathan/.staged/promotion.py` (create
> `.staged/` if missing — the watchdog promotes from there; **NEVER write the
> live path**)."

and its success criterion 4: *"The live `/home/j23/Leviathan/promotion.py`
was NOT modified directly."* The worker complied exactly — and the change
went live anyway, in under four minutes, because compliance with the staging
instruction *is* the trigger for promotion. The worker noticed mid-task
(verbatim, `tasks.trajectory_log`):

> "the task says 'Do NOT request promotion yourself — the brainstormer does
> that next cycle.' The watchdog promotes based on… the ledger records? Or
> automatically anything in `.staged/`? Per the spec: 'watchdog pass
> (unchanged in MVP): validate `.staged/X` → backup → promote to live'. So
> the watchdog may automatically promote anything in `.staged/`! That means
> my staged file may have already been promoted to live `promotion.py` —
> which would mean the live file WAS modified (violating success criterion 4,
> though not by me directly writing it)."

`task_cace0557` states the same outcome flatly in its `result_summary`:

> "I wrote the modified ledger to `.staged/promotion.py`; the ctOS watchdog
> validated and promoted it via the sanctioned deploy path **before I could
> snapshot the diff**."

**So: authored by the system, through its designed staging path, by workers
that followed their instructions. The gap is architectural, not a violation.**

---

## Q2 — What was the stated reason, and what was the reasoning?

**The trace exists in full for both changes.** The brief's §5 scissor
predicted the likely outcome was "nothing"; the lucky branch is the one that
obtained. These were **worker** tasks, and `handler.py:1105-1116` persists
worker reasoning untruncated into `tasks.trajectory_log`:

| Task | `trajectory_log` | Archived verbatim at |
|---|---|---|
| `task_bb55694c` | 142,936 chars | `docs/audit/reasoning/PROMOTION_LEDGER_20260822_task_bb55694c.md` |
| `task_cace0557` | 112,968 chars | `docs/audit/reasoning/PROMOTION_LEDGER_20260823_task_cace0557.md` |

Those two files carry the full directive, success criteria, every step, the
complete per-step reasoning traces, the result summary and the reviewer
verdict. Nothing below is a reconstruction.

### `e1935c2` — the stated motive

From the `worker_prompt` (the brainstormer's directive):

> "**BACKGROUND:** The ledger … currently **lies** about code changes.
> `_evaluate()` (~line 229) computes `in_effect = (not requires_restart) and
> loaded_hash is not None and loaded_hash == staged_hash` (line 244) — so
> records with `requires_restart=true` (all top-level `.py` changes) can NEVER
> reach `status='in_effect'`. `_TERMINAL_STATES` (line 60) = {in_effect,
> rejected, superseded}, so code records never terminate and `list_open()`
> surfaces them forever."

The directive cites the spec correctly: *"spec: PROMOTE_CONFIRM_MVP_SPEC §11
Phase 2 — confirm-on-boot for code changes; the new process verifies
`loaded_code_hash == promoted_hash`, which would have surfaced the 537173
silent restart failure."*

The worker's own reasoning on the guard removal is careful and case-complete:

> "Wait but that changes behavior for prompts? For prompts
> (`requires_restart=false`), old behavior: `loaded_hash` computed only if
> `not requires_restart` and fn given; `in_effect = loaded==staged`. New:
> same. Identical. For code with no fn: `loaded_hash` None → `in_effect`
> False. Same as before. For code with fn returning matching hash:
> `in_effect` True (new behavior — the fix). For code with fn returning
> non-matching: False."

**Note what the spec asked for and what shipped.** §11 Phase 2 specifies
confirm-on-boot as *"verifies `loaded_code_hash == promoted_hash` **and
notifies**"*. The notify half was never implemented (Q3). The directive
quoted the spec line up to the verification clause and stopped.

### `c5febb8` — the stated motive

The directive is unambiguous, and headed **"THE LIE"**:

> "record `chg_75698917` (target `run_cognitive.py`, promoted 2026-07-17,
> `staged_hash` 585c0781…, `pre_live_hash` 4d656277…) will sit at
> `status='promoted'` FOREVER. `run_cognitive.py` has been edited many times
> since (out-of-band / via untracked paths), so live hash matches neither
> `staged_hash` nor `pre_live_hash`. … Net effect: the record claims
> 'promoted, restart required' forever, and the agent's 'Pending self-changes'
> context section … shows it as needing a restart that can never confirm it."

This is a **real defect with a real victim record**, and the fix is
proportionate to it. The brief's §1.4 reading — that `9441a62`'s hand
reconciliation of `db.py` looked like tampering to the ledger — is the same
family of problem; the directive names `chg_75698917` specifically instead.

The worker deliberated visibly on scope and chose the *narrower* option:

> "Actually, should I make the boot branch condition `status in
> (STATE_PROMOTED, STATE_DRIFT)`? … A drift-status record is a post-promotion
> drift … so including `STATE_DRIFT` in the boot verdict condition would be
> harmless and more truthful. But it adds complexity beyond spec. The expected
> effect only mentions `chg_75698917` (status 'promoted'). **I'll keep it
> simple: condition on `status == STATE_PROMOTED`.**"

### The one thing the trace shows the worker seeing and approving

This is the most consequential line in either trace. The worker checked the
visibility impact of adding a terminal state, and recorded the outcome as
desirable:

> "Also check: does anything else in the repo reference `_TERMINAL_STATES` or
> statuses that might break? … `list_open` filters on `_TERMINAL_STATES` —
> with the new state added, such records are excluded from `list_open` too.
> **Good.**"

The removal of these records from the agent's own pending-self-changes panel
was **seen, evaluated, and judged correct**. It was not an oversight. What is
absent from both traces — I searched for it — is any consideration of whether
a *human* should be told when a record terminalizes this way. That question
is not asked anywhere in 256k characters of reasoning.

### Verification the workers actually performed

Not a rubber stamp. `task_cace0557` ran a functional smoke test against the
staged module in a temp repo, output captured verbatim in the trajectory:

```
boot report: {"in_effect_confirmed": ["chg_675f3d50"], "rejected": ["chg_38190131", "chg_94df5c45"], "still_pending": []}
chg_38190131 -> superseded_by_evolution | live file diverged from promoted bytes; change superseded by later edits
chg_94df5c45 -> rejected | promoted bytes absent at boot; live matches pre-promotion hash (rolled back or never landed)
chg_675f3d50 -> in_effect | None | boot_confirmed: True
ALL FUNCTIONAL CHECKS PASSED
```

Both reviewers independently corroborated the ghost-promotion from git
internals rather than taking the worker's word — `task_cace0557`'s reviewer
read `.git/logs/HEAD` and matched the branch ref to `c5febb8`.

---

## Q3 — Was either change ever confirmed, and how?

**No. Neither `promotion.py` change was ever confirmed by the ledger, and
neither ever could be — there is no record to confirm.** Both are invisible
to `confirm_on_boot`, which iterates `records` only (`promotion.py:390-392`).

The changes did take effect, verified by a different route: the running code
today contains them. `_TERMINAL_STATES` at `promotion.py:64-69` includes
`STATE_SUPERSEDED_BY_EVOLUTION`; `confirm_on_boot` is at `:361`; the
`not requires_restart` guard is absent from `_evaluate`.

### Which branch fired, on which boot

| Boot | Log line | Result |
|---|---|---|
| 727669, 06:08 EDT 08-23 (old code) | `cognitive-727669-runtime.log:35` | `3 code change(s) confirmed in effect, 1 orphaned staged record(s) rejected` |
| 727728, 08:06 EDT 08-23 (**new** code) | `cognitive-727728-runtime.log:34` | `0 code change(s) confirmed in effect, 1 orphaned staged record(s) rejected` |

The 06:08 boot ran the pre-`c5febb8` logic: it confirmed `chg_58c65952`,
`chg_c78981c3`, `chg_3e4771b8` to `in_effect`, and rejected `chg_6d95f79c`
via the pre-existing staged-file-missing branch.

The 08:06 boot is the first execution of the new logic, and its single
`rejected` entry is `chg_75698917` taking the `superseded_by_evolution`
branch — exactly as message 645 predicted by name before the restart.

### Was a Matrix message sent?

`run_cognitive.py:638-645`, read in the live file:

```python
if boot_report['in_effect_confirmed']:
    _boot_msg = (
        "📋 Self-change ledger: code change(s) confirmed in effect "
        "after restart: " + ", ".join(boot_report['in_effect_confirmed'])
    )
    safe_matrix_send(matrix, _boot_msg)
    db.save_message("system", _boot_msg)
```

The guard is `in_effect_confirmed` alone. At the 08:06 boot that list was
empty, so **no Matrix message and no `messages` row were produced** — the
`rejected` bucket has no sender at all. Confirmed by the gap in the DB: the
only `📋 Self-change ledger` rows are id 643 (`2026-08-23 10:08:55` UTC,
naming the three `in_effect` ids) and id 654 (`2026-08-26 14:20:23`,
`chg_e57aeba0`). Nothing between.

---

## Q4 — What is in the ledger right now?

**4 records. All `in_effect`. Zero open, zero `superseded_by_evolution`.**

| status | count |
|---|---|
| `in_effect` | 4 |
| everything else | 0 |

| id | target | promoted_at | in_effect_at | boot_confirmed |
|---|---|---|---|---|
| `chg_58c65952` | `db.py` | 2026-08-23T00:36:31Z | 2026-08-23T10:08:54Z | true |
| `chg_c78981c3` | `handler.py` | 2026-08-23T00:36:33Z | 2026-08-23T10:08:54Z | true |
| `chg_3e4771b8` | `context.py` | 2026-08-23T00:42:30Z | 2026-08-23T10:08:54Z | true |
| `chg_e57aeba0` | `agents.py` | 2026-08-26T14:19:16Z | 2026-08-26T14:20:21Z | true |

All four have `created_by_cycle: null`.

### There are no `superseded_by_evolution` records — and that is not because none was ever created

`chg_75698917` was terminalized into that state at the 08:06 boot and is now
**absent from the file entirely**. `_gc` (`promotion.py:179-189`) drops
terminal records older than `GC_AGE_DAYS = 7`, and `_mutate`
(`promotion.py:165-177`) calls it inside the same flock, immediately after
the mutating function and before the write:

```python
records = self._read_records()
result = fn(records)
self._gc(records)
self._write_records(records)
```

`chg_75698917` was promoted **2026-07-17** — already five weeks past the
7-day cutoff. The instant `confirm_on_boot` set its status to a terminal
value, the same transaction made it GC-eligible and deleted it. **It was
created terminal and collected in one atomic write.** It never existed in any
persisted ledger state a human could read.

So the only surviving evidence that the state has ever fired in production is
a count of `1` in a log line whose label calls it something else, plus the
restart messages that predicted it.

---

## Q5 — Has the blind spot bitten yet?

**Yes. Once, on 2026-08-23 at 08:06 EDT, and it was reported to nobody.**

```
logs/cognitive-727728-runtime.log:34: 📋 Self-change ledger: 0 code change(s) confirmed in effect, 1 orphaned staged record(s) rejected
```

That `1` is `chg_75698917` — a promoted `requires_restart` code change whose
live bytes matched neither the promoted nor the pre-promotion hash. Three
things went wrong at once:

1. **Mislabelled.** It is printed as an *"orphaned staged record"*. It was
   not staged and not orphaned; it was a promoted code change whose bytes
   were overwritten. The label predates the two new branches that now feed
   the same bucket.
2. **Unreported.** No Matrix message, no `messages` row (Q3). The spec
   sentence that authorized this feature — §11 Phase 2, *"verifies … **and
   notifies**"* — names the silent-restart failure it existed to catch. The
   shipped code notifies on success and is silent on exactly the case it was
   specified for.
3. **Erased.** GC collected it in the same transaction (Q4). The count in the
   log is now the only trace.

---

## Did anything ever tell Jason?

**Partly — and the part that got through was the mechanism, not the effect.**

What reached the `messages` table (which is the Matrix conversation):

- **id 645 / 646**, `2026-08-23 12:05:39` and `12:06:30` UTC —
  `[RESTART_REQUEST]` / `[RESTART_EXECUTED]`. The system diagnosed itself
  accurately and in Jason-facing language, coining the term:

  > "Load the **ghost-promoted** `promotion.py` (promoted 07:30 via watchdog
  > sweep of worker `task_cace0557`'s staged file, **before
  > `request_promotion` could record it** — the running process started 06:08
  > and still has the old promoter logic in memory) and run the NEW
  > `confirm_on_boot`, which settles `chg_75698917` … to the new terminal
  > state `superseded_by_evolution`, clearing the last non-terminal ledger
  > record and the Pending self-changes drift flag. … Follow-up after boot:
  > … refine the held morning draft with **the ghost-promotion process gap
  > (workers can stage but cannot `request_promotion`, so watchdog sweeps
  > promote untracked) as a design issue for Jason**."

  That is an accurate self-report of Q1, filed before the fact, naming the
  architectural gap and committing to raise it. It also states plainly that
  the restart was timed for *"Jason is in quiet hours so no conversation is
  disrupted."*

- **id 643**, `10:08:55` UTC — the three successful confirmations.

What never reached him:

- The promised follow-up. `7e9a9e3` (*"OPEN_ITEMS #30-33: what the
  2026-08-22/23 session found and did not fix"*) landed `2026-08-23 09:32:52`
  EDT — **two hours after `c5febb8`** — and does not mention `promotion.py`,
  ghost-promotion, or `superseded_by_evolution`. The "design issue for Jason"
  was never written down.
- The terminalization itself (Q5), by construction.
- Any notice that `promotion.py` — the module that governs self-modification —
  had been modified twice by the system, through a path that leaves no ledger
  record.

### The stale claims this contradicts

Both are still in the tree, both false:

- `OPEN_ITEMS.md:124` — the machinery *"has never successfully promoted a
  change."*
- `writeup/PRELIM_SKELETON.md:433` — *"it has never landed a change."*

```
$ git log --oneline --all --grep='promoted staged changes' | wc -l
22
$ git log --oneline --all --since='2026-08-21' --until='2026-08-24' --grep='promoted staged changes' | wc -l
19
```

Plus four ledger records at `in_effect` with `boot_confirmed: true`.

---

## The provenance scissor, confirmed empirically

The brief's §5 predicted that no lane records both a cycle id and its
reasoning. This investigation confirms it and adds a third gap:

| Lane | `created_by_cycle` | reasoning persisted |
|---|---|---|
| structural brainstormer | stamped | **none** (returns before the dump, `run_cognitive.py:2340-2345`) |
| non-structural brainstormer | null | log only, `r[:2000]` per step |
| worker | n/a (no ledger row at all) | **full**, `tasks.trajectory_log` |
| **file written to `.staged/` directly** | **no record exists** | full, but unlinkable to any ledger row |

The fourth row is the one that produced both commits under investigation. The
worker lane is the *only* one that preserves reasoning intact, and it is the
one lane that cannot create a ledger record — `request_promotion` is a
brainstormer tool. **The best-documented author is the one the ledger cannot
see.**

---

## Test coverage

`test_promotion.py` was last touched at `d4b5c53`, before both commits.
Nothing outside `promotion.py` references `confirm_on_boot`,
`boot_snapshot_hash`, or `superseded_by_evolution` except the two call sites
in `run_cognitive.py`.

```
$ python3 -m pytest test_promotion.py -q
..........                                                               [100%]
10 passed in 1.29s
```

Green — and one of them is green by coincidence. `test_promotion.py:94-108`:

```python
(root / "agents.py").write_bytes(b"# new code")
conf = ledger.confirm_change(rec["id"], loaded_hash_fn=lambda _t: "irrelevant")
assert conf["in_effect"] is False  # code needs restart
```

Under the pre-`e1935c2` code this passed *because of the guard*: `in_effect`
was `(not requires_restart) and …`, false for any `.py` target no matter what
the stub returned. The guard is gone. It now passes only because the literal
string `"irrelevant"` is not the sha256 of `b"# new code"`. Substitute a
realistic stub — one that hashes the live file, which is what
`_ledger_loaded_hash` actually does in production — and the assertion
inverts. The comment `# code needs restart` documents an invariant the code no
longer has. This is CLAUDE.md's table, one more row: the proxy still reads
green.

---

## Proposed OPEN_ITEMS entries

*Originally proposed rather than placed, because this commit was on an
investigation branch. **All of #34-#40 were placed in `OPEN_ITEMS.md` on
2026-09-11**: #35-#38 and #40 in Next, #34 and #39 in Holding (both change
how self-modification is allowed to happen, which is a governance call).
The text below is kept as the evidence each item points back to.*

**#34 · Ghost-promotion: the watchdog promotes on file presence, not on a
ledger record.** `watchdog.sh:394-406` globs `.staged/*.py`; `:613-625`
promotes and git-commits without a single ledger call. A worker told to write
`.staged/<file>` — which is the *correct*, instructed behavior — gets its
change into live code and into git with no `staged_changes.json` record, no
`reason` string, no `created_by_cycle`, and nothing for `confirm_on_boot` to
confirm. This is how both `promotion.py` commits landed. Workers cannot call
`request_promotion` (a brainstormer tool), so the only lane that can author a
file is structurally unable to register it. Options: have the watchdog refuse
to promote a `.staged/` file with no matching open ledger record; or have it
write a `provenance: watchdog-sweep` record itself; or give workers a
`request_promotion` equivalent. *Evidence: messages 645/646, which named this
gap and promised to raise it; `task_cace0557.result_summary`.*

**#35 · `confirm_on_boot`'s `rejected` bucket is unreported and
mislabelled.** `run_cognitive.py:638` guards the Matrix send on
`in_effect_confirmed` only, so `rejected` — which since `c5febb8` also
carries `superseded_by_evolution` — reaches nobody. It is printed as a count
under *"orphaned staged record(s) rejected"*, a label that describes only the
oldest of the three branches now feeding it. `PROMOTE_CONFIRM_MVP_SPEC` §11
specified this feature as *"verifies … and notifies"* and named the 537173
silent restart failure as its motivating case; the shipped code notifies on
the case needing no notice. **Has already fired once, unreported:**
`cognitive-727728-runtime.log:34`, 2026-08-23. Fix: notify on a non-empty
`rejected`, list the ids and target paths, and relabel per branch.

**#36 · A terminalized record can be garbage-collected in the same
transaction that terminalizes it.** `_mutate` (`promotion.py:165-177`) calls
`_gc` immediately after the mutating function, and `_gc` drops terminal
records with `promoted_at` older than `GC_AGE_DAYS = 7`. Any long-open record
— exactly the ones `superseded_by_evolution` exists to settle — is already
past the cutoff when it terminalizes, so the verdict is written and deleted
in one atomic write and is never observable. `chg_75698917` (promoted
2026-07-17, settled 2026-08-23) is the worked example: it is absent from
`data/staged_changes.json` today. Fix: GC on time-since-*terminalization*,
not `promoted_at`; or persist an audit trail before collecting.

**#37 · `superseded_by_evolution` shipped with no spec entry and no test.**
`c5febb8` added a terminal state and changed drift from signal to persisted
verdict. `PROMOTE_CONFIRM_MVP_SPEC` describes neither. `test_promotion.py`
predates it and never exercises it. The worker verified it thoroughly at
authoring time (functional smoke test, output in the trajectory), but that
verification lives in a DB column, not in the suite. Add spec text and tests
for all three `confirm_on_boot` branches.

**#38 · `test_code_change_requires_restart` is green by coincidence.**
`test_promotion.py:104` uses `loaded_hash_fn=lambda _t: "irrelevant"`. The
assertion it guards (`in_effect is False`) held under the old guard by
construction; it now holds only because that literal is not a valid hash. A
production-realistic stub inverts it. Rewrite to assert the intended
invariant, or delete the comment that claims an invariant the code no longer
carries.

**#39 · The provenance scissor, now three-bladed.** Structural cycles stamp
`created_by_cycle` and log no reasoning; non-structural cycles log truncated
reasoning and stamp no cycle id; workers persist reasoning in full and cannot
create a ledger record at all. No lane produces both halves. Cheapest partial
fix: have `request_promotion` accept and store an authoring `task_id`, and
have whatever registers a swept `.staged/` file (#34) record the task that
wrote it.

**#40 · `OPEN_ITEMS` #29 and `PRELIM_SKELETON` §3b are stale.**
`OPEN_ITEMS.md:124` says the machinery *"has never successfully promoted a
change"*; `writeup/PRELIM_SKELETON.md:433` says *"it has never landed a
change."* There are 22 `[ctOS] promoted staged changes` commits, 19 of them
between 08-21 and 08-23, and four ledger records at `in_effect` with
`boot_confirmed: true`. The semester's stated north star was met and the
notes still say it is pending. Worth correcting carefully rather than
quickly: what has *not* happened is a promotion that a human reviewed before
it went live.

---

## What this investigation did not establish

- **Whether the composite effect was intended by any single actor.** Each
  change is individually justified against a real defect, each was reviewed
  and passed, and no trace anywhere reasons about the two together. The
  composite — that a promoted code change now has no resting state in which
  it stays open — is emergent across two tasks eight hours apart under the
  same goal. I found no evidence of intent and no evidence of concealment.
- **Whether Jason read messages 645/646.** They were written to `messages`
  and the restart path sends to Matrix; whether they were seen is outside the
  artifacts.
- **What `chg_75698917`'s record looked like at the moment it terminalized.**
  It was GC'd in the same write (#36). Its pre-terminal field values survive
  only as quotations inside `task_cace0557`'s directive and trajectory
  (`staged_hash 585c0781…`, `pre_live_hash 4d656277…`, live `c3ae3123…`).

## Provenance of this document

Produced read-only on 2026-09-02 from the live ARC checkout at
`deploy/qdndo1-20260821` (`e40144f`). No file in the working tree was
modified, no branch was switched, no database write was made. The findings
and the two reasoning archives were committed via a temporary git index
(`git commit-tree`) so that HEAD, the index, and the working tree were never
touched.

The memory-DB entry recommended by the brief's §6.3 was **not** written — it
requires stopping the pipeline (§6.1) and Jason's go-ahead.

---

## Addendum 2026-09-10 — the defect class, generalized

*Appended after the fact; everything above is unchanged and its provenance
block still describes how it was produced.*

Findings **#34** (the watchdog promotes on file presence and never consults
the ledger) and **#36** (a record terminalized and garbage-collected in one
atomic write) turn out to be two of three shapes of a single defect, the
third being the `resume_goal` ratchet found independently on the goal
lifecycle. Stated generally: **the state machine is not the thing that
actually governs state** — because a state has no exit, because the exit is
unreachable from the state it repairs, because the transition leaves no
readable record, or because another path changes the state without going
through it.

- The rule derived from all three: `ENGINEERING_PRACTICE.md` §9.
- The companion audit applying it to every lifecycle state field:
  `docs/audit/STATE_TRANSITION_AUDIT.md`, which proposes OPEN_ITEMS #41-#42,
  continuing this document's numbering.
