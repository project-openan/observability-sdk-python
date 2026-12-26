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

"""Shared fakes and request cases for the wrapper tests."""

from __future__ import annotations

from typing import Any

from a2a.server.context import ServerCallContext
from a2a.server.request_handlers.request_handler import RequestHandler
from a2a.types.a2a_pb2 import (
    CancelTaskRequest,
    DeleteTaskPushNotificationConfigRequest,
    GetExtendedAgentCardRequest,
    GetTaskPushNotificationConfigRequest,
    GetTaskRequest,
    ListTaskPushNotificationConfigsRequest,
    ListTasksRequest,
    SendMessageRequest,
    SendMessageResponse,
    SubscribeToTaskRequest,
    TaskPushNotificationConfig,
)
from opentelemetry import trace
from support import FakeTransport, make_message

WRAPPER_LOGGER = "openan_observability_sdk_a2a.wrappers"
TRACE_ID = "11111111111111111111111111111111"
PARENT_ID = "2222222222222222"


class TrackingTransport(FakeTransport):
    """Fake transport that also records the current span and stream cleanup."""

    def __init__(self) -> None:
        super().__init__()
        self.current_span_ids: list[int] = []
        self.closed_streams = 0
        self.closed = False

    def _current_span_id(self) -> int:
        span_id = trace.get_current_span().get_span_context().span_id
        self.current_span_ids.append(span_id)
        return span_id

    async def send_message(self, request, *, context=None) -> SendMessageResponse:
        self._current_span_id()
        return await super().send_message(request, context=context)

    async def send_message_streaming(self, request, *, context=None):
        self._current_span_id()
        try:
            async for event in super().send_message_streaming(request, context=context):
                yield event
        finally:
            self.closed_streams += 1

    async def subscribe(self, request, *, context=None):
        self._current_span_id()
        try:
            async for event in super().subscribe(request, context=context):
                yield event
        finally:
            self.closed_streams += 1

    async def close(self) -> None:
        self.closed = True
        await super().close()


