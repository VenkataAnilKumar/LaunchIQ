"""Cognitive loop for LaunchIQ agents — ReAct tool loop with observability, safety, and reliability.

Implements perceive → reason → act → observe with structured metrics, retries, timeouts,
result truncation, cost budgeting, max tool-call caps, and optional reflection.
"""
from __future__ import annotations

import asyncio
import json
import logging
import statistics
import time
from dataclasses import dataclass, field
from typing import Any

from .llm import AgentError, estimate_cost_usd

logger = logging.getLogger(__name__)


@dataclass
class LoopConfig:
    """Configuration for a cognitive loop run."""

    max_iterations: int = 10
    enable_reflection: bool = False
    max_api_retries: int = 2
    cost_budget_usd: float | None = None
    max_tool_calls: int = 8
    tool_result_char_limit: int = 2000
    tool_timeout_seconds: float = 30.0
    retry_backoff_seconds: float = 1.0
    # Accumulated by the loop for the caller
    total_input_tokens: int = 0
    total_output_tokens: int = 0


def _truncate_tool_result(result: Any, limit: int | None = None) -> Any:
    """Truncate large tool results while preserving structure when possible."""
    limit = limit or 2000
    if result is None:
        return result
    try:
        raw = json.dumps(result) if not isinstance(result, str) else result
    except (TypeError, ValueError):
        raw = str(result)
    if len(raw) <= limit:
        return result

    if isinstance(result, dict):
        kept: dict[str, Any] = {}
        remaining = limit - 100
        for k, v in result.items():
            piece = json.dumps({k: v})
            if len(piece) < remaining:
                kept[k] = v
                remaining -= len(piece)
            if remaining < 50:
                break
        return {
            "truncated": True,
            "original_length": len(raw),
            "original_keys": list(result.keys()),
            "kept": kept,
            "preview": raw[:200],
        }

    return {
        "truncated": True,
        "original_length": len(raw),
        "preview": raw[: max(0, limit - 100)],
    }


async def _maybe_reflect(
    client: Any,
    params: dict[str, Any],
    final_text: str,
    config: LoopConfig,
) -> str:
    """Optional reflection pass to refine free-text output. Disabled by default for structured JSON safety."""
    if not config.enable_reflection or not final_text:
        return final_text
    reflect_params = {
        **params,
        "messages": [
            *params.get("messages", []),
            {"role": "assistant", "content": final_text},
            {
                "role": "user",
                "content": (
                    "Reflect on the previous answer. Improve clarity, completeness, and grounding "
                    "without inventing facts. Reply with the refined version only."
                ),
            },
        ],
        "max_tokens": min(params.get("max_tokens", 2048), 2048),
    }
    try:
        resp = await _call_with_retry(client, reflect_params, config)
        text = _extract_text(resp)
        if text:
            return text
    except Exception as exc:  # noqa: BLE001
        logger.warning("Reflection failed, keeping original: %s", exc)
    return final_text


def _extract_text(response: Any) -> str:
    """Pull concatenated text from a Claude-style response."""
    if not response or not getattr(response, "content", None):
        return ""
    parts = []
    for block in response.content:
        if getattr(block, "type", None) == "text":
            parts.append(getattr(block, "text", "") or "")
    return "".join(parts).strip()


def _accumulate_usage(config: LoopConfig, response: Any) -> None:
    usage = getattr(response, "usage", None)
    if not usage:
        return
    config.total_input_tokens += int(getattr(usage, "input_tokens", 0) or 0)
    config.total_output_tokens += int(getattr(usage, "output_tokens", 0) or 0)


async def _call_with_retry(client: Any, params: dict[str, Any], config: LoopConfig) -> Any:
    """Call the LLM with simple exponential backoff on transient failures."""
    last_exc: Exception | None = None
    attempts = max(1, config.max_api_retries + 1)
    for attempt in range(attempts):
        try:
            resp = client.messages.create(**params)
            # Support both sync and async clients
            if asyncio.iscoroutine(resp):
                resp = await resp
            _accumulate_usage(config, resp)
            return resp
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt < attempts - 1:
                logger.info(
                    "cognitive_loop_retry_event attempt=%d error=%s",
                    attempt + 1,
                    str(exc)[:200],
                    extra={"metric": "cognitive_loop_retry_event", "attempt": attempt + 1},
                )
                await asyncio.sleep(config.retry_backoff_seconds * (2**attempt))
            else:
                raise
    raise last_exc or AgentError("LLM call failed")


