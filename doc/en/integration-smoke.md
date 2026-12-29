# Real integration smoke tests

[简体中文](../zh/集成冒烟测试.md) · [Documentation index](README.md) · [Development guide](development-guide.md) · [Operations](operations.md)

`scripts/integration_smoke.py` contains opt-in end-to-end checks that exercise the SDK against real infrastructure: a Dockerized OpenTelemetry Collector and the official `a2a-sdk` HTTP server and client with `create_a2a_plugin`. The default unittest suite stays offline; `tests/test_integration_smoke.py` covers Collector configuration generation, OTLP JSON parsing, payload validation, OpenSSL certificate generation, the authentication gateway, and the hanging-server helper without Docker or network access.

## Prerequisites

- Python 3.10 or later with the repository virtual environment and the package dependencies installed (including `PyYAML`).
- A Docker daemon and the cached image `otel/opentelemetry-collector:0.139.0`, or another image passed with `--image`. The `file` exporter and the OTLP receivers are required. The authenticated mode uses the same image behind a local gateway; it does not need the contrib image.
- OpenSSL. The script looks on `PATH`, in the Git for Windows directory (`C:\Program Files\Git\usr\bin\openssl.exe`), and in common Unix locations; use `--openssl <path>` to override.
- For the A2A checks, `a2a-sdk[telemetry]` and `a2a-sdk[http-server]` must be installed (for example `pip install -e a2a` followed by `pip install "a2a-sdk[http-server]"`; the latter adds the Starlette and uvicorn packages used by the real HTTP server). The script adds the repository's `src` and `a2a/src` directories to `sys.path`, so a local editable install of the adapter is not required.
- Only localhost and Docker are needed. No backend, external network service, or cloud credentials are involved.

## Commands

Run from the repository root:

```powershell
# All checks: seven Collector modes, negative TLS/mTLS checks, the flush-deadline
# check, and the A2A in-memory and A2A-through-Collector checks.
.\.venv\Scripts\python.exe scripts\integration_smoke.py all

# Collector smoke only, optionally a subset of modes.
.\.venv\Scripts\python.exe scripts\integration_smoke.py collector
.\.venv\Scripts\python.exe scripts\integration_smoke.py collector --modes plain-http,plain-grpc,tls-http,tls-grpc,mtls-http,mtls-grpc
.\.venv\Scripts\python.exe scripts\integration_smoke.py collector --modes auth-http

# Real A2A HTTP transport with in-memory exporters, or also exporting to the Collector.
.\.venv\Scripts\python.exe scripts\integration_smoke.py a2a
.\.venv\Scripts\python.exe scripts\integration_smoke.py a2a --collector

# Keep generated certificates, Collector configuration, and exported JSON for inspection.
.\.venv\Scripts\python.exe scripts\integration_smoke.py all --keep-artifacts
```

Options:

| Option | Default | Meaning |
|---|---|---|
| `--modes` | all seven modes | Comma-separated Collector modes: `plain-http`, `plain-grpc`, `tls-http`, `tls-grpc`, `mtls-http`, `mtls-grpc`, `auth-http` |
| `--image` | `otel/opentelemetry-collector:0.139.0` | Collector container image |
| `--openssl` | auto-detected | OpenSSL executable used to generate temporary certificates |
| `--wait` | `30` | Seconds to wait for Collector readiness and for exported data to appear |
| `--flush-timeout` | `20` | SDK flush timeout in seconds |
| `--keep-artifacts` | off | Keep the temporary artifacts directory and print its path |
| `--artifacts-dir` | temporary directory | Write Collector configuration, certificates, and output under this directory and keep them |

When any certificate-based mode (`tls-*`, `mtls-*`, or `auth-http`) is selected, the script also runs the negative TLS/mTLS checks. The flush-deadline check runs for every `collector` and `all` invocation.

## What is verified

### Collector matrix

Each Collector mode starts a fresh `otel/opentelemetry-collector` container on random localhost ports with a generated configuration that enables both the OTLP gRPC and HTTP receivers and `file` exporters for traces, metrics, and logs. The script generates a temporary CA, a server certificate with SANs `localhost` and `127.0.0.1` and server authentication EKU, and a client certificate with client authentication EKU. Private keys never leave the temporary directory.

For every mode the real `ObservabilitySdk` exports a workflow span, a structured log, a counter, and a histogram through the configured protocol and TLS settings:

- `plain-*`: `http://127.0.0.1:<port>` without TLS.
- `tls-*`: `https://127.0.0.1:<port>` with `trusted_certificate` set to the generated CA.
- `mtls-*`: `https://127.0.0.1:<port>` with `trusted_certificate`, `client_certificate`, and `client_private_key` set to the generated files.
- `auth-http`: `https://localhost:<gateway-port>` through the local authentication gateway described below, with both `Authorization: Bearer ...` and `x-openan-api-key` headers.

After flushing, the script parses the Collector's file-exporter JSON and checks the exported resource `service.name`, instrumentation scope `a2at.observability`, the workflow span name, kind and attributes, the log body/event name and its trace/span linkage, the counter and histogram names and dimensions, and a trace-linked exemplar. The periodic metric reader may export cumulative series in several batches, so metric checks aggregate matching points across batches instead of requiring a single record.

