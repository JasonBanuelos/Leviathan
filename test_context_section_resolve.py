"""
Tests for tolerant context-section name resolution.

Covers the job-539740 root cause: the brainstormer prompt teaches short
snake_case section handles (project_state, message_history, retrieved_memories,
unread_messages) but the live ContextManifest carries human-readable titles
("Current focus + Project state", "Recent messages", ...). forget()/
summarize_and_replace() did exact-key lookups, so every documented handle
failed ("Section 'retrieved_memories' not found") and the agent burned step
budget thrashing. ContextManifest.resolve_section_name now bridges the two,
the tools return available_sections on a miss, and the manifest index states
that full content follows below.

Run: python3 test_context_section_resolve.py
"""

import json

from context import ContextManifest, ContextTools


def _fresh_manifest() -> ContextManifest:
    """A manifest mirroring the real section titles from ContextBuilder.build()."""
    m = ContextManifest(total_budget=8000)
    m.add_section("Goal context", "goal stuff", forgettable=False)
    m.add_section("Pinned memories", "pins", forgettable=False)
    m.add_section("Current focus + Project state", "project state text", forgettable=True)
    m.add_section("New messages from Jason", "Jason: hi", forgettable=False)
    m.add_section("Recent messages", "Jason: earlier\nSystem: reply", forgettable=True)
    m.add_section("Retrieved memories", "mem A\nmem B", forgettable=True)
    return m


# --- resolve_section_name -------------------------------------------------

def test_resolve_exact_title():
    m = _fresh_manifest()
    assert m.resolve_section_name("Recent messages") == "Recent messages"


def test_resolve_renamed_handles():
    """The three titles plain normalization can't bridge."""
    m = _fresh_manifest()
    assert m.resolve_section_name("message_history") == "Recent messages"
    assert m.resolve_section_name("project_state") == "Current focus + Project state"
    assert m.resolve_section_name("unread_messages") == "New messages from Jason"


def test_resolve_normalized_handles():
    """Handles normalization bridges directly (punct/case only)."""
    m = _fresh_manifest()
    assert m.resolve_section_name("retrieved_memories") == "Retrieved memories"
    assert m.resolve_section_name("pinned_memories") == "Pinned memories"
    assert m.resolve_section_name("goal_context") == "Goal context"


def test_resolve_case_and_punct_variants():
    m = _fresh_manifest()
    assert m.resolve_section_name("RECENT MESSAGES") == "Recent messages"
    assert m.resolve_section_name("retrieved memories") == "Retrieved memories"
    assert m.resolve_section_name("recent_messages") == "Recent messages"


def test_resolve_unknown_returns_none():
    m = _fresh_manifest()
    assert m.resolve_section_name("does_not_exist") is None
    assert m.resolve_section_name("") is None


# --- forget ---------------------------------------------------------------

def test_forget_by_handle():
    m = _fresh_manifest()
    tools = ContextTools(db=None, manifest=m)
    out = json.loads(tools.forget("retrieved_memories"))
    assert out.get("forgotten") == "Retrieved memories", out
    assert "Retrieved memories" not in m.sections
    assert out["freed_tokens"] > 0


def test_forget_protected_lists_available():
    m = _fresh_manifest()
    tools = ContextTools(db=None, manifest=m)
    out = json.loads(tools.forget("unread_messages"))
    assert "error" in out and "protected" in out["error"].lower(), out
    # protected error names the resolved title, and the section survives
    assert "New messages from Jason" in out["error"]
    assert "New messages from Jason" in m.sections


def test_forget_unknown_returns_available_sections():
    m = _fresh_manifest()
    tools = ContextTools(db=None, manifest=m)
    out = json.loads(tools.forget("nope"))
    assert "error" in out, out
    assert "Recent messages" in out.get("available_sections", []), out


# --- summarize_and_replace ------------------------------------------------

def test_summarize_by_handle():
    m = _fresh_manifest()
    tools = ContextTools(db=None, manifest=m, summarize_fn=lambda t: "SHORT")
    out = json.loads(tools.summarize_and_replace("project_state"))
    assert out.get("summarized") == "Current focus + Project state", out
    assert m.sections["Current focus + Project state"]["content"] == "SHORT"


def test_summarize_protected():
    m = _fresh_manifest()
    tools = ContextTools(db=None, manifest=m, summarize_fn=lambda t: "SHORT")
    out = json.loads(tools.summarize_and_replace("goal_context"))
    assert "error" in out and "protected" in out["error"].lower(), out


def test_summarize_unknown_lists_available():
    m = _fresh_manifest()
    tools = ContextTools(db=None, manifest=m, summarize_fn=lambda t: "SHORT")
    out = json.loads(tools.summarize_and_replace("ghost"))
    assert "available_sections" in out, out


# --- presentation ---------------------------------------------------------

def test_manifest_index_states_content_follows():
    m = _fresh_manifest()
    manifest_txt = m.format_manifest()
    assert "INDEX" in manifest_txt
    # the handle hint is present so the agent learns the short names
    assert "message_history" in manifest_txt


def test_assemble_includes_full_content_after_index():
    m = _fresh_manifest()
    body = m.assemble_user_content()
    # the index appears once, and the actual content lives under its heading
    assert "## Context manifest" in body
    assert "## Recent messages" in body
    assert "Jason: earlier" in body  # real content, not just the size line


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    passed = 0
    for t in tests:
        t()
        passed += 1
        print(f"  ok  {t.__name__}")
    print(f"\n{passed}/{len(tests)} tests passed.")


if __name__ == "__main__":
    _run()
