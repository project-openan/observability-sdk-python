# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
#
# SPDX-License-Identifier: Apache-2.0
#
#    Licensed under the Apache License, Version 2.0 (the License); you may
#    not use this file except in compliance with the License. You may obtain
#    a copy of the License at
#
#         http://www.apache.org/licenses/LICENSE-2.0
#
#    Unless required by applicable law or agreed to in writing, software
#    distributed under the License is distributed on an AS IS BASIS, WITHOUT
#    WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
#    License for the specific language governing permissions and limitations
#    under the License.

"""Wraps custom A2A client transports and server request handlers.

The official ``a2a.plugins.otel.OpenTelemetryPlugin`` owns telemetry for the
built-in A2A client and request handler. Custom implementations do not execute
its hooks. These wrappers provide the same OpenAN span, propagation, stream
child span and client duration metric behavior for those implementations.

Use either ``create_a2a_plugin`` or these wrappers for one call, not both.
The wrappers own the main CLIENT/SERVER span, so the main span uses the OpenAN
scope (``a2at.observability``) rather than the official plugin scope.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import time
from collections.abc import AsyncGenerator, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from a2a.client.client import ClientCallContext
from a2a.client.transports.base import ClientTransport
from a2a.server.context import ServerCallContext
from a2a.server.request_handlers.request_handler import RequestHandler
from a2a.types.a2a_pb2 import (
    AgentCard,
    CancelTaskRequest,
    DeleteTaskPushNotificationConfigRequest,
    GetExtendedAgentCardRequest,
    GetTaskPushNotificationConfigRequest,
    GetTaskRequest,
    ListTaskPushNotificationConfigsRequest,
    ListTaskPushNotificationConfigsResponse,
    ListTasksRequest,
    ListTasksResponse,
    Message,
    SendMessageRequest,
    SendMessageResponse,
    StreamResponse,
    SubscribeToTaskRequest,
    Task,
    TaskPushNotificationConfig,
)
from openan_observability_sdk import (
    Observability,
    ObservabilitySdk,
    ObservationSpan,
    SignalKind,
    TraceContextPropagation,
)
from opentelemetry import trace

from openan_observability_sdk_a2a.mapping import STREAMING_OPERATIONS, event_attributes, request_attributes
from openan_observability_sdk_a2a.options import A2AEnrichmentOptions

logger = logging.getLogger(__name__)


@dataclass
class _CallState:
    """Per-call state for an owned A2A span."""

    handle: ObservationSpan
    operation: str
    payload: Any
    side: str
    kind: SignalKind
    started: float
    streaming: bool
    last_event: Any = None


def _resolve_observe(sdk_or_observe: ObservabilitySdk | Observability) -> Observability:
    if isinstance(sdk_or_observe, ObservabilitySdk):
        return sdk_or_observe.observe()
    if isinstance(sdk_or_observe, Observability):
        return sdk_or_observe
    raise TypeError("sdk_or_observe must be an ObservabilitySdk or Observability instance")


def _signal_kind(side: str) -> SignalKind:
    return SignalKind.CLIENT if side == "client" else SignalKind.SERVER


def _error_type(error: BaseException | None) -> str | None:
    if error is None:
        return None
    name = type(error).__name__
    return name if name.strip() else type(error).__qualname__


def _set_error(span: ObservationSpan, error_type: str | None) -> None:
    if error_type is None:
        return
    try:
        span.attributes({"error.type": error_type})
        span.error()
    except BaseException:  # noqa: BLE001 - instrumentation must not mask the protocol error
        pass


def _notify(
    options: A2AEnrichmentOptions,
    operation: str,
    request: Any,
    response: Any,
    span: ObservationSpan,
) -> None:
    observer = options.response_observer
    if observer is None:
        return
    try:
        observer(operation, request, response, span)
    except BaseException as error:  # noqa: BLE001 - optional callbacks must not break the call
        logger.warning(
            "A2A response_observer failed operation=%s error=%s; ignoring",
            operation,
            type(error).__name__,
        )


def _merge_attributes(
    options: A2AEnrichmentOptions,
    operation: str,
    payload: Any,
    side: str,
    base: dict[str, Any],
) -> dict[str, Any]:
    provider = options.attribute_provider
    if provider is None:
        return dict(base)
    try:
        extra = provider(operation, payload, side)
    except BaseException as error:  # noqa: BLE001 - optional callbacks must not break the call
        logger.warning(
            "A2A attribute_provider failed operation=%s side=%s error=%s; using protocol attributes",
            operation,
            side,
            type(error).__name__,
        )
        return dict(base)
    if extra is None:
        return dict(base)
    if not isinstance(extra, Mapping):
        logger.warning(
            "A2A attribute_provider returned %s operation=%s side=%s; using protocol attributes",
            type(extra).__name__,
            operation,
            side,
        )
        return dict(base)
    merged = dict(base)
    try:
        merged.update(extra)
    except BaseException as error:  # noqa: BLE001 - optional callbacks must not break the call
        logger.warning(
            "A2A attribute_provider result could not be read operation=%s side=%s error=%s; "
            "using protocol attributes",
            operation,
            side,
            type(error).__name__,
        )
        return dict(base)
    # The operation is protocol-defined and must not be overridden by the provider.
    merged["operation.name"] = operation
    return merged


def _http_carrier(headers: Any) -> dict[str, str]:
    carrier: dict[str, str] = {}
    if isinstance(headers, Mapping):
        items = headers.items()
    else:
        items = headers or ()
    for key, raw in items:
        if not isinstance(key, str):
            continue
        value: str | None = None
        if isinstance(raw, bytes):
            try:
                value = raw.decode("utf-8")
            except UnicodeDecodeError:
                continue
        elif isinstance(raw, str):
            value = raw
        elif isinstance(raw, (list, tuple)):
            for item in raw:
                if isinstance(item, bytes):
                    try:
                        value = item.decode("utf-8")
                    except UnicodeDecodeError:
                        continue
                    break
                if isinstance(item, str):
                    value = item
                    break
        if value is not None:
            carrier[key.lower()] = value
    return carrier


def _grpc_carrier(metadata: Any) -> dict[str, str]:
    carrier: dict[str, str] = {}
    for key, raw in metadata or ():
        if not isinstance(key, str):
            continue
        if isinstance(raw, bytes):
            try:
                value = raw.decode("utf-8")
            except UnicodeDecodeError:
                continue
        elif isinstance(raw, str):
            value = raw
        else:
            continue
        carrier[key.lower()] = value
    return carrier


def _server_parent(context: Any) -> Any | None:
    """Return an extracted remote parent when no local span is current.

    ``None`` means the current context should be used as-is. A returned context
    is attached only while the server main span is started.
    """

    try:
        current = trace.get_current_span()
        if current is not None and current.get_span_context().is_valid:
            return None
    except BaseException:  # noqa: BLE001 - never fail a call because of span inspection
        pass
    try:
        state = getattr(context, "state", None)
        if not isinstance(state, Mapping):
            return None
        headers = state.get("headers")
        if headers:
            carrier = _http_carrier(headers)
            if carrier:
                return TraceContextPropagation.extract(carrier)
        grpc_context = state.get("grpc_context")
        if grpc_context is not None:
            metadata = grpc_context.invocation_metadata()
            carrier = _grpc_carrier(metadata)
            if carrier:
                return TraceContextPropagation.extract(carrier)
    except BaseException as error:  # noqa: BLE001 - never fail a call because of carrier extraction
        logger.warning(
            "A2A server trace context could not be extracted error=%s; starting without a remote parent",
            type(error).__name__,
        )
    return None


def _start_span(
    observe: Observability,
    operation: str,
    kind: SignalKind,
    attributes: Mapping[str, Any],
    parent: Any | None,
) -> ObservationSpan:
    if parent is None:
        return observe.trace(operation, kind, attributes)
    from opentelemetry.context import attach, detach

    token = attach(parent)
    try:
        return observe.trace(operation, kind, attributes)
    finally:
        detach(token)


def _begin_call(
    observe: Observability,
    options: A2AEnrichmentOptions,
    operation: str,
    payload: Any,
    side: str,
    *,
    server_context: Any = None,
) -> _CallState | None:
    if not observe.enabled:
        return None
    base: dict[str, Any] = {"operation.name": operation}
    try:
        base.update(request_attributes(operation, payload))
    except BaseException as error:  # noqa: BLE001 - enrichment must not break the protocol call
        logger.warning(
            "A2A protocol attributes could not be read operation=%s side=%s error=%s",
            operation,
            side,
            type(error).__name__,
        )
    merged = _merge_attributes(options, operation, payload, side, base)
    kind = _signal_kind(side)
    parent = _server_parent(server_context) if side == "server" else None
    span = _start_span(observe, operation, kind, merged, parent)
    if not span.valid and merged != base:
        logger.warning(
            "A2A enriched attributes were rejected operation=%s side=%s; using protocol attributes",
            operation,
            side,
        )
        merged = dict(base)
        span = _start_span(observe, operation, kind, merged, parent)
    if not span.valid:
        return None
    return _CallState(
        handle=span,
        operation=operation,
        payload=payload,
        side=side,
        kind=kind,
        started=time.perf_counter(),
        streaming=operation in STREAMING_OPERATIONS,
    )


def _with_trace_context(context: ClientCallContext | None, span: ObservationSpan) -> ClientCallContext | None:
    try:
        carrier: dict[str, Any] = {}
        if context is not None:
            parameters = getattr(context, "service_parameters", None)
            if isinstance(parameters, Mapping):
                carrier.update(parameters)
        with span.make_current():
            TraceContextPropagation.inject(carrier)
        if context is None:
            return ClientCallContext(service_parameters=carrier)
        copier = getattr(context, "model_copy", None)
        if callable(copier):
            return copier(update={"service_parameters": carrier})
        copied = copy.copy(context)
        setattr(copied, "service_parameters", carrier)
        return copied
    except BaseException as error:  # noqa: BLE001 - instrumentation must not break the protocol call
        logger.warning(
            "A2A client trace context could not be injected error=%s; using the original context",
            type(error).__name__,
        )
        return context


def _record_event(
    observe: Observability,
    options: A2AEnrichmentOptions,
    state: _CallState,
    payload: Any,
) -> None:
    try:
        attributes = event_attributes(state.operation, payload)
    except BaseException as error:  # noqa: BLE001 - enrichment must not break the protocol call
        logger.warning(
            "A2A event attributes could not be read operation=%s error=%s",
            state.operation,
            type(error).__name__,
        )
        attributes = {"operation.name": state.operation}
    span = observe.trace(f"{state.operation}-event", state.kind, attributes, parent=state.handle)
    try:
        _notify(options, f"{state.operation}-event", state.payload, payload, span)
        span.ok()
    finally:
        span.close()


def _record_client_metrics(observe: Observability, state: _CallState, error_type: str | None) -> None:
    dimensions: dict[str, Any] = {"operation.name": state.operation}
    if error_type is not None:
        dimensions["error.type"] = error_type
    duration = max(0.0, time.perf_counter() - state.started)
    observe.metric("gen_ai.client.operation.duration", duration, dimensions, span=state.handle)
    if state.streaming:
        observe.metric("gen_ai.agent.a2a.streaming.duration", duration, dimensions, span=state.handle)


def _finish_stream(
    observe: Observability,
    options: A2AEnrichmentOptions,
    state: _CallState,
    error_type: str | None,
) -> None:
    attributes: dict[str, Any] = {"operation.name": state.operation}
    if error_type is not None:
        attributes["error.type"] = error_type
    end = observe.trace(f"{state.operation}-end", state.kind, attributes, parent=state.handle)
    try:
        try:
            _notify(options, f"{state.operation}-end", state.payload, state.last_event, end)
            if error_type is not None:
                end.error()
                _set_error(state.handle, error_type)
            else:
                end.ok()
                state.handle.ok()
        finally:
            end.close()
        if state.side == "client":
            _record_client_metrics(observe, state, error_type)
    finally:
        state.handle.close()


async def _close_iterator(iterator: Any) -> None:
    if iterator is None:
        return
    aclose = getattr(iterator, "aclose", None)
    if not callable(aclose):
        return
    try:
        await aclose()
    except asyncio.CancelledError:
        raise
    except BaseException as error:  # noqa: BLE001 - closing a failed stream must not mask its error
        logger.warning("A2A delegate stream could not be closed error=%s", type(error).__name__)


async def _pump_stream(
    observe: Observability,
    options: A2AEnrichmentOptions,
    state: _CallState,
    start: Callable[[], Any],
) -> AsyncGenerator[Any, None]:
    iterator: Any = None
    error_type: str | None = None
    try:
        try:
            with state.handle.make_current():
                iterator = start()
        except asyncio.CancelledError:
            raise
        except BaseException as error:
            error_type = _error_type(error)
            _set_error(state.handle, error_type)
            raise
        while True:
            try:
                with state.handle.make_current():
                    item = await anext(iterator)
            except StopAsyncIteration:
                break
            except asyncio.CancelledError:
                raise
            except BaseException as error:
                error_type = _error_type(error)
                _set_error(state.handle, error_type)
                raise
            state.last_event = item
            _record_event(observe, options, state, item)
            yield item
    except GeneratorExit:
        raise
    except asyncio.CancelledError:
        raise
    except BaseException as error:
        if error_type is None:
            error_type = _error_type(error)
            _set_error(state.handle, error_type)
        raise
    finally:
        try:
            await _close_iterator(iterator)
        finally:
            _finish_stream(observe, options, state, error_type)


async def _passthrough_stream(iterator: Any) -> AsyncGenerator[Any, None]:
    try:
        async for item in iterator:
            yield item
    finally:
        await _close_iterator(iterator)


class OpenanA2ATransport(ClientTransport):
    """Wraps a custom A2A ``ClientTransport`` with OpenAN observability."""

    def __init__(
        self,
        transport: ClientTransport,
        observe: Observability,
        options: A2AEnrichmentOptions | None = None,
    ) -> None:
        if not isinstance(transport, ClientTransport):
            raise TypeError("transport must be an a2a ClientTransport instance")
        if not isinstance(observe, Observability):
            raise TypeError("observe must be an Observability instance")
        if options is not None and not isinstance(options, A2AEnrichmentOptions):
            raise TypeError("options must be an A2AEnrichmentOptions instance or None")
        self._transport = transport
        self._observe = observe
        self._options = options or A2AEnrichmentOptions()

    async def _unary(
        self,
        operation: str,
        payload: Any,
        context: ClientCallContext | None,
        call: Callable[[ClientCallContext | None], Any],
    ) -> Any:
        state = _begin_call(self._observe, self._options, operation, payload, "client")
        if state is None:
            return await call(context)
        error_type: str | None = None
        try:
            try:
                call_context = _with_trace_context(context, state.handle)
                with state.handle.make_current():
                    result = await call(call_context)
            except asyncio.CancelledError:
                state.handle.ok()
                _record_client_metrics(self._observe, state, None)
                raise
            except BaseException as error:
                error_type = _error_type(error)
                _set_error(state.handle, error_type)
                _record_client_metrics(self._observe, state, error_type)
                raise
            _notify(self._options, operation, payload, result, state.handle)
            state.handle.ok()
            _record_client_metrics(self._observe, state, None)
            return result
        finally:
            state.handle.close()

    def _stream(
        self,
        operation: str,
        payload: Any,
        context: ClientCallContext | None,
        start: Callable[[ClientCallContext | None], Any],
    ) -> AsyncGenerator[Any, None]:
        state = _begin_call(self._observe, self._options, operation, payload, "client")
        if state is None:
            return _passthrough_stream(start(context))

        def observed_start() -> Any:
            call_context = _with_trace_context(context, state.handle)
            return start(call_context)

        return _pump_stream(self._observe, self._options, state, observed_start)

    async def send_message(
        self,
        request: SendMessageRequest,
        *,
        context: ClientCallContext | None = None,
    ) -> SendMessageResponse:
        return await self._unary(
            "SendMessage",
            request,
            context,
            lambda ctx: self._transport.send_message(request, context=ctx),
        )

    async def send_message_streaming(
        self,
        request: SendMessageRequest,
        *,
        context: ClientCallContext | None = None,
    ) -> AsyncGenerator[StreamResponse, None]:
        stream = self._stream(
            "SendStreamingMessage",
            request,
            context,
            lambda ctx: self._transport.send_message_streaming(request, context=ctx),
        )
        try:
            async for item in stream:
                yield item
        finally:
            await stream.aclose()

    async def get_task(
        self,
        request: GetTaskRequest,
        *,
        context: ClientCallContext | None = None,
    ) -> Task:
        return await self._unary(
            "GetTask",
            request,
            context,
            lambda ctx: self._transport.get_task(request, context=ctx),
        )

    async def list_tasks(
        self,
        request: ListTasksRequest,
        *,
        context: ClientCallContext | None = None,
    ) -> ListTasksResponse:
        return await self._unary(
            "ListTasks",
            request,
            context,
            lambda ctx: self._transport.list_tasks(request, context=ctx),
        )

    async def cancel_task(
        self,
        request: CancelTaskRequest,
        *,
        context: ClientCallContext | None = None,
    ) -> Task:
        return await self._unary(
            "CancelTask",
            request,
            context,
            lambda ctx: self._transport.cancel_task(request, context=ctx),
        )

    async def create_task_push_notification_config(
        self,
        request: TaskPushNotificationConfig,
        *,
        context: ClientCallContext | None = None,
    ) -> TaskPushNotificationConfig:
        return await self._unary(
            "CreateTaskPushNotificationConfig",
            request,
            context,
            lambda ctx: self._transport.create_task_push_notification_config(request, context=ctx),
        )

    async def get_task_push_notification_config(
        self,
        request: GetTaskPushNotificationConfigRequest,
        *,
        context: ClientCallContext | None = None,
    ) -> TaskPushNotificationConfig:
        return await self._unary(
            "GetTaskPushNotificationConfig",
            request,
            context,
            lambda ctx: self._transport.get_task_push_notification_config(request, context=ctx),
        )

    async def list_task_push_notification_configs(
        self,
        request: ListTaskPushNotificationConfigsRequest,
        *,
        context: ClientCallContext | None = None,
    ) -> ListTaskPushNotificationConfigsResponse:
        return await self._unary(
            "ListTaskPushNotificationConfigs",
            request,
            context,
            lambda ctx: self._transport.list_task_push_notification_configs(request, context=ctx),
        )

    async def delete_task_push_notification_config(
        self,
        request: DeleteTaskPushNotificationConfigRequest,
        *,
        context: ClientCallContext | None = None,
    ) -> None:
        return await self._unary(
            "DeleteTaskPushNotificationConfig",
            request,
            context,
            lambda ctx: self._transport.delete_task_push_notification_config(request, context=ctx),
        )

    async def subscribe(
        self,
        request: SubscribeToTaskRequest,
        *,
        context: ClientCallContext | None = None,
    ) -> AsyncGenerator[StreamResponse, None]:
        stream = self._stream(
            "SubscribeToTask",
            request,
            context,
            lambda ctx: self._transport.subscribe(request, context=ctx),
        )
        try:
            async for item in stream:
                yield item
        finally:
            await stream.aclose()

    async def get_extended_agent_card(
        self,
        request: GetExtendedAgentCardRequest,
        *,
        context: ClientCallContext | None = None,
    ) -> AgentCard:
        return await self._unary(
            "GetExtendedAgentCard",
            request,
            context,
            lambda ctx: self._transport.get_extended_agent_card(request, context=ctx),
        )

    async def close(self) -> None:
        """Close the wrapped transport."""

        await self._transport.close()


class OpenanA2ARequestHandler(RequestHandler):
    """Wraps a custom A2A ``RequestHandler`` with OpenAN server observability."""

    def __init__(
        self,
        handler: RequestHandler,
        observe: Observability,
        options: A2AEnrichmentOptions | None = None,
    ) -> None:
        if not isinstance(handler, RequestHandler):
            raise TypeError("handler must be an a2a RequestHandler instance")
        if not isinstance(observe, Observability):
            raise TypeError("observe must be an Observability instance")
        if options is not None and not isinstance(options, A2AEnrichmentOptions):
            raise TypeError("options must be an A2AEnrichmentOptions instance or None")
        self._handler = handler
        self._observe = observe
        self._options = options or A2AEnrichmentOptions()

    async def _unary(
        self,
        operation: str,
        payload: Any,
        context: ServerCallContext,
        call: Callable[[], Any],
    ) -> Any:
        state = _begin_call(
            self._observe,
            self._options,
            operation,
            payload,
            "server",
            server_context=context,
        )
        if state is None:
            return await call()
        error_type: str | None = None
        try:
            try:
                with state.handle.make_current():
                    result = await call()
            except asyncio.CancelledError:
                state.handle.ok()
                raise
            except BaseException as error:
                error_type = _error_type(error)
                _set_error(state.handle, error_type)
                raise
            _notify(self._options, operation, payload, result, state.handle)
            state.handle.ok()
            return result
        finally:
            state.handle.close()

    def _stream(
        self,
        operation: str,
        payload: Any,
        context: ServerCallContext,
        start: Callable[[], Any],
    ) -> AsyncGenerator[Any, None]:
        state = _begin_call(
            self._observe,
            self._options,
            operation,
            payload,
            "server",
            server_context=context,
        )
        if state is None:
            return _passthrough_stream(start())
        return _pump_stream(self._observe, self._options, state, start)

    async def on_get_task(self, params: GetTaskRequest, context: ServerCallContext) -> Task | None:
        return await self._unary("GetTask", params, context, lambda: self._handler.on_get_task(params, context))

    async def on_list_tasks(self, params: ListTasksRequest, context: ServerCallContext) -> ListTasksResponse:
        return await self._unary(
            "ListTasks", params, context, lambda: self._handler.on_list_tasks(params, context)
        )

    async def on_cancel_task(self, params: CancelTaskRequest, context: ServerCallContext) -> Task | None:
        return await self._unary(
            "CancelTask", params, context, lambda: self._handler.on_cancel_task(params, context)
        )

    async def on_message_send(
        self,
        params: SendMessageRequest,
        context: ServerCallContext,
    ) -> Task | Message:
        return await self._unary(
            "SendMessage", params, context, lambda: self._handler.on_message_send(params, context)
        )

    async def on_message_send_stream(
        self,
        params: SendMessageRequest,
        context: ServerCallContext,
    ) -> AsyncGenerator[Any, None]:
        stream = self._stream(
            "SendStreamingMessage",
            params,
            context,
            lambda: self._handler.on_message_send_stream(params, context),
        )
        try:
            async for item in stream:
                yield item
        finally:
            await stream.aclose()

    async def on_create_task_push_notification_config(
        self,
        params: TaskPushNotificationConfig,
        context: ServerCallContext,
    ) -> TaskPushNotificationConfig:
        return await self._unary(
            "CreateTaskPushNotificationConfig",
            params,
            context,
            lambda: self._handler.on_create_task_push_notification_config(params, context),
        )

    async def on_get_task_push_notification_config(
        self,
        params: GetTaskPushNotificationConfigRequest,
        context: ServerCallContext,
    ) -> TaskPushNotificationConfig:
        return await self._unary(
            "GetTaskPushNotificationConfig",
            params,
            context,
            lambda: self._handler.on_get_task_push_notification_config(params, context),
        )

    async def on_list_task_push_notification_configs(
        self,
        params: ListTaskPushNotificationConfigsRequest,
        context: ServerCallContext,
    ) -> ListTaskPushNotificationConfigsResponse:
        return await self._unary(
            "ListTaskPushNotificationConfigs",
            params,
            context,
            lambda: self._handler.on_list_task_push_notification_configs(params, context),
        )

    async def on_delete_task_push_notification_config(
        self,
        params: DeleteTaskPushNotificationConfigRequest,
        context: ServerCallContext,
    ) -> None:
        return await self._unary(
            "DeleteTaskPushNotificationConfig",
            params,
            context,
            lambda: self._handler.on_delete_task_push_notification_config(params, context),
        )

    async def on_subscribe_to_task(
        self,
        params: SubscribeToTaskRequest,
        context: ServerCallContext,
    ) -> AsyncGenerator[Any, None]:
        stream = self._stream(
            "SubscribeToTask",
            params,
            context,
            lambda: self._handler.on_subscribe_to_task(params, context),
        )
        try:
            async for item in stream:
                yield item
        finally:
            await stream.aclose()

    async def on_get_extended_agent_card(
        self,
        params: GetExtendedAgentCardRequest,
        context: ServerCallContext,
    ) -> AgentCard:
        # The A2A trace catalog defines GetExtendedAgentCard as a client-only
        # operation, so the server handler delegates without creating a span.
        return await self._handler.on_get_extended_agent_card(params, context)


def observe_a2a_transport(
    transport: ClientTransport,
    sdk_or_observe: ObservabilitySdk | Observability,
    *,
    options: A2AEnrichmentOptions | None = None,
) -> OpenanA2ATransport:
    """Wrap a custom A2A client transport with OpenAN observability."""

    return OpenanA2ATransport(transport, _resolve_observe(sdk_or_observe), options)


def observe_a2a_request_handler(
    handler: RequestHandler,
    sdk_or_observe: ObservabilitySdk | Observability,
    *,
    options: A2AEnrichmentOptions | None = None,
) -> OpenanA2ARequestHandler:
    """Wrap a custom A2A request handler with OpenAN observability."""

    return OpenanA2ARequestHandler(handler, _resolve_observe(sdk_or_observe), options)


__all__ = [
    "OpenanA2ARequestHandler",
    "OpenanA2ATransport",
    "observe_a2a_request_handler",
    "observe_a2a_transport",
]
