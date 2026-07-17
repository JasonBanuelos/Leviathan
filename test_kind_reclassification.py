"""Offline tests for OPEN_ITEMS #20 — changeable goal-kind, deliberation-
determined classification (KIND_RECLASSIFICATION_SPEC, signed off
2026-07-16).

db.reclassify_goal_kind is now the ONLY sanctioned writer of goals.kind:
every write — first typing included — records a goal_kind_transitions row
(who, why, on what evidence, from what to what), sweeps now-wrong-lane
drift flags synchronously, and prints + chronicles one [KIND_RECLASS]
line. The system's sole route is a deliberation's conclusion (the
kind_reclassification payload on conclude_deliberation), gated by the
LEVIATHAN_KIND_RECLASS panic knob; Jason's CLI and the backfill rules
reroute through the same writer.

Run: python3 test_kind_reclassification.py
"""
import json
import os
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


def make_delib_tools(db):
    from run_cognitive import _make_deliberation_tools
    return _make_deliberation_tools(db=db, brainstormer=FakeBrainstormer())


def kind_of(db, gid):
    return db.get_goal(gid).get("kind")


# ---------------------------------------------------------------------------
def test_first_typing_transition_row():
    print("First typing (NULL→kind) writes a full transition row:")
    db, path = make_db()
    try:
        db.create_goal("goal_a", "a standing aim")
        r = db.reclassify_goal_kind("goal_a", "direction",
                                    reason="standing, never closable",
                                    evidence="task history shows no observable",
                                    source="jason_cli")
        check("ok verdict", r["ok"] and r["error"] is None)
        check("kind written", kind_of(db, "goal_a") == "direction")
        check("from_kind reported as NULL", r["from_kind"] is None)
        rows = db.get_goal_kind_transitions("goal_a")
        check("exactly one transition row", len(rows) == 1)
        t = rows[0]
        check("row: goal_id", t["goal_id"] == "goal_a")
        check("row: from_kind NULL (first typing)", t["from_kind"] is None)
        check("row: to_kind", t["to_kind"] == "direction")
        check("row: reason stored", t["reason"] == "standing, never closable")
        check("row: evidence stored",
              t["evidence"] == "task history shows no observable")
        check("row: source", t["source"] == "jason_cli")
        check("row: created_at stamped", bool(t["created_at"]))
        check("transition_id returned", r["transition_id"] == t["id"])
    finally:
        os.unlink(path)


def test_noop_and_contract_refusals():
    print("No-op refused; contract violations raise:")
    db, path = make_db()
    try:
        db.create_goal("goal_a", "g")
        db.reclassify_goal_kind("goal_a", "direction", reason="r1",
                                source="jason_cli")
        r = db.reclassify_goal_kind("goal_a", "direction", reason="again",
                                    source="jason_cli")
        check("no-op refused", not r["ok"] and "no-op" in r["error"])
        check("no second transition row",
              len(db.get_goal_kind_transitions("goal_a")) == 1)

        r = db.reclassify_goal_kind("goal_missing", "direction", reason="r",
                                    source="jason_cli")
        check("unknown goal refused", not r["ok"] and "no goal" in r["error"])

        for bad_call in (
            lambda: db.reclassify_goal_kind("goal_a", "waypoint",
                                            reason="r", source="jason_cli"),
            lambda: db.reclassify_goal_kind("goal_a", "destination",
                                            reason="  ", source="jason_cli"),
            lambda: db.reclassify_goal_kind("goal_a", "destination",
                                            reason="r", source="model_hunch"),
            lambda: db.reclassify_goal_kind("goal_a", "destination",
                                            reason="r", source="deliberation:"),
        ):
            try:
                bad_call()
                check("contract violation raises ValueError", False)
            except ValueError:
                check("contract violation raises ValueError", True)
    finally:
        os.unlink(path)


