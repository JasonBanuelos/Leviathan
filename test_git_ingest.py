"""Tests for git-log boot ingest (OPEN_ITEMS #24.3).

Builds a throwaway git repo in a temp dir, commits into it, and drives
ingest_new_commits against a temp DB — so the test is hermetic (never
depends on THIS repo's live history) and offline. Covers: first-boot
window, incremental ingest across reboots, the up-to-date no-op, per-sha
idempotency after a simulated crash, watermark advance, content shape
(subject/body/files, trailer stripping), and the firstboot=0 watermark-only
path.
Run: python3 test_git_ingest.py
"""
import os
import subprocess
import tempfile
import shutil

from db import MiniDatabase
import git_ingest

_passed = 0
_failed = 0


def check(name, cond):
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  ✅ {name}")
    else:
        _failed += 1
        print(f"  ❌ {name}")


def _git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, check=True,
                   capture_output=True, text=True)


def _commit(repo, fname, content, message):
    with open(os.path.join(repo, fname), "w") as f:
        f.write(content)
    _git(repo, "add", fname)
    _git(repo, "commit", "-m", message)


def _make_repo():
    repo = tempfile.mkdtemp()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    return repo


def _make_db():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    return MiniDatabase(path), path


def test_first_boot_window():
    print("first-boot window ingests recent commits only:")
    repo = _make_repo()
    db, dbp = _make_db()
    try:
        # Distinctive per-commit tokens so FTS recall is unambiguous (a
        # shared phrase like "commit number N" degrades under FTS digit
        # stripping and matches everything).
        words = ["alphaword", "bravoword", "charlieword", "deltaword",
                 "echoword"]
        for i, w in enumerate(words):
            _commit(repo, f"f{i}.py", f"x{i}\n", f"change touching {w}")
        os.environ["LEVIATHAN_GIT_INGEST_FIRSTBOOT"] = "2"
        try:
            r = git_ingest.ingest_new_commits(db, repo_root=repo)
        finally:
            del os.environ["LEVIATHAN_GIT_INGEST_FIRSTBOOT"]
        check("mode first_boot", r.get("mode") == "first_boot")
        check("only the window ingested (2 of 5)", r.get("ingested") == 2)
        check("watermark advanced to HEAD",
              db.get_last_ingested_sha() is not None)
        # The two most-recent commits (delta, echo), not the older ones.
        check("most recent commit present",
              len(db.search_memories("echoword", limit=5)) >= 1)
        check("older commit outside window absent",
              len(db.search_memories("alphaword", limit=5)) == 0)
    finally:
        shutil.rmtree(repo)
        os.remove(dbp)


def test_incremental_and_up_to_date():
    print("incremental ingest across reboots + up-to-date no-op:")
    repo = _make_repo()
    db, dbp = _make_db()
    try:
        _commit(repo, "a.py", "1\n", "first commit")
        os.environ["LEVIATHAN_GIT_INGEST_FIRSTBOOT"] = "0"
        try:
            r0 = git_ingest.ingest_new_commits(db, repo_root=repo)
        finally:
            del os.environ["LEVIATHAN_GIT_INGEST_FIRSTBOOT"]
        check("firstboot=0 ingests nothing", r0.get("ingested") == 0)
        check("watermark set on first boot",
              db.get_last_ingested_sha() is not None)

        # New commits land; next boot ingests exactly them.
        _commit(repo, "b.py", "2\n", "second commit adds feature B")
        _commit(repo, "c.py", "3\n", "third commit adds feature C")
        r1 = git_ingest.ingest_new_commits(db, repo_root=repo)
        check("incremental mode", r1.get("mode") == "incremental")
        check("both new commits ingested", r1.get("ingested") == 2)
        check("feature B recall-able",
              len(db.search_memories("feature B", limit=5)) >= 1)

        # No new commits → clean no-op.
        r2 = git_ingest.ingest_new_commits(db, repo_root=repo)
        check("up_to_date no-op", r2.get("mode") == "up_to_date"
              and r2.get("ingested") == 0)
    finally:
        shutil.rmtree(repo)
        os.remove(dbp)


