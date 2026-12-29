# Configuration

[简体中文](../zh/配置指南.md) · [Development guide](development-guide.md) · [API reference](api-reference.md) · [Operations](operations.md)

This page describes how the Python SDK resolves OTLP export settings. The packaged `src/openan_observability_sdk/config/*.yaml` files define accepted signals and are not export configuration. The SDK does not automatically load application YAML, JSON, properties, `.env`, or `.toml` files: read them in application code and pass values to `SdkConfig`, or set the supported environment variables before starting the SDK.

## Resolution and precedence

`SdkConfig` is a frozen dataclass. `ObservabilitySdk.start(config)` calls `config.resolve()`; the resolved values are fixed for that SDK instance. For every option with an environment variable, resolution selects the **explicit field, then a nonblank environment variable, then the default**, independently per option. Setting one field in code does not prevent another field from coming from the environment. Environment values are read when the SDK starts (or when `update_exporters` resolves its replacement configuration); later environment changes do not reconfigure an existing SDK. Invalid configuration raises `ValueError` from `start()`, and `update_exporters()` returns `False` without changing the active configuration.

### Set values in code

```python
from openan_observability_sdk import BatchConfig, ObservabilitySdk, SdkConfig

config = SdkConfig(
    service_name="diagnosis-agent",
    protocol="http/protobuf",
    endpoint="http://localhost:4318",
    metric_interval=10.0,  # seconds
    export_timeout=10.0,   # seconds
    span_batch=BatchConfig(schedule_delay=5.0, export_timeout=30.0),
)
with ObservabilitySdk.start(config) as sdk:
    observe = sdk.observe()
```

Here `localhost` is the application process's own network namespace. Use an address reachable from the application for a Collector in another container or host.

### Use environment variables

Set variables before starting Python, for example in PowerShell:

```powershell
$env:OTEL_SERVICE_NAME = 'diagnosis-agent'
$env:OTEL_EXPORTER_OTLP_PROTOCOL = 'http/protobuf'
$env:OTEL_EXPORTER_OTLP_ENDPOINT = 'http://localhost:4318'
$env:OTEL_METRIC_EXPORT_INTERVAL = '10000'   # milliseconds
$env:OTEL_EXPORTER_OTLP_TIMEOUT = '10000'    # milliseconds
# Start the Python application in this environment.
```

Use `ObservabilitySdk.start()` or `ObservabilitySdk.start(SdkConfig())` and omit fields that should come from the environment.

## Options and defaults

| `SdkConfig` field | Environment variable | Default | Notes |
|---|---|---|---|
| `endpoint` | `OTEL_EXPORTER_OTLP_ENDPOINT` | gRPC `http://localhost:4317`; HTTP/protobuf `http://localhost:4318` | `http` or `https` base URL without user info, query, or fragment; trailing `/` is removed |
| `protocol` | `OTEL_EXPORTER_OTLP_PROTOCOL` | `grpc` | `grpc` or `http/protobuf`; case-insensitive |
| `service_name` | `OTEL_SERVICE_NAME` | `unknown_service` | Explicit value must be nonblank; exported as `service.name` |
| `metric_interval` | `OTEL_METRIC_EXPORT_INTERVAL` | `60` seconds | Field is seconds; environment value is integer milliseconds; minimum `1 ms` |
| `export_timeout` | `OTEL_EXPORTER_OTLP_TIMEOUT` | `10` seconds | Field is seconds; environment value is integer milliseconds; `0` is accepted (see timeouts) |
| `headers` | `OTEL_EXPORTER_OTLP_HEADERS` | none | Explicit mapping replaces the environment header set; explicit values are raw |
| `trusted_certificate` | `OTEL_EXPORTER_OTLP_CERTIFICATE` | system trust store | PEM bundle or DER X.509 CA path; requires `https`; blank environment value is unset |
| `client_certificate` / `client_private_key` | — | none | PEM client certificate and private key for mTLS; both are required and require `https` |
| `histogram_aggregation` | `OTEL_EXPORTER_OTLP_METRICS_DEFAULT_HISTOGRAM_AGGREGATION` | `explicit_bucket_histogram` | Also `base2_exponential_bucket_histogram` |
| `capture_a2a_payloads` | — | `True` | `False` omits A2A request/response attributes and replaces structured `message` bodies with `[REDACTED]` |
| `redact_sensitive_data` | — | `False` | Enables credential/URL cleaning and sensitive general-log key masking |
| `enabled` | — | `True` | Initial recording state; change at runtime with `set_enabled()` |
| `span_batch` | — | `BatchConfig(2048, 512, 5.0, 30.0)` | Queue size, export batch size, schedule delay (seconds), export timeout (seconds) |
| `log_batch` | — | `BatchConfig(2048, 512, 1.0, 30.0)` | Same fields; the default schedule delay is 1 second |

`BatchConfig` validates that `max_queue_size` is a positive integer, `max_export_batch_size` is a positive integer no larger than the queue, and `schedule_delay` and `export_timeout` are finite, non-negative numbers of seconds. `schedule_delay=0` exports as soon as possible. The span and log batch timeout defaults are both 30 seconds.

