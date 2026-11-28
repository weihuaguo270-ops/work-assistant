"""call_llm pre-request prepare — offline mocks, no live providers."""
from __future__ import annotations

from react_agent import react_loop as rl
from react_agent.context import CONTEXT, ContextBudgetExceeded


def test_call_llm_main_runs_prepare_before_raw(monkeypatch):
    calls = {"prepare": 0, "raw": 0}

    def fake_prepare(messages, *, tool_defs=None, llm_call=None, raise_on_overflow=True):
        calls["prepare"] += 1
        return list(messages), {
            "occurred": False,
            "strategy": "truncate",
            "estimated_before": 10,
            "estimated_after": 10,
            "messages_removed": 0,
            "approximate": True,
        }

    def fake_raw(messages, **kwargs):
        calls["raw"] += 1
        assert calls["prepare"] >= 1
        return {"role": "assistant", "content": "ok"}

    monkeypatch.setattr(CONTEXT, "prepare_for_request", fake_prepare)
    monkeypatch.setattr(rl, "_call_llm_raw", fake_raw)

    out = rl.call_llm(
        [{"role": "user", "content": "hi"}],
        tool_defs=[],
        purpose="main",
        prepare=True,
    )
    assert out["content"] == "ok"
    assert calls["prepare"] == 1
    assert calls["raw"] == 1


def test_call_llm_compress_skips_prepare(monkeypatch):
    calls = {"prepare": 0, "raw": 0}

    def fake_prepare(*args, **kwargs):
        calls["prepare"] += 1
        return [], {}

    def fake_raw(messages, **kwargs):
        calls["raw"] += 1
        return {"role": "assistant", "content": "summary"}

    monkeypatch.setattr(CONTEXT, "prepare_for_request", fake_prepare)
    monkeypatch.setattr(rl, "_call_llm_raw", fake_raw)

    out = rl.call_llm(
        [{"role": "user", "content": "compress"}],
        tool_defs=[],
        purpose="context_compress",
        prepare=False,
    )
    assert out["content"] == "summary"
    assert calls["prepare"] == 0
    assert calls["raw"] == 1


def test_call_llm_overflow_propagates(monkeypatch):
    def boom(*args, **kwargs):
        raise ContextBudgetExceeded("over", stats={"still_over_budget": True})

    monkeypatch.setattr(CONTEXT, "prepare_for_request", boom)
    monkeypatch.setattr(
        rl,
        "_call_llm_raw",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not call")),
    )
    try:
        rl.call_llm(
            [{"role": "user", "content": "x" * 100}],
            tool_defs=[],
            purpose="main",
            prepare=True,
        )
        assert False, "expected ContextBudgetExceeded"
    except ContextBudgetExceeded as exc:
        assert exc.stats.get("still_over_budget") is True


def test_personal_scope_disables_silent_entry_trim():
    long_hist = [
        {"role": "user", "content": f"q{i} " + ("y" * 2000)} for i in range(20)
    ]
    cleaned, stats = rl.normalize_chat_history_reported(
        long_hist, max_messages=0, max_chars=0
    )
    assert stats["occurred"] is False
    assert len(cleaned) == 20

    trimmed, trim_stats = rl.normalize_chat_history_reported(
        long_hist, max_messages=12, max_chars=12_000
    )
    assert trim_stats["occurred"] is True
    assert len(trimmed) < 20
