# OpenAN Observability SDK for Python: Development Guide

[简体中文](../zh/开发指南.md) · [Documentation index](README.md) · [API Reference](api-reference.md) · [Configuration](configuration.md) · [Signal catalog](signal-catalog.md) · [OTel mapping](otel-mapping.md) · [Operations](operations.md) · [Durable tasks](durable-task-context.md)

This guide covers package development, signal definitions, and the expected contribution format.

## 1. Prerequisites and installation

- Python 3.10 or later
- Git
- A reachable OpenTelemetry Collector when exporting telemetry

Install the package in editable mode from the repository root:

```powershell
python -m pip install -e .
```

The package uses OpenTelemetry Python for signal APIs and OTLP exporters. It supports OTLP/gRPC and OTLP/HTTP with protobuf.

## 2. Package layout

| Path | Purpose |
|---|---|
| `src/openan_observability_sdk/config.py` | Public settings, environment resolution, PEM/DER certificate handling, and diagnostics |
| `src/openan_observability_sdk/definitions.py` | Loads and indexes signal YAML files and derives A2A span attribute sets |
| `src/openan_observability_sdk/_attributes.py`, `_validation.py` | Internal validation, conversion, redaction, and fixed diagnostic reasons |
| `src/openan_observability_sdk/observability.py` | Validates and records traces, metrics, and logs; low-level A2A enrich/borrow |
| `src/openan_observability_sdk/span.py` | `ObservationSpan` handle, status, error event, and ownership rules |
| `src/openan_observability_sdk/sdk.py` | Creates and manages OpenTelemetry providers, OTLP exporters, runtime diagnostics, hard-deadline flush, and exporter updates |
| `src/openan_observability_sdk/logging_handler.py` | Standard-library `logging.Handler` bridge (`OpenanLoggingHandler`, `OPENAN_MARKER_ATTRIBUTE`) |
| `src/openan_observability_sdk/signal_names.py` | `SignalNames` constants matching the Java class |
| `src/openan_observability_sdk/propagation.py`, `task_trace_context.py` | W3C trace propagation helpers (including callback/executor wrapping) and the durable task carrier |
| `src/openan_observability_sdk/a2a_stream_cancellation.py` | `A2AStreamCancellation` span processor |
| `src/openan_observability_sdk/config/` | Packaged A2A-T, workflow, and agent definitions |
| `tests/` | Self-contained unittest suite using in-memory/fake exporters |
| `examples/` | Runnable workflow/agent, HTTP and trace-context propagation, and logging examples |
| `doc/` | English and Chinese API, development, configuration, signal catalog, OTel mapping, operations, and durable-task documentation |

The supported public API is exported from `openan_observability_sdk`. Names beginning with an underscore are implementation details. This package ports the Java core SDK module and provides the standard-library `OpenanLoggingHandler` in place of the Java Log4j2 appender; the Java-only A2A adapter (`observability-sdk-a2a-java`) is intentionally not ported. Python has no Java `Executor` interface: use `concurrent.futures.Executor` with `TraceContextPropagation.wrap_executor()`. The package does not provide durable task storage.

## 3. Initialize and close the SDK

Create the SDK once for the application process. Close it during application shutdown. Use `flush()` before a short-lived process exits so queued telemetry has a chance to export.

```python
from openan_observability_sdk import ObservabilitySdk, SdkConfig

with ObservabilitySdk.start(SdkConfig(service_name="diagnosis-agent")) as sdk:
    observe = sdk.observe()
    # Record application signals.
    if not sdk.flush(timeout=10):
        raise RuntimeError("OTLP flush failed or timed out")
```

Call `set_enabled(False)` to stop creating new SDK signals at runtime. Spans created before the switch can still be ended and exported. `close()` is idempotent and does not clear the enabled switch.

`runtime_status()` reports `enabled`, `closed`, and `reconfiguring`; `signal_definition_versions()` returns the bundled YAML versions; `diagnostic_summary()` exposes the active non-secret export settings, their sources, and `sdkVersion` (headers, paths, and TLS material are omitted); `export_failure_counts()` reports cumulative per-signal export failures that are never reset by flush or updates. Low-level providers are available through `get_tracer_provider()`, `get_meter_provider()`, `get_logger_provider()`, matching properties, and `providers`. Java exposes one `openTelemetry()` object; Python exposes these three providers separately. `close()` shuts down providers and exporters, cleans up the active configuration's temporary PEM file, is idempotent, and does not clear the enabled switch.

`SdkConfig` and `BatchConfig` durations are seconds; environment duration variables remain milliseconds. `metric_interval` must be at least 1 ms. Current OpenTelemetry Python batch processors may ignore `export_timeout_millis`, so `BatchConfig.export_timeout` is not a reliable export deadline. A zero batch export timeout maps to 30000 ms. `SdkConfig.export_timeout` is passed to the OTLP exporters; a zero SDK export timeout maps to one year (365 days) as a practical approximation of Java's "no deadline", because `None` would fall back to the environment/default. The periodic metric reader's export timeout uses `SdkConfig.export_timeout` with zero mapped to 30000 ms. `flush(timeout)` uses daemon threads and a hard deadline; a timed-out provider flush may continue in the background. Environment headers are percent-decoded (`+` becomes a space); explicit headers are raw and normalized to lowercase names. `trusted_certificate` accepts PEM, a PEM bundle, or a DER X.509 CA and requires `https`; a blank environment value is unset, and DER is converted to a temporary PEM file for HTTP/protobuf that is cleaned up on close or replacement. Client certificates and keys are PEM only and must be supplied together. The tracer, meter, and logger use instrumentation scope `a2at.observability`.

