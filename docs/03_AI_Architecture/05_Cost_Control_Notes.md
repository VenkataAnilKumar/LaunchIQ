# Cost Control and Reliability Notes for CognitiveLoop

## Status

- 2026-11-05: Mid-loop cost budget enforcement (stops early, returns best text so far).
- 2026-11-07: Hard `max_tool_calls` (default 8) independent of cost, with clear warning log. Mid-loop budget check now runs after every API response.
- 2026-11-08: Soft INFO warning when estimated cost exceeds 80% of budget (budget_status=approaching). Structured extra payload for easy dashboarding.
- 2026-11-09: Optional reflection pass implemented. Reflection tokens are accumulated into the running estimate and the budget is re-checked; if exceeded, the original text is kept. Structured logs note the phase.
- 2026-11-10: Structured budget metric events (`metric=cognitive_loop_budget_event`) emitted for approaching and exceeded states. Consistent payload enables dashboard alerts without a metrics library.
- 2026-11-11: Structured tool-call metric events (`metric=cognitive_loop_tool_event`) emitted when the hard max_tool_calls limit is reached. Consistent payload enables dashboard alerts without a metrics library.
- 2026-11-12: `max_tool_calls` now flows correctly through BaseAgent._call_with_tools and is configurable per agent via AgentConfig.max_tool_calls.
- 2026-11-13: Reflection pass is now configurable per agent via AgentConfig.enable_reflection (default remains False).
- 2026-11-14: Structured reflection metric events (`metric=cognitive_loop_reflection_event`) emitted with change status, character counts, and delta. Enables quality and cost monitoring of the optional pass.
- 2026-11-15: Structured truncation metric events (`metric=cognitive_loop_truncation_event`) emitted when tool results are truncated. Enables monitoring of context pressure from large tool outputs.
- 2026-11-16: Soft budget approaching threshold is now configurable via LoopConfig.budget_approaching_threshold (default 0.8). Structured iteration metric events (`metric=cognitive_loop_iteration_event`) emitted when max_iterations is reached.
- 2026-11-17: Structured completion metric events (`metric=cognitive_loop_completion_event`) emitted on normal loop exits with iterations used and tool calls made.
- 2026-11-18: Unit test coverage added for the completion metric event.
- 2026-11-19: Structured tool error metric events (`metric=cognitive_loop_tool_error_event`) emitted when a tool executor raises an exception. Includes tool name and truncated error for reliability monitoring.
- 2026-11-20: Structured tool timeout metric events (`metric=cognitive_loop_tool_timeout_event`) emitted when a tool times out. Distinguishes slow tools from other errors; also still emits the general tool error metric with a timeout flag.
- 2026-11-21: Structured LLM retry metric events (`metric=cognitive_loop_retry_event`) emitted when an API call is retried after a transient failure. Completes observability for API reliability.
- 2026-11-23: Completion metric now includes estimated_cost_usd when a budget is configured, improving spend visibility on successful exits.
- 2026-11-24: Completion metric always includes estimated_cost_usd when any tokens were used, independent of budget configuration. Unit test added.
- 2026-11-25: Tool error and timeout metrics now include estimated_cost_usd when tokens have been used, improving failure-to-spend correlation.
- 2026-11-26: LLM retry metric now includes estimated_cost_usd when tokens have been used, improving retry-to-spend correlation.
- 2026-11-27: Iteration and tool-limit metrics now include estimated_cost_usd when tokens have been used, improving limit-to-spend correlation.
- 2026-11-28: Tool-limit and iteration metrics now include estimated_cost_usd when tokens have been used (implementation completed), improving limit-to-spend correlation.
- 2026-11-29: Truncation metric now includes estimated_cost_usd when tokens have been used, improving context-pressure-to-spend correlation.
- 2026-11-30: Truncation metric now includes truncation_ratio (fraction of content removed) for better quantification of context pressure.

## Rationale

