# Operations and troubleshooting

[简体中文](../zh/运维排障.md) · [Configuration](configuration.md) · [Signal catalog](signal-catalog.md) · [API reference](api-reference.md)

Use this guide to check the Python SDK from configuration through export. `sdk.flush()` returning `True`, an HTTP success, or a Collector log does not prove that a backend stored the data. The SDK has no durable queue, local replay, or delivery guarantee.

## Flush, close, and exporter updates

`sdk.flush(timeout=10.0)` waits up to `timeout` seconds for pending telemetry and returns a `bool`. It validates that the timeout is finite and non-negative, starts one daemon thread per provider, and waits only until the deadline. It returns `False` when a provider `force_flush()` returns `False` or raises, when the deadline expires while a provider thread is still running, or when new exporter failures occurred since the preceding flush. A timed-out provider flush can keep running on its background daemon thread after `flush()` returns; the SDK does not kill it. `sdk.force_flush(timeout)` is an alias. A `True` result means the flush calls completed without a detected failure; it does not prove that the Collector or backend accepted or retained the data.

Call `flush()` before a short-lived process exits. `sdk.close()` shuts down all three providers and exporters, releases resources, and removes the active configuration's temporary PEM file (created for a DER CA with HTTP/protobuf). It is idempotent and safe to call from a context manager exit; it does not clear the enabled switch. Close the SDK when the application stops. Abrupt termination, a full in-process queue, or an unreachable Collector can lose queued telemetry before export; `flush()` cannot recover records that were already dropped.

`sdk.update_exporters(config)` builds replacement exporters for a resolved configuration and drains the current providers with their `force_flush()` method before swapping the exporters while keeping providers and instruments. Only `endpoint`, `protocol`, `headers`, `export_timeout`, and TLS material may change; provider settings such as `service_name`, `metric_interval`, `histogram_aggregation`, `capture_a2a_payloads`, `redact_sensitive_data`, `span_batch`, and `log_batch` must stay unchanged. `enabled` is neither compared nor applied. The update returns `False` without raising for a rejected or failed update, including a closed or reconfiguring SDK, invalid replacement configuration, changed provider settings, exporter construction failure, or a provider `force_flush()` failure. It does not call `sdk.flush()`, is not rejected by historical export failures, and does not advance the flush failure-reporting baseline. A successful swap shuts down the old exporters; if an old exporter shutdown fails, the replacement remains installed and the method returns `False` without rollback. If the SDK is closed during an update, the replacement is shut down and not installed. Temporary certificate files from the old configuration are removed after a successful swap; temporary files from rejected or failed replacements are also removed.

## Failure counts and diagnostics

`sdk.export_failure_counts()` returns a read-only mapping with cumulative failed export batch counts for `trace`, `metric`, and `log`. A count increments when an exporter's `export()` returns a non-success result or raises for that signal. Counts are never reset by `flush()` or `update_exporters()`; they do not include signals rejected before export, queue drops, or Collector/backend failures that occur after a successful export call. `update_exporters()` does not consult these counts and does not advance the flush failure baseline, so a later `flush()` can still report failures that happened before the update. Check counts before and after a change.

`sdk.diagnostic_summary()` returns an immutable mapping of non-secret active settings and their sources: `endpointOrigin` (scheme and authority only), `protocol`, `serviceName`, ISO-8601 `metricInterval` and `exportTimeout`, `histogramAggregation`, `captureA2aPayloads`, `redactSensitiveData`, `*Source` keys (`builder`, `environment`, or `default`), and `sdkVersion`. Headers, file paths, and TLS material are omitted. `sdk.runtime_status()` reports local `enabled`, `closed`, and `reconfiguring`; it is not Collector health. `sdk.signal_definition_versions()` reports the bundled YAML versions (`1.0.0` for `a2at`, `agent`, and `workflow`). `SdkConfig.diagnostic_summary(environ=None)` exposes the resolved configuration summary without `sdkVersion`.

Rejected structured signals, invalid span attribute updates, and general logs produce a warning on the `openan_observability_sdk` logger with a fixed reason code such as `UNKNOWN_SIGNAL`, `INVALID_KIND`, `INVALID_ATTRIBUTE`, `INVALID_TYPE`, `INVALID_VALUE`, `MISSING_REQUIRED_ATTRIBUTE`, `INVALID_EXTENSION`, `INVALID_ARGUMENT`, or `INTERNAL_ERROR`. Warnings omit caller-supplied names, attribute values, bodies, and exception messages. They do not prove that a log exporter is working.

## Timeout and batch processor limits

Durations in the Python API are seconds. `SdkConfig.export_timeout` is passed as the OTLP exporter timeout; `0` maps to one year (365 days) as a practical approximation of Java's "no deadline" because `None` falls back to the environment/default in OpenTelemetry Python. The periodic metric reader derives its `export_timeout_millis` from `SdkConfig.export_timeout`, with zero using 30000 ms. Span and log batch processors receive `BatchConfig.export_timeout` (zero maps to 30000 ms). Current OpenTelemetry Python batch processors may ignore `export_timeout_millis`; do not rely on `BatchConfig.export_timeout` as an exporter deadline. Use `sdk.flush(timeout)` for a hard wait deadline and `SdkConfig.export_timeout` for the exporter request timeout. `BatchConfig.schedule_delay=0` exports as soon as possible. The batch queue and batch size are fixed for a running provider; create a new SDK instance to change them.

