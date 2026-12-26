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

"""Tests for the OpenAN wrapper around custom A2A request handlers."""

from __future__ import annotations

import asyncio
import unittest
from typing import Any

from a2a.server.context import ServerCallContext
from a2a.types.a2a_pb2 import (
    TASK_STATE_COMPLETED,
    CancelTaskRequest,
    GetExtendedAgentCardRequest,
    GetTaskRequest,
    SubscribeToTaskRequest,
)
from opentelemetry import trace
from opentelemetry.trace import SpanKind, StatusCode
from support import (
    SCOPE_NAME,
    AdapterTestCase,
    Telemetry,
    make_message,
    make_task,
    raw_artifact_event,
    raw_status_event,
)
from wrapper_support import (
    PARENT_ID,
    TRACE_ID,
    WRAPPER_LOGGER,
    FakeGrpcContext,
    FakeHandler,
    send_request,
    unary_server_cases,
)

from openan_observability_sdk_a2a import (
    A2AEnrichmentOptions,
    observe_a2a_request_handler,
)


class ServerAdapterTest(AdapterTestCase):
    async def test_unary_uses_http_traceparent_and_creates_owned_server_span(self) -> None:
        handler = FakeHandler()
        wrapper = observe_a2a_request_handler(handler, self.telemetry.observe)
        context = ServerCallContext(
            state={
                "headers": {
                    "traceparent": f"00-{TRACE_ID}-{PARENT_ID}-01",
                    "authorization": "Bearer secret-token",
                }
            }
        )
        request = send_request(["ext-a"])
        result = await wrapper.on_message_send(request, context)
        self.assertIs(result, handler.result)
        self.assertEqual(1, len(handler.calls))
        self.assertEqual(("on_message_send", request, context), handler.calls[0])
        span = self.telemetry.span("SendMessage")
        self.assertIs(SpanKind.SERVER, span.kind)
        self.assertEqual(SCOPE_NAME, span.instrumentation_scope.name)
        self.assertEqual(int(TRACE_ID, 16), span.context.trace_id)
        self.assertEqual(int(PARENT_ID, 16), span.parent.span_id)
        self.assertEqual(StatusCode.OK, span.status.status_code)
        attributes = dict(span.attributes)
        self.assertEqual("SendMessage", attributes["gen_ai.agent.a2a.operation.name"])
        self.assertEqual("task-1", attributes["gen_ai.agent.a2a.task_id"])
        self.assertEqual("ext-a", attributes["gen_ai.agent.a2a.extensions"])
        self.assertNotIn("authorization", attributes)
        self.assertNotIn("traceparent", attributes)
        self.assertNotIn("Bearer", str(attributes))
        self.assertEqual([span.context.span_id], handler.current_span_ids)
        self.assertFalse(trace.get_current_span().get_span_context().is_valid)
        self.assertEqual([], self.telemetry.metric_points("gen_ai.client.operation.duration"))
        self.assertEqual([], self.telemetry.metric_points("gen_ai.agent.a2a.streaming.duration"))

    async def test_grpc_metadata_parent_is_extracted(self) -> None:
        handler = FakeHandler()
        wrapper = observe_a2a_request_handler(handler, self.telemetry.observe)
        grpc_context = FakeGrpcContext(
            [
                ("traceparent", f"00-{TRACE_ID}-{PARENT_ID}-01".encode()),
                ("authorization", b"Bearer secret"),
            ]
        )
        context = ServerCallContext(state={"grpc_context": grpc_context})
        result = await wrapper.on_get_task(GetTaskRequest(id="task-1"), context)
        self.assertIs(result, handler.result)
        span = self.telemetry.span("GetTask")
        self.assertIs(SpanKind.SERVER, span.kind)
        self.assertEqual(int(TRACE_ID, 16), span.context.trace_id)
        self.assertEqual(int(PARENT_ID, 16), span.parent.span_id)
        self.assertEqual("task-1", span.attributes["gen_ai.agent.a2a.task_id"])
        self.assertNotIn("authorization", span.attributes)

    async def test_active_transport_span_is_parent_of_owned_server_span(self) -> None:
        handler = FakeHandler()
        wrapper = observe_a2a_request_handler(handler, self.telemetry.observe)
        tracer = self.telemetry.tracer_provider.get_tracer("http.test")
        with tracer.start_as_current_span("POST /message:send", kind=SpanKind.SERVER) as transport_span:
            result = await wrapper.on_message_send(send_request(), ServerCallContext())
            self.assertIs(transport_span, trace.get_current_span())
        self.assertIs(result, handler.result)
        spans = self.telemetry.spans()
        self.assertEqual({"POST /message:send", "SendMessage"}, {span.name for span in spans})
        main = self.telemetry.span("SendMessage")
        self.assertEqual(SCOPE_NAME, main.instrumentation_scope.name)
        self.assertIs(SpanKind.SERVER, main.kind)
        self.assertEqual(transport_span.context.span_id, main.parent.span_id)
        self.assertEqual(1, len(handler.calls))
        self.assertEqual(handler.current_span_ids[0], main.context.span_id)
        self.assertEqual([], self.telemetry.metric_points("gen_ai.client.operation.duration"))

    async def test_server_unary_error_and_cancellation(self) -> None:
        handler = FakeHandler()
        handler.error = RuntimeError("boom")
        wrapper = observe_a2a_request_handler(handler, self.telemetry.observe)
        with self.assertRaisesRegex(RuntimeError, "boom"):
            await wrapper.on_message_send(send_request(), ServerCallContext())
        span = self.telemetry.span("SendMessage")
        self.assertEqual(StatusCode.ERROR, span.status.status_code)
        self.assertEqual("RuntimeError", span.attributes["error.type"])

        handler.error = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await wrapper.on_cancel_task(CancelTaskRequest(id="task-1"), ServerCallContext())
        span = self.telemetry.span("CancelTask")
        self.assertEqual(StatusCode.OK, span.status.status_code)
        self.assertNotIn("error.type", span.attributes)
        self.assertEqual([], self.telemetry.metric_points("gen_ai.client.operation.duration"))

    async def test_all_unary_server_methods_map_to_canonical_operations(self) -> None:
        handler = FakeHandler()
        wrapper = observe_a2a_request_handler(handler, self.telemetry.observe)
        cases = unary_server_cases()
        for method, payload, expected_name in cases:
            result = await getattr(wrapper, method)(payload, ServerCallContext())
            self.assertIs(result, handler.result)
            span = self.telemetry.span(expected_name)
            self.assertIs(SpanKind.SERVER, span.kind)
            self.assertEqual(SCOPE_NAME, span.instrumentation_scope.name)
            self.assertEqual(expected_name, span.attributes["gen_ai.agent.a2a.operation.name"])
            self.assertEqual(StatusCode.OK, span.status.status_code)
        self.assertEqual([method for method, _, _ in cases], [call[0] for call in handler.calls])
        self.assertEqual([], self.telemetry.metric_points("gen_ai.client.operation.duration"))
        self.assertEqual([], self.telemetry.metric_points("gen_ai.agent.a2a.streaming.duration"))

    async def test_extended_agent_card_server_call_passes_through_without_span(self) -> None:
        handler = FakeHandler()
        wrapper = observe_a2a_request_handler(handler, self.telemetry.observe)
        request = GetExtendedAgentCardRequest()
        context = ServerCallContext()
        result = await wrapper.on_get_extended_agent_card(request, context)
        self.assertIs(result, handler.result)
        self.assertEqual([("on_get_extended_agent_card", request, context)], handler.calls)
        self.assertEqual([], self.telemetry.spans())

    async def test_server_stream_records_event_and_end_children_without_metrics(self) -> None:
        handler = FakeHandler()
        handler.stream_events = [
            raw_status_event(),
            raw_artifact_event(),
            make_message(extensions=["ext-b"]),
            make_task(task_id="task-2", context_id="context-2", state=TASK_STATE_COMPLETED),
        ]
        wrapper = observe_a2a_request_handler(handler, self.telemetry.observe)
        request = send_request()
        events = [event async for event in wrapper.on_message_send_stream(request, ServerCallContext())]
        self.assertEqual(handler.stream_events, events)
        self.assertEqual(1, handler.closed_streams)
        by_name: dict[str, list[Any]] = {}
        for span in self.telemetry.spans():
            by_name.setdefault(span.name, []).append(span)
        self.assertEqual(
            {"SendStreamingMessage", "SendStreamingMessage-event", "SendStreamingMessage-end"},
            set(by_name),
        )
        main = by_name["SendStreamingMessage"][0]
        self.assertIs(SpanKind.SERVER, main.kind)
        self.assertEqual(SCOPE_NAME, main.instrumentation_scope.name)
        self.assertEqual(StatusCode.OK, main.status.status_code)
        self.assertEqual("SendStreamingMessage", main.attributes["gen_ai.agent.a2a.operation.name"])
        self.assertEqual("task-1", main.attributes["gen_ai.agent.a2a.task_id"])
        event_spans = by_name["SendStreamingMessage-event"]
        self.assertEqual(4, len(event_spans))
        for event_span in event_spans:
            self.assertIs(SpanKind.SERVER, event_span.kind)
            self.assertEqual(SCOPE_NAME, event_span.instrumentation_scope.name)
            self.assertEqual(main.context.span_id, event_span.parent.span_id)
            self.assertEqual(StatusCode.OK, event_span.status.status_code)
            self.assertEqual("SendStreamingMessage", event_span.attributes["gen_ai.agent.a2a.operation.name"])
        by_event = {span.attributes["gen_ai.agent.a2a.streaming-event"]: dict(span.attributes) for span in event_spans}
        self.assertEqual("working", by_event["TaskStatusUpdateEvent"]["gen_ai.agent.a2a.task.status.state"])
        artifact = by_event["TaskArtifactUpdateEvent"]
        self.assertEqual("report", artifact["gen_ai.agent.a2at.artifact.name"])
        self.assertEqual(1, artifact["gen_ai.agent.a2a.parts.number"])
        self.assertIs(True, artifact["gen_ai.agent.a2at.artifact.append"])
        self.assertIs(True, artifact["gen_ai.agent.a2at.artifact.last_chunk"])
        message = by_event["Message"]
        self.assertEqual("ROLE_USER", message["gen_ai.agent.a2a.role"])
        self.assertEqual(2, message["gen_ai.agent.a2a.parts.number"])
        self.assertEqual("ext-b", message["gen_ai.agent.a2a.extensions"])
        task = by_event["Task"]
        self.assertEqual("task-2", task["gen_ai.agent.a2a.task_id"])
        self.assertEqual("context-2", task["gen_ai.agent.a2a.context_id"])
        self.assertEqual("completed", task["gen_ai.agent.a2a.task.status.state"])
        self.assertNotIn("secret-artifact-body", str(by_event))
        end = by_name["SendStreamingMessage-end"][0]
        self.assertIs(SpanKind.SERVER, end.kind)
        self.assertEqual(SCOPE_NAME, end.instrumentation_scope.name)
        self.assertEqual(main.context.span_id, end.parent.span_id)
        self.assertEqual(StatusCode.OK, end.status.status_code)
        self.assertEqual("SendStreamingMessage", end.attributes["gen_ai.agent.a2a.operation.name"])
        self.assertEqual([], self.telemetry.metric_points("gen_ai.client.operation.duration"))
        self.assertEqual([], self.telemetry.metric_points("gen_ai.agent.a2a.streaming.duration"))

    async def test_subscribe_server_stream_uses_subscribe_operation(self) -> None:
        handler = FakeHandler()
        handler.stream_events = [raw_status_event(task_id="task-9", context_id="context-9")]
        wrapper = observe_a2a_request_handler(handler, self.telemetry.observe)
        request = SubscribeToTaskRequest(id="task-9")
        events = [event async for event in wrapper.on_subscribe_to_task(request, ServerCallContext())]
        self.assertEqual(1, len(events))
        main = self.telemetry.span("SubscribeToTask")
        self.assertIs(SpanKind.SERVER, main.kind)
        self.assertEqual("SubscribeToTask", main.attributes["gen_ai.agent.a2a.operation.name"])
        self.assertEqual("task-9", main.attributes["gen_ai.agent.a2a.task_id"])
        event = self.telemetry.span("SubscribeToTask-event")
        self.assertEqual(main.context.span_id, event.parent.span_id)
        self.assertEqual("TaskStatusUpdateEvent", event.attributes["gen_ai.agent.a2a.streaming-event"])
        end = self.telemetry.span("SubscribeToTask-end")
        self.assertEqual(main.context.span_id, end.parent.span_id)
        self.assertEqual([], self.telemetry.metric_points("gen_ai.client.operation.duration"))

    async def test_server_stream_closed_early_closes_delegate_once(self) -> None:
        handler = FakeHandler()
        handler.stream_events = [raw_status_event(), raw_artifact_event()]
        wrapper = observe_a2a_request_handler(handler, self.telemetry.observe)
        stream = wrapper.on_message_send_stream(send_request(), ServerCallContext())
        first = await anext(stream)
        self.assertEqual("TaskStatusUpdateEvent", first.DESCRIPTOR.name)
        await stream.aclose()
        await stream.aclose()
        self.assertEqual(1, handler.closed_streams)
        names = [span.name for span in self.telemetry.spans()]
        self.assertEqual(1, names.count("SendStreamingMessage"))
        self.assertEqual(1, names.count("SendStreamingMessage-event"))
        self.assertEqual(1, names.count("SendStreamingMessage-end"))
        self.assertEqual(StatusCode.OK, self.telemetry.span("SendStreamingMessage").status.status_code)
        self.assertEqual(StatusCode.OK, self.telemetry.span("SendStreamingMessage-end").status.status_code)
        self.assertEqual([], self.telemetry.metric_points("gen_ai.client.operation.duration"))

    async def test_server_stream_error_marks_main_and_end_without_metrics(self) -> None:
        handler = FakeHandler()
        handler.stream_events = [raw_status_event(), raw_artifact_event()]
        handler.error = RuntimeError("boom")
        handler.error_after = 1
        wrapper = observe_a2a_request_handler(handler, self.telemetry.observe)
        with self.assertRaisesRegex(RuntimeError, "boom"):
            [event async for event in wrapper.on_message_send_stream(send_request(), ServerCallContext())]
        main = self.telemetry.span("SendStreamingMessage")
        end = self.telemetry.span("SendStreamingMessage-end")
        event = self.telemetry.span("SendStreamingMessage-event")
        self.assertEqual(StatusCode.ERROR, main.status.status_code)
        self.assertEqual(StatusCode.ERROR, end.status.status_code)
        self.assertEqual("RuntimeError", main.attributes["error.type"])
        self.assertEqual("RuntimeError", end.attributes["error.type"])
        self.assertEqual(StatusCode.OK, event.status.status_code)
        self.assertEqual(1, handler.closed_streams)
        self.assertEqual([], self.telemetry.metric_points("gen_ai.client.operation.duration"))
        self.assertEqual([], self.telemetry.metric_points("gen_ai.agent.a2a.streaming.duration"))

    async def test_server_stream_cancellation_is_not_a_failure(self) -> None:
        handler = FakeHandler()
        handler.stream_events = [raw_status_event()]
        handler.error = asyncio.CancelledError()
        handler.error_after = 1
        wrapper = observe_a2a_request_handler(handler, self.telemetry.observe)
        with self.assertRaises(asyncio.CancelledError):
            [event async for event in wrapper.on_message_send_stream(send_request(), ServerCallContext())]
        main = self.telemetry.span("SendStreamingMessage")
        end = self.telemetry.span("SendStreamingMessage-end")
        event = self.telemetry.span("SendStreamingMessage-event")
        self.assertEqual(StatusCode.OK, main.status.status_code)
        self.assertEqual(StatusCode.OK, end.status.status_code)
        self.assertEqual(StatusCode.OK, event.status.status_code)
        self.assertNotIn("error.type", main.attributes)
        self.assertNotIn("error.type", end.attributes)
        self.assertEqual([], self.telemetry.metric_points("gen_ai.client.operation.duration"))

    async def test_server_provider_observer_and_warning_are_safe(self) -> None:
        handler = FakeHandler()
        calls: list[tuple[Any, ...]] = []
        observed: list[tuple[Any, ...]] = []

        def provider(operation: str, request: Any, side: str) -> dict[str, Any]:
            calls.append((operation, request, side, trace.get_current_span().get_span_context().is_valid))
            return {"extension.name": "task-t", "task.type": "diagnosis"}

        def observer(operation: str, request: Any, response: Any, span: Any) -> None:
            observed.append((operation, request, response, span.span_context.span_id))
            raise RuntimeError("observer failed")

        wrapper = observe_a2a_request_handler(
            handler,
            self.telemetry.observe,
            options=A2AEnrichmentOptions(attribute_provider=provider, response_observer=observer),
        )
        request = send_request(["ext-a"])
        context = ServerCallContext()
        with self.assertLogs(WRAPPER_LOGGER, level="WARNING"):
            result = await wrapper.on_message_send(request, context)
        self.assertIs(result, handler.result)
        span = self.telemetry.span("SendMessage")
        self.assertEqual(1, len(calls))
        self.assertEqual(("SendMessage", request, "server", False), calls[0])
        attributes = dict(span.attributes)
        self.assertEqual("task-t", attributes["gen_ai.agent.a2at.extension.name"])
        self.assertEqual("diagnosis", attributes["gen_ai.agent.a2at.task.type"])
        self.assertEqual("SendMessage", attributes["gen_ai.agent.a2a.operation.name"])
        self.assertEqual(StatusCode.OK, span.status.status_code)
        self.assertEqual(1, len(observed))
        self.assertEqual("SendMessage", observed[0][0])
        self.assertIs(request, observed[0][1])
        self.assertIs(result, observed[0][2])
        self.assertEqual(span.context.span_id, observed[0][3])

    async def test_disabled_sdk_passes_server_calls_and_streams_through(self) -> None:
        telemetry = Telemetry(enabled=False)
        self.addCleanup(telemetry.close)
        handler = FakeHandler()
        handler.stream_events = [raw_status_event()]
        wrapper = observe_a2a_request_handler(handler, telemetry.observe)
        request = send_request()
        result = await wrapper.on_message_send(request, ServerCallContext())
        self.assertIs(result, handler.result)
        events = [event async for event in wrapper.on_message_send_stream(request, ServerCallContext())]
        self.assertEqual(1, len(events))
        self.assertEqual([], telemetry.spans())
        self.assertEqual({}, telemetry.metrics_snapshot())
        self.assertEqual(1, handler.closed_streams)


if __name__ == "__main__":
    unittest.main()
