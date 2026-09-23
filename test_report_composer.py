"""Tests for the Locutus report-narrative composer (LOCUTUS_SPEC §4.7,
Phase 3 continuation — the first real caller of the
report_digest.compose_narrative seam).

Deterministic + offline: the model call is exercised through an injected
fake client (no network, no API key). Covers the composer call shape
(system/user messages, model resolution, temperature/max_tokens), fence
stripping, the §57 altitude self-censor, lazy client construction + caching,
the rate-limiter slot, the compose_narrative fallback contract (exception /
empty → deterministic), the narrative length cap, and the run_cognitive/CLI
wiring. Run: python3 test_report_composer.py
"""
import contextlib
import os
from types import SimpleNamespace

import agents
import locutus
import rate_limiter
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


@contextlib.contextmanager
def env(**kv):
    """Set env vars for the block; a value of None UNSETS the var."""
    old = {k: os.environ.get(k) for k in kv}
    for k, v in kv.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = str(v)
    try:
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class FakeClient:
    """Just enough of the OpenAI client surface for the composer."""

    def __init__(self, content="", exc=None):
        self.content = content
        self.exc = exc
        self.calls = []
        outer = self

        class _Completions:
            def create(self, **kw):
                outer.calls.append(kw)
                if outer.exc:
                    raise outer.exc
                msg = SimpleNamespace(content=outer.content,
                                      reasoning_content="internal chain")
                return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

        self.chat = SimpleNamespace(completions=_Completions())


def _digest(**over):
    d = {
        "period_days": 3,
        "generated_at": "2026-08-12 00:00 UTC",
        "since": "2026-08-09 00:00:00",
        "counts": {"decisions": 1, "done": 2, "failed": 0,
                   "goals_touched": 1, "goals_new": 0, "commits": 3},
        "deliberations": [{"title": "Pick the next build"}],
        "tasks_done": [{"goal": "Ship the thing"}],
        "tasks_failed": [],
        "goals": [],
        "new_goals": [],
        "commits": [],
        "message_counts": {"jason": 2, "system": 5},
    }
    d.update(over)
    return d


def test_composer_call_shape():
    print("composer call shape:")
    fc = FakeClient(content="  Two solid paragraphs of progress.  ")
    composer = locutus.make_report_composer(client=fc, model="test-model")
    out = composer("PROMPT SENTINEL")
    check("returns the model text, stripped",
          out == "Two solid paragraphs of progress.")
    check("exactly one API call", len(fc.calls) == 1)
    kw = fc.calls[0]
    check("explicit model override wins", kw["model"] == "test-model")
    msgs = kw["messages"]
    check("system prompt names Locutus + grounding",
          msgs[0]["role"] == "system" and "Locutus" in msgs[0]["content"]
          and "invent nothing" in msgs[0]["content"])
    check("seam prompt is the user turn",
          msgs[1]["role"] == "user" and msgs[1]["content"] == "PROMPT SENTINEL")
    check("non-thinking temperature 0.6", kw["temperature"] == 0.6)
    check("max_tokens default 800", kw["max_tokens"] == 800)
    with env(LOCUTUS_COMPOSER_MAX_TOKENS="123"):
        composer("again")
    check("max_tokens env override read per-call",
          fc.calls[1]["max_tokens"] == 123)
    check("reasoning_content never leaks into the narrative",
          "internal chain" not in out)


def test_model_resolution():
    print("model resolution (agents family/tier table):")
    # The composer shapes short prose over an already-deterministic digest,
    # so it takes the family's "light" tier rather than a literal model id —
    # ARC retired Kimi-K2.6 and then Kimi-K3/GLM-5.2, and hardcoding ids
    # here is how they rotted (see the family table in agents.py).
    check("locutus is on the light tier",
          agents._ROLE_TIERS.get("locutus") == "light")
    fc = FakeClient(content="Prose.")
    with env(MINI_VT_MODEL_LOCUTUS=None, LEVIATHAN_MODEL_FAMILY=None):
        expected = agents._MODEL_FAMILIES[agents.DEFAULT_MODEL_FAMILY]["light"]
        locutus.make_report_composer(client=fc)("p")
        check("resolves through get_model_name('locutus')",
              fc.calls[-1]["model"] == expected)
        check("and that id is one ARC actually serves",
              expected in agents._KNOWN_MODEL_IDS)
    with env(MINI_VT_MODEL_LOCUTUS=None, LEVIATHAN_MODEL_FAMILY="DeepSeek-V4.1-Flash"):
        locutus.make_report_composer(client=fc)("p")
        check("follows a family switch",
              fc.calls[-1]["model"] == "DeepSeek-V4.1-Flash-thinking-low")
    with env(MINI_VT_MODEL_LOCUTUS="Custom-Model"):
        locutus.make_report_composer(client=fc)("p")
        check("MINI_VT_MODEL_LOCUTUS env override wins",
              fc.calls[-1]["model"] == "Custom-Model")


def test_fence_stripping():
    print("markdown fence stripping:")
    fenced = "```markdown\nA clean summary.\n\nSecond paragraph.\n```"
    fc = FakeClient(content=fenced)
    out = locutus.make_report_composer(client=fc)("p")
    check("fenced output unwrapped",
          out == "A clean summary.\n\nSecond paragraph.")
    fc2 = FakeClient(content="```\nBare fence.\n```")
    check("language-less fence unwrapped",
          locutus.make_report_composer(client=fc2)("p") == "Bare fence.")
    fc3 = FakeClient(content="No fences here.\n\n```code inline```\nmore")
    check("interior fences left alone",
          "```code inline```" in locutus.make_report_composer(client=fc3)("p"))


