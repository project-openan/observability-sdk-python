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

"""Tests for the OpenAN wrappers around custom A2A transports and handlers."""

from __future__ import annotations

import asyncio
from typing import Any

from a2a.client.client import ClientCallContext
from a2a.client.transports.base import ClientTransport
from a2a.server.request_handlers.request_handler import RequestHandler
from a2a.types.a2a_pb2 import (
    AgentCard,
    GetTaskRequest,
    ListTaskPushNotificationConfigsResponse,
    ListTasksResponse,
    SendMessageResponse,
    SubscribeToTaskRequest,
    Task,
    TaskPushNotificationConfig,
)
from openan_observability_sdk import ObservabilitySdk, SdkConfig
from opentelemetry import trace
from opentelemetry.trace import SpanKind, StatusCode
from support import (
    SCOPE_NAME,
    AdapterTestCase,
    FakeTransport,
    Telemetry,
    stream_artifact_event,
    stream_message_event,
    stream_status_event,
)
from wrapper_support import (
    WRAPPER_LOGGER,
    FakeHandler,
    TrackingTransport,
    send_request,
    unary_client_cases,
)

from openan_observability_sdk_a2a import (
    A2AEnrichmentOptions,
    OpenanA2ARequestHandler,
    OpenanA2ATransport,
    observe_a2a_request_handler,
    observe_a2a_transport,
)


class WrapperFactoryTest(AdapterTestCase):
    def test_factories_accept_sdk_and_observability_and_wrappers_are_protocol_objects(self) -> None:
        observe = self.telemetry.observe
        transport = TrackingTransport()
        wrapped_transport = observe_a2a_transport(transport, observe)
        self.assertIsInstance(wrapped_transport, OpenanA2ATransport)
        self.assertIsInstance(wrapped_transport, ClientTransport)
        handler = FakeHandler()
        wrapped_handler = observe_a2a_request_handler(handler, observe)
        self.assertIsInstance(wrapped_handler, OpenanA2ARequestHandler)
        self.assertIsInstance(wrapped_handler, RequestHandler)

        sdk = ObservabilitySdk.start(SdkConfig(enabled=False))
        self.addCleanup(sdk.close)
        self.assertIsInstance(observe_a2a_transport(FakeTransport(), sdk), OpenanA2ATransport)
        self.assertIsInstance(observe_a2a_request_handler(FakeHandler(), sdk), OpenanA2ARequestHandler)

    def test_constructors_and_factories_reject_invalid_values(self) -> None:
        observe = self.telemetry.observe
        transport = FakeTransport()
        handler = FakeHandler()
        with self.assertRaises(TypeError):
            OpenanA2ATransport(object(), observe)  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            OpenanA2ATransport(transport, object())  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            OpenanA2ATransport(transport, observe, options=object())  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            observe_a2a_transport(transport, object())  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            observe_a2a_transport(transport, observe, options=object())  # type: ignore[arg-type]

        with self.assertRaises(TypeError):
            OpenanA2ARequestHandler(object(), observe)  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            OpenanA2ARequestHandler(handler, object())  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            OpenanA2ARequestHandler(handler, observe, options=object())  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            observe_a2a_request_handler(handler, object())  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            observe_a2a_request_handler(handler, observe, options=object())  # type: ignore[arg-type]

    async def test_close_delegates_to_transport(self) -> None:
        transport = TrackingTransport()
        wrapper = observe_a2a_transport(transport, self.telemetry.observe)
        await wrapper.close()
        self.assertTrue(transport.closed)