def test_crash_idempotency():
    print("per-sha idempotency after a simulated crash (watermark rewind):")
    repo = _make_repo()
    db, dbp = _make_db()
    try:
        os.environ["LEVIATHAN_GIT_INGEST_FIRSTBOOT"] = "0"
        try:
            _commit(repo, "a.py", "1\n", "base commit")
            git_ingest.ingest_new_commits(db, repo_root=repo)
        finally:
            del os.environ["LEVIATHAN_GIT_INGEST_FIRSTBOOT"]
        _commit(repo, "b.py", "2\n", "commit that will double-ingest")
        r1 = git_ingest.ingest_new_commits(db, repo_root=repo)
        check("ingested once", r1.get("ingested") == 1)

        # Simulate a crash between ingest and watermark-advance: rewind.
        base = subprocess.run(["git", "rev-parse", "HEAD~1"], cwd=repo,
                              capture_output=True, text=True).stdout.strip()
        db.set_last_ingested_sha(base)
        r2 = git_ingest.ingest_new_commits(db, repo_root=repo)
        check("re-run skips the already-present sha",
              r2.get("ingested") == 0 and r2.get("skipped") == 1)
        # Exactly one memory for that commit, not two.
        hits = db.search_memories("double-ingest", limit=10)
        check("no duplicate memory created", len(hits) == 1)
    finally:
        shutil.rmtree(repo)
        os.remove(dbp)


def test_content_shape():
    print("memory content: subject, body, files, trailer stripping:")
    repo = _make_repo()
    db, dbp = _make_db()
    try:
        with open(os.path.join(repo, "mod.py"), "w") as f:
            f.write("code\n")
        _git(repo, "add", "mod.py")
        msg = ("Rework the widget (OPEN_ITEMS #99)\n\n"
               "Chose approach X over Y because Y double-counts.\n\n"
               "Co-Authored-By: Someone <x@y>\n"
               "Claude-Session: https://example/session_x")
        _git(repo, "commit", "-m", msg)
        os.environ["LEVIATHAN_GIT_INGEST_FIRSTBOOT"] = "1"
        try:
            git_ingest.ingest_new_commits(db, repo_root=repo)
        finally:
            del os.environ["LEVIATHAN_GIT_INGEST_FIRSTBOOT"]
        m = db.search_memories("double-counts", limit=3)
        check("body reasoning ingested", len(m) == 1)
        content = m[0]["content"]
        check("subject present", "Rework the widget" in content)
        check("changed file listed", "mod.py" in content)
        check("git trailer stripped", "Claude-Session" not in content
              and "Co-Authored-By" not in content)
        check("source_ref is the sha marker",
              m[0]["source_refs"].startswith("git:"))
        check("category is a schema-valid value",
              m[0]["category"] == "fact")
    finally:
        shutil.rmtree(repo)
        os.remove(dbp)


def test_not_a_repo_and_disabled():
    print("degrades: non-repo dir + disable knob:")
    db, dbp = _make_db()
    plain = tempfile.mkdtemp()
    try:
        r = git_ingest.ingest_new_commits(db, repo_root=plain)
        check("non-repo → no_git, no crash", r.get("reason") == "no_git")

        os.environ["LEVIATHAN_GIT_INGEST"] = "off"
        try:
            r = git_ingest.ingest_new_commits(db, repo_root=plain)
        finally:
            del os.environ["LEVIATHAN_GIT_INGEST"]
        check("disable knob → disabled", r.get("reason") == "disabled")
    finally:
        shutil.rmtree(plain)
        os.remove(dbp)


if __name__ == "__main__":
    test_first_boot_window()
    test_incremental_and_up_to_date()
    test_crash_idempotency()
    test_content_shape()
    test_not_a_repo_and_disabled()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