### Authentication gateway and arbitrary headers

`auth-http` starts a small TLS gateway on a random localhost port in front of a plaintext Collector. The gateway accepts an OTLP request only when it carries the exact `Authorization: Bearer <token>` value and the exact `x-openan-api-key: <key>` value; it records every request status, strips both credentials, and forwards the request to the Collector. The real SDK is configured with `headers={"Authorization": ..., "x-openan-api-key": ...}` and `trusted_certificate`.

The script verifies three requests through the real SDK:

- valid token and API key: all three signals arrive in the Collector with the expected resource, scope, names, attributes, and trace linkage; the gateway records `200`;
- wrong bearer token: the gateway rejects with `401`, `sdk.flush()` returns `False` with a new export failure, and no telemetry for that service appears in the Collector;
- wrong API key: the gateway rejects with `403`, `sdk.flush()` returns `False` with a new export failure, and no telemetry for that service appears in the Collector.

This proves that both the standard `Authorization` header and an arbitrary custom header configured through `SdkConfig.headers` reach a real gateway in front of the Collector, and that rejected credentials are surfaced to the application through the SDK flush result. The gateway is a test component; production deployments should terminate authentication in their own gateway/ingress or use a Collector authenticator extension as shown in `examples/collector-auth-tls-config.yaml`.

### Negative TLS and mTLS checks

The negative checks reuse temporary TLS and mTLS Collectors and assert that the SDK does not silently report success when the secure connection is invalid. Each case asserts that `sdk.flush()` returns `False`, that a new export failure was recorded, and that the Collector received no telemetry for the attempted service:

- untrusted CA: the client trusts a different CA than the one that signed the server certificate, over OTLP HTTP and gRPC;
- hostname mismatch: the server certificate is issued for `localhost` only, while the client connects to `https://127.0.0.1:<port>`, over OTLP HTTP and gRPC;
- missing client certificate: an mTLS Collector requires a client certificate and the SDK does not configure one, over OTLP HTTP and gRPC;
- mismatched client certificate/key: the SDK rejects an invalid client certificate/private key pair with `ValueError` before exporting.

### Flush deadline against a hanging endpoint

A local TCP server accepts connections but never sends a response. With `export_timeout=5.0` and `flush_timeout=2.0`, the script asserts that `sdk.flush(timeout=2.0)` returns `False`, that it returns in less than the 5-second exporter timeout, and that the server actually accepted at least one connection. This checks the documented flush deadline independently of any Collector.

### Real A2A transport

The A2A check starts a real official `a2a-sdk` HTTP server on a random localhost port: Starlette with the SDK's agent-card and JSON-RPC routes (`create_agent_card_routes` and `create_jsonrpc_routes`), `DefaultRequestHandlerV2`, `InMemoryTaskStore`, an echo `AgentExecutor`, and `create_a2a_plugin` registered as the global plugin manager. A real official client created with `ClientFactory(ClientConfig(streaming=True, ...)).create_from_url(...)` sends a streaming `SendStreamingMessage` request. The script validates:

- a client span and a server span named `SendStreamingMessage` in the official A2A instrumentation scope, sharing one trace and linked by parent span ID;
- W3C `traceparent` injection on the real HTTP request and extraction by the server (sampled flag set);
- the streaming `-event` and `-end` child spans with their message attributes;
- client and streaming duration metrics with the expected operation and system attributes;
- the streamed reply text.

With `--collector`, the same run also exports the A2A telemetry to a Docker Collector over OTLP HTTP and validates the spans and metrics there.

## Example configurations

- `examples/collector_tls.py` is a runnable SDK example driven by `OPENAN_EXAMPLE_ENDPOINT`, `OPENAN_EXAMPLE_PROTOCOL`, `OPENAN_EXAMPLE_CA`, `OPENAN_EXAMPLE_CLIENT_CERT`, `OPENAN_EXAMPLE_CLIENT_KEY`, `OPENAN_EXAMPLE_BEARER_TOKEN`, and `OPENAN_EXAMPLE_API_KEY`. It exports a workflow span, log, and metric and returns non-zero when `sdk.flush()` fails.
- `examples/collector-tls.yaml` is a core-image Collector configuration for OTLP gRPC/HTTP with server TLS; uncomment `client_ca_file` for mTLS.
- `examples/collector-auth-tls-config.yaml` is a contrib-image example using the `bearertokenauth` extension. That extension validates only `Authorization: Bearer`; custom headers such as `x-openan-api-key` need an authenticating gateway/ingress or a different authenticator.

The example YAML files are deployment starting points and are not executed by the smoke script, which generates its own temporary configuration. Always use TLS when sending credentials.

## Cleanup and failure behavior

By default the script removes the Collector containers, temporary certificates, configuration, and output directory even when a check fails. It also closes the authentication gateway and hanging TCP server in `finally` blocks. On failure it prints the tail of the relevant Collector logs to help diagnose the problem. `--keep-artifacts` or `--artifacts-dir` keeps the generated files for inspection; never commit certificates, private keys, or exported telemetry. Each mode uses distinct container names, ports, and output files so a previous run does not satisfy a later check.

These checks are not part of the default offline unittest suite and are not required for a normal pull request. See the [operations guide](operations.md) for the production verification boundary.