## Protocol, headers, and TLS

For OTLP/gRPC the endpoint is used as supplied. For OTLP/HTTP with protobuf, supply the Collector base URL; the SDK appends `/v1/traces`, `/v1/metrics`, and `/v1/logs`. Configure the Collector's receivers and pipelines separately.

`OTEL_EXPORTER_OTLP_HEADERS` is a comma-separated list of `key=value` pairs. Values are percent-decoded (`%XX`; `+` becomes a space), and header names are normalized to lowercase. Values supplied through `SdkConfig.headers` are used as-is and are not percent-decoded; names are normalized to lowercase. Any explicit `headers` mapping replaces the entire environment set rather than merging entries. Duplicate names after normalization, invalid names, control characters (tab is allowed), malformed percent escapes, and non-string values are rejected; error messages do not echo header values.

`trusted_certificate` (or a nonblank `OTEL_EXPORTER_OTLP_CERTIFICATE`) accepts a PEM certificate, a PEM bundle containing multiple certificates, or a single DER-encoded X.509 CA certificate. The certificate is validated and requires an `https` endpoint. A blank environment value is treated as unset, so the system trust store is used; an explicitly supplied blank or invalid path is rejected. PEM material is passed to the exporters directly. For a DER CA, the SDK converts the certificate to PEM bytes: gRPC uses the converted PEM bytes as root certificates, while HTTP/protobuf receives a temporary `.pem` file in the system temporary directory. The SDK removes the temporary file it created when that configuration is retired by a successful `update_exporters()`, when a failed or rejected replacement is discarded, and when `close()` closes the active configuration. An abrupt process termination can leave the file behind; the SDK does not scan or remove unrelated files.

For mutual TLS, set both `client_certificate` and `client_private_key` to PEM files; DER client certificates are not accepted. Both must be configured together, the endpoint must use `https`, and the pair is validated during resolution. Certificate files are read when the configuration is resolved; replacing file contents later does not change a running SDK until a new start or a successful `update_exporters()`.

### Generating test certificates

`scripts/integration_smoke.py` generates throwaway certificates with OpenSSL for its TLS checks. The following commands reproduce them for a manual Collector setup. The CA must carry `keyUsage=keyCertSign,cRLSign`, otherwise the TLS stack rejects the certificates it signed, and the server certificate needs a `subjectAltName` that matches the endpoint host. Prefer `https://127.0.0.1:<port>` over `localhost`; on some machines the first Python connection to `localhost` stalls while the name is resolved.

