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

"""Integrate the low-level A2A helpers with an external tracer and an owned span.

Run against the default local OTLP endpoint, or configure ``OTEL_EXPORTER_OTLP_*``
environment variables before starting the example:

    python examples/low_level_a2a.py
"""

from opentelemetry.trace import SpanKind

from openan_observability_sdk import (
    A2AStreamCancellation,
    LogSeverity,
    ObservabilitySdk,
    SdkConfig,
    SignalKind,
)

TASK = {"extension.name": "task-t", "task.type": "diagnosis"}


def main() -> int:
    config = SdkConfig(service_name="a2a-low-level", capture_a2a_payloads=False)
    with ObservabilitySdk.start(config) as sdk:
        observe = sdk.observe()
        # SDK-created telemetry uses the "a2at.observability" scope. This
        # third-party tracer keeps the external implementation's own scope.
        official_tracer = sdk.get_tracer_provider().get_tracer("official-a2a")

        # Enrich and borrow a span owned by the official A2A implementation.
        external = official_tracer.start_span("SendMessage")
        enriched = observe.enrich_a2a_span(external, "SendMessage", {**TASK, "task.object": "demo-line"})
        if enriched:
            borrowed = observe.borrow_a2a_span(external, "SendMessage", {"extension.name": "task-t"})
            if borrowed is not None:
                borrowed.attributes({"task.status": "completed"})
                # Borrowed handles never end the underlying span; the owner ends it.
                borrowed.end()
        external.end()

        # A server SendStreamingMessage-end span started in this scope receives
        # the cancellation marker and extension name.
        with A2AStreamCancellation.make_current("task-t"):
            end_span = official_tracer.start_span("SendStreamingMessage-end", kind=SpanKind.SERVER)
            end_span.end()

        # An SDK-owned client span with a structured log and A2A-T metrics.
        with observe.trace("SendMessage", SignalKind.CLIENT, TASK) as client:
            observe.log("message", LogSeverity.INFO, "low-level example complete", TASK, span=client)
            observe.metric(
                "task.duration",
                0.125,
                {"task.type": "diagnosis", "task.status": "completed"},
                span=client,
            )
            observe.metric("task.count", 1, {"task.type": "diagnosis"}, span=client)
            client.ok()

        if not sdk.flush(timeout=10):
            raise RuntimeError("Flush failed or timed out")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
