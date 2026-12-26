# Trace context for durable tasks and webhooks

[简体中文](../zh/长周期任务与Webhook.md) · [API reference](api-reference.md) · [Operations](operations.md)

`TaskTraceContext` carries only validated W3C `traceparent` / `tracestate` headers. The host owns authentication, lookup by trusted task ID, access controls, persistence, expiration, concurrency, and idempotency. Do not trust a carrier supplied by an unauthenticated callback or attach one task's carrier to another task. The SDK does not provide durable task storage, automatic webhook attachment, retries, or exactly-once processing.

## API

- `TaskTraceContext.capture(context=None)` captures the current context (or the supplied OpenTelemetry `Context`) and returns a `TaskTraceContext`, or `None` when no valid span context exists. Capture while the span representing the task is current, for example inside `with span.make_current():`.
- `TaskTraceContext.from_headers(headers)` requires a mapping. It reads only the lowercase keys `traceparent` and `tracestate` whose values are strings, ignores every other field, validates the extracted span context, and returns `None` when the carrier is missing or invalid. A `None` or non-mapping argument raises `ValueError`. Headers with different key casing must be normalized to lowercase by the host before calling.
- `saved.headers` is a read-only `MappingProxyType` containing only the minimal W3C carrier. Persist these fields alongside the authenticated task ID under the task's access controls and retention policy. `tracestate` can contain vendor-specific or sensitive data and is not an authentication credential. The carrier excludes baggage, business data, and authentication headers.
- `saved.restore()` returns a remote OpenTelemetry `Context` extracted from the root context, independent of the current worker context. It does not attach itself; use `TraceContextPropagation.wrap(context, task)` or another attach mechanism.

```python
from openan_observability_sdk import SignalKind, TaskTraceContext, TraceContextPropagation

# While the task span is current:
with observe.trace("SendMessage", SignalKind.CLIENT, attrs) as span:
    with span.make_current():
        saved = TaskTraceContext.capture()
    if saved is not None:
        # Host-owned persistence, keyed by the authenticated task ID.
        task_store.save(task_id, dict(saved.headers))

# Later, in the same process or after a restart:
headers = task_store.load(task_id)  # host-owned authenticated storage
carrier = TaskTraceContext.from_headers(headers or {})
parent = carrier.restore() if carrier is not None else TraceContextPropagation.extract({})

def handle():
    with observe.trace("workflow", SignalKind.INTERNAL, workflow_attributes) as span:
        process_task()
        span.ok()

TraceContextPropagation.wrap(parent, handle)()
```

The fallback `TraceContextPropagation.extract({})` starts from the root context, so a missing or invalid carrier does not inherit an unrelated worker span. `TraceContextPropagation.extract_to_current()` starts from the current context and is intended for a valid inbound carrier, not as a reset to root.

## Accepting a task

Capture the carrier while the task span is current, then persist it atomically with the task record. Persist only the W3C fields returned by `headers`; do not serialize an `ObservationSpan` object or the whole request context. Decide whether a task should share the caller's trace or start a new trace according to the application's trace conventions. The SDK records parent/child spans; it does not define a cross-service trace linking policy.

## Webhook or task recovery

Authenticate the request and authorize its task first; then load the carrier for that trusted task ID. A missing, invalid, or mismatched carrier must not inherit another task's worker context. The following pseudocode illustrates the flow; the host must implement authentication, persistence, and deduplication:

```python
task = task_store.authenticate_and_find(request)  # host-owned
if task is None or task.is_expired():
    return reject_request()
if not task_store.claim_notification(task.id, request.notification_id):
    return already_processed()

carrier = TaskTraceContext.from_headers(task.trace_headers)
parent = carrier.restore() if carrier is not None else TraceContextPropagation.extract({})

def handle():
    with observe.trace("workflow", SignalKind.INTERNAL, workflow_attributes(task)) as span:
        try:
            process_notification(task, request)
            span.ok()
        except Exception as error:
            span.error(error)
            raise

TraceContextPropagation.wrap(parent, handle)()
```

`claim_notification` is illustrative: host idempotency must be designed with business updates, retries, locking, and transactions. The SDK does not promise exactly-once processing. Decide whether a webhook should use a parent span or a new trace with a link based on actual causality and lifecycle. This example uses a parent-child relationship; using an ended span as a remote parent must also fit the application's trace conventions.

## Before integration

- Capture while the task span is current via `make_current()`; persist `traceparent` and optional `tracestate`, not an `ObservationSpan` object.
- Authenticate a callback and find the correct task before loading its headers. Use a root-extracted context when no valid carrier exists to avoid inheriting another request's thread context.
- For in-process asynchronous work, use `TraceContextPropagation.wrap()`, `wrap_consumer()`, `wrap_bi_consumer()`, or `wrap_executor()`. Durable storage is needed when recovery crosses process boundaries or restarts. See the [API reference](api-reference.md#tracecontextpropagation-and-tasktracecontext).
- Compare task and callback trace IDs and parent span IDs; separately test missing, invalid, and wrong-task carriers and duplicate callbacks.
- Keep callback authentication, authorization, expiry, and idempotency checks in the host; never derive them from `traceparent` or `tracestate`.

## Verification boundary

The Python tests use in-memory or fake exporters, threads, and a real Python child process to check capture, header filtering, validation, and restoration across threads and process boundaries. The child-process test restores the persisted carrier in a fresh Python process and verifies that child spans use the saved remote parent. They do not validate a real database, webhook authentication, task replay, expiration, or idempotency. For a real host, test multiple tasks in one trace, concurrent duplicate callbacks, wrong identity, expiry, and persistence across a real process restart, then inspect parentage at the Collector.
