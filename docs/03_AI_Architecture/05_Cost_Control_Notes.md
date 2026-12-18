# Cost Control & Reliability Observability Notes

**Status:** Active — full cognitive loop restored; per-agent attribution wired for agent_name; optional launch_id support added and adopted across all pipeline agents; tool success metric covered by unit test; launch_id propagation covered by unit test; tool_success_ratio added to completion metric; tool_success_count added to completion metric.  
**Last updated:** 2026-12-18

## Purpose

The cognitive ReAct loop (`src/agents/_base/cognitive_loop.py`) is the shared execution engine for LaunchIQ agents. Cost and reliability controls must be observable so operators can:

- Correlate limit events (tool calls, iterations, truncation) with spend.
- Detect context pressure early.
- Track successful completion efficiency (iterations, tools, tokens).
- Attribute cost and reliability events to specific pipeline stages (agent + launch).
- Monitor tool success rate and result volume alongside errors.

All events use structured `logger.info(..., extra={"metric": "..."})` payloads for easy dashboard ingestion. Emitters accept `**extra`, so `agent_name` and `launch_id` can be included as soon as the loop call sites pass them.

## Current Structured Metrics

| Metric | When Emitted | Key Fields |
|--------|--------------|------------|
| `cognitive_loop_completion_event` | Normal `end_turn` exit or early stop | `iterations_used`, `tool_calls_made`, `tool_success_ratio`, `tool_success_count`, `estimated_cost_usd`, `total_input_tokens`, `total_output_tokens`, `agent_name` (+ any extra such as `launch_id`) |
| `cognitive_loop_iteration_event` | Max iterations reached | `estimated_cost_usd` (when tokens used), `agent_name` |
| `cognitive_loop_tool_event` | Max tool calls reached | `estimated_cost_usd` (when tokens used), `agent_name` |
| `cognitive_loop_truncation_event` | Tool result truncated | `original_length`, `limit`, `truncation_ratio`, `estimated_cost_usd`, `agent_name` |
| `cognitive_loop_retry_event` | LLM API retry | `estimated_cost_usd` (when tokens used), `agent_name` |
| `cognitive_loop_tool_error_event` | Tool execution error | `estimated_cost_usd` (when tokens used), `agent_name` |
| `cognitive_loop_tool_success_event` | Tool execution success | `tool_name`, `result_chars` (after truncation), `estimated_cost_usd`, `agent_name` |
| `cognitive_loop_tool_timeout_event` | Tool timeout | `estimated_cost_usd` (when tokens used), `agent_name` |
| `cognitive_loop_reflection_event` | Reflection pass run | Token accounting, `agent_name` |
| `cognitive_loop_budget_event` | Soft/hard budget thresholds | Cost so far, `budget_status`, `agent_name` |

## Implementation Notes

- Full production `run_tool_loop` restored on 2026-12-09 (replaces prior placeholder).
- Cost estimation uses `estimate_cost_usd` from the LLM module (model-aware when available).
- Truncation ratio = `original_length / limit` quantifies context pressure from large tool outputs.
- Total input/output tokens on completion enable efficiency tracking independent of the hard budget.
- Soft budget warning (default 80%) emits before hard stop.
- All paths that exit early still attempt to return the best text generated so far.
- Metric helpers already forward `**extra` into the structured payload.
- **2026-12-10:** `BaseAgent._call_with_tools` now supplies `metric_extra={"agent_name": self.config.agent_id}` so every event is automatically attributed by agent. Dashboards can group by `agent_name` immediately.
- **2026-12-11:** BaseAgent now merges optional `self._metric_extra` (set by concrete agents from payload, e.g. `{"launch_id": ...}`) into the metric extras. AudienceInsightAgent demonstrates the pattern. Enables per-launch grouping with zero further emitter changes.
- **2026-12-13:** The launch_id pattern is now adopted in all remaining pipeline agents (market_intelligence, launch_strategy, content_generation, analytics_feedback). Full per-launch attribution is available across the pipeline.
- **2026-12-14:** Added unit test coverage for `cognitive_loop_tool_success_event` (tool_name + result_chars). The event was already emitted; the test and documentation table entry complete the observability surface.
- **2026-12-15:** Added unit test coverage verifying that `launch_id` (and `agent_name`) from `metric_extra` appear in the structured completion metric payload. Confirms end-to-end attribution wiring.
- **2026-12-16:** Added `tool_success_ratio` (successful tool calls / total tool calls) to the completion event for at-a-glance reliability observability. Unit test covers the field.
- **2026-12-18:** Added `tool_success_count` (absolute successful tool calls) to the completion event, complementing the ratio for full success picture without recomputation. Unit test covers the field.

