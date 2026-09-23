"""
Promote-and-confirm ledger for self-modification (MVP).

The cognitive pipeline can self-edit prompt/code files but, in job 537173, had
no reliable way to *deploy and confirm* a change: it drove a 3-actor async
workflow (agent stages → watchdog promotes → process reloads) with no shared
state, inferred status from ambiguous `diff`s, and reached for `restart_system`
to force the issue — which was broken and took the pipeline down.

This module is the thin coordination layer that replaces diff-guessing with a
definite confirm (PROMOTE_CONFIRM_MVP_SPEC):

  agent writes .staged/<basename>
     └─ request_promotion(path, reason)  → sidecar record {id, hash, status}
  watchdog pass: validate .staged/X → backup → promote to live (prompts/ or root)
  main loop (every iteration): loader.reload()  → prompts re-read from disk
     └─ confirm_change(id)  → {promoted: live==staged, in_effect: loaded==staged}

Canonical hash everywhere = sha256 of the raw file bytes:
  - staged_hash : hash of .staged/X at request_promotion time
  - live_hash   : hash of the live file (prompts/X or X) right now
  - loaded_hash : hash PromptLoader recorded when it last read that role's file

promoted = (live_hash == staged_hash) · in_effect = (loaded_hash == staged_hash)

The sidecar (data/staged_changes.json) is ephemeral coordination; git is the
durable ledger (the watchdog commits each promote). The agent is the only
writer in MVP; the file lock guards against future concurrent threads.
"""

import fcntl
import hashlib
import json
import os
import subprocess
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional


# ---------------------------------------------------------------------------
# Configuration / conventions
# ---------------------------------------------------------------------------

# Records in a terminal state older than this are garbage-collected on write.
GC_AGE_DAYS = 7

# Valid lifecycle states for a change record.
STATE_STAGED = "staged"
STATE_PROMOTED = "promoted"
STATE_IN_EFFECT = "in_effect"
STATE_REJECTED = "rejected"
STATE_SUPERSEDED = "superseded"
STATE_DRIFT = "drift"
# Terminal verdict for a promoted code change whose promoted bytes were later
# overwritten by edits outside this ledger. Distinct from STATE_SUPERSEDED
# ("replaced by a newer request for the same path").
STATE_SUPERSEDED_BY_EVOLUTION = "superseded_by_evolution"

_OPEN_STATES = {STATE_STAGED, STATE_PROMOTED}
_TERMINAL_STATES = {
    STATE_IN_EFFECT,
    STATE_REJECTED,
    STATE_SUPERSEDED,
    STATE_SUPERSEDED_BY_EVOLUTION,
}


def sha256_file(path: Path) -> Optional[str]:
    """sha256 hex of a file's raw bytes, or None if it does not exist."""
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except (FileNotFoundError, IsADirectoryError, OSError):
        return None


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def classify_target(target_path: str) -> tuple[bool, bool, Optional[str]]:
    """Validate a target path against the allowlist and classify it.

    Returns (allowed, requires_restart, reason). The convention mirrors the
    watchdog's promotion (watchdog.sh): `.staged/*.yaml` → `prompts/`,
    `.staged/*.py` → repo root. So the only legal targets are:
      - prompts/<name>.yaml  → hot-reloadable, requires_restart=False
      - <name>.py            → top-level module, requires_restart=True
    Anything else (subdirectories, traversal, absolute paths) is rejected.
    """
    t = (target_path or "").strip()
    if not t:
        return False, False, "empty target_path"
    if t.startswith("/") or ".." in Path(t).parts:
        return False, False, f"target_path must be a repo-relative path without '..': {t!r}"

    parts = Path(t).parts
    if len(parts) == 2 and parts[0] == "prompts" and t.endswith(".yaml"):
        return True, False, None
    if len(parts) == 1 and t.endswith(".py"):
        return True, True, None
    return (
        False,
        False,
        f"target_path not on the allowlist (prompts/*.yaml or top-level *.py): {t!r}",
    )


def _role_for_target(target_path: str) -> Optional[str]:
    """Prompt role name for a prompts/*.yaml target, else None."""
    parts = Path(target_path).parts
    if len(parts) == 2 and parts[0] == "prompts" and target_path.endswith(".yaml"):
        return Path(target_path).stem
    return None


