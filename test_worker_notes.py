"""Tests for worker notes (worker_notes.py) — the lateral worker channel.

Offline and deterministic. Covers the evidence check, the DB scope rules,
the poster's validation/cap/verification, a REAL AgentRunner run over the
real worker.yaml with a scripted model (so the post_note branch and the
executed-command ledger are exercised, not mocked), and reachability from
BOTH worker call sites plus the brainstormer context — presence of the
code is not the claim; reaching it from each path is.
Run: python3 test_worker_notes.py
"""
import json
import os
import tempfile

from db import MiniDatabase

REPO = os.path.dirname(os.path.abspath(__file__))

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


def ran(cmd, rc=0):
    return {"command": cmd, "returncode": rc}


# ---------------------------------------------------------------------------
# The evidence check (pure)
# ---------------------------------------------------------------------------

def test_verify_evidence():
    print("verify_evidence — citations checked against commands actually run:")
    from worker_notes import verify_evidence as v

    ex = [ran("cd /repo && cat src/parser.py"),
          ran("cat missing.txt", rc=1),
          ran("cd /repo && python3 -m pytest test_x.py -x", rc=1),
          ran("python3 -c \"import db; print(db.MiniDatabase('d.db').q('SELECT count(*) FROM tasks'))\"")]

    check("inferred needs no evidence", v("inferred", "", ex)[0] == "inferred")
    check("read_file: full path matched in a clean command → verified",
          v("read_file", "src/parser.py", ex)[0] == "verified")
    check("read_file: basename matches a path-qualified cite → verified",
          v("read_file", "/repo/src/parser.py", ex)[0] == "verified")
    s, d = v("read_file", "missing.txt", ex)
    check("read_file: only a FAILED command touched it → unverified",
          s == "unverified" and "failed" in d)
    s, d = v("read_file", "never_opened.py", ex)
    check("read_file: nothing touched it → unverified, says so",
          s == "unverified" and "no command" in d)
    s, d = v("ran_command", "pytest test_x.py", ex)
    check("ran_command: a failing run still counts (the failure is the finding)",
          s == "verified" and "rc=1" in d)
    check("ran_command: leading '$ ' and extra spaces tolerated",
          v("ran_command", "$ pytest   test_x.py", ex)[0] == "verified")
    check("ran_command: never-run command → unverified",
          v("ran_command", "make integration", ex)[0] == "unverified")
    s, d = v("ran_command", "ls", ex)
    check("ran_command: too-short ref cannot identify a command",
          s == "unverified" and "too short" in d)
    check("queried_db: query text inside a clean command → verified",
          v("queried_db", "SELECT count(*) FROM tasks", ex)[0] == "verified")
    check("queried_db: failed query → unverified",
          v("queried_db", "SELECT 1 FROM goals",
            [ran("python3 q.py 'SELECT 1 FROM goals'", rc=1)])[0] == "unverified")
    check("empty ref on a checked kind → unverified",
          v("read_file", "  ", ex)[0] == "unverified")
    check("no commands at all → unverified",
          v("read_file", "src/parser.py", [])[0] == "unverified")


def test_observation_returncode():
    print("observation_returncode — reads env_adapter's JSON observation:")
    from worker_notes import observation_returncode as rc
    check("clean JSON", rc(json.dumps({"returncode": 2, "output": "x"})) == 2)
    check("regex fallback on non-JSON",
          rc('garbage {"returncode": 0, "output": "trunc') == 0)
    check("absent → None", rc("Error: tool crashed") is None)


# ---------------------------------------------------------------------------
# DB scope rules
# ---------------------------------------------------------------------------

def _seed_goal_tasks(db):
    db.create_goal("goal_a", "ship the parser")
    db.create_goal("goal_b", "unrelated")
    db.create_task("task_root", "the project", goal_id="goal_a")
    db.create_task("task_w1", "worker one", parent_id="task_root", goal_id="goal_a")
    db.create_task("task_w2", "worker two", parent_id="task_root", goal_id="goal_a")
    db.create_task("task_other", "other goal", goal_id="goal_b")