def test_direction_to_destination_requires_done_condition():
    print("direction→destination requires a parseable done_condition:")
    db, path = make_db()
    try:
        db.create_goal("goal_d", "was a direction")
        db.reclassify_goal_kind("goal_d", "direction", reason="r",
                                source="jason_cli")

        r = db.reclassify_goal_kind("goal_d", "destination",
                                    reason="closable after all",
                                    source="jason_cli")
        check("refused without done_condition",
              not r["ok"] and "done_condition" in r["error"])
        for bad in ("not json", "[1,2]", '{"bogus": 1}'):
            r = db.reclassify_goal_kind("goal_d", "destination", reason="r",
                                        source="jason_cli",
                                        done_condition=bad)
            check(f"refused unparseable {bad!r}", not r["ok"])
        check("kind untouched by refusals", kind_of(db, "goal_d") == "direction")

        r = db.reclassify_goal_kind("goal_d", "destination",
                                    reason="closable after all",
                                    source="jason_cli",
                                    done_condition='{"min_done_tasks": 2}')
        check("succeeds with valid done_condition", r["ok"])
        g = db.get_goal("goal_d")
        check("done_condition stored on the goal",
              json.loads(g["done_condition"]) == {"min_done_tasks": 2})
        check("transition row from_kind='direction'",
              db.get_goal_kind_transitions("goal_d")[-1]["from_kind"]
              == "direction")

        # NULL→destination is first typing, not a reclassification dodge —
        # no done_condition demanded (parity with the pre-#20 backfill).
        db.create_goal("goal_n", "untyped, treated as destination all along")
        r = db.reclassify_goal_kind("goal_n", "destination", reason="r",
                                    source="jason_cli")
        check("NULL→destination allowed without done_condition", r["ok"])

        # done_condition on a →direction write is nonsense; loud, not
        # silently dropped.
        db.create_goal("goal_m", "m")
        r = db.reclassify_goal_kind("goal_m", "direction", reason="r",
                                    source="jason_cli",
                                    done_condition='{"files": ["x"]}')
        check("done_condition on →direction refused loudly", not r["ok"])
    finally:
        os.unlink(path)


def test_done_goal_never_becomes_direction():
    print("destination→direction refuses on done goals; done_condition kept:")
    db, path = make_db()
    try:
        db.create_goal("goal_done", "shipped thing",
                       done_condition={"min_done_tasks": 1})
        db.reclassify_goal_kind("goal_done", "destination", reason="r",
                                source="jason_cli")
        with db._get_connection() as conn:
            conn.execute("UPDATE goals SET status='done' WHERE id=?",
                         ("goal_done",))
            conn.commit()
        r = db.reclassify_goal_kind("goal_done", "direction",
                                    reason="standing now?",
                                    source="jason_cli")
        check("refused on done goal", not r["ok"] and "done" in r["error"])
        check("kind untouched", kind_of(db, "goal_done") == "destination")

        # Untyped-done → direction refused too (NULL is treated as
        # destination everywhere; the close's history is the same).
        db.create_goal("goal_done2", "untyped done goal")
        with db._get_connection() as conn:
            conn.execute("UPDATE goals SET status='done' WHERE id=?",
                         ("goal_done2",))
            conn.commit()
        r = db.reclassify_goal_kind("goal_done2", "direction", reason="r",
                                    source="jason_cli")
        check("NULL(done)→direction refused", not r["ok"])

        # A LIVE destination→direction goes through and keeps its
        # done_condition — inert, for the record (spec §4 point 3).
        db.create_goal("goal_live", "live destination",
                       done_condition={"files": ["out.md"]})
        db.reclassify_goal_kind("goal_live", "destination", reason="r",
                                source="jason_cli")
        r = db.reclassify_goal_kind("goal_live", "direction",
                                    reason="never actually closable",
                                    source="jason_cli")
        check("live destination→direction ok", r["ok"])
        g = db.get_goal("goal_live")
        check("done_condition kept, inert",
              json.loads(g["done_condition"]) == {"files": ["out.md"]})
    finally:
        os.unlink(path)


def test_synchronous_flag_sweep():
    print("Wrong-lane drift flags are swept in the SAME call:")
    db, path = make_db()
    try:
        db.create_goal("goal_s", "flagged destination")
        db.reclassify_goal_kind("goal_s", "destination", reason="r",
                                source="jason_cli")
        db.upsert_drift_flag("goal_s", "stalled_subtree", "no movement")
        db.upsert_drift_flag("goal_s", "aspirational_orphan", "no children")
        r = db.reclassify_goal_kind("goal_s", "direction",
                                    reason="standing after all",
                                    source="jason_cli")
        check("swept_flags reported",
              sorted(r["swept_flags"])
              == ["aspirational_orphan", "stalled_subtree"])
        check("flags gone the same call (no consolidator pass needed)",
              db.get_drift_flags("goal_s") == [])

        db.create_goal("goal_u", "flagged direction")
        db.reclassify_goal_kind("goal_u", "direction", reason="r",
                                source="jason_cli")
        db.upsert_drift_flag("goal_u", "direction_unserved", "nothing under it")
        r = db.reclassify_goal_kind("goal_u", "destination",
                                    reason="closable after all",
                                    source="jason_cli",
                                    done_condition='{"min_done_tasks": 1}')
        check("direction_unserved swept on →destination",
              r["swept_flags"] == ["direction_unserved"]
              and db.get_drift_flags("goal_u") == [])

        # RIGHT-lane flags survive: a fresh direction's unserved flag is
        # not the sweep's business.
        db.create_goal("goal_k", "keeps its right-lane flag")
        db.upsert_drift_flag("goal_k", "direction_unserved", "standing")
        r = db.reclassify_goal_kind("goal_k", "direction", reason="r",
                                    source="jason_cli")
        check("right-lane flag NOT swept",
              [f["flag_type"] for f in db.get_drift_flags("goal_k")]
              == ["direction_unserved"])
    finally:
        os.unlink(path)


