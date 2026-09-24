"""
Unified agent runner for the cognitive pipeline — v2.3

Changes from v2.0:
  - BrainstormerOutput: 9 modes (was 5), retry_of_task_id, goal fields
  - BrainstormerAction: new action types for context tools + database_query + matrix_send
  - SubStrategy: dropped 'communication' domain (merged into 'general')
  - run_brainstormer: dispatches context tools + database_query alongside bash_readonly
  - Handler return enum: SENT_MESSAGE, CREATED_WORK, NO_ACTION, SWITCHED
  - WorkerAction, ReviewerOutput: unchanged
  - AgentRunner core (_call_api, _parse_response, run_agentic, run_single_turn): unchanged
"""

import json
import os
import re
from enum import Enum
from typing import Callable, Optional, Any, Literal
from pydantic import BaseModel, Field
from openai import OpenAI

from prompt_loader import PromptLoader
from rate_limiter import get_rate_limiter
from worker_notes import observation_returncode


# =====================================================================
# JSON Sanitization Helper
# =====================================================================
#
# RFC 8259 forbids raw 0x00–0x1F inside JSON string values — they must be
# escaped (``\n``, ``\t``, ```` …). The model occasionally emits literal
# bytes in this range inside string fields (especially when quoting command
# output or stack traces), which crashes pydantic's model_validate_json with
# "Invalid control character at …". Stage 0 audit measured ~3.7% of brainstormer
# steps dying to this. The fix sanitizes *before* parse, not as recovery.

_JSON_CTRL_IN_STRING_RE = re.compile(
    r'"((?:[^"\\]|\\.)*)"',
    re.DOTALL,
)


def _sanitize_json_string(json_str: str) -> str:
    """Strip raw control characters from inside JSON string literals.

    Inside a JSON string literal:
      * ``\\t`` (0x09), ``\\n`` (0x0A), ``\\r`` (0x0D) are replaced with their
        escaped two-char form so the model's original meaning survives.
      * Other 0x00–0x1F bytes are dropped.

    The regex handles escaped quotes (``\\"``) correctly so it does not
    mis-identify string boundaries. Structural whitespace between tokens is
    left alone.
    """

    def _fix(match: "re.Match[str]") -> str:
        body = match.group(1)
        body = body.replace("\t", "\\t").replace("\r", "\\r").replace("\n", "\\n")
        body = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", body)
        return '"' + body + '"'

    return _JSON_CTRL_IN_STRING_RE.sub(_fix, json_str)


# =====================================================================
# API Configuration
# =====================================================================

def get_api_client() -> OpenAI:
    api_key = os.environ.get("MINI_VT_API_KEY")
    base_url = os.environ.get("MINI_VT_BASE_URL", "https://llm-api.arc.vt.edu/api/v1")

    if not api_key:
        raise EnvironmentError(
            "MINI_VT_API_KEY not set. Export it in your shell or Slurm script."
        )

    return OpenAI(
        api_key=api_key,
        base_url=base_url,
        timeout=300.0,
    )


# ARC's served model lineup (docs.arc.vt.edu/ai/011_llm_api_arc_vt_edu,
# re-read 2026-09-23 from Jason's PDF of the page). **Kimi-K3 — this table's
# default family until today — is RETIRED**, as are GLM-5.2 and
# DeepSeek-V4-Flash; the page now serves only gpt-oss-120b, GLM-5.3 and
# DeepSeek-V4.1-Flash (+ their presets). Kimi-K2.6 went the same way on
# 2026-08-21. Pinning any retired id fails every call; that is why roles
# resolve through this table instead of hardcoded strings.
#
# Per-model CONCURRENCY for the same ids lives in rate_limiter.ARC_MODELS;
# test_rate_limiter.py asserts the two tables list identical ids.
#
# Roles pick a TIER within a family rather than a literal model id. That
# makes a family switch one env var (LEVIATHAN_MODEL_FAMILY) instead of a
# code edit — which is what OPEN_ITEMS #14's cross-family work and the
# chapter-8 multi-family sweep both need.
#
# The suffixes are deliberately NOT derived from a base name + pattern: they
# are not uniform across families (GLM-5.3 has only two presets — max and
# high, no low or non-thinking; DeepSeek's top tier is -thinking-max, not
# -high; gpt-oss's base is medium effort while GLM's base is max). A
# base+suffix scheme would silently synthesise model ids that ARC does not
# serve, so the table is explicit and every id in it is copied from the
# docs page.
#
# Tiers: "heavy" = most deliberation (the brainstormer's decide steps and
# structural cycles are where marginal reasoning pays), "default" = the
# middle setting every unlisted role gets, "light" = fast routing/prose calls.
_MODEL_FAMILIES = {
    # GLM's light tier is thinking-high ON PURPOSE: it is the lowest preset
    # ARC serves for GLM-5.3. Borrowing another family's fast model would
    # make a GLM run no longer single-family, which is what #14's
    # cross-family comparisons need to rely on. For a faster classifier, pin
    # MINI_VT_MODEL_CLASSIFIER explicitly.
    "GLM-5.3": {                                     # 128k context
        "heavy": "GLM-5.3",                          # reasoning_effort: max
        "default": "GLM-5.3-thinking-high",
        "light": "GLM-5.3-thinking-high",
    },
    "gpt-oss-120b": {                                # 128k context
        "heavy": "gpt-oss-120b-thinking-high",
        "default": "gpt-oss-120b",                   # reasoning_effort: medium
        "light": "gpt-oss-120b-thinking-low",
    },
    "DeepSeek-V4.1-Flash": {                         # 1M context
        "heavy": "DeepSeek-V4.1-Flash-thinking-max",
        "default": "DeepSeek-V4.1-Flash",            # reasoning_effort: high
        "light": "DeepSeek-V4.1-Flash-thinking-low",
    },
}

# GLM-5.3 as default: Jason ranks it the most capable model ARC serves
# (2026-09-23), and it replaces Kimi-K3 in the same heavy=max /
# default=thinking-high shape the project has run on. Its concurrency (4,
# possibly 1 for thinking-high — see rate_limiter) is the tightest in the
# lineup; DeepSeek-V4.1-Flash (10, 1M context) is the one-env-var fallback
# if that throttles.
DEFAULT_MODEL_FAMILY = "GLM-5.3"

# ARC caps a NON-STREAMING request at 8,000 tokens (docs, 2026-08-21;
# rationale given is timeout risk, and the documented remedy is streaming).
# Every runner this project constructs already passes stream=True, so the
# cap is not on the hot path — this bound exists so a runner built without
# streaming (a stripped harness, a one-off script, a future call site) fails
# by truncating rather than by tripping a server-side rejection mid-cycle.
MAX_NONSTREAMING_TOKENS = int(
    os.environ.get("LEVIATHAN_MAX_NONSTREAMING_TOKENS", "8000"))

# Role → tier. Roles absent here take the family's "default" tier.
_ROLE_TIERS = {
    "brainstormer": "heavy",
    # The classifier fast-path is a one-word routing decision, and the
    # report-narrative composer (locutus.make_report_composer) shapes two
    # short paragraphs over an already-deterministic digest. Neither is
    # deliberation. Override either via MINI_VT_MODEL_<ROLE>.
    "classifier": "light",
    "locutus": "light",
}

# Every model id ARC serves, for validating an explicit pin. A stale .env
# carrying MINI_VT_MODEL=Kimi-K2.6 would otherwise fail on the first API
# call of a fresh deploy rather than at boot, which is the expensive place
# to find out.
_KNOWN_MODEL_IDS = {
    name for fam in _MODEL_FAMILIES.values() for name in fam.values()
}


def model_family() -> str:
    fam = os.environ.get("LEVIATHAN_MODEL_FAMILY", DEFAULT_MODEL_FAMILY).strip()
    if fam not in _MODEL_FAMILIES:
        print(f"⚠️  Unknown LEVIATHAN_MODEL_FAMILY={fam!r} — using "
              f"{DEFAULT_MODEL_FAMILY}. Known: {', '.join(_MODEL_FAMILIES)}")
        return DEFAULT_MODEL_FAMILY
    return fam


def _validated_pin(value: str, source: str) -> str:
    """An explicit model pin, warning loudly if ARC does not serve it."""
    if value not in _KNOWN_MODEL_IDS:
        print(f"⚠️  {source}={value!r} is not in ARC's served lineup "
              f"(docs read 2026-09-23). Kimi-K2.6, Kimi-K3, GLM-5.2 and "
              f"DeepSeek-V4-Flash are RETIRED — if this is a "
              f"stale .env, every API call will fail. Known ids: "
              f"{', '.join(sorted(_KNOWN_MODEL_IDS))}")
    return value


def get_model_name(role: str | None = None) -> str:
    """Resolution order: MINI_VT_MODEL_<ROLE> > the role's family tier >
    MINI_VT_MODEL > the family's default tier.

    Role tiers still outrank the global MINI_VT_MODEL pin (unchanged from
    the K2.6 table it replaced): per-role reasoning depth is deliberate
    configuration, like temperature, and a global pin should not silently
    flatten it.
    """
    if role:
        explicit = os.environ.get(f"MINI_VT_MODEL_{role.upper()}")
        if explicit:
            return _validated_pin(explicit, f"MINI_VT_MODEL_{role.upper()}")
    family = _MODEL_FAMILIES[model_family()]
    tier = _ROLE_TIERS.get(role or "")
    if tier:
        return family[tier]
    pinned = os.environ.get("MINI_VT_MODEL")
    if pinned:
        return _validated_pin(pinned, "MINI_VT_MODEL")
    return family["default"]


# =====================================================================
# Context budgets, derived from the served window (ENGINEERING_PRACTICE §11)
# =====================================================================
#
# Every prompt-size number below used to be a constant sized to K2.5/K2.6:
# an 80K per-call soft cap (briefing §16.2, from K2.5's third-party
# effective-context curve, knee ~100K), an 8K displayed context budget,
# and a brainstormer history of the last 10 messages at 8,000 chars each.
# None of them moved when the model did. They are now derived from one
# number per family, so the next swap resizes them with the table.
#
# Served context per family, in tokens: the comments in _MODEL_FAMILIES,
# copied from ARC's docs page (Jason's PDF, 2026-09-23). This is what ARC
# SERVES, which can be less than the model supports: Z.AI documents
# GLM-5.3 at a 1M window (search-level read, 2026-09-24; ARC's page could
# not be re-read from the build sandbox). Plan against the served number.
_FAMILY_CONTEXT_TOKENS = {
    "GLM-5.3": 128_000,
    "gpt-oss-120b": 128_000,
    "DeepSeek-V4.1-Flash": 1_000_000,
}

# Soft cap = min(served window × fraction, ceiling).
# - Fraction 0.75: the streaming path sends no max_tokens, so reasoning and
#   the reply share the window with the prompt. A quarter is left for them.
# - Ceiling 256K: an advertised window overstates the usable one (RULER,
#   2024; 2026 search-level reports of large retrieval drops between ~200K
#   and 1M), and GLM-5.3's own agentic evals ran at 200K-400K. It binds
#   only where the served window is larger — DeepSeek-V4.1-Flash today.
# Both are priors from published data, not measurements on ARC; #55 reads
# whether they hold. The prompt latency that motivated the old history
# cap is an ARC serving property no lab publishes, so #55 watches it too.
PROMPT_WINDOW_FRACTION = 0.75
PROMPT_CEILING_TOKENS = 256_000
# The context manifest (the initial sections) gets a quarter of the cap.
# The history budget is whatever the cap leaves after the system prompt
# and the manifest (see history_budget_chars).
CONTEXT_BUDGET_FRACTION = 0.25

# The pre-2026-09-24 values, restored as a set by
# LEVIATHAN_CONTEXT_SIZING=legacy (or one at a time by the pins below).
LEGACY_PROMPT_SOFT_CAP_TOKENS = 80_000
LEGACY_CONTEXT_BUDGET_TOKENS = 8_000
LEGACY_BRAINSTORMER_KEEP_LAST = 10
LEGACY_HISTORY_MSG_CHARS = 8_000

# Per-message cap floor: a single giant observation must never be able to
# take the whole history budget, and the old 8,000 is kept as the minimum.
HISTORY_MSG_CHARS_FLOOR = 8_000
# The history budget never drops below this, so an oversized system prompt
# or manifest cannot make it zero or negative.
HISTORY_BUDGET_FLOOR_CHARS = 40_000
# When pruning, cut down to this fraction of the budget rather than to just
# under it. Pruning one message per step would rewrite the history prefix
# on every call; cutting deeper once keeps it stable for many steps.
HISTORY_LOW_WATER = 0.6

HISTORY_ELIDED_MARKER = "[elided:"


def _env_int(name: str) -> Optional[int]:
    """An int env pin, or None when unset or unparseable (logged)."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return None
    try:
        return int(raw.strip())
    except ValueError:
        print(f"⚠️  {name}={raw!r} is not an integer — ignoring the pin.")
        return None


def context_sizing_legacy() -> bool:
    """LEVIATHAN_CONTEXT_SIZING=legacy restores every pre-2026-09-24
    context number at once (80K cap, 8K budget, last-10 brainstormer
    history, no worker pruning). Default 'window' derives them."""
    return os.environ.get(
        "LEVIATHAN_CONTEXT_SIZING", "window").strip().lower() == "legacy"


def family_for_model(model_id: Optional[str]) -> Optional[str]:
    """The family that serves ``model_id``, or None for an unknown id."""
    if not model_id:
        return None
    for fam, tiers in _MODEL_FAMILIES.items():
        if model_id in tiers.values():
            return fam
    return None


def served_context_tokens(model_id: Optional[str] = None) -> int:
    """ARC's served window for ``model_id``'s family. An unknown id (a
    stale pin, a test double) takes the configured family's window."""
    fam = family_for_model(model_id) or model_family()
    return _FAMILY_CONTEXT_TOKENS[fam]


def prompt_soft_cap_tokens(model_id: Optional[str] = None) -> int:
    """Per-call prompt soft cap in tokens. The structural lane winds down
    against it and force-flushes past it; [PromptSize] logs % of it.
    Pin: LEVIATHAN_PROMPT_SOFT_CAP_TOKENS (80000 = the old constant)."""
    pinned = _env_int("LEVIATHAN_PROMPT_SOFT_CAP_TOKENS")
    if pinned is not None and pinned > 0:
        return pinned
    if context_sizing_legacy():
        return LEGACY_PROMPT_SOFT_CAP_TOKENS
    window = served_context_tokens(model_id)
    return int(min(window * PROMPT_WINDOW_FRACTION, PROMPT_CEILING_TOKENS))


def context_budget_tokens(model_id: Optional[str] = None) -> int:
    """The context manifest's displayed budget. Display only: no code trims
    on it, but the model is shown it and handed `forget` to stay under it,
    so it has to be true. Pin: LEVIATHAN_CONTEXT_BUDGET_TOKENS."""
    pinned = _env_int("LEVIATHAN_CONTEXT_BUDGET_TOKENS")
    if pinned is not None and pinned > 0:
        return pinned
    if context_sizing_legacy():
        return LEGACY_CONTEXT_BUDGET_TOKENS
    return int(prompt_soft_cap_tokens(model_id) * CONTEXT_BUDGET_FRACTION)


def history_budget_chars(soft_cap_tokens: int, fixed_chars: int) -> int:
    """Chars available to the step history (everything after the system
    prompt and the initial user message): the soft cap in chars (the same
    chars/4 heuristic [PromptSize] uses) minus what is always sent."""
    return max(HISTORY_BUDGET_FLOOR_CHARS, soft_cap_tokens * 4 - fixed_chars)