## Common symptoms

| Symptom | Check first | Next step |
|---|---|---|
| All three signals missing | `runtime_status()` (`enabled`, `closed`, `reconfiguring`), `diagnostic_summary()` endpoint/protocol, Collector address and receiver | Verify reception with a Collector debug exporter, then inspect downstream export and backend storage |
| Trace present, metric missing | Whether the application calls `metric()`, metric name and required dimensions, metric interval (default 60 s), flush result | Inspect SDK rejection warnings, Collector output, and backend metric names/time range |
| Metric present, trace missing | Span creation and closure, rejection warnings, batch completion, exporter failure counts | Compare application and Collector logs; check connectivity and TLS |
| Log missing or not correlated to a trace | Whether the application calls `log()`/`log_record()`, and whether the correct span was current or passed explicitly | Propagate context across threads and W3C headers across processes; inspect trace/span IDs |
| Attribute missing | Required fields, allowlist, type, extension selection, and whether the attribute was updated before the span ended | Compare with the [signal catalog](signal-catalog.md); check status updates and payload policy |
| Update returns `False` | `runtime_status()["closed" or "reconfiguring"]`, changed provider-fixed settings, replacement configuration errors, provider `force_flush()` result | Keep the old exporters; fix the configuration or create a new SDK instance |
| Flush returns `False` | Deadline expiry, provider `force_flush()` result, and new `export_failure_counts()` increments | Check Collector reachability, TLS, headers, and timeout; do not assume data loss is impossible |
| TLS or certificate error | Endpoint uses `https`; CA path readable and valid PEM bundle or DER X.509; client certificate and key are both PEM; header/auth configuration | Use the system trust store when appropriate; confirm the certificate is for the Collector host; retry with a new SDK or `update_exporters()` |

### Certificates, endpoint, and Collector

- `trusted_certificate` and a nonblank `OTEL_EXPORTER_OTLP_CERTIFICATE` accept PEM, PEM bundle, or DER X.509 CA and require `https`. A blank environment value is treated as unset. An explicit blank or invalid path is rejected. Client certificates and keys are PEM only and must be supplied together.
- For a DER CA, HTTP/protobuf exporters use a temporary `.pem` file created by the SDK; it is removed on `close()`, on a successful replacement, and when a failed/rejected replacement is discarded. An abrupt process exit may leave the temporary file. Do not delete a temporary file while an SDK configuration still uses it.
- OTLP/gRPC uses the endpoint as supplied; OTLP/HTTP/protobuf appends `/v1/traces`, `/v1/metrics`, and `/v1/logs`. Check the Collector receiver protocol and port match. Headers from the environment are percent-decoded; explicit headers are raw. Header values are not printed by diagnostics.
- Check Collector receivers, processors, and all three pipelines separately. A debug exporter is useful for local inspection; then verify downstream export. A Collector acceptance or an exporter HTTP success is not backend persistence.

## Enabling, disabling, and instance identity

`sdk.set_enabled(False)` stops new SDK telemetry records at runtime; `enabled` and `is_enabled()` report the switch. Spans created before disabling can still be ended and exported; queued telemetry is not cleared by disabling. `close()` does not clear the switch, so `set_enabled()` remains callable after `close()`, but a closed SDK is not reopened. Use `set_enabled(True)` to resume recording on an open SDK.

`service.instance.id` is resolved once at start from `OTEL_RESOURCE_ATTRIBUTES` (last matching entry wins, trimmed, URL-decoded with `+` preserved; invalid, blank, or over 200 characters falls back to a UUID) or generated as a new UUID. All providers share the same resource and `service.instance.id`. Restarts, short-lived instances, and changing query windows affect counts; use `service.instance.id` to distinguish instances. See [configuration](configuration.md#service-instance-identity) for details.

## Metric values and trace gaps

Pass duration samples in seconds. Histogram count, sum, and buckets are aggregates, not individual calls. Fixed buckets are the default; use `histogram_aggregation="base2_exponential_bucket_histogram"` or the corresponding environment variable before startup for exponential histograms. Different aggregation types or incompatible buckets cannot simply be merged. Exemplars depend on sampling and backend support and do not link every sample to a trace.

For trace gaps, capture and propagate context across threads and W3C headers across processes. Check trace IDs, parent span IDs, and actual inbound headers rather than a business ID alone. Stream completion does not prove a long-running task succeeded; ensure the real stream lifecycle is recorded and avoid double-instrumenting the same request. For durable tasks and callbacks, see [durable tasks and webhooks](durable-task-context.md).

## Verification boundary

The Python unit tests use in-memory exporters, mocked exporter wiring, and a loopback OTLP/HTTP server; they require no real Collector or external network access. They exercise real OTLP/HTTP request paths against the local server and exporter selection/TLS argument wiring, but they do not perform real gRPC or TLS handshakes and do not establish end-to-end delivery with a real Collector and backend. Validate the actual protocol, TLS, authentication, Collector pipelines, and backend queries in the target deployment. See [integration coverage](integration-coverage.md) for the exact boundary.
