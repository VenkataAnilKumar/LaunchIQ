"""Unit test for CognitiveLoop tool success metric events."""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from src.agents._base.cognitive_loop import LoopConfig, run_tool_loop


@pytest.mark.asyncio
async def test_tool_success_metric_emitted_on_successful_execution(caplog):
    """When tool executor returns successfully, emit cognitive_loop_tool_success_event with result size."""
    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.stop_reason = "tool_use"
    tool_use = MagicMock()
    tool_use.type = "tool_use"
    tool_use.name = "market_search"
    tool_use.input = {"query": "competitors"}
    tool_use.id = "tu1"
    mock_response.content = [tool_use]
    # Second call ends the turn so the loop exits cleanly
    end_response = MagicMock()
    end_response.stop_reason = "end_turn"
    end_response.content = [MagicMock(type="text", text="Done.")]
    mock_client.messages.create.side_effect = [mock_response, end_response]

    async def success_execute(name, inp):
        return {"results": ["comp1", "comp2"], "sources": ["https://example.com"]}

    mock_executor = MagicMock()
    mock_executor.execute = success_execute

    params = {"messages": [{"role": "user", "content": "Research"}], "model": "claude-sonnet-4-6"}
    cfg = LoopConfig(max_tool_calls=5, max_iterations=3)

    with caplog.at_level("INFO"):
        text, tools, _ = await run_tool_loop(mock_client, params, tool_executor=mock_executor, config=cfg)

    assert any("cognitive_loop_tool_success_event" in rec.message for rec in caplog.records)
    assert any("market_search" in rec.message for rec in caplog.records)
    # result_chars should be present
    success_recs = [rec for rec in caplog.records if "cognitive_loop_tool_success_event" in rec.message]
    assert success_recs
    assert any("result_chars=" in rec.message or getattr(rec, "result_chars", None) is not None for rec in success_recs)
