#!/usr/bin/env python3
"""Turn a Claude Code session .jsonl into a readable transcript.

The raw log is ~7MB of mostly tool traffic. This keeps the conversation —
Jason's messages and Claude's prose — and reduces tool calls to one-line
summaries so the shape of the work stays visible without the noise.

Usage:
  python3 export_transcript.py <session.jsonl> [-o out.txt] [--full]

  --full  also include tool inputs/outputs (much longer)
"""
import argparse, json, sys
from datetime import datetime


def _text_of(content):
    """Content is either a string or a list of typed blocks."""
    if isinstance(content, str):
        return content, []
    prose, tools = [], []
    for b in content or []:
        if not isinstance(b, dict):
            continue
        t = b.get("type")
        if t == "text":
            prose.append(b.get("text", ""))
        elif t == "tool_use":
            inp = b.get("input") or {}
            hint = (inp.get("command") or inp.get("file_path")
                    or inp.get("pattern") or inp.get("description")
                    or inp.get("prompt") or "")
            hint = " ".join(str(hint).split())
            tools.append((b.get("name", "?"), hint))
        elif t == "tool_result":
            tools.append(("→ result", ""))
    return "\n".join(prose).strip(), tools


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("path")
    ap.add_argument("-o", "--out", default=None)
    ap.add_argument("--full", action="store_true",
                    help="include full tool inputs and results")
    ap.add_argument("--tool-chars", type=int, default=160,
                    help="how much of each tool hint to keep (default 160)")
    a = ap.parse_args()

    out = open(a.out, "w") if a.out else sys.stdout
    n_msgs = n_tools = 0

    def w(s=""):
        print(s, file=out)

    w("=" * 78)
    w(f"TRANSCRIPT  {a.path}")
    w(f"exported    {datetime.now().isoformat(timespec='seconds')}")
    w("=" * 78)

    with open(a.path) as fh:
        for line in fh:
            try:
                d = json.loads(line)
            except Exception:
                continue
            if d.get("type") not in ("user", "assistant"):
                continue
            msg = d.get("message") or {}
            role = msg.get("role") or d.get("type")
            prose, tools = _text_of(msg.get("content"))

            # Skip the pure tool-result echoes that carry no prose
            if not prose and not tools:
                continue

            ts = (d.get("timestamp") or "")[:19].replace("T", " ")
            if prose:
                n_msgs += 1
                w()
                w("-" * 78)
                w(f"[{role.upper()}]  {ts}")
                w("-" * 78)
                w(prose)
            for name, hint in tools:
                n_tools += 1
                if name == "→ result" and not a.full:
                    continue
                cut = hint if a.full else hint[:a.tool_chars]
                ell = "" if (a.full or len(hint) <= a.tool_chars) else "…"
                w(f"    · {name}: {cut}{ell}" if cut else f"    · {name}")

    w()
    w("=" * 78)
    w(f"{n_msgs} messages, {n_tools} tool events")
    w("=" * 78)
    if a.out:
        out.close()
        print(f"wrote {a.out}")


if __name__ == "__main__":
    main()
