# OpenAN Observability SDK for Python

English | [简体中文](README.zh-CN.md)

A Python SDK for recording A2A / A2A-T, workflow, and agent observability signals. It validates signal names and attributes, maps them to OpenTelemetry data, and exports traces, metrics, and logs to an OpenTelemetry Collector over OTLP.

```text
Application code ──> OpenAN SDK ──> OpenTelemetry SDK ──OTLP──> Collector
                           ├── A2A / A2A-T
                           ├── Workflow
                           └── Agent / Substep
```

## Signal coverage

| Category | Traces | Metrics | Logs |
|---|---|---|---|
| A2A / A2A-T | A2A messages, tasks, and streaming/subscription calls; Task-T, Negotiation-T, Notification-T, and Authorization-T | A2A operation and streaming durations; seven A2A-T metrics | `message` events |
| Workflow | Workflow and step spans | Workflow and step duration/count | `workflow` and `step` events |
| Agent | Agent substep spans | Substep duration/count and token usage | `agent.lcm` and `substep` events |

Signal definitions are bundled in [`src/openan_observability_sdk/config/`](src/openan_observability_sdk/config/). The current A2A-T, agent, and workflow definitions are version `1.0.0`, aligned with the Java core SDK v1.0.0. This package ports the Java core behavior and public equivalents; the Java Log4j2 appender is replaced by the standard-library [`OpenanLoggingHandler`](#standard-library-logging-handler), and the Java-only A2A adapter module (`observability-sdk-a2a-java`) is not included. All duration metrics are recorded in **seconds** (the YAML unit is `s`). The core tracer, meter, and logger use instrumentation scope `a2at.observability` (no scope version); the optional A2A adapter leaves official main spans under the official plugin's scope and uses `a2at.observability` for its enrichment.

See the [documentation index](doc/en/README.md) for all guides: [API reference](doc/en/api-reference.md), [configuration](doc/en/configuration.md), [signal catalog](doc/en/signal-catalog.md), [OTel mapping](doc/en/otel-mapping.md), [operations](doc/en/operations.md), [durable tasks](doc/en/durable-task-context.md), [A2A integration](doc/en/a2a-integration.md), [business metrics view](doc/en/business-metrics-view.md), [integration coverage](doc/en/integration-coverage.md), and [development guide](doc/en/development-guide.md).

## Install

Python 3.10 or later is required. Install the package and its OpenTelemetry OTLP exporters:

```powershell
python -m pip install .
```

The SDK supports OTLP/gRPC and OTLP/HTTP with protobuf. Start a Collector that accepts OTLP on port `4317` for gRPC or `4318` for HTTP/protobuf before exporting telemetry.

## Quick start

```python
from openan_observability_sdk import LogSeverity, ObservabilitySdk, SdkConfig, SignalKind

config = SdkConfig(
    service_name="diagnosis-agent",
    endpoint="http://localhost:4317",
    protocol="grpc",
)

with ObservabilitySdk.start(config) as sdk:
    observe = sdk.observe()
    task = {"extension.name": "task-t", "task.type": "diagnosis"}

    with observe.trace("SendMessage", SignalKind.CLIENT, task) as span:
        with span.make_current():
            observe.log(
                "message",
                LogSeverity.INFO,
                "diagnosis completed",
                task,
                span=span,
            )
            result = {"task.type": "diagnosis", "task.status": "completed"}
            observe.metric("task.duration", 42.0, result, span=span)  # seconds
            observe.metric("task.count", 1, result, span=span)
            span.attributes({"task.status": "completed"})
            span.ok()

    if not sdk.flush(timeout=10):
        raise RuntimeError("OTLP flush failed or timed out")
```

`ObservationSpan` is a context manager and ends the span on exit. Use `span.make_current()` when nested work should inherit the span through OpenTelemetry's context. `span.error()` only sets the error status. `span.error(exception)` adds an `exception` event containing only `exception.type` and a cleaned `exception.message` (no stack trace) and marks the span as failed; `span.error(None)` is rejected. Exceptions leaving the span context manager also mark it as failed. `capture_a2a_payloads=False` removes A2A `request`/`response` attributes and replaces structured `message` log bodies with the literal `[REDACTED]`; other logs and exception messages are unaffected. `redact_sensitive_data` defaults to `False`; enable it to clean credentials and URLs.

## Workflow and agent signals

```python
from openan_observability_sdk import LogSeverity, ObservabilitySdk, SignalKind

with ObservabilitySdk.start() as sdk:
    observe = sdk.observe()
    workflow = {
        "workflow.id": "wf-001",
        "workflow.type": "fault-diagnosis",
        "workflow.status": "running",
    }

    with observe.trace("workflow", SignalKind.INTERNAL, workflow) as span:
        observe.metric(
            "workflow.duration",
            42.0,
            {"workflow.type": "fault-diagnosis", "workflow.status": "completed",
             "workflow.automated": True},
            span=span,
        )
        observe.metric("workflow.count", 1, {
            "workflow.type": "fault-diagnosis",
            "workflow.status": "completed",
        }, span=span)
        observe.log("workflow", LogSeverity.INFO, "workflow completed", {
            **workflow,
            "workflow.status": "completed",
        }, span=span)
        span.attributes({"workflow.status": "completed"})
        span.ok()

    agent = {
        "gen_ai.agent.name": "diagnosis-agent",
        "substep.name": "retrieve-alarms",
        "substep.status": "active",
    }
    with observe.trace("substep.retrieve-alarms", SignalKind.INTERNAL, agent) as span:
        observe.metric("substep.duration", 0.05, {
            "gen_ai.agent.name": "diagnosis-agent",
            "substep.status": "success",
        }, span=span)
        observe.metric("gen_ai.client.inference.usage.input_tokens", 120, {
            "gen_ai.operation.name": "chat",
            "gen_ai.provider.name": "openai",
            "gen_ai.agent.name": "diagnosis-agent",
            "gen_ai.request.model": "model-1",
            "gen_ai.token.modality": "text",
        }, span=span)
        observe.metric("gen_ai.client.inference.usage.output_tokens", 80, {
            "gen_ai.operation.name": "chat",
            "gen_ai.provider.name": "openai",
            "gen_ai.agent.name": "diagnosis-agent",
            "gen_ai.request.model": "model-1",
            "gen_ai.token.modality": "text",
        }, span=span)
        agent["substep.status"] = "success"
        span.attributes({"substep.status": "success"})
        observe.log("substep", LogSeverity.INFO, "substep completed", agent, span=span)
        span.ok()
```

## Low-level A2A helpers

When the official A2A implementation owns the span, enrich it with `observe.enrich_a2a_span(span, name, attributes)`. It returns `True` only for an enabled SDK, a recording span, and a configured A2A name; it neither creates nor ends the span and does not require mandatory attributes. `observe.borrow_a2a_span(span, name, attributes)` returns an `ObservationSpan` bound to the same recording span (`owned=False`); closing or ending that handle never ends the underlying span. Both use the same extension/attribute rules as `trace()`.

`A2AStreamCancellation` is registered before the batch span processor. Use `with A2AStreamCancellation.make_current("task-t"):` around the official stream subscription's cancel call; server `SendStreamingMessage-end` spans then receive `gen_ai.agent.a2a.operation.name=SendStreamingMessage`, `a2a.stream.cancelled=True`, and the optional extension name.

## A2A-T extensions and low-level example

[`examples/extensions.py`](examples/extensions.py) exports spans, structured `message` logs, and metrics for all four A2A-T extensions, then submits four intentionally invalid samples that are rejected with diagnostics. [`examples/low_level_a2a.py`](examples/low_level_a2a.py) shows enriching and borrowing an official A2A span, annotating a cancelled server stream end span, and emitting an SDK-owned client span with a log and metrics. Both examples flush with a bounded timeout.

## Optional A2A adapter

The optional in-repository package `openan-observability-sdk-a2a` supports two observation paths. For the built-in `a2a-sdk` client and request handler, it builds on the official experimental `a2a.plugins.otel.OpenTelemetryPlugin` instead of replacing it: it adds validated OpenAN A2A attributes to the official main span, `-event`/`-end` child spans for streaming calls, and client-only duration metrics. For custom `ClientTransport` and `RequestHandler` implementations that bypass the plugin, `observe_a2a_transport` and `observe_a2a_request_handler` return wrappers that own the main span and emit the same OpenAN telemetry. The core SDK does not depend on A2A. The adapter requires `a2a-sdk[telemetry]>=1.4.1,<1.5` and core `openan-observability-sdk>=1.0.0,<2`, and is not separately published on PyPI yet. With core 1.0.0 installed, install it from the repository with `pip install -e a2a`; register `plugins.set_global(create_a2a_plugin(sdk))` before creating clients or `DefaultRequestHandlerV2` for the plugin path, or wrap custom implementations with the factory functions. See the [A2A integration guide](doc/en/a2a-integration.md) for the full setup, scope behavior, attribute mapping, wrapper semantics, and limitations. The adapter sources and tests live under `a2a/` in this repository.

## Trace context propagation

Use `TraceContextPropagation` with caller-owned HTTP headers or another mapping carrier. Only W3C `traceparent` and `tracestate` are propagated; baggage is not. `inject(carrier, context=None, *, setter=None)` supports explicit contexts and custom setters. `extract(carrier, getter=None)` starts from the root context, while `extract_to_current(carrier, getter=None)` extracts on top of the current context. `capture()`, `run_with_extracted(carrier, callback, getter=None)`, and `wrap(context, task)` cover asynchronous work and restore the worker's previous context. `wrap_consumer(context, callback)` and `wrap_bi_consumer(context, callback)` return one- and two-argument callbacks; `wrap_executor(executor)` wraps a `concurrent.futures.Executor` and captures the active context at each `submit()` or `map()` call. These map to Java `wrapConsumer`, `wrapBiConsumer`, and `wrap(Executor)`. Python has no Java `Executor` interface: pass a `concurrent.futures.Executor` to `wrap_executor()` or wrap callables at the submission site. Custom getters may be callables `(carrier, key)` or objects with `get(carrier, key)` (and optional `keys(carrier)`); custom setters may be callables `(carrier, key, value)` or objects with `set(carrier, key, value)`.

```python
from openan_observability_sdk import ObservabilitySdk, SignalKind, TaskTraceContext, TraceContextPropagation

with ObservabilitySdk.start() as sdk:
    observe = sdk.observe()
    headers: dict[str, str] = {}

    with observe.trace("SendMessage", SignalKind.CLIENT, {"operation.name": "SendMessage"}) as span:
        with span.make_current():
            TraceContextPropagation.inject(headers)
            saved = TaskTraceContext.capture()

    with TraceContextPropagation.extract_to_current(headers):
        with observe.trace("SendMessage", SignalKind.SERVER, {"operation.name": "SendMessage"}) as server:
            server.ok()

    # Persist only the frozen traceparent/tracestate mapping alongside a durable task.
    if saved is not None:
        restored = saved.restore()  # remote Context, independent of the current worker span
```

`TaskTraceContext.from_headers(mapping)` ignores every field except `traceparent`/`tracestate`, validates the span context, and returns `None` when no valid context exists. `saved.headers` is a read-only mapping.

Runnable propagation example: [`examples/trace_context.py`](examples/trace_context.py) injects W3C headers on a client span, then starts a server span from an extracted context. See [`examples/task_t_http.py`](examples/task_t_http.py) for propagation over a real HTTP request.

## Standard-library logging handler

`OpenanLoggingHandler` is a standard `logging.Handler` that exports Python log records through the SDK; it adds no runtime dependency and mirrors the Java Log4j2 appender. Attach it to a dedicated logger, or to the root logger when every record should be considered. With `marker` set, only opted-in records are exported:

```python
import logging

from openan_observability_sdk import (
    OPENAN_MARKER_ATTRIBUTE,
    ObservabilitySdk,
    OpenanLoggingHandler,
)

with ObservabilitySdk.start() as sdk:
    handler = OpenanLoggingHandler(
        sdk.observe(), event_name="app.audit", marker="audit", general=True
    )
    logger = logging.getLogger("diagnosis-agent")
    logger.addHandler(handler)
    try:
        logger.info(
            "task accepted: %s",
            "t-1",
            extra={OPENAN_MARKER_ATTRIBUTE: "audit", "task.object": "t-1"},
        )
    finally:
        logger.removeHandler(handler)
        handler.close()
        sdk.flush()
```

Runnable example: [`examples/logging_handler.py`](examples/logging_handler.py) shows structured and general handlers, marker filtering, and trace correlation through `traceId`/`spanId` extras.

Framework recipes: [`examples/dictconfig_logging.py`](examples/dictconfig_logging.py) configures handlers through `logging.config.dictConfig`, and [`examples/uvicorn_logging.py`](examples/uvicorn_logging.py) configures uvicorn and an application logger before starting the server with `log_config=None` (it requires the optional `uvicorn` package). Both detach and close the OpenAN handlers before flushing the SDK.

Install the optional packages before running the examples that need them: `python -m pip install uvicorn` for `uvicorn_logging.py`. `low_level_a2a.py` uses only the core SDK.

- `event_name` is required. `general=False` (the default) emits a structured log through `observe.log(event_name, ...)`; its attributes must satisfy the bundled definition for that event (for example, `message` requires `extension.name` and `task.type`, and message attributes are exported under `gen_ai.agent.a2at.*`). `general=True` emits a general log through `observe.log_record(...)` with `event_name`, the record creation time as the timestamp, and `exc_info[1]` as the exception (so only `exception.type`/`exception.message` are exported, never a traceback).
- `marker=None` exports every record that reaches the handler; attaching the handler is then the opt-in. With a marker string, a record is exported only when `extra={"openan_marker": ...}` (`OPENAN_MARKER_ATTRIBUTE`) equals the marker or is a list/tuple/set/frozenset containing it. The marker never becomes a log attribute.
- LogRecord extras are the non-standard fields of `record.__dict__` (including dotted names such as `task.object`); the static `attributes` mapping is applied first and record extras override matching keys. Standard fields (`msg`, `args`, `levelname`, `name`, `pathname`, `lineno`, `exc_info`, `exc_text`, `stack_info`, `created`, `message`, `asctime`, and the other standard `LogRecord` attributes) and `openan_marker` are never exported.
- Severity is derived from `levelno`: `>= CRITICAL` → `FATAL`, `>= ERROR` → `ERROR`, `>= WARNING` → `WARN`, `>= INFO` → `INFO`, `>= DEBUG` → `DEBUG`, anything lower → `TRACE`. Custom levels therefore follow the same thresholds, and the handler's own level can be used to filter records before export.
- `traceId` and `spanId` extras are removed from the attributes. When both are non-zero W3C hex values (32 and 16 characters), they become a remote sampled parent context. General mode keeps a valid current span and falls back to that remote context otherwise; structured mode prefers the remote context over the current one, matching the Java appender.
- Export failures go through `Handler.handleError` and honor `logging.raiseExceptions`; they never propagate to the application's logging call. A closed SDK drops records without raising.
- `handler.close()` closes only the handler; it does not flush or close the SDK. At shutdown, remove the handler from its loggers and close it first, then call `sdk.flush()`/`sdk.close()`, so records emitted during SDK teardown are not captured.

## OTLP configuration

Explicit `SdkConfig` values take precedence over OpenTelemetry environment variables.

Invalid settings raise `ValueError` at `start()` with the message `Invalid <setting> (<source>): <reason>`, where `<source>` is the `SdkConfig` option or the environment variable that supplied the value; header values, endpoint paths, and certificate contents are never echoed. See [configuration errors](doc/en/configuration.md#configuration-errors).

| `SdkConfig` field | Environment variable | Default |
|---|---|---|
| `endpoint` | `OTEL_EXPORTER_OTLP_ENDPOINT` | gRPC: `http://localhost:4317`; HTTP/protobuf: `http://localhost:4318` |
| `protocol` | `OTEL_EXPORTER_OTLP_PROTOCOL` | `grpc`; also supports `http/protobuf` |
| `service_name` | `OTEL_SERVICE_NAME` | `unknown_service` |
| `metric_interval` (seconds) | `OTEL_METRIC_EXPORT_INTERVAL` (milliseconds) | `60` seconds; minimum `1ms` |
| `headers` | `OTEL_EXPORTER_OTLP_HEADERS` | no request headers |
| `trusted_certificate` | `OTEL_EXPORTER_OTLP_CERTIFICATE` | system trust store; PEM bundle or DER X.509 CA; requires `https`; blank environment value is unset |
| `export_timeout` (seconds) | `OTEL_EXPORTER_OTLP_TIMEOUT` (milliseconds) | `10` seconds; `0` is accepted (see timeouts) |
| `histogram_aggregation` | `OTEL_EXPORTER_OTLP_METRICS_DEFAULT_HISTOGRAM_AGGREGATION` | `explicit_bucket_histogram`; also `base2_exponential_bucket_histogram` |
| `capture_a2a_payloads` | — | `True` |
| `redact_sensitive_data` | — | `False` |
| `enabled` | — | `True` |
| `span_batch` / `log_batch` | — | queue `2048`, batch `512`, delay `5s` / `1s`; delays and timeouts accept `0`; zero batch timeout maps to `30000 ms` |

For HTTP/protobuf, provide the Collector base URL; the SDK appends `/v1/traces`, `/v1/metrics`, and `/v1/logs`. `trusted_certificate` accepts a PEM certificate, a PEM bundle, or a single DER X.509 CA; a blank `OTEL_EXPORTER_OTLP_CERTIFICATE` is treated as unset, while an explicit blank or invalid path is rejected. For a DER CA, the SDK converts it to PEM: gRPC uses the converted PEM bytes as root certificates, and HTTP/protobuf uses a temporary `.pem` file in the system temporary directory. The SDK removes that temporary file when the configuration is retired by a successful `update_exporters()`, when a failed or rejected replacement is discarded, and on `close()` for the active configuration; an abrupt process exit can leave it behind. For mutual TLS, set both `client_certificate` and `client_private_key` to PEM files; both are required. A custom CA or client certificate requires an `https` endpoint. Environment header values are percent-decoded (`+` becomes a space); values passed through `SdkConfig.headers` are raw, and header names are normalized to lowercase. `service.instance.id` is resolved like the Java SDK: the last matching `OTEL_RESOURCE_ATTRIBUTES` entry (trimmed, URL-decoded, `+` preserved) wins; blank, invalid, or longer-than-200 values fall back to a UUID. `ObservabilitySdk.instance_id(attributes=None)` exposes the same resolution. All providers share one resource and `service.name` is always the configured service name.

`histogram_aggregation=explicit_bucket_histogram` applies second-based boundaries to the five A2A-T duration histograms; `base2_exponential_bucket_histogram` applies exponential histograms to all histograms. The meter provider uses `TraceBasedExemplarFilter`, so `observe.metric(..., span=span)` can attach trace-based exemplars. The SDK uses `TraceBasedExemplarFilter` together with the OTLP metric exporter; exemplar visibility depends on sampling, the Collector, and the backend.

OpenTelemetry Python batch processors ignore `export_timeout_millis`, so the SDK applies the effective batch timeout to the OTLP request itself. For spans and logs, the exporter request timeout is the smaller of the effective `SdkConfig.export_timeout` and `BatchConfig.export_timeout`: `SdkConfig.export_timeout=0` maps to one year (365 days) as a practical approximation of Java's "no deadline" because `None` would fall back to the environment/default, and a zero batch timeout maps to 30000 ms. Metrics use `SdkConfig.export_timeout` directly; the periodic metric reader's `export_timeout_millis` still comes from `SdkConfig.export_timeout` and uses 30000 ms for zero. These exporter timeouts bound individual OTLP export requests, not queueing or the whole batch cycle. `flush(timeout)` is a separate hard wait deadline: it runs provider flushes on daemon threads and returns `False` if the deadline expires, but a timed-out provider flush may continue in the background. See [operations](doc/en/operations.md).

Use `sdk.set_enabled(False)` to stop new SDK records at runtime; `close()` does not clear the enabled switch. `sdk.update_exporters(config)` resolves and builds replacement exporters, drains the current providers with their `force_flush()` method, and then swaps the exporters while keeping providers and instruments. It accepts only endpoint, protocol, headers, export timeout, and TLS changes; service name, metric interval, histogram aggregation, capture/redaction policy, and span/log batch settings are fixed for a running provider. `enabled` is neither compared nor applied. The update does not call `sdk.flush()`, is not rejected by historical export failures, and does not advance the flush failure-reporting baseline. It returns `False` (without raising) for rejected, failed, closed, or reconfiguring updates; a provider `force_flush()` failure rejects the update and shuts down the replacement. An old exporter shutdown failure returns `False` without rolling back the installed replacement.

Every rejected or failed update logs `Observation exporter update failed reason=<REASON>` on the `openan_observability_sdk` logger. The reason is `SDK_CLOSED`, `UPDATE_IN_PROGRESS`, `INVALID_CONFIG` (followed by the configuration error), `PROVIDER_SETTINGS_CHANGED` (followed by `changed=<options>`), `EXPORTER_INIT_FAILED` (followed by the error), `FLUSH_FAILED`, or `EXPORTER_SHUTDOWN_FAILED`. Rejected signals and attribute updates log the signal `name=` and the offending `attribute=` key together with the reason code; attribute values are never logged.

Runtime diagnostics: `sdk.runtime_status()` (`enabled`, `closed`, `reconfiguring`), `sdk.signal_definition_versions()`, `sdk.diagnostic_summary()` (adds `sdkVersion` and provider-fixed source fields), and `sdk.export_failure_counts()` (`trace`, `metric`, `log`, cumulative and never reset by flush or updates). `config.diagnostic_summary(environ=None)` on an `SdkConfig` instance exposes non-secret settings and their `builder`/`environment`/`default` sources; headers, paths, and TLS material are omitted. `flush(timeout)` returns `False` on a provider flush failure, hard-deadline expiry, or new exporter failures since the previous flush; a timed-out provider flush may continue in the background, and `force_flush()` is an alias. When the Collector is unreachable, `flush()` waits until its deadline and `close()` waits again for the provider shutdown flush, so a script that calls both can take tens of seconds to exit. Low-level providers are available through `sdk.get_tracer_provider()`, `get_meter_provider()`, `get_logger_provider()`, the matching properties, and the immutable `sdk.providers` mapping; `observe` exposes the same getters when created by the SDK. Java exposes one `openTelemetry()` object; Python exposes these three provider getters/properties and the `providers` mapping instead.

## Development

Install the package in editable mode:

```powershell
python -m pip install -e .
```

Run the self-contained core test suite and lint check (no Collector or external network access is required; install `ruff` with `python -m pip install ruff` if the executable is missing):

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\ruff.exe check src tests a2a/src a2a/tests examples
git diff --check
```

The core unittest suite is self-contained; most tests use in-memory OpenTelemetry exporters; `tests/test_otlp_http.py` also drives real OTLP/HTTP exporters against a loopback HTTP server, `tests/test_exporter_wiring.py` checks the real exporter-building path with mocked HTTP/gRPC exporter classes, and `tests/test_propagation.py` restores captured headers in a fresh Python child process. The suite covers YAML loading, Java parity and loader schema negatives; signal names, traces and extension rules, metrics and dimensions, logs and redaction; the standard-library logging handler (marker filtering, attribute extraction, severity mapping, trace context selection, and failure isolation); configuration resolution and diagnostics; PEM/DER certificates and temporary-file cleanup; exporter selection, headers, timeouts and TLS wiring; OTLP/HTTP failure and recovery; flush hard timeouts, exporter updates and close races; instance identity; trace propagation (including wrap helpers and cross-process task-context restoration); stream cancellation; and the `set_enabled` runtime gate. It also covers the offline integration-smoke support logic, including the authentication gateway and hanging-server helper.

The optional real integration smoke checks run the SDK against a Dockerized OpenTelemetry Collector and a real `a2a-sdk` HTTP server and client; they are not part of the offline suite. With Docker, OpenSSL, and the optional A2A dependencies available:

```powershell
.\.venv\Scripts\python.exe scripts\integration_smoke.py all
```

See the [integration smoke guide](doc/en/integration-smoke.md) for the Collector matrix (plaintext, server TLS, and mTLS over OTLP HTTP/protobuf and gRPC), the authenticated HTTP mode through a local TLS gateway (Bearer token plus a custom `x-openan-api-key` header, with rejected-credential checks), negative TLS/mTLS checks, the flush-deadline check, the A2A streaming check, options, and cleanup behavior. `examples/collector_tls.py` and the example Collector YAML files show how to configure TLS, mTLS, and headers for a real deployment.

With the adapter, its test dependencies, and the core SDK installed, run the adapter suite (84 tests at this branch):

```powershell
$env:PYTHONPATH = "$PWD\a2a\src"
.\.venv\Scripts\python.exe -m unittest discover -s a2a\tests -v
```

The tests do not establish end-to-end delivery to a real Collector or backend, and they do not perform real gRPC or TLS handshakes. See the [integration coverage](doc/en/integration-coverage.md) page for the exact boundary.

Commit messages follow Conventional Commits, and every commit must include a DCO sign-off. Signal-definition changes must increment the applicable YAML version and update both language versions of the API reference, signal catalog, and development guide. The core Python package ports the Java core module and replaces the Java Log4j2 appender with `OpenanLoggingHandler`; the optional in-repository A2A adapter is separate, and the Java-only A2A adapter is out of scope.

## License

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
