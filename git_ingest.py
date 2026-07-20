"""Git-log boot ingest — the commit stream as a design-decision sense.

OPEN_ITEMS #24.3, part 3 of the findability item (Jason's framing,
2026-07-19). The consolidator only ingests pipeline traffic (messages,
task/deliberation output), so design decisions made in Jason+Claude
sessions — which land as *commits*, not chat — never cross into the memory
system. A worker recalling "why is the F4 check warn-only?" found nothing,
because the decision lived only in a commit message and session history.

The commit log IS that dense channel. At each boot this module ingests the
commits since the last-seen sha (subject + body + changed-file list) as
memory entries, and advances the watermark to HEAD. A diff-driven boot
digest turns "explore what's new each reboot" into a mechanical sense
rather than hoping the day's question happens to route through what changed.

Idempotent by construction: the watermark skips already-seen commits, and a
per-sha source_ref (`git:<sha12>`) dedups even if a crash lands between
ingest and watermark-advance. Pure stdlib + a `git` subprocess; degrades to
a no-op (logged) outside a work tree or without git.
"""

import os
import subprocess

# Category MUST be one of the memory_entries CHECK values
# ('fact','pattern','episode','preference') — a commit is a durable fact
# about the codebase; the design-decision semantics ride in the tags.
_MEM_CATEGORY = "fact"
_MEM_TAGS = "git-commit,design-decision"
_GIT_TIMEOUT_S = 15

# Field/record separators inside git's own output — control chars that
# cannot appear in a commit message, so the parse never collides with
# message text. Metadata and changed-files are fetched in SEPARATE git
# calls: %b (multi-line body) and --name-only (newline-separated files) in
# one call are genuinely ambiguous to parse (body-end vs file-start), so
# two clean passes beat one fragile one — negligible cost at boot.
_FS = "\x1f"
_RS = "\x1e"


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default


def _run_git(args, repo_root):
    """(returncode, stdout) or (None, '') on any failure."""
    try:
        proc = subprocess.run(
            ["git", *args], cwd=repo_root, capture_output=True, text=True,
            timeout=_GIT_TIMEOUT_S,
        )
        return proc.returncode, proc.stdout
    except Exception as e:
        print(f"⚠️  [git_ingest] git {args[0]} failed: {type(e).__name__}: {e}")
        return None, ""


def _head_sha(repo_root):
    rc, out = _run_git(["rev-parse", "HEAD"], repo_root)
    if rc != 0 or not out.strip():
        return None
    return out.strip()


def _changed_files(repo_root, rev_range, limit) -> dict:
    """Map full-sha → [changed files] via one --name-only pass. The record
    separator precedes each sha, so splitting on it yields clean per-commit
    blocks (`SHA\\nfile1\\nfile2`) with no body to disambiguate."""
    args = ["log", f"--pretty=format:{_RS}%H", "--name-only", f"-n{limit}"]
    if rev_range:
        args.insert(1, rev_range)
    rc, out = _run_git(args, repo_root)
    if rc != 0 or not out:
        return {}
    files_by_sha = {}
    for block in out.split(_RS):
        lines = [ln for ln in block.splitlines() if ln.strip()]
        if not lines:
            continue
        sha, files = lines[0].strip(), [ln.strip() for ln in lines[1:]]
        files_by_sha[sha] = files
    return files_by_sha


def _log_commits(repo_root, rev_range, limit):
    """Parse `git log` into commit dicts, oldest first (so memory recency
    matches commit order). ``rev_range`` None = the most recent ``limit``
    commits (first-boot window). Metadata and changed-files come from two
    separate passes (see the separator note above)."""
    fmt = _FS.join(["%H", "%h", "%cI", "%s", "%b"])
    args = ["log", f"--pretty=format:{fmt}{_RS}", f"-n{limit}"]
    if rev_range:
        args.insert(1, rev_range)
    rc, out = _run_git(args, repo_root)
    if rc != 0 or not out.strip():
        return []
    files_by_sha = _changed_files(repo_root, rev_range, limit)
    commits = []
    for rec in out.split(_RS):
        if not rec.strip():
            continue
        parts = rec.split(_FS)
        if len(parts) < 5:
            continue
        full, short, date, subject, body = parts[:5]
        full = full.strip()
        commits.append({
            "sha": full, "short": short.strip(), "date": date.strip(),
            "subject": subject.strip(), "body": body.strip(),
            "files": files_by_sha.get(full, []),
        })
    commits.reverse()  # oldest first
    return commits


# Trailer lines that are provenance plumbing, not design content — dropped
# from the memory body so recall isn't polluted with co-author / session URLs.
_TRAILER_PREFIXES = ("co-authored-by:", "claude-session:", "signed-off-by:",
                     "co-developed-by:", "🤖 generated with")


