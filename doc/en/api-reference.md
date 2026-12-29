# OpenAN Observability SDK for Python: API Reference

[简体中文](../zh/API参考.md) · [Documentation index](README.md) · [Configuration](configuration.md) · [Signal catalog](signal-catalog.md) · [OTel mapping](otel-mapping.md) · [Operations](operations.md) · [Durable tasks](durable-task-context.md) · [A2A integration](a2a-integration.md) · [Development guide](development-guide.md)

This reference describes the public API in the current development build, aligned with the Java core SDK v1.0.0. Python 3.10 or later is required. The core package covers the Java core module; the Java Log4j2 appender is replaced by the standard-library `OpenanLoggingHandler`, and the Java-only A2A adapter module (`observability-sdk-a2a-java`) is not ported. An optional `openan-observability-sdk-a2a` package lives under `a2a/` and is described in [A2A adapter](#a2a-adapter-optional-package). All duration metrics use seconds. The core tracer, meter, and logger use instrumentation scope `a2at.observability` (no scope version); the optional adapter leaves official main spans under the official plugin's scope and uses `a2at.observability` for its enrichment; standalone transport/handler wrappers create main spans under `a2at.observability`. The [Java to Python API mapping](#java-to-python-api-mapping) summarizes common idiom differences; it is not a complete API equivalence.

## Package and entry point

Import public classes from `openan_observability_sdk`. Create one `ObservabilitySdk` when the application starts and close it when the application stops.

```python
from openan_observability_sdk import ObservabilitySdk, SdkConfig

with ObservabilitySdk.start(SdkConfig(service_name="diagnosis-agent")) as sdk:
    observe = sdk.observe()
    # Record traces, metrics, and logs with observe.
```

## `ObservabilitySdk`

### `start(config=None)`

Resolves the supplied configuration (or `SdkConfig()`) against supported environment variables, validates it, and creates trace, metric, and log exporters and their OpenTelemetry providers. Invalid configuration raises `ValueError`. When omitted, `SdkConfig()` reads supported defaults from the environment. All providers share one resource; `service.name` is the configured `service_name` and `service.instance.id` follows the rules below.

### `observe()`

Returns the signal-recording facade associated with this SDK instance.

### `flush(timeout=10.0)`

Waits up to `timeout` seconds for pending traces, metrics, and logs. The timeout must be a finite, non-negative number of seconds; the default is `10.0`. It starts one daemon thread per provider and calls that provider's `force_flush(timeout_millis=remaining)`; it waits only until the deadline. It returns `True` only when all provider threads finish by the deadline, all report success, and no new exporter failure was observed since the preceding `flush` (or since startup for the first flush). It returns `False` if a provider flush returns `False` or raises, if the deadline expires while a provider thread is still running, or if new export failures occurred. A timed-out provider flush may continue on its background daemon thread after `flush()` returns; the SDK does not kill it. `force_flush(timeout)` is an alias. `True` does not prove that the Collector or backend stored the data.

### `close()`

Shuts down the OpenTelemetry providers and exporters, releases resources, and removes the active configuration's temporary PEM file (created for a DER CA with HTTP/protobuf). Repeated calls are safe. Use the SDK as a context manager so it closes when the block exits. `close()` is idempotent and does not clear the enabled switch. Call `flush()` before `close()` when you need its result.

### Runtime controls and diagnostics

`enabled` / `is_enabled()` report whether new SDK telemetry is being recorded; `set_enabled(bool)` changes it at runtime and remains callable after `close()` (a closed SDK is not reopened). `close()` is idempotent and does not clear the enabled switch. Existing spans can still be ended after disabling; queued telemetry is not cleared by disabling.

`runtime_status()` returns an immutable snapshot with `enabled`, `closed`, and `reconfiguring`. `signal_definition_versions()` returns the bundled YAML versions (`a2at`, `agent`, `workflow`; all `1.0.0`). `diagnostic_summary()` returns the active non-secret export settings plus `sdkVersion` (from `importlib.metadata`, or `"unknown"`) and the provider-fixed source fields; headers, paths, and TLS material are omitted. `export_failure_counts()` returns cumulative failed export batches keyed by `trace`, `metric`, and `log`; values are never reset by flush or exporter updates. All snapshots are copies/read-only mappings.

`update_exporters(config)` resolves the replacement configuration, builds replacement exporters, drains the current providers with their `force_flush()` method, and then swaps the exporters while retaining the active providers and instruments. It returns a `bool` without raising for rejected or failed updates. Only endpoint, protocol, headers, export timeout, and TLS material may change. Service name, metric interval, histogram aggregation, capture/redaction policy, and span/log batch settings are fixed for a running provider; `enabled` is neither compared nor applied. It does not call `flush()`, is not rejected by historical export failures, and does not advance the flush failure-reporting baseline. Rejected, closed, reconfiguring, invalid, build-failed, or provider-flush-failed updates return `False` and log `Observation exporter update failed reason=<REASON>` on the `openan_observability_sdk` logger (`SDK_CLOSED`, `UPDATE_IN_PROGRESS`, `INVALID_CONFIG`, `PROVIDER_SETTINGS_CHANGED`, `EXPORTER_INIT_FAILED`, `FLUSH_FAILED`, or `EXPORTER_SHUTDOWN_FAILED`). If the SDK closes during an update, replacement exporters are shut down and not installed. Failure to shut down an old exporter returns `False` without rolling back the installed replacement. Temporary certificate files from the old configuration and from discarded replacements are cleaned up as described under `SdkConfig`.

Low-level providers for third-party instrumentation are available as `get_tracer_provider()`, `get_meter_provider()`, `get_logger_provider()`, matching properties, and the immutable `providers` mapping (`trace`, `metric`, `log`). The facade returned by `observe()` exposes the same getters when it was created by the SDK. Java exposes one `openTelemetry()` object; Python exposes these three providers separately.

## `SdkConfig` and `BatchConfig`

Explicit values take precedence over supported OpenTelemetry environment variables.

| Field | Environment variable | Default | Notes |
|---|---|---|---|
| `endpoint` | `OTEL_EXPORTER_OTLP_ENDPOINT` | gRPC: `http://localhost:4317`; HTTP/protobuf: `http://localhost:4318` | Collector base address |
| `protocol` | `OTEL_EXPORTER_OTLP_PROTOCOL` | `grpc` | `grpc` or `http/protobuf` |
| `service_name` | `OTEL_SERVICE_NAME` | `unknown_service` | OpenTelemetry `service.name` |
| `metric_interval` | `OTEL_METRIC_EXPORT_INTERVAL` | 60 seconds | Field is seconds; environment value is milliseconds; minimum 1 ms |
| `headers` | `OTEL_EXPORTER_OTLP_HEADERS` | none | Explicit mapping replaces environment headers and is not percent-decoded; names are normalized to lowercase |
| `trusted_certificate` | `OTEL_EXPORTER_OTLP_CERTIFICATE` | system trust store | PEM certificate, PEM bundle, or DER X.509 CA; requires `https`; blank environment value is unset |
| `client_certificate` + `client_private_key` | — | none | PEM client identity for mutual TLS; both are required; requires `https` |
| `export_timeout` | `OTEL_EXPORTER_OTLP_TIMEOUT` | 10 seconds | Field is seconds; `0` is accepted (see timeouts) |
| `histogram_aggregation` | `OTEL_EXPORTER_OTLP_METRICS_DEFAULT_HISTOGRAM_AGGREGATION` | `explicit_bucket_histogram` | `explicit_bucket_histogram` or `base2_exponential_bucket_histogram` |
| `capture_a2a_payloads` | — | `True` | `False` omits A2A request/response attributes and replaces structured `message` bodies with `[REDACTED]` |
| `redact_sensitive_data` | — | `False` | Enables credential/URL cleaning and sensitive general-log key masking |
| `enabled` | — | `True` | Initial recording state |
| `span_batch` | — | queue 2048, batch 512, delay 5s, timeout 30s | Span batch processor settings; delay and timeout accept 0 |
| `log_batch` | — | queue 2048, batch 512, delay 1s, timeout 30s | Log batch processor settings; delay and timeout accept 0 |

`SdkConfig` is a frozen dataclass; `BatchConfig` is also a frozen dataclass. Explicit field values take precedence over nonblank environment variables, independently per option. Environment values are read when the configuration is resolved at `start()` or `update_exporters()`. `BatchConfig` validates positive integer queue/batch sizes (batch no larger than queue) and finite non-negative `schedule_delay`/`export_timeout` seconds.

For HTTP/protobuf, provide the Collector base URL; the SDK appends `/v1/traces`, `/v1/metrics`, and `/v1/logs`. Environment header values are percent-decoded (`%XX`; `+` becomes a space) and normalized to lowercase names; duplicate names after normalization, control characters, or malformed values are rejected without echoing values. Values in `SdkConfig.headers` are raw and are also normalized to lowercase names; duplicates and invalid names/control characters are rejected. A blank `OTEL_EXPORTER_OTLP_CERTIFICATE` is treated as unset; an explicit blank or invalid path is rejected. `trusted_certificate` requires an `https` endpoint and accepts PEM, PEM bundle, or DER X.509 CA. A DER CA is converted to PEM: gRPC uses the converted PEM bytes as root certificates, while HTTP/protobuf uses a temporary `.pem` file in the system temporary directory. The SDK removes that file when the configuration is replaced by a successful `update_exporters()`, when a failed/rejected replacement is discarded, and on `close()` for the active configuration; an abrupt exit may leave it behind. Client certificates and private keys must be PEM and configured together; a custom CA or client certificate requires `https`.

OpenTelemetry Python batch processors ignore `export_timeout_millis`, so the SDK applies the effective batch timeout to the OTLP request itself. For spans and logs, the exporter request timeout is the smaller of the effective `SdkConfig.export_timeout` and `BatchConfig.export_timeout`: `SdkConfig.export_timeout=0` maps to one year (365 days) as a practical approximation of Java's "no deadline" because `None` would fall back to the environment/default, and a zero batch timeout maps to 30000 ms. Metrics use `SdkConfig.export_timeout` directly; the periodic metric reader's `export_timeout_millis` still comes from `SdkConfig.export_timeout` and uses 30000 ms for zero. These exporter timeouts bound individual OTLP export requests, not queueing or the whole batch cycle. `flush(timeout)` is a separate hard deadline with the behavior described above; a timed-out provider flush may continue in the background.

`explicit_bucket_histogram` applies second-based boundaries (`0.001` through `3600`) to the five A2A-T duration histograms; `base2_exponential_bucket_histogram` applies exponential histograms to all histograms. The meter provider uses `TraceBasedExemplarFilter`; pass `span=` to `metric()` to associate a measurement with a trace for exemplar sampling (sampling and backend/Collector support are still required to see exemplars). The tracer, meter, and logger use instrumentation scope `a2at.observability`.

`service.instance.id` follows the Java rules: the last matching `OTEL_RESOURCE_ATTRIBUTES` entry wins, values are trimmed and URL-decoded with `+` preserved, and blank, invalid, or longer-than-200 values fall back to a UUID. Trace, metric, and log providers share one resource; `service.name` is always the configured `service_name`. `ObservabilitySdk.instance_id(attributes=None)` exposes the same resolution; passing a string uses it as the `OTEL_RESOURCE_ATTRIBUTES` content.

`config.diagnostic_summary(environ=None)` on an `SdkConfig` instance returns an immutable string-valued mapping with `endpointOrigin` (scheme and authority only), `protocol`, `serviceName`, ISO-8601 `metricInterval` and `exportTimeout`, `histogramAggregation`, `histogramAggregationSource`, `captureA2aPayloads`, `redactSensitiveData`, and the `*Source` keys (`builder`, `environment`, or `default`). Headers, paths, and TLS material are omitted. Invalid settings make `SdkConfig.resolve()` raise `ValueError` as described in [configuration errors](configuration.md#configuration-errors).

## `Observability`

The object returned by `sdk.observe()` records traces, metrics, and logs. Attribute names may use either a short YAML name or its declared OpenTelemetry name. Do not provide both forms for the same attribute. `enabled` / `is_enabled()` expose the shared recording switch. Invalid signals are dropped and produce a diagnostic warning with only a fixed reason (`UNKNOWN_SIGNAL`, `INVALID_KIND`, `INVALID_ATTRIBUTE`, `INVALID_TYPE`, `INVALID_VALUE`, `MISSING_REQUIRED_ATTRIBUTE`, `INVALID_EXTENSION`, `INVALID_ARGUMENT`, or `INTERNAL_ERROR`); no caller-provided names or values are logged, and recording failures never propagate to the caller.

### `trace(name, kind, attributes=None, parent=None)`

Starts and returns an `ObservationSpan`. Workflow and agent spans use `SignalKind.INTERNAL`; A2A spans use `CLIENT` or `SERVER` (client-only/server-only names are enforced). The optional `parent` or the current context sets the parent. All A2A stream/subscription `-event` and `-end` spans are ordinary parent/child spans using that context; they are not root+Link spans and naturally become roots when no valid context exists. Span names are exported verbatim. Use `span.attributes(...)` or a final attribute update to record terminal states such as `workflow.status` and `substep.status` before ending the span; ending a span does not infer a business outcome.

Extension selection follows the Java rules: `SendMessage` and `SendStreamingMessage` merge the selected extension's span attributes; `SendStreamingMessage-event`/`-end` and `SendPushNotification` accept only `extension.name` (event spans use the stream-event attribute set); `SubscribeToTask-event`/`-end` and other A2A names reject extensions. Without an extension, `SendStreamingMessage-event` and `SubscribeToTask-event` use the stream-event set, while other A2A spans use the generic span set.

```python
from openan_observability_sdk import ObservabilitySdk, SignalKind

with ObservabilitySdk.start() as sdk:
    observe = sdk.observe()
    attrs = {"workflow.id": "wf-001", "workflow.type": "diagnosis", "workflow.status": "running"}
    with observe.trace("workflow", SignalKind.INTERNAL, attrs) as span:
        span.ok()
```

### `metric(id, value, attributes=None, *, span=None)`

Records a metric sample. Values must be finite and non-negative; `NaN`, infinities, negative values (including underflowed negative floats), and booleans are rejected. Integer metrics require a Python `int`; histogram values may be integers or floats. The identifier may be the short YAML name, an A2A-T-prefixed short name for non-A2A metrics, or the OpenTelemetry metric name. A2A metrics only accept the unprefixed name and require `operation.name`; `gen_ai.system` is validated as lowercase `a2a` and written by the SDK. Non-A2A metrics require every configured required dimension to be present and, for strings, non-blank. Instrument names and units come from the bundled YAML; duration metrics are in seconds. Pass `span` to associate its OpenTelemetry context with the measurement for trace-based exemplar sampling.

### `log(name, severity, body, attributes=None, *, span=None, context=None)`

Emits a structured log. The event name is the structured signal name (`message`, `workflow`, `step`, `substep`, or `agent.lcm`) and is exported verbatim. A log can be associated with an `ObservationSpan` or an OpenTelemetry `Context`; when neither is supplied, the current context is used. Severity values are `TRACE`, `DEBUG`, `INFO`, `WARN`, `ERROR`, and `FATAL`. Message logs require a configured `extension.name`; named logs include `workflow`, `step`, `substep`, and `agent.lcm`. The record timestamp is the current time. With `capture_a2a_payloads=False`, message bodies become the literal `[REDACTED]`; other log bodies are only cleaned/truncated.

### `log_record(severity, body, attributes=None, *, event_name=None, timestamp=None, exception=None, context=None)`

Emits a general OpenTelemetry log without a configured signal schema. `timestamp` accepts a timezone-aware `datetime` (naive values are treated as UTC) or a non-negative integer number of nanoseconds since the Unix epoch; when omitted, the current time is assigned. Attributes may contain strings, booleans, signed 64-bit integers, finite floats, or string arrays; `None` keys/values, blank keys, non-finite numbers, and unsupported types are rejected. With `redact_sensitive_data=True`, keys matching the sensitive-key pattern are masked as a whole, and strings/exception messages are cleaned. An exception adds only `exception.type` (`module.qualname`) and `exception.message`; no stack trace is exported. `capture_a2a_payloads` does not affect general logs or exception messages.

## `OpenanLoggingHandler` (standard-library logging)

`OpenanLoggingHandler(observe, *, event_name, marker=None, general=False, attributes=None)` is a `logging.Handler` that exports Python log records through the supplied `Observability` facade; it mirrors the Java Log4j2 appender and adds no runtime dependency. `observe` must be an `Observability`; `event_name` must be a non-blank string; `marker` is `None` or a non-blank string; `attributes` is `None` or a mapping. Invalid arguments raise `TypeError` or `ValueError` at construction. Export failures during `emit` go through `Handler.handleError` (honoring `logging.raiseExceptions`) and never propagate to the logging call. `OPENAN_MARKER_ATTRIBUTE` is exported as the marker extra key, `"openan_marker"`. See [`examples/logging_handler.py`](../../examples/logging_handler.py) for a runnable structured + general example.

- **Marker opt-in:** with `marker` set, only records whose `extra` carries `openan_marker` equal to the marker, or a list/tuple/set/frozenset containing it, are exported. With `marker=None`, every record reaching the handler is exported. The marker field is never exported as an attribute.
- **Attributes:** the static `attributes` mapping is copied first; non-standard `LogRecord` fields (`record.__dict__` entries other than standard `LogRecord` attributes and formatter-added `message`/`asctime`) override matching keys. Dotted names work. Standard fields (`msg`, `args`, `levelname`, `name`, `pathname`, `lineno`, `exc_info`, `exc_text`, `stack_info`, `created`, `message`, `asctime`, and the other standard `LogRecord` attributes) and `openan_marker` are never exported. Values must be accepted by the SDK (strings, booleans, signed 64-bit integers, finite floats, or string arrays); a record the SDK rejects is swallowed without raising.
- **Modes:** `general=False` (default) calls `observe.log(event_name, severity, message, attributes, context=...)`. The event must be a structured log name and the attributes must satisfy its bundled definition (`message` requires `extension.name` and `task.type`; exported message attributes use the `gen_ai.agent.a2at.*` prefix). The SDK assigns the timestamp and does not export exceptions. `general=True` calls `observe.log_record(severity, message, attributes, event_name=event_name, timestamp=datetime.fromtimestamp(record.created, timezone.utc), exception=..., context=...)`; `record.exc_info[1]` is passed only when it is a valid exception, so the record carries `exception.type`/`exception.message` and no traceback.
- **Severity:** `levelno >= logging.CRITICAL` → `FATAL`, `>= logging.ERROR` → `ERROR`, `>= logging.WARNING` → `WARN`, `>= logging.INFO` → `INFO`, `>= logging.DEBUG` → `DEBUG`, otherwise `TRACE`. Custom levels follow the same thresholds; the handler's own level can filter records before export. `record.getMessage()` resolves `%` arguments.
- **Trace context:** `traceId` and `spanId` are removed from attributes. When both are non-zero W3C hex strings (32 and 16 characters), they form a remote sampled parent `SpanContext` on top of the root context. General mode uses a valid current span when present and otherwise the remote context (or the current context); structured mode uses the remote context when valid and otherwise the current context.
- **Lifecycle and safety:** `close()` closes only the handler and never flushes or closes the SDK; `emit` after `close()` is a no-op. Re-entrant export (a log emitted while the handler is already exporting) is suppressed. A closed SDK drops records without raising. Remove the handler from its loggers and close it before `sdk.flush()`/`sdk.close()`, so records emitted during SDK teardown are not captured.

### `enrich_a2a_span(span, name, attributes)` and `borrow_a2a_span(span, name, attributes)`

`enrich_a2a_span` adds attributes to an existing recording OpenTelemetry span and returns `True` only for an enabled SDK, a recording span, and a configured A2A name. It does not create/end the span, does not require mandatory attributes, uses the same extension rules as `trace()`, and removes payloads according to policy. `borrow_a2a_span` returns an `ObservationSpan` (`owned=False`) whose `context` contains the span on top of the current context; closing/ending it never ends the underlying span. Both return `False`/`None` on invalid input.

A2A trace names use JSON-RPC method names such as `SendMessage`, `SendStreamingMessage`, `SubscribeToTask`, `GetTask`, `CancelTask`, `ListTasks`, and push-notification configuration methods. `GetExtendedAgentCard` and `SendPushNotification` are client-only. Stream/subscription `-event` spans accept task status and artifact attributes. Message logs use the name `message`. `SignalNames` exposes the same trace, metric, log, and attribute input-name constants as the Java class.

## `ObservationSpan`

`ObservationSpan` is a context manager. Exiting it ends the span, and repeated `close()` or `end()` calls are safe.

| Method or property | Description |
|---|---|
| `valid` | Whether the signal passed validation and created a span |
| `context` / `span_context` | OpenTelemetry context and span context |
| `attributes(mapping)` | Adds attributes allowed by the trace definition; invalid updates are atomic and discarded with a fixed diagnostic reason |
| `ok()` | Sets span status to OK |
| `error()` / `error(exception)` | `error()` only sets status to ERROR. `error(exception)` adds an `exception` event with only `exception.type` (`module.qualname`) and a cleaned `exception.message` (no stack trace) and sets ERROR; `error(None)` raises |
| `make_current()` | Context manager that makes the span current |
| `close()` / `end()` | Ends an owned span; no-op/borrowed handles are safe and borrowed handles never end the underlying span |

## `TraceContextPropagation` and `TaskTraceContext`

`inject(carrier, context=None, *, setter=None)` writes W3C `traceparent`/`tracestate` from the supplied or current context. `extract(carrier, getter=None)` extracts from the root context, avoiding inheritance of an unrelated worker context. `extract_to_current(carrier, getter=None)` is a context manager that extracts on top of the current context and attaches it for a `with` block. `capture()` returns the current context; `run_with_extracted(carrier, callback, getter=None)` runs a callback in the root-extracted context; `wrap(context, task)` returns a callable that runs in the supplied context and restores the worker's previous context afterwards, including when the task raises. `wrap_consumer(context, callback)` returns a one-argument callable and `wrap_bi_consumer(context, callback)` returns a two-argument callable; both run the callback in the supplied context and restore the previous context afterwards. `wrap_executor(executor)` returns an executor proxy that requires `submit`, `map`, and `shutdown`, captures the active context at each `submit()` or `map()` call, forwards those methods, and delegates other attributes to the wrapped executor. These helpers map to Java `wrapConsumer`, `wrapBiConsumer`, and `wrap(Executor)`. Python has no Java `Executor` interface; use `concurrent.futures.Executor` with `wrap_executor()`, or wrap callables at the submission site. Carriers may be mappings; custom getters may be callables `(carrier, key)` or objects with `get(carrier, key)` (and optional `keys(carrier)`); custom setters may be callables `(carrier, key, value)` or objects with `set(carrier, key, value)`. Baggage is not propagated.

`TaskTraceContext.capture(context=None)` captures only W3C trace headers from the current or supplied context and returns `None` when no valid span is present. `TaskTraceContext.from_headers(headers)` requires a mapping, reads only lowercase `traceparent`/`tracestate` string values, ignores other fields, validates the extracted span context, and returns `None` for missing/invalid input; `None` or a non-mapping argument raises `ValueError`. `headers` is a frozen `MappingProxyType`; `restore()` returns a remote OpenTelemetry `Context` extracted from the root context, independent of the current worker context. The host owns authentication, task lookup and matching, access control, persistence, expiry, and idempotency; do not trust a carrier from an unauthenticated webhook. See [durable tasks and webhooks](durable-task-context.md).

```python
headers: dict[str, str] = {}
with observe.trace("SendMessage", SignalKind.CLIENT, {"operation.name": "SendMessage"}) as client:
    with client.make_current():
        TraceContextPropagation.inject(headers)
        saved = TaskTraceContext.capture()

with TraceContextPropagation.extract_to_current(headers):
    with observe.trace("SendMessage", SignalKind.SERVER, {"operation.name": "SendMessage"}) as server:
        server.ok()
```

## `A2AStreamCancellation`

`A2AStreamCancellation` is an OpenTelemetry `SpanProcessor` registered before the batch span processor. `with A2AStreamCancellation.make_current(extension=None):` marks a synchronous stream-cancel call; a server `SendStreamingMessage-end` span then receives `gen_ai.agent.a2a.operation.name=SendStreamingMessage`, `a2a.stream.cancelled=True`, and (when the extension is a configured extension name) `gen_ai.agent.a2at.extension.name`.

## A2A adapter (optional package)

`openan-observability-sdk-a2a` is an optional Python package with two observation paths. For the built-in `a2a-sdk` client and request handler, it reuses the official experimental `a2a.plugins.otel.OpenTelemetryPlugin` for main `CLIENT`/`SERVER` spans, W3C propagation, and the stream lifecycle. For custom `ClientTransport` and `RequestHandler` implementations that bypass that plugin, standalone wrappers create and own the main span and emit the same OpenAN telemetry. The core SDK does not depend on it, and it is not yet separately published on PyPI. The package exports:

- `create_a2a_plugin(sdk_or_observe, *, options=None)` returns a `SequentialPluginManager` containing the official plugin followed by `OpenanEnrichmentPlugin`; `sdk_or_observe` may be an `ObservabilitySdk` or an `Observability` facade.
- `A2AEnrichmentOptions(attribute_provider=None, response_observer=None)` holds optional synchronous callbacks. `attribute_provider(operation, request, side)` returns attributes to merge over the protocol mapping; `response_observer(operation, request, response, span)` observes unary and stream results.
- `OpenanEnrichmentPlugin(observe, options=None)` is the enrichment plugin for manual composition; register the official plugin before it.
- `observe_a2a_transport(transport, sdk_or_observe, *, options=None)` and `observe_a2a_request_handler(handler, sdk_or_observe, *, options=None)` return `OpenanA2ATransport` and `OpenanA2ARequestHandler` for custom implementations. `sdk_or_observe` may be an `ObservabilitySdk` or an `Observability` facade.
- `OpenanA2ATransport(transport, observe, options=None)` implements `ClientTransport`; `OpenanA2ARequestHandler(handler, observe, options=None)` implements `RequestHandler`. Their constructors accept an `Observability` facade. `options` must be an `A2AEnrichmentOptions` instance or `None`.

Call `plugins.set_global(create_a2a_plugin(sdk))` before creating clients or `DefaultRequestHandlerV2`. Enrichment writes validated OpenAN attributes on the official main span, adds `-event`/`-end` children for `SendStreamingMessage` and `SubscribeToTask`, and records client-only `gen_ai.client.operation.duration` and streaming duration under the `a2at.observability` scope; servers record no duration metrics. Spans created by the official plugin use the `a2a-python-sdk.otel` scope; reused transport server spans keep their transport scope. Enrichment never creates or ends the main span. See the [A2A integration guide](a2a-integration.md) for installation, method and attribute tables, callbacks, disable behavior, and limitations.

Use a wrapper only for a custom transport or request handler that does not execute the official plugin hooks; do not combine a plugin and a wrapper for the same call. Wrappers create the main span under the `a2at.observability` scope, write validated protocol attributes, inject or extract W3C context, add `-event`/`-end` stream children, and record client-only duration metrics. All `ClientTransport` methods except `close` are traced; all `RequestHandler` methods except `on_get_extended_agent_card` are traced, and that server method passes through without a span. When the SDK is disabled, wrappers pass calls through without spans, metrics, propagation changes, or callbacks. See the integration guide for parent selection, error and cancellation behavior, and callback timing.

## Java to Python API mapping

The Python API mirrors the Java core SDK v1.0.0 behavior where practical, but it is not a line-for-line port. This table maps common Java idioms to Python. The Java-only A2A adapter (`observability-sdk-a2a-java`) and the Java `Executor` interface are not ported; the Java Log4j2 appender maps to `OpenanLoggingHandler`.

| Java idiom | Python equivalent | Notes |
|---|---|---|
| `SdkConfig.builder()...build()` with nested batch builder | `SdkConfig(...)` and `BatchConfig(...)` frozen dataclasses | Fields are snake_case keyword arguments; `start()` resolves and validates them |
| `Duration`, `TimeUnit` | Seconds as `float` or `int`: `metric_interval`, `export_timeout`, `BatchConfig.schedule_delay`, `BatchConfig.export_timeout`, `flush(timeout)` | OpenTelemetry environment duration variables remain milliseconds |
| `try (var sdk = ObservabilitySdk.start(...))` / `AutoCloseable` | `with ObservabilitySdk.start(...) as sdk:` or `sdk.close()` | `ObservationSpan`, `make_current()`, `A2AStreamCancellation.make_current()`, and `TraceContextPropagation.extract_to_current()` are context managers |
| `Scope` returned by `makeCurrent()` | `with span.make_current():` or `with TraceContextPropagation.extract_to_current(...):` | The previous context is restored when the block exits |
| `CompletableResultCode updateExporters(SdkConfig)` | `update_exporters(config) -> bool` | `False` reports rejection or failure; an old exporter shutdown failure returns `False` without rollback; see the update semantics above |
| `boolean flush(long timeout, TimeUnit unit)` | `flush(timeout_seconds) -> bool`; `force_flush()` is an alias | Hard deadline on daemon threads; a timed-out provider flush may continue in the background |
| `Optional<T>` or `null` results | `None` (for example `TaskTraceContext.capture()`, `TaskTraceContext.from_headers()`, `borrow_a2a_span()`) | `saved.headers` is a read-only mapping, not an `ObservationSpan` |
| `wrap(Context, Runnable)` / `wrap(Context, Callable)` | `wrap(context, task)` | Returns a callable that restores the worker's previous context after success or failure |
| `wrapConsumer(Context, Consumer)` / `wrapBiConsumer(Context, BiConsumer)` | `wrap_consumer(context, callback)` / `wrap_bi_consumer(context, callback)` | One- and two-argument callbacks; context is restored after success or failure |
| `wrap(Executor)` | `wrap_executor(executor)` with a `concurrent.futures.Executor` | Captures the active context at each `submit()` or `map()` call; Python has no Java `Executor` interface, so wrap at submission or use this proxy |
| `observe().openTelemetry()` | `get_tracer_provider()`, `get_meter_provider()`, `get_logger_provider()`, matching properties, and `providers` | Python exposes the three providers separately; there is no single combined `OpenTelemetry` object |
| Builder `header(name, value)` / `headers(Map)` | `SdkConfig(headers={...})` | Explicit headers replace the environment set; values are raw and names are normalized to lowercase |
| `isEnabled()` / `setEnabled(boolean)` | `enabled` property, `is_enabled()`, `set_enabled(bool)` | `close()` does not clear the enabled switch |
| `runtimeStatus()`, `signalDefinitionVersions()`, `diagnosticSummary()`, `exportFailureCounts()` | `runtime_status()`, `signal_definition_versions()`, `diagnostic_summary()`, `export_failure_counts()` | Snake_case methods return immutable snapshots |
| `span.error()` / `span.error(Throwable)` | `span.error()` / `span.error(exception)` | `error(exception)` adds an `exception` event without a stack trace; `error(None)` raises |
| Log4j2 appender (`OpenanObservabilityLog4j2Appender`) | `OpenanLoggingHandler` | Standard-library `logging.Handler`; `marker` opt-in, `general=True` for timestamp and exception, `traceId`/`spanId` extras become a remote parent context |
| `TaskTraceContext.capture(Context)`, `fromHeaders(Map)`, `headers()`, `restore()` | `capture(context=None)`, `from_headers(mapping)`, `headers` property, `restore()` | Only W3C `traceparent`/`tracestate` are kept; the host owns authentication, task matching, persistence, expiry, and idempotency |

## Signal name quick reference

The complete names, attributes, types, units, and metric dimensions are defined in the packaged YAML files (version `1.0.0`): 17 metrics, 19 traces, and 5 logs in total. See the [signal catalog](signal-catalog.md) for per-signal tables and the [OTel mapping](otel-mapping.md) for export details.

| Category | Traces | Metrics | Logs |
|---|---|---|---|
| A2A / A2A-T | `SendMessage`, `SendStreamingMessage`, `SubscribeToTask`, stream/subscription event and end spans, `GetTask`, `CancelTask`, `ListTasks`, push-notification methods | A2A operation/stream duration; seven A2A-T metrics (task, negotiation, notification, authorization) | `message` |
| Workflow | Workflow and step spans | Workflow and step duration/count | `workflow` and `step` events |
| Agent | Agent substep spans | Substep duration/count and token usage | `agent.lcm` and `substep` events |

See the [Development Guide](development-guide.md) for signal validation and YAML maintenance, the [configuration guide](configuration.md) for export settings, and the [operations guide](operations.md) for troubleshooting.
