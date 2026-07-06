"""Tests for the extended-deliberation substrate (DELIBERATION_SPEC Parts 1-2).

Deterministic core only (no LLM): schema, accessors, FTS, the delta
discipline / consecutive-no-delta progress sense, the tool closures'
validation and warning paths, and the active-cap.
Run: python3 test_deliberation.py
"""
import os
import json
import tempfile

from db import MiniDatabase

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


def make_db():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    return MiniDatabase(path), path


class FakeBrainstormer:
    current_cycle_id = "cycle_test01"


def make_tools(db):
    from run_cognitive import _make_deliberation_tools
    return _make_deliberation_tools(db=db, brainstormer=FakeBrainstormer())


def test_db_lifecycle():
    print("DB lifecycle (create / phase / journal / conclude):")
    db, path = make_db()
    try:
        did = db.create_deliberation("Q3 goals", "What should our goals be?")
        d = db.get_deliberation(did)
        check("created active in diverge", d["status"] == "active" and d["phase"] == "diverge")
        check("listed as active", any(x["id"] == did for x in db.get_active_deliberations()))

        e1 = db.append_journal_entry(did, "Framing A vs framing B.",
                                     "new_option", delta="two framings",
                                     cycle_id="cycle_x")
        check("entry id returned", isinstance(e1, int) and e1 > 0)
        entries = db.get_journal_entries(did)
        check("entry stamps phase at write time", entries[0]["phase"] == "diverge")
        check("entry stamps cycle_id", entries[0]["cycle_id"] == "cycle_x")

        check("phase change ok", db.set_deliberation_phase(did, "research"))
        db.append_journal_entry(did, "Evidence for A.", "new_evidence")
        entries = db.get_journal_entries(did)
        check("second entry stamps new phase", entries[-1]["phase"] == "research")
        check("count is 2", db.count_journal_entries(did) == 2)

        check("conclude ok", db.conclude_deliberation(did, "Recommend A."))
        check("conclude is terminal", not db.conclude_deliberation(did, "again"))
        check("no longer active", db.get_active_deliberations() == [])
        check("report stored", db.get_deliberation(did)["report"] == "Recommend A.")
        check("phase change refused when concluded",
              not db.set_deliberation_phase(did, "converge"))
        try:
            db.append_journal_entry(did, "late", "no_delta")
            check("append refused when concluded", False)
        except ValueError:
            check("append refused when concluded", True)
    finally:
        os.unlink(path)


def test_db_validation():
    print("DB validation (delta_kind / phase / unknown ids):")
    db, path = make_db()
    try:
        did = db.create_deliberation("t", "q")
        try:
            db.append_journal_entry(did, "x", "bogus_kind")
            check("invalid delta_kind raises", False)
        except ValueError:
            check("invalid delta_kind raises", True)
        try:
            db.set_deliberation_phase(did, "bogus")
            check("invalid phase raises", False)
        except ValueError:
            check("invalid phase raises", True)
        try:
            db.append_journal_entry("delib_nope", "x", "no_delta")
            check("unknown deliberation raises", False)
        except ValueError:
            check("unknown deliberation raises", True)
    finally:
        os.unlink(path)


def test_no_delta_counting():
    print("Consecutive-no-delta progress sense:")
    db, path = make_db()
    try:
        did = db.create_deliberation("t", "q")
        check("0 with no entries", db.count_consecutive_no_delta(did) == 0)
        db.append_journal_entry(did, "a", "new_evidence")
        db.append_journal_entry(did, "b", "no_delta")
        db.append_journal_entry(did, "c", "no_delta")
        check("counts trailing run", db.count_consecutive_no_delta(did) == 2)
        db.append_journal_entry(did, "d", "killed_option")
        check("real delta resets to 0", db.count_consecutive_no_delta(did) == 0)
    finally:
        os.unlink(path)


def test_journal_fts():
    print("Journal FTS (search_journal):")
    db, path = make_db()
    try:
        d1 = db.create_deliberation("t1", "q1")
        d2 = db.create_deliberation("t2", "q2")
        db.append_journal_entry(d1, "The scheduler framing beats the daemon framing.",
                                "confidence_shift", delta="scheduler leads")
        db.append_journal_entry(d2, "Unrelated entry about backups.", "new_evidence")
        rows = db.search_journal("scheduler")
        check("finds match", len(rows) == 1 and rows[0]["deliberation_id"] == d1)
        check("snippet present", "scheduler" in rows[0]["snippet"].lower())
        check("scope filter works", db.search_journal("scheduler", deliberation_id=d2) == [])
        check("delta column searchable", len(db.search_journal("leads")) == 1)
    finally:
        os.unlink(path)