def _emit_completion(
    config: LoopConfig,
    iterations: int,
    tool_calls: list[dict[str, Any]],
    metric_extra: dict[str, Any] | None,
    estimated_cost: float | None,
) -> None:
    tool_success_count = sum(1 for t in tool_calls if "error" not in (t.get("output") or {}))
    tool_error_count = len(tool_calls) - tool_success_count
    total_tools = len(tool_calls)
    ratio = (tool_success_count / total_tools) if total_tools else 1.0

    # Average tool duration for latency observability
    durations = [t.get("duration_seconds", 0.0) for t in tool_calls if isinstance(t.get("duration_seconds"), (int, float))]
    avg_duration = sum(durations) / len(durations) if durations else 0.0
    # Percentiles for robust latency observability (p50 = median, p90 upper tail)
    if len(durations) >= 2:
        p50_duration = statistics.median(durations)
        p90_duration = statistics.quantiles(durations, n=10)[8]
    elif durations:
        p50_duration = p90_duration = durations[0]
    else:
        p50_duration = p90_duration = 0.0
    # Min/max for absolute range / outlier observability
    min_duration = min(durations) if durations else 0.0
    max_duration = max(durations) if durations else 0.0

    extra = {
        "metric": "cognitive_loop_completion_event",
        "iterations_used": iterations,
        "tool_calls": total_tools,
        "tool_success_count": tool_success_count,
        "tool_error_count": tool_error_count,
        "tool_success_ratio": round(ratio, 4),
        "avg_tool_duration_seconds": round(avg_duration, 3),
        "p50_tool_duration_seconds": round(p50_duration, 3),
        "p90_tool_duration_seconds": round(p90_duration, 3),
        "min_tool_duration_seconds": round(min_duration, 3),
        "max_tool_duration_seconds": round(max_duration, 3),
    }
    if estimated_cost is not None:
        extra["estimated_cost_usd"] = round(estimated_cost, 6)
    if metric_extra:
        extra.update(metric_extra)

    logger.info(
        "cognitive_loop_completion_event iterations=%d tool_calls=%d tool_success_count=%d "
        "tool_error_count=%d tool_success_ratio=%.3f avg_tool_duration_seconds=%.3f "
        "p50_tool_duration_seconds=%.3f p90_tool_duration_seconds=%.3f "
        "min_tool_duration_seconds=%.3f max_tool_duration_seconds=%.3f estimated_cost_usd=%s",
        iterations,
        total_tools,
        tool_success_count,
        tool_error_count,
        ratio,
        avg_duration,
        p50_duration,
        p90_duration,
        min_duration,
        max_duration,
        estimated_cost,
        extra=extra,
    )


