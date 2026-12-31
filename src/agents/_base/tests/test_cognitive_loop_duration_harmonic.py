"""Unit test for harmonic mean tool duration metric in cognitive loop completion event."""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from agents._base.cognitive_loop import run_tool_loop, LoopConfig


@pytest.mark.asyncio
async def test_completion_metric_includes_harmonic_tool_duration(caplog):
    """Completion event includes harmonic_tool_duration_seconds."""
    # Fake client that ends after one tool use
    mock_response = MagicMock()
    mock_response.stop_reason = "end_turn"
    mock_response.content = [MagicMock(type="text", text="done")]

    client = MagicMock()
    client.messages.create = AsyncMock(return_value=mock_response)

    # Force a tool call path then end
    tool_response = MagicMock()
    tool_response.stop_reason = "tool_use"
    tool_use = MagicMock()
    tool_use.type = "tool_use"
    tool_use.name = "search"
    tool_use.input = {"q": "test"}
    tool_use.id = "tu1"
    tool_response.content = [tool_use]

    client.messages.create.side_effect = [tool_response, mock_response]

    async def fake_executor(name, inp):
        await asyncio.sleep(0.01)
        return {"result": "ok"}

    with caplog.at_level("INFO"):
        await run_tool_loop(client, {"messages": []}, fake_executor, LoopConfig(max_iterations=3))

    metric_recs = [rec for rec in caplog.records if "cognitive_loop_completion_event" in rec.message]
    assert metric_recs, "Expected completion metric"
    rec = metric_recs[0]
    harm = getattr(rec, "harmonic_tool_duration_seconds", None)
    assert harm is not None
    assert harm >= 0.0
