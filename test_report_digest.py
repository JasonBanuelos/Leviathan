"""Tests for the 3-day report generator (OPEN_ITEMS #7, Locutus Phase 3).

Deterministic + offline: seed a temp DB with a window of activity, then
exercise gather_digest, the verdict-state honesty mapping, the HTML/summary
renderers (origin stamp, badges, empty sections), the LLM-composition seam
(deterministic fallback + injected composer), and the env-gated cadence
(disabled / not-due / door-shut / sends + advances watermark + respects
quiet hours). Run: python3 test_report_digest.py
"""
import os
import tempfile
import contextlib
from datetime import datetime, timezone, timedelta

from db import MiniDatabase
import report_digest as R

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


class MockMatrix:
    def __init__(self):
        self.sent = []
        self.files = []

    def send_message(self, text):
        self.sent.append(text)
        return True

    def send_file(self, path, filename=None, msgtype="m.file"):
        self.files.append((path, filename))
        return True


@contextlib.contextmanager
def env(**kv):
    old = {k: os.environ.get(k) for k in kv}
    os.environ.update({k: str(v) for k, v in kv.items()})
    try:
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _make_db():
    fd, p = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    db = MiniDatabase(p)
    db.set_jason_timezone("America/Los_Angeles")
    return db, p


def _seed(db, now=None):
    now = now or datetime.now(timezone.utc)
    ts = now.strftime("%Y-%m-%d %H:%M:%S")
    with db._get_connection() as c:
        c.execute("INSERT INTO goals (id,description,status,kind,priority) "
                  "VALUES ('g_new','Ship the traps store','active','destination',80)")
        c.execute("INSERT INTO tasks (id,goal,status,result_summary,reviewer_verdict) "
                  "VALUES ('t_ok','Build traps table','done','made it','passed review: schema verified')")
        c.execute("INSERT INTO tasks (id,goal,status,result_summary,reviewer_verdict) "
                  "VALUES ('t_bad','Wire trap_query','failed','crash','REVIEW_FAILED: import error')")
        c.execute("INSERT INTO tasks (id,goal,status,result_summary) "
                  "VALUES ('t_unrev','Tidy imports','done','done but no review')")
        c.execute("INSERT INTO deliberations (id,title,question,status,report,concluded_at,created_at) "
                  "VALUES ('d1','Next move','What next?','concluded','Build failure-memory first.',?,?)",
                  (ts, ts))
        c.execute("INSERT INTO memory_entries (id,content,category,tags,source_refs,source_timestamp,status) "
                  "VALUES ('m1','Commit abc1234 (2026-07-20): Add traps table\n\nChose sqlite.','fact','git-commit,design-decision','git:abc1234',?, 'active')",
                  (ts,))
        c.execute("INSERT INTO messages (sender,content) VALUES ('jason','hi')")
        c.commit()


def test_gather_and_verdict_states():
    print("gather_digest + verdict honesty mapping:")
    db, p = _make_db()
    try:
        _seed(db)
        d = R.gather_digest(db, days=3)
        check("one decision", d["counts"]["decisions"] == 1)
        check("one task done counted (failed excluded)",
              d["counts"]["done"] == 2)  # t_ok + t_unrev
        check("one failed", d["counts"]["failed"] == 1)
        check("new goal detected", d["counts"]["goals_new"] >= 1)
        check("commit ingested into digest", d["counts"]["commits"] == 1)
        check("jason message counted", d["message_counts"]["jason"] == 1)

        check("passed verdict → passed-review",
              R._verdict_state("passed review: schema verified") == "passed-review")
        check("REVIEW_FAILED → review-incomplete",
              R._verdict_state("REVIEW_FAILED: import error") == "review-incomplete")
        check("None → unreviewed", R._verdict_state(None) == "unreviewed")

        # A task older than the window is excluded.
        old = (datetime.now(timezone.utc) - timedelta(days=10)).strftime("%Y-%m-%d %H:%M:%S")
        with db._get_connection() as c:
            c.execute("INSERT INTO tasks (id,goal,status,updated_at) "
                      "VALUES ('t_old','ancient','done',?)", (old,))
            c.commit()
        d2 = R.gather_digest(db, days=3)
        check("out-of-window task excluded", d2["counts"]["done"] == 2)
    finally:
        os.remove(p)