class PromotionLedger:
    """Sidecar-backed ledger of staged self-modification changes."""

    def __init__(
        self,
        repo_root: str = ".",
        data_dir: Optional[str] = None,
        staged_dir: Optional[str] = None,
    ):
        self.repo_root = Path(repo_root).resolve()
        self.data_dir = Path(data_dir) if data_dir else self.repo_root / "data"
        self.staged_dir = Path(staged_dir) if staged_dir else self.repo_root / ".staged"
        self.sidecar_path = self.data_dir / "staged_changes.json"
        self.lock_path = self.data_dir / "staged_changes.json.lock"
        # {target_path: live_hash} captured once by confirm_on_boot(); None until then.
        self._boot_snapshot: Optional[dict] = None

    # -- low-level sidecar IO (atomic, flock-guarded) ----------------------

    def _read_records(self) -> list[dict]:
        try:
            raw = self.sidecar_path.read_text()
        except FileNotFoundError:
            return []
        if not raw.strip():
            return []
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            # Corruption: treat as empty and log; never crash (spec §6).
            print(f"⚠️  promotion: sidecar {self.sidecar_path} corrupt, treating as empty")
            return []
        return data if isinstance(data, list) else []

    def _write_records(self, records: list[dict]) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(self.data_dir), prefix=".staged_changes.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(records, f, indent=2)
            os.replace(tmp, self.sidecar_path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def _mutate(self, fn: Callable[[list[dict]], Any]) -> Any:
        """Run fn under an exclusive flock as a read-modify-write transaction."""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        with open(self.lock_path, "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                records = self._read_records()
                result = fn(records)
                self._gc(records)
                self._write_records(records)
                return result
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def _gc(self, records: list[dict]) -> None:
        """Drop terminal-state records older than GC_AGE_DAYS (in place)."""
        cutoff = time.time() - GC_AGE_DAYS * 86400
        keep = []
        for r in records:
            if r.get("status") in _TERMINAL_STATES:
                ts = r.get("promoted_at") or r.get("created_at")
                if ts and _iso_to_epoch(ts) < cutoff:
                    continue
            keep.append(r)
        records[:] = keep

    # -- public API --------------------------------------------------------

    def request_promotion(
        self, target_path: str, reason: str, created_by_cycle: Optional[str] = None
    ) -> dict:
        """Record a request to promote a staged change.

        Hashes `.staged/<basename>` at call time. Supersedes any open record
        for the same target. Returns the created record, or {"error": ...}.
        """
        allowed, requires_restart, why = classify_target(target_path)
        if not allowed:
            return {"error": f"target_path rejected: {why}"}

        basename = Path(target_path).name
        staged_file = self.staged_dir / basename
        staged_hash = sha256_file(staged_file)
        if staged_hash is None:
            return {
                "error": f"no staged file at {staged_file} — write the change to "
                f".staged/{basename} before requesting promotion",
            }

        live_hash = sha256_file(self.repo_root / target_path)

        record = {
            "id": f"chg_{uuid.uuid4().hex[:8]}",
            "target_path": target_path,
            "staged_path": f".staged/{basename}",
            "staged_hash": staged_hash,
            "pre_live_hash": live_hash,
            "created_by_cycle": created_by_cycle,
            "created_at": _now_iso(),
            "status": STATE_STAGED,
            "requires_restart": requires_restart,
            "validation_error": None,
            "promoted_at": None,
            "reason": reason,
        }

        def _do(records: list[dict]):
            for r in records:
                if r.get("target_path") == target_path and r.get("status") in _OPEN_STATES:
                    r["status"] = STATE_SUPERSEDED
            records.append(record)

        self._mutate(_do)
        return record

    def _evaluate(self, record: dict, loaded_hash_fn: Optional[Callable[[str], Optional[str]]]) -> dict:
        """Compute the live promote/in_effect state of a record (read-only)."""
        target_path = record["target_path"]
        staged_hash = record.get("staged_hash")
        requires_restart = record.get("requires_restart", False)
        live_hash = sha256_file(self.repo_root / target_path)

        # loaded_hash_fn is positive evidence that the running process has the
        # staged bytes in memory (PromptLoader's loaded hash for prompts, the
        # boot snapshot for code). When provided it applies regardless of
        # requires_restart; requires_restart only gates the AUTOMATIC path
        # (no loaded-hash evidence), since code cannot hot-reload.
        loaded_hash = None
        if loaded_hash_fn is not None:
            try:
                loaded_hash = loaded_hash_fn(target_path)
            except Exception:
                loaded_hash = None

        promoted = live_hash is not None and live_hash == staged_hash
        in_effect = loaded_hash is not None and loaded_hash == staged_hash

        # Drift: live exists but matches neither staged nor the pre-promotion
        # live hash (tampering/corruption/race) — signal, never auto-act.
        pre_live = record.get("pre_live_hash")
        is_drift = (
            live_hash is not None
            and live_hash != staged_hash
            and pre_live is not None
            and live_hash != pre_live
        )

        human_committed = False
        if is_drift:
            import subprocess
            try:
                # If clean in git, it's a legitimate human commit, not unexplained drift.
                res1 = subprocess.run(
                    ["git", "diff", "--quiet", "HEAD", "--", str(target_path)],
                    cwd=str(self.repo_root),
                    capture_output=True
                )
                if res1.returncode == 0:
                    res2 = subprocess.run(
                        ["git", "ls-files", "--error-unmatch", str(target_path)],
                        cwd=str(self.repo_root),
                        capture_output=True
                    )
                    if res2.returncode == 0:
                        human_committed = True
            except Exception:
                pass

        if record.get("status") == STATE_SUPERSEDED:
            state = STATE_SUPERSEDED
            reason = "a newer request for this path superseded it"
        elif record.get("status") == STATE_REJECTED:
            state = STATE_REJECTED
            reason = record.get("validation_error") or "rejected"
        elif record.get("status") == STATE_SUPERSEDED_BY_EVOLUTION:
            state = STATE_SUPERSEDED_BY_EVOLUTION
            reason = record.get("validation_error") or "superseded by later edits"
        elif in_effect:
            state, reason = STATE_IN_EFFECT, None
        elif human_committed:
            state = STATE_SUPERSEDED_BY_EVOLUTION
            reason = "superseded by a human commit (clean in git)"
        elif is_drift:
            state = STATE_DRIFT
            reason = "live file matches neither staged nor pre-promotion hash"
        elif promoted and requires_restart:
            state = STATE_PROMOTED
            reason = "code change promoted; restart_system required to load it"
        elif promoted:
            state = STATE_PROMOTED
            reason = "promoted but not yet reloaded; will take effect next cycle"
        else:
            state = STATE_STAGED
            reason = "staged, awaiting watchdog promotion"

        return {
            "change_id": record["id"],
            "target_path": target_path,
            "staged_hash": staged_hash,
            "live_hash": live_hash,
            "loaded_hash": loaded_hash,
            "promoted": promoted,
            "in_effect": in_effect,
            "state": state,
            "requires_restart": requires_restart,
            "reason": reason,
        }

    def confirm_change(
        self, change_id: str, loaded_hash_fn: Optional[Callable[[str], Optional[str]]] = None
    ) -> dict:
        """Return the live deployment state of a change and persist the status."""
        def _do(records: list[dict]):
            rec = next((r for r in records if r.get("id") == change_id), None)
            if rec is None:
                return {"error": f"no such change_id: {change_id}"}
            result = self._evaluate(rec, loaded_hash_fn)
            # Persist forward-only status transitions; never clobber terminal.
            if rec.get("status") not in (STATE_REJECTED, STATE_SUPERSEDED):
                new_status = result["state"]
                if new_status in (STATE_PROMOTED, STATE_IN_EFFECT) and not rec.get("promoted_at"):
                    rec["promoted_at"] = _now_iso()
                # Drift is signal-only and never persisted EXCEPT for a
                # promoted requires_restart code change: there the promoted
                # bytes are gone from disk, so drift IS the verdict (signal
                # beats silence). Drift on a STAGED record is a race/tamper
                # during staging: signal, never auto-act.
                should_persist = (new_status != STATE_DRIFT) or (
                    rec.get("status") == STATE_PROMOTED and rec.get("requires_restart")
                )
                if should_persist:
                    rec["status"] = new_status
            return result

        return self._mutate(_do)

    def confirm_on_boot(self) -> dict:
        """Confirm-on-boot evaluation for code changes (spec section 11 Phase 2).

        At process boot the running code IS whatever was on disk when the
        process started, so the live file hash is the loaded-code hash. For
        every open (non-terminal) record with requires_restart=true:

          - status 'promoted' and live_hash == staged_hash
              -> 'in_effect' (records in_effect_at + boot_confirmed=True):
                 the restart actually loaded the promoted bytes.
          - status 'promoted' and live_hash == pre_live_hash
              -> 'rejected': promoted bytes absent at boot; live matches the
                 pre-promotion hash (rolled back or never landed).
          - status 'promoted' and live_hash matches neither staged nor
            pre_live_hash
              -> 'superseded_by_evolution' (terminal): the promoted bytes
                 were overwritten by later edits outside this ledger.
          - status 'staged' and .staged/<basename> no longer exists
              -> 'rejected' (orphaned record: quarantined or cleaned without
                 ledger write-back).

        Everything else is left untouched and reported as still pending.
        Also caches a boot snapshot {target_path: live_hash} on self for use
        as loaded_hash_fn evidence via boot_snapshot_hash(). Persists the
        sidecar. Returns {in_effect_confirmed, rejected, still_pending} as
        lists of record ids, plus in_effect_changes: one
        {id, target_path, reason} per confirmed change, captured here
        because the write that confirms a record can also GC it (#36), so
        the ids alone may not be resolvable afterwards.
        """
        snapshot: dict = {}
        report: dict = {"in_effect_confirmed": [], "rejected": [],
                        "still_pending": [], "in_effect_changes": []}

        def _do(records: list[dict]):
            for r in records:
                if r.get("status") in _TERMINAL_STATES or not r.get("requires_restart"):
                    continue
                target_path = r.get("target_path")
                if not target_path:
                    continue
                live_hash = sha256_file(self.repo_root / target_path)
                snapshot[target_path] = live_hash
                status = r.get("status")
                if status == STATE_PROMOTED and live_hash is not None and live_hash == r.get("staged_hash"):
                    r["status"] = STATE_IN_EFFECT
                    r["in_effect_at"] = _now_iso()
                    r["boot_confirmed"] = True
                    report["in_effect_confirmed"].append(r["id"])
                    report["in_effect_changes"].append({
                        "id": r["id"], "target_path": target_path,
                        "reason": r.get("reason")})
                elif (
                    status == STATE_PROMOTED
                    and live_hash is not None
                    and r.get("pre_live_hash")
                    and live_hash == r["pre_live_hash"]
                ):
                    r["status"] = STATE_REJECTED
                    r["validation_error"] = (
                        "promoted bytes absent at boot; live matches "
                        "pre-promotion hash (rolled back or never landed)"
                    )
                    report["rejected"].append(r["id"])
                elif status == STATE_PROMOTED and live_hash is not None:
                    # live_hash != staged_hash here (first branch missed):
                    # diverged from both staged and pre-promotion hashes.
                    r["status"] = STATE_SUPERSEDED_BY_EVOLUTION
                    r["validation_error"] = (
                        "live file diverged from promoted bytes; change "
                        "superseded by later edits"
                    )
                    report["rejected"].append(r["id"])
                elif status == STATE_STAGED and not (self.staged_dir / Path(target_path).name).exists():
                    r["status"] = STATE_REJECTED
                    r["validation_error"] = (
                        "staged file missing at boot (quarantined or cleaned "
                        "without ledger write-back)"
                    )
                    report["rejected"].append(r["id"])
                else:
                    report["still_pending"].append(r["id"])

        self._mutate(_do)
        self._boot_snapshot = snapshot
        return report

    def boot_snapshot_hash(self, target_path: str) -> Optional[str]:
        """Boot-snapshot live hash for target_path, or None if confirm_on_boot
        has not run yet or the target was not an open requires_restart record.
        Suitable as loaded_hash_fn for code paths (run_cognitive.py)."""
        if self._boot_snapshot is None:
            return None
        return self._boot_snapshot.get(target_path)

    def list_open(
        self, loaded_hash_fn: Optional[Callable[[str], Optional[str]]] = None
    ) -> list[dict]:
        """Evaluated state of every non-terminal record (for context surfacing)."""
        records = self._read_records()
        out = []
        for r in records:
            if r.get("status") in _TERMINAL_STATES:
                continue
            ev = self._evaluate(r, loaded_hash_fn)
            ev["reason_text"] = r.get("reason", "")
            out.append(ev)
        return out


# ---------------------------------------------------------------------------
# Watchdog liveness + agent-driven restart (spec §5.4)
# ---------------------------------------------------------------------------

def restart_watchdog(
    ledger: PromotionLedger,
    heartbeat_age_fn: Callable[[], Optional[int]],
    *,
    watchdog_interval: Optional[int] = None,
    launch_cmd: Optional[str] = None,
    cooldown_s: Optional[int] = None,
    stamp_path: Optional[str] = None,
    poll_seconds: int = 30,
    notify: Optional[Callable[[str], None]] = None,
) -> dict:
    """Restart the watchdog Slurm job iff the promoter looks down — guarded.

    1. Precondition: an open (staged/promoted) record exists AND the watchdog
       heartbeat is older than 2× WATCHDOG_INTERVAL. Else no-op.
    2. Cooldown: refuse if a restart fired within the last cooldown window.
    3. Launch: `sbatch watchdog.sh` (env-overridable).
    4. Post-check: poll the heartbeat for ~poll_seconds; report if it refreshed.
    5. Notify either way.
    """
    if watchdog_interval is None:
        watchdog_interval = int(os.environ.get("WATCHDOG_INTERVAL", "120"))
    if launch_cmd is None:
        launch_cmd = os.environ.get("LEVIATHAN_WATCHDOG_LAUNCH_CMD", "sbatch watchdog.sh")
    if cooldown_s is None:
        cooldown_s = int(os.environ.get("LEVIATHAN_WATCHDOG_RESTART_COOLDOWN", "600"))
    stamp = Path(stamp_path) if stamp_path else (ledger.data_dir / "watchdog_restart.stamp")

    def _notify(msg: str) -> None:
        if notify is not None:
            try:
                notify(msg)
            except Exception as e:
                print(f"⚠️  restart_watchdog notify failed: {e}")

    # 1. Precondition — only act with a pending change.
    open_records = [r for r in ledger._read_records() if r.get("status") in _OPEN_STATES]
    if not open_records:
        return {"ok": False, "reason": "no pending change — nothing waiting on the watchdog"}

    age = heartbeat_age_fn()
    threshold = 2 * watchdog_interval
    if age is not None and age <= threshold:
        return {"ok": False, "reason": f"watchdog healthy (heartbeat {age}s old, threshold {threshold}s)"}

    # 2. Cooldown.
    try:
        last = float(stamp.read_text().strip())
    except (FileNotFoundError, ValueError, OSError):
        last = 0.0
    since = time.time() - last
    if since < cooldown_s:
        return {
            "ok": False,
            "reason": f"cooldown: last restart {int(since)}s ago (< {cooldown_s}s)",
        }

    # Stamp before launching so a crash mid-launch still honors the cooldown.
    try:
        ledger.data_dir.mkdir(parents=True, exist_ok=True)
        stamp.write_text(str(time.time()))
    except OSError as e:
        print(f"⚠️  restart_watchdog: could not write cooldown stamp: {e}")

    # 3. Launch.
    try:
        proc = subprocess.run(
            launch_cmd, shell=True, capture_output=True, text=True, timeout=60
        )
    except Exception as e:
        msg = f"restart_watchdog: launch failed ({type(e).__name__}: {e})"
        _notify("🚨 " + msg)
        return {"ok": False, "reason": msg}

    if proc.returncode != 0:
        msg = f"restart_watchdog: '{launch_cmd}' exited {proc.returncode}: {proc.stderr.strip()}"
        _notify("🚨 " + msg)
        return {"ok": False, "reason": msg, "stderr": proc.stderr.strip()}

    launched = proc.stdout.strip()

    # 4. Post-check: poll for a refreshed heartbeat.
    deadline = time.time() + poll_seconds
    refreshed = False
    while time.time() < deadline:
        new_age = heartbeat_age_fn()
        if new_age is not None and new_age <= watchdog_interval:
            refreshed = True
            break
        time.sleep(2)

    msg = (
        f"restart_watchdog: launched ({launched or 'ok'}); "
        f"heartbeat {'refreshed' if refreshed else 'NOT refreshed within %ds' % poll_seconds}"
    )
    _notify(("✅ " if refreshed else "⚠️ ") + msg)
    return {"ok": True, "launched": launched, "heartbeat_refreshed": refreshed, "reason": msg}


def _iso_to_epoch(ts: str) -> float:
    """Best-effort parse of an ISO-8601 timestamp to epoch seconds."""
    try:
        s = ts.replace("Z", "+00:00")
        return datetime.fromisoformat(s).timestamp()
    except (ValueError, AttributeError):
        return time.time()
