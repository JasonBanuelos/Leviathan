#!/usr/bin/env python3
"""Live/dead census — which Python modules can actually be reached?

Motivation (docs/audit/STATE_TRANSITION_AUDIT.md #44): task_manager.py
describes itself as "the canonical path for all task status updates" and is
imported by nothing. Nothing in the tree said so, and finding it took a grep
that only happened because an audit went looking. This makes the question
mechanical and repeatable.

Method: build the local import graph, seed it with the real entry points
(the ops scripts and CI actually name these), and mark everything reachable.
A module that is neither reachable nor an entry point nor a test is dead —
it cannot run in production no matter what its docstring claims.

Deliberately reports rather than deletes. Some dead files are dead on
purpose: staged_*.py are the re-porting reference for the Section A
regressions (STAGE_1_FAILURE_AUDIT), and seed_*/backfill_* are one-shot
operator scripts. The point is that the file says which it is.

Run: python3 live_dead_census.py [--json]
Exit code is always 0 — this is a report, not a gate.
"""
import ast
import json
import os
import re
import subprocess
import sys

REPO = os.path.dirname(os.path.abspath(__file__))

# Entry points: seeded from what actually launches code in production, not
# from guesswork. run_cognitive.py is the pipeline; the shell scripts and the
# CI workflow name the rest.
OPS_FILES = ["watchdog.sh", "run_cognitive.sh", "ctos_setup.sh",
             ".github/workflows/offline-suite.yml", "RELAUNCH_RUNBOOK.md"]


def tracked_py():
    out = subprocess.run(["git", "-C", REPO, "ls-files", "*.py"],
                         capture_output=True, text=True).stdout
    return sorted(f for f in out.split("\n") if f.endswith(".py"))


def local_imports(path):
    """Module names imported by `path` that correspond to files in this repo."""
    try:
        tree = ast.parse(open(os.path.join(REPO, path)).read())
    except Exception:
        return set()
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                names.add(a.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.module and node.level == 0:
                names.add(node.module.split(".")[0])
    return names


def has_main(path):
    try:
        src = open(os.path.join(REPO, path)).read()
    except Exception:
        return False
    return '__main__' in src


def ops_mentions():
    """Module basenames named by the ops scripts, CI, or the runbook."""
    named = set()
    for f in OPS_FILES:
        p = os.path.join(REPO, f)
        if not os.path.exists(p):
            continue
        text = open(p, errors="replace").read()
        for m in re.finditer(r'\b([a-z_][a-z0-9_]*)\.py\b', text):
            named.add(m.group(1))
    return named


def main():
    files = tracked_py()
    mods = {os.path.splitext(os.path.basename(f))[0]: f for f in files
            if "/" not in f}
    tests = {f for f in files
             if os.path.basename(f).startswith("test_") or f.startswith("tests/")}
    probes = {f for f in files if f.startswith("probes/")}
    ops = ops_mentions()

    # Seed: the pipeline entry point plus anything the ops layer names.
    roots = set()
    for name, path in mods.items():
        if name in ops or path == "run_cognitive.py":
            roots.add(path)

    def closure(seeds):
        seen, frontier = set(), list(seeds)
        while frontier:
            cur = frontier.pop()
            if cur in seen:
                continue
            seen.add(cur)
            for name in local_imports(cur):
                tgt = mods.get(name)
                if tgt and tgt not in seen:
                    frontier.append(tgt)
        return seen

    # Two closures, deliberately kept apart. A module reachable only from the
    # suite is not dead — but it is not running in production either, and
    # conflating the two is how a module gets read as load-bearing because
    # something imports it.
    prod = closure(roots)
    reachable = prod | closure(tests)

    rows = []
    for f in files:
        name = os.path.splitext(os.path.basename(f))[0]
        importers = [g for g in files if name in local_imports(g) and g != f]
        if f in tests:
            kind = "TEST"
        elif f in probes:
            kind = "PROBE"
        elif f in roots:
            kind = "ENTRY"
        elif f in prod:
            kind = "LIVE"
        elif f in reachable:
            kind = "TEST-ONLY"
        elif has_main(f) and not importers:
            kind = "SCRIPT"          # standalone, operator-invoked
        else:
            kind = "DEAD"
        rows.append({"file": f, "kind": kind, "importers": importers,
                     "named_by_ops": name in ops, "has_main": has_main(f)})

    if "--json" in sys.argv:
        print(json.dumps(rows, indent=2))
        return 0

    order = ["DEAD", "TEST-ONLY", "SCRIPT", "ENTRY", "LIVE", "PROBE", "TEST"]
    print(f"Live/dead census — {len(files)} tracked .py files\n")
    for kind in order:
        group = [r for r in rows if r["kind"] == kind]
        print(f"{kind}  ({len(group)})")
        for r in group:
            extra = ""
            if kind == "DEAD":
                extra = "  ← imported by nothing, no __main__" if not r["has_main"] \
                        else "  ← imported by nothing"
            elif kind == "TEST-ONLY":
                extra = f"  ← only via {', '.join(r['importers'][:3])}"
            elif kind == "LIVE":
                extra = f"  ← via {', '.join(r['importers'][:3])}"
            print(f"    {r['file']}{extra}")
        print()

    dead = [r["file"] for r in rows if r["kind"] == "DEAD"]
    print(f"{len(dead)} module(s) unreachable from any entry point or test.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