def test_print_and_chronicle():
    print("Every transition prints and chronicles one [KIND_RECLASS] line:")
    db, path = make_db()
    try:
        db.create_goal("goal_c", "chronicled goal")
        db.reclassify_goal_kind("goal_c", "direction",
                                reason="standing aim", source="jason_cli")
        with db._get_connection() as conn:
            rows = conn.execute(
                "SELECT sender, content FROM messages "
                "WHERE content LIKE '%[KIND_RECLASS]%'").fetchall()
        check("one system chronicle row", len(rows) == 1
              and rows[0]["sender"] == "system")
        c = rows[0]["content"]
        check("chronicle names the transition",
              "goal_c" in c and "NULL → direction" in c
              and "jason_cli" in c and "standing aim" in c)
    finally:
        os.unlink(path)


def test_dry_run_writes_nothing():
    print("dry_run runs every check, writes nothing:")
    db, path = make_db()
    try:
        db.create_goal("goal_dr", "dry-run target")
        db.reclassify_goal_kind("goal_dr", "destination", reason="r",
                                source="jason_cli")
        db.upsert_drift_flag("goal_dr", "stalled_subtree", "x")
        r = db.reclassify_goal_kind("goal_dr", "direction", reason="would",
                                    source="jason_cli", dry_run=True)
        check("verdict ok with dry_run marker", r["ok"] and r["dry_run"])
        check("would-sweep reported", r["swept_flags"] == ["stalled_subtree"])
        check("kind unchanged", kind_of(db, "goal_dr") == "destination")
        check("flag still standing",
              len(db.get_drift_flags("goal_dr")) == 1)
        check("no transition row",
              len(db.get_goal_kind_transitions("goal_dr")) == 1)
        with db._get_connection() as conn:
            n = conn.execute(
                "SELECT COUNT(*) AS c FROM messages "
                "WHERE content LIKE '%goal_dr%'").fetchone()["c"]
        check("no chronicle from the dry run", n == 1)

        # Refusals verdict identically under dry_run.
        r = db.reclassify_goal_kind("goal_dr", "destination", reason="noop",
                                    source="jason_cli", dry_run=True)
        check("dry-run no-op refused too", not r["ok"])
    finally:
        os.unlink(path)


def test_knob_off_refuses_model_path_only():
    print("LEVIATHAN_KIND_RECLASS=off disables the deliberation path ONLY:")
    db, path = make_db()
    old = os.environ.get("LEVIATHAN_KIND_RECLASS")
    try:
        db.create_goal("goal_k1", "g1")
        db.create_goal("goal_k2", "g2")
        db.create_goal("goal_k3", "g3")
        os.environ["LEVIATHAN_KIND_RECLASS"] = "off"
        r = db.reclassify_goal_kind("goal_k1", "direction", reason="r",
                                    source="deliberation:delib_x")
        check("deliberation source refused",
              not r["ok"] and "LEVIATHAN_KIND_RECLASS" in r["error"])
        check("kind untouched", kind_of(db, "goal_k1") is None)
        r = db.reclassify_goal_kind("goal_k2", "direction", reason="r",
                                    source="jason_cli")
        check("jason_cli still works", r["ok"])
        r = db.reclassify_goal_kind("goal_k3", "direction", reason="r",
                                    source="backfill_rule")
        check("backfill_rule still works", r["ok"])
        os.environ["LEVIATHAN_KIND_RECLASS"] = "on"
        r = db.reclassify_goal_kind("goal_k1", "direction", reason="r",
                                    source="deliberation:delib_x")
        check("deliberation source works with knob on (read per-call)",
              r["ok"])
        t = db.get_goal_kind_transitions("goal_k1")[-1]
        check("source recorded as deliberation:<id>",
              t["source"] == "deliberation:delib_x")
    finally:
        if old is None:
            os.environ.pop("LEVIATHAN_KIND_RECLASS", None)
        else:
            os.environ["LEVIATHAN_KIND_RECLASS"] = old
        os.unlink(path)