## Sample Dashboard Queries (log-based)

```
# High truncation pressure by agent
metric="cognitive_loop_truncation_event" AND truncation_ratio > 3 | stats count by agent_name

# Cost per successful completion by agent
metric="cognitive_loop_completion_event" | stats avg(estimated_cost_usd) by agent_name

# Cost per launch (when launch_id is present)
metric="cognitive_loop_completion_event" | stats avg(estimated_cost_usd) by launch_id

# Retry rate by agent
metric="cognitive_loop_retry_event" | stats count by agent_name

# Tool success vs error rate
metric="cognitive_loop_tool_success_event" OR metric="cognitive_loop_tool_error_event" | stats count by metric, agent_name

# Tool success ratio by agent
metric="cognitive_loop_completion_event" | stats avg(tool_success_ratio) by agent_name

# Tool success count by agent
metric="cognitive_loop_completion_event" | stats avg(tool_success_count) by agent_name

# Budget soft-warning frequency
metric="cognitive_loop_budget_event" AND budget_status="approaching" | stats count by agent_name

# Efficiency: tokens per completion
metric="cognitive_loop_completion_event" | stats avg(total_input_tokens + total_output_tokens) by agent_name
```

## 2026-12-18 Status

Per-agent attribution for `agent_name` is live. Optional `launch_id` attribution is now supported and adopted in every pipeline agent. Concrete agents set `self._metric_extra = {"launch_id": payload.get("launch_id")}` before calling the loop. Dashboards can group by both `agent_name` and `launch_id` immediately. Tool success metric is covered by a unit test. Launch_id propagation through metric_extra is now covered by a unit test. Tool success ratio is now included in the completion metric and covered by a unit test. Tool success count is now included in the completion metric and covered by a unit test.

## Suggested Next Steps

1. **Prometheus / OTEL export** — persist the structured metrics to a time-series store for alerting (e.g., high truncation_ratio, rising retry rate, cost-per-completion, tool error rate, low tool_success_ratio).
2. **Dynamic truncation strategy** — when truncation_ratio > 3, prefer summarization over hard cut.
3. **Budget-aware tool selection** — expose remaining budget to agents so they can choose cheaper tools.
4. **Unit test coverage** — extend a base agent or cognitive loop test to assert `launch_id` appears in the structured extra when set on the instance (success metric coverage added 2026-12-14; launch_id propagation coverage added 2026-12-15; tool_success_ratio coverage added 2026-12-16; tool_success_count coverage added 2026-12-18).

## References

- `src/agents/_base/cognitive_loop.py` — metric emission sites (`_emit_*` helpers) and full loop; accepts `metric_extra`
- `src/agents/_base/tests/test_cognitive_loop_*.py` — unit coverage (including tool success, launch_id, tool_success_ratio, and tool_success_count tests)
- `src/agents/_base/llm.py` — `estimate_cost_usd`
- `src/agents/_base/base_agent.py` — call site for `run_tool_loop` (now supplies agent_name + optional launch_id)
- `src/agents/*/agent.py` — all pipeline agents now set `_metric_extra` from payload launch_id

---

*This document replaces the previous placeholder. Full loop restored 2026-12-09. Per-agent tagging for agent_name wired 2026-12-10. Optional launch_id support added 2026-12-11. Adopted across all agents 2026-12-13. Tool success metric documented and unit-tested 2026-12-14. Launch_id propagation unit-tested 2026-12-15. Tool success ratio added to completion metric and unit-tested 2026-12-16. Tool success count added to completion metric and unit-tested 2026-12-18.*
