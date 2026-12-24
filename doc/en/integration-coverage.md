# Integration Coverage

This page describes what the automated Python tests validate for the core SDK
and the optional in-repository A2A adapter, and what they do not validate. It
is not a claim of end-to-end delivery to a real OpenTelemetry Collector,
storage backend, or external A2A peer. This page covers Python only; the Java
SDK documents its own integration coverage in its design docs.

## Test suites

| Suite | Command (from the repository root) | Tests at this branch | Requirements |
|---|---|---|---|
| Core SDK | `.venv\Scripts\python.exe -m unittest discover -s tests` | 143 | stdlib `unittest`; in-memory exporters, a loopback HTTP server, and mocked gRPC exporter classes. No external network. |
| A2A adapter | `$env:PYTHONPATH = "$PWD\a2a\src"; .venv\Scripts\python.exe -m unittest discover -s a2a\tests` | 52 | The adapter and its test dependencies from `a2a/` (installed `a2a-sdk` 1.4.1 and the core SDK); in-memory exporters and a fake client transport. No external network. |

Both suites also pass the lint check
`.venv\Scripts\ruff.exe check src tests a2a/src a2a/tests examples`. The counts
above describe this branch; run discovery to get the current count. The
adapter package has not been separately published to PyPI yet; install it from
`a2a/` for local testing.

## Core SDK coverage

| Area | Test module (tests) | Environment | What is exercised |
|---|---|---|---|
| Bundled definitions and signal rules | `tests/test_signal_definitions.py` (9), `tests/test_signal_schema.py` (35) | Pure Python / bundled YAML | The three bundled definitions load with the expected versions, names, types, units, dimensions, and attribute sets; every configured signal and metric is checked against its definition. Schema negative tests drive the real loader with temporary YAML to cover duplicate trace / log / metric / attribute / extension definitions, invalid signal `type` / `value_type` / `protocol`, server-only trace rules and missing special traces, client/server trace overlap, and other rules the loader enforces. |
| Traces | `tests/test_traces.py` (14) | In-memory span exporter | A2A operation names and allowed kinds, kind rules, stream/subscription parent-child structure, attribute allowlists and aliases, payload redaction and cleaning, atomic attribute updates, span status and context-manager semantics, and the disabled facade. |
| Metrics and logs | `tests/test_metrics_logs.py` (13) | In-memory metric reader and log exporter | Every configured metric's unit, type, and dimensions; invalid values and dimensions; forced `gen_ai.system=a2a` and accepted names; trace-based exemplars through an explicit `span=` context; structured and general logs, severity, timestamps, redaction, and exception fields. |
| Extensions, A2A-T, cancellation | `tests/test_extensions.py` (5), `tests/test_stream_cancellation.py` (6) | In-memory span exporter | Extension selection and cross-extension rules, terminal results on traces and logs, workflow/agent automation flags, borrowing and enriching external spans, and stream-cancellation context handling. |
| Trace context propagation and durable task context | `tests/test_propagation.py` (12) | In-process threads and a fresh child Python process | W3C `traceparent` / `tracestate` inject/extract, root-context extraction, custom getters/setters, wrap helpers and executor proxy. `TaskTraceContext` capture, lowercase-header filtering and validation, and restore across threads; the cross-process test captures headers in the parent, passes only those headers to a new Python subprocess, restores there, and asserts trace ID, span ID, and the parent relationship of a child span. |
| Configuration and certificates | `tests/test_config.py` (12), `tests/test_certificates.py` (7) | Pure Python, temporary files, real exporter objects | Defaults and environment/explicit precedence, units, protocol, endpoint origin, headers, timeouts, histogram aggregation, capture/redaction, and batch validation. Certificate tests cover PEM and DER CA handling, bundle and client-certificate rules, temporary PEM creation and cleanup on close / `update_exporters`, and real exporter construction with certificate file paths; they do not perform a TLS handshake. |
| Exporter selection and wiring | `tests/test_exporter_wiring.py` (7) | Mocked HTTP and gRPC exporter classes; no sockets | The SDK's real exporter-building path selects HTTP/protobuf or gRPC exporters, computes the per-signal HTTP endpoints, and passes endpoint, headers, timeout, and TLS arguments through. For gRPC it checks the channel credentials built from the root certificate, client key, and certificate chain, and the plaintext case. It also covers exporter construction failure cleanup and rejected protocol values. |
| OTLP/HTTP delivery and recovery | `tests/test_otlp_http.py` (2) | Real OTLP/HTTP exporters against a `ThreadingHTTPServer` bound to `127.0.0.1` on an ephemeral port | A real local HTTP exchange: trace, metric, and log requests are POSTed to `/v1/traces`, `/v1/metrics`, and `/v1/logs` with the configured header and protobuf content type. A second test returns HTTP 500 from the local server, then 200: it asserts `flush()` and `export_failure_counts()` report the per-signal failures, and that a later successful export recovers without rewriting the failure count. The server only records requests and returns a status; it does not parse OTLP protobuf or store data. |
| Runtime lifecycle and diagnostics | `tests/test_sdk_runtime.py` (17) | In-memory and fake exporters | Start/close, `flush()` hard timeout, `update_exporters()`, the enabled switch, per-signal export failure counters, histogram aggregation and the `TraceBasedExemplarFilter`, cancellation processor ordering, zero timeouts, and instrumentation scope names. `test_instrumentation_scope_names_match_java` asserts the trace, metric, and log scope name `a2at.observability`. |
| Instance identity | `tests/test_instance_identity.py` (4) | In-memory exporters | Provider identity, `service.instance.id` precedence and encoding rules, `service.name` override, and invalid-resource fallback. |

