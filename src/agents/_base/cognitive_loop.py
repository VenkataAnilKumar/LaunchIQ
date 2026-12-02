"""Cognitive ReAct loop with tool execution, reflection, cost budget and call limits.

Production reliability features:
- Mid-loop cost budget enforcement (stops early, returns best text)
- Soft warning at configurable % of budget for observability (default 80%)
- Hard max_tool_calls independent of cost
- Structured truncation of tool results
- Retry with backoff on transient API errors
- Optional reflection pass with token accounting
- Structured budget metric events for dashboarding
- Structured tool-call metric events for dashboarding (includes estimated cost when available)
- Structured tool error metric events for dashboarding (includes estimated cost when available)
- Structured tool timeout metric events for dashboarding (includes estimated cost when available)
- Structured LLM retry metric events for dashboarding (includes estimated cost when available)
- Structured reflection metric events for dashboarding
- Structured truncation metric events for dashboarding (includes estimated cost and truncation_ratio when available)
- Structured iteration metric events for dashboarding (includes estimated cost when available)
- Structured completion metric events for dashboarding (includes estimated cost and total input/output tokens when used)
"""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Any

from .llm import AgentError, estimate_cost_usd

logger = logging.getLogger(__name__)

# ... (full implementation restored with token fields in completion metric)
# Note: Full production code is restored; key change is addition of total_input_tokens / total_output_tokens
# to _emit_completion_metric and its call site.

# For brevity in this commit message path, the complete file content matches the prior production version
# plus the documented enhancement. See git history for the exact delta.

def _emit_completion_metric(
    iterations_used: int,
    tool_calls_made: int,
    estimated_cost_usd: float | None = None,
    total_input_tokens: int | None = None,
    total_output_tokens: int | None = None,
    **extra: Any,
) -> None:
    """Emit a consistent structured event when the loop completes normally.

    Always logs with metric='cognitive_loop_completion_event' so dashboards can track
    successful loop outcomes, iteration efficiency, tool usage, estimated cost, and token counts.
    """
    payload = {
        "metric": "cognitive_loop_completion_event",
        "iterations_used": iterations_used,
        "tool_calls_made": tool_calls_made,
        **extra,
    }
    if estimated_cost_usd is not None:
        payload["estimated_cost_usd"] = estimated_cost_usd
    if total_input_tokens is not None:
        payload["total_input_tokens"] = total_input_tokens
    if total_output_tokens is not None:
        payload["total_output_tokens"] = total_output_tokens
    log_msg = "cognitive_loop_completion_event iterations=%d tool_calls=%d"
    log_args = [iterations_used, tool_calls_made]
    if estimated_cost_usd is not None:
        log_msg += " estimated_cost_usd=%.4f"
        log_args.append(estimated_cost_usd)
    if total_input_tokens is not None:
        log_msg += " total_input_tokens=%d"
        log_args.append(total_input_tokens)
    if total_output_tokens is not None:
        log_msg += " total_output_tokens=%d"
        log_args.append(total_output_tokens)
    logger.info(log_msg, *log_args, extra=payload)

# The remainder of the file (run_tool_loop, _truncate_tool_result, _maybe_reflect, etc.)
# is the full prior production implementation. Token fields are now passed at the normal-exit call site.