def _strip_trailers(body: str) -> str:
    kept = [ln for ln in body.splitlines()
            if not ln.strip().lower().startswith(_TRAILER_PREFIXES)]
    return "\n".join(kept).strip()


def _format_commit_memory(c, max_body: int, max_files: int) -> str:
    """Render a commit as a retrievable design-decision memory."""
    lines = [f"Commit {c['short']} ({c['date'][:10]}): {c['subject']}"]
    body = _strip_trailers(c["body"]) if c["body"] else ""
    if body:
        if len(body) > max_body:
            body = body[:max_body].rstrip() + " …[truncated]"
        lines.append("")
        lines.append(body)
    files = c["files"]
    if files:
        shown = files[:max_files]
        extra = len(files) - len(shown)
        flist = ", ".join(shown) + (f" (+{extra} more)" if extra > 0 else "")
        lines.append("")
        lines.append(f"Files changed: {flist}")
    return "\n".join(lines)


def ingest_new_commits(db, repo_root=None) -> dict:
    """Ingest commits since the last-seen sha into memories; advance the
    watermark. Returns a summary dict. Never raises — a boot step must not
    take the pipeline down.

    Knobs (env):
      LEVIATHAN_GIT_INGEST=off      disable entirely (default on)
      LEVIATHAN_GIT_INGEST_MAX      cap per-boot ingest (default 50)
      LEVIATHAN_GIT_INGEST_FIRSTBOOT  first-boot recent-window size,
                                      0 = watermark-only (default 5)
      LEVIATHAN_GIT_INGEST_BODY / _FILES  content caps (2000 / 20)
    """
    if os.environ.get("LEVIATHAN_GIT_INGEST", "on").strip().lower() == "off":
        return {"ok": False, "reason": "disabled"}

    repo_root = repo_root or os.path.dirname(os.path.abspath(__file__))
    head = _head_sha(repo_root)
    if head is None:
        print("ℹ️  [git_ingest] not a git work tree (or git unavailable) — "
              "skipping boot ingest")
        return {"ok": False, "reason": "no_git"}

    max_commits = _env_int("LEVIATHAN_GIT_INGEST_MAX", 50)
    max_body = _env_int("LEVIATHAN_GIT_INGEST_BODY", 2000)
    max_files = _env_int("LEVIATHAN_GIT_INGEST_FILES", 20)

    try:
        last = db.get_last_ingested_sha()
    except Exception as e:
        print(f"⚠️  [git_ingest] watermark read failed: {e}")
        return {"ok": False, "reason": "watermark_read"}

    if not last:
        window = _env_int("LEVIATHAN_GIT_INGEST_FIRSTBOOT", 5)
        if window <= 0:
            # Establish the watermark without dumping history — subsequent
            # boots ingest only genuinely-new commits.
            db.set_last_ingested_sha(head)
            print(f"ℹ️  [git_ingest] first boot: watermark set to {head[:12]}, "
                  f"no history ingested (firstboot window = 0)")
            return {"ok": True, "ingested": 0, "mode": "first_boot_watermark"}
        commits = _log_commits(repo_root, None, window)
        mode = "first_boot"
    elif last == head:
        return {"ok": True, "ingested": 0, "mode": "up_to_date"}
    else:
        commits = _log_commits(repo_root, f"{last}..HEAD", max_commits)
        mode = "incremental"

    ingested, skipped = 0, 0
    for c in commits:
        ref = f"git:{c['sha'][:12]}"
        try:
            if db.memory_source_ref_exists(ref):
                skipped += 1
                continue
            content = _format_commit_memory(c, max_body, max_files)
            # check_duplicates=False: sha dedup already ran, and two distinct
            # commits with similar subjects ("fix tests") must not collapse.
            db.create_memory_entry(
                content=content, category=_MEM_CATEGORY, tags=_MEM_TAGS,
                source_refs=ref, source_timestamp=c["date"],
                check_duplicates=False, goal_id=None,
            )
            ingested += 1
        except Exception as e:
            print(f"⚠️  [git_ingest] failed to store {ref}: "
                  f"{type(e).__name__}: {e}")

    try:
        db.set_last_ingested_sha(head)
    except Exception as e:
        print(f"⚠️  [git_ingest] watermark advance failed (will re-ingest "
              f"next boot; sha dedup protects against dupes): {e}")

    print(f"📥 [git_ingest] {mode}: ingested {ingested} commit(s) as memories "
          f"({skipped} already present); watermark → {head[:12]}")
    return {"ok": True, "ingested": ingested, "skipped": skipped,
            "mode": mode, "head": head}