# ---------------------------------------------------------------------------
def test_conclude_payload_applies_and_records_source():
    print("conclude_deliberation payload: applied, sourced, evidenced:")
    db, path = make_db()
    try:
        tools = make_delib_tools(db)
        db.create_goal("goal_p", "the goal under classification")
        did = db.create_deliberation(
            "Classify goal goal_p: destination or direction?",
            "which?", "goal_p")
        report = ("Recommendation: direction. It names no observable and "
                  "the record shows standing work flowing under it.")
        out = json.loads(tools["conclude_deliberation"](
            did, report,
            {"goal_id": "goal_p", "to_kind": "direction",
             "reason": "standing, no closing observable"}))
        check("concluded ok", out["ok"] is True)
        check("result reports the applied reclassification",
              out["kind_reclassification"]["applied"] is True
              and out["kind_reclassification"]["to_kind"] == "direction")
        check("kind written", kind_of(db, "goal_p") == "direction")
        check("deliberation concluded",
              db.get_deliberation(did)["status"] == "concluded")
        t = db.get_goal_kind_transitions("goal_p")[0]
        check("source='deliberation:<id>'", t["source"] == f"deliberation:{did}")
        check("the report IS the evidence", t["evidence"] == report)
    finally:
        os.unlink(path)


def test_conclude_refused_payload_blocks_conclude():
    print("A refused payload refuses the WHOLE conclude (no phantom drop):")
    db, path = make_db()
    try:
        tools = make_delib_tools(db)
        db.create_goal("goal_q", "target")
        did = db.create_deliberation("Classify goal_q", "which?", "goal_q")

        out = json.loads(tools["conclude_deliberation"](
            did, "Report.", {"goal_id": "goal_nope",
                             "to_kind": "direction", "reason": "r"}))
        check("conclude refused on bad goal_id", out["ok"] is False)
        check("deliberation still active (correctable)",
              db.get_deliberation(did)["status"] == "active")
        check("hint names the fix", "payload" in out.get("hint", ""))

        # direction→destination without done_condition: also blocked.
        db.reclassify_goal_kind("goal_q", "direction", reason="r",
                                source="jason_cli")
        out = json.loads(tools["conclude_deliberation"](
            did, "Report.", {"goal_id": "goal_q",
                             "to_kind": "destination", "reason": "r"}))
        check("blocked without done_condition", out["ok"] is False
              and db.get_deliberation(did)["status"] == "active")

        # ... and applies WITH one (payload carries it).
        out = json.loads(tools["conclude_deliberation"](
            did, "Report: closable.",
            {"goal_id": "goal_q", "to_kind": "destination", "reason": "r",
             "done_condition": '{"min_done_tasks": 1}'}))
        check("payload with done_condition concludes", out["ok"] is True)
        check("kind flipped", kind_of(db, "goal_q") == "destination")

        # Concluding again (payload or not) still refuses — terminal.
        out = json.loads(tools["conclude_deliberation"](
            did, "again", {"goal_id": "goal_q", "to_kind": "direction",
                           "reason": "r"}))
        check("payload on a concluded deliberation refused, kind untouched",
              out["ok"] is False and kind_of(db, "goal_q") == "destination")
        check("no stray transition row",
              len(db.get_goal_kind_transitions("goal_q")) == 2)
    finally:
        os.unlink(path)


def test_conclude_knob_off_concludes_loudly_without_applying():
    print("Knob off: the conclude proceeds, the payload is loudly NOT applied:")
    db, path = make_db()
    old = os.environ.get("LEVIATHAN_KIND_RECLASS")
    try:
        tools = make_delib_tools(db)
        db.create_goal("goal_r", "target")
        did = db.create_deliberation("Classify goal_r", "which?", "goal_r")
        os.environ["LEVIATHAN_KIND_RECLASS"] = "off"
        out = json.loads(tools["conclude_deliberation"](
            did, "Report.", {"goal_id": "goal_r", "to_kind": "direction",
                             "reason": "r"}))
        check("concluded despite knob", out["ok"] is True
              and db.get_deliberation(did)["status"] == "concluded")
        check("payload marked not applied",
              out["kind_reclassification"]["applied"] is False
              and "LEVIATHAN_KIND_RECLASS"
              in out["kind_reclassification"]["error"])
        check("kind untouched", kind_of(db, "goal_r") is None)
    finally:
        if old is None:
            os.environ.pop("LEVIATHAN_KIND_RECLASS", None)
        else:
            os.environ["LEVIATHAN_KIND_RECLASS"] = old
        os.unlink(path)