class ClientUnaryTest(AdapterTestCase):
    async def test_send_message_creates_owned_span_injects_context_and_records_metrics(self) -> None:
        transport = TrackingTransport()
        wrapper = observe_a2a_transport(transport, self.telemetry.observe)
        request = send_request(["ext-a"])
        original = ClientCallContext(service_parameters={"existing": "keep"})
        result = await wrapper.send_message(request, context=original)

        self.assertIsInstance(result, SendMessageResponse)
        span = self.telemetry.span("SendMessage")
        self.assertIs(SpanKind.CLIENT, span.kind)
        self.assertEqual(SCOPE_NAME, span.instrumentation_scope.name)
        self.assertIsNone(span.parent)
        self.assertEqual(StatusCode.OK, span.status.status_code)
        attributes = dict(span.attributes)
        self.assertEqual("SendMessage", attributes["gen_ai.agent.a2a.operation.name"])
        self.assertEqual("task-1", attributes["gen_ai.agent.a2a.task_id"])
        self.assertEqual("context-1", attributes["gen_ai.agent.a2a.context_id"])
        self.assertEqual("message-1", attributes["gen_ai.agent.a2a.message_id"])
        self.assertEqual("ROLE_USER", attributes["gen_ai.agent.a2a.role"])
        self.assertEqual(2, attributes["gen_ai.agent.a2a.parts.number"])
        self.assertEqual("ext-a", attributes["gen_ai.agent.a2a.extensions"])
        self.assertNotIn("gen_ai.agent.a2a.streaming-event", attributes)
        self.assertNotIn("secret-body", str(attributes))
        self.assertEqual([span.context.span_id], transport.current_span_ids)
        self.assertFalse(trace.get_current_span().get_span_context().is_valid)

        call_context = transport.contexts[0]
        self.assertIsNot(call_context, original)
        self.assertIsNotNone(call_context)
        carrier = call_context.service_parameters
        self.assertEqual("keep", carrier["existing"])
        expected = f"00-{span.context.trace_id:032x}-{span.context.span_id:016x}-"
        self.assertTrue(carrier["traceparent"].startswith(expected), carrier["traceparent"])
        self.assertEqual({"existing": "keep"}, original.service_parameters)

        snapshot = self.telemetry.metrics_snapshot()
        self.assertEqual({"gen_ai.client.operation.duration"}, set(snapshot))
        scope, points = snapshot["gen_ai.client.operation.duration"]
        self.assertEqual(SCOPE_NAME, scope)
        self.assertEqual(1, len(points))
        self.assertEqual(
            {"gen_ai.agent.a2a.operation.name": "SendMessage", "gen_ai.system": "a2a"},
            dict(points[0].attributes),
        )
        self.assertIn(span.context.span_id, [exemplar.span_id for exemplar in points[0].exemplars])

    async def test_send_message_without_context_creates_a_trace_context(self) -> None:
        transport = TrackingTransport()
        wrapper = observe_a2a_transport(transport, self.telemetry.observe)
        await wrapper.send_message(send_request())
        span = self.telemetry.span("SendMessage")
        call_context = transport.contexts[0]
        self.assertIsNotNone(call_context)
        self.assertIn("traceparent", call_context.service_parameters)
        self.assertTrue(
            call_context.service_parameters["traceparent"].startswith(
                f"00-{span.context.trace_id:032x}-{span.context.span_id:016x}-"
            )
        )

    async def test_unary_error_marks_error_type_and_records_duration(self) -> None:
        transport = TrackingTransport()
        transport.error = RuntimeError("boom")
        wrapper = observe_a2a_transport(transport, self.telemetry.observe)
        with self.assertRaisesRegex(RuntimeError, "boom"):
            await wrapper.send_message(send_request())
        span = self.telemetry.span("SendMessage")
        self.assertEqual(StatusCode.ERROR, span.status.status_code)
        self.assertEqual("RuntimeError", span.attributes["error.type"])
        self.assertFalse(trace.get_current_span().get_span_context().is_valid)
        snapshot = self.telemetry.metrics_snapshot()
        scope, points = snapshot["gen_ai.client.operation.duration"]
        self.assertEqual(SCOPE_NAME, scope)
        self.assertEqual(1, len(points))
        self.assertEqual(
            {
                "gen_ai.agent.a2a.operation.name": "SendMessage",
                "error.type": "RuntimeError",
                "gen_ai.system": "a2a",
            },
            dict(points[0].attributes),
        )

    async def test_unary_cancellation_is_not_a_failure(self) -> None:
        transport = TrackingTransport()
        transport.error = asyncio.CancelledError()
        wrapper = observe_a2a_transport(transport, self.telemetry.observe)
        with self.assertRaises(asyncio.CancelledError):
            await wrapper.send_message(send_request())
        span = self.telemetry.span("SendMessage")
        self.assertEqual(StatusCode.OK, span.status.status_code)
        self.assertNotIn("error.type", span.attributes)
        points = self.telemetry.metric_points("gen_ai.client.operation.duration")
        self.assertEqual(1, len(points))
        self.assertEqual(
            {"gen_ai.agent.a2a.operation.name": "SendMessage", "gen_ai.system": "a2a"},
            dict(points[0].attributes),
        )

    async def test_provider_observer_and_outer_span(self) -> None:
        transport = TrackingTransport()
        calls: list[tuple[Any, ...]] = []
        observed: list[tuple[Any, ...]] = []

        def provider(operation: str, request: Any, side: str) -> dict[str, Any]:
            calls.append((operation, request, side, trace.get_current_span().get_span_context().span_id))
            return {"extension.name": "task-t", "task.type": "diagnosis", "operation.name": "Overridden"}

        def observer(operation: str, request: Any, response: Any, span: Any) -> None:
            observed.append((operation, request, response, span.span_context.span_id))

        wrapper = observe_a2a_transport(
            transport,
            self.telemetry.observe,
            options=A2AEnrichmentOptions(attribute_provider=provider, response_observer=observer),
        )
        request = send_request(["ext-a"])
        tracer = self.telemetry.tracer_provider.get_tracer("app")
        with tracer.start_as_current_span("outer") as outer:
            result = await wrapper.send_message(request)
            self.assertIs(outer, trace.get_current_span())
        self.assertIsInstance(result, SendMessageResponse)

        outer_span = self.telemetry.span("outer")
        span = self.telemetry.span("SendMessage")
        self.assertEqual(outer_span.context.span_id, span.parent.span_id)
        self.assertEqual([span.context.span_id], transport.current_span_ids)
        self.assertEqual(1, len(calls))
        self.assertEqual(("SendMessage", request, "client", outer_span.context.span_id), calls[0])
        attributes = dict(span.attributes)
        self.assertEqual("task-t", attributes["gen_ai.agent.a2at.extension.name"])
        self.assertEqual("diagnosis", attributes["gen_ai.agent.a2at.task.type"])
        self.assertEqual("SendMessage", attributes["gen_ai.agent.a2a.operation.name"])
        self.assertEqual(1, len(observed))
        self.assertEqual("SendMessage", observed[0][0])
        self.assertIs(request, observed[0][1])
        self.assertIs(result, observed[0][2])
        self.assertEqual(span.context.span_id, observed[0][3])

    async def test_invalid_provider_falls_back_and_observer_failure_is_safe(self) -> None:
        def bad_provider(operation: str, request: Any, side: str) -> dict[str, Any]:
            return {"unknown.attribute": "x"}

        def bad_observer(operation: str, request: Any, response: Any, span: Any) -> None:
            raise RuntimeError("observer failed")

        transport = TrackingTransport()
        wrapper = observe_a2a_transport(
            transport,
            self.telemetry.observe,
            options=A2AEnrichmentOptions(attribute_provider=bad_provider, response_observer=bad_observer),
        )
        with self.assertLogs(level="WARNING") as captured:
            result = await wrapper.send_message(send_request())
        self.assertIsInstance(result, SendMessageResponse)
        self.assertTrue(any("using protocol attributes" in message for message in captured.output))
        self.assertTrue(any("observer failed" in message for message in captured.output))
        span = self.telemetry.span("SendMessage")
        self.assertEqual(StatusCode.OK, span.status.status_code)
        self.assertEqual("SendMessage", span.attributes["gen_ai.agent.a2a.operation.name"])
        self.assertNotIn("gen_ai.agent.a2a.unknown.attribute", span.attributes)

    async def test_provider_that_raises_or_returns_non_mapping_is_safe(self) -> None:
        for provider in (lambda operation, request, side: 1 / 0, lambda operation, request, side: "not-a-mapping"):
            transport = TrackingTransport()
            wrapper = observe_a2a_transport(
                transport,
                self.telemetry.observe,
                options=A2AEnrichmentOptions(attribute_provider=provider),
            )
            with self.assertLogs(WRAPPER_LOGGER, level="WARNING"):
                result = await wrapper.get_task(GetTaskRequest(id="task-1"))
            self.assertIsInstance(result, Task)

    async def test_disabled_sdk_passes_calls_and_streams_through(self) -> None:
        telemetry = Telemetry(enabled=False)
        self.addCleanup(telemetry.close)
        transport = TrackingTransport()
        transport.stream_events = [stream_status_event()]
        provider_calls: list[Any] = []
        observer_calls: list[Any] = []

        def provider(*args: Any) -> dict[str, Any]:
            provider_calls.append(args)
            return {"task.type": "diagnosis"}

        def observer(*args: Any) -> None:
            observer_calls.append(args)

        wrapper = observe_a2a_transport(
            transport,
            telemetry.observe,
            options=A2AEnrichmentOptions(attribute_provider=provider, response_observer=observer),
        )
        context = ClientCallContext(service_parameters={"existing": "keep"})
        result = await wrapper.send_message(send_request(), context=context)
        self.assertIsInstance(result, SendMessageResponse)
        self.assertIs(transport.contexts[0], context)
        self.assertEqual({"existing": "keep"}, transport.contexts[0].service_parameters)
        events = [event async for event in wrapper.send_message_streaming(send_request())]
        self.assertEqual(1, len(events))
        self.assertEqual([], telemetry.spans())
        self.assertEqual({}, telemetry.metrics_snapshot())
        self.assertEqual([], provider_calls)
        self.assertEqual([], observer_calls)

    async def test_all_unary_client_methods_map_to_canonical_operations(self) -> None:
        transport = TrackingTransport()
        wrapper = observe_a2a_transport(transport, self.telemetry.observe)
        cases = unary_client_cases()
        for method, payload, expected_name in cases:
            result = await getattr(wrapper, method)(payload)
            if method == "delete_task_push_notification_config":
                self.assertIsNone(result)
            elif method == "send_message":
                self.assertIsInstance(result, SendMessageResponse)
            elif method == "get_task":
                self.assertIsInstance(result, Task)
            elif method == "list_tasks":
                self.assertIsInstance(result, ListTasksResponse)
            elif method == "cancel_task":
                self.assertIsInstance(result, Task)
            elif method == "get_task_push_notification_config":
                self.assertIsInstance(result, TaskPushNotificationConfig)
            elif method == "list_task_push_notification_configs":
                self.assertIsInstance(result, ListTaskPushNotificationConfigsResponse)
            elif method == "get_extended_agent_card":
                self.assertIsInstance(result, AgentCard)
            else:
                self.assertIsInstance(result, TaskPushNotificationConfig)
            span = self.telemetry.span(expected_name)
            self.assertIs(SpanKind.CLIENT, span.kind)
            self.assertEqual(SCOPE_NAME, span.instrumentation_scope.name)
            self.assertEqual(expected_name, span.attributes["gen_ai.agent.a2a.operation.name"])
            self.assertEqual(StatusCode.OK, span.status.status_code)
        self.assertEqual([method for method, _, _ in cases], [name for name, _ in transport.calls])
        points = self.telemetry.metric_points("gen_ai.client.operation.duration")
        self.assertEqual(len(cases), len(points))
        self.assertEqual(
            {name for _, _, name in cases},
            {point.attributes["gen_ai.agent.a2a.operation.name"] for point in points},
        )