def _note(db, task_id, goal_id, parent, content, status="verified"):
    return db.add_worker_note(
        task_id=task_id, goal_id=goal_id, parent_task_id=parent,
        note_kind="finding", content=content, evidence_kind="read_file",
        evidence_ref="src/parser.py", evidence_status=status,
        evidence_detail="author ran: cat src/parser.py")


def test_db_scopes():
    print("DB — goal scope, parent fallback, exclusion, author status:")
    db, path = make_db()
    try:
        _seed_goal_tasks(db)
        _note(db, "task_w1", "goal_a", "task_root", "note one")
        _note(db, "task_w1", "goal_a", "task_root", "note two")
        _note(db, "task_other", "goal_b", None, "other goal's note")
        db.update_task_status("task_w1", "failed")

        notes = db.get_worker_notes(goal_id="goal_a")
        check("goal scope returns only that goal's notes",
              [n["content"] for n in notes] == ["note one", "note two"])
        check("oldest first", notes[0]["id"] < notes[1]["id"])
        check("author status joined (read at render time)",
              notes[0]["author_status"] == "failed")
        check("exclude_task_id drops the reader's own notes",
              db.get_worker_notes(goal_id="goal_a",
                                  exclude_task_id="task_w1") == [])
        check("limit keeps the MOST RECENT, still oldest-first",
              [n["content"] for n in db.get_worker_notes(goal_id="goal_a", limit=1)]
              == ["note two"])

        db.create_task("task_free_root", "goal-less project")
        db.create_task("task_free_w", "goal-less worker", parent_id="task_free_root")
        _note(db, "task_free_w", None, "task_free_root", "goal-less note")
        check("goal-less scope falls back to the parent task",
              [n["content"] for n in db.get_worker_notes(parent_task_id="task_free_root")]
              == ["goal-less note"])
        check("parent fallback does not leak goal-scoped notes",
              db.get_worker_notes(parent_task_id="task_root") == [])
        check("no scope → nothing", db.get_worker_notes() == [])
    finally:
        os.remove(path)


# ---------------------------------------------------------------------------
# The poster
# ---------------------------------------------------------------------------

class _P:
    """Stand-in for a parsed WorkerAction on a post_note step."""
    def __init__(self, **kw):
        self.note_kind = kw.get("note_kind")
        self.note_content = kw.get("note_content")
        self.evidence_kind = kw.get("evidence_kind")
        self.evidence_ref = kw.get("evidence_ref")


def test_poster():
    print("make_note_poster — validation, verification, cap, kill switch:")
    import worker_notes as wn
    db, path = make_db()
    try:
        _seed_goal_tasks(db)
        post = wn.make_note_poster(db, "task_w1", "goal_a", "task_root")
        ex = [ran("cat src/parser.py")]

        r = json.loads(post(_P(note_kind="bogus", note_content="",
                               evidence_kind="vibes"), ex))
        check("invalid note → error naming every problem",
              "error" in r and "note_kind" in r["error"]
              and "empty" in r["error"] and "evidence_kind" in r["error"])
        check("invalid note stored nothing",
              db.get_worker_notes(goal_id="goal_a") == [])

        r = json.loads(post(_P(note_kind="Finding", note_content="parser is regex-based",
                               evidence_kind="read_file",
                               evidence_ref="src/parser.py"), ex))
        check("grounded note → verified, id returned",
              r.get("evidence_status") == "verified" and r.get("posted"))
        r = json.loads(post(_P(note_kind="warning", note_content="tests need network",
                               evidence_kind="ran_command",
                               evidence_ref="pytest test_net.py"), ex))
        check("false citation → stored UNVERIFIED, author told how to fix",
              r.get("evidence_status") == "unverified" and "run the command" in r.get("note", ""))
        r = json.loads(post(_P(note_kind="need", note_content="x" * 2000,
                               evidence_kind="inferred"), ex))
        check("over-long content truncated, and the author is told",
              r.get("truncated_to") == wn.NOTE_CONTENT_CAP)
        rows = db.get_worker_notes(goal_id="goal_a")
        check("statuses persisted as computed",
              [n["evidence_status"] for n in rows]
              == ["verified", "unverified", "inferred"])
        check("kind normalised to lowercase", rows[0]["note_kind"] == "finding")
        check("stored content respects the cap",
              len(rows[2]["content"]) == wn.NOTE_CONTENT_CAP)

        for i in range(10):
            last = json.loads(post(_P(note_kind="finding", note_content=f"n{i}",
                                      evidence_kind="inferred"), ex))
        check("per-run cap enforced",
              "cap reached" in last.get("error", "")
              and len(db.get_worker_notes(goal_id="goal_a", limit=50))
              == wn.NOTES_PER_RUN_CAP)

        post2 = wn.make_note_poster(db, "task_w2", "goal_a", "task_root")
        check("cap is per run, not global",
              "posted" in json.loads(post2(_P(note_kind="finding", note_content="ok",
                                              evidence_kind="inferred"), [])))

        broken = wn.make_note_poster(db, "task_does_not_exist", "goal_a", None)
        r = json.loads(broken(_P(note_kind="finding", note_content="x",
                                 evidence_kind="inferred"), []))
        check("DB error comes back as an observation, not an exception",
              r.get("error", "").startswith("note not stored"))

        os.environ["LEVIATHAN_WORKER_NOTES"] = "off"
        try:
            check("kill switch: no poster",
                  wn.make_note_poster(db, "task_w1", "goal_a", None) is None)
            check("kill switch: nothing rendered",
                  wn.render_notes(db, "goal_a", None) == "")
        finally:
            del os.environ["LEVIATHAN_WORKER_NOTES"]
    finally:
        os.remove(path)


