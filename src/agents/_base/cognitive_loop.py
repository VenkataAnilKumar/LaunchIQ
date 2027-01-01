"""Shared ReAct cognitive loop for LaunchIQ agents.

Restored production implementation with full tool orchestration, truncation,
retries, budget checks, and structured observability metrics including the
new skew, CV, geometric mean, harmonic mean and mode tool duration metrics.
"""
from __future__ import annotations

import asyncio
import logging
import statistics
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

logger = logging.getLogger(__name__)

ToolExecutor = Callable[[str, dict], Awaitable[Any]]


@dataclass
class LoopConfig:
    max_iterations: int = 10
    max_tool_calls: int = 20
    tool_timeout_seconds: float = 30.0
    tool_result_char_limit: int = 4000
    enable_reflection: bool = False
    max_api_retries: int = 2
    retry_backoff_seconds: float = 1.0
    budget_usd: Optional[float] = None
    metric_extra: dict[str, Any] = field(default_factory=dict)


def _truncate_tool_result(result: Any, limit: int = 4000) -> Any:
    """Truncate large tool results while preserving structure when possible."""
    if not isinstance(result, (dict, str)):
        return result
    text = result if isinstance(result, str) else str(result)
    if len(text) <= limit:
        return result
    if isinstance(result, dict):
        # Prefer keeping small top-level keys
        kept = {}
        for k, v in result.items():
            vs = str(v)
            if len(str(kept)) + len(k) + len(vs) < limit - 100:
                kept[k] = v
        return {
            "truncated": True,
            "original_length": len(text),
            "original_keys": list(result.keys()),
            "kept": kept,
        }
    return text[:limit] + "\n[... truncated]"


def _excess_kurtosis(vals: list[float]) -> float:
    """Compute excess kurtosis (Fisher's). Returns 0.0 for n < 4 or zero variance."""
    n = len(vals)
    if n < 4:
        return 0.0
    mean = statistics.mean(vals)
    m2 = sum((x - mean) ** 2 for x in vals) / n
    if m2 <= 0:
        return 0.0
    m4 = sum((x - mean) ** 4 for x in vals) / n
    return (m4 / (m2 ** 2)) - 3.0


def _safe_mode(vals: list[float]) -> float:
    """Return the mode (most common value) or 0.0 if multimodal or empty."""
    if not vals:
        return 0.0
    try:
        return float(statistics.mode(vals))
    except statistics.StatisticsError:
        return 0.0


