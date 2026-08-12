"""The 3-day report — Locutus Phase 3, first deliverable under the §57
relationship contract (OPEN_ITEMS #7).

The contract (§57): "a report every ~3 days, digestible in ~15 minutes, with
visuals and the polish of a professional reporting to a supervisor —
thoughts, ideas, plans, implementation progress." This module is the
mechanical spine of that: a deterministic digest of the last N days pulled
from the DB (decisions concluded, work finished with its review verdicts,
goals/direction moved, implementation progress from the git-ingest channel),
rendered to a clean self-contained HTML report and a plain-text summary.

Two deliberate design choices, both from the queue guidance:

- **Hand-assemble report #1 first to set the format bar** (#7). So the CLI
  produces a report on demand for review, and the auto-cadence
  (`maybe_send_report`) is **env-gated OFF** (`LEVIATHAN_REPORT_AUTO`): the
  pipeline ships it inert until the format is signed off, the same
  warn-ramp discipline every gate uses.
- **The report is a first-class, timed deliverable, not chatter.** It
  respects Locutus's door (never delivered during quiet hours) but bypasses
  the salience altitude/dedup gate — those police discretionary pings, and
  a scheduled supervisor report is neither discretionary nor a near-
  duplicate. The 3-day cadence IS its timing governor.

The composition spine is deterministic (honest, well-structured, works
offline and can't hallucinate). The LLM seam is `compose_narrative`: an
injected composer adds a narrative framing ON TOP of the deterministic
digest, never replacing the ground-truth sections. That keeps the report
grounded even as it gets better prose — the same "gates beat vibes" stance
as the rest of the system. The seam's real caller is
`locutus.make_report_composer()` (wired at the idle-loop cadence hook and
behind the CLI `--compose` flag); with no composer, or on any composer
fault, the deterministic one-paragraph lead stands.
"""

import os
import html as _html
from datetime import datetime, timedelta, timezone

from provenance import ORIGIN_TOKEN


def _now():
    return datetime.now(timezone.utc)


