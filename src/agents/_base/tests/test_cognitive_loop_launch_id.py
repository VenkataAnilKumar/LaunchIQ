"""Unit test verifying launch_id from metric_extra appears in cognitive loop structured metrics."""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from src.agents._base.cognitive_loop import LoopConfig, run_tool_loop


@pytest.mark.asyncio
async def test_launch_id_propagated_in_metric_extra(caplog):
    """When metric_extra contains launch_id, it appears in structured metric payloads."""
    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.stop_reason = "end_turn"
    mock_response.content = [MagicMock(type="text", text="Done.")]
    mock_client.messages.create.return_value = mock_response

    params = {"messages": [{"role": "user", "content": "Test"}], "model": "claude-sonnet-4-6"}
    cfg = LoopConfig(max_iterations=2)
    metric_extra = {"launch_id": "test-launch-abc123", "agent_name": "market_intelligence"}

    with caplog.at_level("INFO"):
        text, tools, _ = await run_tool_loop(
            mock_client, params, config=cfg, metric_extra=metric_extra
        )

    assert text == "Done."
    completion_recs = [rec for rec in caplog.records if "cognitive_loop_completion_event" in rec.message]
    assert completion_recs, "Expected completion metric"
    rec = completion_recs[0]
    # Check both log message and structured extra
    assert "test-launch-abc123" in rec.message or getattr(rec, "launch_id", None) == "test-launch-abc123"
    assert getattr(rec, "agent_name", None) == "market_intelligence" or "market_intelligence" in rec.message
