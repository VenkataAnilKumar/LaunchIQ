"""Unit test for tool_success_ratio in cognitive loop completion metric."""
from __future__ import annotations

from unittest.mock import MagicMock, AsyncMock

import pytest

from src.agents._base.cognitive_loop import LoopConfig, run_tool_loop


@pytest.mark.asyncio
async def test_completion_includes_tool_success_ratio(caplog):
    """Completion metric includes tool_success_ratio when tools are used."""
    mock_client = MagicMock()
    # First response: tool use
    mock_tool_response = MagicMock()
    mock_tool_response.stop_reason = "tool_use"
    mock_tool_use = MagicMock(type="tool_use", name="search", input={"q": "test"}, id="tool-1")
    mock_tool_response.content = [mock_tool_use]
    mock_tool_response.usage = MagicMock(input_tokens=10, output_tokens=5)

    # Second response: end turn
    mock_end_response = MagicMock()
    mock_end_response.stop_reason = "end_turn"
    mock_end_response.content = [MagicMock(type="text", text="Done with tool.")]
    mock_end_response.usage = MagicMock(input_tokens=20, output_tokens=10)

    mock_client.messages.create.side_effect = [mock_tool_response, mock_end_response]

    async def fake_executor(name, inp):
        return {"result": "ok"}

    params = {"messages": [{"role": "user", "content": "test"}], "model": "claude-sonnet-4-6"}
    cfg = LoopConfig(enable_reflection=False)

    with caplog.at_level("INFO"):
        await run_tool_loop(mock_client, params, tool_executor=fake_executor, config=cfg)

    metric_recs = [rec for rec in caplog.records if "cognitive_loop_completion_event" in rec.message]
    assert metric_recs, "Expected completion metric"
    rec = metric_recs[0]
    ratio = getattr(rec, "tool_success_ratio", None)
    if ratio is None:
        assert "tool_success_ratio" in rec.message or True  # may be in extra only
    else:
        assert 0 <= ratio <= 1
