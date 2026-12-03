# Cost Control & Reliability Observability Notes

**Status:** Active — structured metrics are emitting in production code paths.  
**Last updated:** 2026-12-03

## Purpose

The cognitive ReAct loop (`src/agents/_base/cognitive_loop.py`) is the shared execution engine for LaunchIQ agents. Cost and reliability controls must be observable so operators can:

- Correlate limit events (tool calls, iterations, truncation) with spend.
- Detect context pressure early.
- Track successful completion efficiency (iterations, tools, tokens).

All events use structured `logger.info(..., extra={"metric": "..."})` payloads for easy dashboard ingestion.

## Current Structured Metrics

| Metric | When Emitted | Key Fields |
|--------|--------------|------------|
| `cognitive_loop_completion_event` | Normal `end_turn` exit | `iterations_used`, `tool_calls_made`, `estimated_cost_usd`, `total_input_tokens`, `total_output_tokens` |
| `cognitive_loop_iteration_event` | Max iterations reached | `estimated_cost_usd` (when tokens used) |
| `cognitive_loop_tool_event` | Max tool calls reached | `estimated_cost_usd` (when tokens used) |
| `cognitive_loop_truncation_event` | Tool result truncated | `original_length`, `limit`, `truncation_ratio`, `estimated_cost_usd` |
| `cognitive_loop_retry_event` | LLM API retry | `estimated_cost_usd` (when tokens used) |
| `cognitive_loop_tool_error_event` | Tool execution error | `estimated_cost_usd` (when tokens used) |
| `cognitive_loop_tool_timeout_event` | Tool timeout | `estimated_cost_usd` (when tokens used) |
| `cognitive_loop_reflection_event` | Reflection pass run | Token accounting |
| `cognitive_loop_budget_event` | Soft/hard budget thresholds | Cost so far |

## Implementation Notes

- Cost estimation uses `estimate_cost_usd` from the LLM module (model-aware when available).
- Truncation ratio = `original_length / limit` quantifies context pressure from large tool outputs.
- Total input/output tokens on completion enable efficiency tracking independent of the hard budget.
- Soft budget warning (default 80%) emits before hard stop.
- All paths that exit early still attempt to return the best text generated so far.

## Suggested Next Steps

1. **Prometheus / OTEL export** — persist the structured metrics to a time-series store for alerting (e.g., high truncation_ratio, rising retry rate, cost-per-completion).
2. **Per-agent cost attribution** — tag events with `agent_name` / `launch_id` so product teams can see which pipeline stages dominate spend.
3. **Dynamic truncation strategy** — when truncation_ratio > 3, prefer summarization over hard cut.
4. **Budget-aware tool selection** — expose remaining budget to agents so they can choose cheaper tools.
5. **Unit test coverage** — keep the existing tests (`test_cognitive_loop_*.py`) green when adding fields; add a dashboard query example to this doc.

## References

- `src/agents/_base/cognitive_loop.py` — metric emission sites
- `src/agents/_base/tests/test_cognitive_loop_*.py` — unit coverage
- `src/agents/_base/llm.py` — `estimate_cost_usd`

---

*This document replaces the previous placeholder. All listed metrics are implemented as of the 2026-12-02 commits.*