def test_render():
    print("render_notes — tags carry evidence status to the reader:")
    from worker_notes import render_notes
    db, path = make_db()
    try:
        _seed_goal_tasks(db)
        _note(db, "task_w1", "goal_a", "task_root", "parser is regex-based")
        db.add_worker_note(
            task_id="task_w1", goal_id="goal_a", parent_task_id="task_root",
            note_kind="warning", content="tests need network",
            evidence_kind="ran_command", evidence_ref="pytest test_net.py",
            evidence_status="unverified",
            evidence_detail="no command in the author's run contains that text")
        db.add_worker_note(
            task_id="task_w1", goal_id="goal_a", parent_task_id="task_root",
            note_kind="need", content="which DB is canonical?",
            evidence_kind="inferred", evidence_ref=None,
            evidence_status="inferred", evidence_detail="no evidence cited")

        text = render_notes(db, "goal_a", "task_root", exclude_task_id="task_w2")
        check("verified tag", "[finding · VERIFIED · read_file `src/parser.py`]" in text)
        check("unverified tag carries the reason",
              "UNVERIFIED · cited ran_command `pytest test_net.py`" in text
              and "no command in the author's run" in text)
        check("inferred tag", "[need · INFERRED — no evidence cited]" in text)
        check("author + status shown", "task_w1 (pending)" in text)
        check("worker preface says leads, not facts", "leads, not facts" in text)
        check("brainstormer preface names `need`",
              "request only you can act on" in
              render_notes(db, "goal_a", None, audience="brainstormer"))
        check("empty scope → empty string", render_notes(db, "goal_b", None) == "")

        class _Boom:
            def get_worker_notes(self, **kw):
                raise RuntimeError("db gone")
        check("read failure → empty string, no raise",
              render_notes(_Boom(), "goal_a", None) == "")
    finally:
        os.remove(path)


# ---------------------------------------------------------------------------
# A real AgentRunner over the real worker.yaml, scripted model
# ---------------------------------------------------------------------------

def _worker_runner(script, bash):
    from agents import AgentRunner
    from prompt_loader import PromptLoader
    loader = PromptLoader(os.path.join(REPO, "prompts"))
    runner = AgentRunner(role="worker", prompt_loader=loader,
                         tools={"bash": bash}, client=object(), model="dummy")
    seq = iter(script)
    seen = []

    def fake_call_api(messages, response_format):
        seen.append(messages[-1]["content"])
        return next(seq)

    runner._call_api = fake_call_api
    return runner, seen


def _step(action, **kw):
    return json.dumps({"thought_process": "t", "action": action, **kw})


