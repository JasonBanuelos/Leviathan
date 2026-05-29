# Promote-and-Confirm MVP — Implementation Spec

*Forward spec for a future session. Prepared from the job 537173 review
(briefing §45 / audit H) and the design discussion that followed. Not yet
implemented.*

## 1. Why this exists

In job 537173 the system did good self-modification *content* (it correctly
strengthened `worker.yaml`, staged it, and the reviewer passed it) but had no
reliable way to **deploy and confirm** the change. It drove a 3-actor async
workflow — agent stages → watchdog promotes → process reloads — with no shared
state and no confirmation, so it inferred status from ambiguous `diff`s across
three paths, couldn't tell "identical because promoted" from "never changed,"
and reached for `restart_system` (the only lever that makes a prompt take
effect) to force the issue. The restart was broken and the pipeline exited into
an outage.

The restart relaunch is now fixed (commit `b660cb4`). This MVP removes the
*reason it reached for restart at all* for the common case, and replaces
diff-guessing with a definite confirm.

## 2. Decisions locked (from discussion)

1. **Change record = JSON sidecar for MVP** (a DB `staged_changes` table is
   Phase 2). Avoids a migration; agent is the only writer in MVP.
2. **Hot-reload = refresh-every-cycle.** Prompts re-read each iteration; a
   promoted prompt takes effect next cycle. No promotion-detection needed to
   trigger the reload.
3. **The agent may restart the watchdog itself** when it detects the promoter
   is down (Jason wants to observe how well it does this), with guardrails.

## 3. Scope

**In:** hot-reload of prompt YAML; a staged-change sidecar with content hashes
+ provenance; a `confirm_change` hash round-trip; minimal watchdog-liveness +
an agent-driven `restart_watchdog`; prompt guidance + new tools.

**Out (Phase 2):** DB-backed change table; the watchdog writing promotion
outcomes back to the record; confirm-on-boot for code changes; semantic
quality gating of promoted prompts; rendering richer change history.

## 4. Architecture

```
agent writes .staged/X
   │
   ├─ request_promotion(path, reason) ──► sidecar record {id, hash, status:staged}
   │
watchdog pass (unchanged in MVP): validate .staged/X → backup → promote to live
   │
main loop (every iteration): loader.reload()  ── prompts re-read from disk
   │
agent invocation: AgentRunner.refresh_prompt() ── system_prompt re-derived
   │
   └─ confirm_change(id) ──► {promoted: live==staged, in_effect: loaded==staged}
```

Canonical hash everywhere = `sha256(raw file bytes)`:
- `staged_hash` — hash of `.staged/X` at `request_promotion` time.
- `live_hash` — hash of the live file (`prompts/X`) right now.
- `loaded_hash` — hash recorded by `PromptLoader` when it last read that role's
  file into memory.

`promoted = (live_hash == staged_hash)` · `in_effect = (loaded_hash == staged_hash)`.

For prompts (`requires_restart=false`): after the watchdog promotes (≤ ~1 pass)
and one loop iteration reloads, `in_effect` becomes true automatically — **no
restart**. For code (`requires_restart=true`): `in_effect` stays false until a
`restart_system` re-imports, so `confirm_change` tells the agent a restart is
genuinely required (the rare case; relaunch now fixed).

## 5. Component specs

### 5.1 Hot-reload prompts (B)

`prompt_loader.py` (already caches; already has `reload()` at line 222):
- In `load(role)`, when reading from disk, compute and store
  `self._hashes[role] = sha256(raw_bytes)` alongside `self._cache[role]`.
- `reload(role=None)`: clear `self._cache` **and** `self._hashes` (existing cache
  clear + drop hash so next `load` recomputes).
- Add `get_loaded_hash(role) -> str | None` returning `self._hashes.get(role)`.

`agents.py` (`AgentRunner`):
- Currently snapshots once at construction: `self.config = prompt_loader.load(role)`,
  `self.system_prompt = self.config["system_prompt"]` (lines 557-558). The agents
  are built once at startup (run_cognitive.py:413-457), which is the entire
  reason prompt edits need a restart today.
- Store `self.prompt_loader` and `self.role` (loader is already passed in).
- Add `refresh_prompt()` that re-derives the config-sourced fields from
  `self.prompt_loader.load(self.role)`: `system_prompt`, `max_steps`,
  `temperature`, `structural_mode_addendum`. **Fail-safe:** wrap in try/except;
  on any error (bad YAML mid-promote) keep the previous values and log
  `[PromptReload] <role> reload failed, keeping previous: <err>`. A bad promotion
  must never crash a cycle.
- Call `refresh_prompt()` at the top of each run method (`run_brainstormer`,
  `run_worker`, reviewer, consolidator) so every invocation uses current prompts.