class ClientStreamTest(AdapterTestCase):
    async def test_stream_records_event_children_end_and_both_durations(self) -> None:
        transport = TrackingTransport()
        transport.stream_events = [stream_status_event(), stream_artifact_event(), stream_message_event()]
        wrapper = observe_a2a_transport(transport, self.telemetry.observe)
        events = [event async for event in wrapper.send_message_streaming(send_request(["ext-a"]))]
        self.assertEqual(3, len(events))

        by_name: dict[str, list[Any]] = {}
        for span in self.telemetry.spans():
            by_name.setdefault(span.name, []).append(span)
        self.assertEqual(
            {"SendStreamingMessage", "SendStreamingMessage-event", "SendStreamingMessage-end"},
            set(by_name),
        )
        main = by_name["SendStreamingMessage"][0]
        self.assertIs(SpanKind.CLIENT, main.kind)
        self.assertEqual(SCOPE_NAME, main.instrumentation_scope.name)
        self.assertEqual(StatusCode.OK, main.status.status_code)
        self.assertEqual("SendStreamingMessage", main.attributes["gen_ai.agent.a2a.operation.name"])
        self.assertEqual("task-1", main.attributes["gen_ai.agent.a2a.task_id"])
        self.assertEqual("ext-a", main.attributes["gen_ai.agent.a2a.extensions"])
        self.assertIn(main.context.span_id, transport.current_span_ids)

        event_spans = by_name["SendStreamingMessage-event"]
        self.assertEqual(3, len(event_spans))
        for event_span in event_spans:
            self.assertIs(SpanKind.CLIENT, event_span.kind)
            self.assertEqual(SCOPE_NAME, event_span.instrumentation_scope.name)
            self.assertEqual(main.context.span_id, event_span.parent.span_id)
            self.assertEqual(StatusCode.OK, event_span.status.status_code)
            self.assertEqual("SendStreamingMessage", event_span.attributes["gen_ai.agent.a2a.operation.name"])
        by_event = {span.attributes["gen_ai.agent.a2a.streaming-event"]: dict(span.attributes) for span in event_spans}
        status = by_event["TaskStatusUpdateEvent"]
        self.assertEqual("task-1", status["gen_ai.agent.a2a.task_id"])
        self.assertEqual("context-1", status["gen_ai.agent.a2a.context_id"])
        self.assertEqual("working", status["gen_ai.agent.a2a.task.status.state"])
        artifact = by_event["TaskArtifactUpdateEvent"]
        self.assertEqual("report", artifact["gen_ai.agent.a2at.artifact.name"])
        self.assertEqual(1, artifact["gen_ai.agent.a2a.parts.number"])
        self.assertIs(True, artifact["gen_ai.agent.a2at.artifact.append"])
        self.assertIs(False, artifact["gen_ai.agent.a2at.artifact.last_chunk"])
        message = by_event["Message"]
        self.assertEqual("message-1", message["gen_ai.agent.a2a.message_id"])
        self.assertEqual("ROLE_USER", message["gen_ai.agent.a2a.role"])
        self.assertEqual(2, message["gen_ai.agent.a2a.parts.number"])
        self.assertNotIn("secret-body", str(by_event))
        self.assertNotIn("secret-artifact-body", str(by_event))

        end = by_name["SendStreamingMessage-end"][0]
        self.assertIs(SpanKind.CLIENT, end.kind)
        self.assertEqual(SCOPE_NAME, end.instrumentation_scope.name)
        self.assertEqual(main.context.span_id, end.parent.span_id)
        self.assertEqual(StatusCode.OK, end.status.status_code)
        self.assertEqual("SendStreamingMessage", end.attributes["gen_ai.agent.a2a.operation.name"])
        self.assertNotIn("error.type", end.attributes)

        carrier = transport.contexts[0].service_parameters
        self.assertTrue(
            carrier["traceparent"].startswith(
                f"00-{main.context.trace_id:032x}-{main.context.span_id:016x}-"
            )
        )
        snapshot = self.telemetry.metrics_snapshot()
        for name in ("gen_ai.client.operation.duration", "gen_ai.agent.a2a.streaming.duration"):
            scope, points = snapshot[name]
            self.assertEqual(SCOPE_NAME, scope)
            self.assertEqual(1, len(points), name)
            self.assertEqual(
                {"gen_ai.agent.a2a.operation.name": "SendStreamingMessage", "gen_ai.system": "a2a"},
                dict(points[0].attributes),
            )
            self.assertIn(main.context.span_id, [exemplar.span_id for exemplar in points[0].exemplars])
        self.assertEqual(1, transport.closed_streams)

    async def test_subscribe_stream_uses_subscribe_operation(self) -> None:
        transport = TrackingTransport()
        transport.stream_events = [stream_status_event(task_id="task-9", context_id="context-9")]
        wrapper = observe_a2a_transport(transport, self.telemetry.observe)
        events = [event async for event in wrapper.subscribe(SubscribeToTaskRequest(id="task-9"))]
        self.assertEqual(1, len(events))
        main = self.telemetry.span("SubscribeToTask")
        self.assertIs(SpanKind.CLIENT, main.kind)
        self.assertEqual(SCOPE_NAME, main.instrumentation_scope.name)
        self.assertEqual("task-9", main.attributes["gen_ai.agent.a2a.task_id"])
        event = self.telemetry.span("SubscribeToTask-event")
        self.assertEqual(main.context.span_id, event.parent.span_id)
        self.assertEqual("TaskStatusUpdateEvent", event.attributes["gen_ai.agent.a2a.streaming-event"])
        end = self.telemetry.span("SubscribeToTask-end")
        self.assertEqual(main.context.span_id, end.parent.span_id)
        for name in ("gen_ai.client.operation.duration", "gen_ai.agent.a2a.streaming.duration"):
            points = self.telemetry.metric_points(name)
            self.assertEqual(1, len(points), name)
            self.assertEqual("SubscribeToTask", points[0].attributes["gen_ai.agent.a2a.operation.name"])

    async def test_stream_closed_early_finishes_once_and_closes_delegate(self) -> None:
        transport = TrackingTransport()
        transport.stream_events = [stream_status_event(), stream_artifact_event()]
        wrapper = observe_a2a_transport(transport, self.telemetry.observe)
        stream = wrapper.send_message_streaming(send_request())
        first = await anext(stream)
        self.assertEqual("status_update", first.WhichOneof("payload"))
        await stream.aclose()
        await stream.aclose()
        self.assertEqual(1, transport.closed_streams)
        names = [span.name for span in self.telemetry.spans()]
        self.assertEqual(1, names.count("SendStreamingMessage"))
        self.assertEqual(1, names.count("SendStreamingMessage-event"))
        self.assertEqual(1, names.count("SendStreamingMessage-end"))
        self.assertEqual(StatusCode.OK, self.telemetry.span("SendStreamingMessage").status.status_code)
        self.assertEqual(StatusCode.OK, self.telemetry.span("SendStreamingMessage-end").status.status_code)
        for name in ("gen_ai.client.operation.duration", "gen_ai.agent.a2a.streaming.duration"):
            points = self.telemetry.metric_points(name)
            self.assertEqual(1, len(points), name)
            self.assertNotIn("error.type", dict(points[0].attributes))

    async def test_stream_error_marks_main_and_end_and_records_error_metric(self) -> None:
        transport = TrackingTransport()
        transport.stream_events = [stream_status_event(), stream_artifact_event()]
        transport.error = RuntimeError("boom")
        transport.error_after = 1
        wrapper = observe_a2a_transport(transport, self.telemetry.observe)
        with self.assertRaisesRegex(RuntimeError, "boom"):
            [event async for event in wrapper.send_message_streaming(send_request())]
        main = self.telemetry.span("SendStreamingMessage")
        end = self.telemetry.span("SendStreamingMessage-end")
        event = self.telemetry.span("SendStreamingMessage-event")
        self.assertEqual(StatusCode.ERROR, main.status.status_code)
        self.assertEqual(StatusCode.ERROR, end.status.status_code)
        self.assertEqual("RuntimeError", main.attributes["error.type"])
        self.assertEqual("RuntimeError", end.attributes["error.type"])
        self.assertEqual(StatusCode.OK, event.status.status_code)
        for name in ("gen_ai.client.operation.duration", "gen_ai.agent.a2a.streaming.duration"):
            points = self.telemetry.metric_points(name)
            self.assertEqual(1, len(points), name)
            self.assertEqual(
                {
                    "gen_ai.agent.a2a.operation.name": "SendStreamingMessage",
                    "error.type": "RuntimeError",
                    "gen_ai.system": "a2a",
                },
                dict(points[0].attributes),
            )
        self.assertEqual(1, transport.closed_streams)

    async def test_stream_error_before_first_event_marks_main_and_end(self) -> None:
        transport = TrackingTransport()
        transport.stream_events = []
        transport.error = ValueError("broken")
        transport.error_after = 0
        wrapper = observe_a2a_transport(transport, self.telemetry.observe)
        with self.assertRaisesRegex(ValueError, "broken"):
            [event async for event in wrapper.send_message_streaming(send_request())]
        main = self.telemetry.span("SendStreamingMessage")
        end = self.telemetry.span("SendStreamingMessage-end")
        self.assertEqual(StatusCode.ERROR, main.status.status_code)
        self.assertEqual(StatusCode.ERROR, end.status.status_code)
        self.assertEqual("ValueError", main.attributes["error.type"])
        self.assertEqual("ValueError", end.attributes["error.type"])
        self.assertNotIn("SendStreamingMessage-event", [span.name for span in self.telemetry.spans()])
        points = self.telemetry.metric_points("gen_ai.client.operation.duration")
        self.assertEqual("ValueError", points[0].attributes["error.type"])

    async def test_stream_cancellation_is_not_a_failure(self) -> None:
        transport = TrackingTransport()
        transport.stream_events = [stream_status_event()]
        transport.error = asyncio.CancelledError()
        transport.error_after = 1
        wrapper = observe_a2a_transport(transport, self.telemetry.observe)
        with self.assertRaises(asyncio.CancelledError):
            [event async for event in wrapper.send_message_streaming(send_request())]
        main = self.telemetry.span("SendStreamingMessage")
        end = self.telemetry.span("SendStreamingMessage-end")
        event = self.telemetry.span("SendStreamingMessage-event")
        self.assertEqual(StatusCode.OK, main.status.status_code)
        self.assertEqual(StatusCode.OK, end.status.status_code)
        self.assertEqual(StatusCode.OK, event.status.status_code)
        self.assertNotIn("error.type", main.attributes)
        self.assertNotIn("error.type", end.attributes)
        for name in ("gen_ai.client.operation.duration", "gen_ai.agent.a2a.streaming.duration"):
            points = self.telemetry.metric_points(name)
            self.assertEqual(1, len(points), name)
            self.assertNotIn("error.type", dict(points[0].attributes))

    async def test_stream_observer_receives_events_and_end(self) -> None:
        transport = TrackingTransport()
        transport.stream_events = [stream_status_event(), stream_artifact_event()]
        observed: list[tuple[Any, ...]] = []

        def observer(operation: str, request: Any, response: Any, span: Any) -> None:
            observed.append((operation, request, response, span.span_context.span_id))

        wrapper = observe_a2a_transport(
            transport,
            self.telemetry.observe,
            options=A2AEnrichmentOptions(response_observer=observer),
        )
        request = send_request()
        events = [event async for event in wrapper.send_message_streaming(request)]
        main = self.telemetry.span("SendStreamingMessage")
        event_spans = [span for span in self.telemetry.spans() if span.name == "SendStreamingMessage-event"]
        end = self.telemetry.span("SendStreamingMessage-end")
        self.assertEqual(3, len(observed))
        self.assertEqual(["SendStreamingMessage-event", "SendStreamingMessage-event", "SendStreamingMessage-end"],
                         [entry[0] for entry in observed])
        for entry, event, span in zip(observed[:2], events, event_spans):
            self.assertIs(request, entry[1])
            self.assertIs(event, entry[2])
            self.assertEqual(span.context.span_id, entry[3])
        self.assertIs(request, observed[2][1])
        self.assertIs(events[-1], observed[2][2])
        self.assertEqual(end.context.span_id, observed[2][3])
        self.assertNotEqual(main.context.span_id, observed[0][3])