def _since_iso(days: float, now=None) -> str:
    now = now or _now()
    return (now - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")


def _verdict_state(verdict) -> str:
    """Condense a reviewer_verdict into passed / failed / unreviewed for the
    honesty column (grounding: a 'done' task that never passed review is not
    the same as one that did)."""
    if not verdict:
        return "unreviewed"
    v = verdict.strip().lower()
    if v.startswith("review_failed") or "unverified_pass_refused" in v:
        return "review-incomplete"
    if v.startswith("fail") or "passed=false" in v or "not passed" in v:
        return "failed-review"
    if "pass" in v:
        return "passed-review"
    return "reviewed"


def gather_digest(db, days: float = 3, now=None) -> dict:
    """Pull the window's activity into a structured digest. Pure reads; never
    mutates. Each section degrades to empty on a query error rather than
    taking the report down."""
    now = now or _now()
    since = _since_iso(days, now)

    def _safe(fn, default):
        try:
            return fn()
        except Exception as e:
            print(f"⚠️  [report] section read failed ({fn.__name__}): "
                  f"{type(e).__name__}: {e}")
            return default

    delibs = _safe(
        lambda: [d for d in db.get_recently_concluded_deliberations(
            within_hours=int(days * 24)) ], [])
    tasks = _safe(lambda: db.get_tasks_finished_since(since), [])
    goals = _safe(lambda: db.get_goals_touched_since(since), [])
    commits = _safe(lambda: db.get_git_ingest_memories_since(since), [])
    msg_counts = _safe(lambda: db.count_messages_since(since),
                       {"jason": 0, "system": 0})

    done = [t for t in tasks if t.get("status") == "done"]
    failed = [t for t in tasks
              if t.get("status") in ("failed", "failed_resolved", "stuck")]
    new_goals = [g for g in goals if g.get("is_new")]

    return {
        "period_days": days,
        "generated_at": now.strftime("%Y-%m-%d %H:%M UTC"),
        "since": since,
        "deliberations": delibs,
        "tasks_done": done,
        "tasks_failed": failed,
        "goals": goals,
        "new_goals": new_goals,
        "commits": commits,
        "message_counts": msg_counts,
        "counts": {
            "decisions": len(delibs),
            "done": len(done),
            "failed": len(failed),
            "goals_touched": len(goals),
            "goals_new": len(new_goals),
            "commits": len(commits),
        },
    }


# ── Plain-text summary (the Matrix message body) ────────────────────────────

def render_summary(digest: dict) -> str:
    """A tight text lead for Matrix — the highlights, not the 15-minute read.
    The full report is the HTML attachment."""
    c = digest["counts"]
    lines = [
        f"📋 Progress report — last {int(digest['period_days'])} days "
        f"(to {digest['generated_at']})",
        "",
        f"At a glance: {c['decisions']} decision(s) concluded · "
        f"{c['done']} task(s) done · {c['failed']} failed/stuck · "
        f"{c['goals_new']} new goal(s) · {c['commits']} code change(s).",
    ]
    if digest["deliberations"]:
        lines.append("")
        lines.append("Decisions:")
        for d in digest["deliberations"][:5]:
            lines.append(f"  • {d.get('title', '(untitled)')}")
    if digest["new_goals"]:
        lines.append("")
        lines.append("New direction:")
        for g in digest["new_goals"][:5]:
            lines.append(f"  • {(g.get('description') or '')[:100]}")
    lines.append("")
    lines.append("Full report attached.")
    return "\n".join(lines)


# ── HTML report (the deliverable) ───────────────────────────────────────────

_CSS = """
:root { color-scheme: light dark; }
body { font: 16px/1.6 -apple-system, Segoe UI, Roboto, Helvetica, Arial, sans-serif;
       max-width: 820px; margin: 2rem auto; padding: 0 1.2rem; color: #1a1a1a; }
h1 { font-size: 1.7rem; margin: 0 0 .2rem; }
h2 { font-size: 1.2rem; margin: 2rem 0 .6rem; border-bottom: 2px solid #e3e3e3;
     padding-bottom: .3rem; }
.sub { color: #666; margin: 0 0 1.5rem; }
.tiles { display: flex; flex-wrap: wrap; gap: .6rem; margin: 1.2rem 0; }
.tile { flex: 1 1 120px; background: #f5f6f8; border-radius: 10px; padding: .8rem 1rem; }
.tile .n { font-size: 1.8rem; font-weight: 700; display: block; }
.tile .l { color: #666; font-size: .82rem; text-transform: uppercase; letter-spacing: .04em; }
.item { margin: .5rem 0 .9rem; padding-left: .2rem; }
.item .t { font-weight: 600; }
.badge { display: inline-block; font-size: .72rem; padding: .1rem .5rem; border-radius: 999px;
         vertical-align: middle; margin-left: .4rem; }
.b-pass { background: #dff5e1; color: #1c6b2e; }
.b-fail { background: #fbe0e0; color: #a11; }
.b-none { background: #eee; color: #666; }
.muted { color: #777; font-size: .9rem; }
.empty { color: #999; font-style: italic; }
pre { white-space: pre-wrap; background: #f5f6f8; padding: .6rem .8rem; border-radius: 8px;
      font-size: .85rem; overflow-x: auto; }
footer { margin-top: 2.5rem; color: #999; font-size: .8rem; border-top: 1px solid #eee;
         padding-top: .8rem; }
@media (prefers-color-scheme: dark) {
  body { color: #e6e6e6; } h2 { border-color: #333; }
  .tile, pre { background: #1e1e22; } .sub, .l, .muted { color: #9a9a9a; }
  .b-pass { background: #16351e; color: #7bd48a; } .b-fail { background: #3a1414; color: #f2a0a0; }
  .b-none { background: #2a2a2e; color: #aaa; }
}
"""

_VERDICT_BADGE = {
    "passed-review": ('b-pass', 'passed review'),
    "failed-review": ('b-fail', 'failed review'),
    "review-incomplete": ('b-fail', 'review incomplete'),
    "reviewed": ('b-none', 'reviewed'),
    "unreviewed": ('b-none', 'unreviewed'),
}


def _esc(s) -> str:
    return _html.escape(str(s or ""))


def _tile(n, label) -> str:
    return f'<div class="tile"><span class="n">{n}</span><span class="l">{_esc(label)}</span></div>'


def _origin_comment(digest: dict) -> str:
    return (f"<!-- {ORIGIN_TOKEN} report_digest goal=relationship-contract "
            f"{digest['generated_at']} -->")


def render_html(digest: dict, narrative: str = "") -> str:
    """Self-contained HTML report (no external assets). Stamped with an
    origin header (#24.4b dogfood: the report is a system-authored artifact
    living outside git, so it carries its own provenance)."""
    c = digest["counts"]
    parts = [_origin_comment(digest),
             "<!doctype html><html><head><meta charset='utf-8'>",
             "<meta name='viewport' content='width=device-width, initial-scale=1'>",
             f"<title>Progress report — {_esc(digest['generated_at'])}</title>",
             f"<style>{_CSS}</style></head><body>"]
    parts.append(f"<h1>Progress report</h1>")
    parts.append(f"<p class='sub'>Last {int(digest['period_days'])} days · "
                 f"generated {_esc(digest['generated_at'])} · "
                 f"{digest['message_counts'].get('jason', 0)} message(s) from you</p>")

    if narrative:
        parts.append("<h2>Summary</h2>")
        for para in narrative.split("\n\n"):
            if para.strip():
                parts.append(f"<p>{_esc(para.strip())}</p>")

    parts.append("<div class='tiles'>")
    parts.append(_tile(c["decisions"], "decisions"))
    parts.append(_tile(c["done"], "tasks done"))
    parts.append(_tile(c["failed"], "failed / stuck"))
    parts.append(_tile(c["goals_new"], "new goals"))
    parts.append(_tile(c["commits"], "code changes"))
    parts.append("</div>")

    # Decisions
    parts.append("<h2>Decisions concluded</h2>")
    if digest["deliberations"]:
        for d in digest["deliberations"]:
            report = (d.get("report") or "").strip()
            snippet = report[:600] + (" …" if len(report) > 600 else "")
            parts.append("<div class='item'>")
            parts.append(f"<div class='t'>{_esc(d.get('title', '(untitled)'))}</div>")
            if d.get("question"):
                parts.append(f"<div class='muted'>{_esc(d['question'])}</div>")
            if snippet:
                parts.append(f"<pre>{_esc(snippet)}</pre>")
            parts.append("</div>")
    else:
        parts.append("<p class='empty'>No deliberations concluded this period.</p>")

    # Work completed
    parts.append("<h2>Work completed</h2>")
    if digest["tasks_done"]:
        for t in digest["tasks_done"]:
            state = _verdict_state(t.get("reviewer_verdict"))
            cls, label = _VERDICT_BADGE.get(state, ('b-none', state))
            summary = (t.get("result_summary") or "").strip()
            parts.append("<div class='item'>")
            parts.append(f"<span class='t'>{_esc(t.get('goal', '(task)'))}</span>"
                         f"<span class='badge {cls}'>{_esc(label)}</span>")
            if summary:
                parts.append(f"<div class='muted'>{_esc(summary[:280])}</div>")
            parts.append("</div>")
    else:
        parts.append("<p class='empty'>No tasks completed this period.</p>")

    if digest["tasks_failed"]:
        parts.append("<h2>Did not land</h2>")
        for t in digest["tasks_failed"]:
            parts.append("<div class='item'>"
                         f"<span class='t'>{_esc(t.get('goal', '(task)'))}</span>"
                         f"<span class='badge b-fail'>{_esc(t.get('status'))}</span>"
                         "</div>")

    # Direction
    parts.append("<h2>Direction</h2>")
    if digest["goals"]:
        for g in digest["goals"]:
            tag = "new" if g.get("is_new") else "advanced"
            parts.append("<div class='item'>"
                         f"<span class='t'>{_esc((g.get('description') or '')[:160])}</span>"
                         f"<span class='badge b-none'>{tag} · {_esc(g.get('kind') or 'goal')}"
                         f" · {_esc(g.get('status'))}</span></div>")
    else:
        parts.append("<p class='empty'>No goals created or advanced this period.</p>")

    # Implementation progress (git ingest)
    parts.append("<h2>Implementation progress</h2>")
    if digest["commits"]:
        for m in digest["commits"][:25]:
            first = (m.get("content") or "").splitlines()[0] if m.get("content") else ""
            parts.append(f"<div class='item muted'>{_esc(first)}</div>")
    else:
        parts.append("<p class='empty'>No code changes recorded this period.</p>")

    parts.append("<footer>Generated by Leviathan · report_digest · "
                 f"{_esc(digest['generated_at'])}</footer>")
    parts.append("</body></html>")
    return "\n".join(parts)


# ── LLM composition seam (deterministic fallback today) ─────────────────────

def compose_narrative(digest: dict, composer=None) -> str:
    """Optional narrative framing ON TOP of the deterministic sections.

    ``composer`` is an injected callable(prompt)->str (a Locutus/brainstormer
    model call). When absent, returns a deterministic one-paragraph lead so
    the report is complete offline. The composer NEVER replaces the
    ground-truth sections — it only adds prose, so it cannot fabricate work
    that the digest doesn't show."""
    c = digest["counts"]
    deterministic = (
        f"Over the last {int(digest['period_days'])} days: {c['decisions']} "
        f"decision(s) reached, {c['done']} task(s) completed"
        + (f" ({c['failed']} did not land)" if c['failed'] else "")
        + f", and {c['commits']} code change(s) landed across "
        f"{c['goals_touched']} goal(s) in play."
    )
    if composer is None:
        return deterministic
    try:
        prompt = _narrative_prompt(digest)
        out = (composer(prompt) or "").strip()
        return _cap_narrative(out) if out else deterministic
    except Exception as e:
        print(f"⚠️  [report] narrative composer failed, using deterministic: "
              f"{type(e).__name__}: {e}")
        return deterministic


def _cap_narrative(text: str) -> str:
    """Chokepoint cap on ANY injected composer's output: the narrative is a
    lead, not the report — a runaway essay must not dwarf the ground-truth
    sections it frames. Cuts at the last paragraph boundary under the cap
    when a usable one exists, else hard-truncates with an ellipsis."""
    cap = int(os.environ.get("LEVIATHAN_REPORT_NARRATIVE_CAP", "2400"))
    if len(text) <= cap:
        return text
    cut = text[:cap]
    boundary = cut.rfind("\n\n")
    if boundary > cap // 3:
        return cut[:boundary].strip()
    return cut.rstrip() + " …"


def _narrative_prompt(digest: dict) -> str:
    """The composer prompt: frame the digest for Jason at supervisor
    altitude. Grounding rule baked in — summarize only what the digest
    shows, name nothing it doesn't."""
    import json
    slim = {
        "counts": digest["counts"],
        "decisions": [d.get("title") for d in digest["deliberations"]],
        "done": [t.get("goal") for t in digest["tasks_done"]],
        "new_goals": [g.get("description") for g in digest["new_goals"]],
    }
    return (
        "You are Locutus, writing the opening summary of a 3-day progress "
        "report to Jason (a supervisor read, ~2 short paragraphs). Lead with "
        "what matters: decisions made, progress, and anything he should weigh "
        "in on. Ground every claim in the digest below — do NOT invent work "
        "it does not contain. Digest:\n" + json.dumps(slim, indent=2)
    )


# ── Cadence + delivery (env-gated OFF until the format bar is set) ───────────

def report_is_due(db, now=None) -> bool:
    interval_h = float(os.environ.get("LEVIATHAN_REPORT_INTERVAL_H", "72"))
    now = now or _now()
    last = None
    try:
        last = db._get_system_state("last_report_at")
    except Exception:
        last = None
    if not last:
        return True
    try:
        last_dt = datetime.strptime(last, "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=timezone.utc)
    except Exception:
        return True
    return (now - last_dt) >= timedelta(hours=interval_h)


def _write_report_file(html: str, out_dir: str, now) -> str:
    os.makedirs(out_dir, exist_ok=True)
    name = f"report_{now.strftime('%Y%m%dT%H%M%SZ')}.html"
    path = os.path.join(out_dir, name)
    with open(path, "w") as f:
        f.write(html)
    return path


def maybe_send_report(db, matrix, composer=None, now=None) -> dict:
    """Auto-cadence hook for the idle loop. No-op unless LEVIATHAN_REPORT_AUTO
    is on, the interval has elapsed, and the door is open (reports respect
    quiet hours but not the salience gate — a scheduled supervisor report is
    a first-class deliverable, not discretionary chatter). Best-effort;
    never raises into the loop."""
    if os.environ.get("LEVIATHAN_REPORT_AUTO", "off").strip().lower() != "on":
        return {"sent": False, "reason": "disabled"}
    now = now or _now()
    if not report_is_due(db, now):
        return {"sent": False, "reason": "not_due"}
    # Respect quiet hours via Locutus's door, without the salience gate.
    try:
        import locutus
        if not locutus.door_open(db, now):
            return {"sent": False, "reason": "door_shut"}
    except Exception:
        pass

    days = float(os.environ.get("LEVIATHAN_REPORT_DAYS", "3"))
    digest = gather_digest(db, days=days, now=now)
    narrative = compose_narrative(digest, composer=composer)
    html = render_html(digest, narrative=narrative)
    summary = render_summary(digest)

    out_dir = os.environ.get("LEVIATHAN_REPORT_DIR", "data/reports")
    path = None
    try:
        path = _write_report_file(html, out_dir, now)
    except Exception as e:
        print(f"⚠️  [report] could not write HTML: {e}")

    sent = False
    try:
        sent = bool(matrix.send_message(summary))
    except Exception as e:
        print(f"⚠️  [report] summary send failed: {e}")
    if path:
        try:
            matrix.send_file(path, filename=os.path.basename(path))
        except Exception as e:
            print(f"⚠️  [report] file send failed (summary still sent): {e}")

    try:
        db.save_message("system", summary)
    except Exception:
        pass
    try:
        db._set_system_state("last_report_at", now.strftime("%Y-%m-%d %H:%M:%S"))
    except Exception as e:
        print(f"⚠️  [report] watermark advance failed: {e}")

    print(f"📋 [report] sent {days:.0f}-day report "
          f"({digest['counts']}) — file={path}")
    return {"sent": sent, "path": path, "counts": digest["counts"]}


# ── CLI: hand-produce report #1 to set the format bar ───────────────────────

def main() -> int:
    import argparse
    from db import MiniDatabase
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--days", type=float, default=3)
    ap.add_argument("--db", default=os.environ.get("MINI_DB_PATH",
                    "data/cognitive_run.db"))
    ap.add_argument("--out", default="report.html",
                    help="HTML output path (default report.html)")
    ap.add_argument("--markdown", action="store_true",
                    help="also print the text summary to stdout")
    ap.add_argument("--compose", action="store_true",
                    help="compose the narrative lead with the Locutus model "
                         "call (needs MINI_VT_API_KEY; any failure falls "
                         "back to the deterministic lead)")
    args = ap.parse_args()

    composer = None
    if args.compose:
        import locutus
        composer = locutus.make_report_composer()

    db = MiniDatabase(args.db)
    digest = gather_digest(db, days=args.days)
    html = render_html(digest,
                       narrative=compose_narrative(digest, composer=composer))
    with open(args.out, "w") as f:
        f.write(html)
    print(f"wrote {args.out} — {digest['counts']}")
    if args.markdown:
        print("\n" + render_summary(digest))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
