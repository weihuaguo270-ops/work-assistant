"""Mock multi-step usage: turn totals vs last-main prompt occupancy."""
from __future__ import annotations

from react_agent.llm import (
    begin_llm_turn_metrics,
    note_context_prepare,
    reset_llm_call_purpose,
    reset_llm_call_step,
    reset_llm_turn_metrics,
    set_llm_call_purpose,
    set_llm_call_step,
    snapshot_llm_turn_metrics,
)
from react_agent.llm import _accumulate_turn_usage  # noqa: PLC2701 — test seam


def test_multi_step_usage_separates_turn_total_from_last_main():
    tokens = begin_llm_turn_metrics()
    try:
        # Step 1 main
        p1 = set_llm_call_purpose("main")
        s1 = set_llm_call_step(1)
        try:
            _accumulate_turn_usage(
                {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}
            )
        finally:
            reset_llm_call_step(s1)
            reset_llm_call_purpose(p1)

        # Compress helper must not overwrite last_main
        pc = set_llm_call_purpose("context_compress")
        try:
            _accumulate_turn_usage(
                {"prompt_tokens": 50, "completion_tokens": 10, "total_tokens": 60}
            )
        finally:
            reset_llm_call_purpose(pc)

        # Step 2 main (tool continuation) — last main becomes this prompt
        p2 = set_llm_call_purpose("main")
        s2 = set_llm_call_step(2)
        try:
            _accumulate_turn_usage(
                {"prompt_tokens": 180, "completion_tokens": 30, "total_tokens": 210}
            )
        finally:
            reset_llm_call_step(s2)
            reset_llm_call_purpose(p2)

        # Finalize main
        p3 = set_llm_call_purpose("main")
        s3 = set_llm_call_step(3)
        try:
            _accumulate_turn_usage(
                {"prompt_tokens": 200, "completion_tokens": 40, "total_tokens": 240}
            )
        finally:
            reset_llm_call_step(s3)
            reset_llm_call_purpose(p3)

        note_context_prepare(
            {
                "occurred": True,
                "strategy": "truncate",
                "estimated_before": 500,
                "estimated_after": 220,
                "messages_removed": 4,
                "approximate": True,
            }
        )
        snap = snapshot_llm_turn_metrics()
    finally:
        reset_llm_turn_metrics(tokens)

    assert snap["usage_turn"]["total_tokens"] == 120 + 60 + 210 + 240
    assert snap["usage_turn"]["prompt_tokens"] == 100 + 50 + 180 + 200
    # Last *main* prompt only — not cumulative, not compress, not completion.
    assert snap["usage_last_main"]["prompt_tokens"] == 200
    assert snap["usage_last_main"]["step"] == 3
    assert snap["usage_last_main"]["purpose"] == "main"
    assert snap["context_compression"]["occurred"] is True
    assert snap["context_compression"]["estimated_after"] == 220
    # Occupancy must not equal turn total.
    assert snap["usage_last_main"]["prompt_tokens"] != snap["usage_turn"]["total_tokens"]


def test_missing_provider_usage_stays_absent():
    tokens = begin_llm_turn_metrics()
    try:
        snap = snapshot_llm_turn_metrics()
    finally:
        reset_llm_turn_metrics(tokens)
    assert snap["usage"] is None
    assert snap["usage_turn"] is None
    assert snap["usage_last_main"] is None