class FakeHandler(RequestHandler):
    """A real RequestHandler whose calls are controlled by the test."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, Any, ServerCallContext]] = []
        self.current_span_ids: list[int] = []
        self.stream_events: list[Any] = []
        self.error: BaseException | None = None
        self.error_after: int | None = None
        self.closed_streams = 0
        self.result = object()

    def _record(self, method: str, params: Any, context: ServerCallContext) -> None:
        self.calls.append((method, params, context))
        self.current_span_ids.append(trace.get_current_span().get_span_context().span_id)

    def _unary_error(self) -> None:
        if self.error is not None:
            raise self.error

    async def _stream(self):
        try:
            for index, event in enumerate(self.stream_events):
                if self.error is not None and (self.error_after is None or index >= self.error_after):
                    raise self.error
                yield event
            if self.error is not None and self.error_after is not None:
                raise self.error
        finally:
            self.closed_streams += 1

    async def on_get_task(self, params: GetTaskRequest, context: ServerCallContext) -> Any:
        self._record("on_get_task", params, context)
        self._unary_error()
        return self.result

    async def on_list_tasks(self, params: ListTasksRequest, context: ServerCallContext) -> Any:
        self._record("on_list_tasks", params, context)
        self._unary_error()
        return self.result

    async def on_cancel_task(self, params: CancelTaskRequest, context: ServerCallContext) -> Any:
        self._record("on_cancel_task", params, context)
        self._unary_error()
        return self.result

    async def on_message_send(self, params: SendMessageRequest, context: ServerCallContext) -> Any:
        self._record("on_message_send", params, context)
        self._unary_error()
        return self.result

    async def on_message_send_stream(self, params: SendMessageRequest, context: ServerCallContext):
        self._record("on_message_send_stream", params, context)
        stream = self._stream()
        try:
            async for event in stream:
                yield event
        finally:
            await stream.aclose()

    async def on_create_task_push_notification_config(
        self, params: TaskPushNotificationConfig, context: ServerCallContext
    ) -> Any:
        self._record("on_create_task_push_notification_config", params, context)
        self._unary_error()
        return self.result

    async def on_get_task_push_notification_config(
        self, params: GetTaskPushNotificationConfigRequest, context: ServerCallContext
    ) -> Any:
        self._record("on_get_task_push_notification_config", params, context)
        self._unary_error()
        return self.result

    async def on_list_task_push_notification_configs(
        self, params: ListTaskPushNotificationConfigsRequest, context: ServerCallContext
    ) -> Any:
        self._record("on_list_task_push_notification_configs", params, context)
        self._unary_error()
        return self.result

    async def on_delete_task_push_notification_config(
        self, params: DeleteTaskPushNotificationConfigRequest, context: ServerCallContext
    ) -> Any:
        self._record("on_delete_task_push_notification_config", params, context)
        self._unary_error()
        return self.result

    async def on_subscribe_to_task(self, params: SubscribeToTaskRequest, context: ServerCallContext):
        self._record("on_subscribe_to_task", params, context)
        stream = self._stream()
        try:
            async for event in stream:
                yield event
        finally:
            await stream.aclose()

    async def on_get_extended_agent_card(
        self, params: GetExtendedAgentCardRequest, context: ServerCallContext
    ) -> Any:
        self._record("on_get_extended_agent_card", params, context)
        self._unary_error()
        return self.result


class FakeGrpcContext:
    def __init__(self, metadata: list[tuple[str, Any]]) -> None:
        self._metadata = metadata

    def invocation_metadata(self) -> list[tuple[str, Any]]:
        return self._metadata


def send_request(extensions: list[str] | None = None) -> SendMessageRequest:
    request = SendMessageRequest()
    request.message.CopyFrom(make_message(extensions=extensions or []))
    return request


def unary_client_cases() -> list[tuple[str, Any, str]]:
    return [
        ("send_message", send_request(), "SendMessage"),
        ("get_task", GetTaskRequest(id="task-1"), "GetTask"),
        ("list_tasks", ListTasksRequest(context_id="context-1"), "ListTasks"),
        ("cancel_task", CancelTaskRequest(id="task-1"), "CancelTask"),
        (
            "create_task_push_notification_config",
            TaskPushNotificationConfig(task_id="task-1", id="config-1"),
            "CreateTaskPushNotificationConfig",
        ),
        (
            "get_task_push_notification_config",
            GetTaskPushNotificationConfigRequest(task_id="task-1", id="config-1"),
            "GetTaskPushNotificationConfig",
        ),
        (
            "list_task_push_notification_configs",
            ListTaskPushNotificationConfigsRequest(task_id="task-1"),
            "ListTaskPushNotificationConfigs",
        ),
        (
            "delete_task_push_notification_config",
            DeleteTaskPushNotificationConfigRequest(task_id="task-1", id="config-1"),
            "DeleteTaskPushNotificationConfig",
        ),
        ("get_extended_agent_card", GetExtendedAgentCardRequest(), "GetExtendedAgentCard"),
    ]


def unary_server_cases() -> list[tuple[str, Any, str]]:
    return [
        ("on_message_send", send_request(), "SendMessage"),
        ("on_get_task", GetTaskRequest(id="task-1"), "GetTask"),
        ("on_list_tasks", ListTasksRequest(context_id="context-1"), "ListTasks"),
        ("on_cancel_task", CancelTaskRequest(id="task-1"), "CancelTask"),
        (
            "on_create_task_push_notification_config",
            TaskPushNotificationConfig(task_id="task-1", id="config-1"),
            "CreateTaskPushNotificationConfig",
        ),
        (
            "on_get_task_push_notification_config",
            GetTaskPushNotificationConfigRequest(task_id="task-1", id="config-1"),
            "GetTaskPushNotificationConfig",
        ),
        (
            "on_list_task_push_notification_configs",
            ListTaskPushNotificationConfigsRequest(task_id="task-1"),
            "ListTaskPushNotificationConfigs",
        ),
        (
            "on_delete_task_push_notification_config",
            DeleteTaskPushNotificationConfigRequest(task_id="task-1", id="config-1"),
            "DeleteTaskPushNotificationConfig",
        ),
    ]