def test_tools_happy_path():
    print("Tool closures (happy path + provenance):")
    db, path = make_db()
    try:
        tools = make_tools(db)
        r = json.loads(tools["start_deliberation"]("Goals", "What next?", None))
        check("start ok", r.get("ok") is True and r["deliberation_id"])
        did = r["deliberation_id"]

        r = json.loads(tools["journal_append"](did, "Two framings.", "new_option", "opened"))
        check("append ok with counts", r.get("ok") is True and r["entry_count"] == 1
              and r["consecutive_no_delta"] == 0)
        check("cycle provenance stamped",
              db.get_journal_entries(did)[0]["cycle_id"] == "cycle_test01")

        r = json.loads(tools["set_deliberation_phase"](did, "research"))
        check("phase tool ok", r.get("ok") is True)

        r = json.loads(tools["journal_read"](did, 5))
        check("read returns entries + header",
              r["total_entries"] == 1 and r["phase"] == "research"
              and len(r["entries"]) == 1)

        r = json.loads(tools["journal_search"]("framings", None))
        check("search tool finds entry", r["count"] == 1)

        r = json.loads(tools["conclude_deliberation"](did, "Recommend X."))
        check("conclude ok with hint", r.get("ok") is True and "matrix_send" in r["hint"])
    finally:
        os.unlink(path)


def test_tools_validation_and_warnings():
    print("Tool closures (validation, cap, no-delta warning):")
    db, path = make_db()
    try:
        tools = make_tools(db)
        r = json.loads(tools["start_deliberation"]("", "q", None))
        check("empty title rejected", "error" in r)
        r = json.loads(tools["start_deliberation"]("t", "q", "goal_nope"))
        check("unknown goal_id rejected", "error" in r)

        d1 = json.loads(tools["start_deliberation"]("one", "q1", None))["deliberation_id"]
        json.loads(tools["start_deliberation"]("two", "q2", None))
        r = json.loads(tools["start_deliberation"]("three", "q3", None))
        check("active cap (2) enforced", "error" in r and len(r.get("active", [])) == 2)

        r = json.loads(tools["journal_append"](d1, "x" * 6001, "new_evidence", None))
        check("per-entry cap enforced", "error" in r and r["cap"] == 6000)
        r = json.loads(tools["journal_append"](d1, "x", "bogus", None))
        check("bad delta_kind returns valid list", "valid_delta_kinds" in r)
        r = json.loads(tools["journal_append"]("delib_nope", "x", "no_delta", None))
        check("unknown id is error JSON", "error" in r)

        for note in ("a", "b"):
            r = json.loads(tools["journal_append"](d1, note, "no_delta", None))
            check(f"no warning at {r['consecutive_no_delta']} no-delta",
                  "warning" not in r)
        r = json.loads(tools["journal_append"](d1, "c", "no_delta", None))
        check("pivot warning at 3 consecutive no-delta",
              "warning" in r and r["consecutive_no_delta"] == 3)

        r = json.loads(tools["set_deliberation_phase"](d1, "bogus"))
        check("bad phase returns valid list", "valid_phases" in r)
        r = json.loads(tools["conclude_deliberation"](d1, ""))
        check("empty report rejected", "error" in r)
        r = json.loads(tools["conclude_deliberation"]("delib_nope", "r"))
        check("conclude unknown id is error", r.get("changed") is False)
    finally:
        os.unlink(path)