def test_run_agentic_post_note():
    print("run_agentic — post_note step, checked against the real run:")
    from agents import WorkerAction
    from worker_notes import make_note_poster
    db, path = make_db()
    try:
        _seed_goal_tasks(db)

        def bash(cmd):
            rc = 1 if "missing" in cmd else 0
            return json.dumps({"returncode": rc, "output": "contents"})

        script = [
            _step("run_bash", bash_command="cat src/parser.py"),
            _step("run_bash", bash_command="cat missing.cfg"),
            _step("post_note", note_kind="finding", note_content="parser is regex-based",
                  evidence_kind="read_file", evidence_ref="src/parser.py"),
            _step("post_note", note_kind="warning", note_content="cfg is authoritative",
                  evidence_kind="read_file", evidence_ref="missing.cfg"),
            _step("post_note", note_kind="finding", note_content="saw it in a dream",
                  evidence_kind="read_file", evidence_ref="src/lexer.py"),
            _step("finish", deliverables="$ cat src/parser.py\ncontents",
                  trajectory_summary="done"),
        ]
        runner, seen = _worker_runner(script, bash)
        out, traj = runner.run_agentic(
            user_content="TASK", response_format=WorkerAction,
            note_poster=make_note_poster(db, "task_w1", "goal_a", "task_root"))

        check("run finishes normally after notes", out.action == "finish")
        statuses = [n["evidence_status"] for n in db.get_worker_notes(goal_id="goal_a")]
        check("read + note citing it → verified; failed read → unverified; "
              "never-touched file → unverified",
              statuses == ["verified", "unverified", "unverified"])
        check("worker saw the verification result as its next observation",
              any('"evidence_status": "verified"' in m for m in seen))
        check("trajectory records the note", "Note (finding, read_file" in traj)

        # No poster → the step is answered, the run continues.
        runner, seen = _worker_runner([
            _step("post_note", note_kind="finding", note_content="x",
                  evidence_kind="inferred"),
            _step("finish", deliverables="d", trajectory_summary="s"),
        ], bash)
        out, _ = runner.run_agentic(user_content="TASK", response_format=WorkerAction)
        check("no poster → 'not available', run continues to finish",
              out.action == "finish"
              and any("not available" in m for m in seen))
    finally:
        os.remove(path)


# ---------------------------------------------------------------------------
# Reachability — both worker paths and the brainstormer context
# ---------------------------------------------------------------------------

class _RecordingLoader:
    def __init__(self):
        self.worker_kw = None

    def assemble_worker_prompt(self, **kw):
        self.worker_kw = kw
        return "WORKER PROMPT"

    def assemble_reviewer_prompt(self, **kw):
        return "REVIEWER PROMPT"


class _PostingWorker:
    """Posts one note through whatever poster the call site handed it."""
    def __init__(self):
        self.poster = None

    def run_agentic(self, **kw):
        from agents import WorkerAction
        self.poster = kw.get("note_poster")
        if self.poster:
            self.poster(_P(note_kind="finding", note_content="from the call site",
                           evidence_kind="read_file", evidence_ref="a.py"),
                        [ran("cat a.py")])
        return WorkerAction(thought_process="t", action="finish",
                            deliverables="$ cat a.py\nx"), "traj"


class _PassReviewer:
    def run_review(self, user_content):
        from agents import ReviewerOutput
        return ReviewerOutput(passed=True, evaluation_details="ok"), ""


def test_call_site_execute_existing_task():
    print("run_cognitive._execute_existing_task carries notes both ways:")
    import run_cognitive as rc
    from matrix_client import MockMatrixClient
    db, path = make_db()
    try:
        _seed_goal_tasks(db)
        _note(db, "task_w1", "goal_a", "task_root", "sibling's lead")
        db.create_task("task_p2", "use the lead", parent_id="task_root",
                       goal_id="goal_a", worker_prompt="go",
                       success_criteria="done")
        db.update_task_status("task_p2", "pending")
        loader, worker = _RecordingLoader(), _PostingWorker()
        rc._execute_existing_task(
            task=db.get_task("task_p2"), db=db, matrix=MockMatrixClient(),
            loader=loader, worker_runner=worker, reviewer_runner=_PassReviewer())
        check("sibling note reached the worker prompt",
              "sibling's lead" in (loader.worker_kw or {}).get("worker_notes", ""))
        check("worker was handed a poster", callable(worker.poster))
        mine = [n for n in db.get_worker_notes(goal_id="goal_a")
                if n["task_id"] == "task_p2"]
        check("its note landed on the right task and goal",
              len(mine) == 1 and mine[0]["content"] == "from the call site"
              and mine[0]["evidence_status"] == "verified")
    finally:
        os.remove(path)


