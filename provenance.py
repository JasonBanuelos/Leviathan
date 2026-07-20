"""File provenance — is a file on disk canon, or inherited litter?

OPEN_ITEMS #24.4 (Jason, 2026-07-19). Job 631401's aspirational-test
incident: a worker found stale stray tests on disk (`test_f4_validation.py`
etc. — committed on NO branch, inherited litter) that demanded the F4 gate
hard-reject, and began "fixing" the live code to match them. Nothing at the
point of edit told the agent those files were litter rather than canon.

The single highest-signal bit is **git tracking status**, not mtime: git
checkout rewrites mtime wholesale, so after every deploy the whole tree
looks freshly modified, but an untracked file that is on no branch is
provably not part of the reviewed codebase. mtime is kept as the weaker
freshness signal (the reviewer pre-check already used it well).

This module is pure stdlib + a `git` subprocess. It asserts nothing it
cannot verify: when git is unavailable or the path is outside any work
tree, tracking is reported ``unknown`` and never flagged as litter (a
/tmp artifact is expected to be untracked, not suspicious).
"""

import os
import re
import subprocess
import time

# The durable complement (#24.4): system-authored files should carry an
# origin header that survives copies and commits. This is the agreed marker
# format; enforcement ("no header → not citable as canon") is the deferred
# bigger move (promotion/pre-check validator). Detection is cheap and lives
# here so the header has a single definition the writer and the checker
# share. Surfaced only when PRESENT (a positive canon signal) — nagging its
# absence on every legacy file would be pure noise until the writer side
# ships.
ORIGIN_HEADER_RE = re.compile(
    r"Leviathan-Origin:\s*(?P<origin>[^\n\r]+)", re.IGNORECASE
)
ORIGIN_TOKEN = "Leviathan-Origin:"
_GIT_TIMEOUT_S = 5


def make_origin_header(task_id=None, goal=None, date=None,
                       comment_prefix: str = "#") -> str:
    """The canonical origin-stamp line (#24.4b). One definition so the writer
    (a worker stamping a file it authors) and the checker (origin_header /
    the reviewer pre-check) never drift. Survives copies and commits — git
    tracking is the strong canon signal, but only WHILE the file is in the
    tree; a header rides along when git cannot vouch (artifacts, copies).

    ``comment_prefix`` adapts to the file's language ('#' for py/yaml/sh,
    '//' for js/ts/c, '<!--' handled by the caller for html/md)."""
    import datetime as _dt
    parts = []
    if task_id:
        parts.append(str(task_id))
    if goal:
        parts.append(f"goal={goal}")
    parts.append(date or _dt.date.today().isoformat())
    return f"{comment_prefix} {ORIGIN_TOKEN} {' '.join(parts)}"


def _run_git(args, cwd) -> tuple:
    """(returncode, stdout) for `git <args>` run in ``cwd``; (None, '') on any
    failure (git missing, timeout, cwd gone)."""
    try:
        proc = subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True,
            timeout=_GIT_TIMEOUT_S,
        )
        return proc.returncode, proc.stdout
    except Exception:
        return None, ""


def git_tracking(path: str) -> str:
    """Classify ``path``'s git tracking status:

    - ``"tracked"``   — in the index (part of the reviewed codebase).
    - ``"untracked"`` — inside a git work tree but NOT tracked: the litter
      risk (committed on no branch, or never added).
    - ``"unknown"``   — not inside any work tree, or git unavailable. Never
      a litter signal (a /tmp artifact is legitimately untracked).
    """
    d = os.path.dirname(os.path.abspath(os.path.expanduser(path)))
    if not os.path.isdir(d):
        return "unknown"
    rc, _ = _run_git(["rev-parse", "--is-inside-work-tree"], cwd=d)
    if rc != 0:
        return "unknown"  # not a repo → tracking is not meaningful here
    base = os.path.basename(path.rstrip("/"))
    rc, _ = _run_git(["ls-files", "--error-unmatch", "--", base], cwd=d)
    if rc == 0:
        return "tracked"
    return "untracked"


def origin_header(path: str, scan_bytes: int = 2048):
    """Return the origin string if ``path`` carries a Leviathan-Origin header
    in its first ``scan_bytes`` bytes, else None."""
    try:
        with open(path, "r", errors="replace") as f:
            head = f.read(scan_bytes)
    except OSError:
        return None
    m = ORIGIN_HEADER_RE.search(head)
    return m.group("origin").strip() if m else None


def file_provenance(path: str) -> dict:
    """Full provenance record for ``path``. ``exists=False`` short-circuits
    the git/header probes. ``mtime_age_s`` is seconds since last modification
    (weak — git checkout resets it). ``tracking`` is the load-bearing bit."""
    p = os.path.expanduser(path)
    try:
        st = os.stat(p)
    except OSError:
        return {"path": path, "exists": False}
    is_dir = os.path.isdir(p)
    rec = {
        "path": path,
        "exists": True,
        "is_dir": is_dir,
        "size": st.st_size,
        "mtime_age_s": max(0.0, time.time() - st.st_mtime),
        "tracking": git_tracking(p),
    }
    if not is_dir:
        rec["origin"] = origin_header(p)
    return rec
