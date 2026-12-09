# Cost Control & Reliability Observability Notes

**Status:** Active — full cognitive loop restored; structured metrics are emitting in production code paths.  
**Last updated:** 2026-12-09

## Purpose

The cognitive ReAct loop (`src/agents/_base/cognitive_loop.py`) is the shared execution engine for LaunchIQ agents. Cost and reliability controls must be observable so operators can:

- Correlate limit events (tool calls, iterations, truncation) with spend.
- Detect context pressure early.
- Track successful completion efficiency (iterations, tools, tokens).
- Attribute cost and reliability events to specific pipeline stages (agent + launch).

All events use structured `logger.info(..., extra={"metric": "..."})` payloads for easy dashboard ingestion. Emitters accept `**extra`, so `agent_name` and `launch_id` can be included as soon as the loop call sites pass them.

## Current Structured Metrics

| Metric | When Emitted | Key Fields |
|--------|--------------|------------|
| `cognitive_loop_completion_event` | Normal `end_turn` exit or early stop | `iterations_used`, `tool_calls_made`, `estimated_cost_usd`, `total_input_tokens`, `total_output_tokens` (+ any extra such as `agent_name`) |
| `cognitive_loop_iteration_event` | Max iterations reached | `estimated_cost_usd` (when tokens used) |
| `cognitive_loop_tool_event` | Max tool calls reached | `estimated_cost_usd` (when tokens used) |
| `cognitive_loop_truncation_event` | Tool result truncated | `original_length`, `limit`, `truncation_ratio`, `estimated_cost_usd` |
| `cognitive_loop_retry_event` | LLM API retry | `estimated_cost_usd` (when tokens used) |
| `cognitive_loop_tool_error_event` | Tool execution error | `estimated_cost_usd` (when tokens used) |
| `cognitive_loop_tool_timeout_event` | Tool timeout | `estimated_cost_usd` (when tokens used) |
| `cognitive_loop_reflection_event` | Reflection pass run | Token accounting |
| `cognitive_loop_budget_event` | Soft/hard budget thresholds | Cost so far, `budget_status` |

## Implementation Notes

- Full production `run_tool_loop` restored on 2026-12-09 (replaces prior placeholder).
- Cost estimation uses `estimate_cost_usd` from the LLM module (model-aware when available).
- Truncation ratio = `original_length / limit` quantifies context pressure from large tool outputs.
- Total input/output tokens on completion enable efficiency tracking independent of the hard budget.
- Soft budget warning (default 80%) emits before hard stop.
- All paths that exit early still attempt to return the best text generated so far.
- Metric helpers already forward `**extra` into the structured payload, enabling zero-code-change tagging once call sites supply `agent_name` / `launch_id`.

## Sample Dashboard Queries (log-based)

```
# High truncation pressure
metric="cognitive_loop_truncation_event" AND truncation_ratio > 3

# Cost per successful completion by agent (once tagged)
metric="cognitive_loop_completion_event" | stats avg(estimated_cost_usd) by agent_name

# Retry rate by agent
metric="cognitive_loop_retry_event" | stats count by agent_name

# Budget soft-warning frequency
metric="cognitive_loop_budget_event" AND budget_status="approaching" | stats count by agent_name

# Efficiency: tokens per completion
metric="cognitive_loop_completion_event" | stats avg(total_input_tokens + total_output_tokens) by agent_name
```

## 2026-12-09 Status

Full cognitive loop implementation restored. Metric emitters (`_emit_*` helpers) already accept `**extra` and merge it into the structured payload. The highest-leverage next code change is to pass `agent_name=self.config.agent_id` (and `launch_id` when available) from `BaseAgent._call_with_tools` into `run_tool_loop` so every completion, truncation, retry, and budget event is automatically attributed.

**Ready-to-apply wiring sketch** (zero further emitter changes once supplied):

```python
# in BaseAgent._call_with_tools
extra = {"agent_name": self.config.agent_id}
if "launch_id" in (payload or {}):  # when payload is in scope
    extra["launch_id"] = payload.get("launch_id")
return await run_tool_loop(..., metric_extra=extra)
```

Once the loop forwards `metric_extra` to every `_emit_*` call, dashboards can group cost and reliability by pipeline stage immediately. Unit tests can assert `getattr(rec, "agent_name", None) == expected` when the extra is supplied.

## Suggested Next Steps

1. **Per-agent cost attribution** — apply the wiring sketch above so `agent_name` and `launch_id` appear on every metric. This is the highest-leverage observability improvement available today.
2. **Prometheus / OTEL export** — persist the structured metrics to a time-series store for alerting (e.g., high truncation_ratio, rising retry rate, cost-per-completion).
3. **Dynamic truncation strategy** — when truncation_ratio > 3, prefer summarization over hard cut.
4. **Budget-aware tool selection** — expose remaining budget to agents so they can choose cheaper tools.
5. **Unit test coverage** — keep the existing tests (`test_cognitive_loop_*.py`) green when adding fields; extend one test to assert `agent_name` appears when supplied.

## References

- `src/agents/_base/cognitive_loop.py` — metric emission sites (`_emit_completion_metric` and siblings) and full loop
- `src/agents/_base/tests/test_cognitive_loop_*.py` — unit coverage
- `src/agents/_base/llm.py` — `estimate_cost_usd`
- `src/agents/_base/base_agent.py` — call site for `run_tool_loop`

---

*This document replaces the previous placeholder. Full loop restored 2026-12-09. Per-agent tagging is ready to be wired.*