Application logs can be bridged with `OpenanLoggingHandler` (see the [API reference](api-reference.md#openanlogginghandler-standard-library-logging)). Attach it to a dedicated logger, optionally gate records with `marker`, and remove and close the handler before flushing or closing the SDK; closing the handler never closes the SDK.

## 4. Record signal categories

### 4.1 A2A / A2A-T

A2A request spans use `CLIENT` or `SERVER`. A2A-T message spans and message logs require `extension.name`, which selects the extension attributes:

A2A trace names follow JSON-RPC method names, including `SendMessage`, `SendStreamingMessage`, `SubscribeToTask`, and `GetTask`. `GetExtendedAgentCard` and `SendPushNotification` are client-only. `SendStreamingMessage-event`/`-end` and `SubscribeToTask-event`/`-end` are ordinary parent/child spans: they use the supplied parent or the current context, never root+Link, and become roots when no valid context exists. `SendMessage`/`SendStreamingMessage` merge the selected extension's span attributes; `SendStreamingMessage-event`/`-end` and `SendPushNotification` accept only `extension.name`; `SubscribeToTask-event`/`-end` and other A2A names reject extensions. Event spans use the stream-event attribute set. Message logs use the configured name `message`.

| `extension.name` | Example attributes |
|---|---|
| `task-t` | `task.type`, `task.object` |
| `negotiation-t` | `negotiation.id`, `negotiation.round`, `negotiation.result`, `negotiation.performative` |
| `notification-t` | `notification.topic`, `push.notification.url` |
| `authorization-t` | `authorization.stage`, `authorization.policy.operation.type` |

Task-T spans, message logs, `task.duration`, and `task.count` require a non-blank `task.type`. Task metrics also accept the optional `task.status` result dimension. All duration metrics are in seconds. Extensions export their terminal result fields on trace/log (`task.status`, `notification.result`, `authorization.result`). Workflow, step, and substep automation flags (`workflow.automated`, `workflow.step.automated`, `substep.automated`) are boolean attributes; `workflow.automated` is also a workflow metric dimension, while step/substep automation flags are trace/log only. The agent lifecycle log is `agent.lcm`.

Payload and redaction policy is controlled by `capture_a2a_payloads` (default `True`) and `redact_sensitive_data` (default `False`). With capture disabled, A2A `request`/`response` attributes are omitted from trace, enrich, `span.attributes()`, and structured logs after full validation; structured `message` log bodies become `[REDACTED]`. Other logs and exception messages are unaffected. With redaction enabled, credentials and URLs are cleaned (2048-character limit for normal values, 16384 for payloads with quotes preserved), and general-log keys matching the sensitive-key pattern are masked as a whole. Structured signal rejections log only a fixed reason; invalid `trace`/`metric`/`log`/`log_record`/`span.attributes()` calls never raise. Update terminal state attributes such as `workflow.status`, `workflow.step.status`, and `substep.status` with `span.attributes(...)` before ending the span when the outcome should be visible on the trace.

### 4.2 Workflow

Workflow spans and logs use the name `workflow`; step spans use the `step.` prefix. Step metric dimensions require `workflow.step.status` and `gen_ai.agent.name`.

### 4.3 Agent

Agent lifecycle logs use `agent.lcm`; substep spans use the `substep.` prefix and the substep log uses the name `substep`. Substep metrics require `substep.status` and `gen_ai.agent.name`. Input and output token metrics are separate counters; both require `gen_ai.operation.name`, `gen_ai.provider.name`, and `gen_ai.token.modality`. The agent name and model are optional dimensions. Non-A2A metrics require every configured required dimension to be present and non-blank when it is a string.

## 5. Trace context, errors, and runtime updates

Use `TraceContextPropagation.inject` before an outbound call and `extract` (root) or `extract_to_current` (current base) before creating a receiving span. `capture()`, `run_with_extracted()`, and `wrap()` cover asynchronous callbacks and restore the worker context. `wrap_consumer(context, callback)` and `wrap_bi_consumer(context, callback)` return one- and two-argument callbacks that restore the worker context after success or failure; `wrap_executor(executor)` wraps a `concurrent.futures.Executor` and captures the active context at each `submit()` or `map()` call. These map to Java `wrapConsumer`, `wrapBiConsumer`, and `wrap(Executor)`; Python has no Java `Executor` interface. `TaskTraceContext` stores only frozen `traceparent`/`tracestate` headers for durable tasks; the host owns authentication, task matching, storage, expiry, and idempotency (see the [durable-task guide](durable-task-context.md)). Baggage is never propagated by these helpers. Use `with span.make_current():` when nested work needs to inherit the current span.

Calling `span.error()` only sets the error status. `span.error(exception)` adds an `exception` event with only `exception.type` and a cleaned `exception.message` (no stack trace); `span.error(None)` is rejected. An exception leaving the `ObservationSpan` context manager also marks the span as failed. `A2AStreamCancellation.make_current(extension)` marks a stream-cancel call for official server end spans. `enrich_a2a_span` and `borrow_a2a_span` let external A2A spans participate without changing their lifecycle.

`update_exporters(config)` resolves and builds replacement exporters, drains the current providers with their `force_flush()` method, and then swaps exporters while retaining providers and instruments. It accepts only endpoint, protocol, headers, export timeout, and TLS changes. Service name, metric interval, histogram aggregation, capture/redaction policy, and span/log batch settings cannot change on an existing provider; create a new SDK instance for those. `enabled` is neither compared nor applied. The update does not call `sdk.flush()`, is not rejected by historical export failures, and does not advance the flush failure-reporting baseline. A closed, reconfiguring, invalid, build-failed, or provider-flush-failed update returns `False`; close-during-update shuts down the replacement without installing it; old exporter shutdown failure returns `False` without rollback. Temporary certificate files are cleaned up for retired or discarded configurations. `diagnostic_summary()` reports the active configuration and provider-fixed sources.

`histogram_aggregation` selects explicit second-based buckets for A2A-T duration histograms (`explicit_bucket_histogram`, default) or exponential histograms for all histograms (`base2_exponential_bucket_histogram`). The meter provider uses `TraceBasedExemplarFilter`, so `metric(..., span=span)` supports trace-based exemplars; exemplar visibility depends on sampling, the Collector, and the backend. `service.instance.id` follows the Java last-match/trim/URL-decode/`+`-preserving rules with a UUID fallback; all providers share one resource and the configured service name overrides `service.name`. The tracer, meter, and logger use instrumentation scope `a2at.observability`.

## 6. Signal definitions and compatibility

The SDK packages three YAML definitions:

| File | Coverage |
|---|---|
| `src/openan_observability_sdk/config/a2at.yaml` | A2A and the four A2A-T extensions |
| `src/openan_observability_sdk/config/workflow.yaml` | Workflow and step |
| `src/openan_observability_sdk/config/agent.yaml` | Agent, substep, and token usage |

Each file defines its version, attributes and OpenTelemetry names, trace/log allowlists, required fields, metrics, and metric dimensions. When a signal definition changes:

1. Keep the definition aligned with the Java SDK.
2. Increment the affected YAML version.
3. Update relevant examples and both language versions of the API reference, signal catalog, and development guide.
4. Treat removal or tightening of a published signal, attribute, type, required field, or metric dimension as a breaking change.

The current A2A-T, agent, and workflow definition versions are all `1.0.0`. The loader mirrors the Java schema checks (duplicate keys, missing/conflicting definitions, metric protocol/type validation, named trace/log and special-trace validation). The SDK loads these bundled resources from the installed package; there is no Python API to substitute another YAML directory. See the [signal catalog](signal-catalog.md) for the per-signal tables and the [OTel mapping](otel-mapping.md) for exported names. The Python package does not include the Java-only A2A adapter module; the Log4j2 appender is replaced by `OpenanLoggingHandler`.

## 7. Tests and verification

The self-contained unittest suite uses in-memory OpenTelemetry exporters and fake exporters; it does not require a Collector, network access, or long waits. From the repository root:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m ruff check src tests examples
git diff --check
```

The suite covers YAML loading and Java parity, signal names, traces/extension rules, metrics and dimensions, logs/redaction, config resolution and diagnostics, PEM/DER certificates and temporary-file cleanup, real OTLP HTTP exporter paths and headers, flush hard timeouts, exporter updates and close races, instance identity, trace propagation (including the wrap helpers), stream cancellation, and the `set_enabled` runtime gate. The tests do not establish end-to-end delivery to a real Collector or backend; see [operations](operations.md) for that verification boundary.

The runnable examples under `examples/` complement the tests. [examples/logging_handler.py](../../examples/logging_handler.py) attaches a handler directly, [examples/dictconfig_logging.py](../../examples/dictconfig_logging.py) configures handlers through `logging.config.dictConfig`, and [examples/uvicorn_logging.py](../../examples/uvicorn_logging.py) configures uvicorn and application loggers before starting the server with `log_config=None` (it requires the optional `uvicorn` package). [examples/trace_context.py](../../examples/trace_context.py) and [examples/task_t_http.py](../../examples/task_t_http.py) show trace propagation across a boundary. The examples export to the configured OTLP endpoint; detach and close OpenAN handlers before flushing the SDK, as the examples do on shutdown.

## 8. Commits and pull requests

- Use Conventional Commit messages, such as `feat(sdk): add exporter option` or `fix(validation): reject invalid metric dimension`.
- Sign every commit off with DCO using `git commit -s`.
- Open pull requests from a personal fork and target `project-openan/observability-sdk-python`.
- Describe the main changes, compatibility impact, and verification results in the pull request.
