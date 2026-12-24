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

Signal definitions are bundled in [`src/openan_observability_sdk/config/`](src/openan_observability_sdk/config/). The current A2A-T, agent, and workflow definitions are version `1.0.0`, aligned with the Java core SDK v1.0.0. This package ports the Java core behavior and public equivalents; the Java-only adapter modules (`observability-sdk-a2a-java` and `observability-sdk-log4j2`) are not included. All duration metrics are recorded in **seconds** (the YAML unit is `s`). The core tracer, meter, and logger use instrumentation scope `a2at.observability` (no scope version); the optional A2A adapter leaves official main spans under the official plugin's scope and uses `a2at.observability` for its enrichment.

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

## Optional A2A adapter

The optional in-repository package `openan-observability-sdk-a2a` builds on the official experimental `a2a.plugins.otel.OpenTelemetryPlugin` instead of replacing it. It adds validated OpenAN A2A attributes to the official main span, `-event`/`-end` child spans for streaming calls, and client-only duration metrics. The core SDK does not depend on A2A. The adapter requires `a2a-sdk[telemetry]>=1.4.1,<1.5` and core `openan-observability-sdk>=1.0.0,<2`, and is not separately published on PyPI yet. With core 1.0.0 installed, install it from the repository with `pip install -e a2a`; register `plugins.set_global(create_a2a_plugin(sdk))` before creating clients or `DefaultRequestHandlerV2`. See the [A2A integration guide](doc/en/a2a-integration.md) for the full setup, scope behavior, attribute mapping, and limitations.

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

## OTLP configuration

Explicit `SdkConfig` values take precedence over OpenTelemetry environment variables.

| `SdkConfig` field | Environment variable | Default |
|---|---|---|
| `endpoint` | `OTEL_EXPORTER_OTLP_ENDPOINT` | gRPC: `http://localhost:4317`; HTTP/protobuf: `http://localhost:4318` |
| `protocol` | `OTEL_EXPORTER_OTLP_PROTOCOL` | `grpc`; also supports `http/protobuf` |
| `service_name` | `OTEL_SERVICE_NAME` | `unknown_service` |
| `metric_interval` (seconds) | `OTEL_METRIC_EXPORT_INTERVAL` (milliseconds) | `60` seconds; minimum `1ms` |
| `headers` | `OTEL_EXPORTER_OTLP_HEADERS` | no request headers |
| `trusted_certificate` | `OTEL_EXPORTER_OTLP_CERTIFICATE` | system trust store; PEM bundle or DER X.509 CA; requires `https`; blank environment value is unset |
| `export_timeout` (seconds) | `OTEL_EXPORTER_OTLP_TIMEOUT` (milliseconds) | `10` seconds; `0` maps to a one-year approximate exporter timeout (see limits) |
| `histogram_aggregation` | `OTEL_EXPORTER_OTLP_METRICS_DEFAULT_HISTOGRAM_AGGREGATION` | `explicit_bucket_histogram`; also `base2_exponential_bucket_histogram` |
| `capture_a2a_payloads` | — | `True` |
| `redact_sensitive_data` | — | `False` |
| `enabled` | — | `True` |
| `span_batch` / `log_batch` | — | queue `2048`, batch `512`, delay `5s` / `1s`; delays and timeouts accept `0`; zero batch timeout maps to `30000 ms` |

For HTTP/protobuf, provide the Collector base URL; the SDK appends `/v1/traces`, `/v1/metrics`, and `/v1/logs`. `trusted_certificate` accepts a PEM certificate, a PEM bundle, or a single DER X.509 CA; a blank `OTEL_EXPORTER_OTLP_CERTIFICATE` is treated as unset, while an explicit blank or invalid path is rejected. For a DER CA, the SDK converts it to PEM: gRPC uses the converted PEM bytes as root certificates, and HTTP/protobuf uses a temporary `.pem` file in the system temporary directory. The SDK removes that temporary file when the configuration is retired by a successful `update_exporters()`, when a failed or rejected replacement is discarded, and on `close()` for the active configuration; an abrupt process exit can leave it behind. For mutual TLS, set both `client_certificate` and `client_private_key` to PEM files; both are required. A custom CA or client certificate requires an `https` endpoint. Environment header values are percent-decoded (`+` becomes a space); values passed through `SdkConfig.headers` are raw, and header names are normalized to lowercase. `service.instance.id` is resolved like the Java SDK: the last matching `OTEL_RESOURCE_ATTRIBUTES` entry (trimmed, URL-decoded, `+` preserved) wins; blank, invalid, or longer-than-200 values fall back to a UUID. `ObservabilitySdk.instance_id(attributes=None)` exposes the same resolution. All providers share one resource and `service.name` is always the configured service name.

