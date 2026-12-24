# Cost Control & Observability Notes — Cognitive Loop

**Status:** Active (restored production implementation 2026-12-20; avg duration metric 2026-12-21; p50/p90 duration percentiles 2026-12-22; min/max duration range 2026-12-23; std duration 2026-12-24)  
**Last updated:** 2026-12-24

## Overview

The cognitive loop (`src/agents/_base/cognitive_loop.py`) is the shared ReAct tool-execution path used by all LaunchIQ agents. It emits structured log metrics so operators can monitor reliability, tool volume, cost, latency, and context pressure without parsing free-text logs.

## Key Metrics

| Metric | When emitted | Key fields |
|--------|--------------|------------|
| `cognitive_loop_completion_event` | Every loop exit | `iterations_used`, `tool_calls`, `tool_success_count`, `tool_error_count`, `tool_success_ratio`, `avg_tool_duration_seconds`, `p50_tool_duration_seconds`, `p90_tool_duration_seconds`, `min_tool_duration_seconds`, `max_tool_duration_seconds`, `std_tool_duration_seconds`, `estimated_cost_usd` (when tokens used), plus any `metric_extra` (e.g. `agent_name`, `launch_id`) |
| `cognitive_loop_tool_success_event` | Successful tool execution | `tool_name`, `result_chars` (after truncation) |
| `cognitive_loop_tool_error_event` | Tool executor raises | `tool_name`, `error` (truncated) |
| `cognitive_loop_tool_timeout_event` | Tool exceeds timeout | `tool_name`, `timeout_seconds` |
| `cognitive_loop_retry_event` | Transient API failure retried | `attempt` |
| `cognitive_loop_budget_exceeded` | Estimated cost > configured budget | `estimated_cost_usd`, `budget_usd` |
| `cognitive_loop_max_tools_reached` | Hard tool-call cap hit | `max_tool_calls` |

All events include the metric name in both the log message and the structured `extra` payload for easy parsing by log aggregators.

## Implementation Notes

- Token usage is accumulated on `LoopConfig` and converted to estimated USD via `estimate_cost_usd` at completion.
- Tool results are truncated (structure-preserving for dicts) before being returned to the model; `result_chars` reflects the truncated size.
- Tool call durations are recorded in the tool log; the average, median (p50), 90th percentile, min, max, and standard deviation are emitted on the completion event for robust latency observability, absolute range, and variance detection.
- Reflection is opt-in and disabled by default because it can corrupt structured JSON outputs.
- Per-agent and per-launch attribution is supplied by callers via `metric_extra` (already wired in `BaseAgent`).

## Follow-ups

- Persist these metrics to Prometheus / CloudWatch for dashboards and alerts.
- Surface `tool_success_ratio`, duration metrics (avg/p50/p90/min/max/std), and cost in the operator UI or SSE progress events.
- Tune default `max_tool_calls` and `tool_result_char_limit` from production data.

## References

- `src/agents/_base/cognitive_loop.py`
- `src/agents/_base/base_agent.py` (`_call_with_tools`)
- Unit tests under `src/agents/_base/tests/test_cognitive_loop_*.py`
