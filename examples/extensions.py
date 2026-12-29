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

"""Exercise all four A2A-T extensions with fixed inputs and rejected samples.

Run against the default local OTLP endpoint, or configure ``OTEL_EXPORTER_OTLP_*``
environment variables before starting the example:

    python examples/extensions.py
"""

from collections.abc import Callable
from typing import Any

from openan_observability_sdk import (
    LogSeverity,
    Observability,
    ObservabilitySdk,
    ObservationSpan,
    SdkConfig,
    SignalKind,
)

Attributes = dict[str, Any]


def send(
    observe: Observability,
    attributes: Attributes,
    extra_log_attributes: Attributes,
    emit_metrics: Callable[[ObservationSpan], None],
) -> None:
    with observe.trace("SendMessage", SignalKind.CLIENT, attributes) as span:
        observe.log(
            "message",
            LogSeverity.INFO,
            f"extension sample {attributes['extension.name']}",
            {**attributes, **extra_log_attributes},
            span=span,
        )
        emit_metrics(span)
        span.ok()


def main() -> int:
    config = SdkConfig(service_name="a2at-extensions-demo")
    with ObservabilitySdk.start(config) as sdk:
        observe = sdk.observe()

        send(
            observe,
            {"extension.name": "task-t", "task.type": "diagnosis", "task.object": "demo-line"},
            {},
            lambda span: (
                observe.metric(
                    "task.duration",
                    42.0,
                    {"task.type": "diagnosis", "task.status": "completed"},
                    span=span,
                ),
                observe.metric(
                    "task.count",
                    1,
                    {"task.type": "diagnosis", "task.status": "completed"},
                    span=span,
                ),
            ),
        )
        send(
            observe,
            {
                "extension.name": "negotiation-t",
                "negotiation.id": "session-1",
                "negotiation.round": 2,
                "negotiation.total_rounds": 3,
                "negotiation.result": "ACCEPT",
                "negotiation.performative": "PROPOSE",
            },
            {"negotiation.max_rounds": 4},
            lambda span: (
                observe.metric(
                    "negotiation.rounds",
                    2,
                    {"negotiation.id": "session-1", "negotiation.result": "accept"},
                    span=span,
                ),
                observe.metric("negotiation.count", 1, {"negotiation.result": "accept"}, span=span),
            ),
        )
        send(
            observe,
            {
                "extension.name": "notification-t",
                "notification.topic": "demo-topic",
                "push.notification.url": "https://user:password@example.com/path?token=secret",
            },
            {},
            lambda span: observe.metric(
                "notification.count",
                1,
                {"notification.topic": "demo-topic", "notification.result": "sent"},
                span=span,
            ),
        )
        send(
            observe,
            {
                "extension.name": "authorization-t",
                "authorization.stage": "EXECUTE",
                "authorization.policy.operation.type": "create",
            },
            {},
            lambda span: (
                observe.metric(
                    "authorization.count",
                    1,
                    {
                        "authorization.stage": "preauthorize",
                        "authorization.policy.operation.type": "create",
                        "authorization.result": "allowed",
                    },
                    span=span,
                ),
                observe.metric(
                    "authorization.duration",
                    0.025,
                    {
                        "authorization.stage": "preauthorize",
                        "authorization.policy.operation.type": "create",
                        "authorization.result": "allowed",
                    },
                    span=span,
                ),
                observe.metric(
                    "authorization.count",
                    1,
                    {
                        "authorization.stage": "execute",
                        "authorization.policy.operation.type": "create",
                        "authorization.result": "allowed",
                    },
                    span=span,
                ),
            ),
        )

        # These samples are rejected with diagnostics and are not exported.
        observe.trace(
            "SendMessage",
            SignalKind.CLIENT,
            {"extension.name": "unknown-extension", "task.type": "invalid-marker"},
        ).end()
        observe.log(
            "message",
            LogSeverity.INFO,
            "invalid-marker",
            {"extension.name": "notification-t", "negotiation.id": "invalid-marker"},
        )
        observe.trace(
            "SendMessage",
            SignalKind.CLIENT,
            {"extension.name": "negotiation-t", "negotiation.max_rounds": 999},
        ).end()
        observe.metric("task.count", 999, {"task.type": "diagnosis", "notification.topic": "invalid-marker"})

        if not sdk.flush(timeout=10):
            raise RuntimeError("Flush failed or timed out")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