`histogram_aggregation=explicit_bucket_histogram` applies second-based boundaries to the five A2A-T duration histograms; `base2_exponential_bucket_histogram` applies exponential histograms to all histograms. The meter provider uses `TraceBasedExemplarFilter`, so `observe.metric(..., span=span)` can attach trace-based exemplars. The SDK uses `TraceBasedExemplarFilter` together with the OTLP metric exporter; exemplar visibility depends on sampling, the Collector, and the backend.

Current OpenTelemetry Python batch processors may ignore `export_timeout_millis` depending on version, so `BatchConfig.export_timeout` is not a reliable export deadline. `BatchConfig.export_timeout=0` maps to the processor default (30000 ms). `SdkConfig.export_timeout` is passed to the OTLP exporters as their timeout; `0` maps to one year (365 days) as a practical approximation of Java's "no deadline" because `None` would fall back to the environment/default; it is not a literal infinite timeout. The periodic metric reader's `export_timeout_millis` comes from `SdkConfig.export_timeout` and uses 30000 ms for zero. `flush(timeout)` is a separate hard deadline: it runs provider flushes on daemon threads and returns `False` if the deadline expires, but a timed-out provider flush may continue in the background. See [operations](doc/en/operations.md).

Use `sdk.set_enabled(False)` to stop new SDK records at runtime; `close()` does not clear the enabled switch. `sdk.update_exporters(config)` resolves and builds replacement exporters, drains the current providers with their `force_flush()` method, and then swaps the exporters while keeping providers and instruments. It accepts only endpoint, protocol, headers, export timeout, and TLS changes; service name, metric interval, histogram aggregation, capture/redaction policy, and span/log batch settings are fixed for a running provider. `enabled` is neither compared nor applied. The update does not call `sdk.flush()`, is not rejected by historical export failures, and does not advance the flush failure-reporting baseline. It returns `False` (without raising) for rejected, failed, closed, or reconfiguring updates; a provider `force_flush()` failure rejects the update and shuts down the replacement. An old exporter shutdown failure returns `False` without rolling back the installed replacement.

Runtime diagnostics: `sdk.runtime_status()` (`enabled`, `closed`, `reconfiguring`), `sdk.signal_definition_versions()`, `sdk.diagnostic_summary()` (adds `sdkVersion` and provider-fixed source fields), and `sdk.export_failure_counts()` (`trace`, `metric`, `log`, cumulative and never reset by flush or updates). `SdkConfig.diagnostic_summary(environ=None)` exposes non-secret settings and their `builder`/`environment`/`default` sources; headers, paths, and TLS material are omitted. `flush(timeout)` returns `False` on a provider flush failure, hard-deadline expiry, or new exporter failures since the previous flush; a timed-out provider flush may continue in the background, and `force_flush()` is an alias. Low-level providers are available through `sdk.get_tracer_provider()`, `get_meter_provider()`, `get_logger_provider()`, the matching properties, and the immutable `sdk.providers` mapping; `observe` exposes the same getters when created by the SDK. Java exposes one `openTelemetry()` object; Python exposes these three provider getters/properties and the `providers` mapping instead.

## Development

Install the package in editable mode:

```powershell
python -m pip install -e .
```

Run the self-contained core test suite and lint check (no Collector or external network access is required):

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\ruff.exe check src tests a2a/src a2a/tests examples
git diff --check
```

The core unittest suite contains 143 tests at this branch. Most use in-memory OpenTelemetry exporters; `tests/test_otlp_http.py` also drives real OTLP/HTTP exporters against a loopback HTTP server, `tests/test_exporter_wiring.py` checks the real exporter-building path with mocked HTTP/gRPC exporter classes, and `tests/test_propagation.py` restores captured headers in a fresh Python child process. The suite covers YAML loading, Java parity and loader schema negatives; signal names, traces and extension rules, metrics and dimensions, logs and redaction; configuration resolution and diagnostics; PEM/DER certificates and temporary-file cleanup; exporter selection, headers, timeouts and TLS wiring; OTLP/HTTP failure and recovery; flush hard timeouts, exporter updates and close races; instance identity; trace propagation (including wrap helpers and cross-process task-context restoration); stream cancellation; and the `set_enabled` runtime gate.

With the adapter, its test dependencies, and the core SDK installed, run the adapter suite (52 tests at this branch):

```powershell
$env:PYTHONPATH = "$PWD\a2a\src"
.\.venv\Scripts\python.exe -m unittest discover -s a2a\tests -v
```

The tests do not establish end-to-end delivery to a real Collector or backend, and they do not perform real gRPC or TLS handshakes. See the [integration coverage](doc/en/integration-coverage.md) page for the exact boundary.

Commit messages follow Conventional Commits, and every commit must include a DCO sign-off. Signal-definition changes must increment the applicable YAML version and update both language versions of the API reference, signal catalog, and development guide. The core Python package ports the Java core module; the optional in-repository A2A adapter is separate, and Java-specific adapters (A2A-Java and Log4j2) are out of scope.

## License

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
