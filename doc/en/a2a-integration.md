# A2A integration guide

[简体中文](../zh/A2A集成指南.md) · [Documentation index](README.md) · [API reference](api-reference.md) · [OTel mapping](otel-mapping.md) · [Development guide](development-guide.md)

`openan-observability-sdk-a2a` is an optional Python package with two ways to observe A2A calls. For the built-in `a2a-sdk` client and request handler, it adds OpenAN A2A attributes, stream child spans, and client duration metrics on top of the official experimental OpenTelemetry plugin. For custom `ClientTransport` and `RequestHandler` implementations that bypass that plugin, standalone wrappers create the main span and emit the same OpenAN telemetry. The core `openan-observability-sdk` package does not depend on A2A or `a2a-sdk`; installing the optional adapter is what brings in `a2a-sdk`.

On the plugin path, the adapter does not copy or reimplement the official plugin. The official `a2a.plugins.otel.OpenTelemetryPlugin` creates the main `CLIENT`/`SERVER` spans, injects and extracts W3C trace context, handles each stream event and the final response, and sets error status. The adapter's `OpenanEnrichmentPlugin` only adds enrichment on top of that official span. The wrapper path is described in [Custom transports and request handlers](#custom-transports-and-request-handlers).

## What each component owns

| Component | Responsibilities |
|---|---|
| Official `OpenTelemetryPlugin` | One main `CLIENT`/`SERVER` span per A2A call; W3C `traceparent`/`tracestate` injection and extraction; stream per-event handling and final-response handling; error status and its own attributes on the main span; reuse of an existing HTTP or gRPC transport `SERVER` span (`is_owned=False`, so the transport keeps ownership of the span's lifetime). |
| `OpenanEnrichmentPlugin` | Validated OpenAN protocol attributes on the official span through `observe.enrich_a2a_span()` and a borrowed `ObservationSpan` from `observe.borrow_a2a_span()`; `${operation}-event` and `${operation}-end` children for the two streaming operations; client-only duration metrics. It never creates or ends the main span and never reads or writes the official plugin's private `_SPAN_KEY` state. |
| `OpenanA2ATransport` | Wrapper path: implements `ClientTransport`; owns the main `CLIENT` span, W3C propagation, stream children, client duration metrics, and delegates every transport method to the wrapped implementation. |
| `OpenanA2ARequestHandler` | Wrapper path: implements `RequestHandler`; owns the main `SERVER` span, extracts an active or incoming parent, records stream children, and delegates every handler method to the wrapped implementation. |

Inside the official `wrap_client_call` and `wrap_server_call` hooks, the enrichment plugin calls `trace.get_current_span()` and accepts the span only when it is recording, its kind matches the call side (`CLIENT` or `SERVER`), and its public `a2a.method.name` attribute equals the canonical operation. A recording span with the wrong kind or method is left untouched, so enrichment never changes an unrelated application span.

## Requirements and installation

| Requirement | Version and notes |
|---|---|
| `a2a-sdk[telemetry]` | `>=1.4.1,<1.5`; tested with 1.4.1. The official `OpenTelemetryPlugin` is marked experimental, so its API may evolve within this range. |
| `openan-observability-sdk` | `>=1.0.0,<2` |
| Python | 3.10 or later (adapter package metadata) |

Install the adapter only after the core SDK 1.0.0 is installed. From the repository root:

```bash
pip install -e a2a
```

Alternatively, load the in-repository package without installing it:

```powershell
$env:PYTHONPATH = 'a2a/src'
```

```bash
PYTHONPATH=a2a/src python your_app.py
```

The adapter is not yet published as a separate package on PyPI, so `pip install openan-observability-sdk-a2a` is not a supported installation path for this version. The `a2a/` sources and tests are part of this repository.

## Register the composed plugin

Call `a2a.plugins.set_global(create_a2a_plugin(...))` **before** creating A2A clients or `DefaultRequestHandlerV2` instances. Those objects capture the global plugin manager at construction time, so registering later does not affect instances that already exist.

The following is a complete client-side example. It uses `a2a-sdk` 1.4.1, sends one streaming message, and flushes the SDK before closing it.

```python
import asyncio

from a2a import plugins
from a2a.client import ClientConfig, create_client
from a2a.types.a2a_pb2 import Message, Part, Role, SendMessageRequest
from openan_observability_sdk import ObservabilitySdk, SdkConfig
from openan_observability_sdk_a2a import A2AEnrichmentOptions, create_a2a_plugin


def add_attributes(operation, request, side):
    if operation == "SendMessage":
        return {"extension.name": "task-t", "task.type": "diagnosis"}
    return None


def observe_response(operation, request, response, span):
    # Synchronous callback; `span` is borrowed. Never end the official main span.
    return None


async def main() -> None:
    sdk = ObservabilitySdk.start(SdkConfig(service_name="a2a-client"))
    try:
        # Must run before creating clients or DefaultRequestHandlerV2.
        plugins.set_global(
            create_a2a_plugin(
                sdk,
                options=A2AEnrichmentOptions(
                    attribute_provider=add_attributes,
                    response_observer=observe_response,
                ),
            )
        )

        client = await create_client(
            "http://localhost:8000", ClientConfig(streaming=True)
        )
        request = SendMessageRequest(
            message=Message(
                message_id="message-1",
                context_id="context-1",
                role=Role.ROLE_USER,
                parts=[Part(text="diagnose the alarm")],
            )
        )

        async for event in client.send_message(request):
            payload = event.WhichOneof("payload")
            if payload is not None:
                print(payload)

        if not sdk.flush(timeout=10):
            raise RuntimeError("OTLP flush failed or timed out")
    finally:
        sdk.close()


if __name__ == "__main__":
    asyncio.run(main())
```

For a server, create `DefaultRequestHandlerV2` after the same `plugins.set_global(...)` call, for example `DefaultRequestHandlerV2(agent_executor=executor, task_store=task_store, agent_card=agent_card)`. The client, handler, and push sender all read the global manager when constructed.

`create_a2a_plugin(sdk_or_observe, *, options=None)` returns a `SequentialPluginManager` with two plugins in a fixed order:

1. the official `OpenTelemetryPlugin(tracer_provider=observe.get_tracer_provider())`;
2. `OpenanEnrichmentPlugin(observe, options)`.

The first argument may be an `ObservabilitySdk` (the factory calls `sdk.observe()`) or an `Observability` facade. Any other value raises `TypeError`; `OpenanEnrichmentPlugin` accepts only an `Observability`. `options` must be an `A2AEnrichmentOptions` instance or `None`. Because the official plugin uses the OpenAN SDK's tracer provider, the main and child spans share the SDK's resource and export pipeline.

To compose plugins manually, keep the official plugin first:

```python
from a2a.plugins.manager import sequential
from a2a.plugins.otel import OpenTelemetryPlugin
from openan_observability_sdk_a2a import OpenanEnrichmentPlugin

manager = sequential(
    OpenTelemetryPlugin(tracer_provider=observe.get_tracer_provider()),
    OpenanEnrichmentPlugin(observe),
)
```

If the order is reversed, the official plugin is absent, or the official plugin is disabled, enrichment cannot see the official span and safely does nothing. Do not register the official plugin twice or enable the legacy A2A tracing alongside this manager; the official plugin disables legacy tracing when it is constructed.

## Recorded telemetry

### Operations and spans

All 11 a2a-sdk methods supported by the adapter get an official main span on both the client and server sides. Only the two streaming operations get `-event` and `-end` children. Client duration metrics exist for every operation; servers record no duration metrics.

| a2a-sdk method | Canonical operation (span name and `operation.name`) | Main span | Children on both sides | Client duration metrics |
|---|---|---|---|---|
| `send_message` | `SendMessage` | CLIENT and SERVER | none | `gen_ai.client.operation.duration` |
| `send_message_streaming` | `SendStreamingMessage` | CLIENT and SERVER | `SendStreamingMessage-event`, `SendStreamingMessage-end` | both duration metrics |
| `subscribe` | `SubscribeToTask` | CLIENT and SERVER | `SubscribeToTask-event`, `SubscribeToTask-end` | both duration metrics |
| `get_task` | `GetTask` | CLIENT and SERVER | none | `gen_ai.client.operation.duration` |
| `list_tasks` | `ListTasks` | CLIENT and SERVER | none | `gen_ai.client.operation.duration` |
| `cancel_task` | `CancelTask` | CLIENT and SERVER | none | `gen_ai.client.operation.duration` |
| `create_task_push_notification_config` | `CreateTaskPushNotificationConfig` | CLIENT and SERVER | none | `gen_ai.client.operation.duration` |
| `get_task_push_notification_config` | `GetTaskPushNotificationConfig` | CLIENT and SERVER | none | `gen_ai.client.operation.duration` |
| `list_task_push_notification_configs` | `ListTaskPushNotificationConfigs` | CLIENT and SERVER | none | `gen_ai.client.operation.duration` |
| `delete_task_push_notification_config` | `DeleteTaskPushNotificationConfig` | CLIENT and SERVER | none | `gen_ai.client.operation.duration` |
| `get_extended_agent_card` | `GetExtendedAgentCard` | CLIENT and SERVER | none | `gen_ai.client.operation.duration` |

The names above apply to spans the official plugin creates. When a server call runs inside an existing HTTP or gRPC transport `SERVER` span, the official plugin reuses that span instead, so its name and scope remain those of the transport (an HTTP transport span is renamed to the operation; a gRPC transport span keeps its name).

### Main span, stream children, and lifecycle

The official plugin owns the single main span for a call. `SendStreamingMessage` and `SubscribeToTask` are the only operations for which enrichment creates children:

- One `${operation}-event` child per stream event observed by the hooks. Its kind matches the side (`CLIENT` or `SERVER`), its parent is the borrowed official main span, and its scope is `a2at.observability`.
- One `${operation}-end` child when the stream reaches its final response, whether the stream completes, fails, is cancelled, or the consumer stops early. It has the same kind, parent, and scope as the event children. If no event was observed, the child is still created and the observer's last-event argument is `None`.
- Events that are never observed do not get `-event` spans. Closing an async stream early still produces exactly one `-end` span and one set of client duration samples.

Unary operations never get `-event` or `-end` children. The main span is finished by the official plugin when the response is final; enrichment only writes attributes and status through the borrowed handle.

### Client duration metrics

- `gen_ai.client.operation.duration` is recorded once per completed client call for all 11 operations.
- `gen_ai.agent.a2a.streaming.duration` is recorded in addition for `SendStreamingMessage` and `SubscribeToTask`. Both streaming metrics use the same measured duration, from the start of the official wrap hook to the final response.
- Both histograms are in seconds and use the `a2at.observability` meter scope. Dimensions are `operation.name` (exported as `gen_ai.agent.a2a.operation.name`), the SDK-added `gen_ai.system=a2a`, and, on failure, `error.type` set to the exception class name. No other attributes are used as metric dimensions.
- Samples pass the borrowed official span as context, so trace-based exemplars can link a sample to the main span when sampling and the exporter support it.
- Servers do not record duration metrics.

### Errors, cancellation, and early stop

- An exception other than `asyncio.CancelledError` is a failure. Enrichment sets `error.type` to the exception class name (for example `RuntimeError`) and an error status on the `${operation}-end` child and on the borrowed official main span; client metrics include that `error.type` dimension. Stream `-event` spans already recorded stay OK. Unary failures do not call `response_observer`.
- The official plugin also handles the same error on its own main span, after the enrichment hook. It may overwrite `error.type` with its own value (for example `builtins.RuntimeError`). The final official main span therefore shows the official value, while the enrichment `-end` span and client metrics keep the exception class name. Unary calls have no `-end` span; their metrics still use the exception class name.
- `asyncio.CancelledError` is not a failure: no `error.type` is set on the main span, children, or metrics, and spans take the OK path. Cancellation still produces the `-end` child and client duration samples for streaming calls.
- Stopping a stream early is not a failure. The final hook still supplies the final response, so enrichment records one `-end` child and one set of duration samples. Only the events actually consumed receive `-event` children.

### Instrumentation scopes

- Main spans created by the official plugin use instrumentation scope `a2a-python-sdk.otel` (the official plugin also sets the scope version from `a2a-sdk`).
- OpenAN `-event`/`-end` spans and client metrics use scope `a2at.observability` (no scope version), from the OpenAN SDK.
- When the official server plugin reuses a transport `SERVER` span, that span keeps the transport's instrumentation scope. Enrichment still adds OpenAN attributes to it and parents the `a2at.observability` children to it.

This difference is expected because the main span is owned by the official plugin and the adapter reuses it. Do not filter expected A2A traces or metrics by a single scope.

## Attribute mapping

Enrichment reads only protocol identifiers and structural fields. It never extracts message text or part contents, artifact content, push-notification URLs or tokens, or authentication headers. The official plugin writes its own attributes independently. The names below are what the OpenAN enrichment writes.

### Request attributes by operation

Blank string values are omitted. `operation.name` is always recorded. `role` is written as the proto enum name such as `ROLE_USER`; an unspecified role is omitted. `parts.number` is recorded for a message even when it is zero; `extensions` is a comma-separated string and is omitted when empty. `task.status.state` is the proto enum name with `TASK_STATE_` removed and lowercased (for example `TASK_STATE_WORKING` becomes `working`); it is omitted when unspecified or unrecognized.

| Operation | Protocol source read | OpenAN attributes recorded |
|---|---|---|
| `SendMessage`, `SendStreamingMessage` | `payload.message` when present | `task_id` (`message.task_id`), `context_id` (`message.context_id`), `message_id` (`message.message_id`), `role`, `parts.number` (`len(message.parts)`), `extensions` |
| `GetTask`, `CancelTask`, `SubscribeToTask` | `payload.id` | `task_id` |
| `ListTasks` | `payload.context_id` | `context_id` |
| `CreateTaskPushNotificationConfig` | `payload.task_id`, `payload.id` | `task_id`, `config_id` |
| `GetTaskPushNotificationConfig`, `DeleteTaskPushNotificationConfig` | `payload.task_id`, `payload.id` | `task_id`, `config_id` |
| `ListTaskPushNotificationConfigs` | `payload.task_id` | `task_id` |
| `GetExtendedAgentCard` | nothing else | none beyond `operation.name` |

Push-notification configuration mapping reads only `task_id` and the configuration ID; it does not read `url`, `token`, or authentication data. `ListTasks` reads the request's `context_id`, not a task ID.

### Exported attribute names

| OpenAN short name | Exported attribute | Type and notes |
|---|---|---|
| `operation.name` | `gen_ai.agent.a2a.operation.name` | string; always the canonical operation, including on event and end spans |
| `task_id` | `gen_ai.agent.a2a.task_id` | string |
| `context_id` | `gen_ai.agent.a2a.context_id` | string |
| `message_id` | `gen_ai.agent.a2a.message_id` | string |
| `role` | `gen_ai.agent.a2a.role` | string, for example `ROLE_USER` |
| `parts.number` | `gen_ai.agent.a2a.parts.number` | integer |
| `extensions` | `gen_ai.agent.a2a.extensions` | string, comma-separated extension IDs |
| `config_id` | `gen_ai.agent.a2a.config_id` | string |
| `streaming-event` | `gen_ai.agent.a2a.streaming-event` | string; event spans only |
| `task.status.state` | `gen_ai.agent.a2a.task.status.state` | string; event spans only |
| `artifact.name` | `gen_ai.agent.a2at.artifact.name` | string; event spans only, when the artifact is present and has a name |
| `artifact.append` | `gen_ai.agent.a2at.artifact.append` | boolean; event spans only |
| `artifact.last_chunk` | `gen_ai.agent.a2at.artifact.last_chunk` | boolean; event spans only |
| `error.type` | `error.type` | string; set on enrichment `-end` spans on failure; the official main span may be overwritten by the official plugin |

The adapter does not copy message text, artifact text/raw data, or URLs into any of these attributes.

### Stream events

Client transports deliver a `StreamResponse` wrapper, while server handlers may yield the inner event messages. Both shapes are accepted: the wrapper is unwrapped through its `payload` oneof before mapping.

| Event proto message | Attributes beyond `operation.name` |
|---|---|
| `TaskStatusUpdateEvent` | `streaming-event`, `task_id`, `context_id`, `task.status.state` |
| `TaskArtifactUpdateEvent` | `streaming-event`, `task_id`, `context_id`, `artifact.append`, `artifact.last_chunk`; when the artifact is present, `artifact.name` (if non-blank) and `parts.number` (`len(artifact.parts)`) |
| `Message` | `streaming-event`, `task_id`, `context_id`, `message_id`, `role` (unless unspecified), `parts.number`, `extensions` (when non-empty) |
| `Task` | `streaming-event`, `task_id` (from `task.id`), `context_id`, `task.status.state` |
| Other or empty event | `operation.name`, plus `streaming-event` when the payload has a proto message name |

`streaming-event` is the proto message name, for example `TaskStatusUpdateEvent`, `TaskArtifactUpdateEvent`, `Message`, or `Task`. `artifact.append` and `artifact.last_chunk` are recorded as booleans even when the artifact is absent.

## Callback options

`A2AEnrichmentOptions` is a dataclass with two optional synchronous callbacks; both default to `None`. They run on the protocol call path, so keep them fast and exception-free. Any exception they raise, including `asyncio.CancelledError`, is logged and ignored so the A2A call and stream are not affected.

| Callback | Signature | When it runs | Contract |
|---|---|---|---|
| `attribute_provider` | `(operation, request, side)` returns a mapping or `None` | Once per call while the official main span is current, before the call proceeds. It is not called for unknown methods, a disabled OpenAN SDK, or when no official span is found. | `operation` is the canonical name; `request` is the protocol request payload (`ClientRequest.payload` or `ServerRequest.payload`); `side` is `"client"` or `"server"`. Returned SDK-defined attributes are merged over the protocol attributes, but `operation.name` always keeps the canonical value. A non-mapping return, an invalid attribute, or an exception logs a warning and falls back to the protocol attributes alone. |
| `response_observer` | `(operation, request, response, span)` returns `None` | For a successful unary call, once with the borrowed official main span (which may be the reused transport span on the server). For a stream, once per observed event with its `-event` child, then once at stream end with the `-end` child and the last observed event. Failed unary calls do not call it; cancellation takes the success path. | Receives protocol payloads as delivered to the hook (client payloads may be response wrappers, server stream payloads may be raw events). Exceptions are logged and ignored. Do not end or close the borrowed official span; closing that handle is a no-op. The return value is ignored. |

`attribute_provider` receives the request payload and may return extension attributes such as `{"extension.name": "task-t", "task.type": "diagnosis"}` only where the core signal definition allows them. `response_observer` is the place to inspect responses synchronously; a borrowed handle is valid for the callback but does not transfer ownership of the official span.

## Disabling and degradation

| Condition | Result |
|---|---|
| `A2A_OTEL_PLUGIN_ENABLED=false` set before the official plugin is constructed | The official plugin becomes a no-op: no main span is created, even when an outer span is current. Enrichment finds no official span and does nothing; it does not create replacement main spans, child spans, or metrics, and callbacks are not called. |
| OpenAN SDK disabled (`SdkConfig(enabled=False)` or `sdk.set_enabled(False)`) | Enrichment is a no-op for subsequent calls: no OpenAN attributes, children, metrics, or callbacks. Main spans and W3C propagation remain under the official plugin's control. |
| Unknown or future a2a-sdk method | Enrichment is skipped. The official plugin still handles the call and creates its span. |
| Official plugin missing, registered after enrichment, or its span not recording | Enrichment safely does nothing. It never falls back to an unrelated current span. |
| Official plugin's `a2a.method.name` attribute changes or disappears | Enrichment cannot identify the official span and safely does nothing; the A2A call is unaffected. |

The environment variable is read when the official plugin is constructed, so set it before calling `create_a2a_plugin`. A non-recording official span (for example due to sampling) is also not enriched.

## Custom transports and request handlers

The composed plugin observes calls made through the built-in `a2a-sdk` client and `DefaultRequestHandlerV2`. A custom `ClientTransport` or `RequestHandler` does not execute the official plugin hooks. Wrap it explicitly:

```python
from openan_observability_sdk import ObservabilitySdk
from openan_observability_sdk_a2a import observe_a2a_request_handler, observe_a2a_transport

sdk = ObservabilitySdk.start()
transport = observe_a2a_transport(MyTransport(...), sdk)
handler = observe_a2a_request_handler(MyHandler(...), sdk)
```

`observe_a2a_transport(transport, sdk_or_observe, *, options=None)` returns `OpenanA2ATransport`; `observe_a2a_request_handler(handler, sdk_or_observe, *, options=None)` returns `OpenanA2ARequestHandler`. The factories accept an `ObservabilitySdk` (the factory calls `sdk.observe()`) or an `Observability`. The constructors `OpenanA2ATransport(transport, observe, options=None)` and `OpenanA2ARequestHandler(handler, observe, options=None)` accept only an `Observability`. `options` must be an `A2AEnrichmentOptions` instance or `None`; invalid argument types raise `TypeError`.

Use either `create_a2a_plugin` or a wrapper for one call, not both. If the wrapped implementation already runs the official plugin hooks, wrapping it again creates duplicate spans and metrics.

| Wrapper behavior | Details |
|---|---|
| Main span | The wrapper creates and owns one main `CLIENT` or `SERVER` span per traced call, with the canonical operation name and the OpenAN scope `a2at.observability`. It writes the same validated protocol attributes and applies the same extension rules as the plugin path. |
| Covered operations | All `ClientTransport` methods except `close` are traced, including `get_extended_agent_card`. All `RequestHandler` methods except `on_get_extended_agent_card` are traced. The server `on_get_extended_agent_card` method passes straight through without a span because `GetExtendedAgentCard` is client-only in the A2A trace catalog. |
| Client propagation | The wrapper injects W3C `traceparent`/`tracestate` into a copy of `ClientCallContext.service_parameters` (creating a context when the caller passes `None`). The original context is not mutated. |
| Server parent | If a valid span is current, the wrapper uses it as parent. Otherwise it extracts W3C context from `ServerCallContext.state["headers"]` (HTTP headers, matched case-insensitively) or `state["grpc_context"].invocation_metadata()` (gRPC metadata, string keys, string or UTF-8 bytes values). With neither source it starts a new trace. Trace headers are not written to span attributes. |
| Streams | For `SendStreamingMessage` and `SubscribeToTask`, the wrapper creates one `${operation}-event` child per event and one `${operation}-end` child when the stream ends, errors, or is closed early. Each event span is recorded before the event is yielded. An early consumer close closes the delegate iterator once, records the end child and client metrics, and leaves the main and end spans successful. |
| Errors and cancellation | `asyncio.CancelledError` is not a failure. Other exceptions set `error.type` to the exception class name and mark the main span as error. A failed stream also sets `error.type` and error status on the `-end` child. Client duration metrics include the failure `error.type` dimension. |
| Client metrics | Client wrappers record `gen_ai.client.operation.duration` for every traced operation and `gen_ai.agent.a2a.streaming.duration` for streaming operations, with the wrapper main span as exemplar context. Server wrappers record no duration metrics. |
| Callbacks | `attribute_provider` runs before the wrapper main span starts (the current span is the ambient context, not the new main span). `response_observer` receives the wrapper main span after a successful unary call, each `-event` child, and the `-end` child plus the last event at stream end; failed unary calls do not call it. Exceptions are logged and ignored. Do not end or close the span passed to the observer. |
| Disabled SDK | When the OpenAN SDK is disabled, wrappers pass calls and streams through without spans, metrics, propagation changes, or callbacks. `A2A_OTEL_PLUGIN_ENABLED` controls the official plugin path only and does not disable wrappers. |

`OpenanA2ATransport.close()` delegates to the wrapped transport. Wrappers implement the `a2a-sdk` 1.4.1 `ClientTransport` and `RequestHandler` interfaces; methods added to those interfaces in a future `a2a-sdk` version require a wrapper update before they can be observed.

## Java comparison

| Java SDK component | Python A2A adapter equivalent |
|---|---|
| `ObservedClientTransport` | On the plugin path, the official OTel plugin creates the client span, injects and extracts W3C context, and owns its lifecycle; enrichment adds OpenAN attributes, stream children, and client duration metrics. For custom transports, `OpenanA2ATransport` owns the main span and emits the same OpenAN telemetry. |
| `ObservedRequestHandler` / `ServerPublisher` | On the plugin path, the official OTel plugin creates the server span and enrichment adds OpenAN attributes and stream children. When an HTTP or gRPC transport `SERVER` span already exists, the official plugin reuses it with `is_owned=False` instead of creating a duplicate. For custom request handlers, `OpenanA2ARequestHandler` owns the server span and uses an active span or extracted context as parent. |
| Java A2A enrichers | The plugin path reuses the official plugin's base span and adds OpenAN protocol attributes, `-event`/`-end` children, and client metrics. The wrapper path creates its own main span for custom implementations that the official plugin cannot see. |
| `ObservedHttpHandler` | No separate Python wrapper for the JDK `HttpServer`. The official plugin covers `DefaultRequestHandlerV2`, and `OpenanA2ARequestHandler` covers custom request handlers, including HTTP and gRPC transport server spans used as parents. |

There is no Python equivalent of the Java Log4j2 log bridge in this adapter; it adds traces and metrics only.

## Limitations and verification

- The official plugin is experimental. Upgrade `a2a-sdk` only within the pinned range and re-verify integration behavior; future releases may change the plugin API or its attributes.
- Enrichment identifies the official main span through the public `a2a.method.name` attribute and the recording span's kind. If the official plugin renames or stops writing that attribute, enrichment silently no-ops; the protocol call still succeeds through the official plugin.
- Only calls that pass through the official plugin's hook path are automatically enriched. Custom transports or handlers that bypass the officially registered plugin are observed only when wrapped with `observe_a2a_transport` or `observe_a2a_request_handler`; the adapter does not patch arbitrary A2A code.
- The adapter requires core `openan-observability-sdk>=1.0.0,<2` and uses its A2A span helpers and signal definitions.
- Do not register a second official `OpenTelemetryPlugin` or enable legacy A2A tracing alongside the composed manager. The official plugin disables legacy tracing when it is constructed.
- The mapping intentionally omits message text, artifact content, push-notification URLs and tokens, and authentication headers. Application callbacks receive raw protocol request and response payloads and are responsible for handling them appropriately.

The adapter tests under `a2a/tests` use the installed `a2a-sdk` 1.4.1 plugins and proto types with in-memory OpenTelemetry exporters. Run them with:

```powershell
$env:PYTHONPATH = 'a2a/src'
.\.venv\Scripts\python.exe -m unittest discover -s a2a/tests
```

```bash
PYTHONPATH=a2a/src .venv/bin/python -m unittest discover -s a2a/tests
```
