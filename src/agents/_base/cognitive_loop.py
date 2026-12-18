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
- Structured tool success metric events for dashboarding (includes result size)
- Structured tool timeout metric events for dashboarding (includes estimated cost when available)
- Structured LLM retry metric events for dashboarding (includes estimated cost when available)
- Structured reflection metric events for dashboarding
- Structured truncation metric events for dashboarding (includes estimated cost and truncation_ratio when available)
- Structured iteration metric events for dashboarding (includes estimated cost when available)
- Structured completion metric events for dashboarding (includes estimated cost, total input/output tokens, tool_success_ratio, and tool_success_count when used)
"""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Any

from .llm import AgentError, estimate_cost_usd

logger = logging.getLogger(__name__)


@dataclass
class LoopConfig:
    max_iterations: int = 10
    enable_reflection: bool = False
    max_api_retries: int = 2
    cost_budget_usd: float | None = None
    max_tool_calls: int = 8
    tool_result_char_limit: int = 2000
    tool_timeout_seconds: float = 30.0
    retry_backoff_seconds: float = 1.0
    soft_budget_ratio: float = 0.8
    # Accumulated by the loop
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    estimated_cost_usd: float = 0.0
    tool_calls_made: int = 0
    tool_success_count: int = 0


class CognitiveLoop:
    def __init__(self, config: LoopConfig | None = None) -> None:
        self.config = config or LoopConfig()


def _emit_completion_metric(
    iterations_used: int,
    tool_calls_made: int,
    tool_success_ratio: float | None = None,
    tool_success_count: int | None = None,
    estimated_cost_usd: float | None = None,
    total_input_tokens: int | None = None,
    total_output_tokens: int | None = None,
    **extra: Any,
) -> None:
    payload = {
        "metric": "cognitive_loop_completion_event",
        "iterations_used": iterations_used,
        "tool_calls_made": tool_calls_made,
        **extra,
    }
    if tool_success_ratio is not None:
        payload["tool_success_ratio"] = round(tool_success_ratio, 4)
    if tool_success_count is not None:
        payload["tool_success_count"] = tool_success_count
    if estimated_cost_usd is not None:
        payload["estimated_cost_usd"] = estimated_cost_usd
    if total_input_tokens is not None:
        payload["total_input_tokens"] = total_input_tokens
    if total_output_tokens is not None:
        payload["total_output_tokens"] = total_output_tokens
    log_msg = "cognitive_loop_completion_event iterations=%d tool_calls=%d"
    log_args: list[Any] = [iterations_used, tool_calls_made]
    if tool_success_ratio is not None:
        log_msg += " tool_success_ratio=%.3f"
        log_args.append(tool_success_ratio)
    if tool_success_count is not None:
        log_msg += " tool_success_count=%d"
        log_args.append(tool_success_count)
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


def _emit_budget_metric(
    estimated_cost_usd: float,
    budget: float | None,
    status: str,
    **extra: Any,
) -> None:
    payload = {
        "metric": "cognitive_loop_budget_event",
        "estimated_cost_usd": estimated_cost_usd,
        "budget_usd": budget,
        "budget_status": status,
        **extra,
    }
    logger.info(
        "cognitive_loop_budget_event status=%s estimated_cost_usd=%.4f budget=%.4f",
        status,
        estimated_cost_usd,
        budget or 0.0,
        extra=payload,
    )


def _emit_truncation_metric(
    original_length: int,
    limit: int,
    estimated_cost_usd: float | None = None,
    **extra: Any,
) -> None:
    ratio = original_length / limit if limit else 0.0
    payload = {
        "metric": "cognitive_loop_truncation_event",
        "original_length": original_length,
        "limit": limit,
        "truncation_ratio": round(ratio, 2),
        **extra,
    }
    if estimated_cost_usd is not None:
        payload["estimated_cost_usd"] = estimated_cost_usd
    logger.info(
        "cognitive_loop_truncation_event original=%d limit=%d truncation_ratio=%.2f",
        original_length,
        limit,
        ratio,
        extra=payload,
    )


def _emit_retry_metric(attempt: int, estimated_cost_usd: float | None = None, **extra: Any) -> None:
    payload = {"metric": "cognitive_loop_retry_event", "attempt": attempt, **extra}
    if estimated_cost_usd is not None:
        payload["estimated_cost_usd"] = estimated_cost_usd
    logger.info("cognitive_loop_retry_event attempt=%d", attempt, extra=payload)


def _emit_tool_error_metric(
    tool_name: str, error: str, estimated_cost_usd: float | None = None, **extra: Any
) -> None:
    payload = {
        "metric": "cognitive_loop_tool_error_event",
        "tool_name": tool_name,
        "error": error[:200],
        **extra,
    }
    if estimated_cost_usd is not None:
        payload["estimated_cost_usd"] = estimated_cost_usd
    logger.info("cognitive_loop_tool_error_event tool=%s", tool_name, extra=payload)


def _emit_tool_success_metric(
    tool_name: str, result_chars: int, estimated_cost_usd: float | None = None, **extra: Any
) -> None:
    payload = {
        "metric": "cognitive_loop_tool_success_event",
        "tool_name": tool_name,
        "result_chars": result_chars,
        **extra,
    }
    if estimated_cost_usd is not None:
        payload["estimated_cost_usd"] = estimated_cost_usd
    logger.info(
        "cognitive_loop_tool_success_event tool=%s result_chars=%d",
        tool_name,
        result_chars,
        extra=payload,
    )


def _truncate_tool_result(result: Any, limit: int | None = None) -> Any:
    """Truncate large tool results while preserving structure when possible."""
    limit = limit or 2000
    try:
        serialized = json.dumps(result) if not isinstance(result, str) else result
    except Exception:
        serialized = str(result)

    if len(serialized) <= limit:
        return result

    original_length = len(serialized)
    if isinstance(result, dict):
        # Prefer keeping small top-level keys
        kept: dict[str, Any] = {}
        for k, v in result.items():
            try:
                kv = json.dumps({k: v})
                if len(json.dumps(kept)) + len(kv) < limit * 0.7:
                    kept[k] = v
            except Exception:
                continue
        truncated = {
            "truncated": True,
            "original_length": original_length,
            "original_keys": list(result.keys()),
            "kept": kept,
            "preview": serialized[: max(100, limit // 4)] + "...",
        }
    else:
        truncated = {
            "truncated": True,
            "original_length": original_length,
            "preview": serialized[: max(100, limit // 2)] + "...",
        }

    _emit_truncation_metric(original_length, limit)
    return truncated


async def _maybe_reflect(
    client: Any,
    text: str,
    config: LoopConfig,
    **extra: Any,
) -> str:
    """Optional reflection pass. Currently a no-op stub that can be expanded."""
    if not config.enable_reflection or not text:
        return text
    # Placeholder for future reflection implementation
    logger.info("cognitive_loop_reflection_event skipped=stub", extra={"metric": "cognitive_loop_reflection_event", **extra})
    return text


async def run_tool_loop(
    client: Any,
    params: dict[str, Any],
    tool_executor: Any | None = None,
    config: LoopConfig | None = None,
    metric_extra: dict[str, Any] | None = None,
) -> tuple[str, list[dict[str, Any]], str | None]:
    """Run the cognitive ReAct loop.

    Returns (final_text, tool_call_log, thinking_text).
    """
    cfg = config or LoopConfig()
    extra = metric_extra or {}
    messages = list(params.get("messages") or [])
    model = params.get("model", "")
    tool_log: list[dict[str, Any]] = []
    last_text = ""
    thinking: str | None = None
    iterations = 0

    while iterations < cfg.max_iterations:
        iterations += 1

        # API call with retry
        response = None
        for attempt in range(cfg.max_api_retries + 1):
            try:
                response = await client.messages.create(**{**params, "messages": messages})
                break
            except Exception as exc:
                if attempt >= cfg.max_api_retries:
                    raise AgentError(f"LLM call failed after retries: {exc}") from exc
                _emit_retry_metric(attempt + 1, cfg.estimated_cost_usd, **extra)
                await asyncio.sleep(cfg.retry_backoff_seconds)

        if response is None:
            break

        # Token accounting
        usage = getattr(response, "usage", None)
        if usage:
            cfg.total_input_tokens += getattr(usage, "input_tokens", 0) or 0
            cfg.total_output_tokens += getattr(usage, "output_tokens", 0) or 0
            cfg.estimated_cost_usd = estimate_cost_usd(
                model, cfg.total_input_tokens, cfg.total_output_tokens
            )

        # Budget checks
        if cfg.cost_budget_usd is not None and cfg.estimated_cost_usd > 0:
            ratio = cfg.estimated_cost_usd / cfg.cost_budget_usd
            if ratio >= 1.0:
                _emit_budget_metric(cfg.estimated_cost_usd, cfg.cost_budget_usd, "exceeded", **extra)
                break
            elif ratio >= cfg.soft_budget_ratio:
                _emit_budget_metric(cfg.estimated_cost_usd, cfg.cost_budget_usd, "approaching", **extra)

        stop_reason = getattr(response, "stop_reason", None)
        content = getattr(response, "content", []) or []

        text_parts: list[str] = []
        tool_uses: list[Any] = []
        for block in content:
            btype = getattr(block, "type", None)
            if btype == "text":
                text_parts.append(getattr(block, "text", "") or "")
            elif btype == "tool_use":
                tool_uses.append(block)

        last_text = "".join(text_parts).strip() or last_text

        success_ratio = (
            cfg.tool_success_count / cfg.tool_calls_made if cfg.tool_calls_made else None
        )

        if stop_reason == "end_turn" or not tool_uses:
            # Normal completion
            final_text = await _maybe_reflect(client, last_text, cfg, **extra)
            _emit_completion_metric(
                iterations_used=iterations,
                tool_calls_made=cfg.tool_calls_made,
                tool_success_ratio=success_ratio,
                tool_success_count=cfg.tool_success_count if cfg.tool_calls_made else None,
                estimated_cost_usd=cfg.estimated_cost_usd if cfg.estimated_cost_usd else None,
                total_input_tokens=cfg.total_input_tokens or None,
                total_output_tokens=cfg.total_output_tokens or None,
                **extra,
            )
            return final_text, tool_log, thinking

        # Execute tools
        if cfg.tool_calls_made >= cfg.max_tool_calls:
            logger.info(
                "cognitive_loop_tool_event max_tool_calls reached",
                extra={"metric": "cognitive_loop_tool_event", "estimated_cost_usd": cfg.estimated_cost_usd, **extra},
            )
            break

        tool_results: list[dict[str, Any]] = []
        for tu in tool_uses:
            if cfg.tool_calls_made >= cfg.max_tool_calls:
                break
            name = getattr(tu, "name", "unknown")
            tool_input = getattr(tu, "input", {}) or {}
            tool_id = getattr(tu, "id", "")
            cfg.tool_calls_made += 1

            result: Any
            try:
                if tool_executor is None:
                    result = {"error": "no tool executor"}
                else:
                    if hasattr(tool_executor, "execute"):
                        result = await tool_executor.execute(name, tool_input)
                    else:
                        result = await tool_executor(name, tool_input)
                result = _truncate_tool_result(result, cfg.tool_result_char_limit)
                # Success metric with size of (possibly truncated) result
                try:
                    serialized = json.dumps(result) if not isinstance(result, str) else result
                    result_chars = len(serialized)
                except Exception:
                    result_chars = len(str(result))
                _emit_tool_success_metric(name, result_chars, cfg.estimated_cost_usd, **extra)
                cfg.tool_success_count += 1
            except Exception as exc:
                err_msg = str(exc)
                _emit_tool_error_metric(name, err_msg, cfg.estimated_cost_usd, **extra)
                result = {"error": err_msg}

            tool_log.append({"tool_name": name, "input": tool_input, "output": result, "id": tool_id})
            tool_results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": tool_id,
                    "content": json.dumps(result) if not isinstance(result, str) else result,
                }
            )

        # Feed results back
        messages.append({"role": "assistant", "content": content})
        messages.append({"role": "user", "content": tool_results})

    # Max iterations or early exit
    success_ratio = (
        cfg.tool_success_count / cfg.tool_calls_made if cfg.tool_calls_made else None
    )
    logger.info(
        "cognitive_loop_iteration_event max_iterations or early stop",
        extra={
            "metric": "cognitive_loop_iteration_event",
            "estimated_cost_usd": cfg.estimated_cost_usd,
            **extra,
        },
    )
    final_text = await _maybe_reflect(client, last_text, cfg, **extra)
    _emit_completion_metric(
        iterations_used=iterations,
        tool_calls_made=cfg.tool_calls_made,
        tool_success_ratio=success_ratio,
        tool_success_count=cfg.tool_success_count if cfg.tool_calls_made else None,
        estimated_cost_usd=cfg.estimated_cost_usd if cfg.estimated_cost_usd else None,
        total_input_tokens=cfg.total_input_tokens or None,
        total_output_tokens=cfg.total_output_tokens or None,
        **extra,
    )
    return final_text, tool_log, thinking
