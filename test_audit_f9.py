"""Offline tests for GROUNDING_AUDIT F9 — fast-path task shape (2026-07-16).

The fast path was lossy three ways: CLEAR_TASK/COMPLEX truncated the
task goal to latest_msg[:200] (the requirement record kept a fragment);
only the LAST unread message informed classification while the whole
batch was already marked read at fetch (F3 residue — a batch whose first
message holds the requirements and whose second says "go ahead" was
classified and acted on from "go ahead" alone); and the default
success_criteria ("...or Jason confirms satisfaction") was unfalsifiable,
so F2's reviewer graded against mush.

Now: the full joined batch goes into the goal and worker prompt, the
classifier sees the batch (tail-truncated at 1500 chars, newest content
preserved), and the criteria template demands one named verifiable
observable.

Run: python3 test_audit_f9.py
"""
import os
import tempfile

import run_cognitive as rc
from agents import HandlerResult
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


def make_classifier(verdict, seen_prompts):
    """Fake brainstormer with the .client.chat.completions.create shape;
    records every prompt it is asked to classify."""
    class _Obj:
        pass
    msg = _Obj(); msg.content = verdict
    choice = _Obj(); choice.message = msg
    resp = _Obj(); resp.choices = [choice]

    class _Completions:
        def create(self, **kwargs):
            seen_prompts.append(kwargs["messages"][-1]["content"])
            return resp

    b = _Obj()
    b.client = _Obj()
    b.client.chat = _Obj()
    b.client.chat.completions = _Completions()
    return b


BATCH = [
    {"id": 1, "content": "Please rename cognitive.log to cognitive_old.log "
                         "and gzip it, keeping the last 100 lines in a new "
                         "file called tail.txt. " + "Requirements detail. " * 20},
    {"id": 2, "content": "oh and put it all under logs/archive/"},
    {"id": 3, "content": "yeah go ahead"},
]


def run_fast_path(db, root, verdict, messages, seen_prompts):
    return rc.classify_and_route(
        unread_messages=messages,
        root_task=root,
        db=db, matrix=None, loader=None,
        worker_runner=None, reviewer_runner=None,
        context_builder=None,
        brainstormer=make_classifier(verdict, seen_prompts),
    )


def newest_task(db):
    with db._get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM tasks WHERE parent_id IS NOT NULL "
            "ORDER BY rowid DESC LIMIT 1").fetchone()
    return dict(row) if row else None


def test_clear_task_batch_shape():
    print("CLEAR_TASK: full batch into goal + worker prompt, observable criteria:")
    db, path = make_db()
    try:
        db.create_task("task_root", "the project", parent_id=None)
        root = db.get_task("task_root")
        prompts = []
        res = run_fast_path(db, root, "CLEAR_TASK", BATCH, prompts)
        check("fast path created work", res == HandlerResult.CREATED_WORK)

        t = newest_task(db)
        goal = t["goal"]
        check("goal not truncated to 200 chars", len(goal) > 200)
        check("goal carries the FIRST message's requirements",
              "rename cognitive.log" in goal)
        check("goal carries the middle message",
              "logs/archive/" in goal)
        check("goal carries the tail message", "yeah go ahead" in goal)

        wp = t["worker_prompt"] or ""
        check("worker prompt carries the full batch",
              "rename cognitive.log" in wp and "logs/archive/" in wp
              and "yeah go ahead" in wp)
        check("worker prompt states the batch size", "3 message(s)" in wp)

        sc = t["success_criteria"] or ""
        check("criteria demand a named verifiable observable",
              "observable" in sc and "file path" in sc)
        check("unfalsifiable 'Jason confirms satisfaction' default is gone",
              "confirms satisfaction" not in sc)

        check("classifier saw the batch, not just the tail",
              len(prompts) == 1 and "rename cognitive.log" in prompts[0]
              and "yeah go ahead" in prompts[0])
        check("classifier prompt states the batch size",
              "3 unread" in prompts[0])
    finally:
        os.remove(path)


def test_complex_batch_shape():
    print("COMPLEX: full batch into the decomposition goal:")
    db, path = make_db()
    try:
        db.create_task("task_root", "the project", parent_id=None)
        root = db.get_task("task_root")
        prompts = []
        res = run_fast_path(db, root, "COMPLEX", BATCH, prompts)
        check("fast path created decomposition work",
              res == HandlerResult.CREATED_WORK)
        t = newest_task(db)
        check("goal not truncated to 200 chars", len(t["goal"]) > 200)
        check("goal carries the first message's requirements",
              "rename cognitive.log" in t["goal"])
    finally:
        os.remove(path)


def test_classifier_tail_truncation_keeps_newest():
    print("classifier truncation is tail-biased (newest content survives):")
    db, path = make_db()
    try:
        db.create_task("task_root", "the project", parent_id=None)
        root = db.get_task("task_root")
        prompts = []
        long_batch = [
            {"id": 1, "content": "OLD-MARKER " + ("padding words " * 300)},
            {"id": 2, "content": "NEW-MARKER do the thing"},
        ]
        run_fast_path(db, root, "CLEAR_TASK", long_batch, prompts)
        check("newest message survives the classifier cap",
              "NEW-MARKER" in prompts[0])
        t = newest_task(db)
        check("but the task goal still carries the full old content",
              "OLD-MARKER" in t["goal"] and "NEW-MARKER" in t["goal"])
    finally:
        os.remove(path)


def test_edge_cases():
    print("edge cases:")
    db, path = make_db()
    try:
        prompts = []
        res = run_fast_path(db, None, "CLEAR_TASK",
                            [{"id": 1, "content": "   "}], prompts)
        check("all-blank batch falls through (None)", res is None)
        check("no classifier call for a blank batch", prompts == [])

        db.create_task("task_root", "the project", parent_id=None)
        root = db.get_task("task_root")
        prompts = []
        res = run_fast_path(
            db, root, "CLEAR_TASK",
            [{"id": 1, "content": ""}, {"id": 2, "content": "do the thing"}],
            prompts)
        check("blank messages inside a batch are skipped, task still created",
              res == HandlerResult.CREATED_WORK
              and "do the thing" in newest_task(db)["goal"])

        prompts = []
        res = run_fast_path(db, root, "CASUAL", BATCH, prompts)
        check("CASUAL still routes to the full brainstormer (F3 preserved)",
              res is None)
    finally:
        os.remove(path)


if __name__ == "__main__":
    test_clear_task_batch_shape()
    test_complex_batch_shape()
    test_classifier_tail_truncation_keeps_newest()
    test_edge_cases()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