`run_cognitive.py` (main loop, near the per-iteration block at ~535 where the
rate snapshot now lives):
- Once per iteration: `loader.reload()` (cheap — clears dicts; the 4 small YAMLs
  re-read lazily on next `load`). This is the "refresh-every-cycle" decision.

### 5.2 Change-request sidecar (A, thin)

New module `promotion.py`. Sidecar at `data/staged_changes.json` (the `data/`
dir is writable per preflight). Record:

```json
{
  "id": "chg_ab12cd34",
  "target_path": "prompts/worker.yaml",
  "staged_path": ".staged/worker.yaml",
  "staged_hash": "sha256-hex",
  "created_by_cycle": "cyc_...",
  "created_at": "2026-05-29T18:20:00Z",
  "status": "staged",            // staged | promoted | in_effect | rejected | superseded
  "requires_restart": false,
  "validation_error": null,
  "promoted_at": null
}
```

- **Atomic IO:** read-modify-write under `fcntl.flock` on a sibling
  `data/staged_changes.json.lock`; write via temp file + `os.replace`. Low write
  volume (one record per self-change). Agent is the only writer in MVP; the lock
  is for safety against future concurrent threads.
- `requires_restart` classifier: `target_path` under `prompts/` and ending
  `.yaml` → `False`; everything else (`.py`, etc.) → `True`.
- `target_path` allowlist: `prompts/*.yaml` and a known set of code files; reject
  arbitrary paths in `request_promotion`.
- Supersession: requesting promotion for a path that already has an open
  (`staged`/`promoted`) record marks the older one `superseded`.
- GC: drop `in_effect`/`rejected`/`superseded` records older than N days on write.

### 5.3 `confirm_change` (C)

`confirm_change(change_id) -> json`:
```json
{
  "change_id": "...", "target_path": "prompts/worker.yaml",
  "staged_hash": "...", "live_hash": "...", "loaded_hash": "...",
  "promoted": true, "in_effect": true,
  "state": "in_effect",            // staged | promoted | in_effect | rejected | superseded | drift
  "requires_restart": false, "reason": null
}
```
- `live_hash` = hash of the on-disk live file now; `loaded_hash` =
  `loader.get_loaded_hash(role)` (prompts) — for non-prompt targets, `loaded_hash`
  is null and `in_effect` is decided by confirm-on-boot (Phase 2) so MVP returns
  `state:"promoted", requires_restart:true`.
- `state="drift"` if the live file exists but matches *neither* staged nor the
  pre-promotion live hash (tampering/corruption/race) — signal, don't auto-act.
- Updates the sidecar record's `status` as a side effect (promoted/in_effect).

### 5.4 Watchdog liveness + agent-driven `restart_watchdog` (Jason's #3)

**Minimal liveness signal:** `watchdog.sh` writes a heartbeat each pass. Reuse
the existing heartbeat table the pipeline already uses
(`write_heartbeat("cognitive_pipeline", …)`) — add a `watchdog` component row via
the watchdog's existing `notify_db()`/sqlite path (timestamp each loop). The
agent reads it via its existing `database_query` tool (avoids the buggy
read-only bash path entirely).

**`restart_watchdog()` tool** — guarded:
1. **Precondition:** only acts if there is an open `staged`/`promoted` record AND
   the watchdog heartbeat is older than `2 × WATCHDOG_INTERVAL`. Otherwise
   no-op with `{"ok": false, "reason": "watchdog healthy"}`.
2. **Rate-limit:** refuse if a `restart_watchdog` fired within the last
   `LEVIATHAN_WATCHDOG_RESTART_COOLDOWN` (default 600s); tracked via a tiny
   `data/watchdog_restart.stamp`.
3. **Launch:** the watchdog is its own Slurm job — `watchdog.sh` carries its own
   `#SBATCH` header (`job-name=ctOS-watchdog`) and its documented launch is
   `sbatch watchdog.sh`. So `restart_watchdog` runs `sbatch watchdog.sh`,
   env-overridable via `LEVIATHAN_WATCHDOG_LAUNCH_CMD` (default `sbatch
   watchdog.sh`). Caveat: confirm the watchdog job inherits its DB/Matrix
   credentials when sbatch'd (same credentials question the pipeline launcher
   has) — if it needs a wrapper, point the env var at it.
4. **Post-check:** poll the heartbeat for up to ~30s; report whether it refreshed.
5. **Notify Jason** with the outcome either way.

This is the piece to watch closely in the next live run — it's the agent
operating on its own substrate.

### 5.5 New brainstormer tools — wiring touchpoints

