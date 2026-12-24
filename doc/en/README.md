# Python SDK documentation

[简体中文](../zh/README.md)

The Python package ports the Java core SDK behavior and public equivalents; Java-only adapter modules are not included. These documents describe the current source branch and the final merged behavior of the Python SDK.

1. [Development guide](development-guide.md): package layout, startup, signal recording, context, testing, and contribution workflow.
2. [Configuration guide](configuration.md): code and environment configuration, precedence, TLS, batch/timeout limits, runtime updates, and diagnostics.
3. [Signal catalog](signal-catalog.md): bundled YAML definitions, signal counts, names, attributes, required fields, types, and units for version 1.0.0.
4. [API reference](api-reference.md): public classes, methods, lifecycle, propagation, and Java-to-Python API mapping.
5. [OTel mapping](otel-mapping.md): how SDK inputs map to spans, metrics, logs, resource, instrumentation scope, and exemplars.
6. [Durable tasks and webhooks](durable-task-context.md): `TaskTraceContext`, carrier storage, callback restoration, and host responsibilities.
7. [Operations and troubleshooting](operations.md): flush/close/update behavior, failure counts, timeouts, certificates, Collector checks, and instance identity.
8. [A2A integration](a2a-integration.md): optional adapter built on the official experimental A2A OpenTelemetry plugin; installation, registration, recorded telemetry, attribute mapping, callbacks, disabling, and limitations.
9. [Business metrics view](business-metrics-view.md): how recorded workflow, step, A2A, token, and error signals answer business questions; metric names, dimensions, formulas, queries, and exemplars.
10. [Integration coverage](integration-coverage.md): what the core and adapter tests verify with in-memory exporters, mocked exporters, a loopback HTTP server, and a child process, and what remains unverified.

For the project overview and quick start, see the [README](../../README.md).