def test_conclude_without_payload_unchanged():
    print("conclude_deliberation without a payload behaves exactly as before:")
    db, path = make_db()
    try:
        tools = make_delib_tools(db)
        did = db.create_deliberation("Plain question", "answer?")
        out = json.loads(tools["conclude_deliberation"](did, "Answer."))
        check("concluded", out["ok"] is True)
        check("no kind_reclassification key in the result",
              "kind_reclassification" not in out)
    finally:
        os.unlink(path)


def test_agents_dispatch_passthrough():
    print("agents.py dispatch: payload passed through; absent = 2-arg call:")
    from agents import AgentRunner, BrainstormerAction, KindReclassification

    calls = []

    def fake_conclude(did, report, kr=None):
        calls.append((did, report, kr))
        return '{"ok": true}'

    parsed = BrainstormerAction(
        thought_process="t", action="conclude_deliberation",
        deliberation_id="delib_1", deliberation_report="Report.",
        kind_reclassification=KindReclassification(
            goal_id="goal_z", to_kind="direction", reason="r"),
    )
    AgentRunner._dispatch_brainstormer_action(
        None, parsed, {"conclude_deliberation": fake_conclude})
    check("payload delivered to the tool",
          calls[-1][2] is not None and calls[-1][2].goal_id == "goal_z")

    two_arg_calls = []

    def fake_conclude_2arg(did, report):
        two_arg_calls.append((did, report))
        return '{"ok": true}'

    parsed = BrainstormerAction(
        thought_process="t", action="conclude_deliberation",
        deliberation_id="delib_1", deliberation_report="Report.",
    )
    AgentRunner._dispatch_brainstormer_action(
        None, parsed, {"conclude_deliberation": fake_conclude_2arg})
    check("no payload → legacy 2-arg call still works",
          two_arg_calls == [("delib_1", "Report.")])


# ---------------------------------------------------------------------------
def test_backfill_reroute_and_idempotency():
    print("backfill reroute: transition rows, sources, report→apply→re-apply:")
    import backfill_goal_kind as bf
    db, path = make_db()
    try:
        db.create_goal("goal_argmax_jason_r", "argmax r", priority=100)
        db.create_goal("goal_declared", "declared",
                       done_condition={"files": ["x"]})
        db.create_goal("goal_ambig", "ambiguous")

        buckets = bf.classify_goals(db)
        check("report buckets: confirmed + declared + ambiguous",
              len(buckets["confirmed"]) == 1
              and len(buckets["declared"]) == 1
              and len(buckets["ambiguous"]) == 1)

        written = bf.apply_classifications(db, buckets)
        check("apply writes the rule-classified rows", written == 2)
        check("kinds written",
              kind_of(db, "goal_argmax_jason_r") == "direction"
              and kind_of(db, "goal_declared") == "destination")
        check("ambiguous never written by --apply",
              kind_of(db, "goal_ambig") is None)
        t = db.get_goal_kind_transitions("goal_argmax_jason_r")[0]
        check("first typing recorded with source='backfill_rule'",
              t["source"] == "backfill_rule" and t["from_kind"] is None)
        check("provenance is the reason", "confirmed as a direction" in t["reason"])

        buckets2 = bf.classify_goals(db)
        written2 = bf.apply_classifications(db, buckets2)
        check("re-apply writes nothing (idempotent)", written2 == 0)
        check("still one transition row each",
              len(db.get_goal_kind_transitions("goal_argmax_jason_r")) == 1
              and len(db.get_goal_kind_transitions("goal_declared")) == 1)

        # --set-kind path: first typing via the gated writer, jason_cli.
        rc = bf.set_kind(db, "goal_ambig", "direction", apply=True)
        check("set_kind ok", rc == 0)
        t = db.get_goal_kind_transitions("goal_ambig")[0]
        check("set_kind records source='jason_cli'",
              t["source"] == "jason_cli")
        check("set_kind still refuses a SET kind (points at --reclassify)",
              bf.set_kind(db, "goal_ambig", "destination", apply=True) == 1)
        check("kind untouched by the refusal",
              kind_of(db, "goal_ambig") == "direction")

        # --reclassify path: recorded change of a set kind.
        rc = bf.reclassify_cli(db, "goal_ambig", "destination",
                               reason="closable after all",
                               evidence="deliberation delib_x",
                               done_condition='{"min_done_tasks": 1}',
                               apply=False)
        check("reclassify dry-run ok, writes nothing",
              rc == 0 and kind_of(db, "goal_ambig") == "direction")
        rc = bf.reclassify_cli(db, "goal_ambig", "destination",
                               reason="closable after all",
                               evidence="deliberation delib_x",
                               done_condition='{"min_done_tasks": 1}',
                               apply=True)
        check("reclassify apply ok", rc == 0
              and kind_of(db, "goal_ambig") == "destination")
        t = db.get_goal_kind_transitions("goal_ambig")[-1]
        check("evidence stored", t["evidence"] == "deliberation delib_x")
        check("reclassify without --reason refused",
              bf.reclassify_cli(db, "goal_ambig", "direction", reason=None,
                                evidence=None, done_condition=None,
                                apply=True) == 1)
    finally:
        os.unlink(path)


