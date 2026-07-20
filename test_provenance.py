"""Tests for file provenance (OPEN_ITEMS #24.4) — git tracking status +
origin header, and their injection into the reviewer artifact pre-check.

The load-bearing distinction: tracked (canon) vs untracked-in-repo (the
job-631401 litter shape) vs outside-any-repo (a /tmp artifact — expected,
never flagged). Exercised against THIS real git repo plus temp files.
Run: python3 test_provenance.py
"""
import os
import tempfile

import provenance
from provenance import (
    file_provenance, git_tracking, origin_header, make_origin_header,
)
from handler import artifact_precheck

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


REPO = os.path.dirname(os.path.abspath(__file__))


def test_git_tracking():
    print("git_tracking — tracked / untracked / unknown:")
    # A file that is definitely tracked in this repo.
    check("tracked repo file → tracked",
          git_tracking(os.path.join(REPO, "handler.py")) == "tracked")

    # An untracked file created inside the repo → litter risk.
    stray = os.path.join(REPO, "_prov_stray_tmp.py")
    open(stray, "w").write("x\n")
    try:
        check("untracked file inside repo → untracked",
              git_tracking(stray) == "untracked")
    finally:
        os.remove(stray)

    # A file outside any work tree → unknown (never flagged as litter).
    fd, outside = tempfile.mkstemp(suffix=".txt")
    os.close(fd)
    try:
        check("file outside any repo → unknown",
              git_tracking(outside) == "unknown")
    finally:
        os.remove(outside)

    check("missing path → unknown", git_tracking("/no/such/dir/x.py") == "unknown")


def test_origin_header():
    print("origin header detection:")
    d = tempfile.mkdtemp()
    withh = os.path.join(d, "withheader.py")
    open(withh, "w").write(
        "# Leviathan-Origin: task_abc123 goal_x 2026-07-20\nprint(1)\n")
    without = os.path.join(d, "plain.py")
    open(without, "w").write("print(2)\n")
    check("header parsed", origin_header(withh) == "task_abc123 goal_x 2026-07-20")
    check("no header → None", origin_header(without) is None)
    check("provenance carries origin",
          file_provenance(withh).get("origin") == "task_abc123 goal_x 2026-07-20")


def test_make_origin_header():
    print("make_origin_header — canonical stamp, round-trips through parser:")
    h = make_origin_header(task_id="task_abc123", goal="goal_x",
                           date="2026-07-20")
    check("carries the token", provenance.ORIGIN_TOKEN in h)
    check("carries task id", "task_abc123" in h)
    check("parser round-trips the stamp", origin_header.__module__ and
          provenance.ORIGIN_HEADER_RE.search(h) is not None)
    # A file stamped with the generator reads back as having an origin.
    d = tempfile.mkdtemp()
    f = os.path.join(d, "stamped.py")
    open(f, "w").write(h + "\nprint(1)\n")
    check("stamped file → origin detected",
          origin_header(f) is not None and "task_abc123" in origin_header(f))
    check("comment prefix adapts",
          make_origin_header(task_id="t", comment_prefix="//").startswith("//"))


def test_origin_header_tiebreaks_untracked():
    print("origin header is the litter tiebreaker among untracked files:")
    # Two untracked files in the repo: one stamped, one not.
    stamped = os.path.join(REPO, "_prov_stamped_tmp.py")
    open(stamped, "w").write(
        make_origin_header(task_id="task_real", goal="goal_y") + "\ncode\n")
    bare = os.path.join(REPO, "_prov_bare_tmp.py")
    open(bare, "w").write("aspirational litter, no provenance\n")
    try:
        text = f"Wrote {stamped} and also changed code to satisfy {bare}."
        block = artifact_precheck(text)
        check("stamped untracked → self-authored, not litter",
              "self-authored (origin header present)" in block)
        check("bare untracked → flagged no-origin litter",
              "no origin header" in block)
        check("litter banner fires (a bare untracked file is present)",
              "inherited litter" in block)
        # A run where the ONLY untracked file is stamped → no litter banner.
        clean = artifact_precheck(f"Delivered {stamped}.")
        check("stamped-only run → no litter banner",
              "inherited litter" not in clean
              and "self-authored" in clean)
    finally:
        os.remove(stamped)
        os.remove(bare)


def test_file_provenance_record():
    print("file_provenance record shape:")
    p = file_provenance(os.path.join(REPO, "handler.py"))
    check("exists true", p.get("exists") is True)
    check("not a dir", p.get("is_dir") is False)
    check("has size", p.get("size", 0) > 0)
    check("tracking present", p.get("tracking") == "tracked")
    check("mtime age non-negative", p.get("mtime_age_s", -1) >= 0)

    missing = file_provenance("/no/such/file_xyz.py")
    check("missing → exists false", missing.get("exists") is False)

    d = file_provenance(REPO)
    check("directory → is_dir true", d.get("is_dir") is True)


def test_precheck_integration():
    print("artifact_precheck — tracking status injected:")
    stray = os.path.join(REPO, "_prov_stray_precheck.py")
    open(stray, "w").write("aspirational test litter\n")
    fd, outside = tempfile.mkstemp(suffix=".log")
    os.close(fd)
    try:
        text = (f"Created {os.path.join(REPO, 'handler.py')}, "
                f"changed code to satisfy {stray}, "
                f"and wrote a log to {outside}.")
        block = artifact_precheck(text)
        check("tracked file tagged tracked", "tracked in git" in block)
        check("untracked file flagged", "⚠️ UNTRACKED" in block)
        check("untracked triggers the litter guidance",
              "inherited litter" in block)
        check("outside-repo file not flagged as litter",
              "tracking n/a (outside the repo)" in block)
        # The outside file must NOT be the one that raised the litter banner;
        # only the in-repo untracked stray should.
        check("size still reported (F2 regression)",
              "EXISTS —" in block and "bytes" in block)
    finally:
        os.remove(stray)
        os.remove(outside)

    # No untracked artifacts → no litter banner.
    clean = artifact_precheck(f"See {os.path.join(REPO, 'handler.py')}.")
    check("clean deliverables → no litter banner",
          "inherited litter" not in clean and "tracked in git" in clean)


if __name__ == "__main__":
    test_git_tracking()
    test_origin_header()
    test_make_origin_header()
    test_origin_header_tiebreaks_untracked()
    test_file_provenance_record()
    test_precheck_integration()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