```powershell
openssl req -x509 -newkey rsa:2048 -nodes -keyout ca-key.pem -out ca-cert.pem -days 2 -sha256 `
  -subj "/CN=OpenAN Integration Smoke CA" `
  -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign,cRLSign"
"subjectAltName=DNS:localhost,IP:127.0.0.1`nextendedKeyUsage=serverAuth`nkeyUsage=digitalSignature,keyEncipherment" |
  Set-Content -NoNewline server.ext
openssl req -newkey rsa:2048 -nodes -keyout server-key.pem -out server.csr -subj "/CN=localhost"
openssl x509 -req -in server.csr -CA ca-cert.pem -CAkey ca-key.pem -CAcreateserial -out server-cert.pem -days 2 -sha256 -extfile server.ext
"extendedKeyUsage=clientAuth`nkeyUsage=digitalSignature,keyEncipherment" | Set-Content -NoNewline client.ext
openssl req -newkey rsa:2048 -nodes -keyout client-key.pem -out client.csr -subj "/CN=openan-client"
openssl x509 -req -in client.csr -CA ca-cert.pem -CAkey ca-key.pem -CAcreateserial -out client-cert.pem -days 2 -sha256 -extfile client.ext
```

Use `ca-cert.pem` as `trusted_certificate`, `server-cert.pem`/`server-key.pem` for the Collector's TLS receiver, and `client-cert.pem`/`client-key.pem` as `client_certificate`/`client_private_key`. [`examples/collector_tls.py`](../../examples/collector_tls.py) and the Collector configuration files [`examples/collector-tls.yaml`](../../examples/collector-tls.yaml) and [`examples/collector-auth-tls-config.yaml`](../../examples/collector-auth-tls-config.yaml) show the matching SDK and Collector settings.

## Batch processors, timeouts, and flush

Durations in the Python API are seconds. OpenTelemetry environment duration variables remain milliseconds.

- `SdkConfig.export_timeout` is passed as the OTLP exporter request timeout. `0` maps to one year (365 days) as a practical approximation of Java's "no deadline", because OpenTelemetry Python treats `None` as "use the environment/default"; it is not a literal infinite timeout. For spans and logs the request timeout is further capped by the effective `BatchConfig.export_timeout` (zero maps to 30000 ms), so the exporter timeout is `min(effective SdkConfig.export_timeout, effective BatchConfig.export_timeout)`. Metrics use `SdkConfig.export_timeout` directly.
- The periodic metric reader receives `export_timeout_millis` derived from `SdkConfig.export_timeout`; a zero value uses 30000 ms there. The span and log batch processors still receive `export_timeout_millis` from `BatchConfig.export_timeout` (zero maps to 30000 ms), but OpenTelemetry Python ignores that processor setting. The SDK therefore passes the effective span/log batch timeout as the OTLP exporter request timeout, so it bounds each export request instead of being ignored. This does not bound queueing or the whole batch cycle; use `sdk.flush(timeout)` for a hard wait deadline.
- `sdk.flush(timeout)` is a separate hard-deadline wait. It validates that `timeout` is a finite, non-negative number of seconds (default 10), starts one daemon thread per provider, and waits only until the deadline. It returns `False` if a provider flush fails or raises, if the deadline expires while a provider thread is still running, or if new exporter failures were observed since the preceding flush. A timed-out provider flush can continue on its background daemon thread after `flush()` returns; `flush()` does not kill it or prove delivery to the Collector.

## Histogram aggregation and exemplars

`histogram_aggregation=explicit_bucket_histogram` (the default) applies fixed second-based boundaries (`0.001` through `3600`) to the five A2A-T duration histograms: `task.duration`, `authorization.duration`, `workflow.duration`, `step.duration`, and `substep.duration`. Other histograms use the OpenTelemetry SDK default explicit aggregation. `base2_exponential_bucket_histogram` applies exponential histogram aggregation to all histograms. The meter provider uses `TraceBasedExemplarFilter`; passing `span=` to `metric()` records the measurement with that span's context. Exemplar visibility still depends on sampling, the exporter, the Collector, and the backend.

## Service instance identity

All three providers share one `Resource` whose `service.name` is the configured `service_name` and whose `service.instance.id` is resolved once at SDK start. The instance ID follows the Java rules: the last matching `service.instance.id` entry in `OTEL_RESOURCE_ATTRIBUTES` wins, values are trimmed and URL-decoded with `+` preserved, and a blank, invalid, or longer-than-200-character value falls back to a new UUID. Without a configured value, each SDK start gets a new UUID. `ObservabilitySdk.instance_id(attributes=None)` exposes the same resolution as a static helper; passing a string uses it as the `OTEL_RESOURCE_ATTRIBUTES` content.

## Runtime updates and diagnostics

`sdk.update_exporters(config)` resolves a replacement configuration, builds all three replacement exporters, drains the current providers with their `force_flush()` method, and then swaps the exporters while keeping the providers and instruments. Only `endpoint`, `protocol`, `headers`, `export_timeout`, and TLS material may change. `service_name`, `metric_interval`, `histogram_aggregation`, `capture_a2a_payloads`, `redact_sensitive_data`, `span_batch`, and `log_batch` must match the running provider settings. `enabled` is neither compared nor applied.

The update returns a `bool` and does not raise for rejected or failed updates. It does not use `sdk.flush()`, is not rejected by historical export failures, and does not advance the flush failure-reporting baseline. A provider `force_flush()` failure rejects the update and shuts down the replacement exporters. If an old exporter fails during shutdown after the swap, the replacement stays installed and the method returns `False`; it does not roll back. See [operations](operations.md) for troubleshooting and failure counts.

`config.diagnostic_summary(environ=None)` on an `SdkConfig` instance returns an immutable string mapping with `endpointOrigin` (scheme and authority only), `protocol`, `serviceName`, `metricInterval` and `exportTimeout` as ISO-8601 durations, `histogramAggregation`, `histogramAggregationSource`, `captureA2aPayloads`, `redactSensitiveData`, and the `*Source` keys (`builder`, `environment`, or `default`). Headers, paths, and TLS material are omitted. `sdk.diagnostic_summary()` returns the active settings and sources, provider-fixed source fields, and `sdkVersion`. `sdk.runtime_status()` reports `enabled`, `closed`, and `reconfiguring`; these are local states, not Collector health.

## Configuration errors

Invalid settings raise `ValueError` from `SdkConfig.resolve()`, and therefore from `ObservabilitySdk.start()`, before any exporter is built. The message has the form `Invalid <setting> (<source>): <reason>`, where `<source>` names the `SdkConfig` option (`option "export_timeout"`) or the environment variable (`OTEL_EXPORTER_OTLP_TIMEOUT`) that supplied the rejected value. The reason states what was expected or echoes the rejected non-secret value, for example `Invalid OTLP protocol (OTEL_EXPORTER_OTLP_PROTOCOL): expected "grpc" or "http/protobuf", got "grpcx"` or `Invalid export timeout (option "export_timeout"): must be finite and non-negative`. Header names and values, endpoint paths, and certificate contents are never echoed.

## Verify effective settings

```python
from openan_observability_sdk import ObservabilitySdk

with ObservabilitySdk.start() as sdk:
    for key, value in sdk.diagnostic_summary().items():
        print(f"{key}={value}")
    print(dict(sdk.runtime_status()))
```

Invalid settings fail fast at `start()`; use the [operations guide](operations.md) to check actual delivery to the Collector and backend.