async def run_tool_loop(
    client: Any,
    params: dict[str, Any],
    tool_executor: Any | None = None,
    config: LoopConfig | None = None,
    metric_extra: dict[str, Any] | None = None,
) -> tuple[str, list[dict[str, Any]], str | None]:
    """
    Run the ReAct tool loop.

    Returns (final_text, tool_call_log, thinking_text).
    Emits structured metrics for completion, tool success/error/timeout, retries, and truncation.
    """
    cfg = config or LoopConfig()
    messages = list(params.get("messages") or [])
    tool_log: list[dict[str, Any]] = []
    final_text = ""
    thinking: str | None = None
    iterations = 0
    tool_calls_made = 0

    model = params.get("model") or "claude-sonnet-4-6"

    while iterations < cfg.max_iterations:
        iterations += 1
        call_params = {**params, "messages": messages}
        # Avoid passing internal keys to the real API
        call_params.pop("_max_iterations", None)

        try:
            response = await _call_with_retry(client, call_params, cfg)
        except Exception as exc:
            logger.error("cognitive_loop_api_failure error=%s", exc)
            raise AgentError(f"LLM call failed after retries: {exc}") from exc

        stop_reason = getattr(response, "stop_reason", None)
        text = _extract_text(response)
        if text:
            final_text = text

        # Thinking blocks (extended thinking)
        for block in getattr(response, "content", []) or []:
            if getattr(block, "type", None) == "thinking":
                thinking = getattr(block, "thinking", None) or thinking

        if stop_reason != "tool_use" or not tool_executor or tool_calls_made >= cfg.max_tool_calls:
            break

        # Execute tool uses
        tool_results = []
        for block in getattr(response, "content", []) or []:
            if getattr(block, "type", None) != "tool_use":
                continue
            if tool_calls_made >= cfg.max_tool_calls:
                logger.info(
                    "cognitive_loop_max_tools_reached max=%d",
                    cfg.max_tool_calls,
                    extra={"metric": "cognitive_loop_max_tools_reached", "max_tool_calls": cfg.max_tool_calls},
                )
                break

            name = getattr(block, "name", "unknown")
            tool_input = getattr(block, "input", {}) or {}
            tool_id = getattr(block, "id", f"tool_{tool_calls_made}")
            tool_calls_made += 1

            start = time.monotonic()
            output: Any
            error: str | None = None
            try:
                if asyncio.iscoroutinefunction(getattr(tool_executor, "execute", None)):
                    coro = tool_executor.execute(name, tool_input)
                elif callable(tool_executor):
                    coro = tool_executor(name, tool_input)
                else:
                    coro = tool_executor.execute(name, tool_input)
                if asyncio.iscoroutine(coro):
                    output = await asyncio.wait_for(coro, timeout=cfg.tool_timeout_seconds)
                else:
                    output = coro
            except asyncio.TimeoutError:
                error = "tool_timeout"
                output = {"error": "timeout", "timeout_seconds": cfg.tool_timeout_seconds}
                logger.warning(
                    "cognitive_loop_tool_timeout_event tool_name=%s timeout=%.1f",
                    name,
                    cfg.tool_timeout_seconds,
                    extra={
                        "metric": "cognitive_loop_tool_timeout_event",
                        "tool_name": name,
                        "timeout_seconds": cfg.tool_timeout_seconds,
                    },
                )
            except Exception as exc:  # noqa: BLE001
                error = str(exc)
                output = {"error": error[:500]}
                logger.warning(
                    "cognitive_loop_tool_error_event tool_name=%s error=%s",
                    name,
                    error[:200],
                    extra={
                        "metric": "cognitive_loop_tool_error_event",
                        "tool_name": name,
                        "error": error[:200],
                    },
                )
            else:
                truncated = _truncate_tool_result(output, cfg.tool_result_char_limit)
                result_chars = len(json.dumps(truncated) if not isinstance(truncated, str) else truncated)
                logger.info(
                    "cognitive_loop_tool_success_event tool_name=%s result_chars=%d",
                    name,
                    result_chars,
                    extra={
                        "metric": "cognitive_loop_tool_success_event",
                        "tool_name": name,
                        "result_chars": result_chars,
                    },
                )
                output = truncated

            duration = time.monotonic() - start
            entry = {
                "tool_name": name,
                "input": tool_input,
                "output": output,
                "duration_seconds": round(duration, 3),
            }
            if error:
                entry["error"] = error
            tool_log.append(entry)

            tool_results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": tool_id,
                    "content": json.dumps(output) if not isinstance(output, str) else output,
                    "is_error": error is not None,
                }
            )

        if not tool_results:
            break

        messages.append({"role": "assistant", "content": response.content})
        messages.append({"role": "user", "content": tool_results})

    # Cost check
    estimated = None
    if cfg.total_input_tokens or cfg.total_output_tokens:
        estimated = estimate_cost_usd(model, cfg.total_input_tokens, cfg.total_output_tokens)
        if cfg.cost_budget_usd is not None and estimated > cfg.cost_budget_usd:
            logger.warning(
                "cognitive_loop_budget_exceeded estimated=%.4f budget=%.4f",
                estimated,
                cfg.cost_budget_usd,
                extra={
                    "metric": "cognitive_loop_budget_exceeded",
                    "estimated_cost_usd": estimated,
                    "budget_usd": cfg.cost_budget_usd,
                },
            )

    # Optional reflection
    if cfg.enable_reflection and final_text:
        final_text = await _maybe_reflect(client, params, final_text, cfg)

    _emit_completion(cfg, iterations, tool_log, metric_extra, estimated)
    return final_text, tool_log, thinking


# Backwards-compatible alias used by some tests
CognitiveLoop = LoopConfig  # type: ignore
