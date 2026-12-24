# OpenAN Observability SDK for A2A (Python)

Optional package that combines the official
[`a2a-sdk`](https://pypi.org/project/a2a-sdk/) OpenTelemetry plugin with OpenAN
A2A-T enrichment. It does **not** reimplement the official plugin: main spans,
W3C trace-context propagation and the stream lifecycle stay in
`a2a.plugins.otel.OpenTelemetryPlugin`.

Requires `a2a-sdk[telemetry]>=1.4.1,<1.5` and
`openan-observability-sdk>=1.0.0,<2`.

## Install

This optional package has not been published to PyPI yet. Install it from this
repository after installing the core SDK (`openan-observability-sdk` 1.0.0):

```bash
pip install -e a2a
```

## Usage

Register the composed plugin **before** creating A2A clients or
`DefaultRequestHandlerV2` instances. Both capture the global plugin manager
when they are constructed.

```python
from a2a import plugins
from openan_observability_sdk import ObservabilitySdk
from openan_observability_sdk_a2a import create_a2a_plugin

sdk = ObservabilitySdk.start()

# Must run before creating clients / request handlers.
plugins.set_global(create_a2a_plugin(sdk))

# Afterwards, create your A2A client or DefaultRequestHandlerV2 as usual.
```

`create_a2a_plugin` returns a `SequentialPluginManager` containing, in this
fixed order:

1. the official `OpenTelemetryPlugin(tracer_provider=observe.get_tracer_provider())`;
2. `OpenanEnrichmentPlugin(observe, options)`.

The official plugin owns the main `CLIENT`/`SERVER` span for each A2A call and
injects/extracts W3C trace context. The main span keeps the official
instrumentation scope `a2a-python-sdk.otel`. The enrichment plugin only borrows
that span while it is current: it never creates a replacement main span and
never ends the official span.

### What enrichment adds

- Validated OpenAN A2A attributes on the official span: `operation.name`
  (`gen_ai.agent.a2a.operation.name`), task/context/message IDs, role, parts
  count, extensions and push-notification config IDs, taken from the protocol
  request payload.
- For `SendStreamingMessage` and `SubscribeToTask` only: a
  `${operation}-event` child span per stream event and a `${operation}-end`
  child span when the stream ends, errors or is cancelled. Their kind matches
  the side (`CLIENT`/`SERVER`), their parent is the borrowed official span and
  their scope is `a2at.observability`.
- Stream event attributes include `streaming-event` (the proto message name,
  e.g. `TaskStatusUpdateEvent`, `TaskArtifactUpdateEvent`, `Message`, `Task`),
  task state (`task.status.state`, lower case without the `TASK_STATE_`
  prefix) and artifact name/append/last-chunk flags when present.
- Client-only duration metrics: `gen_ai.client.operation.duration` for every
  operation, plus `gen_ai.agent.a2a.streaming.duration` for streaming calls.
  Dimensions are `operation.name` and, on failure, `error.type` (the exception
  class name). Samples are recorded with the borrowed official span as context.
  Servers record no duration metrics.

The adapter does not read message text, artifact contents, push-notification
URLs/tokens or authentication headers. Event and error spans use the
`a2at.observability` scope from the OpenAN SDK; this scope difference from the
official main span is expected.

`asyncio.CancelledError` is not treated as a failure. Other errors set
`error.type` and an error status on the enrichment span; the official plugin
also handles the same error on its own span, so the final official span may
carry the official error-type value while metrics use the exception class name.

### Optional callbacks

```python
from openan_observability_sdk_a2a import A2AEnrichmentOptions, create_a2a_plugin

def attributes(operation, request, side):
    # operation is e.g. "SendMessage"; side is "client" or "server".
    # request is the A2A protocol request payload.
    if operation == "SendMessage":
        return {"extension.name": "task-t", "task.type": "diagnosis"}
    return None

options = A2AEnrichmentOptions(attribute_provider=attributes)
plugins.set_global(create_a2a_plugin(sdk, options=options))
```

- `attribute_provider(operation, request, side)` receives the canonical
  operation name, the protocol request payload (`ClientRequest.payload` or
  `ServerRequest.payload`) and `"client"` or `"server"`. Its mapping is merged
  over the protocol attributes; `operation.name` always stays canonical.
  Returning an invalid mapping, an invalid attribute value or raising logs a
  warning and falls back to the protocol attributes only.
- `response_observer(operation, request, response, span)` runs synchronously
  with protocol payloads. For unary client success it receives the borrowed
  official span. For stream events it receives the `-event` child span. For a
  stream end it receives the `-end` child span and the last stream event. It
  is not called for unary failures. Exceptions are logged and ignored. Do not
  end the borrowed official span; closing the handle is a no-op.

### Disabling

- `A2A_OTEL_PLUGIN_ENABLED=false` set before the plugin is constructed turns
  the official plugin into a no-op. No main span is created and enrichment
  safely does nothing; it never creates a replacement span.
- A disabled OpenAN SDK (`Observability.enabled` is false) makes enrichment a
  no-op. Main spans remain under the official plugin's control.
- Unknown or future A2A SDK method names are not enriched. The official
  plugin still handles the call.

## Advanced: manual composition

`OpenanEnrichmentPlugin` can be constructed directly, but the official plugin
must be registered **before** it:

```python
from a2a.plugins.manager import sequential
from a2a.plugins.otel import OpenTelemetryPlugin
from openan_observability_sdk_a2a import OpenanEnrichmentPlugin

manager = sequential(
    OpenTelemetryPlugin(tracer_provider=observe.get_tracer_provider()),
    OpenanEnrichmentPlugin(observe),
)
```

If the order is reversed, or the official plugin is absent, enrichment cannot
see the official span and safely does nothing.

## Tests

With the repository's virtual environment active:

```powershell
$env:PYTHONPATH='a2a/src'
.\.venv\Scripts\python.exe -m unittest discover -s a2a/tests
```

On POSIX shells:

```bash
PYTHONPATH=a2a/src .venv/bin/python -m unittest discover -s a2a/tests
```

The 52 tests at this branch run in-process with the real installed `a2a-sdk`
plugins and proto types, in-memory OpenTelemetry exporters, and a fake client
transport. They do not start a network server or call an external A2A peer.
See the [integration coverage](../doc/en/integration-coverage.md) page for the
full test boundary.