def test_dispatch_selection():
    print("Idle-slot dispatch selection (_select_deliberation_to_advance):")
    from datetime import datetime, timedelta, timezone
    from run_cognitive import _select_deliberation_to_advance

    db, path = make_db()
    try:
        now = datetime.now(timezone.utc)
        check("no active -> None",
              _select_deliberation_to_advance(db, pace_s=900, now=now) is None)

        d1 = db.create_deliberation("one", "q1")
        # Never-journaled deliberation: anchor is created_at (just now),
        # so it waits out one pace window before its first idle slot.
        check("fresh never-journaled is paced",
              _select_deliberation_to_advance(db, pace_s=900, now=now) is None)
        later = now + timedelta(seconds=1000)
        sel = _select_deliberation_to_advance(db, pace_s=900, now=later)
        check("never-journaled eligible after window",
              sel is not None and sel["id"] == d1)

        # A fresh entry resets the clock (checked at real now — the DB
        # stamps wall-clock time, so the entry is ~0s old here).
        db.append_journal_entry(d1, "entry", "new_evidence")
        check("fresh entry is paced",
              _select_deliberation_to_advance(db, pace_s=900, now=now) is None)

        # Two deliberations: oldest-last-entry wins the slot.
        d2 = db.create_deliberation("two", "q2")
        db.append_journal_entry(d2, "entry", "new_evidence")
        much_later = now + timedelta(seconds=5000)
        sel = _select_deliberation_to_advance(db, pace_s=900, now=much_later)
        check("both stale -> one is picked", sel is not None)
        # d1's entry and d2's entry were written ~same time; concluding the
        # picked one must hand the slot to the other, not return None.
        db.conclude_deliberation(sel["id"], "done")
        other = d1 if sel["id"] == d2 else d2
        sel2 = _select_deliberation_to_advance(db, pace_s=900, now=much_later)
        check("concluded one drops out; other takes the slot",
              sel2 is not None and sel2["id"] == other)
        db.conclude_deliberation(other, "done")
        check("all concluded -> None",
              _select_deliberation_to_advance(db, pace_s=900, now=much_later) is None)
    finally:
        os.unlink(path)


def test_active_deliberations_stats():
    print("get_active_deliberations stats for the context surface:")
    db, path = make_db()
    try:
        did = db.create_deliberation("t", "q")
        db.append_journal_entry(did, "a", "new_evidence", delta="found A")
        db.append_journal_entry(did, "b", "no_delta")
        rows = db.get_active_deliberations()
        d = rows[0]
        check("entry_count", d["entry_count"] == 2)
        check("last delta_kind", d["last_delta_kind"] == "no_delta")
        check("consecutive_no_delta", d["consecutive_no_delta"] == 1)
        check("last_entry_at present", bool(d["last_entry_at"]))
    finally:
        os.unlink(path)


def test_start_dedup():
    print("start_deliberation dedup gate (the 617798 duplicate churn):")
    db, path = make_db()
    try:
        tools = make_tools(db)
        start = tools["start_deliberation"]

        q = ("What should our goals for the rest of the summer be, "
             "and how should we prioritize them?")
        r1 = json.loads(start("Summer 2026 Goals", q))
        check("first start ok", r1.get("ok") is True)

        # The exact title variants run 617798 created for the same question.
        for variant in ("summer_goals_2026", "summer_2026_goals",
                        "Summer 2026 goals and priorities",
                        "Summer 2026 Goal Planning",
                        "Summer 2026 Strategic Goals",
                        "Summer goals and priorities"):
            r = json.loads(start(variant, q))
            check(f"active dup blocked: {variant!r}",
                  "duplicate" in (r.get("error") or "")
                  and r.get("existing", {}).get("id") == r1["deliberation_id"])

        # Dup error must win over the cap error: fill the cap with the dup
        # plus one unrelated active, then retry the duplicate.
        r2 = json.loads(start("GLM 5.2 scout eval",
                              "Should scouts move to the GLM 5.2 model?"))
        check("unrelated second start ok", r2.get("ok") is True)
        r = json.loads(start("Summer 2026 Goals", q))
        check("dup error beats cap error",
              "duplicate" in (r.get("error") or ""))

        # Concluded-recently: same question re-surfaces the report.
        db.conclude_deliberation(r1["deliberation_id"],
                                 "Recommendation: pause SWE-Bench grind.")
        r = json.loads(start("Summer goal planning", q))
        check("recently-concluded dup blocked",
              "already deliberated" in (r.get("error") or ""))
        check("report snippet surfaced",
              "pause SWE-Bench" in (r.get("report_snippet") or ""))

        # Outside the dedup window the same question is allowed again.
        with db._get_connection() as conn:
            conn.execute(
                "UPDATE deliberations SET concluded_at = "
                "datetime('now', '-100 hours') WHERE id = ?",
                (r1["deliberation_id"],))
            conn.commit()
        r = json.loads(start("Summer goal planning", q))
        check("old conclusion does not block", r.get("ok") is True)

        # Genuinely different topics never trip the gate.
        db.conclude_deliberation(r["deliberation_id"], "done")
        r = json.loads(start("Fall 2026 goals",
                             "What should our goals be for the fall?"))
        check("different season allowed", r.get("ok") is True)
    finally:
        os.unlink(path)


if __name__ == "__main__":
    test_db_lifecycle()
    test_db_validation()
    test_no_delta_counting()
    test_journal_fts()
    test_tools_happy_path()
    test_tools_validation_and_warnings()
    test_dispatch_selection()
    test_active_deliberations_stats()
    test_start_dedup()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