def history_msg_cap_chars(budget_chars: int) -> int:
    """Per-message cap on user-role history messages (observations). Pin:
    LEVIATHAN_HISTORY_MSG_CHARS (8000 = the old constant)."""
    pinned = _env_int("LEVIATHAN_HISTORY_MSG_CHARS")
    if pinned is not None and pinned > 0:
        return pinned
    return max(HISTORY_MSG_CHARS_FLOOR, budget_chars // 8)


def history_keep_last() -> Optional[int]:
    """An explicit message-count window, or None for budget-only pruning.
    Pin: LEVIATHAN_HISTORY_KEEP_LAST (10 = the old brainstormer window)."""
    pinned = _env_int("LEVIATHAN_HISTORY_KEEP_LAST")
    if pinned is not None and pinned > 0:
        return pinned
    return None


def prune_history(
    messages: list[dict],
    budget_chars: int,
    msg_cap_chars: int,
    keep_last: Optional[int] = None,
) -> list[dict]:
    """Trim a running message list to a character budget.

    messages[0] (system) and messages[1] (the initial user prompt) are
    always kept whole. Every later user-role message is capped at
    ``msg_cap_chars``. Then, if ``keep_last`` is set, only the last
    ``keep_last`` later messages survive (the pre-2026-09-24 brainstormer
    behaviour). Otherwise the oldest later messages are dropped only when
    the total exceeds ``budget_chars``, down to HISTORY_LOW_WATER of it.
    Dropped messages are replaced by one placeholder that carries the
    running count, so repeated prunes report the true total.
    """
    def _cap(m: dict) -> dict:
        if m.get("role") == "user":
            content = m.get("content", "") or ""
            if len(content) > msg_cap_chars:
                content = (content[: max(0, msg_cap_chars - 50)]
                           + "\n... [truncated, see chronicle]")
                return {**m, "content": content}
        return m

    if len(messages) <= 2:
        return list(messages)
    head = messages[:2]
    rest = messages[2:]

    # Fold a previous placeholder back into the running count.
    already_elided = 0
    if rest and str(rest[0].get("content", "")).startswith(HISTORY_ELIDED_MARKER):
        try:
            already_elided = int(
                str(rest[0]["content"])[len(HISTORY_ELIDED_MARKER):].split(" ", 2)[1])
        except (IndexError, ValueError):
            already_elided = 0
        rest = rest[1:]

    rest = [_cap(m) for m in rest]

    if keep_last is not None:
        dropped = max(0, len(rest) - keep_last)
        kept = rest[dropped:]
    else:
        def _size(ms):
            return sum(len(m.get("content", "") or "") for m in ms)
        dropped = 0
        kept = rest
        if _size(kept) > budget_chars:
            target = budget_chars * HISTORY_LOW_WATER
            while len(kept) > 1 and _size(kept) > target:
                kept = kept[1:]
                dropped += 1

    total_elided = already_elided + dropped
    if total_elided == 0:
        return head + kept
    placeholder = {
        "role": "user",
        "content": (
            f"{HISTORY_ELIDED_MARKER} {total_elided} earlier message(s)] "
            f"Elided to keep this call inside its context budget. Continue "
            f"from where you left off; the full trajectory is in the "
            f"runtime log and the chronicle."
        ),
    }
    return head + [placeholder] + kept


def elided_count(messages: list[dict]) -> int:
    """How many messages prune_history has elided so far in this run (the
    count its placeholder carries), 0 when nothing has been dropped."""
    if len(messages) > 2:
        content = str(messages[2].get("content", ""))
        if content.startswith(HISTORY_ELIDED_MARKER):
            try:
                return int(content[len(HISTORY_ELIDED_MARKER):].split(" ", 2)[1])
            except (IndexError, ValueError):
                return 0
    return 0


def max_steps_for_role(role: str, configured: int) -> int:
    """The role's step cap: its YAML ``max_steps`` unless pinned by
    LEVIATHAN_MAX_STEPS_<ROLE> (e.g. =40 for the brainstormer or =30 for
    the worker restores the pre-2026-09-24 caps)."""
    pinned = _env_int(f"LEVIATHAN_MAX_STEPS_{role.upper()}")
    if pinned is not None and pinned > 0:
        return pinned
    return configured


def step_rhythm() -> str:
    """'budget' (default): one converge notice near the end of the step
    budget, then the final-step notice. 'fixed': the pre-2026-09-24
    END-OF-PHASE injections at steps 5 / 28 / 35. LEVIATHAN_STEP_RHYTHM."""
    value = os.environ.get("LEVIATHAN_STEP_RHYTHM", "budget").strip().lower()
    return "fixed" if value == "fixed" else "budget"


def converge_notice_step(max_steps: int) -> int:
    """The step at which the budget rhythm says 'converge'. Leaves an
    eighth of the budget (at least 3 steps) to decide in."""
    return max(1, max_steps - max(3, max_steps // 8))


def worker_action_budget(worker_steps: int) -> int:
    """Roughly how many substantive actions (edit, run, fix, re-run) fit in
    a worker's step cap. Each costs several steps of reads and checks; the
    old prompt said ~8 for 30 steps, and this keeps that ratio."""
    return max(4, (worker_steps * 4) // 15)


# =====================================================================
# Handler Return Enum (new in v2.3)
# =====================================================================

class HandlerResult(Enum):
    """Return type for _handle_brainstormer_output. Replaces True/False/None."""
    SENT_MESSAGE = "sent_message"      # Message sent to Jason, sleep briefly
    CREATED_WORK = "created_work"      # Tasks created, continue immediately
    NO_ACTION = "no_action"            # Nothing happened (idle_ack with no reply)
    SWITCHED = "switched"              # Project switched, restart iteration
    PROJECT_COMPLETE = "project_complete"  # Project marked complete


# =====================================================================
# Response Schemas
# =====================================================================

class SubStrategy(BaseModel):
    """A sub-strategy produced during decomposition mode."""
    goal: str = Field(description="What this sub-strategy aims to accomplish.")
    context: str = Field(
        description="Full context for your future self. Include file paths, "
        "code snippets, findings, decisions, rejected approaches. "
        "This is the ONLY thing that persists across decomposition."
    )
    domain: Literal["code", "prose", "general"] = Field(
        default="general", description="Domain tag."
    )


# ── Decomposition context grading (F4 teeth, OPEN_ITEMS #24.2) ──────────────
# The five context elements are the push-path for handing decision-origins
# to workers (#24: load-bearing decisions must be findable at the point of
# edit). brainstormer.yaml already MANDATES ≥2 of them; job 631401 ignored
# the mandate 57 times in one night, and its thin tasks correlate with 45%
# worker step-limit deaths plus duplicate decompositions. The grader is
# keyword/regex matching BY DESIGN (cheap, deterministic) — enforcement
# therefore invites "decided/rejected" word-sprinkling (Goodhart). Keep the
# bar on substance where that is cheap (the file-path regex matches real
# path shapes, not the word "file"); do not add more free-text keyword
# elements without weighing that trade. Single definition shared by the
# in-loop reject (run_brainstormer) and the handler's creation-time check
# so the two graders cannot drift.

F4_REQUIRED_ELEMENTS = 2

_F4_FILE_PATH_RE = re.compile(
    r'[\w\-./]+\.(py|js|ts|java|cpp|c|h|go|rs|rb|php|sql|yaml|yml|json|xml|md|txt|sh|bash)'
)
_F4_CODE_SNIPPET_RE = re.compile(r'def |class |function |import |from ')
_F4_FINDING_WORDS = ['found', 'discovered', 'identified', 'located',
                     'determined', 'concluded']
_F4_DECISION_WORDS = ['decided', 'chose', 'selected', 'opted', 'determined',
                      'concluded']
_F4_REJECTED_WORDS = ['rejected', 'discarded', 'abandoned', 'not chosen',
                      'alternative']


def grade_subtask_context(context: str) -> tuple[int, list[str]]:
    """Count the F4 required elements present in a subtask context.

    Returns (count, missing) where missing names the absent elements in
    reviewer-readable form. An empty/blank context scores 0.
    """
    if not context or not context.strip():
        return 0, ["file paths", "code snippets", "findings", "decisions",
                   "rejected approaches"]
    context_lower = context.lower()
    elements = {
        "file paths": bool(_F4_FILE_PATH_RE.search(context)),
        "code snippets": '```' in context or bool(
            _F4_CODE_SNIPPET_RE.search(context)),
        "findings": any(w in context_lower for w in _F4_FINDING_WORDS),
        "decisions": any(w in context_lower for w in _F4_DECISION_WORDS),
        "rejected approaches": any(
            w in context_lower for w in _F4_REJECTED_WORDS),
    }
    count = sum(elements.values())
    missing = [name for name, present in elements.items() if not present]
    return count, missing


def f4_context_gate_mode() -> str:
    """F4 decomposition-context gate knob (enforce|warn|off). Defaults to
    the done-gate's mode so one env var moves every gate through the
    warn→enforce deploy ramp; override independently via
    LEVIATHAN_F4_CONTEXT_GATE. Read per-call (not cached) so tests and a
    live flip behave predictably (goal_creation_gate_mode discipline)."""
    return os.environ.get(
        "LEVIATHAN_F4_CONTEXT_GATE",
        os.environ.get("LEVIATHAN_DONE_GATE", "enforce"),
    ).strip().lower()


def f4_thin_code_subtasks(subtasks) -> list[tuple[int, Any, int, list[str]]]:
    """The subtasks the F4 gate enforces on: code-domain entries scoring
    below F4_REQUIRED_ELEMENTS. Non-code subtasks stay warn-only BY DESIGN
    (#24.2 scoped enforcement to code-modifying subtasks — the 631401
    incident shape; widen only via the queue). Returns
    (index, subtask, count, missing) per offender."""
    thin = []
    for i, sub in enumerate(subtasks or []):
        if getattr(sub, "domain", "general") != "code":
            continue
        count, missing = grade_subtask_context(getattr(sub, "context", ""))
        if count < F4_REQUIRED_ELEMENTS:
            thin.append((i, sub, count, missing))
    return thin


class GoalEdge(BaseModel):
    """An edge in the goal DAG."""
    to_goal: str = Field(description="ID of the target goal.")
    relation: Literal["contributes_to", "requires", "related"] = Field(
        description="Relationship type."
    )


# Structural-mode add_goal_edge action narrows the relation to the two live
# types; `related` is retired per §19 (cleanup migration lands with the
# meta-goal seed pass). Keeping GoalEdge above unchanged keeps the existing
# decide-mode set_goal handler working until that migration lands.
StructuralRelation = Literal["contributes_to", "requires"]


class KindReclassification(BaseModel):
    """Optional payload on action='conclude_deliberation'
    (KIND_RECLASSIFICATION_SPEC §5): the system's ONLY route to changing a
    goal's kind. Routing it through the conclusion makes the deliberation's
    diverge/adversarial/converge discipline the gate — a mid-cycle hunch
    cannot flip a drift lane. The report itself is recorded as the
    evidence."""
    goal_id: str = Field(
        description="The goal whose kind this deliberation's conclusion "
        "reclassifies."
    )
    to_kind: Literal["destination", "direction"] = Field(
        description="The kind the evidence argues for: 'destination' = "
        "closable once, on checkable evidence; 'direction' = standing, "
        "never closable."
    )
    reason: str = Field(
        description="One-sentence WHY, stated so a later reader can check "
        "it (the full report is attached as evidence automatically)."
    )
    done_condition: Optional[str] = Field(
        default=None,
        description="Required when reclassifying a direction TO destination "
        "(creation-gate parity): JSON object naming the observables that "
        'will prove it done — any of "files" (paths), "tables" (DB table '
        'names), "min_done_tasks" (int).'
    )


class BrainstormerAction(BaseModel):
    """One step of the brainstormer's explore/decide loop."""
    thought_process: str = Field(
        description="What are you thinking about and why? What have you learned?"
    )
    action: Literal[
        "run_bash_readonly",
        "database_query",
        "matrix_send",
        "recall",
        "forget",
        "pin",
        "unpin",
        "summarize_and_replace",
        "scratchpad_write",
        "scratchpad_append",
        "trap_write",
        "trap_query",
        "search_jason_messages",
        "read_jason_message",
        "set_jason_timezone",
        "get_current_time",
        "set_availability",
        "read_pending_draft",
        "rewrite_pending_draft",
        "start_deliberation",
        "journal_append",
        "journal_read",
        "journal_search",
        "set_deliberation_phase",
        "conclude_deliberation",
        "set_goal",
        "add_goal_edge",
        "set_decomposition_status",
        "mark_goal_done",
        "pause_goal",
        "resume_goal",
        "update_goal_priority",
        "confirm_task_dispatch",
        "retire_task",
        "spawn_scouts",
        "request_promotion",
        "confirm_change",
        "restart_watchdog",
        "decide",
    ] = Field(
        description="The action to take this step."
    )

    # Fields for different action types
    bash_command: Optional[str] = Field(
        default=None,
        description="Bash command (action='run_bash_readonly')."
    )
    sql_query: Optional[str] = Field(
        default=None,
        description="SQL SELECT query (action='database_query')."
    )
    message: Optional[str] = Field(
        default=None,
        description="Message to send Jason (action='matrix_send')."
    )
    query: Optional[str] = Field(
        default=None,
        description="Search query (action='recall')."
    )
    section_name: Optional[str] = Field(
        default=None,
        description="Context section name (action='forget' or 'summarize_and_replace')."
    )
    memory_id: Optional[str] = Field(
        default=None,
        description="Memory entry ID (action='pin' or 'unpin')."
    )
    scratchpad_text: Optional[str] = Field(
        default=None,
        description="Text payload for action='scratchpad_write' (full rewrite) or "
        "action='scratchpad_append' (append to existing pad). The pad is "
        "scoped to the current goal and persists across invocations. "
        "Hard cap ~8000 chars; over-cap writes return an error so you "
        "are forced to choose what to keep."
    )
    trap_text: Optional[str] = Field(
        default=None,
        description="Text to append to the global traps store (action "
        "'trap_write'). The traps store is goal-independent and durable; "
        "append a hard-won failure-mitigation note. Hard cap ~8000 chars "
        "shared across all entries; over-cap appends return an error."
    )
    trap_query: Optional[str] = Field(
        default=None,
        description="FTS5 query string for action='trap_query'. Searches the "
        "global traps store (hard-won failure-mitigation notes) and returns "
        "ranked matches. Use before attempting a fix to check 'have we seen "
        "this failure before?'"
    )
    trap_limit: Optional[int] = Field(
        default=None,
        description="Max results for action='trap_query' (default 5, capped "
        "server-side)."
    )
    message_id: Optional[int] = Field(
        default=None,
        description="Matrix message id (action='read_jason_message'). The id "
        "is the integer returned by search_jason_messages."
    )
    context_window: Optional[int] = Field(
        default=None,
        description="±N surrounding messages to include with read_jason_message "
        "(default 2, capped at 5 server-side)."
    )
    timezone: Optional[str] = Field(
        default=None,
        description="IANA timezone name (action='set_jason_timezone'). Update "
        "Jason's live timezone when he mentions travelling or a location change. "
        "Must be a full IANA name like 'America/Los_Angeles', 'Asia/Tokyo', or "
        "'Europe/London' — abbreviations ('PST') and place names ('California') "
        "are rejected. After it succeeds, confirm back via matrix_send."
    )
    availability: Optional[str] = Field(
        default=None,
        description="Jason's availability (action='set_availability'): "
        "'unavailable' when he says he's going to bed / will be away (routine "
        "messages are then held until morning), 'available' when he says he's "
        "back or up late and wants to keep talking (opens the send door through "
        "quiet hours), or 'default' to clear an override. Only call this when "
        "Jason actually signals it — never inferred silently."
    )
    availability_until: Optional[str] = Field(
        default=None,
        description="Optional horizon for action='set_availability' — how "
        "long the override lasts, in Jason's own terms: a duration ('2h', "
        "'45m', '3d'), a clock time ('3pm', '15:30'), a weekday ('friday'), "
        "or a date ('2026-09-30'). Omit it and the override expires at the "
        "next 9am, which is right for 'going to bed' and wrong for 'offline "
        "until Friday'. Horizons are capped at two weeks so a forgotten "
        "override always self-heals."
    )
    draft_text: Optional[str] = Field(
        default=None,
        description="Full replacement content for the held outbound draft "
        "(action='rewrite_pending_draft'). Replaces the ENTIRE draft — call "
        "read_pending_draft first and carry forward anything worth keeping. "
        "An empty string clears the draft (only do this deliberately)."
    )

    # --- Extended-deliberation fields (DELIBERATION_SPEC Part 2) ---
    deliberation_id: Optional[str] = Field(
        default=None,
        description="The deliberation being operated on (actions "
        "'journal_append', 'journal_read', 'set_deliberation_phase', "
        "'conclude_deliberation'; optional scope filter for "
        "'journal_search'). Returned by start_deliberation and shown in "
        "the Active deliberations context section."
    )
    deliberation_title: Optional[str] = Field(
        default=None,
        description="Short handle for a new deliberation "
        "(action='start_deliberation')."
    )
    deliberation_question: Optional[str] = Field(
        default=None,
        description="The full question being deliberated "
        "(action='start_deliberation'). Start one only when Jason asks for "
        "sustained thinking or a question demonstrably exceeds one cycle — "
        "not as a default posture."
    )
    journal_content: Optional[str] = Field(
        default=None,
        description="Entry body for action='journal_append'. One coherent "
        "unit of thinking (cap ~6000 chars/entry; the journal is unbounded "
        "in total and append-only — revise by writing a new entry, never "
        "by rewriting). The journal holds thinking; scouts and bash hold "
        "evidence."
    )
    journal_delta_kind: Optional[str] = Field(
        default=None,
        description="What this entry added (action='journal_append'; "
        "required): 'new_evidence', 'new_option', 'killed_option', "
        "'confidence_shift', 'synthesis', or 'no_delta'. Be honest — "
        "no_delta is a respectable answer, and three consecutive no_delta "
        "entries trigger a pivot-or-converge warning."
    )
    journal_delta: Optional[str] = Field(
        default=None,
        description="One-line statement of what changed since the last "
        "entry (action='journal_append'). Shown in the Active "
        "deliberations context section."
    )
    journal_last_n: Optional[int] = Field(
        default=None,
        description="How many recent entries to fetch for "
        "action='journal_read' (default 5, capped at 20)."
    )
    deliberation_phase: Optional[str] = Field(
        default=None,
        description="Target phase for action='set_deliberation_phase': "
        "'diverge' (hold >=2 genuinely different framings), 'research' "
        "(evidence per framing, scouts first), 'adversarial' (argue "
        "against the current leader), or 'converge' (commit and write the "
        "report)."
    )
    deliberation_report: Optional[str] = Field(
        default=None,
        description="Final report for action='conclude_deliberation'. "
        "Decision-first: recommendation, the framings held in competition "
        "and why the losers lost, open questions only Jason can answer. "
        "If abandoning, say so and why — abandonment is a concluded "
        "deliberation whose report explains it."
    )
    kind_reclassification: Optional[KindReclassification] = Field(
        default=None,
        description="Only with action='conclude_deliberation', and only "
        "when the deliberation's question WAS a goal's classification (or "
        "its report demonstrably settles one): retype that goal's kind as "
        "part of concluding. This is the sole way you can change a goal's "
        "kind — it is applied before the conclude, and a refused payload "
        "refuses the whole conclude so you can correct it. Never attach it "
        "to an unrelated conclusion."
    )

    # --- Structural-mode mutation fields (§19 item 2 piece 2) ---
    # Only meaningful in structural cycles; the dispatcher returns a 'no
    # tool available' observation in non-structural cycles so partial wiring
    # cannot accidentally mutate the DAG outside the intended mode.
    goal_description: Optional[str] = Field(
        default=None,
        description="Description of the new goal (action='set_goal'). "
        "Top-level goals (no inbound contributes_to edge) get described at "
        "meta-goal-seed rigor; lower-tree goals can be terser."
    )
    goal_priority: Optional[int] = Field(
        default=None,
        description="Goal priority — higher is more important. For "
        "action='set_goal' it is the new goal's priority (default 0). For "
        "action='update_goal_priority' it is the new priority for the existing "
        "goal named by goal_id, and is required. Priority drives which project "
        "get_active_root_task picks first and the order structural cycles "
        "process goals, so raise it on the work that should run ahead."
    )
    goal_edges: Optional[list[GoalEdge]] = Field(
        default=None,
        description="Edges connecting the new goal to existing goals "
        "(action='set_goal'). Use contributes_to for 'this advances that' "
        "and requires for 'cannot begin until that is done'."
    )
    goal_kind: Optional[Literal["destination", "direction"]] = Field(
        default=None,
        description="GROUNDING typology for action='set_goal', required: "
        "'destination' = a deliverable — closable once, on evidence; "
        "'direction' = a standing goal (e.g. 'advance the research') — "
        "tracked, never closable."
    )
    goal_done_condition: Optional[str] = Field(
        default=None,
        description="For action='set_goal' with goal_kind='destination', "
        "required: JSON object naming the observables that will prove this "
        "goal done — any of \"files\" (list of paths), \"tables\" (list of "
        "DB table names), \"min_done_tasks\" (int). Declare what will "
        "EXIST when the goal is truly complete; the done-gate verifies "
        "against exactly this. Omit for directions."
    )
    goal_id: Optional[str] = Field(
        default=None,
        description="The goal being operated on. For action='add_goal_edge' "
        "this is the from_goal (the child). For action='set_decomposition_status', "
        "action='mark_goal_done', action='pause_goal', and "
        "action='update_goal_priority', the goal whose state is being changed. "
        "For action='start_deliberation', the optional goal anchoring a "
        "DAG-scoped question."
    )
    to_goal: Optional[str] = Field(
        default=None,
        description="Target goal for action='add_goal_edge' (the parent for "
        "a contributes_to edge, the prerequisite for a requires edge)."
    )
    relation: Optional[StructuralRelation] = Field(
        default=None,
        description="Edge relation for action='add_goal_edge'."
    )
    new_decomposition_status: Optional[Literal["needed", "satisfied", "failed"]] = Field(
        default=None,
        description="Target decomposition_status for action='set_decomposition_status'. "
        "Most commonly 'needed' on a freshly-created child too broad to act on "
        "directly — sets the recursive-decomposition flag a future structural "
        "cycle will pick up. Cannot set 'in_progress' here (that is "
        "claim_decomposition's job)."
    )

    # --- Stale-leaf confirmation cycle (§54 candidate 1) ---
    # Installed only during a stale-leaf confirmation cycle; absent-tool
    # observations gate them everywhere else, same as the structural ops.
    task_id: Optional[str] = Field(
        default=None,
        description="The pending leaf task being judged. For "
        "action='confirm_task_dispatch' (this stale leaf is still correct "
        "and safe to run as written; it will dispatch next iteration) and "
        "action='retire_task' (this leaf is obsolete or unsafe; it will be "
        "marked failed_resolved and never run)."
    )
    retire_reason: Optional[str] = Field(
        default=None,
        description="Why the leaf is being retired (action='retire_task', "
        "required). Stored on the task as its result_summary so the record "
        "explains itself."
    )
    resume_reason: Optional[str] = Field(
        default=None,
        description="Why this paused destination is worth spending cycles on "
        "now (action='resume_goal', required). Chronicled, so a resume is as "
        "explicable after the fact as a pause."
    )

    # --- Knowledge-scout dispatch (§19 item 3 / sub-stage 1e) ---
    scout_questions: Optional[list[str]] = Field(
        default=None,
        description="One or more questions for parallel knowledge scouts "
        "(action='spawn_scouts'). Each scout answers ONE question independently "
        "and returns a distilled ScoutReport. The runner caps fanout at 3 (§16.3); "
        "extra questions are dropped with a warning. Best for 'what should I know "
        "about X before acting' questions where you would otherwise read large "
        "files or run expensive bash inline — the scout pays for the raw context, "
        "you pay only for its ~500-token summary."
    )

    # --- Promote-and-confirm self-modification (PROMOTE_CONFIRM_MVP_SPEC) ---
    promotion_target_path: Optional[str] = Field(
        default=None,
        description="Repo-relative path of the file being promoted "
        "(action='request_promotion'). Must be 'prompts/<name>.yaml' (a prompt, "
        "hot-reloaded — no restart) or a top-level '<name>.py' (code, requires "
        "restart). Write the new content to '.staged/<basename>' FIRST, then "
        "request promotion. Never cp directly onto the live path."
    )
    promotion_reason: Optional[str] = Field(
        default=None,
        description="Why this change is being made (action='request_promotion'). "
        "Recorded as provenance in the change ledger and the git commit trailer."
    )
    change_id: Optional[str] = Field(
        default=None,
        description="The change id returned by request_promotion "
        "(action='confirm_change'). confirm_change reports whether the change is "
        "promoted (live==staged) and in_effect (loaded==staged) so you never have "
        "to diff paths to learn deployment state."
    )

    # Final decision — only for action='decide'
    decision: Optional[str] = Field(
        default=None,
        description="JSON string containing your final BrainstormerOutput. Only for action='decide'."
    )


class BrainstormerOutput(BaseModel):
    """Structured output from the brainstormer's decision phase."""
    mode: Literal[
        "decomposition",
        "worker_prompt",
        "needs_human",
        "project_complete",
        "idle_ack",
        "new_project",
        "switch_project",
        "set_goal",
        "mark_goal_done",
        "restart_system",
        "structural_done",
    ] = Field(description="The type of decision being made.")

    # --- Decomposition ---
    subtasks: list[SubStrategy] = Field(
        default_factory=list,
        description="Sub-strategies (mode='decomposition')."
    )

    # --- Worker prompt ---
    task_goal: Optional[str] = Field(
        default=None,
        description="Concrete goal for the worker (mode='worker_prompt')."
    )
    worker_prompt: Optional[str] = Field(
        default=None,
        description="Complete, self-contained prompt for the worker (mode='worker_prompt')."
    )
    success_criteria: Optional[str] = Field(
        default=None,
        description="Verifiable success criteria (mode='worker_prompt')."
    )
    domain: Literal["code", "prose", "general"] = Field(
        default="general",
        description="Domain tag."
    )
    retry_of_task_id: Optional[str] = Field(
        default=None,
        description="ID of failed task to retry. Orchestrator auto-copies goal/criteria "
        "and injects previous verdict (mode='worker_prompt')."
    )

    # --- Needs human ---
    message_to_jason: Optional[str] = Field(
        default=None,
        description="Message to send Jason (mode='needs_human')."
    )

    # --- Idle ack ---
    conversational_reply: Optional[str] = Field(
        default=None,
        description="Casual reply to Jason (mode='idle_ack')."
    )

    # --- New project ---
    project_goal: Optional[str] = Field(
        default=None,
        description="Goal for the new project (mode='new_project')."
    )
    goal_id: Optional[str] = Field(
        default=None,
        description="Existing goal ID to link the project to (mode='new_project'). "
        "Null to leave unlinked (use set_goal first if needed)."
    )
    pause_current: bool = Field(
        default=True,
        description="Whether to pause the current project (mode='new_project')."
    )

    # --- Switch project ---
    target_project_id: Optional[str] = Field(
        default=None,
        description="Root task ID to switch to, or 'next' for auto-select (mode='switch_project')."
    )
    reason: Optional[str] = Field(
        default=None,
        description="Why switching — logged to chronicle (mode='switch_project')."
    )

    # --- Set goal ---
    goal_description: Optional[str] = Field(
        default=None,
        description="Description for the goal (mode='set_goal')."
    )
    edges: list[GoalEdge] = Field(
        default_factory=list,
        description="Edges connecting this goal to others (mode='set_goal')."
    )
    link_current_project: bool = Field(
        default=False,
        description="Link current project to this goal (mode='set_goal')."
    )
    goal_priority: int = Field(
        default=0,
        description="Priority for the goal — higher is more important (mode='set_goal')."
    )

    # --- Mark goal done ---
    mark_goal_id: Optional[str] = Field(
        default=None,
        description="Goal ID to mark as done (mode='mark_goal_done')."
    )

    # --- Restart system ---
    restart_reason: Optional[str] = Field(
        default=None,
        description="Reason for system restart (mode='restart_system')."
    )

    # --- Structural done ---
    terminal_status: Optional[Literal["satisfied", "failed", "needed"]] = Field(
        default=None,
        description="Terminal signal for a structural-mode cycle "
        "(mode='structural_done'). 'satisfied' = no further structural work on "
        "this focus is required (decomposed cleanly, already atomic, or closed "
        "via mark_goal_done). 'failed' = the focus as written prevents naming "
        "sensible children; needs rephrase. 'needed' = made progress but the "
        "focus is not done — hand off to the next structural cycle. Maps "
        "directly to release_decomposition's final_status."
    )

    # --- Universal: task resolution ---
    resolved_task_ids: list[str] = Field(
        default_factory=list,
        description="Task IDs of failed/stuck tasks that are now resolved. "
                    "Requires resolved_reason; only descendants of the "
                    "active project are accepted."
    )
    resolved_reason: Optional[str] = Field(
        default=None,
        description="WHY the resolved_task_ids are resolved (superseded by "
                    "what, or what changed). Required when resolved_task_ids "
                    "is non-empty; stored to each task's result_summary."
    )


class WorkerAction(BaseModel):
    """One step of the worker's execution loop.

    post_note added 2026-09-23 (worker_notes.py). The note fields are plain
    strings validated by the poster rather than Literals: a bad kind then
    costs one step with a readable error observation instead of a
    parse-failure retry round-trip.
    """
    thought_process: str = Field(description="Step-by-step logic. What are you doing and why?")
    action: Literal["run_bash", "post_note", "finish", "stuck"] = Field(description="The action to take this step.")
    bash_command: Optional[str] = Field(
        default=None,
        description="The command to run, if action is 'run_bash'."
    )
    note_kind: Optional[str] = Field(
        default=None,
        description="If action is 'post_note': 'finding', 'warning', or 'need'."
    )
    note_content: Optional[str] = Field(
        default=None,
        description="If action is 'post_note': the note for later workers on "
                    "this goal (<=800 chars)."
    )
    evidence_kind: Optional[str] = Field(
        default=None,
        description="If action is 'post_note': what the note rests on — "
                    "'read_file', 'ran_command', 'queried_db', or 'inferred'."
    )
    evidence_ref: Optional[str] = Field(
        default=None,
        description="If action is 'post_note': the file path, command, or "
                    "query you ran this run that establishes the note. "
                    "Checked against your actual commands."
    )
    deliverables: Optional[str] = Field(
        default=None,
        description="The evidentiary manifest (diffs, test logs, file contents), if action is 'finish'."
    )
    trajectory_summary: Optional[str] = Field(
        default=None,
        description="Summary of the process, if action is 'finish' or 'stuck'."
    )


class ReviewerOutput(BaseModel):
    """Structured output from the reviewer. Unchanged from v2.0."""
    passed: bool = Field(description="True ONLY if ALL success criteria are met with evidence.")
    evaluation_details: str = Field(
        description="Fact-based report of which criteria passed/failed and why."
    )


class ReviewerAction(BaseModel):
    """One step of the tool-using reviewer loop (GROUNDING audit F2 shape (b)).

    The terminal fields mirror ReviewerOutput — run_review distills a finish
    step into a ReviewerOutput so the call sites and DB writes are unchanged.
    """
    thought_process: str = Field(
        description="What are you verifying this step and why?"
    )
    action: Literal["run_bash_readonly", "finish"] = Field(
        description="The action to take this step."
    )
    bash_command: Optional[str] = Field(
        default=None,
        description="Read-only bash command (action='run_bash_readonly')."
    )
    passed: Optional[bool] = Field(
        default=None,
        description="True ONLY if ALL success criteria are met with evidence "
        "you verified with your own commands. Required when action='finish'."
    )
    evaluation_details: Optional[str] = Field(
        default=None,
        description="Fact-based report: which criteria passed/failed, and what "
        "you verified yourself (commands + what they showed). Required when "
        "action='finish'."
    )


# =====================================================================
# Knowledge Scout (Stage 1 sub-stage 1e, construction-quality slice)
# =====================================================================
#
# Scouts are bounded sub-agents the brainstormer dispatches with a single
# question; each scout returns a distilled ScoutReport that lands in the
# parent's message history as one observation. The toolkit is narrow on
# purpose (briefing §5.3): no decide, no scratchpad, no goal mutation, no
# matrix_send. Termination is via action='finish' with the answer payload,
# not via the brainstormer's two-phase decide mechanic.

ScoutConfidence = Literal["low", "medium", "high"]


class ScoutAction(BaseModel):
    """One step of a knowledge scout's bounded loop."""
    thought_process: str = Field(
        description="What are you considering this step?"
    )
    action: Literal[
        "run_bash_readonly",
        "database_query",
        "recall",
        "finish",
    ] = Field(description="The action to take this step.")

    bash_command: Optional[str] = Field(
        default=None,
        description="Read-only bash command (action='run_bash_readonly')."
    )
    sql_query: Optional[str] = Field(
        default=None,
        description="SQL SELECT (action='database_query')."
    )
    query: Optional[str] = Field(
        default=None,
        description="Memory search query (action='recall')."
    )

    # Terminal payload — only set when action='finish'.
    answer_summary: Optional[str] = Field(
        default=None,
        description="Distilled answer to the dispatched question. Aim for ~500 "
        "tokens; the runner hard-truncates above that to bound parent absorption "
        "(§16.3). Required when action='finish'."
    )
    confidence: Optional[ScoutConfidence] = Field(
        default=None,
        description="How directly the evidence answered the question. 'high' = "
        "direct evidence; 'medium' = inference from partial evidence; 'low' = "
        "could not find what was asked. Required when action='finish'."
    )
    sources: Optional[list[str]] = Field(
        default=None,
        description="Short identifiers (memory ids, file paths, goal ids, table "
        "names) the parent can use to verify or follow up. Required when "
        "action='finish'; an empty list is acceptable if the answer is grounded "
        "in absence-of-evidence."
    )


class ScoutReport(BaseModel):
    """Structured result of one scout dispatch — what the parent receives."""
    question: str = Field(description="The question the scout was dispatched with.")
    answer_summary: str = Field(description="Distilled answer, truncated at ~500 tokens.")
    confidence: ScoutConfidence = Field(description="Calibrated confidence in the answer.")
    sources: list[str] = Field(
        default_factory=list,
        description="Short identifiers backing the answer."
    )
    steps_used: int = Field(
        description="How many scout steps were consumed."
    )
    failure_mode: Optional[Literal["max_steps", "parse_error", "exception"]] = Field(
        default=None,
        description="Set when the scout did not return a clean finish. The parent "
        "still receives the report (with low confidence and whatever partial "
        "answer was assembled) so a failed scout does not crash the fanout."
    )


# =====================================================================
# Format Error Recovery
# =====================================================================

FORMAT_ERROR_TEMPLATE = """Your previous response could not be parsed as valid JSON.

Error: {error}

You MUST respond with valid JSON matching the required schema. Do not include any text
outside the JSON object — no markdown fences, no preamble, no explanation. Just the
JSON object.

Schema: {schema}
"""


# =====================================================================
# Agent Runner
# =====================================================================

class AgentRunner:
    """
    Unified agent runner. Configurable for single-turn or multi-step execution.

    For single-turn agents (reviewer, consolidator): one API call, parse, return.
    For multi-step agents (worker): enter a tool-calling loop.
    For the brainstormer: dedicated run_brainstormer method with context tools.
    """

    def __init__(
        self,
        role: str,
        prompt_loader: PromptLoader,
        tools: Optional[dict[str, Any]] = None,
        client: Optional[OpenAI] = None,
        model: Optional[str] = None,
        extra_body: Optional[dict[str, Any]] = None,
        stream: bool = False,
        heartbeat_callback: Optional[Callable[[str, int], None]] = None,
    ):
        self.role = role
        # Keep the loader so prompts can be hot-reloaded per invocation
        # (PROMOTE_CONFIRM_MVP_SPEC §5.1). Previously the config was snapshot
        # once at construction and the agents are built once at startup, which
        # was the entire reason prompt edits needed a restart.
        self.prompt_loader = prompt_loader
        self.config = prompt_loader.load(role)
        self.max_steps = max_steps_for_role(role, self.config["max_steps"])
        self.system_prompt = self._render_prompt_tokens(self.config["system_prompt"])
        # Optional addendum appended to system_prompt when run_brainstormer
        # is called with structural_mode=True. Empty string when the YAML
        # has no such field, which is the case for every role except the
        # brainstormer. Placement is end-of-system-prompt by design (§28):
        # the addendum's overrides — postural register, mutation tools,
        # wind-down protocol — need to come *after* the base prompt's
        # 4-phase / decision-mode / step-budget rhythms for the override
        # to read cleanly.
        self.structural_mode_addendum = self.config.get(
            "structural_mode_addendum", ""
        )
        self.temperature = self.config["temperature"]
        self.tools = tools or {}
        self.client = client or get_api_client()
        # Optional per-role API params. extra_body in the role's YAML is the
        # natural home for raw chat-template kwargs (it sits next to
        # temperature, which is already per-role). NOTE: since ARC's 2026-06
        # lineup, thinking depth is better selected via the pre-configured
        # model names (Kimi-K2.6-non-thinking / -thinking-low / -thinking-high
        # — see _ROLE_MODEL_DEFAULTS / get_model_name) than via extra_body;
        # keep extra_body for params the named variants don't cover. Pair a
        # non-thinking role with a lower temperature (Moonshot recommends
        # ~0.6 instant / ~1.0 thinking). Default is empty, so behavior is
        # unchanged until a YAML opts in. A constructor-passed extra_body
        # overrides the YAML.
        config_extra_body = self.config.get("extra_body") or {}
        self.extra_body = {**config_extra_body, **(extra_body or {})}
        self.stream = stream
        # Reasoning trace from the most recent _call_api invocation.
        # Populated by both _call_api (non-streaming) and
        # _call_api_streaming. Reset to "" before each call. Callers
        # can read this after run_single_turn / run_brainstormer etc.
        # to persist the model's internal reasoning alongside the
        # decision.
        self.last_reasoning: str = ""
        # Per-step reasoning history for multi-step roles
        # (brainstormer, worker). Reset at the start of each
        # multi-step run; appended to per call.
        self.reasoning_history: list[str] = []
        # Per-cycle observable accumulator. The brainstormer cycle wrapper
        # (run_cognitive._run_brainstormer_cycle) reads this after each
        # cycle to populate cycle_summary. Reset at the top of
        # run_brainstormer; mutated by _call_api (max_pct_cap) and
        # by tool factories that want to surface their use to the cycle
        # summary (spawn_scouts records fanout count + per-scout
        # confidences). Safe to leave as-is for runs that don't read it.
        self.cycle_metrics: dict = {
            "max_pct_cap": 0.0,
            "steps_used": 0,
            "spawn_scouts_count": 0,
            "scout_confidences": [],
        }
        self.model = model or get_model_name(role)
        # Watchdog heartbeat hook — invoked at the top of every agent step
        # so the watchdog's staleness threshold does not fire during a single
        # long API call. Callback receives (role, step_number); cheap and
        # never-raise. The run_cognitive.py main loop's iteration-top
        # heartbeat is too coarse on its own — K2.6 cycles run 60-90 min,
        # far past the watchdog timeout.
        self.heartbeat_callback = heartbeat_callback

    # Tokens a prompt may carry for numbers that live in config, so the
    # prose cannot fall out of step with the cap it describes
    # (ENGINEERING_PRACTICE §11 F1). The brainstormer's decomposition
    # "budget test" used to hard-code "30-step" and "~8 substantive
    # actions"; it now reads the worker's real cap.
    WORKER_STEPS_TOKEN = "@@WORKER_MAX_STEPS@@"
    WORKER_ACTIONS_TOKEN = "@@WORKER_ACTION_BUDGET@@"
    OWN_STEPS_TOKEN = "@@MAX_STEPS@@"
    # Used only if the worker's YAML cannot be read (a test loader with no
    # worker prompt). Matches prompts/worker.yaml's max_steps.
    FALLBACK_WORKER_MAX_STEPS = 60

    def _render_prompt_tokens(self, text: str) -> str:
        if not text or "@@" not in text:
            return text
        try:
            worker_steps = self.prompt_loader.load("worker")["max_steps"]
        except Exception:
            worker_steps = self.FALLBACK_WORKER_MAX_STEPS
        worker_steps = max_steps_for_role("worker", worker_steps)
        return (text
                .replace(self.WORKER_STEPS_TOKEN, str(worker_steps))
                .replace(self.WORKER_ACTIONS_TOKEN,
                         str(worker_action_budget(worker_steps)))
                .replace(self.OWN_STEPS_TOKEN, str(self.max_steps)))

    def refresh_prompt(self) -> None:
        """Re-derive config-sourced fields from the current prompt YAML.

        Called at the top of each run method so a promoted+reloaded prompt
        takes effect on the next invocation with no restart (the refresh-every-
        cycle hot-reload; the main loop calls loader.reload() each iteration, so
        load() re-reads from disk here). Fail-safe: a bad YAML mid-promote must
        never crash a cycle — on any error we keep the previous values and log.
        """
        try:
            config = self.prompt_loader.load(self.role)
            self.config = config
            self.max_steps = max_steps_for_role(self.role, config["max_steps"])
            self.system_prompt = self._render_prompt_tokens(config["system_prompt"])
            self.temperature = config["temperature"]
            self.structural_mode_addendum = config.get("structural_mode_addendum", "")
        except Exception as e:
            print(f"      [PromptReload] {self.role} reload failed, keeping previous: {e}")

    def _beat(self, step: int) -> None:
        if self.heartbeat_callback is None:
            return
        try:
            self.heartbeat_callback(self.role, step)
        except Exception as e:
            print(f"      [Heartbeat] non-fatal error: {e}")

    # -----------------------------------------------------------------
    # Single-turn (reviewer, consolidator)
    # -----------------------------------------------------------------

    def run_single_turn(
        self,
        user_content: str,
        response_format: type[BaseModel],
    ) -> tuple[Optional[BaseModel], str]:
        self.refresh_prompt()
        messages = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": user_content},
        ]

        self._beat(1)
        raw_json = self._call_api(messages, response_format)
        # last_reasoning was set inside _call_api; expose it for callers.
        print(f"      [run_single_turn] Got raw response: {raw_json[:300]}")
        parsed = self._parse_response(raw_json, response_format, messages)
        print(f"      [run_single_turn] Parsed: {type(parsed).__name__}, mode={getattr(parsed, 'mode', 'N/A')}")
        return parsed, raw_json

    # -----------------------------------------------------------------
    # Reviewer loop (GROUNDING audit F2 shape (b))
    # -----------------------------------------------------------------
    #
    # The single-turn toolless reviewer graded the worker's say-so —
    # job 631401: 21 reviews, 18 passes leaning on "worker output shows
    # tests passed"; the one fabrication caught was caught only because
    # the claimed files did not EXIST (shape (a) pre-check). This loop
    # gives the reviewer read-only bash and refuses passed=true until at
    # least one probe has actually touched the world.

    _REVIEW_UNVERIFIED_PASS_TAG = "[UNVERIFIED_PASS_REFUSED]"

    def run_review(
        self,
        user_content: str,
    ) -> tuple[Optional[ReviewerOutput], str]:
        """Bounded tool-using review. Returns (ReviewerOutput | None, raw).

        Mechanical floor: a finish with passed=true is accepted only after
        at least one run_bash_readonly step returned rc=0 with non-empty
        output. First unverified pass gets one nudge back into the loop; a
        second is refused and recorded as a FAILED review whose details say
        why (fail-closed BY DESIGN — an unverified pass is the exact F2
        failure shape, so it must not count as a pass; the worker's retry
        sees the reason in previous_verdict). The floor is mechanical, not
        semantic — a bare `ls` satisfies it (Goodhart caveat, OPEN_ITEMS
        #2a); the system prompt carries the content-verification demand.
        A None return means no review happened (call sites stamp
        REVIEW_FAILED — F6).
        """
        if "bash_readonly" not in self.tools:
            # Degraded fallback to the shape-(a) single-turn review rather
            # than fail-closed forever: a runner built without the tool
            # (stripped-down harness, staged copy) should still review
            # against the mechanical pre-check, not refuse every pass.
            # Loud so a silently-unwired live deploy is visible in logs.
            print("      ⚠️ [run_review] no bash_readonly tool — falling "
                  "back to toolless single-turn review (F2 shape (a) only)")
            return self.run_single_turn(user_content, ReviewerOutput)

        self.refresh_prompt()
        messages = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": user_content},
        ]

        self.reasoning_history = []
        verified = False
        unverified_pass_nudged = False
        incomplete_finish_nudged = False
        raw_json = ""
        step = 0

        while step < self.max_steps:
            step += 1
            print(f"      [Reviewer Step {step}/{self.max_steps}]")
            self._beat(step)

            if step == self.max_steps:
                messages.append({
                    "role": "user",
                    "content": "⚠️ FINAL STEP. You MUST set action='finish' "
                               "now with passed + evaluation_details. If you "
                               "have not verified any claimed artifact's "
                               "content with your own commands, passed must "
                               "be false.",
                })

            raw_json = self._call_api(messages, ReviewerAction)
            self.reasoning_history.append(self.last_reasoning)
            parsed = self._parse_response(raw_json, ReviewerAction, messages)

            if parsed is None:
                # Unparseable after the format-error retry — no review
                # happened; the call site stamps REVIEW_FAILED (F6).
                return None, raw_json

            messages.append({"role": "assistant", "content": raw_json})

            if parsed.action == "finish":
                details = (parsed.evaluation_details or "").strip()
                if parsed.passed is None or not details:
                    if not incomplete_finish_nudged and step < self.max_steps:
                        incomplete_finish_nudged = True
                        messages.append({
                            "role": "user",
                            "content": "Your finish is incomplete: action="
                                       "'finish' requires BOTH passed "
                                       "(true/false) and evaluation_details. "
                                       "Finish again with both fields set.",
                        })
                        continue
                    return None, raw_json

                if parsed.passed and not verified:
                    if not unverified_pass_nudged and step < self.max_steps:
                        unverified_pass_nudged = True
                        messages.append({
                            "role": "user",
                            "content": "⛔ PASS REFUSED: you have not run a "
                                       "single successful read-only command. "
                                       "A pass requires verifying at least "
                                       "one claimed artifact's CONTENT "
                                       "yourself (cat/head/grep/diff it "
                                       "against the claims). Verify now, or "
                                       "finish with passed=false explaining "
                                       "that the claims were unverifiable.",
                        })
                        continue
                    print("      ⛔ [run_review] unverified pass refused "
                          "(no successful read-only probe) — recording as "
                          "failed review")
                    return ReviewerOutput(
                        passed=False,
                        evaluation_details=(
                            f"{self._REVIEW_UNVERIFIED_PASS_TAG} The "
                            f"reviewer declared a pass without running a "
                            f"single successful read-only verification "
                            f"command, so the pass was mechanically refused "
                            f"(GROUNDING F2: a pass must rest on inspected "
                            f"artifacts, not the worker's say-so). Reviewer "
                            f"claimed: {details}"
                        ),
                    ), raw_json

                return ReviewerOutput(
                    passed=parsed.passed, evaluation_details=details,
                ), raw_json

            if parsed.action == "run_bash_readonly":
                cmd = parsed.bash_command or ""
                print(f"      [Reviewer bash]: {cmd[:120]}")
                observation = self.tools["bash_readonly"](cmd)
                # A probe counts as verification only when it ran clean and
                # actually showed something: rc=0 with non-empty output. A
                # rejected/failed command (rc=1) or an empty read proves
                # nothing about content.
                try:
                    obs = json.loads(observation)
                    if obs.get("returncode") == 0 and \
                            str(obs.get("output", "")).strip():
                        verified = True
                except (ValueError, TypeError, AttributeError):
                    pass
                messages.append({
                    "role": "user",
                    "content": f"Observation:\n{observation}\n\n"
                               f"What is your next action?",
                })
            else:
                messages.append({
                    "role": "user",
                    "content": f"Unknown action '{parsed.action}'. Use "
                               f"'run_bash_readonly' or 'finish'.",
                })

        # Step budget exhausted without a valid finish (the final-step
        # nudge should have forced one) — no review happened (F6 stamp).
        return None, raw_json

    # -----------------------------------------------------------------
    # Brainstormer loop (v2.3 — with context tools)
    # -----------------------------------------------------------------

    # Brainstormer message-history pruning (ENGINEERING_PRACTICE §11 F2).
    # Was: the last 10 messages, each user message cut at 8,000 chars —
    # sized to K2.5/K2.6, where per-invocation growth was the dominant
    # latency tax (prompt 23K → 302K chars across one invocation, per the
    # v2.3 audit). Now budgeted against the served model's soft cap, so the
    # decision phase can still see the exploration it is deciding on.
    #
    # The old cap also applied to messages[1]. In a normal cycle that is
    # the whole context manifest, so every normal cycle saw only its first
    # 8,000 chars (goal context and scratchpad; Jason's new messages sit
    # further down), against the old docstring's own "always preserves
    # messages[1]". Structural cycles escaped only because they re-render
    # messages[1] after pruning. prune_history never touches messages[0:2],
    # and LEVIATHAN_CONTEXT_SIZING=legacy restores the old window, not that.
    # Pinned memory entries live in the memory layer, not message history,
    # so pruning here doesn't affect them.
    def _prune_brainstormer_messages(
        self, messages: list[dict], structural: bool = False
    ) -> list[dict]:
        """Trim the brainstormer's running history to its budget."""
        return self._prune_messages(
            messages, brainstormer=True, structural=structural)

    def _prune_messages(
        self, messages: list[dict], brainstormer: bool = False,
        structural: bool = False,
    ) -> list[dict]:
        """Budgeted history pruning for multi-step roles. Legacy mode keeps
        the pre-2026-09-24 behaviour: a last-10 window for the brainstormer,
        no pruning at all for the other roles.

        Structural cycles get the per-message cap only. Their bound is the
        soft-cap self-throttle (wind down at 65%, force-flush at 100%);
        pruning at the same boundary would drop history just before the
        force-flush could fire, so the cycle would lose its working memory
        instead of being told to distill it."""
        legacy = context_sizing_legacy()
        if legacy and not brainstormer:
            return messages
        fixed = sum(len(m.get("content", "") or "") for m in messages[:2])
        budget = history_budget_chars(prompt_soft_cap_tokens(self.model), fixed)
        if structural and not legacy:
            budget = 10 ** 12
        pinned_cap = _env_int("LEVIATHAN_HISTORY_MSG_CHARS")
        if pinned_cap is not None and pinned_cap > 0:
            msg_cap = pinned_cap
        elif legacy:
            msg_cap = LEGACY_HISTORY_MSG_CHARS
        else:
            msg_cap = history_msg_cap_chars(budget)
        keep_last = None
        if brainstormer:
            keep_last = history_keep_last()
            if keep_last is None and legacy:
                keep_last = LEGACY_BRAINSTORMER_KEEP_LAST
        before = elided_count(messages)
        pruned = prune_history(messages, budget, msg_cap, keep_last)
        after = elided_count(pruned)
        if after > before:
            # Greppable for OPEN_ITEMS #55 (F2): how often, and how deep,
            # a cycle's history outgrows its budget.
            kept = sum(len(m.get("content", "") or "") for m in pruned[3:])
            print(f"      [HistoryPrune] {self.role} dropped={after - before} "
                  f"elided_total={after} kept_chars={kept} "
                  f"budget_chars={budget}")
        return pruned

    def run_brainstormer(
        self,
        user_content: str,
        context_tools: Optional[dict[str, Any]] = None,
        step_callback: Optional[Callable[[int], None]] = None,
        structural_mode: bool = False,
        context_manifest: Optional[Any] = None,
    ) -> tuple[Optional[BrainstormerOutput], str]:
        """
        Two-phase brainstormer loop with context management tools.

        Phase 1 (Explore): The brainstormer uses actions like run_bash_readonly,
        recall, forget, pin, database_query, matrix_send, etc.

        Phase 2 (Decide): When action='decide', parse the decision field as
        BrainstormerOutput and return.

        Args:
            user_content: Assembled context from ContextBuilder
            context_tools: Dict mapping tool names to callables for context management.
                           Keys: "recall", "forget", "pin", "unpin", "summarize_and_replace"
                           Each takes a string arg and returns a string observation.
            step_callback: Optional callable invoked with the 1-indexed step
                number at the top of each loop iteration. The structural-mode
                runner uses this to refresh `claim_heartbeat` (§19 item 2 piece
                3). Exceptions raised by the callback are swallowed so a lost
                claim mid-cycle doesn't kill in-flight work — release_decomposition
                will surface the lost claim cleanly at cycle end.
            structural_mode: When True, append self.structural_mode_addendum to
                the system prompt for the duration of this run (§19 item 2
                piece 4). The mutation tools (set_goal, add_goal_edge,
                set_decomposition_status, mark_goal_done) the addendum
                references are wired by the runner alongside the structural-
                mode flag; agents.py's dispatcher returns a 'no tool available'
                observation when the tool key is absent, so a non-structural
                cycle cannot accidentally mutate the DAG even if its action
                slipped through.
            context_manifest: Optional ContextManifest the runner refreshes
                between steps. In structural mode we recompute the prompt's %
                of the soft cap from the live message stack at the top of each
                step and update the manifest's prompt-size section, then
                re-render messages[1] so the brainstormer always sees a live
                value (§19 item 2 piece 1 — prompt-size surfacing). Duck-typed (no context.py import) to
                keep the layering clean.
        """
        # Hot-reload prompts so a promoted prompt change takes effect this
        # cycle without a restart (PROMOTE_CONFIRM_MVP_SPEC §5.1).
        self.refresh_prompt()

        # Merge context tools with existing tools
        all_tools = dict(self.tools)
        if context_tools:
            all_tools.update(context_tools)

        system_content = self.system_prompt
        if structural_mode and self.structural_mode_addendum:
            system_content = (
                self.system_prompt + "\n\n" + self.structural_mode_addendum
            )

        messages = [
            {"role": "system", "content": system_content},
            {"role": "user", "content": user_content},
        ]

        trajectory = ""
        # Reset per-run reasoning history. Each step's reasoning gets
        # appended after the API call. Caller can read
        # self.reasoning_history after the run completes.
        self.reasoning_history = []
        # Reset per-cycle observables. The caller reads self.cycle_metrics
        # after run_brainstormer returns to populate cycle_summary.
        self.cycle_metrics = {
            "max_pct_cap": 0.0,
            "steps_used": 0,
            "spawn_scouts_count": 0,
            "scout_confidences": [],
        }
        step = 0

        # Structural cycles self-throttle on token budget rather than a step
        # count (§1g item 9; the structural_mode_addendum promises "the cycle
        # has no step budget"). They run until the live prompt approaches the
        # soft cap (wind-down nudge) or breaches it (force-flush), bounded
        # by a high safety ceiling against runaway. The cap was a fixed 80K
        # (briefing §16.2); it is now prompt_soft_cap_tokens() for the served
        # model (ENGINEERING_PRACTICE §11 F4). Normal task-planning cycles
        # keep their max_steps budget.
        STRUCTURAL_STEP_CEILING = 60
        STRUCTURAL_WINDDOWN_PCT = 65.0
        soft_cap = prompt_soft_cap_tokens(self.model)
        self.cycle_metrics["soft_cap_tokens"] = soft_cap
        step_ceiling = STRUCTURAL_STEP_CEILING if structural_mode else self.max_steps
        winddown_nudged = False
        rhythm = step_rhythm()
        converge_at = converge_notice_step(self.max_steps)

        while step < step_ceiling:
            step += 1
            print(f"      [Brainstormer Step {step}/{step_ceiling}]")
            self.cycle_metrics["steps_used"] = step

            self._beat(step)

            if step_callback is not None:
                try:
                    step_callback(step)
                except Exception as e:
                    print(f"⚠️  step_callback raised (non-fatal): {type(e).__name__}: {e}")

            # Step-budget notices (ENGINEERING_PRACTICE §11 F3). The default
            # 'budget' rhythm sends two: a converge notice with an eighth of
            # the budget left, and the final-step notice. The phases in the
            # prompt are the model's to pace. The old 'fixed' rhythm
            # (LEVIATHAN_STEP_RHYTHM=fixed) injected END OF PHASE at steps
            # 5 / 28 / 35 whatever the cycle was doing, which told a cycle
            # still exploring to stop and handed a finished one noise.
            # Those step numbers match the 1-5 / 6-28 / 29-35 / 36-40
            # ranges the prompt documented at max_steps=40, so restore
            # LEVIATHAN_MAX_STEPS_BRAINSTORMER=40 alongside them. (The
            # 2026-05-28 bring-up failed partly because the cap here and
            # the prompt disagreed, so the model planned for a decision
            # phase it never reached — the budget rhythm has no step
            # numbers in the prompt to fall out of step with.)
            # Skipped in structural mode: the addendum explicitly says the
            # step-counted rhythm does not apply there.
            if not structural_mode and rhythm == "budget":
                if step == converge_at and step < self.max_steps - 1:
                    left = self.max_steps - step
                    messages.append({
                        "role": "user",
                        "content": (
                            f"⏳ {left} steps left in this cycle. If you have "
                            f"what you need, decide now. Otherwise close the "
                            f"single most important open question, then set "
                            f"action='decide'."
                        ),
                    })
                elif step == self.max_steps - 1:
                    messages.append({
                        "role": "user",
                        "content": "⚠️ FINAL STEP APPROACHING. You have 1 step left after this. "
                                   "Set action='decide' with your final BrainstormerOutput."
                    })
            elif not structural_mode:
                if step == 5:
                    messages.append({
                        "role": "user",
                        "content": "🔄 END OF PHASE 1 (Context). Transitioning to Phase 2 (Exploration). "
                                   "You should now be examining the codebase and generating distinct approaches."
                    })
                elif step == 28:
                    messages.append({
                        "role": "user",
                        "content": "🔄 END OF PHASE 2 (Exploration). Transitioning to Phase 3 (Ideation). "
                                   "Time to evaluate your approaches and identify the best strategy."
                    })
                elif step == 35:
                    messages.append({
                        "role": "user",
                        "content": "🔄 END OF PHASE 3 (Ideation). Transitioning to Phase 4 (Decision). "
                                   "Finalize your BrainstormerOutput JSON now."
                    })
                elif step == self.max_steps - 1:
                    messages.append({
                        "role": "user",
                        "content": "⚠️ FINAL STEP APPROACHING. You have 1 step left after this. "
                                   "Set action='decide' with your final BrainstormerOutput."
                    })

            # Prune in-place so subsequent appends still see the
            # condensed history. Cheap (just slicing); idempotent.
            messages = self._prune_brainstormer_messages(
                messages, structural=structural_mode)

            # Structural-mode prompt-size refresh: recompute from the current
            # message stack and re-render messages[1] off the manifest so
            # the brainstormer sees a live wind-down threshold. Same
            # chars/4 heuristic and soft cap _call_api uses for its
            # [PromptSize] log line, so the values match. No-op when the
            # manifest isn't provided (e.g. tests calling run_brainstormer
            # directly).
            if structural_mode and context_manifest is not None:
                live_chars = sum(len(m.get("content", "")) for m in messages)
                live_pct_cap = (live_chars / 4) / soft_cap * 100
                try:
                    context_manifest.set_prompt_size_status(live_pct_cap, soft_cap)
                    messages[1] = {
                        "role": "user",
                        "content": context_manifest.assemble_user_content(),
                    }
                except Exception as e:
                    print(f"⚠️  prompt-size refresh skipped (non-fatal): "
                          f"{type(e).__name__}: {e}")
                # Token-based self-throttle (§1g item 9). Hard force-flush if
                # the live prompt breaches the soft cap, so the cycle lands
                # cleanly via the forced-decision path below instead of
                # being truncated mid-thought. Otherwise, a one-time wind-down
                # nudge once past the soft threshold.
                if live_pct_cap >= 100.0:
                    print(f"⚠️  Structural cycle force-flush at step {step}: "
                          f"pct_cap={live_pct_cap:.0f}% breached the "
                          f"{soft_cap}-token soft cap.")
                    break
                if live_pct_cap >= STRUCTURAL_WINDDOWN_PCT and not winddown_nudged:
                    winddown_nudged = True
                    print(f"🔻 Structural wind-down nudge at step {step} "
                          f"(pct_cap={live_pct_cap:.0f}%).")
                    messages.append({
                        "role": "user",
                        "content": (
                            f"🔻 WIND DOWN: you are past {live_pct_cap:.0f}% of the "
                            f"{soft_cap:,}-token soft cap. Distill any un-acted thinking into the scratchpad, "
                            "ensure every child you created but did not finish decomposing "
                            "carries decomposition_status='needed', and emit action='decide' "
                            "with mode='structural_done' shortly."
                        ),
                    })

            raw_json = self._call_api(messages, BrainstormerAction)
            self.reasoning_history.append(self.last_reasoning)
            parsed = self._parse_response(raw_json, BrainstormerAction, messages)

            if parsed is None:
                print("⚠️  Brainstormer action parse failed.")
                return None, trajectory

            messages.append({"role": "assistant", "content": raw_json})
            trajectory += f"\n\n--- Step {step} ---\nThought: {parsed.thought_process}\nAction: {parsed.action}"

            # === DECIDE ===
            if parsed.action == "decide":
                decision_json = parsed.decision
                if not decision_json or not decision_json.strip():
                    print("⚠️  Brainstormer said 'decide' but decision field is empty.")
                    return None, trajectory

                try:
                    final_output = BrainstormerOutput.model_validate_json(
                        _sanitize_json_string(decision_json)
                    )
                    # F4 teeth (OPEN_ITEMS #24.2): a thin code decomposition
                    # is rejected IN-CYCLE while steps remain, so the model
                    # can enrich the contexts from what it already explored
                    # instead of handing a worker an under-specified task.
                    reject = self._f4_reject_message(final_output)
                    if reject is not None:
                        trajectory += "\nDecision rejected (F4 gate)."
                        messages.append({"role": "user", "content": reject})
                        continue
                    print(f"      [Brainstormer decided]: mode={final_output.mode}")
                    trajectory += f"\nDecision: {decision_json[:300]}"
                    return final_output, trajectory
                except Exception as e:
                    print(f"⚠️  Failed to parse brainstormer decision: {e}")
                    print(f"      Raw decision: {decision_json[:300]}")
                    messages.append({
                        "role": "user",
                        "content": f"Your decision field was not valid BrainstormerOutput JSON. Error: {e}\n"
                                   f"Please try again with action='decide' and valid JSON."
                    })
                    continue

            # === TOOL DISPATCH ===
            observation = self._dispatch_brainstormer_action(parsed, all_tools)
            trajectory += f"\n{observation[:500]}"
            messages.append({
                "role": "user",
                "content": f"Observation:\n{observation}\n\nContinue exploring or make your decision."
            })

        # Loop exit — force a decision. For normal cycles this is the
        # max_steps cap; for structural cycles it's the soft-cap force-flush
        # (logged above) or the safety step ceiling.
        if structural_mode:
            print(f"⚠️  Structural cycle ending at step {step}/{step_ceiling} "
                  f"(token-throttle / safety ceiling). Forcing final decision...")
            force_msg = (
                "Wind down now. Set action='decide' with mode='structural_done' and a "
                "terminal_status reflecting what you accomplished. Ensure every child you "
                "created but did not finish decomposing carries decomposition_status='needed'."
            )
        else:
            print(f"⚠️  Brainstormer hit step limit ({self.max_steps}). Forcing final decision...")
            force_msg = (
                "You have exhausted your steps. You MUST set action='decide' NOW. "
                "Produce a valid BrainstormerOutput JSON based on what you've gathered."
            )
        messages.append({"role": "user", "content": force_msg})
        try:
            messages = self._prune_brainstormer_messages(
                messages, structural=structural_mode)
            if structural_mode and context_manifest is not None:
                live_chars = sum(len(m.get("content", "")) for m in messages)
                live_pct_cap = (live_chars / 4) / soft_cap * 100
                try:
                    context_manifest.set_prompt_size_status(live_pct_cap, soft_cap)
                    messages[1] = {
                        "role": "user",
                        "content": context_manifest.assemble_user_content(),
                    }
                except Exception as e:
                    print(f"⚠️  prompt-size refresh skipped (non-fatal): "
                          f"{type(e).__name__}: {e}")
            raw_json = self._call_api(messages, BrainstormerAction)
            self.reasoning_history.append(self.last_reasoning)
            parsed = self._parse_response(raw_json, BrainstormerAction, messages)
            if parsed and parsed.action == "decide" and parsed.decision:
                final_output = BrainstormerOutput.model_validate_json(
                    _sanitize_json_string(parsed.decision)
                )
                # F4 teeth, forced-path leg (OPEN_ITEMS #24.2): a FORCED
                # thin code decomposition has no steps left to enrich, so
                # the choice is thin task vs. no task — and the 631401
                # evidence (thin tasks → 45% worker step-limit deaths,
                # duplicate decompositions) argues NO task BY DESIGN.
                # Returning None falls back to the caller's idle path.
                if self._f4_reject_message(final_output) is not None:
                    print("⛔ [F4_GATE] forced decomposition refused — thin "
                          "code subtask context with no steps left to "
                          "enrich; falling back to idle (no task is better "
                          "than a thin task).")
                    trajectory += ("\n\n--- Forced Decision REFUSED "
                                   "(F4 gate: thin code decomposition) ---")
                    return None, trajectory
                print(f"      [Brainstormer decided (forced)]: mode={final_output.mode}")
                trajectory += f"\n\n--- Forced Decision ---\n{parsed.decision[:300]}"
                return final_output, trajectory
        except Exception as e:
            print(f"⚠️  Forced decision failed: {e}")

        print(f"⚠️  Brainstormer could not produce a decision even when forced.")
        return None, trajectory

    def _f4_reject_message(self, final_output) -> Optional[str]:
        """F4 context gate (OPEN_ITEMS #24.2): grade a decomposition
        decision's code subtasks; return the in-cycle rejection message if
        the decision must be refused, None if it may proceed. Never raises
        (a grader bug must not be reported to the model as invalid JSON —
        this is called inside the decide branch's try). Warn mode logs the
        would-be rejection and lets the decision through; the handler's
        creation-time check remains as the backstop for non-brainstormer
        paths."""
        try:
            if getattr(final_output, "mode", None) != "decomposition":
                return None
            mode = f4_context_gate_mode()
            if mode == "off":
                return None
            thin = f4_thin_code_subtasks(final_output.subtasks)
            if not thin:
                return None
            detail = "; ".join(
                f"subtask {i + 1} '{(getattr(s, 'goal', '') or '')[:40]}' "
                f"has {c}/{F4_REQUIRED_ELEMENTS} (missing: {', '.join(m)})"
                for i, s, c, m in thin
            )
            if mode != "enforce":
                print(f"⚠️  [F4_GATE:warn] would reject decomposition: {detail}")
                return None
            print(f"⛔ [F4_GATE] decomposition rejected in-cycle: {detail}")
            return (
                f"⛔ DECOMPOSITION REJECTED (F4 context gate): {detail}. "
                f"Each code subtask's context must carry at least "
                f"{F4_REQUIRED_ELEMENTS} of: concrete file paths, code "
                f"snippets, findings, decisions, rejected approaches — it "
                f"is the ONLY thing that persists to the worker. Enrich the "
                f"thin contexts from what you explored this cycle and "
                f"decide again; if you have not explored enough to fill "
                f"them, gather more first or choose a different mode."
            )
        except Exception as e:
            print(f"⚠️  [F4_GATE] grader error (fail-open, non-fatal): "
                  f"{type(e).__name__}: {e}")
            return None

    def _dispatch_brainstormer_action(
        self,
        parsed: BrainstormerAction,
        tools: dict[str, Any],
    ) -> str:
        """Dispatch a brainstormer explore-phase action to the right tool."""

        action = parsed.action

        if action == "run_bash_readonly":
            command = parsed.bash_command or ""
            print(f"      [Exploring]: {command[:120]}")
            if "bash_readonly" in tools:
                return tools["bash_readonly"](command)
            return '{"returncode": 1, "output": "No bash_readonly tool available"}'

        elif action == "database_query":
            sql = parsed.sql_query or ""
            print(f"      [DB Query]: {sql[:120]}")
            if "database_query" in tools:
                return tools["database_query"](sql)
            return '{"error": "No database_query tool available"}'

        elif action == "matrix_send":
            msg = parsed.message or ""
            print(f"      [Matrix]: {msg[:120]}")
            if "matrix_send" in tools:
                return tools["matrix_send"](msg)
            return '{"error": "No matrix_send tool available"}'

        elif action == "recall":
            query = parsed.query or ""
            print(f"      [Recall]: {query[:120]}")
            if "recall" in tools:
                return tools["recall"](query)
            return '{"error": "No recall tool available"}'

        elif action == "forget":
            section = parsed.section_name or ""
            print(f"      [Forget]: {section}")
            if "forget" in tools:
                return tools["forget"](section)
            return '{"error": "No forget tool available"}'

        elif action == "pin":
            mem_id = parsed.memory_id or ""
            print(f"      [Pin]: {mem_id}")
            if "pin" in tools:
                return tools["pin"](mem_id)
            return '{"error": "No pin tool available"}'

        elif action == "unpin":
            mem_id = parsed.memory_id or ""
            print(f"      [Unpin]: {mem_id}")
            if "unpin" in tools:
                return tools["unpin"](mem_id)
            return '{"error": "No unpin tool available"}'

        elif action == "summarize_and_replace":
            section = parsed.section_name or ""
            print(f"      [Summarize]: {section}")
            if "summarize_and_replace" in tools:
                return tools["summarize_and_replace"](section)
            return '{"error": "No summarize_and_replace tool available"}'

        elif action == "scratchpad_write":
            text = parsed.scratchpad_text or ""
            print(f"      [Scratchpad write]: {len(text)} chars")
            if "scratchpad_write" in tools:
                return tools["scratchpad_write"](text)
            return '{"error": "No scratchpad_write tool available (no active goal?)"}'

        elif action == "scratchpad_append":
            text = parsed.scratchpad_text or ""
            print(f"      [Scratchpad append]: {len(text)} chars")
            if "scratchpad_append" in tools:
                return tools["scratchpad_append"](text)
            return '{"error": "No scratchpad_append tool available (no active goal?)"}'

        elif action == "trap_write":
            text = parsed.trap_text or ""
            print(f"      [Trap write]: {len(text)} chars")
            if "trap_write" in tools:
                return tools["trap_write"](text)
            return '{"error": "No trap_write tool available"}'

        elif action == "trap_query":
            q = parsed.trap_query or ""
            limit = parsed.trap_limit or 5
            print(f"      [Trap query]: {q[:120]} (limit {limit})")
            if "trap_query" in tools:
                result = tools["trap_query"](q, limit)
                return result if isinstance(result, str) else json.dumps(result)
            return '{"error": "No trap_query tool available"}'

        elif action == "search_jason_messages":
            q = parsed.query or ""
            print(f"      [SearchJason]: {q[:120]}")
            if "search_jason_messages" in tools:
                return tools["search_jason_messages"](q)
            return '{"error": "No search_jason_messages tool available"}'

        elif action == "read_jason_message":
            mid = parsed.message_id
            window = parsed.context_window if parsed.context_window is not None else 2
            print(f"      [ReadJason]: id={mid} window={window}")
            if mid is None:
                return '{"error": "read_jason_message requires message_id"}'
            if "read_jason_message" in tools:
                return tools["read_jason_message"](mid, window)
            return '{"error": "No read_jason_message tool available"}'

        elif action == "set_jason_timezone":
            tz = (parsed.timezone or "").strip()
            print(f"      [SetTimezone]: {tz}")
            if not tz:
                return '{"error": "set_jason_timezone requires timezone (an IANA name)"}'
            if "set_jason_timezone" in tools:
                return tools["set_jason_timezone"](tz)
            return '{"error": "No set_jason_timezone tool available"}'

        elif action == "get_current_time":
            print(f"      [GetCurrentTime]")
            if "get_current_time" in tools:
                return tools["get_current_time"]()
            return '{"error": "No get_current_time tool available"}'

        elif action == "set_availability":
            state = (parsed.availability or "").strip()
            until = (parsed.availability_until or "").strip() or None
            print(f"      [SetAvailability] {state}"
                  + (f" until={until}" if until else ""))
            if not state:
                return ('{"error": "set_availability requires availability '
                        "('available', 'unavailable', or 'default')\"}")
            if "set_availability" in tools:
                return tools["set_availability"](state, until)
            return '{"error": "No set_availability tool available"}'

        elif action == "read_pending_draft":
            print(f"      [ReadDraft]")
            if "read_pending_draft" in tools:
                return tools["read_pending_draft"]()
            return '{"error": "No read_pending_draft tool available"}'

        elif action == "rewrite_pending_draft":
            # draft_text=None (omitted) is an error, NOT a clear — an
            # accidental omission must never wipe a held report. Explicit
            # empty string is the deliberate clear.
            text = parsed.draft_text
            if text is None:
                label = "(missing draft_text)"
            elif not text.strip():
                label = "(clear)"
            else:
                label = f"{len(text)} chars"
            print(f"      [RewriteDraft]: {label}")
            if "rewrite_pending_draft" in tools:
                return tools["rewrite_pending_draft"](text)
            return '{"error": "No rewrite_pending_draft tool available"}'

        # --- Extended-deliberation tools (DELIBERATION_SPEC Part 2) ---
        # Base tools (installed every cycle); validation of ids, phases,
        # and delta kinds lives in the tool layer so the model gets a
        # correctable observation instead of a pydantic literal_error.

        elif action == "start_deliberation":
            title = parsed.deliberation_title or ""
            question = parsed.deliberation_question or ""
            print(f"      [StartDeliberation]: {title[:80]}")
            if "start_deliberation" in tools:
                return tools["start_deliberation"](title, question, parsed.goal_id)
            return '{"error": "No start_deliberation tool available"}'

        elif action == "journal_append":
            did = parsed.deliberation_id or ""
            content = parsed.journal_content or ""
            kind = parsed.journal_delta_kind or ""
            print(f"      [JournalAppend]: {did} kind={kind} "
                  f"{len(content)} chars")
            if not did:
                return '{"error": "journal_append requires deliberation_id"}'
            if "journal_append" in tools:
                return tools["journal_append"](
                    did, content, kind, parsed.journal_delta
                )
            return '{"error": "No journal_append tool available"}'

        elif action == "journal_read":
            did = parsed.deliberation_id or ""
            n = parsed.journal_last_n if parsed.journal_last_n is not None else 5
            print(f"      [JournalRead]: {did} last_n={n}")
            if not did:
                return '{"error": "journal_read requires deliberation_id"}'
            if "journal_read" in tools:
                return tools["journal_read"](did, n)
            return '{"error": "No journal_read tool available"}'

        elif action == "journal_search":
            q = parsed.query or ""
            print(f"      [JournalSearch]: {q[:120]}")
            if "journal_search" in tools:
                return tools["journal_search"](q, parsed.deliberation_id)
            return '{"error": "No journal_search tool available"}'

        elif action == "set_deliberation_phase":
            did = parsed.deliberation_id or ""
            phase = parsed.deliberation_phase or ""
            print(f"      [DeliberationPhase]: {did} -> {phase}")
            if not did:
                return '{"error": "set_deliberation_phase requires deliberation_id"}'
            if "set_deliberation_phase" in tools:
                return tools["set_deliberation_phase"](did, phase)
            return '{"error": "No set_deliberation_phase tool available"}'

        elif action == "conclude_deliberation":
            did = parsed.deliberation_id or ""
            report = parsed.deliberation_report or ""
            kr = parsed.kind_reclassification
            print(f"      [ConcludeDeliberation]: {did} "
                  f"report={len(report)} chars"
                  + (f" kind_reclassification={kr.goal_id}→{kr.to_kind}"
                     if kr is not None else ""))
            if not did:
                return '{"error": "conclude_deliberation requires deliberation_id"}'
            if "conclude_deliberation" in tools:
                if kr is not None:
                    return tools["conclude_deliberation"](did, report, kr)
                return tools["conclude_deliberation"](did, report)
            return '{"error": "No conclude_deliberation tool available"}'

        # --- Structural-mode mutation tools (§19 item 2 piece 2) ---
        # Each requires the tool to be installed by the runner; absent-tool
        # observations are the structural-mode gate (§1g item 7). DB methods
        # already exist; the tool callables wrap them with JSON-shape returns.

        elif action == "set_goal":
            desc = parsed.goal_description or ""
            priority = parsed.goal_priority if parsed.goal_priority is not None else 0
            edges = parsed.goal_edges or []
            print(f"      [SetGoal]: priority={priority} edges={len(edges)} "
                  f"kind={parsed.goal_kind} desc={desc[:80]}")
            if not desc.strip():
                return '{"error": "set_goal requires goal_description"}'
            if "set_goal" in tools:
                edge_dicts = [
                    {"to_goal": e.to_goal, "relation": e.relation} for e in edges
                ]
                return tools["set_goal"](desc, priority, edge_dicts,
                                         parsed.goal_kind,
                                         parsed.goal_done_condition)
            return '{"error": "No set_goal tool available (structural mode only)"}'

        elif action == "add_goal_edge":
            from_goal = parsed.goal_id or ""
            to_goal = parsed.to_goal or ""
            relation = parsed.relation or ""
            print(f"      [AddEdge]: {from_goal} --{relation}--> {to_goal}")
            if not from_goal or not to_goal or not relation:
                return ('{"error": "add_goal_edge requires goal_id (from), '
                        'to_goal, and relation"}')
            if "add_goal_edge" in tools:
                return tools["add_goal_edge"](from_goal, to_goal, relation)
            return '{"error": "No add_goal_edge tool available (structural mode only)"}'

        elif action == "set_decomposition_status":
            gid = parsed.goal_id or ""
            new_status = parsed.new_decomposition_status or ""
            print(f"      [SetDecompStatus]: {gid} -> {new_status}")
            if not gid or not new_status:
                return ('{"error": "set_decomposition_status requires goal_id '
                        'and new_decomposition_status"}')
            if "set_decomposition_status" in tools:
                return tools["set_decomposition_status"](gid, new_status)
            return ('{"error": "No set_decomposition_status tool available '
                    '(structural mode only)"}')

        elif action == "mark_goal_done":
            gid = parsed.goal_id or ""
            print(f"      [MarkGoalDone]: {gid}")
            if not gid:
                return '{"error": "mark_goal_done requires goal_id"}'
            if "mark_goal_done" in tools:
                return tools["mark_goal_done"](gid)
            return '{"error": "No mark_goal_done tool available (structural mode only)"}'

        elif action == "pause_goal":
            gid = parsed.goal_id or ""
            print(f"      [PauseGoal]: {gid}")
            if not gid:
                return '{"error": "pause_goal requires goal_id"}'
            if "pause_goal" in tools:
                return tools["pause_goal"](gid)
            return '{"error": "No pause_goal tool available (structural mode only)"}'

        elif action == "resume_goal":
            gid = parsed.goal_id or ""
            why = (parsed.resume_reason or "").strip()
            print(f"      [ResumeGoal]: {gid} — {why[:70]}")
            if not gid:
                return '{"error": "resume_goal requires goal_id"}'
            if not why:
                return ('{"error": "resume_goal requires reason — say why this '
                        'goal is worth spending cycles on now"}')
            if "resume_goal" in tools:
                return tools["resume_goal"](gid, why)
            return '{"error": "No resume_goal tool available (structural mode only)"}'

        elif action == "update_goal_priority":
            gid = parsed.goal_id or ""
            new_priority = parsed.goal_priority
            print(f"      [UpdateGoalPriority]: {gid} -> {new_priority}")
            if not gid or new_priority is None:
                return ('{"error": "update_goal_priority requires goal_id and '
                        'goal_priority"}')
            if "update_goal_priority" in tools:
                return tools["update_goal_priority"](gid, new_priority)
            return ('{"error": "No update_goal_priority tool available '
                    '(structural mode only)"}')

        # --- Stale-leaf confirmation ops (§54 candidate 1) ---
        # Installed only during a stale-leaf confirmation cycle.

        elif action == "confirm_task_dispatch":
            tid = parsed.task_id or ""
            print(f"      [ConfirmTaskDispatch]: {tid}")
            if not tid:
                return '{"error": "confirm_task_dispatch requires task_id"}'
            if "confirm_task_dispatch" in tools:
                return tools["confirm_task_dispatch"](tid)
            return ('{"error": "No confirm_task_dispatch tool available '
                    '(stale-leaf confirmation cycles only)"}')

        elif action == "retire_task":
            tid = parsed.task_id or ""
            reason = parsed.retire_reason or ""
            print(f"      [RetireTask]: {tid} ({reason[:60]})")
            if not tid or not reason.strip():
                return ('{"error": "retire_task requires task_id and '
                        'retire_reason"}')
            if "retire_task" in tools:
                return tools["retire_task"](tid, reason)
            return ('{"error": "No retire_task tool available '
                    '(stale-leaf confirmation cycles only)"}')

        elif action == "spawn_scouts":
            questions = parsed.scout_questions or []
            print(f"      [SpawnScouts]: {len(questions)} question(s)")
            if not questions:
                return '{"error": "spawn_scouts requires scout_questions (a non-empty list of strings)"}'
            if "spawn_scouts" in tools:
                return tools["spawn_scouts"](questions)
            return '{"error": "No spawn_scouts tool available"}'

        # --- Promote-and-confirm self-modification tools ---
        elif action == "request_promotion":
            path = parsed.promotion_target_path or ""
            reason = parsed.promotion_reason or ""
            print(f"      [RequestPromotion]: {path} — {reason[:80]}")
            if not path:
                return '{"error": "request_promotion requires promotion_target_path"}'
            if not reason.strip():
                return '{"error": "request_promotion requires promotion_reason (provenance)"}'
            if "request_promotion" in tools:
                return tools["request_promotion"](path, reason)
            return '{"error": "No request_promotion tool available"}'

        elif action == "confirm_change":
            cid = parsed.change_id or ""
            print(f"      [ConfirmChange]: {cid}")
            if not cid:
                return '{"error": "confirm_change requires change_id"}'
            if "confirm_change" in tools:
                return tools["confirm_change"](cid)
            return '{"error": "No confirm_change tool available"}'

        elif action == "restart_watchdog":
            print(f"      [RestartWatchdog]")
            if "restart_watchdog" in tools:
                return tools["restart_watchdog"]()
            return '{"error": "No restart_watchdog tool available"}'

        else:
            return f'{{"error": "Unknown action: {action}"}}'

    # -----------------------------------------------------------------
    # Knowledge-scout loop (Stage 1 sub-stage 1e)
    # -----------------------------------------------------------------

    # ~500 tokens at the chars/4 heuristic = 2000 chars. The parent absorbs
    # this once per scout per fanout; the cap is the bound on parent-side
    # context bloat (§16.3 — "per-scout output cap ~500 tokens; at fanout=5
    # the parent absorbs ≤2.5K of new context per dispatch").
    SCOUT_ANSWER_CHAR_CAP = 2000

    def run_knowledge_scout(
        self,
        question: str,
        scope_context: str = "",
    ) -> ScoutReport:
        """Dispatch this AgentRunner as a single knowledge scout.

        One question in, one ScoutReport out. The runner is configured for
        the `knowledge_scout` role; the loop runs up to `self.max_steps`
        steps (5 by default, per the YAML) and terminates on action='finish'
        with the answer payload.

        Failure modes (max_steps, parse error, exception) are caught and
        turned into a low-confidence ScoutReport with `failure_mode` set —
        the parent fanout aggregator gets a report no matter what so a
        single bad scout never crashes the fanout.

        Args:
            question: The question to answer. Becomes the user-turn content.
            scope_context: Optional small context blob (~1K tokens) the
                parent wants the scout to start from. The briefing budget
                for scope context is tight; longer blobs are sent through
                as-is and trimmed only by the message-pruning step.

        Returns:
            ScoutReport — always; never raises.
        """
        question = (question or "").strip()
        if not question:
            return ScoutReport(
                question="",
                answer_summary="(empty question dispatched; nothing to answer)",
                confidence="low",
                sources=[],
                steps_used=0,
                failure_mode="parse_error",
            )

        self.refresh_prompt()
        user_content_parts = [f"## Question\n\n{question}"]
        if scope_context and scope_context.strip():
            user_content_parts.append(f"## Scope context\n\n{scope_context.strip()}")
        user_content = "\n\n---\n\n".join(user_content_parts)

        messages = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": user_content},
        ]

        self.reasoning_history = []
        step = 0

        try:
            while step < self.max_steps:
                step += 1
                print(f"      [Scout Step {step}/{self.max_steps}]")

                self._beat(step)

                # Final-step nudge: at the last step we want a finish, not
                # another tool call that produces no answer.
                if step == self.max_steps:
                    messages.append({
                        "role": "user",
                        "content": "⚠️ FINAL STEP. You MUST set action='finish' now "
                                   "with answer_summary + confidence + sources. If you "
                                   "could not find what was asked, finish with "
                                   "confidence='low' and explain briefly."
                    })

                raw_json = self._call_api(messages, ScoutAction)
                self.reasoning_history.append(self.last_reasoning)
                parsed = self._parse_response(raw_json, ScoutAction, messages)

                if parsed is None:
                    return ScoutReport(
                        question=question,
                        answer_summary="(scout failed to produce valid JSON after retry)",
                        confidence="low",
                        sources=[],
                        steps_used=step,
                        failure_mode="parse_error",
                    )

                messages.append({"role": "assistant", "content": raw_json})

                if parsed.action == "finish":
                    answer = (parsed.answer_summary or "").strip()
                    if not answer:
                        return ScoutReport(
                            question=question,
                            answer_summary="(scout finished without an answer_summary)",
                            confidence="low",
                            sources=parsed.sources or [],
                            steps_used=step,
                            failure_mode="parse_error",
                        )
                    if len(answer) > self.SCOUT_ANSWER_CHAR_CAP:
                        answer = answer[: self.SCOUT_ANSWER_CHAR_CAP - 50] + \
                            "\n... [truncated at scout output cap]"
                    return ScoutReport(
                        question=question,
                        answer_summary=answer,
                        confidence=parsed.confidence or "low",
                        sources=parsed.sources or [],
                        steps_used=step,
                    )

                # Tool dispatch — narrow toolkit, missing-tool path returns
                # an error JSON the scout reads as an observation.
                if parsed.action == "run_bash_readonly":
                    cmd = parsed.bash_command or ""
                    print(f"      [Scout bash]: {cmd[:120]}")
                    if "bash_readonly" in self.tools:
                        observation = self.tools["bash_readonly"](cmd)
                    else:
                        observation = '{"error": "No bash_readonly tool available"}'
                elif parsed.action == "database_query":
                    sql = parsed.sql_query or ""
                    print(f"      [Scout SQL]: {sql[:120]}")
                    if "database_query" in self.tools:
                        observation = self.tools["database_query"](sql)
                    else:
                        observation = '{"error": "No database_query tool available"}'
                elif parsed.action == "recall":
                    q = parsed.query or ""
                    print(f"      [Scout recall]: {q[:120]}")
                    if "recall" in self.tools:
                        observation = self.tools["recall"](q)
                    else:
                        observation = '{"error": "No recall tool available"}'
                else:
                    observation = f'{{"error": "Unknown scout action: {parsed.action}"}}'

                messages.append({
                    "role": "user",
                    "content": f"Observation:\n{observation}\n\nWhat is your next action?"
                })

            # Loop ran out without a finish (the final-step nudge above
            # should have forced one). Return whatever we can salvage.
            return ScoutReport(
                question=question,
                answer_summary="(scout exhausted step budget without producing a finish)",
                confidence="low",
                sources=[],
                steps_used=step,
                failure_mode="max_steps",
            )

        except Exception as e:
            return ScoutReport(
                question=question,
                answer_summary=f"(scout raised {type(e).__name__}: {e})",
                confidence="low",
                sources=[],
                steps_used=step,
                failure_mode="exception",
            )

    # -----------------------------------------------------------------
    # Worker agentic loop (unchanged from v2.0)
    # -----------------------------------------------------------------

    def run_agentic(
        self,
        user_content: str,
        response_format: type[BaseModel],
        tool_dispatch: Optional[dict[str, str]] = None,
        note_poster: Optional[Callable] = None,
    ) -> tuple[BaseModel, str]:
        """
        Multi-step agentic loop. Used by worker.

        The agent produces structured JSON at each step. If the JSON includes
        a tool action (e.g., action='run_bash'), the corresponding tool is called
        and the observation is fed back as a user message.

        note_poster (worker_notes.make_note_poster) handles action='post_note'.
        It is per-run rather than a registered tool because a note is scoped
        to the task being run, and this runner is built once at boot. It
        receives every command executed so far with its returncode, which is
        what the note's evidence is checked against. None → post_note is
        answered "not available" and the run continues.
        """
        if tool_dispatch is None:
            tool_dispatch = {"run_bash": "bash"}

        self.refresh_prompt()
        messages = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": user_content},
        ]

        trajectory = ""
        # Commands actually run this invocation, with returncodes — the
        # ground truth a posted note's evidence is checked against.
        executed: list[dict] = []
        # Reset per-run reasoning history. Each step's reasoning gets
        # appended after the API call. Caller can read
        # self.reasoning_history after the run completes.
        self.reasoning_history = []
        step = 0

        while step < self.max_steps:
            step += 1
            print(f"      [{self.role.capitalize()} Step {step}/{self.max_steps}]")

            self._beat(step)

            if hasattr(response_format, '__fields__') and 'action' in response_format.__fields__:
                if step == self.max_steps - 1:
                    messages.append({
                        "role": "user",
                        "content": "⚠️ You have 1 step remaining. You MUST set action='finish' now "
                                   "with your deliverables, or action='stuck' if you cannot complete. "
                                   "Put all evidence from your previous steps into the 'deliverables' field."
                    })

            # Budgeted history pruning (ENGINEERING_PRACTICE §11 F1/F2).
            # This loop never pruned: at 30 steps and ~10K-char observations
            # the worst case sat just under GLM-5.3's served window, and the
            # step cap is now higher. A no-op until the history outgrows the
            # soft cap; LEVIATHAN_CONTEXT_SIZING=legacy turns it off.
            messages = self._prune_messages(messages)
            raw_json = self._call_api(messages, response_format)
            self.reasoning_history.append(self.last_reasoning)
            parsed = self._parse_response(raw_json, response_format, messages)

            if parsed is None:
                return self._make_stuck_output(
                    response_format, trajectory, "Failed to parse model output after retry."
                )

            messages.append({"role": "assistant", "content": raw_json})
            trajectory += f"\n\n--- Step {step} ---\n"

            if hasattr(parsed, 'action'):
                trajectory += f"Thought: {getattr(parsed, 'thought_process', '')}\nAction: {parsed.action}"

                if parsed.action in ("finish", "stuck"):
                    if hasattr(parsed, 'trajectory_summary'):
                        parsed.trajectory_summary = trajectory + f"\nSummary: {parsed.trajectory_summary or ''}"
                    return parsed, trajectory

                action_name = parsed.action
                tool_key = tool_dispatch.get(action_name)

                if action_name == "post_note":
                    if note_poster is not None:
                        observation = note_poster(parsed, list(executed))
                    else:
                        observation = json.dumps({
                            "error": "post_note is not available in this run."})
                    trajectory += (
                        f"\nNote ({getattr(parsed, 'note_kind', None)}, "
                        f"{getattr(parsed, 'evidence_kind', None)} "
                        f"{getattr(parsed, 'evidence_ref', None)!r}): "
                        f"{(getattr(parsed, 'note_content', None) or '')[:300]}"
                        f"\nObservation:\n{observation}"
                    )
                    messages.append({
                        "role": "user",
                        "content": f"Observation:\n{observation}\n\nWhat is your next action?"
                    })
                elif tool_key and tool_key in self.tools:
                    command = getattr(parsed, 'bash_command', None) or ""
                    print(f"      [Executing]: {command[:120]}")
                    observation = self.tools[tool_key](command)
                    executed.append({
                        "command": command,
                        "returncode": observation_returncode(observation),
                    })
                    trajectory += f"\nCommand: {command}\nObservation:\n{observation}"
                    messages.append({
                        "role": "user",
                        "content": f"Observation:\n{observation}\n\nWhat is your next action?"
                    })
                else:
                    valid = list(tool_dispatch.keys()) + ['finish', 'stuck']
                    if note_poster is not None:
                        valid.append('post_note')
                    messages.append({
                        "role": "user",
                        "content": f"Unknown action '{action_name}'. Use one of: {valid}"
                    })

            elif hasattr(parsed, 'mode'):
                trajectory += f"Mode: {parsed.mode}"
                return parsed, trajectory

            else:
                return parsed, trajectory

        return self._make_stuck_output(
            response_format, trajectory, f"Hit max steps limit ({self.max_steps})."
        )

    # -----------------------------------------------------------------
    # API / parsing / error recovery (unchanged from v2.0)
    # -----------------------------------------------------------------

    def _call_api(self, messages: list[dict], response_format: type[BaseModel]) -> str:
        # Prompt-size instrumentation. Tagged [PromptSize] for grep/parse —
        # the substrate for a quality-vs-context curve built from live
        # cycles (briefing §16.2). Token estimate is the standard chars/4
        # heuristic; exact tokenization isn't worth the cost here. The soft
        # cap was a fixed 80K (§16.2, logged as pct_80k); it is now
        # prompt_soft_cap_tokens() for this runner's model, logged as
        # pct_cap with the cap beside it (ENGINEERING_PRACTICE §11 F4).
        prompt_chars = sum(len(m.get("content", "")) for m in messages)
        est_tokens = prompt_chars // 4
        soft_cap = prompt_soft_cap_tokens(self.model)
        pct_cap = (est_tokens / soft_cap) * 100
        print(
            f"      [API Call] {self.role} | model={self.model} | "
            f"[PromptSize] chars={prompt_chars} est_tokens={est_tokens} "
            f"pct_cap={pct_cap:.1f}% soft_cap={soft_cap} msgs={len(messages)}"
        )
        # Track the cycle's peak prompt size for cycle_summary.
        # cycle_metrics is initialized in __init__ and reset by
        # run_brainstormer; this update is safe in all roles even though
        # the field is read mostly for brainstormer cycles.
        try:
            if pct_cap > self.cycle_metrics.get("max_pct_cap", 0.0):
                self.cycle_metrics["max_pct_cap"] = pct_cap
        except Exception:
            pass

        # Reset per-call reasoning capture; will be populated below.
        self.last_reasoning = ""

        # 1d rate-aware pacing (briefing §5.7 / audit H.5) + ARC's per-model
        # concurrency limits (docs, 2026-09 — they were one per-user 10
        # before). Every role pays through one global limiter. request_slot()
        # first takes this model's slots, then paces the request start
        # against the per-minute burst ceiling (the job-537173 429 failure),
        # and holds the slots for the request's full duration — for
        # streaming calls that includes consuming the stream, which is why
        # the with-block wraps the whole call. Waits are logged inside the
        # limiter.
        with get_rate_limiter().request_slot(label=self.role, model=self.model):
            if self.stream:
                return self._call_api_streaming(messages, response_format)
            return self._call_api_nonstreaming(messages, response_format)

    def _call_api_nonstreaming(
        self, messages: list[dict], response_format: type[BaseModel]
    ) -> str:
        import time as _time

        try:
            t0 = _time.time()
            print(f"      [API Call] Trying beta.parse...")
            response = self.client.beta.chat.completions.parse(
                model=self.model,
                messages=messages,
                response_format=response_format,
                temperature=self.temperature,
                max_tokens=MAX_NONSTREAMING_TOKENS,
                extra_body=self.extra_body or None,
            )
            elapsed = _time.time() - t0
            content = response.choices[0].message.content
            # Capture reasoning trace if the model exposed it.
            msg = response.choices[0].message
            self.last_reasoning = (
                getattr(msg, "reasoning", None)
                or getattr(msg, "reasoning_content", None)
                or ""
            )
            print(f"      [API Call] beta.parse succeeded in {elapsed:.1f}s "
                  f"({len(content)} chars response, "
                  f"{len(self.last_reasoning)} chars reasoning)")
            return content

        except Exception as e:
            print(f"      [API Call] beta.parse failed: {type(e).__name__}: {str(e)[:200]}")
            schema_str = json.dumps(response_format.model_json_schema(), indent=2)
            augmented_messages = messages.copy()
            augmented_messages.append({
                "role": "system",
                "content": f"\n\nYou MUST return raw JSON matching this schema:\n{schema_str}"
            })

            try:
                t0 = _time.time()
                print(f"      [API Call] Trying fallback json_object mode...")
                response = self.client.chat.completions.create(
                    model=self.model,
                    messages=augmented_messages,
                    # response_format={"type": "json_object"},
                    temperature=self.temperature,
                    max_tokens=MAX_NONSTREAMING_TOKENS,
                    extra_body=self.extra_body or None,
                )
                elapsed = _time.time() - t0
                content = response.choices[0].message.content
                msg = response.choices[0].message
                self.last_reasoning = (
                    getattr(msg, "reasoning", None)
                    or getattr(msg, "reasoning_content", None)
                    or ""
                )
                print(f"      [API Call] Fallback succeeded in {elapsed:.1f}s "
                      f"({len(content)} chars response, "
                      f"{len(self.last_reasoning)} chars reasoning)")
                return content
            except Exception as fallback_e:
                print(f"      [API Call] Fallback also failed: {type(fallback_e).__name__}: {str(fallback_e)[:200]}")
                raise

    def _call_api_streaming(self, messages: list[dict], response_format: type[BaseModel]) -> str:
        """Streaming path. Used when self.stream=True. Skips beta.parse
        (can't stream structured output cleanly via OpenAI SDK), uses
        json_object mode with stream=True and accumulates chunks."""
        import time as _time

        schema_str = json.dumps(response_format.model_json_schema(), indent=2)
        augmented = messages + [{
            "role": "system",
            "content": (
                "You MUST return raw JSON matching this schema. No other "
                f"text, no code fences.\n\n{schema_str}"
            ),
        }]

        # An empty-content response is retried ONCE here rather than thrown
        # straight to the cycle loop. Observed 2026-08-21 on the Kimi-K3
        # lineup: ~15% of brainstormer calls in the post-trim state
        # (msgs=13) close the stream having emitted only reasoning tokens
        # and zero content. That is a per-CALL fault, and letting it kill a
        # whole cycle — decomposition progress, tool results and all — is a
        # wildly disproportionate response to one bad turn. One in-place
        # retry drops the effective rate to ~2%. The rejected alternative
        # was raising MAX_CONSECUTIVE_ERRORS, which only buys time and hides
        # the signal.
        for attempt in (1, 2):
            content, reasoning, chunks_received, finish, elapsed = \
                self._stream_once(augmented)
            self.last_reasoning = reasoning
            print(
                f"      [API Call] streaming complete in {elapsed:.1f}s "
                f"({chunks_received} chunks, {len(content)} chars content, "
                f"{len(reasoning)} chars reasoning, "
                f"finish_reason={finish!r})"
            )
            if content.strip():
                return content
            if attempt == 1:
                if elapsed >= 1200.0:
                    print(
                        f"      [API Call] \u26a0\ufe0f  EMPTY content "
                        f"(hit {elapsed:.1f}s ceiling) \u2014 skipping retry to avoid 40m runaway"
                    )
                    break

                print(
                    f"      [API Call] ⚠️  EMPTY content "
                    f"(finish_reason={finish!r}, {len(reasoning)} chars "
                    f"reasoning) — retrying once before failing the cycle"
                )
                continue
            raise RuntimeError(
                f"Streaming response was empty after {elapsed:.1f}s — "
                f"{chunks_received} chunks received, "
                f"finish_reason={finish!r}, {len(reasoning)} chars "
                f"reasoning. Retried once; both attempts empty."
            )

    def _stream_once(self, augmented: list[dict]):
        """One streaming round-trip. Returns
        (content, reasoning, chunks, finish_reason, elapsed).

        `finish_reason` is captured because its absence is what made the
        2026-08-21 empty-stream fault so slow to diagnose: the old code
        discarded it, so the log could not distinguish "model hit its token
        budget mid-reasoning" (finish_reason='length' — raise the budget)
        from "model stopped cleanly having emitted nothing"
        (finish_reason='stop' — a prompt/state problem). Keep it in both the
        completion line and the exception.
        """
        import time as _time

        t0 = _time.time()
        print(f"      [API Call] Streaming (json_object mode, stream=True)...")
        stream = self.client.chat.completions.create(
            model=self.model,
            messages=augmented,
            # response_format={"type": "json_object"},
            temperature=self.temperature,
            extra_body=self.extra_body or None,
            stream=True,
        )

        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        # Index-keyed buffer for streaming tool_calls. Since pipeline v2.3
        # the model often streams its tool call in delta.tool_calls with an
        # EMPTY content body; discarding these chunks made the response read
        # as empty and killed the cycle after the in-place retry. Accumulate
        # them so an empty-content stream can be salvaged below.
        tool_calls_buf: dict[int, dict] = {}
        chunks_received = 0
        finish_reason = None
        last_heartbeat = t0
        HEARTBEAT_INTERVAL = 30.0

        for chunk in stream:
            chunks_received += 1
            now = _time.time()
            if now - last_heartbeat >= HEARTBEAT_INTERVAL:
                total = len("".join(content_parts))
                reasoning_total = len("".join(reasoning_parts))
                print(
                    f"      [API Call] streaming... {now - t0:.0f}s elapsed, "
                    f"{chunks_received} chunks, {total} chars content, "
                    f"{reasoning_total} chars reasoning"
                )
                last_heartbeat = now
            if not chunk.choices:
                continue
            choice = chunk.choices[0]
            if getattr(choice, "finish_reason", None):
                finish_reason = choice.finish_reason
            delta = choice.delta
            if getattr(delta, "content", None):
                content_parts.append(delta.content)
            # vLLM streams reasoning tokens via delta.reasoning_content
            # for Kimi/Qwen reasoning models. OpenAI o-series uses
            # delta.reasoning. Capture either if present.
            r = getattr(delta, "reasoning_content", None) \
                or getattr(delta, "reasoning", None)
            if r:
                reasoning_parts.append(r)
            # Accumulate streaming tool calls (arguments arrive as string
            # fragments across chunks and must be concatenated).
            for tc in (getattr(delta, "tool_calls", None) or []):
                idx = getattr(tc, "index", 0)
                entry = tool_calls_buf.setdefault(
                    idx, {"id": "", "name": "", "arguments": ""}
                )
                if getattr(tc, "id", None):
                    entry["id"] = tc.id
                fn = getattr(tc, "function", None)
                if fn is not None:
                    if getattr(fn, "name", None):
                        entry["name"] = fn.name
                    if getattr(fn, "arguments", None):
                        entry["arguments"] += fn.arguments

        content_str = "".join(content_parts)
        if not content_str.strip() and tool_calls_buf:
            # Salvage: the model streamed a tool call with an empty content
            # body. Synthesize the action JSON from the lowest-index tool
            # call so the cycle can proceed instead of dying on
            # 'Streaming response was empty'.
            entry = tool_calls_buf[min(tool_calls_buf)]
            try:
                args = json.loads(entry["arguments"] or "{}")
            except Exception:
                args = None
            if isinstance(args, dict):
                # Minimal defensive alias map for argument keys.
                for alias, canonical in (
                    ("command", "bash_command"),
                    ("sql", "sql_query"),
                    ("text", "message"),
                ):
                    if alias in args and canonical not in args:
                        args[canonical] = args.pop(alias)
                synthetic = {"action": entry["name"], **args}
                print(
                    f"      [API Call] salvaged tool_call "
                    f"{entry['name']} from empty-content stream"
                )
                content_str = json.dumps(synthetic)
            # Malformed arguments: fall through and return the empty content
            # exactly as before; the retry/raise path in _call_api_streaming
            # handles it.

        return (content_str, "".join(reasoning_parts),
                chunks_received, finish_reason, _time.time() - t0)

    @staticmethod
    def _coerce_mode_as_action(raw_json: str) -> Optional[str]:
        """§57 cheap-fix: the model occasionally emits a BrainstormerOutput
        *mode* as the step's *action* (observed: action='idle_ack') — a
        layer confusion, not a content error, that used to burn a full
        format-recovery API round-trip. For the two terminal no-payload
        modes, rewrite to the equivalent action='decide' envelope. Anything
        else keeps failing into the recovery path so real errors stay
        visible."""
        try:
            obj = json.loads(_sanitize_json_string(raw_json))
        except Exception:
            return None
        if not isinstance(obj, dict):
            return None
        mode = obj.get("action")
        if mode not in ("idle_ack", "structural_done"):
            return None
        decision = {"mode": mode}
        for carry in ("conversational_reply", "message_to_jason"):
            if isinstance(obj.get(carry), str):
                decision[carry] = obj[carry]
        coerced = {
            "thought_process": obj.get("thought_process") or
            f"(coerced: model emitted mode '{mode}' as an action)",
            "action": "decide",
            "decision": json.dumps(decision),
        }
        return json.dumps(coerced)

    def _parse_response(
        self,
        raw_json: str,
        response_format: type[BaseModel],
        messages: list[dict],
    ) -> Optional[BaseModel]:
        try:
            return response_format.model_validate_json(_sanitize_json_string(raw_json))
        except Exception as first_error:
            print(f"      [Format Error]: {first_error}")

            if response_format is BrainstormerAction:
                salvaged = self._coerce_mode_as_action(raw_json)
                if salvaged is not None:
                    try:
                        result = response_format.model_validate_json(salvaged)
                        print("      [Format Coercion]: mode-as-action "
                              "rewritten to decide envelope (no API retry)")
                        return result
                    except Exception:
                        pass

            recovery_msg = FORMAT_ERROR_TEMPLATE.format(
                error=str(first_error),
                schema=json.dumps(response_format.model_json_schema(), indent=2),
            )
            recovery_messages = messages + [
                {"role": "assistant", "content": raw_json},
                {"role": "user", "content": recovery_msg},
            ]

            try:
                retry_json = self._call_api(recovery_messages, response_format)
                return response_format.model_validate_json(_sanitize_json_string(retry_json))
            except Exception as retry_error:
                print(f"      [Format Recovery Failed]: {retry_error}")
                return None

    @staticmethod
    def _make_stuck_output(
        response_format: type[BaseModel],
        trajectory: str,
        reason: str,
    ) -> tuple[BaseModel, str]:
        if response_format == WorkerAction:
            deliverables_from_trajectory = trajectory[-3000:] if len(trajectory) > 3000 else trajectory
            return WorkerAction(
                thought_process=reason,
                action="stuck",
                bash_command=None,
                deliverables=f"(Worker hit step limit. Partial trajectory follows)\n{deliverables_from_trajectory}",
                trajectory_summary=trajectory + f"\n\nError: {reason}",
            ), trajectory

        raise RuntimeError(f"Agent stuck with unhandled response format: {response_format}")