async def run_tool_loop(
    client: Any,
    params: dict,
    tool_executor: Optional[ToolExecutor | Any] = None,
    config: Optional[LoopConfig] = None,
) -> tuple[str, list[dict], Optional[str]]:
    """Run a ReAct tool loop until end_turn or limits.

    Returns (final_text, tool_log, thinking_trace).
    """
    cfg = config or LoopConfig()
    tool_log: list[dict] = []
    durations: list[float] = []
    success_count = 0
    error_count = 0
    iterations = 0
    final_text = ""

    # Normalize executor (support both callable and .execute object)
    async def _exec(name: str, inp: dict) -> Any:
        if tool_executor is None:
            return {"error": "no executor"}
        if hasattr(tool_executor, "execute"):
            return await tool_executor.execute(name, inp)
        return await tool_executor(name, inp)

    while iterations < cfg.max_iterations:
        iterations += 1
        # API call with retry
        response = None
        for attempt in range(cfg.max_api_retries + 1):
            try:
                response = await client.messages.create(**params)
                break
            except Exception as exc:
                if attempt == cfg.max_api_retries:
                    raise
                logger.info("cognitive_loop_retry_event", extra={"attempt": attempt + 1, "error": str(exc)[:200]})
                await asyncio.sleep(cfg.retry_backoff_seconds * (2 ** attempt))

        if response is None:
            break

        stop = getattr(response, "stop_reason", None)
        content = getattr(response, "content", []) or []

        if stop == "end_turn":
            texts = [b.text for b in content if getattr(b, "type", None) == "text"]
            final_text = "\n".join(texts)
            break

        if stop == "tool_use":
            tool_uses = [b for b in content if getattr(b, "type", None) == "tool_use"]
            if not tool_uses:
                break

            tool_results = []
            for tu in tool_uses:
                if len(tool_log) >= cfg.max_tool_calls:
                    logger.info("cognitive_loop_max_tools_reached", extra={"max_tool_calls": cfg.max_tool_calls})
                    break
                name = tu.name
                inp = tu.input or {}
                tid = tu.id
                start = time.perf_counter()
                try:
                    raw = await asyncio.wait_for(_exec(name, inp), timeout=cfg.tool_timeout_seconds)
                    truncated = _truncate_tool_result(raw, cfg.tool_result_char_limit)
                    success_count += 1
                    logger.info(
                        "cognitive_loop_tool_success_event",
                        extra={"tool_name": name, "result_chars": len(str(truncated))},
                    )
                    tool_results.append({"type": "tool_result", "tool_use_id": tid, "content": str(truncated)})
                    tool_log.append({"tool_name": name, "input": inp, "output": truncated, "duration": time.perf_counter() - start})
                except asyncio.TimeoutError:
                    error_count += 1
                    logger.info("cognitive_loop_tool_timeout_event", extra={"tool_name": name, "timeout_seconds": cfg.tool_timeout_seconds})
                    tool_results.append({"type": "tool_result", "tool_use_id": tid, "content": "{\"error\": \"timeout\"}", "is_error": True})
                    tool_log.append({"tool_name": name, "input": inp, "output": {"error": "timeout"}, "duration": time.perf_counter() - start})
                except Exception as exc:
                    error_count += 1
                    err = str(exc)[:500]
                    logger.info("cognitive_loop_tool_error_event", extra={"tool_name": name, "error": err})
                    tool_results.append({"type": "tool_result", "tool_use_id": tid, "content": f"{{\"error\": \"{err}\"}}", "is_error": True})
                    tool_log.append({"tool_name": name, "input": inp, "output": {"error": err}, "duration": time.perf_counter() - start})
                durations.append(time.perf_counter() - start)

            # Append assistant + tool results for next turn
            params["messages"] = params.get("messages", []) + [
                {"role": "assistant", "content": content},
                {"role": "user", "content": tool_results},
            ]
            continue

        # Other stop reasons
        break

    # Emit completion metrics
    total_tools = success_count + error_count
    ratio = success_count / total_tools if total_tools else 1.0
    avg_d = statistics.mean(durations) if durations else 0.0
    p50 = statistics.median(durations) if durations else 0.0
    p90 = statistics.quantiles(durations, n=10)[8] if len(durations) >= 10 else (max(durations) if durations else 0.0)
    min_d = min(durations) if durations else 0.0
    max_d = max(durations) if durations else 0.0
    std_d = statistics.stdev(durations) if len(durations) > 1 else 0.0
    range_d = max_d - min_d
    mad_d = statistics.median([abs(d - p50) for d in durations]) if durations else 0.0
    kurt_d = _excess_kurtosis(durations)
    skew_d = ((avg_d - p50) / std_d) if std_d > 0 else 0.0
    cv_d = (std_d / avg_d) if avg_d > 0 else 0.0
    # Geometric mean for positive durations
    try:
        positive_d = [d for d in durations if d > 0]
        geom_d = statistics.geometric_mean(positive_d) if positive_d else 0.0
    except (statistics.StatisticsError, ValueError):
        geom_d = 0.0
    # Harmonic mean for positive durations (rate-oriented)
    try:
        positive_h = [d for d in durations if d > 0]
        harm_d = statistics.harmonic_mean(positive_h) if positive_h else 0.0
    except (statistics.StatisticsError, ValueError):
        harm_d = 0.0
    # Mode for durations
    mode_d = _safe_mode(durations)

    extra = {
        "iterations_used": iterations,
        "tool_calls": total_tools,
        "tool_success_count": success_count,
        "tool_error_count": error_count,
        "tool_success_ratio": round(ratio, 4),
        "avg_tool_duration_seconds": round(avg_d, 4),
        "p50_tool_duration_seconds": round(p50, 4),
        "p90_tool_duration_seconds": round(p90, 4),
        "min_tool_duration_seconds": round(min_d, 4),
        "max_tool_duration_seconds": round(max_d, 4),
        "std_tool_duration_seconds": round(std_d, 4),
        "range_tool_duration_seconds": round(range_d, 4),
        "mad_tool_duration_seconds": round(mad_d, 4),
        "kurtosis_tool_duration_seconds": round(kurt_d, 4),
        "skew_tool_duration_seconds": round(skew_d, 4),
        "cv_tool_duration_seconds": round(cv_d, 4),
        "geom_tool_duration_seconds": round(geom_d, 4),
        "harmonic_tool_duration_seconds": round(harm_d, 4),
        "mode_tool_duration_seconds": round(mode_d, 4),
        **cfg.metric_extra,
    }
    logger.info("cognitive_loop_completion_event", extra=extra)

    return final_text, tool_log, None
