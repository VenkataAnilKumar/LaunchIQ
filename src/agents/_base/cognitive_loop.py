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
- Structured completion metric events for dashboarding (always includes estimated cost when tokens used)
"""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Any

from .llm import AgentError, estimate_cost_usd

logger = logging.getLogger(__name__)


def _emit_budget_metric(status: str, estimated_cost_usd: float, budget_usd: float, **extra: Any) -> None:
    """Emit a consistent structured event for cost-budget observability.

    Always logs with metric='cognitive_loop_budget_event' so dashboards/alerts can key on it
    without a dedicated metrics client. Extra fields are merged into the log record.
    """
    payload = {
        "metric": "cognitive_loop_budget_event",
        "budget_status": status,
        "estimated_cost_usd": estimated_cost_usd,
        "budget_usd": budget_usd,
        **extra,
    }
    level = logging.WARNING if status == "exceeded" else logging.INFO
    logger.log(
        level,
        "cognitive_loop_budget_event status=%s estimated_cost_usd=%.4f budget_usd=%.4f",
        status,
        estimated_cost_usd,
        budget_usd,
        extra=payload,
    )


def _emit_tool_metric(status: str, tool_calls_made: int, max_tool_calls: int, estimated_cost_usd: float | None = None, **extra: Any) -> None:
    """Emit a consistent structured event for tool-call limit observability.

    Always logs with metric='cognitive_loop_tool_event' so dashboards/alerts can key on it
    without a dedicated metrics client. Includes estimated cost when available.
    """
    payload = {
        "metric": "cognitive_loop_tool_event",
        "tool_status": status,
        "tool_calls_made": tool_calls_made,
        "max_tool_calls": max_tool_calls,
        **extra,
    }
    if estimated_cost_usd is not None:
        payload["estimated_cost_usd"] = estimated_cost_usd
    log_msg = "cognitive_loop_tool_event status=%s tool_calls_made=%d max_tool_calls=%d"
    log_args = [status, tool_calls_made, max_tool_calls]
    if estimated_cost_usd is not None:
        log_msg += " estimated_cost_usd=%.4f"
        log_args.append(estimated_cost_usd)
    level = logging.WARNING if status == "limit_reached" else logging.INFO
    logger.log(level, log_msg, *log_args, extra=payload)


def _emit_tool_error_metric(tool_name: str, error: str, estimated_cost_usd: float | None = None, **extra: Any) -> None:
    """Emit a consistent structured event when a tool execution fails.

    Always logs with metric='cognitive_loop_tool_error_event' so dashboards can track
    tool reliability issues without a metrics client. Includes estimated cost when available.
    """
    payload = {
        "metric": "cognitive_loop_tool_error_event",
        "tool_name": tool_name,
        "error": error,
        **extra,
    }
    if estimated_cost_usd is not None:
        payload["estimated_cost_usd"] = estimated_cost_usd
    log_msg = "cognitive_loop_tool_error_event tool=%s error=%s"
    log_args = [tool_name, error]
    if estimated_cost_usd is not None:
        log_msg += " estimated_cost_usd=%.4f"
        log_args.append(estimated_cost_usd)
    logger.warning(log_msg, *log_args, extra=payload)


def _emit_tool_timeout_metric(tool_name: str, timeout_seconds: float, estimated_cost_usd: float | None = None, **extra: Any) -> None:
    """Emit a consistent structured event when a tool execution times out.

    Always logs with metric='cognitive_loop_tool_timeout_event' so dashboards can track
    slow or hanging tools separately from other errors. Includes estimated cost when available.
    """
    payload = {
        "metric": "cognitive_loop_tool_timeout_event",
        "tool_name": tool_name,
        "timeout_seconds": timeout_seconds,
        **extra,
    }
    if estimated_cost_usd is not None:
        payload["estimated_cost_usd"] = estimated_cost_usd
    log_msg = "cognitive_loop_tool_timeout_event tool=%s timeout_seconds=%.1f"
    log_args = [tool_name, timeout_seconds]
    if estimated_cost_usd is not None:
        log_msg += " estimated_cost_usd=%.4f"
        log_args.append(estimated_cost_usd)
    logger.warning(log_msg, *log_args, extra=payload)


def _emit_retry_metric(attempt: int, error: str, estimated_cost_usd: float | None = None, **extra: Any) -> None:
    """Emit a consistent structured event when an LLM API call is retried.

    Always logs with metric='cognitive_loop_retry_event' so dashboards can track
    transient API reliability issues. Includes estimated cost when available for spend correlation.
    """
    payload = {
        "metric": "cognitive_loop_retry_event",
        "attempt": attempt,
        "error": error,
        **extra,
    }
    if estimated_cost_usd is not None:
        payload["estimated_cost_usd"] = estimated_cost_usd
    log_msg = "cognitive_loop_retry_event attempt=%d error=%s"
    log_args = [attempt, error]
    if estimated_cost_usd is not None:
        log_msg += " estimated_cost_usd=%.4f"
        log_args.append(estimated_cost_usd)
    logger.info(log_msg, *log_args, extra=payload)


def _emit_reflection_metric(
    changed: bool,
    original_chars: int,
    refined_chars: int,
    **extra: Any,
) -> None:
    """Emit a consistent structured event for reflection observability.

    Always logs with metric='cognitive_loop_reflection_event' so dashboards can track
    quality impact and cost of the optional pass without a metrics client.
    """
    delta = refined_chars - original_chars
    payload = {
        "metric": "cognitive_loop_reflection_event",
        "changed": changed,
        "original_chars": original_chars,
        "refined_chars": refined_chars,
        "char_delta": delta,
        **extra,
    }
    logger.info(
        "cognitive_loop_reflection_event changed=%s original_chars=%d refined_chars=%d char_delta=%d",
        changed,
        original_chars,
        refined_chars,
        delta,
        extra=payload,
    )


def _emit_truncation_metric(
    tool_name: str,
    original_length: int,
    limit: int,
    estimated_cost_usd: float | None = None,
    **extra: Any,
) -> None:
    """Emit a consistent structured event when a tool result is truncated.

    Always logs with metric='cognitive_loop_truncation_event' so dashboards can track
    context pressure from large tool outputs. Includes estimated cost when available
    and truncation_ratio (original_length / limit) for quantification of pressure.
    """
    truncation_ratio = original_length / limit if limit > 0 else 0.0
    payload = {
        "metric": "cognitive_loop_truncation_event",
        "tool_name": tool_name,
        "original_length": original_length,
        "limit": limit,
        "truncation_ratio": round(truncation_ratio, 3),
        **extra,
    }
    if estimated_cost_usd is not None:
        payload["estimated_cost_usd"] = estimated_cost_usd
    log_msg = "cognitive_loop_truncation_event tool=%s original_length=%d limit=%d truncation_ratio=%.3f"
    log_args = [tool_name, original_length, limit, truncation_ratio]
    if estimated_cost_usd is not None:
        log_msg += " estimated_cost_usd=%.4f"
        log_args.append(estimated_cost_usd)
    logger.info(log_msg, *log_args, extra=payload)


def _emit_iteration_metric(max_iterations: int, estimated_cost_usd: float | None = None, **extra: Any) -> None:
    """Emit a consistent structured event when the max iteration limit is reached.

    Always logs with metric='cognitive_loop_iteration_event' so dashboards can track
    loops that exhaust their iteration budget. Includes estimated cost when available.
    """
    payload = {
        "metric": "cognitive_loop_iteration_event",
        "iteration_status": "max_reached",
        "max_iterations": max_iterations,
        **extra,
    }
    if estimated_cost_usd is not None:
        payload["estimated_cost_usd"] = estimated_cost_usd
    log_msg = "cognitive_loop_iteration_event status=max_reached max_iterations=%d"
    log_args = [max_iterations]
    if estimated_cost_usd is not None:
        log_msg += " estimated_cost_usd=%.4f"
        log_args.append(estimated_cost_usd)
    logger.warning(log_msg, *log_args, extra=payload)


def _emit_completion_metric(
    iterations_used: int,
    tool_calls_made: int,
    estimated_cost_usd: float | None = None,
    **extra: Any,
) -> None:
    """Emit a consistent structured event when the loop completes normally.

    Always logs with metric='cognitive_loop_completion_event' so dashboards can track
    successful loop outcomes, iteration efficiency, tool usage, and (when available) estimated cost.
    """
    payload = {
        "metric": "cognitive_loop_completion_event",
        "iterations_used": iterations_used,
        "tool_calls_made": tool_calls_made,
        **extra,
    }
    if estimated_cost_usd is not None:
        payload["estimated_cost_usd"] = estimated_cost_usd
    log_msg = "cognitive_loop_completion_event iterations=%d tool_calls=%d"
    log_args = [iterations_used, tool_calls_made]
    if estimated_cost_usd is not None:
        log_msg += " estimated_cost_usd=%.4f"
        log_args.append(estimated_cost_usd)
    logger.info(log_msg, *log_args, extra=payload)


@dataclass
class LoopConfig:
    max_iterations: int = 10
    enable_reflection: bool = False
    max_api_retries: int = 2
    cost_budget_usd: float | None = None
    max_tool_calls: int = 8  # hard cap independent of cost
    tool_result_char_limit: int = 2000
    tool_timeout_seconds: float = 30.0
    retry_backoff_seconds: float = 1.0
    # Soft warning threshold as a fraction of cost_budget_usd (default 0.8 = 80%).
    budget_approaching_threshold: float = 0.8
    # Accumulated by the loop
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    tool_calls_made: int = 0


class CognitiveLoop:
    """Thin wrapper that holds a LoopConfig for BaseAgent compatibility."""

    def __init__(self, config: LoopConfig) -> None:
        self.config = config


async def run_tool_loop(
    client: Any,
    params: dict[str, Any],
    tool_executor: Any | None = None,
    config: LoopConfig | None = None,
) -> tuple[str, list[dict[str, Any]], str | None]:
    """Run a ReAct-style tool loop. Returns (final_text, tool_log, thinking_text)."""
    cfg = config or LoopConfig()
    messages = list(params.get("messages") or [])
    model = params.get("model", "")
    tool_log: list[dict[str, Any]] = []
    last_text = ""
    thinking: str | None = None
    approaching_thresh = max(0.0, min(1.0, float(getattr(cfg, "budget_approaching_threshold", 0.8) or 0.8)))

    for iteration in range(cfg.max_iterations):
        # --- API call with retries ---
        response = None
        last_exc: Exception | None = None
        for attempt in range(cfg.max_api_retries + 1):
            try:
                response = await client.messages.create(**params)
                break
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if attempt == cfg.max_api_retries:
                    raise AgentError(f"LLM call failed after retries: {exc}") from exc
                if attempt > 0:
                    current_est = None
                    if cfg.total_input_tokens + cfg.total_output_tokens > 0:
                        current_est = estimate_cost_usd(model, cfg.total_input_tokens, cfg.total_output_tokens)
                    _emit_retry_metric(attempt, str(exc)[:150], estimated_cost_usd=current_est, iteration=iteration)
                await asyncio.sleep(cfg.retry_backoff_seconds * (2**attempt))
        if response is None:
            raise AgentError("No response from LLM") from last_exc

        # Accumulate tokens and check budget mid-loop
        usage = getattr(response, "usage", None)
        if usage:
            cfg.total_input_tokens += getattr(usage, "input_tokens", 0) or 0
            cfg.total_output_tokens += getattr(usage, "output_tokens", 0) or 0
            if cfg.cost_budget_usd is not None:
                est = estimate_cost_usd(model, cfg.total_input_tokens, cfg.total_output_tokens)
                if est > cfg.cost_budget_usd:
                    _emit_budget_metric("exceeded", est, cfg.cost_budget_usd, iteration=iteration)
                    return last_text or "[stopped: cost budget exceeded]", tool_log, thinking
                elif est > approaching_thresh * cfg.cost_budget_usd:
                    _emit_budget_metric(
                        "approaching",
                        est,
                        cfg.cost_budget_usd,
                        iteration=iteration,
                        pct=(est / cfg.cost_budget_usd) * 100,
                        threshold=approaching_thresh,
                    )

        # Extract content
        text_parts: list[str] = []
        tool_uses: list[Any] = []
        for block in getattr(response, "content", []) or []:
            btype = getattr(block, "type", None)
            if btype == "text":
                text_parts.append(getattr(block, "text", "") or "")
            elif btype == "tool_use":
                tool_uses.append(block)
            elif btype == "thinking":
                thinking = getattr(block, "thinking", None)

        last_text = "\n".join(t for t in text_parts if t).strip()

        if getattr(response, "stop_reason", None) != "tool_use" or not tool_uses:
            # Done
            if cfg.enable_reflection and last_text:
                last_text = await _maybe_reflect(client, params, last_text, cfg, model)
            est_cost = None
            if cfg.total_input_tokens + cfg.total_output_tokens > 0:
                est_cost = estimate_cost_usd(model, cfg.total_input_tokens, cfg.total_output_tokens)
            _emit_completion_metric(iteration + 1, cfg.tool_calls_made, estimated_cost_usd=est_cost)
            return last_text, tool_log, thinking

        # Execute tools
        tool_results: list[dict[str, Any]] = []
        for tu in tool_uses:
            # Current estimated cost for correlation with limit events
            current_est = None
            if cfg.total_input_tokens + cfg.total_output_tokens > 0:
                current_est = estimate_cost_usd(model, cfg.total_input_tokens, cfg.total_output_tokens)
            if cfg.tool_calls_made >= cfg.max_tool_calls:
                _emit_tool_metric(
                    "limit_reached",
                    cfg.tool_calls_made,
                    cfg.max_tool_calls,
                    estimated_cost_usd=current_est,
                    iteration=iteration,
                )
                return last_text or "[stopped: max tool calls reached]", tool_log, thinking

            name = getattr(tu, "name", "unknown")
            inp = getattr(tu, "input", {}) or {}
            tool_id = getattr(tu, "id", "")
            try:
                if tool_executor is None:
                    result: Any = {"error": "no tool executor configured"}
                else:
                    result = await asyncio.wait_for(
                        tool_executor.execute(name, inp),
                        timeout=cfg.tool_timeout_seconds,
                    )
            except asyncio.TimeoutError:
                result = {"error": f"tool timed out after {cfg.tool_timeout_seconds}s"}
                _emit_tool_timeout_metric(name, cfg.tool_timeout_seconds, estimated_cost_usd=current_est, iteration=iteration)
                _emit_tool_error_metric(name, result["error"][:200], estimated_cost_usd=current_est, iteration=iteration, timeout=True)
            except Exception as exc:  # noqa: BLE001
                result = {"error": str(exc)}
                _emit_tool_error_metric(name, str(exc)[:200], estimated_cost_usd=current_est, iteration=iteration)

            truncated = _truncate_tool_result(result, cfg.tool_result_char_limit, tool_name=name, estimated_cost_usd=current_est)
            tool_log.append({"tool_name": name, "input": inp, "output": truncated})
            tool_results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": tool_id,
                    "content": json.dumps(truncated) if not isinstance(truncated, str) else truncated,
                }
            )
            cfg.tool_calls_made += 1

        # Feed results back
        messages.append({"role": "assistant", "content": response.content})
        messages.append({"role": "user", "content": tool_results})
        params["messages"] = messages

    # Current estimated cost for iteration limit
    current_est = None
    if cfg.total_input_tokens + cfg.total_output_tokens > 0:
        current_est = estimate_cost_usd(model, cfg.total_input_tokens, cfg.total_output_tokens)
    _emit_iteration_metric(cfg.max_iterations, estimated_cost_usd=current_est)
    logger.warning("max_iterations_reached limit=%d", cfg.max_iterations)
    return last_text, tool_log, thinking


def _truncate_tool_result(result: Any, limit: int = 2000, tool_name: str = "unknown", estimated_cost_usd: float | None = None) -> Any:
    """Prefer structured truncation that keeps top-level keys when possible.

    Emits a structured truncation metric when truncation occurs. Includes estimated cost when available.
    """
    if result is None:
        return result
    text = json.dumps(result) if not isinstance(result, str) else result
    if len(text) <= limit:
        return result

    _emit_truncation_metric(tool_name, len(text), limit, estimated_cost_usd=estimated_cost_usd)

    if isinstance(result, dict):
        # Keep as many top-level keys as fit
        kept: dict[str, Any] = {}
        original_keys = list(result.keys())
        for k, v in result.items():
            trial = {**kept, k: v}
            if len(json.dumps(trial)) > limit - 200:
                break
            kept[k] = v
        return {
            "truncated": True,
            "original_length": len(text),
            "original_keys": original_keys,
            "kept": kept,
            "note": "truncated to fit context",
        }

    # Fallback string preview
    return {
        "truncated": True,
        "original_length": len(text),
        "preview": text[: limit - 100] + "...",
    }


async def _maybe_reflect(
    client: Any,
    params: dict[str, Any],
    text: str,
    cfg: LoopConfig,
    model: str,
) -> str:
    """Optional short reflection pass. Accumulates tokens and re-checks budget."""
    if not text:
        return text
    original_chars = len(text)
    # Simple reflection prompt
    reflect_prompt = (
        "Review the following output for clarity, accuracy, and completeness. "
        "If improvements are needed, provide a refined version. Otherwise, return the original unchanged.\n\n"
        f"Output:\n{text}"
    )
    reflect_params = {
        **params,
        "messages": [{"role": "user", "content": reflect_prompt}],
        "max_tokens": 1024,
    }
    try:
        response = await client.messages.create(**reflect_params)
        usage = getattr(response, "usage", None)
        if usage:
            cfg.total_input_tokens += getattr(usage, "input_tokens", 0) or 0
            cfg.total_output_tokens += getattr(usage, "output_tokens", 0) or 0
            if cfg.cost_budget_usd is not None:
                est = estimate_cost_usd(model, cfg.total_input_tokens, cfg.total_output_tokens)
                if est > cfg.cost_budget_usd:
                    logger.info("reflection_budget_exceeded estimated_cost_usd=%.4f budget=%.4f", est, cfg.cost_budget_usd)
                    return text  # keep original
        # Extract refined text
        refined = ""
        for block in getattr(response, "content", []) or []:
            if getattr(block, "type", None) == "text":
                refined += getattr(block, "text", "") or ""
        refined = refined.strip()
        changed = bool(refined and refined != text)
        _emit_reflection_metric(changed, original_chars, len(refined) if refined else original_chars)
        return refined if changed else text
    except Exception:
        return text