def test_open_deliberation():
    print("--open-deliberation: seeded question, dedup guard:")
    import backfill_goal_kind as bf
    db, path = make_db()
    try:
        db.create_goal("goal_big", "the heavily-worked goal", priority=95)
        rc = bf.open_deliberation(db, "goal_big", apply=False)
        check("dry-run creates nothing", rc == 0
              and db.get_active_deliberations() == [])
        rc = bf.open_deliberation(db, "goal_big", apply=True)
        active = db.get_active_deliberations()
        check("created", rc == 0 and len(active) == 1)
        d = active[0]
        check("deterministic title",
              d["title"] == "Classify goal goal_big: destination or direction?")
        check("bound to the goal", d["goal_id"] == "goal_big")
        q = d["question"]
        check("question carries the §11 test",
              "closable-once on checkable evidence" in q)
        check("question carries structure hints", "tasks 0/0 done" in q)
        check("question instructs the payload",
              "kind_reclassification" in q and "goal_id=goal_big" in q)
        check("re-run dedups on the open one",
              bf.open_deliberation(db, "goal_big", apply=True) == 0
              and len(db.get_active_deliberations()) == 1)

        # Concluded → refuse with a pointer, don't silently reopen.
        db.conclude_deliberation(d["id"], "It is a direction.")
        rc = bf.open_deliberation(db, "goal_big", apply=True)
        check("concluded classification not silently reopened",
              rc == 1 and db.get_active_deliberations() == [])
        check("unknown goal refused",
              bf.open_deliberation(db, "goal_nope", apply=True) == 1)
    finally:
        os.unlink(path)


def test_creation_gate_parser_shared():
    print("One parser: creation gate and reclassification agree on 'parseable':")
    from db import parse_done_condition
    import run_cognitive as rc
    for raw in ('{"files": ["a"]}', '{"tables": ["t"]}',
                '{"min_done_tasks": 3}'):
        check(f"both accept {raw!r}",
              parse_done_condition(raw) == rc._parse_done_condition(raw))
    for raw in ("junk", '{"bogus": 1}', "[1]"):
        db_err = cg_err = None
        try:
            parse_done_condition(raw)
        except ValueError as e:
            db_err = str(e)
        try:
            rc._parse_done_condition(raw)
        except ValueError as e:
            cg_err = str(e)
        check(f"both reject {raw!r} (gate names its own field)",
              db_err is not None and cg_err is not None
              and "goal_done_condition" in cg_err)
    check("None passes through", parse_done_condition(None) is None)


if __name__ == "__main__":
    test_first_typing_transition_row()
    test_noop_and_contract_refusals()
    test_direction_to_destination_requires_done_condition()
    test_done_goal_never_becomes_direction()
    test_synchronous_flag_sweep()
    test_print_and_chronicle()
    test_dry_run_writes_nothing()
    test_knob_off_refuses_model_path_only()
    test_conclude_payload_applies_and_records_source()
    test_conclude_refused_payload_blocks_conclude()
    test_conclude_knob_off_concludes_loudly_without_applying()
    test_conclude_without_payload_unchanged()
    test_agents_dispatch_passthrough()
    test_backfill_reroute_and_idempotency()
    test_open_deliberation()
    test_creation_gate_parser_shared()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
