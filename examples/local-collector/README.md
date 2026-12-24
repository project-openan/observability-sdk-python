# Local OTLP collector example

This directory contains a minimal OpenTelemetry Collector configuration for
looking at what the Python SDK exports. It listens for OTLP on gRPC
`127.0.0.1:4317` and HTTP (`http/protobuf`) `127.0.0.1:4318` and writes the
received traces, metrics, and logs to stdout through the `debug` exporter.

It is **not** a metrics backend, trace UI, or local storage stack: it does not
provide Prometheus, Jaeger, retention, or dashboards. To evaluate the views in
[business metrics view](../../doc/en/business-metrics-view.md) (or the
[Chinese version](../../doc/zh/业务指标视图.md)), connect your own storage and
query backend instead.

## Run locally

Use a Collector distribution that includes the `otlp` receiver and `debug`
exporter (for example `otelcol-contrib`), then run it from the repository root:

```powershell
otelcol-contrib --config examples/local-collector/collector.yaml
```

The SDK defaults match this example: gRPC on `http://localhost:4317`,
HTTP/protobuf on `http://localhost:4318`. For an explicit HTTP exporter:

```powershell
$env:OTEL_EXPORTER_OTLP_PROTOCOL = "http/protobuf"
$env:OTEL_EXPORTER_OTLP_ENDPOINT = "http://127.0.0.1:4318"
.\.venv\Scripts\python.exe examples\workflow_agent.py
```

Or use gRPC:

```powershell
$env:OTEL_EXPORTER_OTLP_PROTOCOL = "grpc"
$env:OTEL_EXPORTER_OTLP_ENDPOINT = "http://127.0.0.1:4317"
.\.venv\Scripts\python.exe examples\workflow_agent.py
```

Adjust the environment variables for TLS, headers, and timeouts as described in
the [configuration guide](../../doc/en/configuration.md). Exact Collector flags
and the `debug` exporter's output format vary by Collector version.

## What is and is not verified

This file is an example configuration and is not exercised by the unit test
suite; no test starts a real Collector. The SDK tests use in-memory exporters,
an in-process local HTTP server for OTLP/HTTP delivery and failure recovery,
and mocked gRPC exporters for wiring. See the
[integration coverage](../../doc/en/integration-coverage.md) page for the exact
scope.
