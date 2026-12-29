# Business Metrics View

[简体中文](../zh/业务指标视图.md) · [Signal catalog](signal-catalog.md) · [Operations](operations.md)

This document organizes the raw observability signals recorded in the [Signal Catalog](signal-catalog.md) into business-readable metrics, structured along three dimensions: Workflow, A2A-T, and Agent execution. Only the **Workflow overview perspective** spans multiple runs and changes over time, so it needs a time axis; every other metric is scoped to a **single workflow run** (one `workflow.id`) and is a snapshot of that run without a time dimension.

**Metric scope**: the business metrics of a single run are the numbers aggregated from its Trace — counts, durations, and token sums. **Attributes** such as the status / name / type / session / business domain / customer of the run, **details** such as the names and IDs of steps / substeps / messages, and **navigation entries** such as the event timeline and the run list serve the page header, filtering, and drill-down; they are not metrics, and their definitions are in the Signal Catalog.

**Computation principle**: the SDK only records raw facts as declared in YAML (Counters, Histograms, Spans, Logs); derived metrics such as ratios and percentiles are always computed in the storage / query backend. Ratios cannot be re-aggregated across instances / dimensions (only Counters / Histograms are additive); changing a definition only requires a backend query change, not an SDK release.

**Implementation status**: The formulas and per-run views below are proposed query definitions. This Python SDK records signals; it does not implement these dashboards or make a trace backend aggregate arbitrary business metrics. This repository does not ship a full local Prometheus / Jaeger / OpenSearch stack or query service; it includes a minimal Collector example in [`examples/local-collector/`](../../examples/local-collector/) for local OTLP inspection only. Check the actual query service and storage capabilities before relying on a view. A workflow ID need not map one-to-one to a trace, and exemplars are sampled and backend-dependent; neither can be assumed to provide every execution. The formulas use short names as pseudocode: verify the names and labels produced by your Collector and Prometheus translation. For example, Python exports the OTel names `gen_ai.agent.a2at.workflow.count`, `gen_ai.agent.a2at.workflow.duration`, and `gen_ai.client.inference.usage.input_tokens` / `gen_ai.client.inference.usage.output_tokens` for `workflow.count`, `workflow.duration`, and `input_tokens` / `output_tokens` respectively. The meter provider uses `TraceBasedExemplarFilter`; passing `span=` to `observe.metric(...)` lets a measurement carry the sampled trace context, but exemplar visibility still depends on sampling, the metric exporter, the Collector, and the backend. Retention is whatever your own backend is configured for.

**Success / failure determination**: terminal states are written to Traces / Logs by the application when a step, substep, or A2A-T message ends, using the same values as the metric dimensions — `success` / `failed` for `workflow.step.status` / `substep.status`, `completed` / `failed` / `cancelled` for `task.status`, and the conventional values of `negotiation.result`, `notification.result` (`sent` / `failed`), and `authorization.result` (`allowed` / `denied` / `error`). A single run reads these attributes directly; a Span that is still in progress carries a runtime state (`active` / `running`). A Span whose terminal state was never updated keeps its runtime value, in which case the Span status (error) or `error.type` is used. In Python, update these attributes with `span.attributes(...)` before the span ends; ending a span does not infer a business outcome.

**Counting rule for A2A protocol spans**: The proposed queries count the SERVER side to avoid duplicates and use CLIENT for special outbound calls. This requires actual instrumentation to produce and correlate the relevant spans — for example, the optional `a2a/` adapter enriches spans created by the official A2A SDK plugins rather than creating a second set. Stream events can use different relationships; verify real traces and span links. Missing sides or token attributes do not imply zero or complete data.

## Verify sources before use

For each view, check whether the application recorded the required counts, durations, terminal states and token attributes, whether the Collector retained them and whether the backend supports the query. `P` denotes an illustrative window rather than a complete executable PromQL expression; replace metric names, labels, windows and aggregation with values for the actual backend. Handle a zero denominator, missing data, short-lived instance restarts and unsampled traces explicitly; missing values are not automatically zero.

## Dimension structure