def test_render_html():
    print("HTML render — stamp, badges, sections, escaping:")
    db, p = _make_db()
    try:
        _seed(db)
        d = R.gather_digest(db, days=3)
        html = R.render_html(d, narrative=R.compose_narrative(d))
        check("origin header stamped (dogfoods #24.4b)",
              "Leviathan-Origin: report_digest" in html)
        check("self-contained (inline style, no external src)",
              "<style>" in html and "http://" not in html and "src=" not in html)
        check("passed-review badge shown", "passed review" in html)
        check("did-not-land section present", "Did not land" in html)
        check("decision title rendered", "Next move" in html)
        check("commit line rendered", "Add traps table" in html)
        check("theme-aware", "prefers-color-scheme" in html)

        # Empty digest → graceful empty sections, still valid.
        db2, p2 = _make_db()
        try:
            empty = R.gather_digest(db2, days=3)
            h2 = R.render_html(empty, narrative=R.compose_narrative(empty))
            check("empty period renders empty-states",
                  "No deliberations concluded" in h2
                  and "No tasks completed" in h2)
        finally:
            os.remove(p2)

        # HTML escaping of hostile content.
        db3, p3 = _make_db()
        try:
            with db3._get_connection() as c:
                c.execute("INSERT INTO tasks (id,goal,status,reviewer_verdict) "
                          "VALUES ('x','<script>alert(1)</script>','done','passed')")
                c.commit()
            h3 = R.render_html(R.gather_digest(db3, days=3))
            check("html-escapes task content",
                  "<script>alert(1)</script>" not in h3
                  and "&lt;script&gt;" in h3)
        finally:
            os.remove(p3)
    finally:
        os.remove(p)


def test_summary_and_composer_seam():
    print("summary + composer seam:")
    db, p = _make_db()
    try:
        _seed(db)
        d = R.gather_digest(db, days=3)
        s = R.render_summary(d)
        check("summary leads with the header", s.startswith("📋 Progress report"))
        check("summary names attachment", "Full report attached" in s)

        # Deterministic fallback with no composer.
        det = R.compose_narrative(d, composer=None)
        check("deterministic narrative present", "decision(s) reached" in det)

        # Injected composer is used when provided.
        calls = []
        def composer(prompt):
            calls.append(prompt)
            return "Locutus prose framing."
        out = R.compose_narrative(d, composer=composer)
        check("composer output used", out == "Locutus prose framing.")
        check("composer got a grounded prompt",
              calls and "do NOT invent" in calls[0])

        # A crashing composer falls back, never raises.
        def boom(prompt):
            raise RuntimeError("model down")
        out2 = R.compose_narrative(d, composer=boom)
        check("composer crash → deterministic fallback",
              "decision(s) reached" in out2)
    finally:
        os.remove(p)


def test_cadence_gate_and_delivery():
    print("cadence: disabled / not-due / door / send + watermark:")
    db, p = _make_db()
    mx = MockMatrix()
    try:
        _seed(db)
        # Disabled by default.
        r = R.maybe_send_report(db, mx)
        check("disabled by default", r.get("reason") == "disabled")

        now = datetime(2026, 6, 4, 21, 0, tzinfo=timezone.utc)  # 14:00 LA, door open
        with env(LEVIATHAN_REPORT_AUTO="on"):
            r = R.maybe_send_report(db, mx, now=now)
            check("due on first run → sent", r.get("sent") is True)
            check("summary delivered", len(mx.sent) == 1
                  and "Progress report" in mx.sent[0])
            check("html file attached", len(mx.files) == 1
                  and mx.files[0][0].endswith(".html"))
            check("watermark advanced",
                  db._get_system_state("last_report_at") is not None)

            # Immediately after → not due.
            r2 = R.maybe_send_report(db, mx, now=now + timedelta(hours=1))
            check("not due within interval", r2.get("reason") == "not_due")

            # After the interval, but during quiet hours → held.
            night = datetime(2026, 6, 5, 9, 0, tzinfo=timezone.utc)  # 02:00 LA
            with env(LEVIATHAN_REPORT_AUTO="on", LEVIATHAN_REPORT_INTERVAL_H="1"):
                r3 = R.maybe_send_report(db, mx, now=night)
                check("due but door shut → held for quiet hours",
                      r3.get("reason") == "door_shut")
                check("nothing sent at 2am", len(mx.sent) == 1)
    finally:
        os.remove(p)
        # Clean the report dir artifacts the send wrote.
        import shutil
        shutil.rmtree("data/reports", ignore_errors=True)


def test_report_is_due():
    print("report_is_due watermark logic:")
    db, p = _make_db()
    try:
        check("no watermark → due", R.report_is_due(db) is True)
        now = datetime.now(timezone.utc)
        db._set_system_state("last_report_at",
                             now.strftime("%Y-%m-%d %H:%M:%S"))
        with env(LEVIATHAN_REPORT_INTERVAL_H="72"):
            check("just sent → not due",
                  R.report_is_due(db, now=now + timedelta(hours=1)) is False)
            check("past interval → due",
                  R.report_is_due(db, now=now + timedelta(hours=73)) is True)
    finally:
        os.remove(p)


if __name__ == "__main__":
    test_gather_and_verdict_states()
    test_render_html()
    test_summary_and_composer_seam()
    test_cadence_gate_and_delivery()
    test_report_is_due()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