def test_altitude_self_censor():
    print("§57 altitude self-censor:")
    housekeeping = ("Ran the post-mortem after two reactivation attempts and "
                    "cleared the drift flags on the stalled subtree.")
    fc = FakeClient(content=housekeeping)
    out = locutus.make_report_composer(client=fc)("p")
    check("≥2 housekeeping categories → narrative discarded", out == "")
    one_marker = ("This period we finished the decomposition of the report "
                  "work and shipped both halves.")
    check("classifier sees exactly one category in the 1-marker text",
          len(locutus._housekeeping_markers(one_marker)) == 1)
    fc2 = FakeClient(content=one_marker)
    check("a single marker does not censor",
          locutus.make_report_composer(client=fc2)("p") == one_marker)
    d = _digest()
    det = R.compose_narrative(d)
    check("censored narrative → deterministic lead in the seam",
          R.compose_narrative(d, composer=locutus.make_report_composer(
              client=FakeClient(content=housekeeping))) == det)


def test_fallback_contract():
    print("compose_narrative fallback contract:")
    d = _digest()
    det = R.compose_narrative(d)
    check("deterministic lead mentions the window",
          det.startswith("Over the last 3 days"))
    boom = locutus.make_report_composer(client=FakeClient(
        exc=RuntimeError("api down")))
    check("composer exception → deterministic",
          R.compose_narrative(d, composer=boom) == det)
    empty = locutus.make_report_composer(client=FakeClient(content=""))
    check("empty completion → deterministic",
          R.compose_narrative(d, composer=empty) == det)
    none_content = locutus.make_report_composer(client=FakeClient(content=None))
    check("None completion → deterministic",
          R.compose_narrative(d, composer=none_content) == det)
    good = locutus.make_report_composer(client=FakeClient(
        content="Real prose about the window's outcomes."))
    check("good completion rides through the seam",
          R.compose_narrative(d, composer=good)
          == "Real prose about the window's outcomes.")


def test_lazy_client_and_missing_key():
    print("lazy client construction:")
    with env(MINI_VT_API_KEY=None):
        composer = locutus.make_report_composer()
        check("construction never touches the API (no raise without key)",
              callable(composer))
        d = _digest()
        det = R.compose_narrative(d)
        check("missing key at call time → deterministic via the seam",
              R.compose_narrative(d, composer=composer) == det)

    counts = {"n": 0}
    fc = FakeClient(content="Cached-client prose.")
    orig = agents.get_api_client

    def counting_factory():
        counts["n"] += 1
        return fc

    agents.get_api_client = counting_factory
    try:
        composer = locutus.make_report_composer()
        composer("one")
        composer("two")
    finally:
        agents.get_api_client = orig
    check("client built lazily on first call and cached", counts["n"] == 1)
    check("both calls went through the cached client", len(fc.calls) == 2)


def test_rate_limiter_slot():
    print("global rate limiter:")
    recorded = []

    class FakeLimiter:
        @contextlib.contextmanager
        def request_slot(self, label="", model=None):
            recorded.append(label)
            yield

    orig = rate_limiter.get_rate_limiter
    rate_limiter.get_rate_limiter = lambda: FakeLimiter()
    try:
        locutus.make_report_composer(client=FakeClient(content="x" * 50))("p")
    finally:
        rate_limiter.get_rate_limiter = orig
    check("compose call holds a limiter slot labeled locutus_report",
          recorded == ["locutus_report"])


def test_narrative_cap():
    print("narrative length cap:")
    d = _digest()
    para = "A paragraph of real report prose that says things. "
    long_text = "\n\n".join([para * 4] * 30)  # far past the default cap
    capped = R.compose_narrative(
        d, composer=locutus.make_report_composer(
            client=FakeClient(content=long_text)))
    check("default cap bounds the narrative", len(capped) <= 2400)
    check("cap cuts at a paragraph boundary",
          capped.endswith(para.strip()) and not capped.endswith("…"))
    with env(LEVIATHAN_REPORT_NARRATIVE_CAP="100"):
        unbroken = "x" * 300  # no paragraph boundary to cut at
        hard = R.compose_narrative(
            d, composer=locutus.make_report_composer(
                client=FakeClient(content=unbroken)))
        check("boundary-less overflow hard-truncates with ellipsis",
              len(hard) <= 105 and hard.endswith("…"))
    short = "Fits fine."
    check("under-cap narrative untouched",
          R.compose_narrative(d, composer=locutus.make_report_composer(
              client=FakeClient(content=short))) == short)


def test_wiring():
    print("call-site wiring:")
    with open("run_cognitive.py") as f:
        rc = f.read()
    check("idle-loop cadence passes the Locutus composer",
          "composer=locutus.make_report_composer()" in rc)
    with open("report_digest.py") as f:
        rd = f.read()
    check("CLI exposes --compose", '"--compose"' in rd)
    check("CLI builds the composer from locutus",
          "locutus.make_report_composer()" in rd)


if __name__ == "__main__":
    test_composer_call_shape()
    test_model_resolution()
    test_fence_stripping()
    test_altitude_self_censor()
    test_fallback_contract()
    test_lazy_client_and_missing_key()
    test_rate_limiter_slot()
    test_narrative_cap()
    test_wiring()
    print(f"\n{_passed} passed, {_failed} failed")
    raise SystemExit(1 if _failed else 0)