New tools: `request_promotion`, `confirm_change`, `restart_watchdog` (these are
**tools**, used during exploration — not `decide` modes). For each:
1. Add the name to the `action` `Literal[...]` in `BrainstormerAction`
   (agents.py:141).
2. Add a dispatch branch alongside the others (agents.py ~995 `if action ==
   "run_bash_readonly"` … ~1147 `elif action == "spawn_scouts"`), routing to
   `tools[name](...)`.
3. Register in run_cognitive.py near the existing block (~1119-1123):
   `brainstormer.tools["request_promotion"] = _request_promotion_tool` etc.
4. Document in `prompts/brainstormer.yaml` (see 5.7).

### 5.6 Context surfacing (D-lite, recommended)

In `context.py`, add a small **"Pending self-changes"** manifest section
(forgettable) listing open sidecar records as `target_path · state · reason`, so
the agent sees deployment status every cycle instead of re-deriving it — same
philosophy as the scratchpad carrying intent across cycles.

### 5.7 Prompt guidance (`prompts/brainstormer.yaml`)

- The sanctioned path to change a prompt/code file is: write to `.staged/`, then
  `request_promotion(path, reason)`. **Never `cp` to the live path** (the L3295
  anti-pattern). This subsumes the "REQUIREMENTS FOR CHANGES TO PROMPTS" section
  the system was already writing.
- Prompt YAML changes hot-reload — call `confirm_change(id)` next cycle and
  expect `in_effect:true`; **do not** `restart_system` for a prompt change.
- `restart_system` is only for code (`requires_restart:true`), confirmed via
  `confirm_change`.
- If `confirm_change`/context shows the watchdog promoter is stale, use
  `restart_watchdog` (not `restart_system`).

## 6. Edge cases & safety

- **Half-written live file on reload:** prevented — only the watchdog writes live
  files, post-validation; `refresh_prompt` is fail-safe (keeps last-good).
- **Re-staged after request:** `request_promotion` always hashes current
  `.staged/X` at call time; rewriting `.staged/X` requires a re-request (which
  supersedes the old record).
- **Semantically-bad-but-valid prompt:** out of MVP scope; identity confirm only.
  Quality is handled by §35 observation / Phase-2 quarantine.
- **`restart_watchdog` abuse:** precondition + cooldown + post-check + notify.
- **Sidecar corruption:** on parse failure, treat as empty and log; never crash.

## 7. Test plan (standalone scripts, repo convention)

- `test_prompt_loader_reload.py`: hash changes when file changes; `reload()`
  drops the hash; `get_loaded_hash` matches file bytes.
- `test_promotion.py`: sidecar atomic read-modify-write under threads; supersede
  + GC; `requires_restart` classifier; `confirm_change` states
  (staged/promoted/in_effect/drift) via temp files with controlled hashes.
- **Headline acceptance test** `test_promote_confirm_e2e.py` (offline harness):
  stage a prompt change → simulate watchdog promote (`cp`) → run one loop
  iteration (`loader.reload()` + `refresh_prompt`) → `confirm_change` returns
  `in_effect:true` **with zero restarts**.
- `test_restart_watchdog.py`: stale heartbeat → tool fires (mocked launch);
  fresh heartbeat → no-op; cooldown respected.

## 8. Acceptance criteria

1. A staged+promoted **prompt** change takes effect on the next cycle with **no
   restart**, verified by `loaded_hash == staged_hash`.
2. `confirm_change` gives an unambiguous promoted/in_effect answer; the agent
   never needs `diff` to determine deployment state.
3. The agent never writes a live prompt file directly — only via
   `request_promotion` → watchdog.
4. With a pending change and a stale watchdog heartbeat, the agent restarts the
   watchdog itself and reports whether it came back.
5. Code changes are correctly flagged `requires_restart:true`; prompts are not.

## 9. Files to touch

| File | Change |
|---|---|
| `prompt_loader.py` | hash tracking in `load`; `reload` clears hash; `get_loaded_hash` |
| `agents.py` | store loader+role; `refresh_prompt()`; call it per invocation; add 3 tool names to `BrainstormerAction.action` Literal (~141) + dispatch (~995+) |
| `run_cognitive.py` | `loader.reload()` per iteration; register 3 tools (~1119) |
| `promotion.py` (new) | sidecar IO, hashing, `request_promotion`/`confirm_change`/`restart_watchdog`, `requires_restart` classifier |
| `context.py` | "Pending self-changes" section (D-lite) |
| `watchdog.sh` | write a `watchdog` heartbeat each pass |
| `prompts/brainstormer.yaml` | promote/confirm/reload/restart guidance |
| `test_*.py` (new) | the four test scripts above |
| `staged_*` copies | mirror once the live path is settled (don't diverge) |

## 10. Confirm on ARC before implementing

- **ARC git ↔ remote: resolved.** ARC's checkout has the GitHub remote (Jason
  pulls dev branches there and has pushed; deploy flow per §44 + the A3 steps),
  so the §12 bridge is feasible. The real gap is that the watchdog never
  `git push`es, so its promote/rollback commits (watchdog.sh:418/432/489/502)
  stay local and diverge from the remote.
