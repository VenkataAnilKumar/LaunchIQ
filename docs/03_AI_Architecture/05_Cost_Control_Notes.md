# Cost Control & Observability Notes — Cognitive Loop

**Status:** Active (restored production implementation 2026-12-31 with harmonic mean duration metric)  
**Last updated:** 2026-12-31

## Overview

The cognitive loop (`src/agents/_base/cognitive_loop.py`) is the shared ReAct tool-execution path used by all LaunchIQ agents. It emits structured log metrics so operators can monitor reliability, tool volume, cost, latency, and context pressure without parsing free-text logs.

## Key Metrics

| Metric | When emitted | Key fields |
|--------|--------------|------------|
| `cognitive_loop_completion_event` | Every loop exit | `iterations_used`, `tool_calls`, `tool_success_count`, `tool_error_count`, `tool_success_ratio`, `avg_tool_duration_seconds`, `p50_tool_duration_seconds`, `p90_tool_duration_seconds`, `min_tool_duration_seconds`, `max_tool_duration_seconds`, `std_tool_duration_seconds`, `range_tool_duration_seconds`, `mad_tool_duration_seconds`, `kurtosis_tool_duration_seconds`, `skew_tool_duration_seconds`, `cv_tool_duration_seconds`, `geom_tool_duration_seconds`, **`harmonic_tool_duration_seconds`**, `estimated_cost_usd` (when tokens used), plus any `metric_extra` |
| `cognitive_loop_tool_success_event` | Successful tool execution | `tool_name`, `result_chars` |
| `cognitive_loop_tool_error_event` | Tool executor raises | `tool_name`, `error` |
| `cognitive_loop_tool_timeout_event` | Tool exceeds timeout | `tool_name`, `timeout_seconds` |
| `cognitive_loop_retry_event` | Transient API failure retried | `attempt` |
| `cognitive_loop_budget_exceeded` | Estimated cost > configured budget | `estimated_cost_usd`, `budget_usd` |
| `cognitive_loop_max_tools_reached` | Hard tool-call cap hit | `max_tool_calls` |

All events include the metric name in both the log message and the structured `extra` payload.

## Implementation Notes

- Tool call durations are recorded; average, median (p50), 90th percentile, min, max, standard deviation, range (max - min), median absolute deviation (MAD), excess kurtosis, skew ((mean - median) / std), coefficient of variation (std / mean), geometric mean, and **harmonic mean** (for positive values) are emitted on the completion event for robust latency observability. Harmonic mean provides a rate-oriented central tendency (sensitive to smaller values), complementary to arithmetic and geometric means. Returns 0.0 if no positive durations. Complements std/range/MAD/kurtosis/skew/CV/geom.
- Tool results are truncated (structure-preserving for dicts) before being returned to the model.
- Reflection is opt-in and disabled by default.
- Per-agent and per-launch attribution is supplied by callers via `metric_extra`.

## Follow-ups

- Persist these metrics to Prometheus / CloudWatch for dashboards and alerts.
- Surface `tool_success_ratio`, duration metrics (avg/p50/p90/min/max/std/range/mad/kurtosis/skew/cv/geom/harmonic), and cost in the operator UI or SSE progress events.
- Tune default `max_tool_calls` and `tool_result_char_limit` from production data.

## References

- `src/agents/_base/cognitive_loop.py`
- `src/agents/_base/base_agent.py` (`_call_with_tools`)
- Unit tests under `src/agents/_base/tests/test_cognitive_loop_*.py`