def test_call_site_execute_and_review():
    print("handler.execute_and_review carries notes both ways:")
    from agents import BrainstormerOutput
    from handler import execute_and_review
    from matrix_client import MockMatrixClient
    db, path = make_db()
    try:
        _seed_goal_tasks(db)
        _note(db, "task_w1", "goal_a", "task_root", "sibling's lead")
        loader, worker = _RecordingLoader(), _PostingWorker()
        execute_and_review(
            output=BrainstormerOutput(mode="worker_prompt", task_goal="use the lead",
                                      worker_prompt="go", success_criteria="done"),
            db=db, matrix=MockMatrixClient(), worker_runner=worker,
            reviewer_runner=_PassReviewer(), loader=loader,
            active_root=db.get_task("task_root"))
        check("sibling note reached the worker prompt",
              "sibling's lead" in (loader.worker_kw or {}).get("worker_notes", ""))
        check("worker was handed a poster", callable(worker.poster))
        new = [n for n in db.get_worker_notes(goal_id="goal_a")
               if n["task_id"] not in ("task_w1",)]
        check("its note landed scoped to the root's goal",
              len(new) == 1 and new[0]["parent_task_id"] == "task_root")
    finally:
        os.remove(path)


def test_brainstormer_context():
    print("ContextBuilder — brainstormer sees the goal's notes:")
    from context import ContextBuilder
    db, path = make_db()
    try:
        _seed_goal_tasks(db)
        root = db.get_task("task_root")
        m = ContextBuilder(db).build(root_task=root)
        check("no notes → no section", m.resolve_section_name("Worker notes") is None)
        db.add_worker_note(
            task_id="task_w1", goal_id="goal_a", parent_task_id="task_root",
            note_kind="need", content="need Jason's call on the schema",
            evidence_kind="inferred", evidence_ref=None,
            evidence_status="inferred", evidence_detail="no evidence cited")
        m = ContextBuilder(db).build(root_task=root)
        key = m.resolve_section_name("Worker notes")
        body = m.sections[key]["content"] if key else ""
        check("section renders with the need", "need Jason's call" in body)
        check("section is forgettable",
              key is not None and m.sections[key]["forgettable"])
    finally:
        os.remove(path)


# ---------------------------------------------------------------------------
# Schema ↔ prompt agreement
# ---------------------------------------------------------------------------

def test_prompt_agrees_with_schema():
    print("worker.yaml and WorkerAction agree:")
    import typing
    from agents import WorkerAction
    from prompt_loader import PromptLoader
    from worker_notes import NOTES_PER_RUN_CAP, NOTE_KINDS, EVIDENCE_KINDS
    loader = PromptLoader(os.path.join(REPO, "prompts"))
    prompt = loader.load("worker")["system_prompt"]
    actions = typing.get_args(WorkerAction.model_fields["action"].annotation)
    check("every schema action is named in the prompt",
          all(f'"{a}"' in prompt for a in actions))
    check("every note field is named in the prompt",
          all(f in prompt for f in ("note_kind", "note_content",
                                    "evidence_kind", "evidence_ref")))
    check("every kind the poster accepts is taught",
          all(k in prompt for k in NOTE_KINDS + EVIDENCE_KINDS))
    check("the per-run cap the prompt states is the real one",
          f"At most {NOTES_PER_RUN_CAP} notes per run" in prompt)


if __name__ == "__main__":
    test_verify_evidence()
    test_observation_returncode()
    test_db_scopes()
    test_poster()
    test_render()
    test_run_agentic_post_note()
    test_call_site_execute_existing_task()
    test_call_site_execute_and_review()
    test_brainstormer_context()
    test_prompt_agrees_with_schema()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