Prevents runaway spend on long tool chains or repeated reflections while preserving partial useful output. The tool-call cap provides a second independent safety net even when token pricing estimates are imperfect. The configurable approaching signal and explicit metric events (budget, tool with cost, tool error with cost, tool timeout with cost, LLM retry with cost, reflection, truncation with cost and ratio, iteration with cost, and completion with cost) enable proactive HITL or alerting before a hard stop, and make successful outcomes, failures, retries, limits, context pressure, and actual costs measurable. Reflection is opt-in and budget-aware so quality improvements do not silently exceed limits. Per-agent tool budgets and reflection flags let higher-reasoning agents (strategy) use more tools or reflection without raising the global default. Reflection, truncation, iteration, completion, tool error, tool timeout, and retry metrics make the quality, context, loop-exhaustion, efficiency, reliability, and cost impact of the loop measurable.

## Suggested Next Steps

1. ~~Emit Prometheus-style metrics or structured events for budget approach / breach so dashboards can alert.~~ **Done 2026-11-10** (structured log events).
2. ~~Emit structured events for tool-call limit so dashboards can alert.~~ **Done 2026-11-11** (structured log events).
3. ~~Per-agent configurable tool-call budgets (strategy agent may need more than market).~~ **Done 2026-11-12** (AgentConfig.max_tool_calls).
4. ~~Make reflection configurable per agent (e.g., only strategy).~~ **Done 2026-11-13** (AgentConfig.enable_reflection).
5. ~~Structured reflection metric events for quality/cost tracking.~~ **Done 2026-11-14**.
6. ~~Structured truncation metric events for context pressure tracking.~~ **Done 2026-11-15**.
7. ~~Make soft budget threshold configurable and emit max-iterations metric.~~ **Done 2026-11-16**.
8. ~~Structured completion metric events for successful outcomes.~~ **Done 2026-11-17**.
9. ~~Unit test for completion metric.~~ **Done 2026-11-18**.
10. ~~Structured tool error metric events for reliability tracking.~~ **Done 2026-11-19**.
11. ~~Structured tool timeout metric events for slow-tool tracking.~~ **Done 2026-11-20**.
12. ~~Structured LLM retry metric events for transient API tracking.~~ **Done 2026-11-21**.
13. Include estimated cost in completion metric. **Done 2026-11-23 / 2026-11-24** (always when tokens used).
14. Include estimated cost in tool error and timeout metrics. **Done 2026-11-25**.
15. Include estimated cost in LLM retry metric. **Done 2026-11-26**.
16. Include estimated cost in iteration and tool-limit metrics. **Done 2026-11-27 / 2026-11-28** (implementation).
17. Include estimated cost in truncation metric. **Done 2026-11-29**.
18. Include truncation_ratio in truncation metric. **Done 2026-11-30**.
19. Optional: surface approaching status to the review UI for human awareness.
20. Add a quality eval for the reflection improvement.

## References

- `src/agents/_base/cognitive_loop.py` (`_emit_budget_metric`, `_emit_tool_metric`, `_emit_tool_error_metric`, `_emit_tool_timeout_metric`, `_emit_retry_metric`, `_emit_reflection_metric`, `_emit_truncation_metric`, `_emit_iteration_metric`, `_emit_completion_metric`, `run_tool_loop`, `CognitiveLoop`, `LoopConfig`)
- `src/agents/_base/base_agent.py` (`AgentConfig`, `_call_with_tools`)
- `src/agents/_base/tests/test_cognitive_loop_budget.py`
- `src/agents/_base/tests/test_cognitive_loop_max_tools.py`
- `src/agents/_base/tests/test_cognitive_loop_reflection.py`
- `src/agents/_base/tests/test_cognitive_loop_completion.py`
- `src/agents/_base/tests/test_cognitive_loop_tool_error.py`
- `src/agents/_base/tests/test_cognitive_loop_tool_timeout.py`
- `src/agents/_base/tests/test_cognitive_loop_retry.py`
- `src/agents/_base/tests/test_cognitive_loop_truncation_cost.py`
