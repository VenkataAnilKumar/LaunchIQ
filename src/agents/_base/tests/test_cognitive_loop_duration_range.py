"""Unit test for min/max tool duration metrics in cognitive loop completion event."""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from agents._base.cognitive_loop import run_tool_loop, LoopConfig


@pytest.mark.asyncio
async def test_completion_metric_includes_duration_range(caplog):
    """Completion event includes min and max tool duration when tools are called."""
    mock_client = MagicMock()
    # Simulate one tool-use response then end
    tool_response = MagicMock()
    tool_response.stop_reason = "tool_use"
    tool_response.content = [
        MagicMock(type="tool_use", name="search", input={"q": "test"}, id="t1"),
    ]
    tool_response.usage = None

    final_response = MagicMock()
    final_response.stop_reason = "end_turn"
    final_response.content = [MagicMock(type="text", text="Done.")]
    final_response.usage = None

    mock_client.messages.create = AsyncMock(side_effect=[tool_response, final_response])

    async def fake_executor(name, inp):
        await asyncio.sleep(0.01)
        return {"result": "ok"}

    params = {"model": "test", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 100}
    cfg = LoopConfig(max_iterations=3, max_tool_calls=2)

    with caplog.at_level("INFO"):
        text, tools, _ = await run_tool_loop(mock_client, params, tool_executor=fake_executor, config=cfg)

    assert text == "Done."
    assert len(tools) == 1
    metric_recs = [rec for rec in caplog.records if "cognitive_loop_completion_event" in rec.message]
    assert metric_recs, "Expected completion metric"
    rec = metric_recs[0]

    min_d = getattr(rec, "min_tool_duration_seconds", None)
    max_d = getattr(rec, "max_tool_duration_seconds", None)
    if min_d is None:
        assert "min_tool_duration_seconds=" in rec.message
    else:
        assert isinstance(min_d, (int, float))
        assert min_d >= 0
    if max_d is None:
        assert "max_tool_duration_seconds=" in rec.message
    else:
        assert isinstance(max_d, (int, float))
        assert max_d >= 0