- Watchdog credentials when sbatch'd (does `sbatch watchdog.sh` inherit DB/Matrix
  env, or need a wrapper?) — sets `LEVIATHAN_WATCHDOG_LAUNCH_CMD`.
- `WATCHDOG_INTERVAL` value (drives the staleness threshold).
- Push credentials/branch policy if we adopt §12 (self-mods → remote branch).

## 11. Phase 2 (not now)

DB `staged_changes` table with provenance; watchdog writes promotion outcomes
(promoted/rejected+reason) back to the record; confirm-on-boot for code changes
(the new process verifies `loaded_code_hash == promoted_hash` and notifies —
would have surfaced the 537173 silent restart failure); richer change-history
rendering; semantic quality gate.

## 12. Git integration — how self-modifications are tracked

**Operating premise (corrected).** The system self-modifies at **high volume —
far too often for any human to review each change.** So git's role here is
**autonomous safety + flight-recorder/forensics + off-box durability**, NOT a
human review queue. Humans engage reactively (investigate when behaviour
degrades) and in bulk (periodically fold net self-tuning back into dev), never
per-change.

**Current reality.** Git is already the self-modification ledger: the watchdog
`git commit`s at every transition — pre-promotion backup (watchdog.sh:418),
promote (432), quarantine (489), rollback (502). ARC's checkout *has* the GitHub
remote (Jason pulls dev branches there and has pushed; deploy per §44 + A3).
Gaps: (a) commit messages are opaque (`[ctOS] promoted staged changes <ts>` —
no what/why/who); (b) nothing ever `git push`es those commits, so the
self-evolution history stays local on ARC, silently diverges from the remote,
and a node loss would erase weeks of self-tuning; (c) rollback is a whole-tree
`cp` from `~/leviathan_stable`, not a git op, so it can't revert one bad change.

**How promote-and-confirm ties in:**

1. **Git is the confirm anchor.** Use git-native identity instead of a parallel
   hash: `git rev-parse HEAD:prompts/worker.yaml` is the blob hash of the live
   file at HEAD. `promoted` = staged blob present at HEAD; the sidecar stores the
   watchdog's promote-commit SHA (`promoted_commit`). `confirm_change`'s
   `in_effect` then = `loaded_hash == HEAD blob`. The sidecar is ephemeral
   coordination (gitignore it, like `.staged/`); **git is the durable ledger**,
   linked by putting the change-id in the commit trailer.

2. **Enrich the promote commit with provenance** (change-id, path(s), requesting
   cycle/task, reason). This is what makes the flight recorder legible and
   bisectable — for *forensics*, not approval.

3. **Stable checkpoint → a git tag (adopted).** Replace the `~/leviathan_stable`
   directory copy with a `stable` tag — a named pointer to the last commit proven
   healthy. Auto-advance it when HEAD survives a health window; recover by
   restoring to `stable`, or `git revert <promoted_commit>` for a surgical
   single-change undo. One repo (no parallel copy to keep in sync), precise
   (`git diff stable HEAD` shows exactly what drifted). Keep `~/leviathan_stable`
   as a belt-and-suspenders floor during the migration.

4. **Push self-mods off-box for durability + forensics (not review).** Push the
   watchdog's commits to a dedicated **`arc-live`** branch, never to dev. It's a
   backup + flight recorder: history survives ARC, and on a regression Jason can
   `git log`/`bisect`/diff to find what changed — reactively. Reconciliation
   into dev is **bulk and periodic** (e.g. review the net `prompts/` diff over a
   window), never per-commit. Needs a push credential scoped to this repo +
   `arc-live` only, append-only, plus a push step after the promote commit.

**The deeper requirement this exposes.** With no human gating changes,
crash-loop rollback only catches changes that *crash* — not self-tuning that
still runs but quietly degrades quality. So the `stable`-tag auto-advance (and a
rollback trigger) should be gated on **behavioral health signals** (the §35/§38
observables — cycle quality, step-ceiling rate, throughput), not merely "didn't
crash." That behavioral-governance layer is the real safety envelope for
unsupervised high-volume self-modification — bigger than this MVP, flagged here
so it isn't lost.

**MVP git scope:** items 1–2 (small, high-value). Item 3 (stable tag) is
adopted-direction and can phase in. Item 4 (off-box push) needs the
credential + branch policy. Behavioral governance is a separate, larger design.