## A2A adapter coverage

The adapter is exercised in-process with the real official `a2a-sdk` plugin and
proto types, an in-memory `Telemetry` pipeline, and a fake `ClientTransport`
for client calls. It does not start a real network server or call a real A2A
peer.

| Area | Test module (tests) | What is exercised |
|---|---|---|
| Mapping | `a2a/tests/test_mapping.py` (16) | All official SDK methods map to canonical operations; request and event attribute extraction reads only permitted identifiers and structure, never message text or secrets; mapped attributes are accepted by the core definitions. |
| Options and safety | `a2a/tests/test_options.py` (12) | Attribute providers, response observers, borrowed-span handle safety, disabled SDK / official plugin behavior, unknown methods, enrichment of every canonical operation, and cleanup of per-call state and context. |
| Client | `a2a/tests/test_client.py` (14) | Factory order (official plugin then enrichment), provider handoff, global registration timing, unary success/error/cancellation, stream event and end children, duration metrics recorded once, stream errors and cancellation, and early stream close. |
| Server | `a2a/tests/test_server.py` (10) | Standalone incoming W3C parent, reuse of official HTTP/gRPC transport spans without creating duplicates, server stream event and end children, subscription naming, error and cancellation behavior, attribute provider and observer safety, and that servers record no duration metrics. |

The official plugin owns main spans, so those keep the official scope
`a2a-python-sdk.otel`; the enrichment spans and metrics added by the SDK use
`a2at.observability`. Adapter tests assert the enrichment span and metric
scopes, and the core runtime test asserts the scope for the core providers.

## Local example

[`examples/local-collector/`](../../examples/local-collector/) contains a
minimal Collector configuration (OTLP receiver plus debug exporter) for
printing exports locally. It is an example only: no automated test starts a
Collector, and it provides no storage, dashboards, or query backend. The
business metrics formulas in [Business Metrics View](business-metrics-view.md)
are likewise query examples, not bundled dashboards.

## What is not covered

- **No real Collector or backend.** No test starts an OpenTelemetry Collector,
  Prometheus, Jaeger, OpenSearch, or a dashboard/query service. Collector
  parsing, retry/queue behavior, retention, and end-to-end delivery are out of
  scope. The local HTTP test returns an empty success body; it does not prove
  Collector acceptance.
- **No real gRPC or TLS transport.** gRPC exporter selection and TLS arguments
  are verified with mocked exporter classes. No test performs a gRPC call, a
  TLS handshake, server-certificate verification, or mTLS against a real
  endpoint. The local HTTP test is plaintext loopback only. Certificate tests
  cover file parsing and exporter construction, not handshake behavior.
- **Limited network failure modeling.** The failure test uses HTTP 500 and then
  recovery for one flush each. DNS errors, connection resets, request
  timeouts, partial signal failures over the wire, retry/backoff timing,
  Collector restarts, and clock skew are not exercised.
- **No real webhook or task store.** `TaskTraceContext` is validated across
  threads and into a fresh Python child process with captured headers. Real
  database persistence, webhook authentication, task lookup/matching, replay,
  expiry, and idempotency remain host responsibilities and are not tested.
- **No external A2A peer.** Adapter client and server behavior is tested
  in-process with the installed official `a2a-sdk` 1.4.1 and a fake transport.
  Real HTTP/gRPC A2A transport, third-party agents, and cross-language
  interoperability are not covered.
- **No Java runtime comparison.** `test_signal_definitions.py` compares bundled
  YAML with the Java resources only when a sibling Java checkout is available;
  it is skipped otherwise. There is no cross-language runtime or wire-level
  parity test in this repository.
- **No performance, load, or concurrency stress tests.** The suite checks
  deterministic functional behavior, including cross-thread context
  restoration, but not throughput or resource limits.

For a real deployment, verify the actual protocol, TLS, authentication,
Collector pipelines, and backend queries in the target environment.