```
Workflow         ├── Overview ──────────────── Across runs, period over period by natural period (day / week / month / quarter / year): run count · success rate · automation rate · E2E duration · token cost per run
                 ├── Single workflow ───────── Summary of one run: E2E duration · step count · step success rate · A2A-T message count · participating agent count · tokens
                 └── Step metrics ──────────── Steps of the run: step count · duration · tokens · failure count · slowest duration

A2A-T            ├── A2A-T extensions ──────── A2A-T messages of the run — task · negotiation · notification · authorization: counts · success rates · rounds · tokens
                 └── A2A protocol operations ─ Protocol calls of the run: call count · duration · error rate · time to first event · tokens

Agent execution  ├── All agents ────────────── Agents participating in the run: agent count · substep count · substep success rate · total duration · tokens
                 └── Single agent ──────────── This agent within the run: substep success rate · owned step count · A2A call count · tokens
```

## Workflow dimension

### Workflow overview perspective

The overall performance of multiple runs, viewed by **natural period** (day / week / month / quarter / year): group by `workflow.type` to compare workflow types, split by `workflow.status` to compare terminal states, and compare with the previous period of the same length (period over period). Periods align to calendar boundaries in the business time zone (00:00 of each day, Monday, the 1st, the 1st of the quarter's first month, January 1st) and are evaluated at the end of the period with the period's actual length `P` as the window; the previous period uses its own length with `offset P`; a period in progress compares only the elapsed part. Ratios and percentiles must be computed once after summing Counters / histogram buckets over the whole period — never as an average of daily ratios; a daily value is one sample of the daily recording rule (aligned to midnight in the business time zone), and weekly / monthly / quarterly / yearly values are obtained by summing daily values.

| Business metric | Computation (example) | Source signal | Acquisition |
|---|---|---|---|
| Workflow run count | `sum by (workflow.type) (increase(workflow.count[P]))`; adding `workflow.status` to `by` splits completed / failed / cancelled; period-over-period change = current − previous, change rate = (current − previous) ÷ previous | `workflow.count` | Direct read |
| Business success rate | `sum by (workflow.type) (increase(workflow.count{workflow.status="completed"}[P])) ÷ sum by (workflow.type) (increase(workflow.count[P]))`; period-over-period change = current − previous, expressed in percentage points | `workflow.count` | Ratio aggregation |
| Automation rate | Runs completed without human intervention ÷ total runs: `sum by (workflow.type) (increase(workflow.count{workflow.automated="true"}[P])) ÷ sum by (workflow.type) (increase(workflow.count[P]))`; period-over-period change = current − previous, expressed in percentage points. `workflow.automated` is an optional run-level boolean dimension set by the application at the terminal state; runs without it count as not automated; which step handed off to a human in a single run is shown under "Human handoff steps" | `workflow.count` | Ratio aggregation |
| E2E duration | `histogram_quantile(0.95, sum by (workflow.type, le) (increase(workflow.duration_bucket[P])))`, one p95 per workflow type; adding `workflow.status` to `by` splits completed / failed / cancelled into one p95 each; change rate = (current − previous) ÷ previous | `workflow.duration` | Percentile aggregation |
| Token cost per workflow | All-types total: `sum(increase(input_tokens[P])) + sum(increase(output_tokens[P]))` ÷ `sum(increase(workflow.count[P]))`, where the numerator covers the tokens of all agents. Per workflow type: the token metrics carry no `workflow.type` dimension, so Prometheus cannot provide it; sum `usage.input_tokens` / `usage.output_tokens` over the Traces of the period's runs (see token consumption under Single workflow), group by `workflow.type`, and divide by that type's run count; change rate = (current − previous) ÷ previous | Token metrics ÷ `workflow.count` (total); A2A protocol Spans (per type) | Cross-metric ratio (total); Trace aggregation (per type) |

### Single workflow

Summary metrics of one run (one `workflow.id`), from the root Span and the Spans under that Trace; see Step metrics, the A2A-T dimension, and the Agent execution dimension for the breakdown.

| Business metric | Computation (example) | Source signal | Acquisition |
|---|---|---|---|
| E2E duration | Duration of the root Span (start → terminal state); compare with the `workflow.duration` Exemplar of that `trace_id` when the backend records one | `workflow` Trace / `workflow.duration` | Trace aggregation / Exemplar query |
| Step count | Number of `step.<name>` child Spans under the root Span | `step.<name>` Trace | Trace aggregation |
| Step success rate | (step count − failed step count) ÷ step count; the failed step count is the number of `step.<name>` Spans with `workflow.step.status="failed"`, or, when the terminal state was never written, the number of `step.<name>` Spans whose status is error (see Step metrics) | `step.<name>` Trace | Trace aggregation |
| Human handoff steps | The `step.<name>` Spans with `workflow.step.automated="false"` and the `substep.<name>` Spans with `substep.automated="false"` under that Trace, listing the step / substep names; explains why the run has `workflow.automated="false"` | `step.<name>` / `substep.<name>` Trace | Trace aggregation |
| A2A-T message count | Number of A2A protocol Spans carrying `extension.name` under that Trace | A2A protocol Spans | Trace aggregation |
| Participating agent count | Distinct `gen_ai.agent.name` (`substep.<name>` / A2A protocol Spans) and `workflow.step.owner_agent` under that Trace | `substep.<name>` / `step.<name>` / A2A protocol Spans | Trace aggregation |
| Token consumption | Sum of the Spans carrying `usage.input_tokens` / `usage.output_tokens` under that Trace | A2A protocol Spans | Trace aggregation |

### Step metrics

Step-level metrics of the run: the `step.<name>` child Spans under the root Span.

| Business metric | Computation (example) | Source signal | Acquisition |
|---|---|---|---|
| Step count | Number of `step.<name>` child Spans | `step.<name>` Trace | Trace aggregation |
| Step duration | Duration of each `step.<name>` Span, by `workflow.step.name` | `step.<name>` Trace | Trace aggregation |
| Slowest step duration | Maximum of the `step.<name>` durations | `step.<name>` Trace | Trace aggregation |
| Step token consumption | For each `step.<name>` Span, the sum of the Spans under it (child Spans included) carrying `usage.input_tokens` / `usage.output_tokens`, by `workflow.step.name`; the share of the run's total tokens can be derived per step | A2A protocol Spans / `step.<name>` Trace | Trace aggregation |
| Failed step count | Number of `step.<name>` Spans with `workflow.step.status="failed"`; when the terminal state was never written, the number of `step.<name>` Spans whose status is error | `step.<name>` Trace | Trace aggregation |

## A2A-T dimension

The A2A protocol Spans under the run's Trace. Success / failure reads the terminal-state attributes on the Spans — `task.status`, `negotiation.result`, `notification.result`, and `authorization.result` — written by the application when message handling ends; where they were never written, the Span status / `error.type` is used. Tokens come from `usage.input_tokens` / `usage.output_tokens` on the Spans.

### A2A-T extensions

Four categories by `extension.name`; for each, the message count, success rate, and tokens.

| Business metric | Computation (example) | Source signal | Acquisition |
|---|---|---|---|
| A2A-T message count | Number of A2A protocol Spans carrying `extension.name` under that Trace, grouped by `extension.name` | A2A protocol Spans | Trace aggregation |
| Task-T task count | Filter by `extension.name="task-t"`, count grouped by `task.type` | A2A protocol Spans | Trace aggregation |
| Task-T failed task count | Number of Task-T Spans with `task.status!="completed"`; when the terminal state was never written, the number of Spans whose status is error | A2A protocol Spans | Trace aggregation |
| Task-T task success rate | (Task-T task count − Task-T failed task count) ÷ Task-T task count, grouped by `task.type` | A2A protocol Spans | Trace aggregation |
| Negotiation-T negotiation count | Filter by `extension.name="negotiation-t"`, count distinct `negotiation.id`, grouped by `negotiation.result` | A2A protocol Spans | Trace aggregation |
| Negotiation-T negotiation rounds | `negotiation.total_rounds` of each `negotiation.id` | A2A protocol Spans | Trace aggregation |
| Negotiation-T negotiation success rate | Negotiations with `negotiation.result="accepted"` ÷ Negotiation-T negotiation count | A2A protocol Spans | Trace aggregation |
| Notification-T notification count | Filter by `extension.name="notification-t"`, count grouped by `notification.topic` | A2A protocol Spans | Trace aggregation |
| Notification-T failed notification count | Number of Notification-T Spans with `notification.result="failed"`; when the terminal state was never written, the number of Spans whose status is error | A2A protocol Spans | Trace aggregation |
| Notification-T notification success rate | (Notification-T notification count − Notification-T failed notification count) ÷ Notification-T notification count, grouped by `notification.topic` | A2A protocol Spans | Trace aggregation |
| Authorization-T authorization count | Filter by `extension.name="authorization-t"`, count grouped by `authorization.stage` / `authorization.policy.operation.type` | A2A protocol Spans | Trace aggregation |
| Authorization-T denial count | Number of Authorization-T Spans whose `authorization.result` is `denied` / `error`; when the terminal state was never written, the number of Spans whose status is error | A2A protocol Spans | Trace aggregation |
| Authorization-T pass rate | (Authorization-T authorization count − Authorization-T denial count) ÷ Authorization-T authorization count, grouped by `authorization.policy.operation.type` | A2A protocol Spans | Trace aggregation |
| A2A-T message success rate | Total of the four categories: (A2A-T message count − sum of the four failed / denied counts above) ÷ A2A-T message count | A2A protocol Spans | Trace aggregation |
| Task-T token consumption | Filter by `extension.name="task-t"`, sum `usage.input_tokens` / `usage.output_tokens`, grouped by `task.type` | A2A protocol Spans | Trace aggregation |
| Negotiation-T token consumption | Same as above with `extension.name="negotiation-t"`, grouped by `negotiation.id` / `negotiation.result` | A2A protocol Spans | Trace aggregation |
| Notification-T token consumption | Same as above with `extension.name="notification-t"`, grouped by `notification.topic` | A2A protocol Spans | Trace aggregation |
| Authorization-T token consumption | Same as above with `extension.name="authorization-t"`, grouped by `authorization.stage` / `authorization.policy.operation.type` | A2A protocol Spans | Trace aggregation |

### A2A protocol operations

All A2A protocol Spans under the run's Trace (including those without an extension).

| Business metric | Computation (example) | Source signal | Acquisition |
|---|---|---|---|
| Protocol call count | Number of A2A protocol Spans under that Trace, grouped by `operation.name` | A2A protocol Spans | Trace aggregation |
| Call duration | Duration of each A2A protocol Span, by `operation.name` | A2A protocol Spans | Trace aggregation |
| Call error count | Number of calls whose Span status is error, grouped by `error.type` | A2A protocol Spans | Trace aggregation |
| Call error rate | Call error count ÷ protocol call count, grouped by `operation.name` | A2A protocol Spans | Trace aggregation |
| Streaming event count | Number of child `-event` Spans under `SendStreamingMessage` (SERVER side) | `SendStreamingMessage*` Trace | Trace aggregation |
| Streaming time to first event | Time from the start of the streaming parent Span to the start of its first child `-event` Span | `SendStreamingMessage` / `-event` Spans in one Trace | Trace aggregation |
| Push notification count | Number of `SendPushNotification` Spans and, among them, the number whose Span status is error | `SendPushNotification` Trace | Trace aggregation |
| Call tokens | Sum of `usage.input_tokens` / `usage.output_tokens` per call by `task_id` / `message_id`, refinable by `gen_ai.provider.name` / `gen_ai.response.model` | A2A protocol Spans | Trace aggregation |

## Agent execution dimension

The agents participating in the run's Trace, from `workflow.step.owner_agent` of `step.<name>`, `gen_ai.agent.name` of `substep.<name>`, and `gen_ai.agent.name` of A2A protocol Spans.

### All agents

Summary metrics for all agents participating in the run, one row per agent.

| Business metric | Computation (example) | Source signal | Acquisition |
|---|---|---|---|
| Participating agent count | Distinct `gen_ai.agent.name` (`substep.<name>` / A2A protocol Spans) and `workflow.step.owner_agent` | `substep.<name>` / `step.<name>` / A2A protocol Spans | Trace aggregation |
| Substep count per agent | Number of `substep.<name>` Spans, grouped by `gen_ai.agent.name` | `substep.<name>` Trace | Trace aggregation |
| Failed substep count per agent | Number of `substep.<name>` Spans with `substep.status="failed"`, or, when the terminal state was never written, whose status is error; grouped by `gen_ai.agent.name` | `substep.<name>` Trace | Trace aggregation |
| Substep success rate per agent | (substep count − failed substep count) ÷ substep count, grouped by `gen_ai.agent.name` | `substep.<name>` Trace | Trace aggregation |
| Total substep duration per agent | Sum of the `substep.<name>` durations, grouped by `gen_ai.agent.name` | `substep.<name>` Trace | Trace aggregation |
| Owned step count per agent | Number of `step.<name>` Spans, grouped by `workflow.step.owner_agent` | `step.<name>` Trace | Trace aggregation |
| Token consumption per agent | Sum of `usage.input_tokens` / `usage.output_tokens` over the A2A protocol Spans carrying `gen_ai.agent.name`, grouped by agent | A2A protocol Spans | Trace aggregation |

### Single agent

One agent in the run (`gen_ai.agent.name="<name>"`).

| Business metric | Computation (example) | Source signal | Acquisition |
|---|---|---|---|
| Substep count | Count of the filtered `substep.<name>` Spans; duration by `substep.name` | `substep.<name>` Trace | Trace aggregation |
| Substep token consumption | For each `substep.<name>` Span, the sum of the Spans under it (child Spans included) carrying `usage.input_tokens` / `usage.output_tokens`, by `substep.name` | A2A protocol Spans / `substep.<name>` Trace | Trace aggregation |
| Failed substep count | Number of substeps with `substep.status="failed"`; when the terminal state was never written, the number of substeps whose Span status is error | `substep.<name>` Trace | Trace aggregation |
| Substep success rate | (substep count − failed substep count) ÷ substep count | `substep.<name>` Trace | Trace aggregation |
| Owned step count | Number of `step.<name>` with `workflow.step.owner_agent="<name>"` and, among them, the failed count | `step.<name>` Trace | Trace aggregation |
| A2A call count | Number of A2A protocol Spans carrying `gen_ai.agent.name="<name>"`, grouped by `extension.name` / `operation.name`; error count grouped by `error.type` | A2A protocol Spans | Trace aggregation |
| Token consumption | Sum of `usage.input_tokens` / `usage.output_tokens` over the above A2A Spans, refinable by `gen_ai.provider.name` / `gen_ai.response.model` / `gen_ai.operation.name` | A2A protocol Spans | Trace aggregation |

## Acquisition methods

| Acquisition | Where it runs | Description |
|---|---|---|
| Direct read | Prometheus/Thanos | Read the Counter value of `increase()` over the whole period at the end of the natural period, grouped by dimensions |
| Ratio aggregation | Prometheus/Thanos | Evaluate `increase()` over the whole period at the end of the natural period and divide two series from the same source (for example, completed ÷ total) |
| Percentile aggregation | Prometheus/Thanos | Sum `_bucket` over the whole period, then compute p50 / p95 / p99 with `histogram_quantile` |
| Cross-metric ratio | Prometheus/Thanos | Divide series from different metrics after `increase()` over the whole period |
| Exemplar query | Prometheus | Query `/api/v1/query_exemplars` with a metric selector and time range, then inspect returned exemplar labels for a trace; only some samples have exemplars, and they are not a source of terminal states |
| Trace aggregation | Jaeger or another trace backend | Locate the root Span by `workflow.id` and count the Spans under its Trace, with their durations and statuses; A2A protocol Spans are taken from the SERVER side only (see the counting rule); `-event` / `-end` Spans are children of the streaming / subscription call and are correlated through parent-child trace context, and A2A calls are correlated by `task_id` |

## Cross-dimension drill-down

- **Metric ↔ single run**: When an exemplar is available, a backend may support drill-down to its trace. Coverage is sampled and limited; mapping traces to workflow IDs requires application-specific correlation and cannot be assumed one-to-one.
- **Overview → single run**: After locating a workflow type and a period in the overview, filter the run list (the `workflow` Log) by `workflow.type` / `workflow.status` to find the specific runs in that period and open the single-run view.
- **Correlation within a run**: The Step, A2A-T, and Agent metric groups share one Trace, tied together by `workflow.id`; `workflow.step.id` relates step and substep logs, and `task_id` / `message_id` relate A2A calls.
- **Typical diagnosis path**: Overview success rate drops → locate the workflow type by `workflow.type` → filter failed runs in the run list by `workflow.status="failed"` → in the single run: Step metrics show which step is in error → Agent execution shows which substep of the agent owning that step is in error → A2A-T shows which A2A-T message sent from that substep failed (`error.type`) → check whether the token consumption of that call is abnormal.
- **Automation-rate attribution path**: Overview automation rate drops → filter the runs that involved human intervention in the run list by `workflow.automated="false"` → in the single run: "Human handoff steps" shows which step / substep is marked `automated="false"` → compare with the agent and substeps owning that step to confirm where the handoff was triggered.

## References

- [Signal Catalog](signal-catalog.md): raw signal definitions, attribute allowlists, and value ranges
- [API Reference](api-reference.md): `observe.metric(...)`, `span.attributes(...)`, and Python API names
- [Integration Coverage](integration-coverage.md): what the automated tests do and do not validate
- [`examples/local-collector/`](../../examples/local-collector/): minimal local Collector example for inspecting OTLP exports (not a storage or dashboard stack)
